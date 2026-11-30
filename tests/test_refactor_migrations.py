"""使用真实旧版结构验证增量升级和卖鱼结算，不接触玩家数据库。"""

import importlib
from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.database import migration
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
            return {table: sorted(map(repr, conn.execute('SELECT * FROM "' + table + '"')))
                    for table in tables}

    def upgrade(self):
        original_import = importlib.import_module

        def local_import(name, package=None):
            return original_import(name.removeprefix("data.plugins.astrbot_plugin_fishing."), package)

        with patch.object(migration.importlib, "import_module", side_effect=local_import):
            migration.run_migrations(self.path, str(self.migrations))

    def test_77_upgrade_preserves_old_rows_and_repeated_upgrade_is_stable(self):
        self.prepare_old_save(77)
        before = self.snapshot()
        self.upgrade()
        after = self.snapshot()
        for table, rows in before.items():
            self.assertEqual(after[table], rows, table)
        self.assertEqual(after["scheduled_report_deliveries"], [])
        self.assertEqual(after["slot_game_state"], [])
        self.upgrade()
        self.assertEqual(self.snapshot(), after)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            self.assertEqual(conn.execute("SELECT version FROM schema_version").fetchone()[0], 81)
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])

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
