import logging
import json
import importlib
import sqlite3
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

if "astrbot.api" not in sys.modules:
    astrbot = sys.modules.setdefault("astrbot", types.ModuleType("astrbot"))
    api = types.ModuleType("astrbot.api")
    api.logger = logging.getLogger(__name__)
    astrbot.api = sys.modules["astrbot.api"] = api

from core.domain.models import Exchange, FishingRecord, GachaPool, GachaPoolItem, Item, Rod, User
from core.repositories.sqlite_exchange_repo import SqliteExchangeRepository
from core.repositories.sqlite_gacha_repo import SqliteGachaRepository
from core.repositories.sqlite_bank_repo import SqliteBankRepository
from core.repositories.sqlite_inventory_repo import SqliteInventoryRepository
from core.repositories.sqlite_log_repo import SqliteLogRepository
from core.repositories.sqlite_loan_repo import SqliteLoanRepository
from core.repositories.sqlite_market_repo import SqliteMarketRepository
from core.repositories.sqlite_red_packet_repo import SqliteRedPacketRepository
from core.repositories.sqlite_shop_repo import SqliteShopRepository
from core.repositories.sqlite_user_repo import SqliteUserRepository
from core.services.gacha_service import GachaService
from core.services.loan_service import LoanService
from core.services.market_service import MarketService
from core.services.bank_service import BankService
from core.services.exchange_price_service import ExchangePriceService
from core.services.fishing_service import FishingService
from core.services.user_service import UserService
from core.services.red_packet_service import RedPacketService
from core.services.shop_service import ShopService
from core.utils import get_last_reset_time, get_now, get_server_now


class PlayerTransactionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db_path = str(Path(directory.name) / "fixture.db")
        self.repo = SqliteUserRepository(db_path)
        self.conn = self.repo._get_connection()
        self.addCleanup(self.conn.close)
        columns = [field.name for field in fields(User) if field.name != "user_id"]
        self.conn.execute(f"CREATE TABLE users (user_id TEXT PRIMARY KEY, {', '.join(columns)})")
        self.conn.execute(
            """CREATE TABLE taxes (
                tax_id INTEGER PRIMARY KEY, user_id TEXT, tax_amount INTEGER,
                tax_rate REAL, original_amount INTEGER, balance_after INTEGER,
                tax_type TEXT, timestamp TEXT
            )"""
        )
        for user_id in ("sender", "receiver", "other"):
            self.repo.add(User(
                user_id=user_id, nickname=user_id, created_at=get_now(),
                coins=100 if user_id == "sender" else 20,
            ))
        self.service = UserService(
            self.repo, SqliteLogRepository(db_path), None, None, None, {},
        )

    def balances(self):
        return tuple(self.repo.get_by_id(key).coins for key in ("sender", "receiver", "other"))

    def test_platform_nickname_sync_only_updates_existing_human_profile(self):
        with self.conn:
            self.conn.execute("UPDATE users SET is_ai = 1 WHERE user_id = 'other'")
        self.repo.sync_platform_nickname("sender", "新 QQ 昵称")
        with patch.object(self.repo, "write_transaction", side_effect=AssertionError("unexpected write")):
            self.repo.sync_platform_nickname("sender", "新 QQ 昵称")
            self.repo.sync_platform_nickname("missing", "陌生人")
            self.repo.sync_platform_nickname("other", "AI 外部昵称")
        self.assertEqual(self.repo.get_by_id("sender").nickname, "新 QQ 昵称")
        self.assertEqual(self.repo.get_by_id("other").nickname, "other")
        self.assertIsNone(self.repo.get_by_id("missing"))
        self.assertEqual(self.balances(), (100, 20, 20))

    def test_transfer_commits_both_balances_and_tax(self):
        self.assertTrue(self.service.transfer_coins("sender", "receiver", 40)["success"])
        self.assertEqual(self.balances(), (58, 60, 20))
        self.assertEqual(self.repo.get_by_id("receiver").max_coins, 60)
        self.assertEqual(
            tuple(self.conn.execute("SELECT tax_amount, original_amount, balance_after FROM taxes").fetchone()),
            (2, 100, 58),
        )

    def test_transfer_rolls_back_when_credit_or_tax_fails(self):
        for statement in (
            "BEFORE UPDATE OF coins ON users WHEN OLD.user_id = 'receiver'",
            "BEFORE INSERT ON taxes",
        ):
            with self.subTest(statement=statement):
                self.conn.execute(f"""
                    CREATE TRIGGER reject_write {statement}
                    BEGIN SELECT RAISE(ABORT, 'injected failure'); END
                """)
                try:
                    self.assertFalse(self.service.transfer_coins("sender", "receiver", 40)["success"])
                    self.assertEqual(self.balances(), (100, 20, 20))
                    self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM taxes").fetchone()[0], 0)
                finally:
                    self.conn.execute("DROP TRIGGER reject_write")
        self.assertTrue(self.service.transfer_coins("sender", "receiver", 40)["success"])

    def test_concurrent_transfers_cannot_spend_same_balance(self):
        ready = Barrier(2, timeout=5)

        def transfer(receiver):
            try:
                ready.wait()
                return self.service.transfer_coins("sender", receiver, 80)["success"]
            finally:
                self.repo._get_connection().close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(transfer, ("receiver", "other"), chunksize=1))
        self.assertEqual(sum(results), 1)
        self.assertEqual(self.balances()[0], 16)
        self.assertEqual(sorted(self.balances()[1:]), [20, 100])

    def test_nickname_and_admin_profile_writes_preserve_concurrent_credit(self):
        lookup = self.repo.get_by_id

        def lookup_then_credit(user_id, **kwargs):
            user = lookup(user_id, **kwargs)
            with sqlite3.connect(self.repo.db_path) as connection:
                connection.execute("UPDATE users SET coins = coins + 40 WHERE user_id = ?", (user_id,))
            connection.close()
            return user

        self.repo.get_by_id = lookup_then_credit
        try:
            self.assertTrue(self.service.update_nickname("sender", "new")["success"])
            self.assertTrue(self.service.update_user_for_admin("sender", {"nickname": "admin"})["success"])
        finally:
            self.repo.get_by_id = lookup
        self.assertEqual(self.balances()[0], 180)
        self.assertEqual(self.repo.get_by_id("sender").nickname, "admin")

    def test_concurrent_clamped_admin_deductions_do_not_lose_or_duplicate_debits(self):
        ready = Barrier(2, timeout=5)
        def deduct(_):
            try:
                ready.wait()
                return self.repo.deduct_balance_up_to("sender", 80)
            finally:
                self.repo._get_connection().close()
        with ThreadPoolExecutor(max_workers=2) as executor:
            deductions = list(executor.map(deduct, range(2)))
        self.assertEqual(sorted(deductions), [20, 80])
        self.assertEqual(self.balances()[0], 0)
        self.assertEqual(self.repo.get_by_id("sender").nickname, "sender")

    def test_instant_sicbo_rolls_back_balance_if_cooldown_write_fails(self):
        from tests.test_hextech_expansion_games import make_service, make_user
        service = make_service([make_user("sender")])
        service.user_repo = self.repo
        self.conn.execute("""CREATE TRIGGER reject_sicbo BEFORE UPDATE OF last_sicbo_time ON users
            BEGIN SELECT RAISE(ABORT, 'injected sicbo failure'); END""")
        with patch("astrbot_plugin_fishing.core.services.game_mechanics_service.random.randint", side_effect=[1, 2, 3]):
            with self.assertRaises(sqlite3.IntegrityError):
                service.play_sicbo("sender", "小", 10)
        self.assertEqual(self.balances()[0], 100)
        self.assertIsNone(self.repo.get_by_id("sender").last_sicbo_time)
        self.conn.execute("DROP TRIGGER reject_sicbo")
        with patch("astrbot_plugin_fishing.core.services.game_mechanics_service.random.randint", side_effect=[1, 2, 3]):
            self.assertTrue(service.play_sicbo("sender", "小", 10)["win"])
        self.assertEqual(self.balances()[0], 110)
        self.assertFalse(service.play_sicbo("sender", "小", 10)["success"])
        self.assertEqual(self.balances()[0], 110)

    def test_balance_guard_uses_full_price_even_with_rewards(self):
        with self.repo.write_transaction() as connection:
            self.assertFalse(self.repo.apply_balance_delta(
                connection, "sender", coins_delta=-1, required_coins=101,
            ))
        self.assertEqual(self.balances()[0], 100)

    def test_zone_pass_relocation_preserves_credit_from_another_writer(self):
        lookup = self.repo.get_by_id

        def lookup_then_credit(user_id):
            user = lookup(user_id)
            with sqlite3.connect(self.repo.db_path) as conn:
                conn.execute("UPDATE users SET coins = coins + 40 WHERE user_id = ?", (user_id,))
            conn.close()
            return user

        inventory = types.SimpleNamespace(
            get_zone_by_id=lambda _: types.SimpleNamespace(
                requires_pass=True, required_item_id=1, name="通行证鱼区",
            ),
            get_user_item_inventory=lambda _: {},
        )
        service = FishingService(
            self.repo, inventory, types.SimpleNamespace(get_item_by_id=lambda _: None),
            types.SimpleNamespace(add_log=lambda *args: None), None, None, None, {},
        )
        self.repo.get_by_id = lookup_then_credit
        try:
            relocated = service._check_zone_pass("sender")
        finally:
            self.repo.get_by_id = lookup
        self.assertEqual(relocated["user_id"], "sender")
        self.assertEqual(self.balances()[0], 140)
        self.assertEqual(self.repo.get_by_id("sender").fishing_zone_id, 1)

    def test_fishing_log_and_aggregate_join_caller_transaction(self):
        self.conn.executescript("""
            CREATE TABLE fishing_records (
                record_id INTEGER PRIMARY KEY, user_id TEXT, fish_id INTEGER,
                weight INTEGER, value INTEGER, rod_instance_id INTEGER,
                accessory_instance_id INTEGER, bait_id INTEGER, timestamp TEXT,
                is_king_size INTEGER
            );
            CREATE TABLE user_fish_stats (
                user_id TEXT, fish_id INTEGER, first_caught_at TEXT, last_caught_at TEXT,
                max_weight INTEGER, min_weight INTEGER, total_caught INTEGER, total_weight INTEGER,
                PRIMARY KEY(user_id, fish_id)
            );
        """)
        record = FishingRecord(
            record_id=0, user_id="sender", fish_id=1, weight=10, value=20,
            timestamp=get_now(), rod_instance_id=None, accessory_instance_id=None, bait_id=None,
        )
        with self.assertRaisesRegex(RuntimeError, "injected"):
            with self.repo.write_transaction() as conn:
                self.assertTrue(self.repo.apply_balance_delta(conn, "sender", coins_delta=-10))
                self.service.log_repo.add_fishing_record(record, conn=conn)
                raise RuntimeError("injected")
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM fishing_records").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_fish_stats").fetchone()[0], 0)
        self.addCleanup(self.service.log_repo._get_connection().close)
        self.assertTrue(self.service.log_repo.add_fishing_record(record))
        self.assertEqual(self.conn.execute("SELECT total_caught FROM user_fish_stats").fetchone()[0], 1)

    def _fishing_service(self):
        from tests.test_hextech_fishing import Fish, make_service
        from core.services.achievement_service import AchievementService
        from core.repositories.sqlite_achievement_repo import SqliteAchievementRepository
        self.conn.executescript("""
            CREATE TABLE fishing_zones (
                id INTEGER PRIMARY KEY, name TEXT, description TEXT, daily_rare_fish_quota INTEGER,
                rare_fish_caught_today INTEGER, rare_fish_quota_per_cycle INTEGER,
                rare_fish_caught_this_cycle INTEGER, rare_fish_quota_last_reset_at TEXT,
                fishing_cost INTEGER
            );
            INSERT INTO fishing_zones VALUES (1, '鱼区', '', 10, 0, 10, 0, NULL, 10);
            CREATE TABLE zone_fish_mapping (zone_id INTEGER, fish_id INTEGER);
            INSERT INTO zone_fish_mapping VALUES (1, 1);
            CREATE TABLE user_fish_inventory (
                user_id TEXT, fish_id INTEGER, quantity INTEGER, quality_level INTEGER, unit_value INTEGER,
                PRIMARY KEY(user_id, fish_id, quality_level, unit_value)
            );
            INSERT INTO user_fish_inventory VALUES ('sender', 2, 1, 0, 5);
            CREATE TABLE user_bait_inventory (user_id TEXT, bait_id INTEGER, quantity INTEGER,
                                             PRIMARY KEY(user_id, bait_id));
            INSERT INTO user_bait_inventory VALUES ('sender', 1, 2);
            CREATE TABLE user_rods (
                rod_instance_id INTEGER PRIMARY KEY, user_id TEXT, rod_id INTEGER,
                obtained_at TEXT, is_equipped INTEGER, is_locked INTEGER, is_in_showcase INTEGER,
                current_durability INTEGER, refine_level INTEGER
            );
            INSERT INTO user_rods VALUES (1, 'sender', 1, NULL, 1, 0, 0, 1, 1);
            CREATE TABLE user_accessories (
                accessory_instance_id INTEGER PRIMARY KEY, user_id TEXT, is_equipped INTEGER
            );
            CREATE TABLE fishing_records (
                record_id INTEGER PRIMARY KEY, user_id TEXT, fish_id INTEGER,
                weight INTEGER, value INTEGER, rod_instance_id INTEGER,
                accessory_instance_id INTEGER, bait_id INTEGER, timestamp TEXT, is_king_size INTEGER
            );
            CREATE TABLE user_fish_stats (
                user_id TEXT, fish_id INTEGER, first_caught_at TEXT, last_caught_at TEXT,
                max_weight INTEGER, min_weight INTEGER, total_caught INTEGER, total_weight INTEGER,
                PRIMARY KEY(user_id, fish_id)
            );
            CREATE TABLE achievement_counters (user_id TEXT, metric TEXT, value INTEGER,
                                              PRIMARY KEY(user_id, metric));
            UPDATE users SET current_bait_id=1, equipped_rod_instance_id=1, fish_pond_capacity=1
            WHERE user_id='sender';
        """)
        bait = types.SimpleNamespace(bait_id=1, duration_minutes=0, quantity_modifier=1,
                    rare_chance_modifier=0, success_rate_modifier=0, garbage_reduction_modifier=0,
                    value_modifier=1)
        fish = Fish(1, "测试鱼", 4, 20, 10, 10)
        service, _, _, _ = make_service(None, [fish], [0, 0, 0, 1], bait=bait)
        service.user_repo = self.repo
        service.inventory_repo = SqliteInventoryRepository(self.repo.db_path)
        self.addCleanup(service.inventory_repo._connection_manager.close_connection)
        service.item_template_repo.get_rod_by_id = lambda _: Rod(1, "竿", 1, "shop")
        service.log_repo = self.service.log_repo
        achievement = AchievementService.__new__(AchievementService)
        achievement.achievement_repo = SqliteAchievementRepository(self.repo.db_path)
        achievement.item_template_repo = None
        achievement.festival_event_service = None
        achievement._dynamic_achievements = []
        service.achievement_service = achievement
        return service

    def test_fishing_rolls_back_bait_eviction_quota_gear_logs_and_balance_together(self):
        service = self._fishing_service()
        for table, operation in (("fishing_records", "INSERT"), ("achievement_counters", "INSERT"),
                                 ("users", "UPDATE OF coins")):
            with self.subTest(table=table):
                self.conn.execute(f"""CREATE TRIGGER reject_fishing BEFORE {operation} ON {table}
                    BEGIN SELECT RAISE(ABORT, 'injected fishing failure'); END""")
                with patch("core.services.fishing_service.random.random", return_value=0.5):
                    with self.assertRaises(sqlite3.IntegrityError):
                        service.go_fish("sender")
                self.assertEqual(self.balances()[0], 100)
                self.assertEqual(tuple(self.conn.execute(
                    "SELECT fish_id, quantity FROM user_fish_inventory").fetchone()), (2, 1))
                self.assertEqual(self.conn.execute("SELECT quantity FROM user_bait_inventory").fetchone()[0], 2)
                self.assertEqual(tuple(self.conn.execute(
                    "SELECT current_durability, is_equipped FROM user_rods").fetchone()), (1, 1))
                self.assertEqual(self.conn.execute("SELECT rare_fish_caught_today FROM fishing_zones").fetchone()[0], 0)
                for name in ("fishing_records", "user_fish_stats", "achievement_counters"):
                    self.assertEqual(self.conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0], 0)
                self.conn.execute("DROP TRIGGER reject_fishing")
        with patch("core.services.fishing_service.random.random", return_value=0.5):
            self.assertTrue(service.go_fish("sender")["success"])
        self.assertEqual(self.balances()[0], 90)
        self.assertEqual(self.repo.get_by_id("sender").total_fishing_count, 1)
        self.assertIsNone(self.repo.get_by_id("sender").equipped_rod_instance_id)
        self.assertEqual(tuple(self.conn.execute("SELECT fish_id, quantity FROM user_fish_inventory").fetchone()), (1, 1))
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_bait_inventory").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT rare_fish_caught_today FROM fishing_zones").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT total_caught FROM user_fish_stats").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT value FROM achievement_counters WHERE metric='fest_fish_catch:1'").fetchone()[0], 1)

    def test_empty_fishing_keeps_cost_and_bait_without_catch_or_gear_damage(self):
        service = self._fishing_service()
        with patch("core.services.fishing_service.random.random", return_value=0.99):
            self.assertFalse(service.go_fish("sender")["success"])
        user = self.repo.get_by_id("sender")
        self.assertEqual(user.coins, 90)
        self.assertIsNotNone(user.last_fishing_time)
        self.assertEqual(user.total_fishing_count, 0)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_bait_inventory").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT current_durability FROM user_rods").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM fishing_records").fetchone()[0], 0)

    def _checkin_service(self):
        self.conn.execute("CREATE TABLE check_ins (user_id TEXT, check_in_date TEXT, PRIMARY KEY(user_id, check_in_date))")
        self.conn.commit()
        self.service.gacha_service = types.SimpleNamespace(get_daily_free_pool=lambda: None)
        self.service.config = {"signin": {"base_reward_coins_min": 100, "base_reward_coins_max": 100,
                                        "base_reward_premium_min": 1, "base_reward_premium_max": 1}}
        return self.service

    def test_signin_record_and_rewards_roll_back_then_retry_pays_once(self):
        service = self._checkin_service()
        self.conn.execute("""CREATE TRIGGER reject_signin BEFORE UPDATE OF coins ON users
            BEGIN SELECT RAISE(ABORT, 'injected signin failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            service.daily_sign_in("sender")
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM check_ins").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_signin")
        self.assertTrue(service.daily_sign_in("sender")["success"])
        self.assertFalse(service.daily_sign_in("sender")["success"])
        user = self.repo.get_by_id("sender")
        self.assertEqual((user.coins, user.max_coins, user.premium_currency, user.consecutive_login_days),
                         (200, 200, 1, 1))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM check_ins").fetchone()[0], 1)

    def test_makeup_record_fee_and_monthly_count_roll_back_together(self):
        service = self._checkin_service()
        self.repo.adjust_balance("sender", premium_currency_delta=5)
        self.conn.execute("""CREATE TRIGGER reject_makeup BEFORE UPDATE OF premium_currency ON users
            BEGIN SELECT RAISE(ABORT, 'injected makeup failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            service.makeup_sign_in("sender")
        user = self.repo.get_by_id("sender")
        self.assertEqual((user.premium_currency, user.makeup_count), (5, 0))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM check_ins").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_makeup")
        result = service.makeup_sign_in("sender")
        self.assertTrue(result["success"])
        self.assertEqual(result["cost"], 1)
        user = self.repo.get_by_id("sender")
        self.assertEqual((user.premium_currency, user.makeup_count), (4, 1))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM check_ins").fetchone()[0], 1)

    def test_aquarium_transfer_rolls_back_all_price_lots_in_both_directions(self):
        from core.services.aquarium_service import AquariumService
        fishing = self._fishing_service()
        self.conn.executescript("""
            CREATE TABLE user_aquarium (
                user_id TEXT, fish_id INTEGER, quantity INTEGER, quality_level INTEGER,
                unit_value INTEGER, added_at TEXT,
                PRIMARY KEY(user_id, fish_id, quality_level, unit_value)
            );
            INSERT INTO user_fish_inventory VALUES ('sender', 1, 1, 0, 20);
            INSERT INTO user_fish_inventory VALUES ('sender', 1, 1, 0, 40);
        """)
        service = AquariumService(fishing.inventory_repo, self.repo, fishing.item_template_repo)
        self.conn.execute("""CREATE TRIGGER reject_aquarium BEFORE INSERT ON user_aquarium WHEN NEW.unit_value=40
            BEGIN SELECT RAISE(ABORT, 'injected aquarium failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            service.add_fish_to_aquarium("sender", 1, 2)
        self.assertEqual(self.conn.execute("SELECT SUM(quantity) FROM user_fish_inventory WHERE fish_id=1").fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_aquarium").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_aquarium")
        self.assertTrue(service.add_fish_to_aquarium("sender", 1, 2)["success"])
        self.assertEqual([row[0] for row in self.conn.execute("SELECT unit_value FROM user_aquarium ORDER BY unit_value")], [20, 40])
        self.conn.execute("""CREATE TRIGGER reject_pond_return BEFORE INSERT ON user_fish_inventory WHEN NEW.unit_value=40
            BEGIN SELECT RAISE(ABORT, 'injected pond return failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            service.remove_fish_from_aquarium("sender", 1, 2)
        self.assertEqual(self.conn.execute("SELECT SUM(quantity) FROM user_aquarium").fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_fish_inventory WHERE fish_id=1").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_pond_return")
        self.assertTrue(service.remove_fish_from_aquarium("sender", 1, 2)["success"])
        self.assertEqual([row[0] for row in self.conn.execute("SELECT unit_value FROM user_fish_inventory WHERE fish_id=1 ORDER BY unit_value")], [20, 40])

    def test_cat_adoption_and_treatment_roll_back_fee_and_cat_state(self):
        from core.services.cat_service import CatService
        from core.repositories.sqlite_cat_repo import SQLiteCatRepository
        from core.database.connection_manager import DatabaseConnectionManager
        importlib.import_module("core.database.migrations.042_add_cat_system").up(self.conn.cursor())
        self.conn.execute("INSERT INTO cats (cat_id, name) VALUES (1, '猫咪')")
        self.conn.execute("INSERT INTO cat_diseases (disease_id, name, treatment_cost) VALUES (1, '测试病', 20)")
        self.conn.commit()
        manager = DatabaseConnectionManager(self.repo.db_path)
        self.addCleanup(manager.close_connection)
        service = CatService(SQLiteCatRepository(manager), self.repo, None, None,
                             self.service.log_repo, None, {"cat": {"adopt_cost": 30}})
        self.conn.execute("""CREATE TRIGGER reject_cat BEFORE INSERT ON user_cat_instances
            BEGIN SELECT RAISE(ABORT, 'injected cat adoption failure'); END""")
        self.assertFalse(service.adopt_cat("sender")["success"])
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_cat_instances").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_cat")
        adopted = service.adopt_cat("sender")
        self.assertTrue(adopted["success"])
        self.assertEqual(self.balances()[0], 70)
        cat_id = adopted["cat"].cat_instance_id
        self.conn.execute("UPDATE user_cat_instances SET health=70 WHERE cat_instance_id=?", (cat_id,))
        self.conn.execute("INSERT INTO user_cat_diseases (user_id, cat_instance_id, disease_id, disease_name) VALUES ('sender', ?, 1, '测试病')", (cat_id,))
        self.conn.commit()
        service._get_cat_diseases = lambda **kwargs: [{"disease_id": 1, "treatment_cost": 20}]
        self.conn.execute("""CREATE TRIGGER reject_cat_health BEFORE UPDATE ON user_cat_instances
            BEGIN SELECT RAISE(ABORT, 'injected cat treatment failure'); END""")
        self.assertFalse(service.treat_cat("sender", cat_id)["success"])
        self.assertEqual(self.balances()[0], 70)
        self.assertEqual(self.conn.execute("SELECT is_treated FROM user_cat_diseases").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_cat_health")
        self.assertTrue(service.treat_cat("sender", cat_id)["success"])
        self.assertEqual(self.balances()[0], 50)
        self.assertEqual(self.conn.execute("SELECT is_treated FROM user_cat_diseases").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT health FROM user_cat_instances").fetchone()[0], 90)

    def test_wipe_bomb_rolls_back_balance_attempt_counter_and_log_before_upload(self):
        from tests.test_hextech_expansion_games import make_service, make_user
        from unittest.mock import Mock
        service = make_service([make_user("sender")])
        service.user_repo = self.repo
        service.log_repo = self.service.log_repo
        self.conn.executescript("""
            CREATE TABLE wipe_bomb_log (
                log_id INTEGER PRIMARY KEY, user_id TEXT, contribution_amount INTEGER,
                reward_multiplier REAL, reward_amount INTEGER, timestamp TEXT
            );
            CREATE TABLE achievement_counters (user_id TEXT, metric TEXT, value INTEGER,
                                              PRIMARY KEY(user_id, metric));
        """)
        submit = Mock()
        service.register_background_submitter(submit)
        self.conn.execute("""CREATE TRIGGER reject_wipe_log BEFORE INSERT ON wipe_bomb_log
            BEGIN SELECT RAISE(ABORT, 'injected wipe failure'); END""")
        with patch("astrbot_plugin_fishing.core.services.game_mechanics_service.weighted_random_choice", return_value=(1, 1, 1)):
            with self.assertRaises(sqlite3.IntegrityError):
                service.perform_wipe_bomb("sender", 10)
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.repo.get_by_id("sender").wipe_bomb_attempts_today, 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM wipe_bomb_log").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM achievement_counters").fetchone()[0], 0)
        submit.assert_not_called()
        self.conn.execute("DROP TRIGGER reject_wipe_log")
        self.assertTrue(service.perform_wipe_bomb("sender", 10)["success"])
        self.assertEqual(self.repo.get_by_id("sender").wipe_bomb_attempts_today, 1)
        self.assertEqual(self.conn.execute("SELECT value FROM achievement_counters WHERE metric='wipe_completed'").fetchone()[0], 1)
        submit.assert_called_once()

    def test_wheel_cashout_and_protection_roll_back_with_round_state(self):
        from tests.test_hextech_expansion_games import make_service, make_user
        market = self._market_service()
        service = make_service([make_user("sender")])
        service.user_repo = self.repo
        service.inventory_repo = market.inventory_repo
        service.WHEEL_OF_FATE_CONFIG = {"min_entry_fee": 1, "max_entry_fee": 100,
            "cooldown_seconds": 0, "timeout_seconds": 60,
            "levels": [{"success_rate": 1, "multiplier": 2}, {"success_rate": 1, "multiplier": 2}]}
        self.conn.execute("CREATE TABLE achievement_counters (user_id TEXT, metric TEXT, value INTEGER, PRIMARY KEY(user_id, metric))")
        self.conn.commit()
        self.assertEqual(service.start_wheel_of_fate("sender", 10)["status"], "ongoing")
        self.assertEqual(self.balances()[0], 90)
        self.conn.execute("""CREATE TRIGGER reject_wheel_state BEFORE UPDATE OF in_wheel_of_fate ON users
            BEGIN SELECT RAISE(ABORT, 'injected wheel state failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            service.continue_wheel_of_fate("sender")
        user = self.repo.get_by_id("sender")
        self.assertEqual((user.coins, user.wof_current_level, user.wof_current_prize), (90, 1, 20))
        self.assertTrue(user.in_wheel_of_fate)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM achievement_counters").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_wheel_state")
        self.assertTrue(service.continue_wheel_of_fate("sender")["success"])
        self.assertEqual(self.balances()[0], 130)
        self.assertFalse(self.repo.get_by_id("sender").in_wheel_of_fate)
        self.assertFalse(service.cash_out_wheel_of_fate("sender")["success"])
        self.assertEqual(self.balances()[0], 130)
        self.assertEqual(self.conn.execute("SELECT value FROM achievement_counters WHERE metric='wheel_completed'").fetchone()[0], 1)
        # 新一局处于补救窗口，最终状态写入失败时恢复护符和内存标识。
        self.conn.execute("UPDATE users SET in_wheel_of_fate=1, wof_current_level=0, wof_current_prize=10, wof_entry_fee=10, wof_used_protection=0 WHERE user_id='sender'")
        self.conn.commit()
        service._wof_pending_protection["sender"] = True
        charm = Item(1, "逆转天平", 1, effect_type="WOF_PROTECTION")
        service.item_template_repo.get_all_items = lambda: [charm]
        self.conn.execute("""CREATE TRIGGER reject_wheel_state BEFORE UPDATE OF in_wheel_of_fate ON users
            BEGIN SELECT RAISE(ABORT, 'injected wheel protection failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            service.continue_wheel_of_fate("sender")
        self.assertTrue(service._wof_pending_protection["sender"])
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_items").fetchone()[0], 3)
        self.conn.execute("DROP TRIGGER reject_wheel_state")
        self.assertEqual(service.continue_wheel_of_fate("sender")["status"], "ongoing")
        self.assertNotIn("sender", service._wof_pending_protection)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_items").fetchone()[0], 2)
        self.assertTrue(self.repo.get_by_id("sender").wof_used_protection)

    def _social_service(self):
        from tests.test_hextech_expansion_games import make_service, make_user
        from core.repositories.sqlite_user_buff_repo import SqliteUserBuffRepository
        from core.repositories.sqlite_statistics_repo import SqliteStatisticsRepository
        fishing = self._fishing_service()
        self.conn.executescript("""
            INSERT INTO user_fish_inventory VALUES ('receiver', 1, 120, 0, 20);
            CREATE TABLE user_buffs (id INTEGER PRIMARY KEY, user_id TEXT,
                buff_type TEXT, payload TEXT, started_at TEXT, expires_at TEXT);
            CREATE TABLE statistics_logs (id INTEGER PRIMARY KEY, user_id TEXT, target_id TEXT,
                action_type TEXT, success INTEGER, fish_count INTEGER, coin_amount INTEGER,
                details TEXT, created_at TEXT);
        """)
        service = make_service([make_user("sender"), make_user("receiver")])
        service.user_repo = self.repo
        service.inventory_repo = fishing.inventory_repo
        service.item_template_repo = fishing.item_template_repo
        service.buff_repo = SqliteUserBuffRepository(self.repo.db_path)
        service.statistics_repo = SqliteStatisticsRepository(self.repo.db_path)
        return service

    def test_steal_rolls_back_fish_shield_cooldown_and_attack_record_together(self):
        service = self._social_service()
        payload = '{"layers":0,"max_layers":2,"broken_steals":0,"break_threshold":3}'
        self.conn.execute("INSERT INTO user_buffs VALUES (1, 'receiver', 'STEAL_PROTECTION_BUFF', ?, '2026-01-01 00:00:00', NULL)", (payload,))
        self.conn.commit()
        for table in ("user_fish_inventory", "statistics_logs"):
            with self.subTest(table=table):
                self.conn.execute(f"""CREATE TRIGGER reject_steal BEFORE INSERT ON {table}
                    BEGIN SELECT RAISE(ABORT, 'injected steal failure'); END""")
                with self.assertRaises(sqlite3.IntegrityError):
                    service.steal_fish("sender", "receiver")
                self.assertEqual(self.conn.execute("SELECT quantity FROM user_fish_inventory WHERE user_id='receiver'").fetchone()[0], 120)
                self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_fish_inventory WHERE user_id='sender' AND fish_id=1").fetchone()[0], 0)
                self.assertEqual(self.conn.execute("SELECT payload FROM user_buffs").fetchone()[0], payload)
                self.assertIsNone(self.repo.get_by_id("sender").last_steal_time)
                self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM statistics_logs").fetchone()[0], 0)
                self.conn.execute("DROP TRIGGER reject_steal")
        self.assertTrue(service.steal_fish("sender", "receiver")["success"])
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_fish_inventory WHERE user_id='receiver'").fetchone()[0], 119)
        self.assertEqual(json.loads(self.conn.execute("SELECT payload FROM user_buffs").fetchone()[0])["broken_steals"], 1)
        self.assertIsNotNone(self.repo.get_by_id("sender").last_steal_time)
        self.assertEqual(self.conn.execute("SELECT success FROM statistics_logs").fetchone()[0], 1)

    def test_electric_penalty_boost_and_successful_catch_join_attack_record(self):
        service = self._social_service()
        payload = '{"bonus_rate":0.1,"max_rate":1,"fish_count_multiplier":1}'
        self.conn.execute("INSERT INTO user_buffs VALUES (1, 'sender', 'ELECTRIC_FISH_SUCCESS_BOOST', ?, '2026-01-01 00:00:00', NULL)", (payload,))
        self.conn.commit()
        service.config = {"electric_fish": {"base_success_rate": 0.5, "max_penalty_rate": 0.2}}
        self.conn.execute("""CREATE TRIGGER reject_electric BEFORE INSERT ON statistics_logs
            BEGIN SELECT RAISE(ABORT, 'injected electric attack record failure'); END""")
        for success in (False, True):
            with self.subTest(success=success):
                with patch("astrbot_plugin_fishing.core.services.game_mechanics_service.random.random", return_value=0 if success else 0.99), patch("astrbot_plugin_fishing.core.services.game_mechanics_service.random.gauss", return_value=0.1):
                    with self.assertRaises(sqlite3.IntegrityError):
                        service.electric_fish("sender", "receiver")
                self.assertEqual(self.balances()[0], 100)
                self.assertIsNone(self.repo.get_by_id("sender").last_electric_fish_time)
                self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_buffs").fetchone()[0], 1)
                self.assertEqual(self.conn.execute("SELECT quantity FROM user_fish_inventory WHERE user_id='receiver'").fetchone()[0], 120)
        self.conn.execute("DROP TRIGGER reject_electric")
        with patch("astrbot_plugin_fishing.core.services.game_mechanics_service.random.random", return_value=0.99), patch("astrbot_plugin_fishing.core.services.game_mechanics_service.random.gauss", return_value=0.1):
            result = service.electric_fish("sender", "receiver")
        self.assertFalse(result["success"])
        self.assertLess(self.balances()[0], 100)
        self.assertIsNotNone(self.repo.get_by_id("sender").last_electric_fish_time)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_buffs").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT success FROM statistics_logs").fetchone()[0], 0)

    def test_slot_charge_payout_jackpot_streak_and_limit_roll_back_together(self):
        from core.services.slot_service import SlotService, SlotSymbol
        from unittest.mock import Mock
        importlib.import_module("core.database.migrations.079_add_slot_game_state").up(self.conn.cursor())
        self.repo.adjust_balance("sender", coins_delta=99900)
        config = {"slot": {"initial_jackpot": 500, "daily_limit": 1}}
        service = SlotService(self.repo, None, config)
        callback = Mock()
        service.set_gambling_record_callback(callback)
        self.conn.execute("""CREATE TRIGGER reject_slot_state BEFORE UPDATE ON slot_game_state
            BEGIN SELECT RAISE(ABORT, 'injected slot state failure'); END""")
        for symbols in ([SlotSymbol.FISH, SlotSymbol.CRAB, SlotSymbol.OCTOPUS], [SlotSymbol.FISH] * 3):
            with self.subTest(symbols=symbols):
                with patch.object(service, "_weighted_spin", return_value=symbols):
                    with self.assertRaises(sqlite3.IntegrityError):
                        service.spin("sender")
                self.assertEqual(self.balances()[0], 100000)
                self.assertEqual(service.jackpot_pool, 500)
                self.assertEqual(service._get_daily_usage("sender"), 0)
                self.assertNotIn("sender", service._lose_streak)
                self.assertNotIn("sender", service._history)
                callback.assert_not_called()
        self.conn.execute("DROP TRIGGER reject_slot_state")
        with patch.object(service, "_weighted_spin", return_value=[SlotSymbol.FISH, SlotSymbol.CRAB, SlotSymbol.OCTOPUS]):
            self.assertTrue(service.spin("sender")["success"])
        self.assertEqual(self.balances()[0], 90000)
        self.assertEqual(service.jackpot_pool, 700)
        callback.assert_called_once()
        reloaded = SlotService(self.repo, None, config)
        self.assertEqual(reloaded.jackpot_pool, 700)
        self.assertEqual(reloaded._lose_streak["sender"], 1)
        self.assertFalse(reloaded.spin("sender")["success"])
        self.assertEqual(self.balances()[0], 90000)

    def test_slot_imports_legacy_file_only_before_database_state_exists(self):
        from core.services.slot_service import SlotService
        importlib.import_module("core.database.migrations.079_add_slot_game_state").up(self.conn.cursor())
        directory = Path(self.repo.db_path).parent
        legacy = directory / "slot_state.json"
        legacy.write_text(json.dumps({"jackpot_pool": 1234, "daily_usage": {}, "lose_streak": {"sender": 4}}), encoding="utf-8")
        service = SlotService(self.repo, None, {}, str(directory))
        self.assertEqual(service.jackpot_pool, 1234)
        self.assertEqual(service._lose_streak["sender"], 4)
        legacy.write_text(json.dumps({"jackpot_pool": 9999}), encoding="utf-8")
        self.assertEqual(SlotService(self.repo, None, {}, str(directory)).jackpot_pool, 1234)

    def test_fishing_item_joins_capture_transaction_and_defers_postcommit_work(self):
        from core.services.inventory_service import InventoryService
        from core.services.item_effects.reset_fishing_cooldown_effect import ResetFishingCooldownEffect
        from unittest.mock import Mock
        fishing = self._fishing_service()
        fishing._record_fishing_statistics = Mock()
        self.conn.executescript("""
            CREATE TABLE user_items (user_id TEXT, item_id INTEGER, quantity INTEGER,
                                     PRIMARY KEY(user_id, item_id));
            INSERT INTO user_items VALUES ('sender', 1, 2);
        """)
        item = Item(1, "钓鱼道具", 1, effect_type="RESET_FISHING_COOLDOWN")
        effect = ResetFishingCooldownEffect(self.repo, fishing_service=fishing)
        inventory = InventoryService(fishing.inventory_repo, self.repo,
            types.SimpleNamespace(get_item_by_id=lambda _: item),
            types.SimpleNamespace(get_effect=lambda _: effect), None, {})
        self.conn.execute("""CREATE TRIGGER reject_fishing_item BEFORE UPDATE OF quantity ON user_items
            BEGIN SELECT RAISE(ABORT, 'injected fishing item consumption failure'); END""")
        with patch("core.services.fishing_service.random.random", return_value=0.5):
            self.assertFalse(inventory.use_item("sender", 1)["success"])
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_items").fetchone()[0], 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM fishing_records").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_bait_inventory").fetchone()[0], 2)
        fishing._record_fishing_statistics.assert_not_called()
        self.conn.execute("DROP TRIGGER reject_fishing_item")
        with patch("core.services.fishing_service.random.random", return_value=0.5):
            self.assertTrue(inventory.use_item("sender", 1)["success"])
        self.assertEqual(self.balances()[0], 90)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_items").fetchone()[0], 1)
        fishing._record_fishing_statistics.assert_called_once()
        # 合法空竿仍扣钓鱼费用，沿用未成功捕获时不消耗此道具的规则。
        with patch("core.services.fishing_service.random.random", return_value=0.99):
            self.assertFalse(inventory.use_item("sender", 1)["success"])
        self.assertEqual(self.balances()[0], 80)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_items").fetchone()[0], 1)

    def test_forecast_item_state_and_consumption_roll_back_together(self):
        from tests.test_hextech_expansion_games import make_service, make_user
        from core.services.inventory_service import InventoryService
        from core.services.item_effects.forecast_wipe_bomb_effect import ForecastWipeBombEffect
        market = self._market_service()
        game = make_service([make_user("sender")])
        game.user_repo = self.repo
        item = Item(1, "预测道具", 1, effect_type="FORECAST_WIPE_BOMB")
        effect = ForecastWipeBombEffect(self.repo, game_mechanics_service=game)
        inventory = InventoryService(market.inventory_repo, self.repo,
            types.SimpleNamespace(get_item_by_id=lambda _: item),
            types.SimpleNamespace(get_effect=lambda _: effect), None, {})
        self.conn.execute("""CREATE TRIGGER reject_forecast_item BEFORE UPDATE OF quantity ON user_items
            BEGIN SELECT RAISE(ABORT, 'injected forecast item consumption failure'); END""")
        with patch("astrbot_plugin_fishing.core.services.game_mechanics_service.random.random", return_value=0.5):
            self.assertFalse(inventory.use_item("sender", 1)["success"])
        self.assertIsNone(self.repo.get_by_id("sender").wipe_bomb_forecast)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_items").fetchone()[0], 3)
        self.conn.execute("DROP TRIGGER reject_forecast_item")
        with patch("astrbot_plugin_fishing.core.services.game_mechanics_service.random.random", return_value=0.5):
            self.assertTrue(inventory.use_item("sender", 1)["success"])
        self.assertIsNotNone(self.repo.get_by_id("sender").wipe_bomb_forecast)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_items").fetchone()[0], 2)

    def test_daily_tax_rolls_back_and_retry_resumes_the_current_period(self):
        now = get_now()
        period = get_last_reset_time(6, now=now)
        service = FishingService(
            self.repo, None, None, self.service.log_repo, None, None, None,
            {"tax": {"is_tax": True, "threshold": 10, "min_rate": 0.1}},
        )
        self.conn.execute("""
            CREATE TRIGGER reject_tax BEFORE INSERT ON taxes WHEN NEW.user_id = 'sender'
            BEGIN SELECT RAISE(ABORT, 'injected tax failure'); END
        """)
        with patch("core.services.fishing_service.get_now", return_value=now):
            with self.assertRaises(RuntimeError):
                service.run_daily_tax_period(period, lambda: False)
            self.assertEqual(self.balances(), (100, 18, 18))
            self.conn.execute("DROP TRIGGER reject_tax")
            service.run_daily_tax_period(period, lambda: False)
            service.run_daily_tax_period(period, lambda: False)
        self.assertEqual(self.balances(), (90, 18, 18))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM taxes").fetchone()[0], 3)

    def test_legacy_tax_records_are_recognized_on_both_period_boundaries(self):
        now = get_now()
        period = get_last_reset_time(6, now=now)
        next_period = period + timedelta(days=1)
        with self.repo.write_transaction() as conn:
            for user_id, timestamp in (("sender", period), ("receiver", next_period)):
                conn.execute(
                    "INSERT INTO taxes (user_id, tax_type, timestamp) VALUES (?, '每日资产税', ?)",
                    (user_id, timestamp.strftime("%Y-%m-%d %H:%M:%S")),
                )
            self.assertTrue(self.service.log_repo.has_daily_asset_tax(conn, "sender", period, next_period))
            self.assertFalse(self.service.log_repo.has_daily_asset_tax(conn, "receiver", period, next_period))

    def _red_packet_service(self):
        migration = importlib.import_module("core.database.migrations.040_add_red_packet_system")
        with self.conn:
            migration.up(self.conn.cursor())
        repo = SqliteRedPacketRepository(self.repo.db_path)
        self.addCleanup(repo._get_connection().close)
        return RedPacketService(repo, self.repo)

    def test_red_packet_send_claim_and_cleanup_failures_roll_back_balances(self):
        service = self._red_packet_service()
        self.repo.adjust_balance("sender", coins_delta=200)
        self.conn.execute("""
            CREATE TRIGGER reject_packet BEFORE INSERT ON red_packets
            BEGIN SELECT RAISE(ABORT, 'injected create failure'); END
        """)
        self.assertFalse(service.send_red_packet("sender", "group", "normal", 100, 2)["success"])
        self.assertEqual(self.balances(), (300, 20, 20))
        self.conn.execute("DROP TRIGGER reject_packet")
        packet_id = service.send_red_packet("sender", "group", "normal", 100, 2)["packet_id"]

        self.conn.execute("""
            CREATE TRIGGER reject_claim BEFORE INSERT ON red_packet_records
            BEGIN SELECT RAISE(ABORT, 'injected claim failure'); END
        """)
        self.assertFalse(service.claim_red_packet("receiver", "group", packet_id)["success"])
        self.assertEqual(self.balances(), (100, 20, 20))
        self.assertEqual(service.red_packet_repo.get_red_packet_by_id(packet_id).remaining_count, 2)
        self.conn.execute("DROP TRIGGER reject_claim")
        self.assertTrue(service.claim_red_packet("receiver", "group", packet_id)["success"])
        self.assertFalse(service.claim_red_packet("receiver", "group", packet_id)["success"])

        self.conn.execute("""
            CREATE TRIGGER reject_delete BEFORE DELETE ON red_packets
            BEGIN SELECT RAISE(ABORT, 'injected delete failure'); END
        """)
        self.assertFalse(service.clean_group_red_packets("group")["success"])
        self.assertEqual(self.balances(), (100, 120, 20))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM red_packet_records").fetchone()[0], 1)
        self.conn.execute("DROP TRIGGER reject_delete")
        self.assertEqual(service.clean_group_red_packets("group")["refund_amount"], 100)
        self.assertEqual(self.balances(), (200, 120, 20))
        self.assertEqual(service.clean_all_red_packets()["refund_amount"], 0)

    def test_red_packet_claim_last_share_is_serialized_and_old_rows_are_cleaned(self):
        service = self._red_packet_service()
        packet_id = service.send_red_packet("sender", "group", "normal", 100)["packet_id"]
        ready = Barrier(2, timeout=5)

        def claim(user_id):
            try:
                ready.wait()
                return service.claim_red_packet(user_id, "group", packet_id)["success"]
            finally:
                self.repo._get_connection().close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sum(executor.map(claim, ("receiver", "other"))), 1)
        self.assertEqual(sorted(self.balances()[1:]), [20, 120])
        with self.conn:
            self.conn.execute("UPDATE red_packets SET expires_at = datetime('now', '-3 days')")
        self.assertEqual(service.cleanup_expired_packets(), 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM red_packet_records").fetchone()[0], 0)

    def _shop_service(self):
        migration = importlib.import_module("core.database.migrations.021_refactor_shop_system")
        with self.conn:
            migration.up(self.conn.cursor())
            self.conn.executescript("""
                ALTER TABLE shop_item_costs ADD COLUMN quality_level INTEGER DEFAULT 0;
                ALTER TABLE shop_item_rewards ADD COLUMN quality_level INTEGER DEFAULT 0;
                CREATE TABLE user_items (
                    user_id TEXT, item_id INTEGER, quantity INTEGER, PRIMARY KEY(user_id, item_id)
                );
                CREATE TABLE user_fish_inventory (
                    user_id TEXT, fish_id INTEGER, quality_level INTEGER, unit_value INTEGER,
                    quantity INTEGER, PRIMARY KEY(user_id, fish_id, quality_level, unit_value)
                );
                CREATE TABLE user_aquarium (
                    user_id TEXT, fish_id INTEGER, quality_level INTEGER, unit_value INTEGER,
                    quantity INTEGER, added_at TEXT, PRIMARY KEY(user_id, fish_id, quality_level, unit_value)
                );
                CREATE TABLE user_rods (user_id TEXT);
                CREATE TABLE user_accessories (user_id TEXT);
                INSERT INTO shops (shop_id, name) VALUES (1, 'shop');
                INSERT INTO shop_items (item_id, shop_id, name, stock_total) VALUES (1, 1, 'offer', 1);
                INSERT INTO shop_item_costs (item_id, cost_type, cost_amount) VALUES (1, 'coins', 10);
                INSERT INTO shop_item_rewards (item_id, reward_type, reward_quantity) VALUES (1, 'coins', 2);
            """)
        shop = SqliteShopRepository(self.repo.db_path)
        inventory = SqliteInventoryRepository(self.repo.db_path)
        return ShopService(None, inventory, self.repo, shop)

    def test_shop_failure_rolls_back_mixed_quality_fish_cost_and_reward(self):
        service = self._shop_service()
        self.conn.executescript("""
            INSERT INTO user_fish_inventory VALUES ('sender', 1, 0, 20, 1);
            INSERT INTO user_aquarium VALUES ('sender', 1, 1, 40, 1, NULL);
            INSERT INTO shop_item_costs (item_id, cost_type, cost_amount, cost_item_id, quality_level)
            VALUES (1, 'fish', 1, 1, 0), (1, 'fish', 1, 1, 1);
            CREATE TRIGGER reject_purchase BEFORE INSERT ON shop_purchase_records
            BEGIN SELECT RAISE(ABORT, 'injected purchase failure'); END;
        """)
        self.assertFalse(service.purchase_item("sender", 1)["success"])
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_fish_inventory").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_aquarium").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT stock_sold FROM shop_items").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_purchase")
        self.assertTrue(service.purchase_item("sender", 1)["success"])
        self.assertEqual(self.balances()[0], 92)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_fish_inventory").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_aquarium").fetchone()[0], 0)

    def test_shop_concurrent_buyers_cannot_oversell_final_unit(self):
        service = self._shop_service()
        ready = Barrier(2, timeout=5)

        def buy(user_id):
            try:
                ready.wait()
                return service.purchase_item(user_id, 1)["success"]
            finally:
                self.repo._get_connection().close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sum(executor.map(buy, ("receiver", "other"))), 1)
        self.assertEqual(sorted(self.balances()[1:]), [12, 20])
        self.assertEqual(self.conn.execute("SELECT stock_sold FROM shop_items").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM shop_purchase_records").fetchone()[0], 1)

    def _market_service(self):
        self.conn.executescript("""
            CREATE TABLE market (
                market_id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, item_type TEXT, item_id,
                item_name TEXT, item_description TEXT, quantity INTEGER, price INTEGER,
                listed_at TEXT, refine_level INTEGER, is_anonymous INTEGER, item_instance_id INTEGER,
                quality_level INTEGER, unit_value INTEGER, expires_at TEXT
            );
            CREATE TABLE items (item_id INTEGER PRIMARY KEY, name TEXT, description TEXT);
            CREATE TABLE fish (fish_id INTEGER PRIMARY KEY, name TEXT, description TEXT);
            CREATE TABLE rods (rod_id INTEGER PRIMARY KEY, name TEXT, description TEXT);
            CREATE TABLE user_rods (
                rod_instance_id INTEGER PRIMARY KEY, user_id TEXT, rod_id INTEGER,
                obtained_at TEXT, is_equipped INTEGER, is_locked INTEGER, is_in_showcase INTEGER,
                current_durability INTEGER, refine_level INTEGER
            );
            CREATE TABLE user_showcase (item_type TEXT, instance_id INTEGER);
            CREATE TABLE accessories (accessory_id INTEGER PRIMARY KEY, name TEXT, description TEXT);
            CREATE TABLE commodities (commodity_id TEXT PRIMARY KEY, name TEXT, description TEXT);
            CREATE TABLE user_items (
                user_id TEXT, item_id INTEGER, quantity INTEGER, PRIMARY KEY(user_id, item_id)
            );
            CREATE TABLE user_commodities (
                instance_id INTEGER PRIMARY KEY, user_id TEXT, commodity_id TEXT, quantity INTEGER,
                purchase_price INTEGER, purchased_at TEXT, expires_at TEXT
            );
            INSERT INTO items VALUES (1, '道具', NULL);
            INSERT INTO rods VALUES (1, '竿', NULL);
            INSERT INTO commodities VALUES ('fish_roe', '鱼卵', NULL);
            INSERT INTO user_items VALUES ('sender', 1, 3);
        """)
        market = SqliteMarketRepository(self.repo.db_path)
        self.addCleanup(market.db_manager.close_connection)
        inventory = SqliteInventoryRepository(self.repo.db_path)
        exchange = SqliteExchangeRepository(self.repo.db_path)
        templates = types.SimpleNamespace(
            get_item_by_id=lambda _: Item(1, "道具", 1),
            get_rod_by_id=lambda _: Rod(1, "竿", 1, "shop"),
        )
        return MarketService(market, inventory, self.repo, self.service.log_repo, templates, exchange, {})

    def test_equipment_sale_and_equip_roll_back_inventory_and_player_state(self):
        from core.services.inventory_service import InventoryService
        market = self._market_service()
        self.conn.executescript("""
            CREATE TABLE user_accessories (accessory_instance_id INTEGER, user_id TEXT, is_equipped INTEGER);
            INSERT INTO user_rods VALUES (1, 'sender', 1, NULL, 1, 0, 0, 50, 1);
            UPDATE users SET equipped_rod_instance_id=1 WHERE user_id='sender';
        """)
        service = InventoryService(market.inventory_repo, self.repo, market.item_template_repo,
                    None, types.SimpleNamespace(calculate_sell_price=lambda **kwargs: 30), {})
        self.conn.execute("""CREATE TRIGGER reject_gear_sale BEFORE UPDATE OF coins ON users
            BEGIN SELECT RAISE(ABORT, 'injected gear sale failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            service.sell_rod("sender", 1)
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_rods").fetchone()[0], 1)
        self.assertEqual(self.repo.get_by_id("sender").equipped_rod_instance_id, 1)
        self.conn.execute("DROP TRIGGER reject_gear_sale")
        self.conn.execute("""CREATE TRIGGER reject_equip BEFORE UPDATE OF equipped_rod_instance_id ON users
            BEGIN SELECT RAISE(ABORT, 'injected equip failure'); END""")
        self.conn.execute("UPDATE user_rods SET is_equipped=0")
        self.conn.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            service.equip_item("sender", 1, "rod")
        self.assertEqual(self.conn.execute("SELECT is_equipped FROM user_rods").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_equip")
        self.assertTrue(service.equip_item("sender", 1, "rod")["success"])
        self.assertTrue(service.sell_rod("sender", 1)["success"])
        self.assertEqual(self.balances()[0], 130)
        self.assertIsNone(self.repo.get_by_id("sender").equipped_rod_instance_id)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_rods").fetchone()[0], 0)

    def test_pond_upgrade_rolls_back_charge_when_capacity_write_fails(self):
        from core.services.inventory_service import InventoryService
        capacity = self.repo.get_by_id("sender").fish_pond_capacity
        service = InventoryService(None, self.repo, None, None, None, {
            "pond_upgrades": [{"from": capacity, "to": capacity + 10, "cost": 30}],
        })
        self.conn.execute("""CREATE TRIGGER reject_upgrade BEFORE UPDATE OF fish_pond_capacity ON users
            BEGIN SELECT RAISE(ABORT, 'injected upgrade failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            service.upgrade_fish_pond("sender")
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.repo.get_by_id("sender").fish_pond_capacity, capacity)
        self.conn.execute("DROP TRIGGER reject_upgrade")
        self.assertTrue(service.upgrade_fish_pond("sender")["success"])
        self.assertEqual(self.balances()[0], 70)
        self.assertEqual(self.repo.get_by_id("sender").fish_pond_capacity, capacity + 10)

    def test_exchange_purchase_and_sale_roll_back_assets_when_inventory_or_tax_fails(self):
        from core.services.exchange_inventory_service import ExchangeInventoryService
        market = self._market_service()
        service = ExchangeInventoryService(self.repo, market.exchange_repo,
                    {"exchange": {"tax_rate": 0.5}}, self.service.log_repo)
        self.conn.execute("""CREATE TRIGGER reject_purchase BEFORE INSERT ON user_commodities
            BEGIN SELECT RAISE(ABORT, 'injected exchange purchase failure'); END""")
        self.assertFalse(service.purchase_commodity("sender", "fish_roe", 2, 10)["success"])
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_commodities").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_purchase")
        self.assertTrue(service.purchase_commodity("sender", "fish_roe", 2, 10)["success"])
        self.assertEqual(self.balances()[0], 80)
        self.conn.execute("""CREATE TRIGGER reject_commodity_tax BEFORE INSERT ON taxes
            BEGIN SELECT RAISE(ABORT, 'injected exchange tax failure'); END""")
        self.assertFalse(service.sell_commodity("sender", "fish_roe", 2, 15)["success"])
        self.assertEqual(self.balances()[0], 80)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_commodities").fetchone()[0], 2)
        self.conn.execute("DROP TRIGGER reject_commodity_tax")
        self.assertTrue(service.sell_commodity("sender", "fish_roe", 2, 15)["success"])
        self.assertEqual(self.balances()[0], 105)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_commodities").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT tax_amount FROM taxes").fetchone()[0], 5)

    def test_zone_quota_reset_is_atomic_and_does_not_replay_current_period(self):
        service = self._fishing_service()
        self.conn.execute("UPDATE fishing_zones SET rare_fish_caught_today=3, rare_fish_caught_this_cycle=3")
        self.conn.execute("INSERT INTO fishing_zones SELECT 2, '二区', description, daily_rare_fish_quota, rare_fish_caught_today, rare_fish_quota_per_cycle, rare_fish_caught_this_cycle, rare_fish_quota_last_reset_at, fishing_cost FROM fishing_zones WHERE id=1")
        self.conn.commit()
        self.conn.execute("""CREATE TRIGGER reject_reset BEFORE UPDATE ON fishing_zones WHEN OLD.id=2
            BEGIN SELECT RAISE(ABORT, 'injected quota reset failure'); END""")
        period = get_last_reset_time(6)
        with self.assertRaises(sqlite3.IntegrityError):
            service.inventory_repo.reset_fishing_zone_quotas(period)
        self.assertEqual([row[0] for row in self.conn.execute("SELECT rare_fish_caught_today FROM fishing_zones")], [3, 3])
        self.conn.execute("DROP TRIGGER reject_reset")
        self.assertEqual(service.inventory_repo.reset_fishing_zone_quotas(period), (2, 2))
        self.conn.execute("UPDATE fishing_zones SET rare_fish_caught_today=4, rare_fish_caught_this_cycle=4 WHERE id=1")
        self.conn.commit()
        self.assertEqual(service.inventory_repo.reset_fishing_zone_quotas(period), (0, 0))
        self.assertEqual(self.conn.execute("SELECT rare_fish_caught_today FROM fishing_zones WHERE id=1").fetchone()[0], 4)

    def test_failed_refinement_rolls_back_cost_material_and_main_gear_on_write_failure(self):
        from core.services.inventory_service import InventoryService
        market = self._market_service()
        self.conn.executescript("""
            INSERT INTO user_rods VALUES (1, 'sender', 1, NULL, 1, 0, 0, 50, 1);
            INSERT INTO user_rods VALUES (2, 'sender', 1, NULL, 0, 0, 0, 50, 1);
            UPDATE users SET equipped_rod_instance_id=1 WHERE user_id='sender';
        """)
        mechanics = types.SimpleNamespace(buff_repo=types.SimpleNamespace(
            get_active_by_user_and_type=lambda *args, **kwargs: None))
        service = InventoryService(market.inventory_repo, self.repo, market.item_template_repo, None, mechanics, {})
        service._get_refine_config_by_rarity = lambda *args: ({1: 30}, {2: 0})
        service._determine_failure_type = lambda *args: "destruction"
        self.conn.execute("""CREATE TRIGGER reject_main_destruction BEFORE DELETE ON user_rods WHEN OLD.rod_instance_id=1
            BEGIN SELECT RAISE(ABORT, 'injected refinement failure'); END""")
        with patch("random.random", return_value=1):
            with self.assertRaises(sqlite3.IntegrityError):
                service.refine("sender", 1, "rod")
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_rods").fetchone()[0], 2)
        self.assertEqual(self.repo.get_by_id("sender").equipped_rod_instance_id, 1)
        self.conn.execute("DROP TRIGGER reject_main_destruction")
        with patch("random.random", return_value=1):
            result = service.refine("sender", 1, "rod")
        self.assertTrue(result["destroyed"])
        self.assertFalse(result["success"])
        self.assertEqual(self.balances()[0], 70)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_rods").fetchone()[0], 0)
        self.assertIsNone(self.repo.get_by_id("sender").equipped_rod_instance_id)

    def test_item_reward_buff_and_consumption_are_one_transaction(self):
        from core.services.inventory_service import InventoryService
        from core.services.item_effects.add_coins_effect import AddCoinsEffect
        from core.services.item_effects.rare_fish_boost_effect import RareFishBoostEffect
        from core.repositories.sqlite_user_buff_repo import SqliteUserBuffRepository
        market = self._market_service()
        self.conn.execute("""CREATE TABLE user_buffs (id INTEGER PRIMARY KEY, user_id TEXT,
            buff_type TEXT, payload TEXT, started_at TEXT, expires_at TEXT)""")
        buff_repo = SqliteUserBuffRepository(self.repo.db_path)
        bag = Item(1, "金币袋", 1, effect_type="ADD_COINS", effect_payload='{"amount": 25}')
        boost = Item(1, "增益", 1, effect_type="RARE_FISH_BOOST", effect_payload='{}')
        templates = types.SimpleNamespace(get_item_by_id=lambda _: bag)
        effects = {"ADD_COINS": AddCoinsEffect(self.repo),
                   "RARE_FISH_BOOST": RareFishBoostEffect(self.repo, buff_repo)}
        service = InventoryService(market.inventory_repo, self.repo, templates,
                    types.SimpleNamespace(get_effect=effects.get), None, {})
        self.conn.execute("""CREATE TRIGGER reject_item_consumption BEFORE UPDATE OF quantity ON user_items
            BEGIN SELECT RAISE(ABORT, 'injected item consumption failure'); END""")
        self.assertFalse(service.use_item("sender", 1)["success"])
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_items").fetchone()[0], 3)
        templates.get_item_by_id = lambda _: boost
        self.assertFalse(service.use_item("sender", 1)["success"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_buffs").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_item_consumption")
        self.assertTrue(service.use_item("sender", 1)["success"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_buffs").fetchone()[0], 1)
        templates.get_item_by_id = lambda _: bag
        self.assertTrue(service.use_item("sender", 1)["success"])
        self.assertEqual(self.balances()[0], 125)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_items").fetchone()[0], 1)

    def test_market_listing_and_purchase_failures_restore_assets(self):
        service = self._market_service()
        self.conn.execute("""
            CREATE TRIGGER reject_listing BEFORE INSERT ON market
            BEGIN SELECT RAISE(ABORT, 'injected listing failure'); END
        """)
        self.assertFalse(service.put_item_on_sale("sender", "item", 1, 100, quantity=2)["success"])
        self.assertEqual(self.balances()[0], 100)
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_items").fetchone()[0], 3)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM taxes").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_listing")
        self.assertTrue(service.put_item_on_sale("sender", "item", 1, 100, quantity=2)["success"])
        listing_id = self.conn.execute("SELECT market_id FROM market").fetchone()[0]
        self.repo.adjust_balance("receiver", coins_delta=100)
        self.conn.execute("""
            CREATE TRIGGER reject_removal BEFORE DELETE ON market
            BEGIN SELECT RAISE(ABORT, 'injected removal failure'); END
        """)
        self.assertFalse(service.buy_market_item("receiver", listing_id)["success"])
        self.assertFalse(service.delist_item("sender", listing_id)["success"])
        self.assertEqual(self.balances(), (98, 120, 20))
        self.assertEqual(list(map(tuple, self.conn.execute("SELECT user_id, quantity FROM user_items"))), [("sender", 1)])
        self.conn.execute("DROP TRIGGER reject_removal")
        self.assertTrue(service.buy_market_item("receiver", listing_id)["success"])
        self.assertFalse(service.buy_market_item("receiver", listing_id)["success"])
        self.assertEqual(self.balances(), (198, 20, 20))
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_items WHERE user_id='receiver'").fetchone()[0], 2)

    def test_partial_commodity_listing_keeps_remaining_lot_and_delist_returns_listed_quantity(self):
        service = self._market_service()
        now = get_server_now()
        with self.conn:
            self.conn.execute(
                "INSERT INTO user_commodities VALUES (1, 'sender', 'fish_roe', 5, 100, ?, ?)",
                (now.isoformat(), (now + timedelta(days=2)).isoformat()),
            )
        self.assertTrue(service.put_item_on_sale("sender", "commodity", 1, 100, quantity=2)["success"])
        listing_id = self.conn.execute("SELECT market_id FROM market").fetchone()[0]
        self.assertEqual(self.conn.execute("SELECT quantity FROM user_commodities").fetchone()[0], 3)
        self.assertTrue(service.remove_market_item_by_admin(listing_id)["success"])
        self.assertEqual(self.conn.execute("SELECT SUM(quantity) FROM user_commodities").fetchone()[0], 5)

    def test_market_gear_has_one_buyer_and_preserves_instance_attributes(self):
        service = self._market_service()
        with self.conn:
            self.conn.execute("INSERT INTO user_rods VALUES (1, 'sender', 1, NULL, 0, 0, 0, 17, 3)")
        self.repo.adjust_balance("receiver", coins_delta=100)
        self.repo.adjust_balance("other", coins_delta=100)
        self.assertTrue(service.put_item_on_sale("sender", "rod", 1, 100)["success"])
        listing_id = self.conn.execute("SELECT market_id FROM market").fetchone()[0]
        self.assertEqual(self.conn.execute("SELECT user_id FROM user_rods").fetchone()[0], "MARKET")
        ready = Barrier(2, timeout=5)

        def buy(user_id):
            try:
                ready.wait()
                return service.buy_market_item(user_id, listing_id)["success"]
            finally:
                service.market_repo.db_manager.close_connection()
                self.repo._get_connection().close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sum(executor.map(buy, ("receiver", "other"))), 1)
        owner, durability, refinement = self.conn.execute(
            "SELECT user_id, current_durability, refine_level FROM user_rods"
        ).fetchone()
        self.assertIn(owner, ("receiver", "other"))
        self.assertEqual((durability, refinement), (17, 3))
        self.assertEqual(self.balances()[0], 198)
        self.assertEqual(sorted(self.balances()[1:]), [20, 120])

    def test_bank_interest_rolls_back_with_tax_and_pays_each_slot_once(self):
        bank_repo = SqliteBankRepository(self.repo.db_path)
        self.addCleanup(bank_repo._get_connection().close)
        service = BankService(
            bank_repo, self.repo, self.service.log_repo,
            current_interest_rate=0.01, tax_config={"threshold": 1, "min_rate": 0.1},
        )
        slot = service.latest_interest_boundary(get_server_now())
        previous = slot - timedelta(hours=1)
        self.conn.executemany(
            "INSERT INTO bank_accounts (user_id, current_balance, last_interest_date) VALUES (?, ?, ?)",
            [("sender", 10000, previous), ("receiver", 10000, previous), ("other", 10000, slot)],
        )
        self.conn.commit()
        self.conn.execute("""
            CREATE TRIGGER reject_interest_tax BEFORE INSERT ON taxes WHEN NEW.user_id = 'sender'
            BEGIN SELECT RAISE(ABORT, 'injected interest tax failure'); END
        """)
        with self.assertRaises(RuntimeError):
            service.run_interest_period(slot, lambda: False)
        self.assertEqual(bank_repo.get_account("sender").current_balance, 10000)
        self.assertEqual(bank_repo.get_account("receiver").current_balance, 10090)
        self.assertEqual(bank_repo.get_account("other").current_balance, 10000)
        self.conn.execute("DROP TRIGGER reject_interest_tax")
        service.run_interest_period(slot, lambda: False)
        service.run_interest_period(slot, lambda: False)
        self.assertEqual(bank_repo.get_account("sender").current_balance, 10090)
        self.assertEqual(bank_repo.get_account("receiver").current_balance, 10090)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM taxes").fetchone()[0], 2)

    def test_bank_current_deposit_and_withdrawal_roll_back_on_failed_writes(self):
        repo = SqliteBankRepository(self.repo.db_path)
        self.addCleanup(repo._get_connection().close)
        service = BankService(repo, self.repo, self.service.log_repo)
        self.conn.execute("""
            CREATE TRIGGER reject_deposit BEFORE INSERT ON deposit_records
            BEGIN SELECT RAISE(ABORT, 'injected deposit failure'); END
        """)
        self.assertFalse(service.deposit_current("sender", 60)[0])
        self.assertEqual(self.balances()[0], 100)
        self.assertIsNone(repo.get_account("sender"))
        self.conn.execute("DROP TRIGGER reject_deposit")
        success, _, record = service.deposit_current("sender", 60)
        self.assertTrue(success)
        self.assertIsNotNone(record.record_id)
        self.conn.execute("""
            CREATE TRIGGER reject_wallet BEFORE UPDATE OF coins ON users
            BEGIN SELECT RAISE(ABORT, 'injected wallet failure'); END
        """)
        self.assertFalse(service.withdraw_current("sender", 40)[0])
        self.assertEqual(repo.get_account("sender").current_balance, 60)
        self.assertEqual(self.balances()[0], 40)
        self.conn.execute("DROP TRIGGER reject_wallet")
        self.assertTrue(service.withdraw_current("sender", 40)[0])
        self.assertEqual(repo.get_account("sender").current_balance, 20)
        self.assertEqual(self.balances()[0], 80)

    def test_bank_fixed_withdrawal_rolls_back_records_and_interest_tax(self):
        repo = SqliteBankRepository(self.repo.db_path)
        self.addCleanup(repo._get_connection().close)
        service = BankService(
            repo, self.repo, self.service.log_repo,
            tax_config={"is_tax": True, "threshold": 1, "min_rate": 0.5},
        )
        self.assertTrue(service.deposit_fixed("sender", 60, 1)[0])
        self.assertFalse(service.withdraw_all_matured_fixed("sender")[0])
        with self.conn:
            self.conn.execute("UPDATE deposit_records SET interest_rate = 0.1, end_date = '2020-01-01 00:00:00'")
        self.conn.execute("""
            CREATE TRIGGER reject_wallet BEFORE UPDATE OF coins ON users
            BEGIN SELECT RAISE(ABORT, 'injected wallet failure'); END
        """)
        self.assertFalse(service.withdraw_all_matured_fixed("sender")[0])
        self.assertEqual(repo.get_account("sender").fixed_balance, 60)
        self.assertEqual(self.balances()[0], 40)
        self.assertEqual(repo.get_deposit_records_by_user("sender")[0].status, "active")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM taxes").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_wallet")
        self.assertTrue(service.withdraw_all_matured_fixed("sender")[0])
        self.assertFalse(service.withdraw_all_matured_fixed("sender")[0])
        self.assertEqual(repo.get_account("sender").fixed_balance, 0)
        self.assertEqual(self.balances()[0], 103)
        self.assertEqual(repo.get_deposit_records_by_user("sender")[0].interest_earned, 3)
        self.assertEqual(self.conn.execute("SELECT tax_amount FROM taxes").fetchone()[0], 3)

    def _loan_service(self):
        migration = importlib.import_module("core.database.migrations.041_add_loan_system")
        with self.conn:
            migration.up(self.conn.cursor())
        self.repo.add(User(user_id="SYSTEM", nickname="系统", coins=0, created_at=get_now(), is_system=True))
        repo = SqliteLoanRepository(self.repo.db_path)
        self.addCleanup(repo._get_connection().close)
        return LoanService(repo, self.repo)

    def test_loan_confirmation_rolls_back_and_concurrent_retry_pays_once(self):
        service = self._loan_service()
        success, _, loan = service.create_loan("sender", "receiver", 50)
        self.assertTrue(success)
        with self.conn:
            self.conn.execute("UPDATE loans SET created_at = ? WHERE loan_id = ?",
                              (get_now().isoformat(), loan.loan_id))
        self.conn.execute("""
            CREATE TRIGGER reject_activation BEFORE UPDATE OF status ON loans
            BEGIN SELECT RAISE(ABORT, 'injected activation failure'); END
        """)
        self.assertFalse(service.confirm_loan(loan.loan_id, "receiver")[0])
        self.assertEqual(self.balances(), (100, 20, 20))
        self.assertEqual(service.loan_repo.get_loan_by_id(loan.loan_id).status, "pending")
        self.conn.execute("DROP TRIGGER reject_activation")
        ready = Barrier(2, timeout=5)

        def confirm(_):
            try:
                ready.wait()
                return service.confirm_loan(loan.loan_id, "receiver")[0]
            finally:
                service.loan_repo._get_connection().close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sum(executor.map(confirm, range(2))), 1)
        self.assertEqual(self.balances(), (50, 70, 20))
        self.assertEqual(service.loan_repo.get_loan_by_id(loan.loan_id).status, "active")

    def test_loan_repayments_and_collection_roll_back_if_credit_fails(self):
        service = self._loan_service()
        success, _, loan = service.create_loan("sender", "receiver", 50)
        self.assertTrue(success)
        self.assertTrue(service.confirm_loan(loan.loan_id, "receiver")[0])
        self.conn.execute("""
            CREATE TRIGGER reject_lender_credit BEFORE UPDATE OF coins ON users
            WHEN OLD.user_id = 'sender'
            BEGIN SELECT RAISE(ABORT, 'injected loan credit failure'); END
        """)
        self.assertFalse(service.repay_loan("receiver", "sender", 10)[0])
        self.assertFalse(service.repay_all_loans("receiver")[0])
        self.assertFalse(service.force_collect("sender", "receiver", 10)[0])
        self.assertEqual(self.balances(), (50, 70, 20))
        self.assertEqual(service.loan_repo.get_loan_by_id(loan.loan_id).repaid_amount, 0)
        self.conn.execute("DROP TRIGGER reject_lender_credit")
        self.assertTrue(service.repay_loan("receiver", "sender", 10)[0])
        self.assertTrue(service.force_collect("sender", "receiver")[0])
        self.assertEqual(self.balances(), (102, 18, 20))
        self.assertEqual(service.loan_repo.get_loan_by_id(loan.loan_id).status, "paid")

    def test_system_loan_allows_only_one_open_loan_and_batch_pays_it_first(self):
        service = self._loan_service()
        self.repo.adjust_balance("receiver", coins_delta=980)
        self.conn.execute("""
            CREATE TRIGGER reject_system_loan BEFORE INSERT ON loans WHEN NEW.lender_id = 'SYSTEM'
            BEGIN SELECT RAISE(ABORT, 'injected system loan failure'); END
        """)
        self.assertFalse(service.borrow_from_system("receiver", 100)[0])
        self.assertEqual(self.balances()[1], 1000)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM loans").fetchone()[0], 0)
        self.conn.execute("DROP TRIGGER reject_system_loan")
        ready = Barrier(2, timeout=5)

        def borrow(_):
            try:
                ready.wait()
                return service.borrow_from_system("receiver", 100)[0]
            finally:
                service.loan_repo._get_connection().close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sum(executor.map(borrow, range(2))), 1)
        self.assertEqual(self.balances()[1], 1100)
        success, _, personal = service.create_loan("sender", "receiver", 50)
        self.assertTrue(success)
        self.assertTrue(service.confirm_loan(personal.loan_id, "receiver")[0])
        self.assertTrue(self.repo.adjust_balance("receiver", coins_delta=-1070))
        self.assertTrue(service.repay_all_loans("receiver")[0])
        self.assertEqual(service.loan_repo.get_active_system_loan("receiver").repaid_amount, 80)
        self.assertEqual(service.loan_repo.get_loan_by_id(personal.loan_id).repaid_amount, 0)

    def test_exchange_auto_batch_recovers_partial_legacy_slot_without_duplicate(self):
        self.conn.execute("""
            CREATE TABLE exchange_prices (
                date TEXT, time TEXT, commodity_id TEXT, price INTEGER,
                update_type TEXT, created_at TEXT
            )
        """)
        repo = SqliteExchangeRepository(self.repo.db_path)
        self.addCleanup(repo._get_connection().close)
        service = ExchangePriceService(repo, {"exchange": {"update_timing": "00:00"}})
        slot = service.current_price_slot(get_server_now())
        date = slot.strftime("%Y-%m-%d")
        repo.add_exchange_price(Exchange(date, "00:00:00", "dried_fish", 200, "auto", slot.isoformat()))
        self.conn.execute("""
            CREATE TRIGGER reject_price BEFORE INSERT ON exchange_prices
            WHEN NEW.commodity_id = 'fish_oil'
            BEGIN SELECT RAISE(ABORT, 'injected price failure'); END
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            service.run_price_window(slot, lambda: False)
        self.assertEqual([price.commodity_id for price in repo.get_prices_for_date(date)], ["dried_fish"])
        self.assertFalse(service.reset_prices_to_initial()["success"])
        self.assertEqual([price.commodity_id for price in repo.get_prices_for_date(date)], ["dried_fish"])

        self.conn.execute("DROP TRIGGER reject_price")
        service.run_price_window(slot, lambda: False)
        service.run_price_window(slot, lambda: False)
        prices = repo.get_prices_for_date(date)
        self.assertCountEqual([price.commodity_id for price in prices], service.commodities.keys())
        self.assertEqual(next(p.price for p in prices if p.commodity_id == "dried_fish"), 200)

    def test_draw_rolls_back_when_award_history_or_pity_fails(self):
        self.conn.executescript("""
            CREATE TABLE user_items (
                user_id TEXT, item_id INTEGER, quantity INTEGER, PRIMARY KEY (user_id, item_id)
            );
            CREATE TABLE gacha_records (
                record_id INTEGER PRIMARY KEY, user_id TEXT, gacha_pool_id INTEGER,
                item_type TEXT, item_id INTEGER, item_name TEXT, quantity INTEGER,
                rarity INTEGER, timestamp TEXT
            );
            CREATE TABLE user_gacha_pity (
                user_id TEXT, gacha_pool_id INTEGER, current_pity INTEGER,
                PRIMARY KEY (user_id, gacha_pool_id)
            );
            INSERT INTO user_gacha_pity VALUES ('sender', 3, 2);
        """)
        pool = GachaPool(
            gacha_pool_id=3, name="测试池", cost_coins=10,
            items=[GachaPoolItem(1, 3, "item", 1, 1, 1)],
        )
        gacha_repo = SqliteGachaRepository(self.repo.db_path)
        self.addCleanup(gacha_repo._get_connection().close)
        inventory = SqliteInventoryRepository(self.repo.db_path)
        templates = types.SimpleNamespace(get_by_id=lambda _: Item(1, "道具", 1))
        gacha = GachaService(gacha_repo, self.repo, inventory, templates, self.service.log_repo, None)

        with patch.multiple(
            gacha_repo,
            get_pool_by_id=lambda _: pool,
            get_free_pools=lambda: [],
            get_all_pools=lambda: [pool],
            get_user_up=lambda *_: None,
            take_user_up_invalidation=lambda *_: None,
        ):
            for table in ("user_items", "gacha_records", "user_gacha_pity"):
                with self.subTest(table=table):
                    self.conn.execute(f"""
                        CREATE TRIGGER reject_draw BEFORE INSERT ON {table}
                        BEGIN SELECT RAISE(ABORT, 'injected failure'); END
                    """)
                    try:
                        self.assertFalse(gacha.perform_draw("sender", 3)["success"])
                        self.assertEqual(self.balances()[0], 100)
                        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM user_items").fetchone()[0], 0)
                        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM gacha_records").fetchone()[0], 0)
                        self.assertEqual(gacha_repo.get_user_pity("sender", 3).current_pity, 2)
                    finally:
                        self.conn.execute("DROP TRIGGER reject_draw")

            self.assertTrue(gacha.perform_draw("sender", 3)["success"])
            self.assertEqual(self.balances()[0], 90)
            self.assertEqual(self.conn.execute("SELECT quantity FROM user_items").fetchone()[0], 1)
            self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM gacha_records").fetchone()[0], 1)
            self.assertEqual(gacha_repo.get_user_pity("sender", 3).current_pity, 0)
