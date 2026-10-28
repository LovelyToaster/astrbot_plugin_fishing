"""Persist achievement facts that cannot be reconstructed from pruned logs."""


def up(cursor):
    cursor.execute("""CREATE TABLE IF NOT EXISTS achievement_checkin_days (
        user_id TEXT NOT NULL, check_in_date TEXT NOT NULL,
        PRIMARY KEY (user_id, check_in_date),
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE)""")
    cursor.execute("""INSERT OR IGNORE INTO achievement_checkin_days
        SELECT user_id, check_in_date FROM check_ins""")
    cursor.execute("""CREATE TRIGGER IF NOT EXISTS achievement_checkin_insert
        AFTER INSERT ON check_ins BEGIN
            INSERT OR IGNORE INTO achievement_checkin_days(user_id, check_in_date)
            VALUES (NEW.user_id, NEW.check_in_date);
        END""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS achievement_equipment_history (
        user_id TEXT NOT NULL, item_type TEXT NOT NULL, rarity INTEGER NOT NULL,
        PRIMARY KEY (user_id, item_type, rarity),
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE)""")
    for kind, table, template, key in (
        ("rod", "user_rods", "rods", "rod_id"),
        ("accessory", "user_accessories", "accessories", "accessory_id"),
    ):
        cursor.execute("""INSERT OR IGNORE INTO achievement_equipment_history
            SELECT u.user_id, ?, t.rarity FROM {} u JOIN {} t ON u.{}=t.{}""".format(
                table, template, key, key), (kind,))
        for action in ("INSERT", "UPDATE OF user_id, {}".format(key)):
            suffix = "insert" if action == "INSERT" else "transfer"
            cursor.execute("""CREATE TRIGGER IF NOT EXISTS achievement_{}_{}
                AFTER {} ON {} BEGIN
                    INSERT OR IGNORE INTO achievement_equipment_history(user_id,item_type,rarity)
                    SELECT NEW.user_id, '{}', rarity FROM {} WHERE {}=NEW.{};
                END""".format(kind, suffix, action, table, kind, template, key, key))
    cursor.execute("""CREATE TABLE IF NOT EXISTS achievement_counters (
        user_id TEXT NOT NULL, metric TEXT NOT NULL, value INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, metric),
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS achievement_notification_outbox (
        user_id TEXT NOT NULL, achievement_id INTEGER NOT NULL,
        achievement_name TEXT NOT NULL, amount INTEGER NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, sent_at TEXT,
        PRIMARY KEY (user_id, achievement_id),
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE)""")
    cursor.execute("""CREATE TABLE IF NOT EXISTS achievement_user_sessions (
        user_id TEXT PRIMARY KEY, platform TEXT NOT NULL, origin TEXT NOT NULL,
        platform_user_id TEXT NOT NULL, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE)""")


def down(cursor):
    raise NotImplementedError("Achievement history and notification records must be preserved")
