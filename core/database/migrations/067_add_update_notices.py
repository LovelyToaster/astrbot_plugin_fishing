"""Persist per-player internal release acknowledgements."""

import sqlite3


def up(cursor: sqlite3.Cursor):
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS user_update_notice (
            user_id TEXT PRIMARY KEY,
            last_notified_version TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS update_notice_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)
