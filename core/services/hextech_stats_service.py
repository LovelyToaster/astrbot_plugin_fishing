"""在玩法写事务内追加汇总，不在消息发送时重复记账。"""
from collections import Counter, defaultdict
from datetime import date, timedelta

from .hextech_effects import EFFECTS, TIER_LABELS

LABELS = {
    "shown": "曝光", "chosen": "选中", "refresh": "整刷", "keep": "保留刷新",
    "casts": "有效竿", "caught": "钓获", "empty": "空竿", "retry": "重试",
    "retry_hit": "重试成功", "discount": "减费", "refund": "返费", "price": "入塘加价",
    "floor": "入塘保底补差", "premium": "高级货币到账", "expected": "高级货币期望",
    "rod": "节省耐久", "bait": "节省鱼饵", "bonus": "直接奖励", "upgrade": "升星",
    "breakthrough": "突破", "cap": "截顶", "condition": "货币条件命中",
    "eligible": "可判定", "trigger": "触发", "penalty": "减免罚款", "value": "捕获估值",
    "quality": "额外高品质", "reroll": "同星重抽",
    "quantity": "额外数量", "failure": "失败", "extra": "海克斯增值",
}


def write(conn, actor, day, card, operation, amounts, *, event=None, zone="",
          mode="", effect="", source="主卡", parts=None):
    if event is not None:
        if not conn.execute("INSERT OR IGNORE INTO hextech_stats_keys VALUES(?,?,?,?)",
                            (actor, operation, str(event), day)).rowcount:
            return
    card = card or {}
    prefix = (str(actor), day, card.get("segment", ""), card.get("balance_version", 1),
              card.get("tier", ""), str(zone), mode or operation)
    rows = []
    for key, origin, metrics in [(effect, source, amounts)] + (parts or []):
        rows.extend((*prefix, key, origin, metric, value)
                    for metric, value in metrics.items() if value and metric in LABELS)
    conn.executemany("""INSERT INTO hextech_stats VALUES(?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT DO UPDATE SET amount=amount+excluded.amount""", rows)


def record(owner, conn, actor, operation, amounts, **kwargs):
    service = getattr(owner, "hextech_service", None)
    if getattr(service, "stats_enabled", False) is not True:
        return
    card = kwargs.pop("card", None) or {}
    if kwargs.get("source") == "玩法":
        key = kwargs.get("effect")
        kwargs["source"] = "玩法赠卡" if key in card.get("gift_ids", []) else "玩法"
        amounts.setdefault("trigger", int(any(amounts.get(k) for k in BENEFITS)))
    write(conn, actor, service.get_game_day(), card, operation, amounts, **kwargs)


def query(service, days, actor=None, ai=False):
    end = service.get_game_day()
    start = (date.fromisoformat(end) - timedelta(days=days - 1)).isoformat()
    sql = """SELECT s.* FROM hextech_stats s JOIN users u ON u.user_id=s.actor
             WHERE day BETWEEN ? AND ? AND COALESCE(u.is_system,0)=0"""
    args = [start, end]
    if actor is None:
        sql += " AND COALESCE(u.is_ai,0)=?"
        args.append(int(ai))
    else:
        sql += " AND actor=?"
        args.append(str(actor))
    sql += " ORDER BY day DESC,segment DESC"
    if actor is None:
        from contextlib import closing
        from ..database.connections import open_database_connection
        with closing(open_database_connection(service.repository.db_path, foreign_keys=False)) as conn:
            return conn.execute(sql, args).fetchall()
    return service.repository._get_connection().execute(sql, args)


