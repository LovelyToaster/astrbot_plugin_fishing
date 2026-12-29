"""持久化运营变更提案、执行回执及活动草稿状态。"""


def up(cursor):
    columns = {row[1] for row in cursor.execute("PRAGMA table_info(festival_events)")}
    if "is_draft" not in columns:
        cursor.execute("ALTER TABLE festival_events ADD COLUMN is_draft INTEGER NOT NULL DEFAULT 0")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS admin_operation_changes (
            change_id TEXT PRIMARY KEY,
            actor TEXT NOT NULL,
            operation TEXT NOT NULL,
            target_id INTEGER,
            fields TEXT NOT NULL,
            preview TEXT NOT NULL,
            expires_at INTEGER NOT NULL,
            receipt TEXT
        )
    """)
    cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_admin_operation_pending_expiry
        ON admin_operation_changes(expires_at) WHERE receipt IS NULL
    """)
