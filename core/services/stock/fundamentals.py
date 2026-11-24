"""整点游戏数据聚合与虚构公司事件。"""

from datetime import datetime, timedelta, timezone
from math import exp
from statistics import mean, pstdev

from ...database.time_values import server_time_sql
from .engine import _random


# 表名、列、聚合表达式和过滤条件均由程序固定。
SOURCES = {
    "value": ("fishing_records", "timestamp", "SUM(value)", "1", 100_000),
    "fish": ("fishing_records", "timestamp", "COUNT(*)", "1", 100),
    "gear": ("gacha_records", "timestamp", "SUM(quantity)", "1", 100),
    "tax": ("taxes", "timestamp", "SUM(tax_amount)", "tax_type!='stock_sale'", 100_000),
    "loan": ("loans", "created_at", "SUM(principal)", "1", 100_000),
    "deep": ("deep_sea_settlements", "settled_at", "COUNT(*)", "1", 10),
    "volt": ("statistics_logs", "created_at", "COUNT(*)", "success=1 AND action_type IN ('steal','electric_fish')", 10),
    "luck": ("statistics_logs", "created_at", "SUM(-coin_amount)",
             """success=1 AND action_type='coin_spend' AND coin_amount<0
             AND CASE WHEN json_valid(details) THEN COALESCE(json_extract(details,'$.source'),'')
                      ELSE '' END NOT GLOB 'stock_*'""", 100_000),
}


def collect(conn, hour):
    result = {}
    end = 2440587.5 + hour / 24
    boundary = datetime.fromtimestamp(hour*3600,timezone.utc).date()
    coarse_start = (boundary-timedelta(days=1)).isoformat()
    coarse_end = (boundary+timedelta(days=2)).isoformat()
    for name, (table, column, aggregate, predicate, cap) in SOURCES.items():
        owner = "borrower_id" if name == "loan" else "user_id"
        # The refactored loan table retains the server clock. Other log writers use the game clock.
        if name == "loan":
            timestamp = server_time_sql(column)
        else:
            timestamp = f"""CASE WHEN substr({column},-1) IN ('Z','z')
                OR (length({column})>=22 AND substr({column},-6,1) IN ('+','-'))
                THEN julianday({column}) ELSE julianday({column},'-8 hours') END"""
        value = conn.execute(
            f"""SELECT COALESCE(SUM(MIN(contribution,?)),0) FROM (
                    SELECT {aggregate} AS contribution FROM {table}
                    WHERE {predicate} AND {column}>=? AND {column}<?
                      AND ({timestamp})>=? AND ({timestamp})<?
                    GROUP BY {owner}
                )""",
            (cap,coarse_start,coarse_end,end-1/24,end),
        ).fetchone()[0]
        conn.execute("INSERT INTO stock_metrics VALUES(?,?,?)", (hour,name,value))
        history = [row[0] for row in conn.execute(
            "SELECT value FROM stock_metrics WHERE metric=? AND hour>=? AND hour<? AND (?-hour)%24=0",
            (name,hour-720,hour,hour),
        )]
        average = mean(history) if len(history)>=7 else 0
        result[name] = (value-average)/max(pstdev(history),.25*average,1) if average else 0.
    return {
        "FISH":result["value"], "BAIT":result["fish"], "GEAR":result["gear"],
        "BANK":(result["tax"]+result["loan"])/2, "DEEP":result["deep"],
        "VOLT":result["volt"], "LUCK":result["luck"],
    }


PAYOUT = {"FISH": .002, "BANK": .002, "BAIT": .0005, "GEAR": .001}
SECTORS = {
    "FISH": "渔业", "BAIT": "渔业", "BANK": "金融", "LUCK": "金融",
    "GEAR": "装备", "DEEP": "冒险", "VOLT": "冒险",
}


