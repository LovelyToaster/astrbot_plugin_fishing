import importlib
import os
import sqlite3
import tempfile
import threading
import unittest

from core.repositories.sqlite_achievement_repo import SqliteAchievementRepository


class AchievementRewardLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, "fish.db")
        conn = sqlite3.connect(self.path)
        conn.executescript("""
            PRAGMA foreign_keys=ON;
            CREATE TABLE users (user_id TEXT PRIMARY KEY, coins INTEGER, premium_currency INTEGER, max_coins INTEGER DEFAULT 0);
            CREATE TABLE user_achievement_progress (user_id TEXT, achievement_id INTEGER,
                current_progress INTEGER, completed_at TEXT, claimed_at TEXT,
                PRIMARY KEY(user_id, achievement_id));
            CREATE TABLE baits (bait_id INTEGER PRIMARY KEY);
            CREATE TABLE user_bait_inventory (user_id TEXT, bait_id INTEGER,
                quantity INTEGER, PRIMARY KEY(user_id, bait_id),
                FOREIGN KEY(bait_id) REFERENCES baits(bait_id));
            CREATE TABLE titles (title_id INTEGER PRIMARY KEY);
            CREATE TABLE user_titles (user_id TEXT, title_id INTEGER, unlocked_at TEXT,
                PRIMARY KEY(user_id, title_id), FOREIGN KEY(title_id) REFERENCES titles(title_id));
            INSERT INTO users (user_id, coins, premium_currency, max_coins) VALUES ('u', 100, 0, 100);
        """)
        importlib.import_module("core.database.migrations.070_add_achievement_reward_ledger").up(conn.cursor())
        conn.commit()
        conn.close()
        self.repo = SqliteAchievementRepository(self.path)

    def tearDown(self):
        self.repo._get_connection().close()
        self.temp.cleanup()

    def balance(self):
        return tuple(self.repo._get_connection().execute(
            "SELECT coins, premium_currency FROM users WHERE user_id='u'"
        ).fetchone())

    def test_completion_and_retry_pay_once(self):
        self.assertTrue(self.repo.complete_and_reward("u", 1, 1, ("coins", 50, 1), 2))
        self.assertFalse(self.repo.complete_and_reward("u", 1, 1, ("coins", 50, 1), 2))
        self.assertEqual(self.balance(), (150, 2))
        self.assertEqual(self.repo._get_connection().execute(
            "SELECT max_coins FROM users WHERE user_id='u'"
        ).fetchone()[0], 150)

    def test_coin_reward_preserves_historical_peak(self):
        conn = self.repo._get_connection()
        conn.execute("UPDATE users SET max_coins=500 WHERE user_id='u'")
        conn.commit()
        self.repo.complete_and_reward("u", 1, 1, ("coins", 50, 1), 0)
        self.assertEqual(self.balance(), (150, 0))
        self.assertEqual(conn.execute("SELECT max_coins FROM users WHERE user_id='u'").fetchone()[0], 500)

    def test_legacy_completion_only_gets_new_reward(self):
        conn = self.repo._get_connection()
        conn.execute("INSERT INTO user_achievement_progress VALUES ('u', 18, 1, '2026-01-01', NULL)")
        conn.commit()
        self.repo.complete_and_reward("u", 18, 1, ("premium_currency", 100, 1), 15)
        self.assertEqual(self.balance(), (100, 15))

    def test_reward_failure_rolls_back_everything(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.repo.complete_and_reward("u", 5, 10, ("bait", 999, 5), 5)
        self.assertEqual(self.balance(), (100, 0))
        self.assertFalse(self.repo.get_user_progress("u"))

    def test_concurrent_processing_pays_once(self):
        barrier = threading.Barrier(2)
        errors = []

        def worker():
            repo = SqliteAchievementRepository(self.path)
            try:
                barrier.wait()
                repo.complete_and_reward("u", 1, 1, ("coins", 50, 1), 2)
            except Exception as exc:
                errors.append(exc)
            finally:
                repo._get_connection().close()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertFalse(errors)
        self.assertEqual(self.balance(), (150, 2))


if __name__ == "__main__":
    unittest.main()
