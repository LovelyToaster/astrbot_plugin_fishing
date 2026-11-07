"""Backfill daily completion milestones from retained completion records."""


def up(cursor):
    cursor.execute("""INSERT INTO achievement_counters(user_id, metric, value)
        SELECT user_id, 'daily_activity_completed', COUNT(*)
        FROM daily_activity_notices WHERE 1=1 GROUP BY user_id
        ON CONFLICT(user_id, metric) DO UPDATE
        SET value=MAX(achievement_counters.value, excluded.value)""")


def down(cursor):
    raise NotImplementedError("Achievement history must be preserved")
