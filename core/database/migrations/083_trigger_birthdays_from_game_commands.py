"""把按群定时的生日安排迁移为按玩家登记，保留历史与奖励流水。"""


def up(cursor):
    cursor.execute("""
        CREATE TABLE birthday_profiles (
            user_id TEXT PRIMARY KEY,
            month INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
            day INTEGER NOT NULL CHECK (day BETWEEN 1 AND 31),
            greeting TEXT NOT NULL,
            enabled INTEGER NOT NULL CHECK (enabled IN (0, 1))
        )
    """)
    cursor.execute("""
        INSERT INTO birthday_profiles
        SELECT user_id, month, day, greeting, enabled
        FROM (
            SELECT s.*, ROW_NUMBER() OVER (
                PARTITION BY user_id ORDER BY enabled DESC, effective_at DESC, id DESC
            ) AS choice
            FROM birthday_schedules s
        )
        WHERE choice = 1
    """)
    cursor.execute("ALTER TABLE birthday_batches RENAME TO birthday_batches_082")
    cursor.execute("ALTER TABLE birthday_occurrences RENAME TO birthday_occurrences_082")
    cursor.execute("ALTER TABLE birthday_reward_ledger RENAME TO birthday_reward_ledger_082")
    cursor.execute("""
        CREATE TABLE birthday_batches (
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
            from_game_command INTEGER NOT NULL DEFAULT 0
        )
    """)
    cursor.execute("""
        INSERT INTO birthday_batches
        SELECT id, origin, scheduled_at, expires_at, coins, premium,
               CASE WHEN status = 'ready' THEN 'expired' ELSE status END,
               attempts, next_attempt, sending_until,
               CASE WHEN status = 'ready' THEN '旧定时任务已取消' ELSE error END, 0
        FROM birthday_batches_082
    """)
    cursor.execute("""
        CREATE TABLE birthday_occurrences (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES birthday_batches(id),
            schedule_id INTEGER REFERENCES birthday_schedules(id),
            birthday_year INTEGER NOT NULL,
            qq_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            greeting TEXT NOT NULL,
            reward_status TEXT NOT NULL DEFAULT 'pending',
            reward_error TEXT NOT NULL DEFAULT '',
            UNIQUE (schedule_id, birthday_year)
        )
    """)
    cursor.execute("INSERT INTO birthday_occurrences SELECT * FROM birthday_occurrences_082")
    cursor.execute("""
        CREATE TABLE birthday_reward_ledger (
            user_id TEXT NOT NULL,
            birthday_year INTEGER NOT NULL,
            occurrence_id INTEGER NOT NULL UNIQUE REFERENCES birthday_occurrences(id),
            coins INTEGER NOT NULL,
            premium INTEGER NOT NULL,
            awarded_at TEXT NOT NULL,
            PRIMARY KEY (user_id, birthday_year)
        )
    """)
    cursor.execute("INSERT INTO birthday_reward_ledger SELECT * FROM birthday_reward_ledger_082")
    cursor.execute("DROP TABLE birthday_reward_ledger_082")
    cursor.execute("DROP TABLE birthday_occurrences_082")
    cursor.execute("DROP TABLE birthday_batches_082")
    cursor.execute("""
        CREATE UNIQUE INDEX idx_birthday_command_year
        ON birthday_occurrences (user_id, birthday_year) WHERE schedule_id IS NULL
    """)
    cursor.execute("""
        CREATE INDEX idx_birthday_batches_ready
        ON birthday_batches (next_attempt) WHERE status = 'ready'
    """)
    cursor.execute("""
        CREATE INDEX idx_birthday_occurrences_batch ON birthday_occurrences (batch_id)
    """)
