import importlib
from copy import copy
import json
import os
import sys
import types
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch
import dataclasses

if "astrbot" not in sys.modules:
    astrbot_mod = types.ModuleType("astrbot")
    astrbot_api = types.ModuleType("astrbot.api")
    class DummyLogger:
        def info(self, *a, **k): pass
        def warning(self, *a, **k): pass
        def error(self, *a, **k): pass
        def debug(self, *a, **k): pass
    astrbot_api.logger = DummyLogger()
    sys.modules["astrbot"] = astrbot_mod
    sys.modules["astrbot.api"] = astrbot_api

if "requests" not in sys.modules:
    sys.modules["requests"] = types.ModuleType("requests")

from core.database.connections import close_thread_connections
from core.domain.models import User, Fish
from core.repositories.sqlite_user_repo import SqliteUserRepository
from core.repositories.sqlite_item_template_repo import SqliteItemTemplateRepository
from core.repositories.sqlite_inventory_repo import SqliteInventoryRepository
from core.repositories.sqlite_gacha_repo import SqliteGachaRepository
from core.repositories.sqlite_achievement_repo import SqliteAchievementRepository
from core.repositories.sqlite_log_repo import SqliteLogRepository
from core.repositories.sqlite_festival_repo import SqliteFestivalRepository
from core.services.item_template_service import ItemTemplateService
from core.services.festival_event_service import FestivalEventService
from core.services.achievement_service import AchievementService
from core.services.inventory_service import InventoryService


class FestivalEventsSystemTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db_path = str(Path(self.temp_dir.name) / "fish.db")
        conn = sqlite3.connect(self.db_path)

        user_cols = []
        for f in dataclasses.fields(User):
            if f.name == "user_id":
                user_cols.append("user_id TEXT PRIMARY KEY")
            elif f.type in (int, "int", bool, "bool"):
                user_cols.append(f"{f.name} INTEGER DEFAULT 0")
            elif f.type in (float, "float"):
                user_cols.append(f"{f.name} REAL DEFAULT 0.0")
            else:
                user_cols.append(f"{f.name} TEXT DEFAULT NULL")
        conn.execute(f"CREATE TABLE users ({', '.join(user_cols)})")

        conn.executescript("""
            CREATE TABLE fish (
                fish_id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                description TEXT,
                rarity INTEGER NOT NULL,
                base_value INTEGER NOT NULL,
                min_weight INTEGER NOT NULL,
                max_weight INTEGER NOT NULL,
                icon_url TEXT
            );

            CREATE TABLE user_fish_inventory (
                user_id TEXT,
                fish_id INTEGER,
                quantity INTEGER NOT NULL,
                unit_value INTEGER NOT NULL,
                quality_level INTEGER DEFAULT 0,
                PRIMARY KEY(user_id, fish_id, unit_value, quality_level),
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
                FOREIGN KEY (fish_id) REFERENCES fish(fish_id) ON DELETE CASCADE
            );

            CREATE TABLE user_fish_stats (
                user_id TEXT,
                fish_id INTEGER,
                first_caught_at TIMESTAMP,
                last_caught_at TIMESTAMP,
                max_weight INTEGER,
                min_weight INTEGER,
                total_caught INTEGER DEFAULT 0,
                total_weight INTEGER DEFAULT 0,
                PRIMARY KEY(user_id, fish_id)
            );

            CREATE TABLE user_achievement_progress (
                user_id TEXT,
                achievement_id INTEGER,
                current_progress INTEGER DEFAULT 0,
                completed_at TIMESTAMP DEFAULT NULL,
                claimed_at TIMESTAMP DEFAULT NULL,
                PRIMARY KEY(user_id, achievement_id)
            );

            CREATE TABLE achievement_reward_ledger (
                user_id TEXT NOT NULL,
                achievement_id INTEGER NOT NULL,
                reward_kind TEXT NOT NULL,
                premium_amount INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, achievement_id, reward_kind)
            );

            CREATE TABLE achievement_counters (
                user_id TEXT NOT NULL,
                metric TEXT NOT NULL,
                value INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, metric)
            );

            CREATE TABLE achievement_notification_outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                achievement_id INTEGER NOT NULL,
                achievement_name TEXT NOT NULL,
                amount INTEGER NOT NULL DEFAULT 0,
                sent_at TIMESTAMP DEFAULT NULL
            );

            CREATE TABLE notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recipient_id TEXT NOT NULL,
                sender_nickname TEXT,
                type TEXT NOT NULL,
                details TEXT,
                is_read INTEGER DEFAULT 0,
                created_at TEXT
            );

            CREATE TABLE achievement_checkin_days (
                user_id TEXT NOT NULL,
                date TEXT NOT NULL,
                PRIMARY KEY (user_id, date)
            );

            CREATE TABLE achievement_equipment_history (
                user_id TEXT NOT NULL,
                item_type TEXT NOT NULL,
                rarity INTEGER NOT NULL
            );

            CREATE TABLE deep_sea_sessions (
                session_id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                status TEXT NOT NULL,
                state_json TEXT NOT NULL
            );

            CREATE TABLE deep_sea_settlements (
                session_id INTEGER PRIMARY KEY
            );

            CREATE TABLE rods (
                rod_id INTEGER PRIMARY KEY,
                rarity INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE user_rods (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                rod_id INTEGER NOT NULL
            );

            CREATE TABLE accessories (
                accessory_id INTEGER PRIMARY KEY,
                rarity INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE user_accessories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                accessory_id INTEGER NOT NULL
            );

            CREATE TABLE titles (
                title_id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                description TEXT DEFAULT '',
                display_format TEXT DEFAULT '{name}'
            );

            CREATE TABLE user_titles (
                user_id TEXT NOT NULL,
                title_id INTEGER NOT NULL,
                unlocked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, title_id)
            );

            CREATE TABLE gacha_pools (
                pool_id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT,
                cost INTEGER,
                currency_type TEXT
            );

            CREATE TABLE fishing_zones (
                id INTEGER PRIMARY KEY,
                name TEXT,
                description TEXT,
                fishing_cost INTEGER DEFAULT 10,
                is_active INTEGER DEFAULT 1
            );

            CREATE TABLE zone_fishes (
                zone_id INTEGER,
                fish_id INTEGER,
                PRIMARY KEY(zone_id, fish_id)
            );
        """)

        for migration in ("073_add_festival_events", "089_admin_operations", "090_add_festival_publication"):
            importlib.import_module("core.database.migrations." + migration).up(conn.cursor())
        conn.commit()
        conn.close()

        self.user_repo = SqliteUserRepository(self.db_path)
        self.item_repo = SqliteItemTemplateRepository(self.db_path)
        self.inv_repo = SqliteInventoryRepository(self.db_path)
        self.gacha_repo = SqliteGachaRepository(self.db_path)
        self.ach_repo = SqliteAchievementRepository(self.db_path)
        self.log_repo = SqliteLogRepository(self.db_path)
        self.fest_repo = SqliteFestivalRepository(self.db_path)

        self.item_service = ItemTemplateService(self.item_repo, self.gacha_repo)
        self.ach_service = AchievementService(self.ach_repo, self.user_repo, self.inv_repo, self.item_repo, self.log_repo)
        self.fest_service = FestivalEventService(self.fest_repo, self.item_repo, self.inv_repo, achievement_service=self.ach_service)
        self.ach_service.set_festival_event_service(self.fest_service)
        self.inv_service = InventoryService(
            self.inv_repo, self.user_repo, self.item_repo, None, None, {}
        )
        self.inv_service.achievement_service = self.ach_service

        conn_init = sqlite3.connect(self.db_path)
        conn_init.execute("INSERT INTO users (user_id, nickname, coins, premium_currency) VALUES ('u_player_1', '冒险钓手', 2000, 5)")
        conn_init.commit()
        conn_init.close()

    def tearDown(self):
        try:
            self.fest_repo._get_connection().close()
            self.user_repo._get_connection().close()
            self.ach_repo._get_connection().close()
            self.inv_repo._get_connection().close()
            self.item_repo._get_connection().close()
        except Exception:
            pass
        self.temp_dir.cleanup()

    def test_exclusive_fish_pool_isolation(self):
        """测试节日限定鱼不会被混入默认全局钓鱼池"""
        normal_id = self.item_service.add_fish_template({
            "name": "湖泊草鱼", "rarity": 1, "base_value": 30, "min_weight": 100, "max_weight": 400,
            "is_event_only": False, "sell_currency": "coins"
        })
        event_coin_id = self.item_service.add_fish_template({
            "name": "新春金鳞鱼", "rarity": 3, "base_value": 150, "min_weight": 200, "max_weight": 800,
            "is_event_only": True, "event_tag": "春节", "sell_currency": "coins"
        })
        event_prem_id = self.item_service.add_fish_template({
            "name": "新春锦鲤鲨", "rarity": 5, "base_value": 25, "min_weight": 1000, "max_weight": 5000,
            "is_event_only": True, "event_tag": "春节", "sell_currency": "premium"
        })

        global_fishes = self.item_repo.get_global_pool_fishes()
        global_ids = {f.fish_id for f in global_fishes}
        self.assertIn(normal_id, global_ids)
        self.assertNotIn(event_coin_id, global_ids)
        self.assertNotIn(event_prem_id, global_ids)

        all_tags = self.item_repo.get_all_event_tags()
        self.assertIn("春节", all_tags)

    def test_first_publication_is_atomic_and_ignores_legacy_activity(self):
        broadcast = Mock()
        self.fest_service.on_publication = broadcast
        event_id = self.fest_service.create_event({
            "event_key": "concurrent", "name": "并发发布", "is_enabled": False,
        })
        conn = self.fest_repo._get_connection()
        legacy = conn.execute(
            "INSERT INTO festival_events (event_key, name, is_enabled) VALUES ('legacy', '历史活动', 0)"
        ).lastrowid
        conn.commit()
        self.fest_service.toggle_event(legacy, True)
        broadcast.assert_not_called()

        def enable():
            try:
                return self.fest_service.toggle_event(event_id, True)
            finally:
                close_thread_connections()

        with patch.object(self.fest_repo, "claim_first_publication", side_effect=RuntimeError("回滚")):
            with self.assertRaisesRegex(RuntimeError, "回滚"):
                enable()
        self.assertFalse(self.fest_repo.get_event_by_id(event_id).is_enabled)
        broadcast.assert_not_called()

        with ThreadPoolExecutor(max_workers=2) as executor:
            calls = [executor.submit(enable) for _ in range(2)]
            for call in calls:
                self.assertTrue(call.result()["success"])
        broadcast.assert_called_once()
        self.assertEqual(broadcast.call_args.args[0].event_id, event_id)

    def test_existing_event_with_legacy_experience_column_remains_editable(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("ALTER TABLE festival_events ADD COLUMN exp_multiplier REAL NOT NULL DEFAULT 1.0")
        conn.commit()
        conn.close()

        event_id = self.fest_service.save_event({"name": "已有活动", "is_enabled": True})["event_id"]
        event = self.fest_service.get_event_by_id(event_id).to_dict()
        self.assertNotIn("exp_multiplier", event)
        event["name"] = "修改后的活动"
        self.fest_service.save_event(event)
        self.assertEqual(self.fest_service.get_event_by_id(event_id).name, "修改后的活动")

    def test_event_fish_is_excluded_from_deep_sea_and_currency_cannot_change(self):
        from types import SimpleNamespace
        from core.services.deep_sea_legacy_service import DeepSeaLegacyService
        event_id = self.fest_service.save_event({"name": "活动", "is_enabled": False})["event_id"]
        data = {"name": "限定鱼", "rarity": 5, "base_value": 1000,
                "min_weight": 1, "max_weight": 10, "is_event_only": True,
                "event_id": event_id, "sell_currency": "coins"}
        fish_id = self.item_service.add_fish_template(data)
        service = DeepSeaLegacyService.__new__(DeepSeaLegacyService)
        service.item_template_repo = SimpleNamespace(get_all_fish=self.item_repo.get_all_fish)
        self.assertNotIn(fish_id, [f.fish_id for f in service._safe_catalogs("深渊区")[0]])
        self.inv_repo.add_fish_to_inventory("u_player_1", fish_id, 1, unit_value=1000)
        with self.assertRaises(ValueError):
            self.item_repo.update_fish_template(fish_id, dict(data, sell_currency="premium"))
        self.assertEqual(self.inv_service.get_user_fish_pond("u_player_1")["fishes"][0]["sell_currency"], "coins")

    def test_fish_sale_rolls_back_inventory_if_payment_fails(self):
        fish_id = self.item_service.add_fish_template({
            "name": "测试鱼", "rarity": 2, "base_value": 12,
            "min_weight": 1, "max_weight": 2, "sell_currency": "premium"})
        self.inv_repo.add_fish_to_inventory("u_player_1", fish_id, 2, unit_value=12)
        conn = sqlite3.connect(self.db_path)
        conn.execute("CREATE TRIGGER fail_payment BEFORE UPDATE ON users BEGIN SELECT RAISE(ABORT, 'test'); END")
        conn.commit()
        conn.close()
        with self.assertRaises(sqlite3.IntegrityError):
            self.inv_service.sell_fish_by_rarity("u_player_1", 2)
        self.assertEqual(self.inv_repo.get_fish_inventory("u_player_1")[0].quantity, 2)
        self.assertEqual(self.user_repo.get_by_id("u_player_1").premium_currency, 5)
        with sqlite3.connect(self.db_path) as conn:
            self.assertIsNone(conn.execute(
                "SELECT value FROM achievement_counters WHERE user_id=? AND metric='fish_sold'",
                ("u_player_1",),
            ).fetchone())

    def test_user_game_events_and_signin_commit_with_balance(self):
        from datetime import date
        with sqlite3.connect(self.db_path) as conn:
            conn.execute('CREATE TABLE check_ins (user_id TEXT, check_in_date TEXT, PRIMARY KEY(user_id, check_in_date))')
            importlib.import_module('core.database.migrations.075_add_daily_activity').up(conn.cursor())
        self.user_repo.daily_activity_enabled = True
        user = self.user_repo.get_by_id('u_player_1')
        before = copy(user)
        user.coins += 50
        user.last_wipe_bomb_date = datetime.now().date().isoformat()
        with self.user_repo.write_transaction() as conn:
            self.user_repo.settle_wipe_bomb(conn, before, user, completed=True)
        with self.user_repo.write_transaction() as conn:
            self.log_repo.add_check_in(user.user_id, date(2026, 11, 5), conn=conn)
            self.user_repo.settle_checkin(conn, user, checkin_date=date(2026, 11, 5))
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT value FROM achievement_counters WHERE user_id='u_player_1' AND metric='wipe_completed'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT value FROM daily_activity_progress WHERE user_id='u_player_1' AND metric='wipe'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT value FROM daily_activity_progress WHERE user_id='u_player_1' AND metric='signin'").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT coins FROM users WHERE user_id='u_player_1'").fetchone()[0], 2050)
            conn.execute("CREATE TRIGGER fail_activity BEFORE INSERT ON achievement_counters BEGIN SELECT RAISE(ABORT, 'test'); END")
        before = copy(user)
        user.coins += 100
        with self.assertRaises(sqlite3.IntegrityError):
            with self.user_repo.write_transaction() as conn:
                self.user_repo.settle_wipe_bomb(conn, before, user, completed=True)
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(conn.execute("SELECT coins FROM users WHERE user_id='u_player_1'").fetchone()[0], 2050)
            self.assertEqual(conn.execute("SELECT value FROM achievement_counters WHERE user_id='u_player_1' AND metric='wipe_completed'").fetchone()[0], 1)

    def test_keep_one_and_multi_rarity_sell_preserve_currency_and_value(self):
        with sqlite3.connect(self.db_path) as conn:
            importlib.import_module('core.database.migrations.075_add_daily_activity').up(conn.cursor())
        self.inv_repo.daily_activity_enabled = True
        fish_ids = []
        for rarity, currency in ((1, "coins"), (2, "premium")):
            fish_ids.append(self.item_service.add_fish_template({
                "name": f"鱼{rarity}", "rarity": rarity, "base_value": 10,
                "min_weight": 1, "max_weight": 2, "sell_currency": currency}))
        for fid in fish_ids:
            self.inv_repo.add_fish_to_inventory("u_player_1", fid, 2, unit_value=10)
            self.inv_repo.add_fish_to_inventory("u_player_1", fid, 2, unit_value=20)
        result = self.inv_service.sell_all_fish("u_player_1", keep_one=True)
        self.assertEqual((result["sold_value"], result["sold_premium"]), (50, 50))
        self.assertEqual([(f.fish_id, f.quantity, f.unit_value) for f in self.inv_repo.get_fish_inventory("u_player_1")],
                         [(fish_ids[0], 1, 10), (fish_ids[1], 1, 10)])
        result = self.inv_service.sell_fish_by_rarities("u_player_1", [1, 2])
        self.assertEqual((result["gained_coins"], result["gained_premium"]), (10, 10))
        self.assertEqual(self.user_repo.get_by_id("u_player_1").premium_currency, 65)
        with sqlite3.connect(self.db_path) as conn:
            self.assertEqual(conn.execute(
                "SELECT value FROM achievement_counters WHERE user_id=? AND metric='fish_sold'",
                ("u_player_1",),
            ).fetchone()[0], 8)
            self.assertEqual(conn.execute(
                "SELECT value FROM daily_activity_progress WHERE user_id=? AND metric='fish_sold'",
                ("u_player_1",),
            ).fetchone()[0], 8)

    def test_sell_everything_reloads_balance_before_opening_money_bags(self):
        from unittest.mock import patch
        fish_id = self.item_service.add_fish_template({
            "name": "测试鱼", "rarity": 1, "base_value": 10,
            "min_weight": 1, "max_weight": 2, "sell_currency": "premium"})
        self.inv_repo.add_fish_to_inventory("u_player_1", fish_id, 2, unit_value=10)

        def open_bag(user):
            user.coins += 3
            self.user_repo.update_player_fields(user.user_id, {"coins": user.coins})
            return 3

        with patch.object(self.inv_repo, "get_user_rod_instances", return_value=[]), \
             patch.object(self.inv_repo, "get_user_accessory_instances", return_value=[]), \
             patch.object(self.inv_service, "_auto_consume_money_bags", side_effect=open_bag):
            self.assertTrue(self.inv_service.sell_everything_except_locked("u_player_1")["success"])
        user = self.user_repo.get_by_id("u_player_1")
        self.assertEqual((user.coins, user.premium_currency), (2003, 25))

    def test_festival_achievement_counts_only_active_period_and_all_event_fish(self):
        event_id = self.fest_service.save_event({"name": "活动", "is_enabled": False})["event_id"]
        ids = []
        for name in ("限定鱼", "额外鱼"):
            ids.append(self.item_service.add_fish_template({
                "name": name, "rarity": 1, "base_value": 10, "min_weight": 1,
                "max_weight": 2, "is_event_only": name == "限定鱼",
                "event_id": event_id if name == "限定鱼" else None}))
        event = self.fest_service.get_event_by_id(event_id).to_dict()
        event["global_drop_fish_ids"] = [ids[1]]
        event["global_drop_enabled"] = True
        self.fest_service.save_event(event)
        ach_id = self.fest_service.save_festival_achievement({
            "event_id": event_id, "name": "集齐", "description": "集齐鱼类",
            "condition_type": "collect_event_all_fish", "target_value": 10,
            "only_during_event": True, "is_enabled": True})["achievement_id"]
        achievement = next(a for a in self.ach_service.achievements if a.id == ach_id)
        self.assertEqual(achievement.target_value, 2)
        self.ach_service.record_festival_fish_catch("u_player_1", ids[0], None, 1)
        self.fest_service.toggle_event(event_id, True)
        context = self.ach_service._build_user_context("u_player_1")
        self.assertEqual(achievement.get_progress(context), 0)
        for fish_id in ids:
            self.ach_service.record_festival_fish_catch("u_player_1", fish_id, None, 1)
        context = self.ach_service._build_user_context("u_player_1")
        self.assertEqual(achievement.get_progress(context), 2)
        self.assertTrue(achievement.check(context))

    def test_add_fish_to_zone_is_idempotent(self):
        conn = sqlite3.connect(self.db_path)
        conn.execute("CREATE TABLE zone_fish_mapping (zone_id INTEGER, fish_id INTEGER, PRIMARY KEY(zone_id, fish_id))")
        conn.commit()
        conn.close()
        self.inv_repo.add_fish_to_zone(1, 2)
        self.inv_repo.add_fish_to_zone(1, 2)
        self.assertEqual(self.inv_repo.get_specific_fish_ids_for_zone(1), [2])

    def test_festival_event_zone_locking_and_injection(self):
        """测试未开启活动的专属海域锁定与开启后的全局掉落注入"""
        fid = self.item_service.add_fish_template({
            "name": "幽灵水母", "rarity": 4, "base_value": 10, "min_weight": 300, "max_weight": 1000,
            "is_event_only": True, "event_tag": "春节", "sell_currency": "premium"
        })
        res = self.fest_service.save_event({
            "event_key": "halloween",
            "name": "新春狂欢",
            "is_enabled": False,
            "event_zone_id": 88,
            "global_drop_fish_ids": [fid],
            "global_drop_weight_multiplier": 3.0,
        })
        self.assertTrue(res["success"])
        event_id = res["event_id"]

        # 未开启状态下海域锁定
        locked, reason = self.fest_service.is_zone_locked_by_inactive_event(88)
        self.assertTrue(locked)
        self.assertIn("新春狂欢", reason)

        # 开启后解锁并获得全局空投注入
        self.fest_service.toggle_event(event_id, True)
        locked, _ = self.fest_service.is_zone_locked_by_inactive_event(88)
        self.assertFalse(locked)

        injections = self.fest_service.get_zone_global_drop_injections(1)
        self.assertEqual(injections.get(fid), 3.0)

    def test_bound_fish_is_caught_only_during_event(self):
        from unittest.mock import patch
        from test_hextech_fishing import make_service

        event_id = self.fest_service.save_event({"name": "测试活动", "is_enabled": True})["event_id"]
        fish_id = self.item_service.add_fish_template({
            "name": "活动鱼", "rarity": 1, "base_value": 20,
            "min_weight": 100, "max_weight": 100,
            "is_event_only": True, "event_id": event_id,
        })
        fish = self.item_repo.get_fish_by_id(fish_id)
        service, _, zone, inventory = make_service(None, [fish], [1], cost=0)
        service.item_template_repo = self.item_repo
        service.festival_event_service = self.fest_service
        service.achievement_service = None
        self.assertIn(fish_id, self.fest_service.get_zone_global_drop_injections(zone.id))
        with patch("core.services.fishing_service.random.random", return_value=0.0):
            result = service.go_fish("u1")
        self.assertTrue(result["success"])
        self.assertEqual(inventory.added_fish[0][0], fish_id)

        # 全海域投放范围与活动时间也适用于自动加入的鱼。
        event = self.fest_service.get_event_by_id(event_id).to_dict()
        event["global_drop_zones"] = [2]
        self.fest_service.save_event(event)
        self.assertNotIn(fish_id, self.fest_service.get_zone_global_drop_injections(1))
        self.assertIn(fish_id, self.fest_service.get_zone_global_drop_injections(2))

        self.fest_service.toggle_event(event_id, False)
        self.assertNotIn(fish_id, self.fest_service.get_zone_global_drop_injections(zone.id))
        self.assertEqual(service._get_zone_fish_candidates(zone), {})
        with patch("core.services.fishing_service.random.random", return_value=0.0):
            self.assertFalse(service.go_fish("u1")["success"])

    def test_live_zone_distributions_and_quota_with_actual_casts(self):
        import random
        from test_hextech_fishing import make_service

        event_id = self.fest_service.save_event({"name": "测试活动", "is_enabled": True})["event_id"]
        event_fish = []
        for rarity in (5, 6):
            fish_id = self.item_service.add_fish_template({
                "name": f"活动鱼{rarity}", "rarity": rarity, "base_value": 20,
                "min_weight": 100, "max_weight": 100,
                "is_event_only": True, "event_id": event_id,
            })
            event_fish.append(self.item_repo.get_fish_by_id(fish_id))

        normal_fish = []
        for rarity, count in enumerate((24, 29, 28, 32, 25, 7), 1):
            normal_fish.extend(Fish(1000 + len(normal_fish) + n, f"普通鱼{rarity}-{n}",
                                    rarity, 20, 100, 100) for n in range(count))

        scenarios = (
            (1, [0.65, 0.25, 0.09, 0.01, 0, 0, 0, 0], 100000, 0, False),
            (3, [0.2, 0.25, 0.3, 0.15, 0.09, 0.01, 0, 0], 100000, 0, True),
            (5, [0.05, 0.1, 0.2, 0.24, 0.2, 0.12, 0.07, 0.02], 60, 60, False),
        )
        state = random.getstate()
        try:
            for zone_id, distribution, quota, caught, expect_event in scenarios:
                with self.subTest(zone_id=zone_id):
                    random.seed(4321)
                    service, user, zone, inventory = make_service(
                        None, normal_fish + event_fish, distribution,
                        quota=quota, caught=caught, cost=0,
                    )
                    zone.id = user.fishing_zone_id = zone_id
                    zone.specific_fish_ids = []
                    service.festival_event_service = self.fest_service
                    service.achievement_service = None
                    for _ in range(2000):
                        service.go_fish("u1")
                    event_ids = {f.fish_id for f in event_fish}
                    caught_event = sum(row[0] in event_ids for row in inventory.added_fish)
                    self.assertEqual(caught_event > 0, expect_event)
        finally:
            random.setstate(state)

    def test_pond_command_displays_festival_premium_fish(self):
        import ast
        from types import SimpleNamespace

        fish_id = self.item_service.add_fish_template({
            "name": "幽冥幻影鳐", "rarity": 6, "base_value": 2,
            "min_weight": 100, "max_weight": 100,
            "is_event_only": True, "event_tag": "2026万圣节",
            "sell_currency": "premium",
        })
        self.inv_repo.add_fish_to_inventory("u_player_1", fish_id, 2, quality_level=0, unit_value=2)
        path = Path(__file__).resolve().parents[1] / "handlers" / "inventory_handlers.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        pond_node = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "pond")
        module = ast.fix_missing_locations(ast.Module(body=[pond_node], type_ignores=[]))
        namespace = {"AstrMessageEvent": object, "format_rarity_display": lambda rarity: "★" * rarity}
        exec(compile(module, str(path), "exec"), namespace)
        plugin = SimpleNamespace(inventory_service=self.inv_service, _get_effective_user_id=lambda event: "u_player_1")
        event = SimpleNamespace(plain_result=lambda message: message)

        generator = namespace["pond"](plugin, event)
        with self.assertRaises(StopIteration) as result:
            generator.__anext__().send(None)
        message = result.exception.value
        self.assertIn("幽冥幻影鳐", message)
        self.assertIn("2026万圣节", message)
        self.assertIn("💎2高级货币 / 个", message)
        self.assertIn("总高级货币价值：4 高级货币", message)

    def test_unified_selling_and_dynamic_achievement_unlock(self):
        """测试金币鱼与高级货币鱼的统一卖出与即时动态成就达成"""
        # 添加金币鱼与高级货币鱼
        coin_fish_id = self.item_service.add_fish_template({
            "name": "南瓜金币鱼", "rarity": 2, "base_value": 100, "min_weight": 100, "max_weight": 300,
            "is_event_only": True, "event_tag": "春节", "sell_currency": "coins"
        })
        prem_fish_id = self.item_service.add_fish_template({
            "name": "幽灵魔鬼鱼", "rarity": 5, "base_value": 12, "min_weight": 500, "max_weight": 2000,
            "is_event_only": True, "event_tag": "春节", "sell_currency": "premium"
        })

        ev_res = self.fest_service.save_event({
            "event_key": "h_event",
            "name": "春节活动",
            "is_enabled": True,
        })
        event_id = ev_res["event_id"]

        # 添加动态成就：钓获 2 条幽灵魔鬼鱼
        ach_res = self.fest_service.save_festival_achievement({
            "event_id": event_id,
            "name": "幽灵克星",
            "description": "捕获 2 条幽灵魔鬼鱼",
            "condition_type": "catch_specific_fish",
            "condition_params": {"fish_id": prem_fish_id},
            "target_value": 2,
            "reward_coins": 1000,
            "reward_premium": 25,
            "reward_title": "驱魔钓者",
            "is_enabled": True,
        })
        self.assertTrue(ach_res["success"])
        ach_id = ach_res["achievement_id"]
        self.assertGreaterEqual(ach_id, 10001)

        # 放入鱼塘：2 条金币鱼 (100 * 2 = 200 金币)，1 条普通高级货币鱼 (12 高级货币)，1 条高品质高级货币鱼 (24 高级货币)
        self.inv_repo.add_fish_to_inventory("u_player_1", coin_fish_id, 2, quality_level=0, unit_value=100)
        self.inv_repo.add_fish_to_inventory("u_player_1", prem_fish_id, 1, quality_level=0, unit_value=12)
        self.inv_repo.add_fish_to_inventory("u_player_1", prem_fish_id, 1, quality_level=1, unit_value=24)

        # 触发钓获计数 2 次
        self.ach_service.record_festival_fish_catch("u_player_1", prem_fish_id, "春节", 5, catches=2)

        # 验证成就立即达成并获得奖励 (金币 +1000, 高级货币 +25)
        u1 = self.user_repo.get_by_id("u_player_1")
        self.assertEqual(u1.coins, 2000 + 1000)
        self.assertEqual(u1.premium_currency, 5 + 25)

        # 执行统一卖鱼 /全部卖出
        sell_res = self.inv_service.sell_all_fish("u_player_1", keep_one=False)
        self.assertTrue(sell_res["success"])
        self.assertEqual(sell_res["sold_value"], 200)
        self.assertEqual(sell_res["sold_premium"], 36)  # 12 + 24 = 36
        self.assertIn("200 金币", sell_res["message"])
        self.assertIn("36 高级货币", sell_res["message"])

        # 最终玩家余额包含卖鱼入账
        u_final = self.user_repo.get_by_id("u_player_1")
        self.assertEqual(u_final.coins, 3000 + 200)
        self.assertEqual(u_final.premium_currency, 30 + 36)

        # 验证成就列表分类
        ach_data = self.ach_service.get_user_achievements("u_player_1")
        fest_achs = [a for a in ach_data["achievements"] if a["category"] == "节日"]
        self.assertEqual(len(fest_achs), 1)
        self.assertIsNotNone(fest_achs[0]["completed_at"])


if __name__ == "__main__":
    unittest.main()
