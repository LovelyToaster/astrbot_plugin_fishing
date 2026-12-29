"""预览并事务化提交钓鱼后台的运营变更。"""

import json
import math
import re
import time
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict
from datetime import datetime, timedelta
from uuid import uuid4

from astrbot.api import logger

from ..database.connection_manager import write_transaction
from ..database.connections import open_database_connection
from ..utils import as_game_time, get_now


OPERATION_SCOPES = {
    "gacha.update_price": "values:write",
    "gacha.update_weights": "values:write",
    "fish.update_value": "values:write",
    "event.create_draft": "events:write",
    "event.update_draft": "events:write",
    "event.publish": "events:publish",
    "event.disable": "events:publish",
}

EVENT_FIELDS = frozenset({
    "name", "event_key", "event_tag", "banner_text", "description", "start_time",
    "end_time", "event_zone_id", "global_drop_enabled", "global_drop_fish_ids",
    "global_drop_zones", "global_drop_weight_multiplier", "rarity_boost", "coins_multiplier",
})
EVENT_KEY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")
CHANGE_TTL = 900
SQLITE_MAX_INTEGER = (1 << 63) - 1


class OperationsError(ValueError):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


def _invalid(message):
    return OperationsError(422, "invalid_input", message)


def _missing():
    return OperationsError(404, "not_found", "未找到目标对象。")


def _conflict():
    return OperationsError(409, "stale_change", "目标配置、活动状态或关联数据已变化，请重新预览。")


def _integer(value, name, minimum=0):
    if type(value) is not int or not minimum <= value <= SQLITE_MAX_INTEGER:
        raise _invalid(f"{name} 必须是大于等于 {minimum} 的整数。")
    return value