def personal(service, actor, option):
    if not service.stats_enabled:
        return "海克斯统计未开启。"
    if option not in ("", "详情", "7天", "30天"):
        return "用法：/海克斯 统计 [详情/7天/30天]"
    days = {"7天": 7, "30天": 30}.get(option, 1)
    totals = Counter()
    detail = defaultdict(Counter)
    for row in query(service, days, actor):
        key = row["effect"]
        if row["metric"] not in LABELS or row["metric"] in ("shown", "chosen", "keep", "refresh"):
            continue
        if not key or row["source"].startswith("玩法"):
            totals[row["metric"]] += row["amount"]
        if option == "详情":
            label = EFFECTS.get(key, {}).get("name", key or "整卡")
            group = (row["segment"], row["source"], label)
            detail[group][row["metric"]] += row["amount"]
    if not totals:
        return "该时段暂无海克斯结算记录，仅统计启用后的数据。"
    def fmt(values):
        return " · ".join(f"{v} {values[k]:,.3f}".rstrip("0").rstrip(".")
                          for k, v in LABELS.items() if values[k])
    lines = [f"海克斯收益 · 近{days}个游戏日（含今日）", fmt(totals)]
    for (segment, origin, label), values in detail.items():
        lines.append(f"{segment} {origin} {label} {fmt(values)}")
    lines.append("入塘与捕获估值未计入直接奖励。")
    return "\n".join(lines)


BENEFITS = ("discount", "refund", "price", "floor", "bonus", "premium", "quantity",
            "penalty", "extra", "quality", "reroll", "bait", "rod", "retry_hit", "upgrade", "breakthrough")


def allocate(total, weights):
    if not weights or not total:
        return {}
    denominator = sum(weights.values())
    exact = {k: v * total / denominator for k, v in weights.items()}
    shares = {k: int(v) for k, v in exact.items()}
    order = sorted(weights, key=lambda k: shares[k] - exact[k])
    for k in order[:int(total) - sum(shares.values())]:
        shares[k] += 1
    return shares


def fishing_parts(card, metrics, prices):
    """按最大余数分配入塘加价，整卡金额只在主汇总记一次。"""
    effects = card["effects"]
    shares = allocate(metrics.get("price"), prices)

    def split(metric, fields):
        weights = {e["id"]: sum(e["params"].get(k, 0) for k in fields) for e in effects}
        return allocate(metrics.get(metric), {k: v for k, v in weights.items() if v > 0})

    discounts = split("discount", ["cost_discount"])
    fields = ["empty_refund"] if metrics.get("empty") else []
    if metrics.get("low"):
        fields.extend(["low_fish_refund", "ordinary_refund"])
    if metrics.get("fate"):
        fields.append("fate_refund")
    refunds = split("refund", fields)
    allocations = {}
    for metric, field in (("bait", "bait_preserve_chance"), ("rod", "rod_preserve_chance"),
                          ("retry", "empty_retry_chance"), ("upgrade", "upgrade_strength"),
                          ("breakthrough", "break_bonus")):
        if metrics.get(metric):
            allocations[metric] = split(metric, [field])
    if metrics.get("quality"):
        fields = ["quality_extra_chance"]
        if metrics.get("quality_rare"):
            fields.append("rare_quality_chance")
        if metrics.get("quality_fate"):
            fields.append("fate_quality_chance")
        allocations["quality"] = split("quality", fields)
    if metrics.get("reroll"):
        field = "low_value_reroll_chance" if metrics.get("low_reroll") else "species_reroll_chance"
        allocations["reroll"] = split("reroll", [field])
    floor = max(effects, key=lambda e: e["params"].get("value_floor_multiple", 0), default={})
    parts = []
    for e in effects:
        key = e["id"]
        if EFFECTS.get(key, {}).get("operation") != "fishing":
            continue
        values = {"eligible": 1, "price": shares.get(key, 0),
                  "discount": discounts.get(key, 0), "refund": refunds.get(key, 0)}
        if e is floor:
            values["floor"] = metrics.get("floor", 0)
        if "premium_chance" in e["params"]:
            for field in ("premium", "expected", "condition"):
                values[field] = metrics.get(field, 0)
        for field, attributed in allocations.items():
            values[field] = attributed.get(key, 0)
        if values.get("retry"):
            values["retry_hit"] = metrics.get("retry_hit", 0)
        if key in prices:
            values["cap"] = metrics.get("cap", 0)
        values["trigger"] = int(bool(values.get("retry") or any(values.get(x) for x in BENEFITS)))
        parts.append((key, "赠卡" if key in card.get("gift_ids", []) else "主卡", values))
    return parts