def events(conn, symbol, slot, salt, hour, state, stock, live):
    business_hour = hour + 8
    rng = _random(salt, hour, symbol, "events")
    jump = 0.
    if (business_hour + 4) % 168 == slot*24:
        conn.execute("INSERT INTO stock_news VALUES(?,?,?,?,?)",
                     (hour,symbol,"preview","次日 20:00 发布财报。",0.))
    if (business_hour - 20) % 168 == slot*24:
        surprise = max(-2.,min(2.,rng.gauss(state.metric_ema,1.)))
        jump = surprise*.03
        detail = f"财报发布，基本面调整 {jump:+.1%}。" if live else "停机期间财报补记，分红暂停。"
        conn.execute("INSERT INTO stock_news VALUES(?,?,?,?,?)", (hour,symbol,"earnings",detail,jump))
        if live and symbol in PAYOUT:
            reserve_dividend(conn, symbol, hour, state, stock, surprise)
    prior = conn.execute(
        "SELECT 1 FROM stock_news WHERE symbol=? AND kind='shock' AND hour>? LIMIT 1",
        (symbol,hour-72),
    ).fetchone()
    if not prior and rng.random()<.0004:
        shock = rng.choice((-1,1))*rng.uniform(.08,.12)
        jump += shock
        conn.execute("INSERT INTO stock_news VALUES(?,?,?,?,?)",
                     (hour,symbol,"shock",f"突发事件，基本面调整 {shock:+.1%}。",shock))
    market = _random(salt,hour,"","shock")
    if market.random()<.0002:
        shift = market.choice((-1,1))*market.uniform(.08,.12)
        conn.execute("INSERT INTO stock_news VALUES(?,?,?,?,?)",
                     (hour,symbol,"market_shock",f"市场事件，基本面调整 {shift:+.1%}。",shift))
        jump += shift
    scheduled = conn.execute(
        "SELECT COALESCE(SUM(jump),0) FROM stock_news WHERE hour=? AND symbol=? AND kind IN ('industry','admin','festival','game')",
        (hour,symbol),
    ).fetchone()[0]
    return jump + scheduled


def schedule_sector_events(conn, salt, hour):
    sectors = {"渔业": "fishing", "金融": "finance", "装备": "gear", "冒险": "adventure"}
    for sector, key in sectors.items():
        rng = _random(salt,hour,key,"industry")
        if rng.random() >= .3/24:
            continue
        due = hour+rng.randint(2,6)
        change = rng.choice((-1,1))*rng.uniform(.02,.05)
        for symbol, board in SECTORS.items():
            if board == sector:
                conn.execute("INSERT OR IGNORE INTO stock_news VALUES(?,?,?,?,?)",
                             (due,symbol,"industry",f"{sector}板块动态，基本面调整 {change:+.1%}。",change))
                conn.execute("INSERT OR IGNORE INTO stock_news VALUES(?,?,?,?,?)",
                             (hour,symbol,"industry_preview",f"{sector}板块将在 {due-hour} 小时后发布消息。",0.))
    start = 2440587.5 + (hour-1)/24
    end = 2440587.5 + hour/24
    festivals = conn.execute(
        """SELECT name FROM festival_events WHERE is_enabled=1
           AND julianday(start_time,'-8 hours')>=? AND julianday(start_time,'-8 hours')<?
           ORDER BY id""",
        (start,end),
    ).fetchall()
    if festivals:
        title = "、".join(row[0] for row in festivals)
        for symbol in ("FISH","BAIT"):
            conn.execute("INSERT INTO stock_news VALUES(?,?,?,?,?)",
                         (hour,symbol,"festival",f"节日活动「{title}」开启，板块基本面上调 2%。",.02))


def observe_game_events(conn, hour, version, *, baseline=False):
    pools = conn.execute(
        """SELECT gacha_pool_id,name,open_until FROM gacha_pools WHERE is_limited_time=1
           AND julianday(open_until,'-8 hours')>? ORDER BY gacha_pool_id""",
        (2440587.5+hour/24,),
    )
    activity = [(f"pool:{pool_id}:{expires}", f"限时卡池「{name}」开放") for pool_id,name,expires in pools]
    if version:
        activity.append((f"version:{version}", f"游戏更新至 {version}"))
    messages = []
    for key, message in activity:
        inserted = conn.execute("INSERT OR IGNORE INTO stock_observed_game_events VALUES(?)", (key,))
        if inserted.rowcount and not baseline:
            messages.append(message)
    if messages:
        conn.execute("INSERT INTO stock_news VALUES(?,?,?,?,?)",
                     (hour,"GEAR","game","、".join(messages)+"。基本面上调 1%。",.01))


def reserve_dividend(conn, symbol, hour, state, stock, surprise):
    per_share = int(exp(state.log_anchor)*PAYOUT[symbol]*(1+.5*surprise))
    holders = conn.execute(
        "SELECT user_id,quantity FROM stock_positions WHERE symbol=? AND quantity>0 ORDER BY user_id",
        (symbol,),
    ).fetchall()
    requested = sum(row["quantity"]*per_share for row in holders)
    budget = min(requested,stock["reserve"],state.price*stock["shares"]*8//1000)
    if not budget:
        return
    total = 0
    for row in holders:
        amount = row["quantity"]*per_share*budget//requested
        if amount:
            total += amount
            conn.execute("INSERT INTO stock_dividends VALUES(?,?,?,?,0)",
                         (hour,symbol,row["user_id"],amount))
    conn.execute("UPDATE stocks SET reserve=reserve-? WHERE symbol=?", (total,symbol))
