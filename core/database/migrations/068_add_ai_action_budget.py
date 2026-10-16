"""Durable AI spending reservations; pending work remains charged after restart."""


def up(cursor):
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS ai_action_budget (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            category TEXT NOT NULL,
            amount INTEGER NOT NULL CHECK(amount >= 0),
            budget_limit INTEGER NOT NULL CHECK(budget_limit >= 0),
            created_at REAL NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending'
        )
    """)
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_ai_budget_user_time "
                   "ON ai_action_budget(user_id, created_at)")


def down(cursor):
    raise NotImplementedError("AI budget reservations are financial history")
