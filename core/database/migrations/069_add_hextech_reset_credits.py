"""Persist voluntary Hextech reset credits and their audit trail."""


def up(cursor):
    cursor.execute("""CREATE TABLE IF NOT EXISTS hextech_reset_balances (
        actor_id TEXT PRIMARY KEY, balance INTEGER NOT NULL DEFAULT 0
        CHECK(typeof(balance) = 'integer' AND balance >= 0))""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS hextech_reset_ledger (
        id INTEGER PRIMARY KEY, batch_id TEXT NOT NULL, actor_id TEXT NOT NULL,
        operator_id TEXT NOT NULL, delta INTEGER NOT NULL, reason TEXT NOT NULL,
        game_day TEXT, created_at TEXT NOT NULL, UNIQUE(batch_id, actor_id))""")
    cursor.execute("""CREATE INDEX IF NOT EXISTS idx_hextech_reset_actor_time
        ON hextech_reset_ledger(actor_id, created_at)""")


def down(cursor):
    raise NotImplementedError("Reset credits and their ledger must be preserved")
