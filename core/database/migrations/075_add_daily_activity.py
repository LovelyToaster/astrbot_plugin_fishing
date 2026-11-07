"""Persistent daily activity progress, rewards, and pending notices."""


def up(cursor):
    cursor.execute("""CREATE TABLE IF NOT EXISTS daily_activity_days (
        user_id TEXT NOT NULL, activity_date TEXT NOT NULL, snapshot TEXT NOT NULL,
        PRIMARY KEY (user_id, activity_date),
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS daily_activity_progress (
        user_id TEXT NOT NULL, activity_date TEXT NOT NULL, metric TEXT NOT NULL,
        value INTEGER NOT NULL CHECK(value >= 0),
        PRIMARY KEY (user_id, activity_date, metric),
        FOREIGN KEY (user_id, activity_date) REFERENCES daily_activity_days(user_id, activity_date) ON DELETE CASCADE
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS daily_activity_events (
        user_id TEXT NOT NULL, event_type TEXT NOT NULL, event_id TEXT NOT NULL,
        activity_date TEXT NOT NULL,
        PRIMARY KEY (user_id, event_type, event_id),
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS daily_activity_claims (
        user_id TEXT NOT NULL, activity_date TEXT NOT NULL, tier_id INTEGER NOT NULL,
        coins INTEGER NOT NULL, premium_currency INTEGER NOT NULL, claimed_at TEXT NOT NULL,
        PRIMARY KEY (user_id, activity_date, tier_id),
        FOREIGN KEY (user_id, activity_date) REFERENCES daily_activity_days(user_id, activity_date) ON DELETE CASCADE
    )""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS daily_activity_notices (
        user_id TEXT NOT NULL, activity_date TEXT NOT NULL, sent_at TEXT,
        PRIMARY KEY (user_id, activity_date),
        FOREIGN KEY (user_id, activity_date) REFERENCES daily_activity_days(user_id, activity_date) ON DELETE CASCADE
    )""")


def down(cursor):
    raise NotImplementedError("Daily activity and reward history must be preserved")
