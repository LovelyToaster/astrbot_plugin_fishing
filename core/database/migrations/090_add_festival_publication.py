"""记录新活动的首次发布，保留历史非草稿活动的免广播状态。"""


def up(cursor):
    cursor.execute("""
        ALTER TABLE festival_events ADD COLUMN publication_handled
        INTEGER CHECK (publication_handled IN (0, 1))
    """)
    cursor.execute("UPDATE festival_events SET publication_handled = 0 WHERE is_draft = 1")