def active_minutes(service, days, ai):
    from contextlib import closing
    from datetime import datetime
    from ..database.connections import open_database_connection
    now = service._now()
    start = datetime.combine(date.fromisoformat(service.get_game_day()), datetime.min.time(),
                             tzinfo=now.tzinfo).replace(hour=service.daily_reset_hour)
    start -= timedelta(days=days - 1)
    with closing(open_database_connection(service.repository.db_path, foreign_keys=False)) as conn:
        intervals = conn.execute("""SELECT p.* FROM hextech_active_periods p
            JOIN users u ON p.actor=u.user_id WHERE COALESCE(u.is_ai,0)=?
            AND COALESCE(u.is_system,0)=0 AND (ended IS NULL OR ended>=?)""",
                                 (int(ai), start.isoformat())).fetchall()
    for row in intervals:
        cursor = max(start, service._now(datetime.fromisoformat(row["started"])))
        end = min(now, service._now(datetime.fromisoformat(row["ended"]))) if row["ended"] else now
        while cursor < end:
            boundary = cursor.replace(hour=service.daily_reset_hour, minute=0, second=0, microsecond=0)
            if boundary <= cursor:
                boundary += timedelta(days=1)
            stop = min(boundary, end)
            yield row, service.get_game_day(cursor), (stop-cursor).total_seconds()/60
            cursor = stop


def admin_rows(service, filters):
    import math
    days = int(filters.get("days", 7)) if filters.get("days") in ("1", "7", "30") else 7
    groups = defaultdict(lambda: defaultdict(Counter))
    for row in query(service, days, ai=filters.get("actor") == "AI"):
        tier = TIER_LABELS.get(row["tier"], "")
        if filters.get("tier") and filters["tier"] != tier:
            continue
        if any(filters.get(k) and filters[k] != str(row[k])
               for k in ("version", "zone", "effect", "mode", "source")):
            continue
        key = (row["day"], row["version"], tier, row["zone"], row["mode"],
               row["source"], row["effect"] or "整卡")
        groups[key][row["actor"]][row["metric"]] += row["amount"]
    if (not any(filters.get(k) for k in ("zone", "effect"))
            and filters.get("source") in (None, "", "整卡")
            and filters.get("mode") in (None, "", "生效")):
        for row, day, minutes in active_minutes(service, days, filters.get("actor") == "AI"):
            tier = TIER_LABELS.get(row["tier"], "")
            if filters.get("tier") and filters["tier"] != tier:
                continue
            if filters.get("version") and filters["version"] != str(row["version"]):
                continue
            key = (day, row["version"], tier, "", "生效", "整卡", "整卡")
            groups[key][row["actor"]]["minutes"] += minutes
    columns = ["日期", "版本", "品质", "鱼区", "模式", "来源", "词条", "人数", "人均生效分钟", "零收益占比", "触发率",
               "选取率", "每百竿到账", "每千竿期望", "高级货币P50", "高级货币P95", *LABELS.values()]
    rows = []
    for key, players in groups.items():
        totals = Counter()
        for values in players.values():
            totals.update(values)
        amounts = sorted(v["premium"] for v in players.values())
        casts = totals["casts"] or (totals["eligible"] if key[4] in ("手动", "自动") else 0)
        zero = sum(not any(v[k] for k in BENEFITS) for v in players.values())
        rows.append([*key, len(players),
                     round(totals["minutes"]/len(players), 2) if key[4] == "生效" else "—",
                     format(zero/len(players), ".1%") if totals["eligible"] or casts else "—",
                     format(totals["trigger"]/totals["eligible"], ".1%") if totals["eligible"] else "—",
                     format(totals["chosen"]/totals["shown"], ".1%") if totals["shown"] else "—",
                     round(100*totals["premium"]/casts, 4) if casts else "—",
                     round(1000*totals["expected"]/casts, 4) if casts else "—",
                     amounts[math.ceil(len(amounts)*.5)-1], amounts[math.ceil(len(amounts)*.95)-1],
                     *(round(totals[k], 5) for k in LABELS)])
    return columns, rows
