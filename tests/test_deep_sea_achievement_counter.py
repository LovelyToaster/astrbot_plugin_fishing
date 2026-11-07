import importlib
import sqlite3
import unittest


class DeepSeaAchievementCounterTests(unittest.TestCase):
    def test_counter_commits_and_rolls_back_with_settlement(self):
        conn = sqlite3.connect(':memory:')
        self.addCleanup(conn.close)
        conn.executescript('''
            CREATE TABLE achievement_counters (
                user_id TEXT, metric TEXT, value INTEGER,
                PRIMARY KEY(user_id, metric)
            );
            CREATE TABLE deep_sea_settlements (
                session_id TEXT PRIMARY KEY, user_id TEXT
            );
        ''')
        migration = importlib.import_module(
            'core.database.migrations.074_add_deep_sea_achievement_counter'
        )
        migration.up(conn.cursor())
        migration.up(conn.cursor())
        conn.commit()
        conn.execute("INSERT INTO deep_sea_settlements VALUES ('one', 'u')")
        conn.commit()
        conn.execute("INSERT INTO deep_sea_settlements VALUES ('two', 'u')")
        conn.rollback()
        self.assertEqual(conn.execute(
            "SELECT value FROM achievement_counters WHERE user_id='u' AND metric='deep_sea_settled'"
        ).fetchone()[0], 1)
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO deep_sea_settlements VALUES ('one', 'u')")
        self.assertEqual(conn.execute(
            "SELECT value FROM achievement_counters WHERE user_id='u' AND metric='deep_sea_settled'"
        ).fetchone()[0], 1)
