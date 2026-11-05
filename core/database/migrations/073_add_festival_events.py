"""
迁移073：添加节日专属活动、节日限定鱼货币配置与动态节日成就系统
1. 为 fish 表增加 is_event_only, event_tag, sell_currency 字段
2. 创建 festival_events 节日活动配置表
3. 创建 festival_achievements 动态节日成就配置表（自增 ID 从 10001 起）
"""

from astrbot.api import logger


def up(cursor):
    try:
        logger.info("[迁移073] 开始迁移节日活动、限定鱼结算货币与动态节日成就系统")

        cursor.execute("PRAGMA table_info(fish)")
        existing_cols = {row[1] for row in cursor.fetchall()}

        if "is_event_only" not in existing_cols:
            cursor.execute(
                "ALTER TABLE fish ADD COLUMN is_event_only INTEGER NOT NULL DEFAULT 0"
            )
        if "event_tag" not in existing_cols:
            cursor.execute(
                "ALTER TABLE fish ADD COLUMN event_tag TEXT DEFAULT NULL"
            )
        if "sell_currency" not in existing_cols:
            cursor.execute(
                "ALTER TABLE fish ADD COLUMN sell_currency TEXT NOT NULL DEFAULT 'coins'"
            )
        if "event_id" not in existing_cols:
            cursor.execute(
                "ALTER TABLE fish ADD COLUMN event_id INTEGER DEFAULT NULL"
            )

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS festival_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_key TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL,
                event_tag TEXT NOT NULL DEFAULT '',
                banner_text TEXT DEFAULT '',
                description TEXT DEFAULT '',
                is_enabled INTEGER NOT NULL DEFAULT 1,
                start_time TEXT DEFAULT NULL,
                end_time TEXT DEFAULT NULL,
                event_zone_id INTEGER DEFAULT NULL,
                global_drop_enabled INTEGER NOT NULL DEFAULT 0,
                global_drop_fish_ids TEXT NOT NULL DEFAULT '[]',
                global_drop_zones TEXT NOT NULL DEFAULT '[]',
                global_drop_weight_multiplier REAL NOT NULL DEFAULT 1.0,
                rarity_boost REAL NOT NULL DEFAULT 0.0,
                coins_multiplier REAL NOT NULL DEFAULT 1.0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS festival_achievements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER DEFAULT NULL,
                name TEXT NOT NULL,
                description TEXT NOT NULL,
                icon TEXT NOT NULL DEFAULT '🏆',
                tier INTEGER NOT NULL DEFAULT 2,
                condition_type TEXT NOT NULL,
                condition_params TEXT NOT NULL DEFAULT '{}',
                target_value INTEGER NOT NULL DEFAULT 1,
                reward_coins INTEGER NOT NULL DEFAULT 0,
                reward_premium INTEGER NOT NULL DEFAULT 0,
                reward_title TEXT DEFAULT NULL,
                is_hidden INTEGER NOT NULL DEFAULT 0,
                only_during_event INTEGER NOT NULL DEFAULT 1,
                is_enabled INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # 确保 festival_achievements 自增 ID 从 10001 起，避免与静态成就 (1..39, 100..152) 冲突
        cursor.execute(
            "SELECT seq FROM sqlite_sequence WHERE name = 'festival_achievements'"
        )
        seq_row = cursor.fetchone()
        if not seq_row:
            cursor.execute(
                "INSERT INTO sqlite_sequence (name, seq) VALUES ('festival_achievements', 10000)"
            )
        elif seq_row[0] < 10000:
            cursor.execute(
                "UPDATE sqlite_sequence SET seq = 10000 WHERE name = 'festival_achievements'"
            )

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_festival_events_enabled_time
            ON festival_events(is_enabled, start_time, end_time)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_festival_achievements_event
            ON festival_achievements(event_id, is_enabled)
        """)

        logger.info("[迁移073] 节日活动与限定鱼系统迁移完成")
    except Exception as e:
        logger.error(f"[迁移073] 迁移失败: {e}")
        raise


def down(cursor):
    try:
        logger.info("[迁移070-回滚] 删除节日活动与节日成就表")
        cursor.execute("DROP INDEX IF EXISTS idx_festival_achievements_event")
        cursor.execute("DROP INDEX IF EXISTS idx_festival_events_enabled_time")
        cursor.execute("DROP TABLE IF EXISTS festival_achievements")
        cursor.execute("DROP TABLE IF EXISTS festival_events")
    except Exception as e:
        logger.error(f"[迁移070-回滚] 回滚失败: {e}")
        raise
