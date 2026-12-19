"""分开记录首选鱼饵和自动轮换中已生效的限时鱼饵。"""


def up(cursor):
    columns = {row[1] for row in cursor.execute("PRAGMA table_info(users)")}
    if "active_timed_bait_id" in columns:
        return
    cursor.execute("""
        ALTER TABLE users ADD COLUMN active_timed_bait_id INTEGER REFERENCES baits(bait_id) ON DELETE SET NULL
    """)
    cursor.execute("""
        UPDATE users SET active_timed_bait_id = current_bait_id
        WHERE bait_start_time IS NOT NULL AND current_bait_id IN (
            SELECT bait_id FROM baits WHERE duration_minutes > 0 AND is_consumable = 1
        )
    """)
