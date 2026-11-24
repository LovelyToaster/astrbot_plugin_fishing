import importlib
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from types import SimpleNamespace

from core.achievements.milestones import all_milestones
from core.repositories.sqlite_achievement_repo import SqliteAchievementRepository


class AchievementMetricsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.temp.name, "fish.db")
        conn = sqlite3.connect(self.path)
        conn.executescript("""
            CREATE TABLE users(user_id TEXT PRIMARY KEY, is_ai INTEGER DEFAULT 0, coins INTEGER DEFAULT 0, premium_currency INTEGER DEFAULT 0, max_coins INTEGER DEFAULT 0);
            CREATE TABLE check_ins(user_id TEXT, check_in_date TEXT, PRIMARY KEY(user_id,check_in_date));
            CREATE TABLE rods(rod_id INTEGER PRIMARY KEY, rarity INTEGER);
            CREATE TABLE accessories(accessory_id INTEGER PRIMARY KEY, rarity INTEGER);
            CREATE TABLE user_rods(rod_instance_id INTEGER PRIMARY KEY, user_id TEXT, rod_id INTEGER,
                refine_level INTEGER DEFAULT 1, current_durability INTEGER,
                is_equipped INTEGER DEFAULT 0, is_locked INTEGER DEFAULT 0, is_in_showcase INTEGER DEFAULT 0);
            CREATE TABLE user_accessories(accessory_instance_id INTEGER PRIMARY KEY, user_id TEXT, accessory_id INTEGER,
                refine_level INTEGER DEFAULT 1, is_equipped INTEGER DEFAULT 0,
                is_locked INTEGER DEFAULT 0, is_in_showcase INTEGER DEFAULT 0);
            CREATE TABLE user_showcase(item_type TEXT, instance_id INTEGER);
            CREATE TABLE user_fish_stats(user_id TEXT, fish_id INTEGER, max_weight INTEGER);
            CREATE TABLE fish(fish_id INTEGER PRIMARY KEY, rarity INTEGER, base_value INTEGER);
            CREATE TABLE user_fish_inventory(user_id TEXT, fish_id INTEGER, quantity INTEGER);
            CREATE TABLE deep_sea_sessions(session_id TEXT PRIMARY KEY, user_id TEXT, status TEXT, state_json TEXT);
            CREATE TABLE deep_sea_settlements(session_id TEXT PRIMARY KEY, user_id TEXT);
            CREATE TABLE user_achievement_progress(user_id TEXT, achievement_id INTEGER, current_progress INTEGER,
                completed_at TEXT, claimed_at TEXT, PRIMARY KEY(user_id,achievement_id));
            CREATE TABLE notifications(id INTEGER PRIMARY KEY, recipient_id TEXT, sender_nickname TEXT, type TEXT, details TEXT, is_read INTEGER, created_at TEXT);
            INSERT INTO users(user_id) VALUES ('u'),('v');
            INSERT INTO check_ins VALUES ('u','2026-01-01');
            INSERT INTO rods VALUES (1,5);
            INSERT INTO accessories VALUES (2,4);
            INSERT INTO user_rods(rod_instance_id,user_id,rod_id) VALUES (1,'u',1);
        """)
        importlib.import_module("core.database.migrations.070_add_achievement_reward_ledger").up(conn.cursor())
        module = importlib.import_module("core.database.migrations.071_add_achievement_metrics")
        module.up(conn.cursor())
        module.up(conn.cursor())
        conn.commit()
        conn.close()
        self.repo = SqliteAchievementRepository(self.path)

    def tearDown(self):
        self.repo._get_connection().close()
        self.temp.cleanup()

    def test_retained_checkins_and_equipment(self):
        conn = self.repo._get_connection()
        conn.execute("INSERT INTO check_ins VALUES ('u','2026-01-02')")
        conn.execute("DELETE FROM check_ins WHERE user_id='u'")
        conn.execute("UPDATE user_rods SET user_id='v' WHERE rod_instance_id=1")
        conn.execute("INSERT INTO user_accessories(accessory_instance_id,user_id,accessory_id) VALUES (1,'u',2)")
        conn.execute("DELETE FROM user_accessories WHERE accessory_instance_id=1")
        conn.commit()
        stats = self.repo.get_achievement_metrics('u')
        self.assertEqual((stats['checkin_days'], stats['rod_rarity'], stats['accessory_rarity']), (2, 5, 4))
        self.assertEqual(self.repo.get_achievement_metrics('v')['rod_rarity'], 5)

    def test_deep_sea_count_only_settled_runs(self):
        conn = self.repo._get_connection()
        state = json.dumps({'visited': ['0,2', '1,2', '1,2', '2,2']})
        conn.execute("INSERT INTO deep_sea_sessions VALUES ('s','u','returned',?)", (state,))
        conn.execute("INSERT INTO deep_sea_settlements VALUES ('s','u')")
        conn.execute("INSERT INTO deep_sea_sessions VALUES ('active','u','active',?)", (state,))
        conn.commit()
        stats = self.repo.get_achievement_metrics('u')
        self.assertEqual((stats['deep_sea_runs'], stats['deep_sea_sites']), (1, 2))

    def test_outbox_and_payout_are_idempotent(self):
        self.repo.complete_and_reward('u', 100, 50000, None, 35, '垂钓之路')
        self.repo.complete_and_reward('u', 100, 50000, None, 35, '垂钓之路')
        conn = self.repo._get_connection()
        self.assertEqual(conn.execute("SELECT premium_currency FROM users WHERE user_id='u'").fetchone()[0], 35)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0], 1)
        self.repo.save_achievement_session('u', 'qq', 'qq:GroupMessage:123', 'u')
        session, rows = self.repo.pending_achievement_notifications('u')
        self.assertEqual(session['platform_user_id'], 'u')
        self.assertEqual(len(rows), 1)
        self.repo.mark_achievement_notifications_sent('u', [100])
        self.assertFalse(self.repo.pending_achievement_notifications('u')[1])

    def test_new_definitions_have_unique_ids_and_expected_rewards(self):
        definitions = all_milestones()
        self.assertEqual(len(definitions), 85)
        self.assertEqual(len({item.id for item in definitions}), 85)
        self.assertEqual(sum(item.premium_reward for item in definitions), 630)

    def test_new_lifetime_series_use_their_existing_metric_thresholds(self):
        definitions = {item.id: item for item in all_milestones()}
        for achievement_id, metric, target in (
            (153, 'fish_count', 1000000),
            (156, 'deep_sea_runs', 100),
            (159, 'checkin_days', 730),
            (162, 'fish_sold', 1000),
            (165, 'deep_sea_settled', 10),
            (168, 'wheel_completed', 10),
            (171, 'wipe_completed', 10),
            (174, 'daily_activity_completed', 7),
        ):
            achievement = definitions[achievement_id]
            self.assertFalse(achievement.check(SimpleNamespace(metrics={metric: target - 1})))
            self.assertTrue(achievement.check(SimpleNamespace(metrics={metric: target})))

    def test_full_catalog_matches_approved_total(self):
        if 'astrbot.api' not in sys.modules:
            api = types.ModuleType('astrbot.api')
            api.logger = SimpleNamespace(info=lambda *a, **k: None, error=lambda *a, **k: None)
            sys.modules['astrbot'] = types.ModuleType('astrbot')
            sys.modules['astrbot.api'] = api
        from core.services.achievement_service import AchievementService, LEGACY_PREMIUM_REWARDS
        service = AchievementService(None, None, None, None, None)
        self.assertEqual(len(service.achievements), 104)
        self.assertEqual(sum(LEGACY_PREMIUM_REWARDS.values()) + sum(
            item.premium_reward for item in all_milestones()), 700)
        self.assertNotIn(29, [item.id for item in service.achievements])

    def test_legacy_and_new_milestones_are_backfilled_once(self):
        if 'astrbot.api' not in sys.modules:
            api = types.ModuleType('astrbot.api')
            api.logger = SimpleNamespace(info=lambda *a, **k: None, error=lambda *a, **k: None)
            sys.modules['astrbot'] = types.ModuleType('astrbot')
            sys.modules['astrbot.api'] = api
        from core.services.achievement_service import AchievementService, LEGACY_PREMIUM_REWARDS
        conn = self.repo._get_connection()
        conn.executemany("INSERT INTO user_achievement_progress VALUES ('u',?,1,'2026-01-01',NULL)",
                         [(item,) for item in LEGACY_PREMIUM_REWARDS])
        conn.executemany("INSERT INTO user_fish_stats VALUES ('u',?,1000000)", [(i,) for i in range(100)])
        conn.executemany("INSERT INTO achievement_checkin_days VALUES ('u',?)", [(str(i),) for i in range(365)])
        conn.execute("INSERT INTO achievement_counters VALUES ('u','refine_success',50)")
        conn.executemany("INSERT INTO achievement_equipment_history VALUES ('u',?,9)", [('rod',), ('accessory',)])
        state = json.dumps({'visited': ['0,2'] + [str(i) for i in range(10)]})
        for i in range(50):
            conn.execute("INSERT INTO deep_sea_sessions VALUES (?, 'u', 'completed', ?)", (str(i), state))
            conn.execute("INSERT INTO deep_sea_settlements VALUES (?, 'u')", (str(i),))
        conn.commit()
        user = SimpleNamespace(user_id='u', is_ai=False, total_fishing_count=500000,
                               total_weight_caught=1000000000, total_coins_earned=100000000,
                               max_wipe_bomb_multiplier=200, min_wipe_bomb_multiplier=0.002)
        user_repo = SimpleNamespace(get_by_id=lambda _: user)
        inventory = SimpleNamespace(get_user_rod_instances=lambda _: [], get_user_accessory_instances=lambda _: [])
        service = AchievementService(self.repo, user_repo, inventory, None, None)
        service._process_user_achievements('u')
        service._process_user_achievements('u')
        self.assertEqual(conn.execute("SELECT premium_currency FROM users WHERE user_id='u'").fetchone()[0], 390)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM achievement_reward_ledger").fetchone()[0], 72)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM achievement_notification_outbox").fetchone()[0], 72)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM notifications").fetchone()[0], 1)

    def test_legacy_equipment_uses_at_least_threshold_and_history(self):
        from core.achievements.base import UserContext
        from core.achievements.collection_achievements import RareRodCollected, LegendaryAccessoryCollected
        context = UserContext(user=None, unique_fish_count=0, garbage_count=0,
                              max_wipe_bomb_multiplier=0, min_wipe_bomb_multiplier=None,
                              owned_rod_rarities=set(), owned_accessory_rarities=set(),
                              has_heavy_fish=False, metrics={"rod_rarity": 9, "accessory_rarity": 9})
        self.assertTrue(RareRodCollected().check(context))
        self.assertTrue(LegendaryAccessoryCollected().check(context))

    def test_refinement_and_counter_commit_and_rollback_together(self):
        if 'astrbot.api' not in sys.modules:
            api = types.ModuleType('astrbot.api')
            api.logger = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None,
                                         error=lambda *a, **k: None)
            sys.modules['astrbot'] = types.ModuleType('astrbot')
            sys.modules['astrbot.api'] = api
        from core.repositories.sqlite_inventory_repo import SqliteInventoryRepository
        conn = self.repo._get_connection()
        conn.execute("UPDATE users SET coins=100 WHERE user_id='u'")
        conn.execute("INSERT INTO user_rods(rod_instance_id,user_id,rod_id) VALUES (2,'u',1)")
        conn.commit()
        repo = SqliteInventoryRepository(self.path)
        rod = SimpleNamespace(rod_instance_id=1, rod_id=1, refine_level=2, current_durability=50)
        material = SimpleNamespace(rod_instance_id=2)
        repo.complete_refinement('u', rod, material, 40, 'rod', 1)
        self.assertEqual(conn.execute("SELECT coins FROM users WHERE user_id='u'").fetchone()[0], 60)
        self.assertEqual(self.repo.get_achievement_metrics('u')['refine_success'], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM user_rods WHERE rod_instance_id=2").fetchone()[0], 0)
        with self.assertRaises(ValueError):
            repo.complete_refinement('u', rod, material, 40, 'rod', 2)
        self.assertEqual(conn.execute("SELECT coins FROM users WHERE user_id='u'").fetchone()[0], 60)
        self.assertEqual(self.repo.get_achievement_metrics('u')['refine_success'], 1)
        repo._connection_manager.close_connection()


if __name__ == '__main__':
    unittest.main()
