"""增加拟饵备用选择并修正旧鱼饵状态。"""


def up(cursor):
    columns = {row[1] for row in cursor.execute("PRAGMA table_info(users)")}
    if "fallback_bait_id" not in columns:
        cursor.execute("ALTER TABLE users ADD COLUMN fallback_bait_id INTEGER REFERENCES baits(bait_id) ON DELETE SET NULL")
        # 旧计时在过期才扣库存。旧时间不能继承为已经扣过库存的新计时。
        cursor.execute("""
            UPDATE users SET bait_start_time = NULL
            WHERE current_bait_id IN (SELECT bait_id FROM baits WHERE duration_minutes > 0)
        """)
        cursor.execute("""
            UPDATE users SET fallback_bait_id = current_bait_id
            WHERE current_bait_id IN (
                SELECT bait_id FROM baits WHERE name IN ('亮片拟饵','大师拟饵') OR is_consumable = 0
            ) AND EXISTS (
                SELECT 1 FROM user_bait_inventory stock
                WHERE stock.user_id = users.user_id AND stock.bait_id = users.current_bait_id AND stock.quantity > 0
            )
        """)
    cursor.executemany("""
        UPDATE baits SET success_rate_modifier = ?, rare_chance_modifier = ?,
                        is_consumable = ?, effect_description = ?
        WHERE name = ?
    """, [
        (0.04, 0.0, 0, "上钩率 +4 个百分点，可重复使用", "亮片拟饵"),
        (0.08, 0.0, 0, "上钩率 +8 个百分点，可重复使用", "大师拟饵"),
        (0.08, 0.17, 1, "提高四至五星鱼出率，配额耗尽后停用", "活虾"),
        (0.08, 0.0, 1, "上钩率 +8 个百分点，金币鱼基础估值 +15%，每竿最多额外 60 金币", "价值连城饵"),
    ])
    cursor.execute("UPDATE baits SET value_modifier = 1.15 WHERE name = '价值连城饵'")
    cursor.execute("""
        UPDATE baits SET effect_description = '提高四至五星鱼出率，金币鱼基础估值 +20%'
        WHERE name = '巨物诱饵' AND rare_chance_modifier = 0.05 AND value_modifier = 1.2
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS fishing_bait_daily (
            day TEXT NOT NULL, user_id TEXT NOT NULL, zone_id INTEGER NOT NULL,
            automatic INTEGER NOT NULL, bait_id INTEGER NOT NULL,
            casts INTEGER NOT NULL, catches INTEGER NOT NULL, used INTEGER NOT NULL,
            fee INTEGER NOT NULL, coins_value INTEGER NOT NULL, premium_value INTEGER NOT NULL,
            selections INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(day, user_id, zone_id, automatic, bait_id)
        ) WITHOUT ROWID
    """)
