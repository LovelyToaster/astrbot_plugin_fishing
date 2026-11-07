"""Count completed deep-sea settlements atomically from this migration onward."""


def up(cursor):
    cursor.execute("""
        CREATE TRIGGER IF NOT EXISTS achievement_deep_sea_settled
        AFTER INSERT ON deep_sea_settlements
        BEGIN
            INSERT INTO achievement_counters(user_id, metric, value)
            VALUES (NEW.user_id, 'deep_sea_settled', 1)
            ON CONFLICT(user_id, metric) DO UPDATE SET value=value+1;
        END
    """)


def down(cursor):
    raise NotImplementedError("Achievement history must be preserved")
