"""保存生日安排、发送批次和年度奖励流水。"""


def up(cursor):
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS birthday_rewards (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            coins INTEGER NOT NULL CHECK (coins >= 0),
            premium INTEGER NOT NULL CHECK (premium >= 0),
            CHECK (coins > 0 OR premium > 0)
        )
    """)
    cursor.execute("INSERT OR IGNORE INTO birthday_rewards VALUES (1, 50000, 30)")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS birthday_schedules (
            id INTEGER PRIMARY KEY,
            origin TEXT NOT NULL,
            qq_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            month INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
            day INTEGER NOT NULL CHECK (day BETWEEN 1 AND 31),
            send_time TEXT NOT NULL,
            greeting TEXT NOT NULL,
            enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
            effective_at TEXT NOT NULL,
            UNIQUE (origin, user_id)
        )
    """)
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_birthday_schedules_due
        ON birthday_schedules (month, day) WHERE enabled = 1
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS birthday_batches (
            id INTEGER PRIMARY KEY,
            origin TEXT NOT NULL,
            scheduled_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            coins INTEGER NOT NULL,
            premium INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'ready',
            attempts INTEGER NOT NULL DEFAULT 0,
            next_attempt TEXT NOT NULL,
            sending_until TEXT,
            error TEXT NOT NULL DEFAULT '',
            UNIQUE (origin, scheduled_at)
        )
    """)
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_birthday_batches_ready
        ON birthday_batches (next_attempt) WHERE status = 'ready'
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS birthday_occurrences (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES birthday_batches(id),
            schedule_id INTEGER NOT NULL REFERENCES birthday_schedules(id),
            birthday_year INTEGER NOT NULL,
            qq_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            greeting TEXT NOT NULL,
            reward_status TEXT NOT NULL DEFAULT 'pending',
            reward_error TEXT NOT NULL DEFAULT '',
            UNIQUE (schedule_id, birthday_year)
        )
    """)
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_birthday_occurrences_batch
        ON birthday_occurrences (batch_id)
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS birthday_reward_ledger (
            user_id TEXT NOT NULL,
            birthday_year INTEGER NOT NULL,
            occurrence_id INTEGER NOT NULL UNIQUE REFERENCES birthday_occurrences(id),
            coins INTEGER NOT NULL,
            premium INTEGER NOT NULL,
            awarded_at TEXT NOT NULL,
            PRIMARY KEY (user_id, birthday_year)
        )
    """)


def down(cursor):
    cursor.execute("DROP TABLE IF EXISTS birthday_reward_ledger")
    cursor.execute("DROP TABLE IF EXISTS birthday_occurrences")
    cursor.execute("DROP TABLE IF EXISTS birthday_batches")
    cursor.execute("DROP TABLE IF EXISTS birthday_schedules")
    cursor.execute("DROP TABLE IF EXISTS birthday_rewards")
