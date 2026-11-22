"""Track report delivery across plugin reloads."""


def up(cursor):
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS scheduled_report_deliveries (
            report_kind TEXT NOT NULL,
            scheduled_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending', 'sent', 'rejected', 'unknown')),
            PRIMARY KEY (report_kind, scheduled_at)
        )
    """)


def down(cursor):
    raise NotImplementedError("Preserve report delivery history")
