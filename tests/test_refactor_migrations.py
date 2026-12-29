"""使用真实旧版结构验证增量升级和卖鱼结算，不接触玩家数据库。"""

import importlib
from contextlib import closing
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from core.database import migration
from core.repositories.sqlite_birthday_repo import SqliteBirthdayRepository
from core.repositories.sqlite_inventory_repo import SqliteInventoryRepository
from core.repositories.sqlite_statistics_repo import SqliteStatisticsRepository


class RefactorMigrationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = str(Path(directory.name) / "fish.db")
        self.migrations = Path(__file__).resolve().parents[1] / "core/database/migrations"

    def prepare_old_save(self, version):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
            conn.execute("INSERT INTO schema_version VALUES (?)", (version,))
            for file in sorted(self.migrations.glob("[0-9][0-9][0-9]_*.py")):
                if int(file.name[:3]) <= version:
                    importlib.import_module("core.database.migrations." + file.stem).up(conn.cursor())
            conn.execute("INSERT INTO users (user_id, nickname, coins, premium_currency, max_coins) VALUES ('u', '旧档', 100, 7, 120)")
            conn.execute("""INSERT INTO fish (fish_id, name, rarity, base_value, min_weight, max_weight)
                VALUES (1, '样本鱼', 1, 20, 1, 2)""")
            conn.executemany("""INSERT INTO user_fish_inventory
                (user_id, fish_id, quality_level, unit_value, quantity) VALUES ('u', 1, 0, ?, ?)""",
                [(20, 2), (30, 3)])

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            tables = [row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name!='schema_version'"
            )]
            return {table: sorted(conn.execute('SELECT * FROM "' + table + '"'), key=repr)
                    for table in tables}

    def upgrade(self):
        original_import = importlib.import_module

        def local_import(name, package=None):
            return original_import(name.removeprefix("data.plugins.astrbot_plugin_fishing."), package)

        with patch.object(migration.importlib, "import_module", side_effect=local_import):
            migration.run_migrations(self.path, str(self.migrations))

    def test_77_upgrade_preserves_old_rows_and_repeated_upgrade_is_stable(self):
        self.prepare_old_save(77)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("INSERT INTO festival_events (event_key, name) VALUES ('legacy', '旧活动')")
        before = self.snapshot()
        self.upgrade()
        after = self.snapshot()
        for table, rows in before.items():
            if table == "users":
                rows = [(*row, None, None) for row in rows]
            if table == "festival_events":
                rows = [(*row, 0, None) for row in rows]
            self.assertEqual(after[table], rows, table)
        self.assertEqual(after["scheduled_report_deliveries"], [])
        self.assertEqual(after["slot_game_state"], [])
        self.assertEqual(after["birthday_schedules"], [])
        self.assertEqual(after["birthday_profiles"], [])
        self.assertEqual(after["birthday_reward_ledger"], [])
        self.assertEqual(after["admin_operation_changes"], [])
        self.upgrade()
        self.assertEqual(self.snapshot(), after)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            self.assertEqual(conn.execute("SELECT version FROM schema_version").fetchone()[0], 90)
            self.assertEqual(after["fishing_bait_daily"], [])
            self.assertEqual(after["hextech_stats"], [])
            self.assertEqual(after["hextech_stats_keys"], [])
            self.assertEqual(conn.execute("SELECT coins, premium FROM birthday_rewards").fetchone(), (50000, 30))
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_birthday_command_migration_keeps_existing_ledger_and_archives_pending_sends(self):
        self.prepare_old_save(82)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executemany("""
                INSERT INTO birthday_schedules VALUES (?, ?, '12345', 'u', 12, ?, '09:00', ?, ?, ?)
            """, [
                (1, "bot:GroupMessage:12345", 7, "保留的生日祝福", 1, "2026-10-01"),
                (2, "bot:GroupMessage:23456", 8, "停用的安排", 0, "2026-11-01"),
            ])
            conn.executemany("""
                INSERT INTO birthday_batches
                    (id, origin, scheduled_at, expires_at, coins, premium, status, next_attempt)
                VALUES (?, 'bot:GroupMessage:12345', ?, '2026-12-07T11:00:00', 50000, 30, ?, ?)
            """, [
                (1, "2026-12-07T09:00:00", "submitted", "2026-12-07T09:00:00"),
                (2, "2026-12-07T09:30:00", "ready", "2026-12-07T09:30:00"),
            ])
            conn.execute("""
                INSERT INTO birthday_occurrences
                VALUES (1, 1, 1, 2026, '12345', 'u', '已发祝福', 'awarded', '')
            """)
            conn.execute("""
                INSERT INTO birthday_reward_ledger VALUES ('u', 2026, 1, 50000, 30, '2026-12-07')
            """)
            conn.execute("UPDATE birthday_rewards SET coins = 60000")
        self.upgrade()
        repo = SqliteBirthdayRepository(self.path, None)
        self.assertEqual(repo.list_profiles(), [
            {"user_id": "u", "month": 12, "day": 7, "greeting": "保留的生日祝福",
             "enabled": 1, "nickname": "旧档"},
        ])
        self.assertEqual(repo.get_settings(), {"coins": 60000, "premium": 30})
        self.assertEqual(repo.ready_ids("2026-12-07T09:31:00"), [])
        self.assertIsNone(repo.stage_game_command(
            "u", "bot:GroupMessage:23456", datetime(2026, 12, 7, 10),
        ))
        history, _ = repo.history(2026, 1, 30)
        self.assertEqual((history[0]["awarded_coins"], history[0]["awarded_premium"]), (50000, 30))
        self.assertEqual(history[0]["status"], "submitted")
        self.assertEqual((history[0]["at_all_requested"], history[0]["at_all_used"], history[0]["at_all_note"]),
                         (0, None, ""))
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(conn.execute("SELECT status FROM birthday_batches WHERE id = 2").fetchone(), ("expired",))

    def test_78_upgrade_and_sale_keep_snapshot_buckets_and_historical_peak(self):
        self.prepare_old_save(78)
        self.upgrade()
        repo = SqliteInventoryRepository(self.path)
        stats = SqliteStatisticsRepository(self.path)
        try:
            repo.settle_fish_sale(
                "u", [dict(fish_id=1, quality_level=0, unit_value=20, quantity=1)],
                20, 2, statistics_repo=stats,
            )
            with closing(sqlite3.connect(self.path)) as conn, conn:
                self.assertEqual(conn.execute("SELECT coins, premium_currency, max_coins FROM users WHERE user_id='u'").fetchone(), (120, 9, 120))
            repo.settle_fish_sale("u", [dict(fish_id=1, quality_level=0, unit_value=30, quantity=1)], 30, 0)
            with closing(sqlite3.connect(self.path)) as conn, conn:
                self.assertEqual(conn.execute("SELECT coins, premium_currency, max_coins, total_coins_earned FROM users WHERE user_id='u'").fetchone(), (150, 9, 150, 50))
                self.assertEqual(conn.execute("SELECT unit_value, quantity FROM user_fish_inventory ORDER BY unit_value").fetchall(), [(20, 1), (30, 2)])
                self.assertEqual(conn.execute("SELECT value FROM achievement_counters WHERE user_id='u' AND metric='fish_sold'").fetchone()[0], 2)
                self.assertEqual(conn.execute(
                    "SELECT action_type, fish_count, coin_amount FROM statistics_logs"
                ).fetchall(), [("sell_fish", 1, 20)])

            with closing(sqlite3.connect(self.path)) as conn, conn:
                conn.execute("""CREATE TRIGGER reject_sale_log BEFORE INSERT ON statistics_logs
                                BEGIN SELECT RAISE(ABORT, 'test'); END""")
            before = self.snapshot()
            with self.assertRaises(sqlite3.IntegrityError):
                repo.settle_fish_sale(
                    "u", [dict(fish_id=1, quality_level=0, unit_value=30, quantity=1)],
                    30, 0, statistics_repo=stats,
                )
            self.assertEqual(self.snapshot(), before)
        finally:
            repo._connection_manager.close_connection()
