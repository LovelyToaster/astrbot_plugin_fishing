"""Keep achievement payouts idempotent across retries and restarts."""


def up(cursor):
    cursor.execute("""CREATE TABLE IF NOT EXISTS achievement_reward_ledger (
        user_id TEXT NOT NULL,
        achievement_id INTEGER NOT NULL,
        reward_kind TEXT NOT NULL,
        premium_amount INTEGER NOT NULL CHECK (premium_amount >= 0),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (user_id, achievement_id, reward_kind),
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
    )""")


def down(cursor):
    raise NotImplementedError("Achievement payout history must be preserved")
