"""Durable release notification state, independent of upstream metadata."""
from ..database.connections import open_database_connection

import sqlite3
from contextlib import closing


class SqliteUpdateNoticeRepository:
    def __init__(self, db_path):
        self.db_path = db_path

    def initialize_existing_users(self, version):
        # First installation leaves existing players unread. Upgrade the old
        # silent baseline once; never reset acknowledgements on later reloads.
        with closing(open_database_connection(self.db_path, foreign_keys=False, row_factory=None)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT value FROM update_notice_state WHERE key = 'initialized'"
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT OR IGNORE INTO user_update_notice "
                    "SELECT user_id, ? FROM users WHERE COALESCE(is_ai, 0) = 0",
                    ("0.0.0",),
                )
                conn.execute(
                    "INSERT INTO update_notice_state VALUES ('initialized', ?)",
                    (version,),
                )
            enabled = conn.execute(
                "SELECT value FROM update_notice_state WHERE key = 'first_notice_enabled'"
            ).fetchone()
            if enabled is None:
                if row is not None:
                    conn.execute(
                        "UPDATE user_update_notice SET last_notified_version = '0.0.0' "
                        "WHERE last_notified_version = ?",
                        (row[0],),
                    )
                conn.execute(
                    "INSERT INTO update_notice_state VALUES ('first_notice_enabled', '1')"
                )

    def get_version(self, user_id):
        with closing(open_database_connection(self.db_path, foreign_keys=False, row_factory=None)) as conn, conn:
            row = conn.execute(
                "SELECT last_notified_version FROM user_update_notice WHERE user_id = ?",
                (user_id,),
            ).fetchone()
            return row[0] if row else None

    def initialize_user(self, user_id, version):
        with closing(open_database_connection(self.db_path, foreign_keys=False, row_factory=None)) as conn, conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute(
                "INSERT OR IGNORE INTO user_update_notice VALUES (?, ?)",
                (user_id, version),
            )

    def mark_notified(self, user_id, version):
        with closing(open_database_connection(self.db_path, foreign_keys=False, row_factory=None)) as conn, conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute(
                "UPDATE user_update_notice SET last_notified_version = ? WHERE user_id = ?",
                (version, user_id),
            )
