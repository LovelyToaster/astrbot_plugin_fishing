"""海克斯日汇总与结算去重。"""


def up(cursor):
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS hextech_stats (
            actor TEXT NOT NULL, day TEXT NOT NULL, segment TEXT NOT NULL,
            version INTEGER NOT NULL, tier TEXT NOT NULL, zone TEXT NOT NULL,
            mode TEXT NOT NULL, effect TEXT NOT NULL, source TEXT NOT NULL,
            metric TEXT NOT NULL, amount REAL NOT NULL,
            PRIMARY KEY(actor,day,segment,version,tier,zone,mode,effect,source,metric)
        ) WITHOUT ROWID
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS hextech_stats_day ON hextech_stats(day)")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS hextech_stats_keys (
            actor TEXT NOT NULL, operation TEXT NOT NULL, event TEXT NOT NULL,
            day TEXT NOT NULL, PRIMARY KEY(actor,operation,event)
        ) WITHOUT ROWID
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS hextech_keys_day ON hextech_stats_keys(day)")

    cursor.execute("""CREATE TABLE IF NOT EXISTS hextech_active_periods (
        actor TEXT NOT NULL, started TEXT NOT NULL, ended TEXT,
        tier TEXT NOT NULL, version INTEGER NOT NULL,
        PRIMARY KEY(actor, started)) WITHOUT ROWID""")
    cursor.execute("CREATE INDEX IF NOT EXISTS hextech_period_end ON hextech_active_periods(ended)")
