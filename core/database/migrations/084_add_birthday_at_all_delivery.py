"""记录生日祝福是否申请全体提及，以及发送时采用的提及范围。"""


def up(cursor):
    cursor.execute("""
        ALTER TABLE birthday_batches ADD COLUMN at_all_requested
        INTEGER NOT NULL DEFAULT 0 CHECK (at_all_requested IN (0, 1))
    """)
    cursor.execute("""
        ALTER TABLE birthday_batches ADD COLUMN at_all_used
        INTEGER CHECK (at_all_used IN (0, 1))
    """)
    cursor.execute("ALTER TABLE birthday_batches ADD COLUMN at_all_note TEXT NOT NULL DEFAULT ''")