def _object(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or set(required) - set(value):
        raise _invalid("缺少必填字段，或包含不支持的字段。")
    return value


def _ids(value, name):
    if not isinstance(value, list):
        raise _invalid(f"{name} 必须为 ID 数组。")
    return sorted({_integer(item, name, 1) for item in value})


def _number(value, name, *, positive=False):
    if type(value) not in (int, float) or abs(value) > 1e6 or not math.isfinite(value):
        raise _invalid(f"{name} 必须是有限数值，绝对值最多为 1000000。")
    if value < 0 or (positive and value == 0):
        raise _invalid(f"{name} 超出允许范围。")
    return float(value)


def _timestamp(value, name):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError
        # 活动仓储按整秒持久化，预览采用相同精度。
        return as_game_time(parsed).isoformat(timespec="seconds")
    except (AttributeError, OverflowError, ValueError):
        raise _invalid(f"{name} 必须是含时区偏移的 ISO 8601 时间。") from None


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def _event_view(event):
    data = event.to_dict()
    for name in ("start_time", "end_time", "created_at"):
        value = getattr(event, name)
        data[name] = as_game_time(value).isoformat(timespec="seconds") if value else None
    data.pop("is_currently_active")
    return data


def _event_status(data, now):
    if data["is_draft"]:
        return "draft"
    if not data["is_enabled"]:
        return "disabled"
    if data["start_time"] and now < as_game_time(data["start_time"]):
        return "scheduled"
    if data["end_time"] and now > as_game_time(data["end_time"]):
        return "ended"
    return "active"


class AdminOperationsService:
    def __init__(self, db_path, templates, gacha, festivals, zones):
        self.db_path = db_path
        self.templates = templates
        self.gacha = gacha
        self.festivals = festivals
        self.zones = zones

    def _connection(self):
        return closing(open_database_connection(self.db_path))

    def list_resources(self, resource):
        if resource == "events":
            now = get_now()
            return [
                dict(data, status=_event_status(data, now))
                for data in map(_event_view, self.festivals.festival_repo.get_all_events())
            ]
        if resource == "fish":
            return [asdict(fish) for fish in self.templates.get_all_fish()]
        if resource == "pools":
            return [
                dict(self._price_view(pool), name=pool.name, gacha_pool_id=pool.gacha_pool_id)
                for pool in self.templates.get_all_gacha_pools()
            ]
        if resource == "zones":
            return self.zones.get_all_zones()
        raise _missing()

    def detail(self, resource, target_id):
        _integer(target_id, "目标 ID", 1)
        with self._connection() as conn:
            if resource == "events":
                event = self.festivals.festival_repo.get_event_by_id(target_id, conn=conn)
                if event is None:
                    raise _missing()
                data = _event_view(event)
                return dict(data, status=_event_status(data, get_now()), editable_fields=sorted(EVENT_FIELDS))
            if resource == "fish":
                fish = self._fish(target_id, conn)
                return dict(fish, editable_fields=["base_value"])
            if resource == "pools":
                pool = self._pool(target_id)
                return dict(
                    asdict(pool), price=self._price_view(pool),
                    base_odds=self._base_odds(pool), editable_fields=["currency", "amount", "weights"],
                )
        raise _missing()

    @staticmethod
    def _price_view(pool):
        return {
            "cost_coins": pool.cost_coins,
            "cost_premium_currency": pool.cost_premium_currency,
            "free": not (pool.cost_coins or pool.cost_premium_currency),
        }

    def _pool(self, pool_id):
        pool = self.templates.gacha_repo.get_pool_by_id(pool_id)
        if pool is None:
            raise _missing()
        pool.items.sort(key=lambda item: item.gacha_pool_item_id)
        return pool

    def _fish(self, fish_id, conn):
        fish = self.templates.item_template_repo.get_fish_by_id(fish_id, conn=conn)
        if fish is None:
            raise _missing()
        return asdict(fish)

    def _base_odds(self, pool, weights=None):
        weights = weights or {}
        items = []
        stars = defaultdict(int)
        total = 0
        cache = {}
        for item in pool.items:
            template = self.gacha._get_template(item.item_type, item.item_id, cache)
            eligible = item.item_type == "coins" or template is not None
            weight = weights.get(str(item.gacha_pool_item_id), item.weight)
            draw_weight = max(0, weight or 0)
            rarity = self.gacha._get_item_rarity(item, cache)
            items.append({
                "id": item.gacha_pool_item_id, "item_type": item.item_type, "item_id": item.item_id,
                "name": getattr(template, "name", None), "weight": weight,
                "rarity": rarity, "eligible": eligible, "draw_weight": draw_weight,
            })
            stars[rarity] += draw_weight
            total += draw_weight
        for item in items:
            item["probability"] = item["draw_weight"] / total if total else 0
        return {
            "items": items, "total_weight": total,
            "by_rarity": {str(star): weight / total if total else 0 for star, weight in stars.items()},
        }

    def _number_preview(self, conn, operation, target_id, fields):
        if operation == "fish.update_value":
            _object(fields, {"base_value"}, {"base_value"})
            fish = self._fish(target_id, conn)
            value = _integer(fields["base_value"], "base_value")
            return {
                "before": fish, "after": dict(fish, base_value=value),
                "warnings": ["影响新鱼获估值，已有库存优先使用记录的结算单价。"],
            }

        pool = self._pool(target_id)
        if operation == "gacha.update_price":
            _object(fields, {"currency", "amount"}, {"currency", "amount"})
            currency = fields["currency"]
            if currency not in ("coins", "premium"):
                raise _invalid("currency 必须为 coins 或 premium。")
            amount = _integer(fields["amount"], "amount")
            return {
                "before": self._price_view(pool),
                "after": {
                    "cost_coins": amount if currency == "coins" else 0,
                    "cost_premium_currency": amount if currency == "premium" else 0,
                    "free": amount == 0,
                },
                "pool": {key: value for key, value in asdict(pool).items() if key != "items"},
                "warnings": ["两种币价为零时，该卡池将参与现有免费池判定。"] if amount == 0 else [],
            }

        _object(fields, {"weights"}, {"weights"})
        weights = fields["weights"]
        before = self._base_odds(pool)
        valid = {str(item["id"]) for item in before["items"] if item["eligible"]}
        if not isinstance(weights, dict) or not weights or set(weights) - valid:
            raise _invalid("weights 必须以当前卡池的有效奖品条目 ID 为键。")
        for item_id, weight in weights.items():
            _integer(weight, f"条目 {item_id} 的权重", 1)
        after = self._base_odds(pool, weights)
        return {
            "before": before, "after": after,
            "warnings": ["概率仅按基础池权重计算，保底与个人定向加成另行结算。"],
        }

    def _event_fields(self, fields):
        fields = dict(fields)
        for name, limit in (("name", 120), ("banner_text", 240), ("description", 4000)):
            text = fields.get(name, "")
            if not isinstance(text, str) or len(text.strip()) > limit or (name == "name" and not text.strip()):
                raise _invalid(f"{name} 内容无效或超出长度限制。")
            fields[name] = text.strip()
        for name in ("event_key", "event_tag"):
            text = fields.get(name, fields.get("event_key"))
            if not isinstance(text, str) or not EVENT_KEY.fullmatch(text):
                raise _invalid(f"{name} 需要 1 至 64 位字母、数字、横线或下划线，并以字母或数字开头。")
            fields[name] = text
        for name in ("start_time", "end_time"):
            fields[name] = _timestamp(fields.get(name), name)
        if fields["start_time"] >= fields["end_time"]:
            raise _invalid("活动结束时间必须晚于开始时间。")
        if type(fields.get("global_drop_enabled", False)) is not bool:
            raise _invalid("global_drop_enabled 必须是布尔值。")
        fields.setdefault("global_drop_enabled", False)
        for name in ("global_drop_fish_ids", "global_drop_zones"):
            fields[name] = _ids(fields.get(name, []), name)
        if fields["global_drop_enabled"] and not fields["global_drop_fish_ids"]:
            raise _invalid("启用混入掉落时至少选择一种鱼。")
        if not fields["global_drop_enabled"] and fields["global_drop_fish_ids"]:
            raise _invalid("指定混入鱼类时需要开启混入掉落。")
        zone_id = fields.get("event_zone_id")
        fields["event_zone_id"] = _integer(zone_id, "event_zone_id", 1) if zone_id is not None else None
        for name, default in (
            ("coins_multiplier", 1), ("rarity_boost", 0), ("global_drop_weight_multiplier", 1),
        ):
            fields[name] = _number(fields.get(name, default), name, positive=name != "rarity_boost")
        return fields

    def _event_impact(self, conn, config, events):
        zone_id = config["event_zone_id"]
        zone_ids = set(config["global_drop_zones"])
        fish_ids = set(config["global_drop_fish_ids"])
        available_zones = {zone["id"]: zone for zone in self.zones.get_all_zones()}
        references = zone_ids | ({zone_id} if zone_id else set())
        if references - available_zones.keys():
            raise _invalid("指定的鱼区不存在。")
        if not fish_ids.issubset({row["fish_id"] for row in conn.execute("SELECT fish_id FROM fish")}):
            raise _invalid("指定的鱼类不存在。")

        fish_ids.update(
            row["fish_id"] for row in conn.execute(
                "SELECT fish_id FROM fish WHERE is_event_only = 1 AND event_id = ?",
                (config.get("event_id"),),
            )
        )
        fish = [self._fish(fish_id, conn) for fish_id in sorted(fish_ids)]
        zones = set(references)
        if fish and not zone_ids:
            zones.update(available_zones)
        checked = zone_ids or set(available_zones)
        warnings = self.festivals.check_zone_availability(
            [available_zones[value] for value in sorted(checked)], fish,
        )
        if config["event_zone_id"] and config["is_draft"]:
            warnings.append("发布后，专属鱼区将按现有活动开放规则限制进入。")
        return {
            "fish": fish,
            "zones": [available_zones[value] for value in sorted(zones)],
            "multiplier_scope": "all_zones",
            "multiplier_windows": self._overlaps(config, events),
        }, warnings

    @staticmethod
    def _overlaps(config, events):
        start = as_game_time(config["start_time"])
        end = as_game_time(config["end_time"])
        # 结算时间窗包含结束秒。扫描每个活动切换点以显示实际叠加值。
        overlaps = []
        boundaries = {start}
        for event in events:
            if event.event_id == config.get("event_id") or event.is_draft or not event.is_enabled:
                continue
            left = max(start, as_game_time(event.start_time) if event.start_time else start)
            right = min(end, as_game_time(event.end_time) if event.end_time else end)
            if left <= right:
                overlaps.append((event, left, right))
                boundaries.add(left)
                if right < end:
                    boundaries.add(right + timedelta(seconds=1))
        windows = []
        ordered = sorted(boundaries)
        for index, boundary in enumerate(ordered):
            active = [event for event, left, right in overlaps if left <= boundary <= right]
            coins = config["coins_multiplier"]
            rarity = config["rarity_boost"]
            for event in active:
                coins *= event.coins_multiplier if event.coins_multiplier > 0 else 1
                rarity += event.rarity_boost
            if not math.isfinite(coins) or not math.isfinite(rarity):
                raise _invalid("叠加后的活动倍率超出可用范围。")
            right = ordered[index + 1] - timedelta(seconds=1) if index + 1 < len(ordered) else end
            windows.append({
                "start_time": boundary.isoformat(), "end_time": right.isoformat(),
                "event_ids": sorted(event.event_id for event in active),
                "coins_multiplier": coins, "rarity_boost": rarity,
            })
        return windows

    def _event_preview(self, conn, operation, target_id, fields):
        repo = self.festivals.festival_repo
        event = repo.get_event_by_id(target_id, conn=conn) if target_id is not None else None
        if target_id is not None and event is None:
            raise _missing()
        before = _event_view(event) if event is not None else None
        if operation == "event.disable":
            _object(fields, ())
            return {"before": before, "after": dict(before, is_enabled=False), "warnings": []}

        if operation == "event.publish":
            _object(fields, ())
            after = dict(before, is_enabled=True, is_draft=False)
        else:
            _object(fields, EVENT_FIELDS)
            if event and not event.is_draft:
                raise OperationsError(409, "invalid_state", "只能通过草稿编辑操作修改活动配置。")
            after = {name: before[name] for name in EVENT_FIELDS} if before else {}
            after.update(fields)
            after.update(is_enabled=False, is_draft=True)

        validated = self._event_fields({name: after[name] for name in EVENT_FIELDS if name in after})
        after.update(validated, event_id=target_id)
        if operation == "event.publish" and as_game_time(after["end_time"]) <= get_now():
            raise OperationsError(409, "invalid_state", "活动结束时间已过。")
        events = repo.get_all_events()
        if any(other.event_id != target_id and other.event_key == after["event_key"] for other in events):
            raise OperationsError(409, "duplicate_event", "活动标识已经存在。")
        impact, warnings = self._event_impact(conn, after, events)
        return {"before": before, "after": after, "impact_if_enabled": impact, "warnings": warnings}

    def _preview(self, conn, operation, target_id, fields):
        if operation.startswith("event."):
            return self._event_preview(conn, operation, target_id, fields)
        return self._number_preview(conn, operation, target_id, fields)

    @staticmethod
    def _authorize(operation, scopes):
        if not isinstance(operation, str) or operation not in OPERATION_SCOPES:
            raise _invalid("不支持的操作类型。")
        if OPERATION_SCOPES[operation] not in scopes:
            raise OperationsError(403, "forbidden", "令牌缺少该操作权限。")

    def preview(self, actor, scopes, payload):
        _object(payload, {"operation", "target_id", "fields"}, {"operation", "fields"})
        operation = payload["operation"]
        self._authorize(operation, scopes)
        fields = payload["fields"]
        target_id = payload.get("target_id")
        if operation == "event.create_draft":
            if target_id is not None:
                raise _invalid("创建活动草稿无需传入 target_id。")
        else:
            _integer(target_id, "target_id", 1)
        change_id = uuid4().hex
        now = int(time.time())
        with self._connection() as conn, write_transaction(conn):
            preview = self._preview(conn, operation, target_id, fields)
            conn.execute(
                "DELETE FROM admin_operation_changes WHERE receipt IS NULL AND expires_at < ?",
                (now - 86400,),
            )
            conn.execute("""
                INSERT INTO admin_operation_changes
                    (change_id, actor, operation, target_id, fields, preview, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (change_id, actor, operation, target_id, _encoded(fields), _encoded(preview), now + CHANGE_TTL),
            )
        return dict(preview, change_id=change_id, operation=operation, expires_at=now + CHANGE_TTL)

    @staticmethod
    def _change(conn, actor, change_id):
        row = conn.execute(
            "SELECT * FROM admin_operation_changes WHERE change_id = ? AND actor = ?",
            (change_id, actor),
        ).fetchone()
        if row is None:
            raise _missing()
        return row

    def get_change(self, actor, change_id):
        with self._connection() as conn:
            row = self._change(conn, actor, change_id)
            if row["receipt"]:
                return self._receipt(row["receipt"])
            status = "expired" if row["expires_at"] <= time.time() else "previewed"
            return dict(
                json.loads(row["preview"]), change_id=change_id, operation=row["operation"],
                expires_at=row["expires_at"], status=status,
            )

    @staticmethod
    def _receipt(raw):
        receipt = json.loads(raw)
        if receipt["operation"].startswith("event."):
            receipt["status_at_apply"] = _event_status(
                receipt["after"], as_game_time(receipt["applied_at"])
            )
        return receipt

    def _write(self, conn, operation, target_id, fields, preview):
        after = preview["after"]
        gacha_repo = self.templates.gacha_repo
        festival_repo = self.festivals.festival_repo
        if operation == "gacha.update_price":
            gacha_repo.update_pool_price(
                target_id, after["cost_coins"], after["cost_premium_currency"], conn=conn,
            )
        elif operation == "gacha.update_weights":
            for item_id, weight in fields["weights"].items():
                gacha_repo.update_pool_item(int(item_id), {"weight": weight}, conn=conn)
        elif operation == "fish.update_value":
            self.templates.item_template_repo.update_fish_base_value(target_id, after["base_value"], conn=conn)
        else:
            if operation == "event.create_draft":
                target_id = festival_repo.create_event(after, conn=conn, draft=True)
            elif operation == "event.update_draft":
                festival_repo.update_event(target_id, after, conn=conn)
            else:
                publish = operation == "event.publish"
                festival_repo.toggle_event(target_id, publish, conn=conn, publish_draft=publish)
            after = _event_view(festival_repo.get_event_by_id(target_id, conn=conn))
        return target_id, after

    def apply(self, actor, scopes, change_id):
        publication = None
        with self._connection() as conn, write_transaction(conn):
            row = self._change(conn, actor, change_id)
            operation = row["operation"]
            self._authorize(operation, scopes)
            if row["receipt"]:
                receipt = json.loads(row["receipt"])
            else:
                receipt = self._commit_preview(conn, row)
                if operation == "event.publish":
                    publication = self.festivals.festival_repo.claim_first_publication(receipt["target_id"], conn=conn)

        if receipt["runtime_refresh"] == "completed":
            return self._receipt(_encoded(receipt))
        refreshed = self._refresh_runtime(receipt)
        if publication is not None:
            self.festivals.notify_publication(publication)
        return refreshed

    def _commit_preview(self, conn, row):
        if row["expires_at"] <= time.time():
            raise OperationsError(410, "expired", "预览已过期，请重新预览。")
        operation, change_id = row["operation"], row["change_id"]
        fields = json.loads(row["fields"])
        try:
            preview = self._preview(conn, operation, row["target_id"], fields)
        except OperationsError:
            raise _conflict() from None
        if _encoded(preview) != row["preview"]:
            raise _conflict()
        target_id, after = self._write(conn, operation, row["target_id"], fields, preview)
        receipt = {
            "change_id": change_id, "actor": row["actor"], "operation": operation, "target_id": target_id,
            "before": preview["before"], "after": after, "applied_at": get_now().isoformat(),
            "warnings": preview["warnings"], "runtime_refresh": "pending",
        }
        conn.execute(
            "UPDATE admin_operation_changes SET receipt = ? WHERE change_id = ?", (_encoded(receipt), change_id),
        )
        return receipt

    def _refresh_runtime(self, receipt):
        operation, target_id = receipt["operation"], receipt["target_id"]
        change_id = receipt["change_id"]
        try:
            if operation == "fish.update_value":
                self.templates.item_template_repo.invalidate_fish_cache()
            elif operation == "gacha.update_weights":
                self.templates._reconcile_gacha_ups(only_pool_id=target_id, raise_on_error=True)
            elif operation.startswith("event."):
                self.festivals.refresh_after_change(raise_on_error=True)
            completed = dict(receipt, runtime_refresh="completed")
            with self._connection() as conn, write_transaction(conn):
                conn.execute(
                    "UPDATE admin_operation_changes SET receipt = ? WHERE change_id = ?",
                    (_encoded(completed), change_id),
                )
            receipt = completed
        except Exception:
            logger.error(f"运营变更 {change_id} 已保存，运行态刷新待核验。", exc_info=True)
        return self._receipt(_encoded(receipt))
