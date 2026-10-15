"""Create durable sessions and idempotent settlement records for deep-sea runs."""

import sqlite3


def up(cursor: sqlite3.Cursor):
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS deep_sea_sessions (
            session_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            state_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('active', 'completed', 'returned', 'rescued', 'failed')),
            version INTEGER NOT NULL DEFAULT 0 CHECK (version >= 0),
            started_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        )
        """
    )
    cursor.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_deep_sea_one_active_session_per_user
        ON deep_sea_sessions(user_id)
        WHERE status = 'active'
        """
    )
    cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_deep_sea_sessions_user_status
        ON deep_sea_sessions(user_id, status, updated_at)
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS deep_sea_settlements (
            session_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            settlement_json TEXT NOT NULL,
            settled_at TEXT NOT NULL,
            FOREIGN KEY (session_id) REFERENCES deep_sea_sessions(session_id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        )
        """
    )
    cursor.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_deep_sea_settlements_user_time
        ON deep_sea_settlements(user_id, settled_at)
        """
    )


def down(cursor: sqlite3.Cursor):
    raise NotImplementedError("Deep-sea settlements are durable economic records")
