import importlib
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from types import SimpleNamespace
from unittest.mock import patch


api = sys.modules.get("astrbot.api")
if api is None:
    astrbot = sys.modules.get("astrbot") or types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    astrbot.api = api
    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api
if not hasattr(api, "logger"):
    api.logger = SimpleNamespace(
        debug=lambda *args, **kwargs: None,
        info=lambda *args, **kwargs: None,
        warning=lambda *args, **kwargs: None,
        error=lambda *args, **kwargs: None,
    )

deep_sea_events = importlib.import_module("core.services.deep_sea_events")
deep_sea_service_module = importlib.import_module("core.services.deep_sea_service")
deep_sea_legacy_service_module = importlib.import_module("core.services.deep_sea_legacy_service")
DeepSeaService = deep_sea_legacy_service_module.DeepSeaLegacyService
V3DeepSeaService = deep_sea_service_module.DeepSeaService
SqliteDeepSeaRepository = importlib.import_module(
    "core.repositories.sqlite_deep_sea_repo"
).SqliteDeepSeaRepository
deep_sea_migration = importlib.import_module(
    "core.database.migrations.066_add_deep_sea_sessions"
)


class _Templates:
    def __init__(self):
        self.fish = [
            SimpleNamespace(fish_id=rarity, name="鱼{}".format(rarity), rarity=rarity,
                            base_value=rarity * 100, min_weight=1, max_weight=10)
            for rarity in range(1, 6)
        ]
        self.baits = [
            SimpleNamespace(bait_id=rarity, name="饵{}".format(rarity), rarity=rarity, cost=rarity * 100)
            for rarity in range(1, 6)
        ]
        self.items = [
            SimpleNamespace(item_id=1, name="冷却补给", rarity=3, cost=0,
                            is_consumable=True, effect_type="RESET_FISHING_COOLDOWN"),
            SimpleNamespace(item_id=2, name="时砂", rarity=4, cost=0,
                            is_consumable=True, effect_type="FORECAST_WIPE_BOMB"),
            SimpleNamespace(item_id=3, name="金币袋", rarity=1, cost=0,
                            is_consumable=True, effect_type="ADD_COINS"),
        ]

    def get_all_fish(self):
        return list(self.fish)

    def get_all_baits(self):
        return list(self.baits)

    def get_all(self):
        return list(self.items)


class _BuffRepo:
    def __init__(self):
        self.active = None
        self.deleted = []

    def get_active_by_user_and_type(self, user_id, buff_type):
        return self.active

    def delete(self, buff_id):
        self.deleted.append(buff_id)
        self.active = None


class _UserRepo:
    def __init__(self, db_path):
        self.db_path = db_path


class _FixedRng:
    def __init__(self, preferred=None, random_values=None):
        self.preferred = preferred
        self.random_values = list(random_values or [])

    def choices(self, values, weights, k=1):
        if self.preferred in values and weights[values.index(self.preferred)] > 0:
            return [self.preferred]
        return [values[max(range(len(values)), key=lambda index: weights[index])]]

    def random(self):
        return self.random_values.pop(0) if self.random_values else 0.0

    def uniform(self, low, high):
        return (low + high) / 2

    def randint(self, low, high):
        return low

    def choice(self, values):
        return values[0]


class DeepSeaServiceTests(unittest.TestCase):
    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA foreign_keys = ON")
        conn.executescript(
            """
            CREATE TABLE users (
                user_id TEXT PRIMARY KEY,
                coins INTEGER NOT NULL DEFAULT 0,
                premium_currency INTEGER NOT NULL DEFAULT 0,
                total_coins_earned INTEGER NOT NULL DEFAULT 0,
                max_coins INTEGER NOT NULL DEFAULT 0,
                fish_pond_capacity INTEGER NOT NULL DEFAULT 480,
                deep_sea_attempts_today INTEGER NOT NULL DEFAULT 0,
                last_deep_sea_date TEXT
            );
            CREATE TABLE fish (
                fish_id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                base_value INTEGER NOT NULL,
                rarity INTEGER NOT NULL
            );
            CREATE TABLE baits (
                bait_id INTEGER PRIMARY KEY,
                name TEXT NOT NULL
            );
            CREATE TABLE items (
                item_id INTEGER PRIMARY KEY,
                name TEXT NOT NULL
            );
            CREATE TABLE user_fish_inventory (
                user_id TEXT NOT NULL,
                fish_id INTEGER NOT NULL,
                quality_level INTEGER NOT NULL DEFAULT 0,
                unit_value INTEGER NOT NULL CHECK (unit_value >= 0),
                quantity INTEGER NOT NULL DEFAULT 0 CHECK (quantity >= 0),
                PRIMARY KEY (user_id, fish_id, quality_level, unit_value),
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
                FOREIGN KEY (fish_id) REFERENCES fish(fish_id) ON DELETE CASCADE
            );
            CREATE TABLE user_bait_inventory (
                user_id TEXT NOT NULL,
                bait_id INTEGER NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 0 CHECK (quantity >= 0),
                PRIMARY KEY (user_id, bait_id),
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
                FOREIGN KEY (bait_id) REFERENCES baits(bait_id) ON DELETE CASCADE
            );
            CREATE TABLE user_items (
                user_id TEXT NOT NULL,
                item_id INTEGER NOT NULL,
                quantity INTEGER NOT NULL DEFAULT 0 CHECK (quantity >= 0),
                PRIMARY KEY (user_id, item_id),
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
                FOREIGN KEY (item_id) REFERENCES items(item_id) ON DELETE CASCADE
            );
            INSERT INTO users (user_id, coins, fish_pond_capacity)
            VALUES ('u1', 1000000, 480);
            """
        )
        conn.executemany(
            "INSERT INTO fish (fish_id, name, base_value, rarity) VALUES (?, ?, ?, ?)",
            [(n, "鱼{}".format(n), n * 100, n) for n in range(1, 6)],
        )
        conn.executemany("INSERT INTO baits (bait_id, name) VALUES (?, ?)", [(n, "饵{}".format(n)) for n in range(1, 6)])
        conn.executemany("INSERT INTO items (item_id, name) VALUES (?, ?)", [(1, "冷却补给"), (2, "时砂"), (3, "金币袋")])
        deep_sea_migration.up(conn.cursor())
        conn.commit()
        conn.close()
        self.repo = SqliteDeepSeaRepository(self.db_path)
        self.buffs = _BuffRepo()
        self.service = DeepSeaService(
            user_repo=_UserRepo(self.db_path), inventory_repo=object(),
            item_template_repo=_Templates(), log_repo=object(), buff_repo=self.buffs,
            config={"deep_sea_daily_limit": 3}, adventure_repo=self.repo,
        )
        self.v3_service = V3DeepSeaService(
            user_repo=_UserRepo(self.db_path), inventory_repo=object(),
            item_template_repo=_Templates(), log_repo=object(), buff_repo=self.buffs,
            config={"deep_sea_daily_limit": 3}, adventure_repo=self.repo,
        )

    def tearDown(self):
        if hasattr(self, "hextech_repo"):
            self.hextech_repo._get_connection().close()
        os.unlink(self.db_path)

    def user(self):
        conn = sqlite3.connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM users WHERE user_id = 'u1'").fetchone()
            return dict(zip([item[0] for item in conn.execute("SELECT * FROM users").description], row))
        finally:
            conn.close()

    def test_natural_completion_grants_one_capped_completion_bonus(self):
        self.start_shallow()
        with patch.object(deep_sea_legacy_service_module, "select_event", return_value="ruins"):
            result = self.service.explore("u1", "safe")
            self.assertTrue(result["success"], result["message"])
        self.assertEqual(result["settlement"]["coins"], 7000)
        self.assertIn("一次性通关奖励：1000金币", result["message"])

    def start_shallow(self):
        result = self.service.start_adventure("u1", "浅海")
        self.assertTrue(result["success"], result["message"])
        return result["adventure"]

    def test_full_run_charges_and_pays_once_and_caps_gold(self):
        started_coins = self.user()["coins"]
        self.start_shallow()
        result = None
        with patch.object(deep_sea_legacy_service_module, "select_event", return_value="treasure_chest"):
            result = self.service.explore("u1", "safe")
            self.assertTrue(result["success"], result["message"])
        self.assertIn("自然完成", result["message"])
        self.assertEqual(result["settlement"]["entry_fee"], 10000)
        self.assertLessEqual(result["settlement"]["coins"], 30000)
        self.assertEqual(self.user()["coins"], started_coins - 10000 + result["settlement"]["coins"])
        with self.repo.transaction("u1") as tx:
            self.assertIsNone(tx.get_active())
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM deep_sea_settlements").fetchone()[0], 1)
        finally:
            conn.close()

    def test_choice_is_persisted_and_does_not_advance_an_extra_round(self):
        self.start_shallow()
        with patch.object(deep_sea_legacy_service_module, "select_event", return_value="shark") as draw:
            result = self.service.explore("u1", "safe")
            self.assertTrue(result["success"])
            self.assertIn("成功率62%", result["message"])
            blocked = self.service.explore("u1", "safe")
            self.assertFalse(blocked["success"])
            self.assertEqual(draw.call_count, 1)
        with self.repo.transaction("u1") as tx:
            before = tx.get_active()
            self.assertEqual(before["round"], 1)
            self.assertEqual(before["pending_event"]["key"], "shark")
        with patch.object(deep_sea_legacy_service_module, "select_event", return_value="mermaid"):
            chosen = self.service.choose("u1", "1")
        self.assertTrue(chosen["success"], chosen["message"])
        with self.repo.transaction("u1") as tx:
            after = tx.get_active()
            self.assertEqual(after["round"], 2)
            self.assertEqual(after["pending_event"]["key"], "mermaid")
            self.assertEqual(after["last_event"], "shark")

    def test_rescue_loses_floor_thirty_percent_of_cargo_and_does_not_debit_wallet(self):
        state = self.start_shallow()
        with self.repo.transaction("u1") as tx:
            active = tx.get_active()
            active["oxygen"] = 10
            active["cargo"] = {
                "coins": 101,
                "fish": [{"fish_id": 1, "quantity": 5, "unit_value": 100, "quality_level": 0}],
                "baits": [{"bait_id": 1, "quantity": 5}],
                "items": [{"item_id": 1, "quantity": 1}],
                "premium": 3,
            }
            tx.save(active)
        before = self.user()["coins"]
        result = self.service.explore("u1", "safe")
        self.assertTrue(result["success"], result["message"])
        settlement = result["settlement"]
        self.assertEqual(settlement["status"], "rescued")
        self.assertEqual(settlement["coins"], 71)
        self.assertEqual(settlement["fish"][0]["quantity"], 4)
        self.assertEqual(settlement["baits"][0]["quantity"], 4)
        self.assertEqual(settlement["items"][0]["quantity"], 1)
        self.assertEqual(settlement["premium"], 3)
        self.assertEqual(self.user()["coins"], before + 71)
        self.assertIn("净收益 -9929", result["message"])

    def test_legacy_session_is_cleared_without_reissuing_its_old_rewards(self):
        self.buffs.active = SimpleNamespace(id=77, payload=json.dumps({"current_reward": 999999, "moves": 90}))
        before = self.user()["coins"]
        result = self.service.start_adventure("u1", "浅海")
        self.assertTrue(result["success"])
        self.assertIn("不会重复发奖", result["message"])
        self.assertEqual(self.buffs.deleted, [77])
        self.assertEqual(self.user()["coins"], before - 10000)

    def test_strategy_persists_and_choice_automatically_advances(self):
        self.start_shallow()
        self.assertFalse(self.service.explore("u1")["success"])
        with patch.object(deep_sea_legacy_service_module, "select_event", side_effect=["fish_school", "mermaid"]):
            first = self.service.explore("u1", "adventure")
        self.assertTrue(first["success"])
        self.assertEqual(first["adventure"]["strategy"], "adventure")
        self.assertEqual(first["adventure"]["round"], 2)
        restored = DeepSeaService(self.service.user_repo, self.service.inventory_repo,
                                  self.service.item_template_repo, self.service.log_repo,
                                  self.service.buff_repo, self.service.config, self.repo)
        with patch.object(deep_sea_legacy_service_module, "select_event", side_effect=["fish_school", "supply_station"]):
            continued = restored.choose("u1", "1")
        self.assertTrue(continued["success"])
        self.assertEqual(continued["adventure"]["strategy"], "adventure")
        self.assertEqual(continued["adventure"]["round"], 4)
        self.assertEqual(continued["adventure"]["danger"], 3)
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["pending_event"] = None
            tx.save(state)
        self.assertFalse(restored.explore("u1", "safe")["success"])
        with patch.object(deep_sea_legacy_service_module, "select_event", return_value="fish_school"):
            finished = restored.explore("u1")
        self.assertTrue(finished["success"])
        self.assertIn("settlement", finished)
        self.assertFalse(restored.choose("u1", "1")["success"])

    def test_premium_survives_loaded_validation_and_atomic_settlement(self):
        self.start_shallow()
        with self.repo.transaction("u1") as tx:
            active = tx.get_active()
            active["premium_cap"] = 4
            active["cargo"]["premium"] = 25
            active["cargo"]["coins"] = 30000
            tx.save(active)
        before = self.user()["premium_currency"]
        result = self.service.retreat("u1")
        self.assertTrue(result["success"])
        self.assertEqual(result["settlement"]["premium"], 25)
        self.assertEqual(result["settlement"]["coins"], 30000)
        self.assertEqual(self.user()["premium_currency"], before + 25)

    def test_invalid_actions_do_not_consume_a_round(self):
        self.start_shallow()
        with self.repo.transaction("u1") as tx:
            before = tx.get_active()
        self.assertFalse(self.service.explore("u1", "fast")["success"])
        self.assertFalse(self.service.choose("u1", "3")["success"])
        with self.repo.transaction("u1") as tx:
            after = tx.get_active()
        self.assertEqual(after["round"], before["round"])
        self.assertEqual(after["version"], before["version"])

    def test_capacity_failure_freezes_terminal_result_until_retry(self):
        self.start_shallow()
        with self.repo.transaction("u1") as tx:
            active = tx.get_active()
            active["round"] = 4
            active["oxygen"] = 100
            active["cargo"]["coins"] = 2500
            tx.save(active)
        conn = sqlite3.connect(self.db_path)
        conn.execute("UPDATE users SET fish_pond_capacity = 0 WHERE user_id = 'u1'")
        conn.commit()
        conn.close()

        with patch.object(deep_sea_legacy_service_module, "select_event", return_value="fish_school") as draw:
            failed = self.service.explore("u1", "safe")
            self.assertFalse(failed["success"])
            self.assertIn("本次收获已保留", failed["message"])
            self.assertEqual(draw.call_count, 1)
            with self.repo.transaction("u1") as tx:
                frozen = tx.get_active()
            pending = frozen["pending_settlement"]
            self.assertEqual(pending["kind"], "completed")
            snapshot = json.loads(json.dumps(pending["state"]))
            self.assertEqual(snapshot["round"], 5)
            self.assertEqual(snapshot["cargo"]["fish"][0]["quantity"], 1)
            self.assertTrue(snapshot["completion_reward_granted"])

            still_full = self.service.explore("u1", "adventure")
            self.assertFalse(still_full["success"])
            self.assertIn("本次收获已保留", still_full["message"])
            self.assertEqual(draw.call_count, 1)
            with self.repo.transaction("u1") as tx:
                after_retry_failure = tx.get_active()
            self.assertEqual(after_retry_failure["pending_settlement"]["state"], snapshot)

            conn = sqlite3.connect(self.db_path)
            conn.execute("UPDATE users SET fish_pond_capacity = 480 WHERE user_id = 'u1'")
            conn.commit()
            conn.close()
            settled = self.service.retreat("u1")
            self.assertTrue(settled["success"], settled["message"])
            self.assertEqual(settled["settlement"]["status"], "completed")
            self.assertEqual(settled["settlement"]["fish"][0]["quantity"], 1)
            self.assertEqual(draw.call_count, 1)

    def test_choice_result_offers_next_action_and_mermaid_station_are_real_choices(self):
        self.start_shallow()
        with patch.object(deep_sea_legacy_service_module, "select_event", return_value="supply_station"):
            prompted = self.service.explore("u1", "safe")
        self.assertIn("补充氧气", prompted["message"])
        self.assertIn("取得护盾", prompted["message"])
        with self.repo.transaction("u1") as tx:
            active = tx.get_active()
            active["injury_turns"] = 2
            tx.save(active)
        with patch.object(deep_sea_legacy_service_module, "select_event", return_value="mermaid"):
            result = self.service.choose("u1", "1")
        self.assertTrue(result["success"], result["message"])
        self.assertIn("解除受伤状态", result["message"])
        self.assertIn("/探索 1 或 2", result["message"])
        self.assertEqual(result["adventure"]["injury_turns"], 0)

    def test_failed_deep_lord_returns_once_without_rescue_loss(self):
        self.service.start_adventure("u1", "深渊")
        with self.repo.transaction("u1") as tx:
            active = tx.get_active()
            active["round"] = 6
            active["strategy"] = "adventure"
            active["cargo"]["coins"] = 5000
            tx.save(active)
        with patch.object(deep_sea_legacy_service_module, "select_event", return_value="deep_lord"):
            pending = self.service.explore("u1", "adventure")
        self.assertIn("挑战首领", pending["message"])
        with patch.object(deep_sea_legacy_service_module.random, "random", return_value=0.99):
            result = self.service.choose("u1", "2")
        self.assertTrue(result["success"], result["message"])
        self.assertEqual(result["settlement"]["status"], "returned")
        self.assertEqual(result["settlement"]["coins"], 4000)
        self.assertNotIn("救援损失：", result["message"])

    def test_sonar_locks_and_uses_the_same_next_event(self):
        self.start_shallow()

        def resolve_with_sonar(state, event_key, *args, **kwargs):
            state["last_event"] = event_key
            if event_key == "submarine":
                state["buffs"].append("sonar")
            return "测试事件已处理。"

        with patch.object(deep_sea_legacy_service_module, "select_event", return_value="submarine") as draw:
            with patch.object(deep_sea_events, "select_event", return_value="shark") as preview_draw:
                with patch.object(deep_sea_legacy_service_module, "resolve_event", side_effect=resolve_with_sonar):
                    first = self.service.explore("u1", "safe")
                    self.assertTrue(first["success"], first["message"])
                    self.assertIn("第1轮：测试事件已处理。", first["message"])
                    self.assertEqual(first["adventure"]["pending_event"]["key"], "shark")
                    self.assertEqual(first["adventure"]["round"], 2)
                    self.assertIn("预先锁定的【鲨鱼】", first["message"])
                    self.assertEqual(draw.call_count, 1)
                    self.assertEqual(preview_draw.call_count, 1)

    def test_lobby_reports_default_round_counts(self):
        self.assertEqual(self.service._zone_config("浅海区")["rounds"], 5)
        self.assertEqual(self.service._zone_config("深海区")["rounds"], 6)
        self.assertEqual(self.service._zone_config("深渊区")["rounds"], 8)
        lobby = self.service.get_lobby("u1")
        self.assertIn("10000金币，5轮", lobby)
        self.assertIn("55000金币，6轮", lobby)
        self.assertIn("100000金币，8轮", lobby)

    def test_v3_start_is_manual_and_skips_old_cells_in_one_action(self):
        started = self.v3_service.start_adventure("u1", "浅海")
        self.assertTrue(started["success"], started)
        self.assertEqual(started["adventure"]["movement_version"], 2)
        self.assertNotIn("cells", started["adventure"])
        self.assertFalse(self.v3_service.explore("u1")["success"])
        self.assertFalse(self.v3_service.choose("u1", "1")["success"])
        first = self.v3_service.move("u1", "右游")
        self.assertTrue(first["success"], first)
        moved = self.v3_service.move("u1", "左游")
        self.assertTrue(moved["success"], moved)
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
        self.assertEqual(state["position"], [0, 1])
        self.assertEqual(state["oxygen"], 87)
        self.assertEqual(state["actions"], 2)
        self.assertEqual(state["base_coins"], 4000)
        self.assertIn("已跳过1个已探索地点，直达", moved["message"])
        self.assertIn("本步-7", moved["message"])

    def test_straight_preview_names_and_explored_direction_failure_panel(self):
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["visited"] += ["1,2"]
            state["cells"]["2,2"].update(name="宝箱", requires_confirmation=False)
            state = tx.save(state)
        panel = self.v3_service._status_message(state)
        self.assertIn("下潜（15点氧气）：宝箱（跳过1个已探索地点）", panel)
        self.assertNotIn("未探索", panel)
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["visited"] += ["0,0", "0,1", "0,3", "0,4", "2,2", "3,2", "4,2"]
            state = tx.save(state)
        rejected = self.v3_service.move("u1", "下潜")
        self.assertFalse(rejected["success"])
        self.assertIn("下潜：该方向已全部探索", rejected["message"])
        self.assertIn("上下左右均无可直达", rejected["message"])
        with self.repo.transaction("u1") as tx:
            self.assertEqual(tx.get_active(), state)

    def test_cancel_confirmation_on_blocked_direction_is_persisted(self):
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["cells"]["1,2"]["requires_confirmation"] = True
            tx.save(state)
        self.assertTrue(self.v3_service.move("u1", "下潜")["requires_confirmation"])
        self.assertFalse(self.v3_service.move("u1", "上浮")["success"])
        with self.repo.transaction("u1") as tx:
            self.assertIsNone(tx.get_active()["pending_target"])
        self.assertTrue(self.v3_service.move("u1", "下潜")["requires_confirmation"])

    def test_last_site_settlement_is_completed_and_paid_once(self):
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["visited"] = [key for key in state["cells"] if key != "1,2"]
            state["cells"]["1,2"].update(family="fish", name="鱼群", requires_confirmation=False)
            tx.save(state)
        result = self.v3_service.move("u1", "下潜")
        self.assertTrue(result["success"], result)
        self.assertIn("🏆 探险结束", result["message"])
        self.assertFalse(self.v3_service.move("u1", "下潜")["success"])

    def test_v3_five_new_sites_cover_fee_and_sixth_site_is_profitable(self):
        self.v3_service.config["deep_sea_entry_fee_shallow"] = 10003
        started = self.v3_service.start_adventure("u1", "浅海")
        self.assertTrue(started["success"], started)
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["cells"]["2,1"].update({
                "event_key": "fish_school", "name": "鱼群", "family": "fish",
                "depth": 2, "dangerous": False, "requires_confirmation": False,
            })
            tx.save(state)

        for direction in ("右游", "下潜", "左游", "左游", "上浮"):
            result = self.v3_service.move("u1", direction)
            self.assertTrue(result["success"], result)
        with self.repo.transaction("u1") as tx:
            five_sites = tx.get_active()
        self.assertEqual(len(set(five_sites["visited"]) - {"0,2"}), 5)
        self.assertEqual(five_sites["base_coins"], 10003)

        sixth = self.v3_service.move("u1", "下潜")
        self.assertTrue(sixth["success"], sixth)
        with self.repo.transaction("u1") as tx:
            six_sites = tx.get_active()
        self.assertEqual(len(set(six_sites["visited"]) - {"0,2"}), 6)
        self.assertEqual(six_sites["base_coins"], 12004)
        result = self.v3_service.retreat("u1")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["settlement"]["base_coins"], 12004)
        self.assertGreaterEqual(result["settlement"]["wallet_delta"], 2001)

    def test_v3_ratio_changes_displayed_break_even_location_count(self):
        self.v3_service.config["deep_sea_base_reward_ratio"] = 0.25
        lobby = self.v3_service.get_lobby("u1")
        self.assertIn("探索4个新地点", lobby)
        started = self.v3_service.start_adventure("u1", "浅海")
        self.assertIn("基础打捞比例：25%", started["message"])
        self.assertIn("探索4个新地点", started["message"])
        self.v3_service.config["deep_sea_base_reward_ratio"] = 0.5
        active_status = self.v3_service.get_status("u1")
        self.assertIn("基础打捞比例：25%", active_status["message"])
        self.assertIn("探索4个新地点", active_status["message"])
        active_lobby = self.v3_service.get_lobby("u1")
        self.assertIn("基础打捞按新地点的门票比例25%累计", active_lobby)
        self.assertIn("探索4个新地点", active_lobby)

    def test_lobby_does_not_claim_unreachable_break_even_count(self):
        self.v3_service.config["deep_sea_base_reward_ratio"] = 0.01
        self.v3_service.config["deep_sea_max_moves"] = 20
        lobby = self.v3_service.get_lobby("u1")
        self.assertIn("需探索100个新地点才能覆盖门票，已超过本局20次移动上限", lobby)

    def test_v3_zero_move_retreat_refunds_fee_without_rewards_or_attempt_refund(self):
        before = self.user()
        self.assertTrue(self.v3_service.start_adventure("u1", "浅海")["success"])
        after_entry = self.user()
        self.assertEqual(after_entry["coins"], before["coins"] - 10000)
        result = self.v3_service.retreat("u1")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["settlement"]["entry_fee_refund"], 10000)
        self.assertEqual(result["settlement"]["coins"], 0)
        self.assertEqual(result["settlement"]["wallet_delta"], 0)
        self.assertEqual(self.user()["coins"], before["coins"])
        self.assertEqual(self.user()["deep_sea_attempts_today"], 1)
        self.assertIn("未移动，门票已退还", result["message"])

    def test_v3_low_oxygen_warning_boundaries_and_insufficient_move_are_free(self):
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["oxygen"] = 19
            tx.save(state)
        self.assertTrue(self.v3_service.get_status("u1")["message"].startswith("🚨 氧气不足"))
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["oxygen"] = 20
            tx.save(state)
        self.assertFalse(self.v3_service.get_status("u1")["message"].startswith("🚨"))
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["oxygen"] = 5
            before_position = list(state["position"])
            before_actions = state["actions"]
            before_version = state["version"]
            tx.save(state)
        rejected = self.v3_service.move("u1", "左游")
        self.assertFalse(rejected["success"])
        self.assertTrue(rejected["message"].startswith("🚨 氧气不足"))
        with self.repo.transaction("u1") as tx:
            after = tx.get_active()
        self.assertEqual(after["oxygen"], 5)
        self.assertEqual(after["position"], before_position)
        self.assertEqual(after["actions"], before_actions)
        self.assertEqual(after["version"], before_version + 1)  # only the fixture update was saved

    def test_v3_danger_confirmation_is_persisted_without_precharging(self):
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["cells"]["0,3"].update({
                "event_key": "deep_lord", "name": "深海之主", "family": "boss",
                "dangerous": True, "requires_confirmation": True,
            })
            tx.save(state)
        first = self.v3_service.move("u1", "右游")
        self.assertFalse(first["success"])
        self.assertTrue(first["requires_confirmation"])
        with self.repo.transaction("u1") as tx:
            pending = tx.get_active()
        self.assertEqual(pending["oxygen"], 100)
        self.assertEqual(pending["actions"], 0)
        self.assertEqual(pending["position"], [0, 2])
        self.assertEqual(pending["pending_target"]["direction"], "右游")
        confirmed = self.v3_service.move("u1", "右游")
        self.assertTrue(confirmed["success"], confirmed)
        with self.repo.transaction("u1") as tx:
            after = tx.get_active()
        self.assertEqual(after["oxygen"], 94)
        self.assertEqual(after["actions"], 1)
        self.assertEqual(after["position"], [0, 3])

    def test_v3_danger_confirmation_keeps_low_oxygen_alert_at_top(self):
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["cells"]["0,3"].update({
                "event_key": "deep_lord", "name": "深海之主", "family": "boss",
                "dangerous": True, "requires_confirmation": True,
            })
            state["oxygen"] = 19
            tx.save(state)
        at_nineteen = self.v3_service.move("u1", "右游")
        self.assertTrue(at_nineteen["requires_confirmation"])
        self.assertTrue(at_nineteen["message"].startswith("🚨 氧气不足"))
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["oxygen"] = 20
            state["pending_target"] = None
            tx.save(state)
        at_twenty = self.v3_service.move("u1", "右游")
        self.assertTrue(at_twenty["requires_confirmation"])
        self.assertFalse(at_twenty["message"].startswith("🚨"))
        with self.repo.transaction("u1") as tx:
            after = tx.get_active()
        self.assertEqual(after["oxygen"], 20)
        self.assertEqual(after["actions"], 0)

    def test_v3_status_exposes_only_two_sonar_cells_and_active_passives(self):
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["buffs"] = ["shield"]
            state["sonar_revealed"] = ["1,2", "1,1"]
            state["cells"]["1,2"]["name"] = "声呐地点甲"
            state["cells"]["1,1"]["name"] = "声呐地点乙"
            tx.save(state)
        status = self.v3_service.get_status("u1")
        self.assertIn("护盾（抵挡一次危险）", status["message"])
        self.assertIn("声呐地点甲", status["message"])
        self.assertIn("声呐地点乙", status["message"])
        public = status["adventure"]
        self.assertEqual(len(public["sonar_preview"]), 2)
        self.assertNotIn("cells", public)
        self.assertNotIn("map_seed", public)
        self.assertTrue(all("seed" not in item for item in public["sonar_preview"]))

    def test_v3_move_message_lists_node_rewards_base_increment_and_oxygen_once(self):
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["cells"]["0,3"].update({
                "event_key": "treasure_chest", "name": "海底宝箱", "family": "treasure",
                "dangerous": False, "requires_confirmation": False,
            })
            tx.save(state)
        moved = self.v3_service.move("u1", "右游")
        self.assertTrue(moved["success"], moved)
        self.assertIn("海底宝箱", moved["message"])
        self.assertRegex(moved["message"], r"金币\+\d+")
        self.assertIn("本步基础打捞 +2000金币", moved["message"])
        self.assertEqual(moved["message"].count("氧气："), 1)

    def test_v3_rescue_loss_uses_rules_delta_after_this_cells_rewards(self):
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["oxygen"] = 6
            state["base_coins"] = 500
            state["cargo"]["coins"] = 101
            state["cargo"]["premium"] = 3
            state["cells"]["0,3"].update({
                "event_key": "treasure_chest", "name": "救援前宝箱", "family": "treasure",
                "dangerous": False, "requires_confirmation": False,
            })
            tx.save(state)
        rescued = self.v3_service.move("u1", "右游")
        self.assertTrue(rescued["success"], rescued)
        self.assertTrue(rescued["settlement"]["rescued"])
        self.assertIn("金币+", rescued["message"])
        self.assertEqual(rescued["message"].count("氧气耗尽"), 1)
        reward_line = next(
            line for line in rescued["message"].splitlines()
            if line.startswith("救援前宝箱：金币+")
        )
        gross_coins = int(reward_line.split("救援前宝箱：金币+", 1)[1].split("、", 1)[0])
        rescue_line = next(
            line for line in rescued["message"].splitlines()
            if line.startswith("救援损失额外战利品：金币")
        )
        loss_text = rescue_line.split("救援损失额外战利品：金币", 1)[1].split("、", 1)[0]
        loss = int(loss_text)
        self.assertGreater(loss, 10)
        self.assertEqual(rescued["settlement"]["extra_coins"] + loss, 101 + gross_coins)
        self.assertGreaterEqual(rescued["settlement"]["premium"], 3)

    def test_v3_rescue_summary_excludes_prior_node_damage_from_rescue_loss(self):
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["oxygen"] = 6
            state["cargo"]["coins"] = 101
            active = tx.save(state)
        rescued_state = dict(
            active,
            oxygen=0,
            actions=1,
            status="rescued",
            cargo=dict(active["cargo"], coins=73),
            rescue_loss={"coins": 8, "fish": 0},
        )
        fake_result = {
            "success": True,
            "state": rescued_state,
            "message": "🛟 氧气耗尽，已触发救援。",
            "rewards": {
                "coins": 0, "fish": [], "baits": [], "items": [], "premium": 0,
                "base_coins": 0, "message": "鲨鱼造成了金币损失20。",
                "rescue_loss": {"coins": 8, "fish": 0},
            },
            "auto_rescue": True,
            "rescue_loss": {"coins": 8, "fish": 0},
        }
        with patch.object(deep_sea_service_module.rules, "move", return_value=fake_result):
            result = self.v3_service.move("u1", "右游")
        self.assertTrue(result["success"], result)
        self.assertIn("救援损失额外战利品：金币8", result["message"])
        self.assertNotIn("救援损失额外战利品：金币28", result["message"])

    def test_v3_start_handles_active_session_lookup_failure(self):
        with patch.object(self.v3_service, "_active_rules_version", side_effect=RuntimeError("db offline")):
            result = self.v3_service.start_adventure("u1", "浅海")
        self.assertFalse(result["success"])
        self.assertIn("开局未完成", result["message"])

    def test_v3_rescue_loss_never_reduces_protected_base_or_premium(self):
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state.pop("movement_version", None)  # Persisted old session keeps old movement.
            state["oxygen"] = 6
            state["actions"] = 2
            state["visited"].append("0,3")
            state["config"]["base_reward_ratio"] = 0.05
            state["base_coins"] = 500
            state["cargo"] = {
                "coins": 101, "fish": [], "baits": [], "items": [], "premium": 3,
            }
            tx.save(state)
        result = self.v3_service.move("u1", "右游")
        self.assertTrue(result["success"], result)
        self.assertTrue(result["settlement"]["rescued"])
        self.assertEqual(result["settlement"]["base_coins"], 500)
        self.assertEqual(result["settlement"]["extra_coins"], 91)
        self.assertEqual(result["settlement"]["premium"], 3)
        self.assertTrue(result["message"].startswith("🛟 氧气耗尽，救援队已将你带回"))
        self.assertIn("救援损失额外战利品：金币10", result["message"])
        self.assertNotIn("寻找补给", result["message"])

    def test_v3_capacity_failure_freezes_rewards_and_retry_grants_once(self):
        self.enable_hextech()
        self.v3_service.start_adventure("u1", "浅海")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["hextech_runtime"]["premium_granted"] = 1
            state["actions"] = 1
            state["visited"].append("0,3")
            state["position"] = [0, 3]
            state["base_coins"] = 2000
            state["cargo"] = {
                "coins": 500, "premium": 2,
                "fish": [{"fish_id": 1, "quantity": 2}], "baits": [], "items": [],
            }
            tx.save(state)
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("UPDATE users SET fish_pond_capacity = 0 WHERE user_id = 'u1'")
            conn.commit()
        finally:
            conn.close()
        failed = self.v3_service.retreat("u1")
        self.assertFalse(failed["success"])
        self.assertIn("本次收获已保留", failed["message"])
        with self.repo.transaction("u1") as tx:
            frozen = tx.get_active()
            snapshot = json.loads(json.dumps(frozen["pending_settlement"]["state"]))
            self.assertEqual(snapshot["hextech_runtime"]["premium_granted"], 1)
            self.assertEqual(snapshot["hextech_snapshot"]["premium_limit"], 4)
        still_full = self.v3_service.retreat("u1")
        self.assertFalse(still_full["success"])
        with self.repo.transaction("u1") as tx:
            self.assertEqual(tx.get_active()["pending_settlement"]["state"], snapshot)
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("UPDATE users SET fish_pond_capacity = 480 WHERE user_id = 'u1'")
            conn.commit()
        finally:
            conn.close()
        settled = self.v3_service.retreat("u1")
        self.assertTrue(settled["success"], settled)
        self.assertEqual(settled["settlement"]["base_coins"], 2000)
        self.assertEqual(settled["settlement"]["extra_coins"], 500)
        self.assertEqual(settled["settlement"]["premium"], 2)
        self.assertEqual(settled["settlement"]["fish"][0]["quantity"], 2)
        conn = sqlite3.connect(self.db_path)
        try:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM deep_sea_settlements").fetchone()[0], 1)
        finally:
            conn.close()
        self.assertFalse(self.v3_service.retreat("u1")["success"])

    def test_v3_facade_dispatches_existing_v2_session_without_base_reward(self):
        self.assertTrue(self.service.start_adventure("u1", "浅海")["success"])
        prompt = self.v3_service.explore("u1")
        self.assertFalse(prompt["success"])
        self.assertIn("本局策略", prompt["message"])
        result = self.v3_service.retreat("u1")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["settlement"]["base_coins"], 0)
        self.assertEqual(result["settlement"]["wallet_delta"], -10000)
        missing_strategy = self.v3_service.explore("u1")
        self.assertFalse(missing_strategy["success"])
        self.assertIn("已取消策略/数字探索", missing_strategy["message"])

    def test_v3_facade_can_retry_a_frozen_v2_settlement_without_v3_base_coins(self):
        self.assertTrue(self.service.start_adventure("u1", "浅海")["success"])
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("UPDATE users SET fish_pond_capacity = 0 WHERE user_id = 'u1'")
            conn.commit()
        finally:
            conn.close()
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["status"] = "returned"
            state["cargo"] = {
                "coins": 111, "premium": 1,
                "fish": [{"fish_id": 1, "quantity": 1, "unit_value": 100, "quality_level": 0}],
                "baits": [], "items": [],
            }
            try:
                tx.settle(state)
            except Exception as exc:
                self.assertIn("inventory_capacity", str(exc))
                tx.save_pending_settlement(state, "returned")
        blocked = self.v3_service.retreat("u1")
        self.assertFalse(blocked["success"])
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute("UPDATE users SET fish_pond_capacity = 480 WHERE user_id = 'u1'")
            conn.commit()
        finally:
            conn.close()
        settled = self.v3_service.retreat("u1")
        self.assertTrue(settled["success"], settled)
        self.assertEqual(settled["settlement"]["base_coins"], 0)
        self.assertEqual(settled["settlement"]["coins"], 111)
        self.assertEqual(settled["settlement"]["wallet_delta"], -9889)

    def enable_hextech(self, ids=("DS04", "DS05")):
        from core.repositories.sqlite_hextech_repo import SqliteHextechRepository
        from core.services.hextech_service import HextechService
        from core.services.deep_sea_hextech import roll_deep_sea_params
        conn = sqlite3.connect(self.db_path)
        with conn:
            for migration in ("062_add_hextech_daily", "069_add_hextech_reset_credits"):
                importlib.import_module("core.database.migrations." + migration).up(conn.cursor())
        conn.close()
        repo = SqliteHextechRepository(self.db_path)
        self.hextech_repo = repo
        service = HextechService(repo)
        card = {"tier": "gold", "effects": [{"id": key, "tier": "gold",
            "params": roll_deep_sea_params(key, "gold")} for key in ids]}
        repo.create_daily_state("u1", service.get_game_day(), "gold", [card] * 3, "start")
        service.choose("u1", 1)
        self.v3_service.hextech_service = service
        return service

    def test_hextech_snapshot_survives_reset_restart_and_settlement(self):
        service = self.enable_hextech()
        result = self.v3_service.start_adventure("u1", "浅海")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["adventure"]["oxygen"], 120)
        self.assertIn("扩容氧瓶", result["message"])
        service.grant_reset_credits("admin", "u1", 1)
        self.assertEqual(service.reset_for_user("u1")[1], "reset")
        with self.repo.transaction("u1") as tx:
            state = tx.get_active()
            state["hextech_snapshot"]["premium_chance"] = 1
            state["cells"]["0,3"].update({"family": "fish", "dangerous": False,
                                          "requires_confirmation": False})
            tx.save(state)
        result = self.v3_service.move("u1", "右游")
        self.assertTrue(result["success"], result)
        self.assertEqual(result["adventure"]["hextech_runtime"]["premium_granted"], 1)
        self.v3_service.adventure_repo = SqliteDeepSeaRepository(self.db_path)
        active = self.v3_service.get_status("u1")
        self.assertIn("秘藏额外高级货币：1/4", active["message"])
        before = self.user()["premium_currency"]
        result = self.v3_service.retreat("u1")
        self.assertTrue(result["success"], result)
        self.assertGreaterEqual(self.user()["premium_currency"], before + 1)
        after = self.user()["premium_currency"]
        self.v3_service.retreat("u1")
        self.assertEqual(self.user()["premium_currency"], after)

    def test_hextech_read_failure_does_not_charge(self):
        from unittest.mock import Mock
        self.v3_service.hextech_service = SimpleNamespace(
            get_selected_card_in_transaction=Mock(side_effect=RuntimeError("database")))
        before = self.user()
        result = self.v3_service.start_adventure("u1", "浅海")
        self.assertFalse(result["success"])
        self.assertEqual(self.user(), before)
        with self.repo.transaction("u1") as tx:
            self.assertIsNone(tx.get_active())

    def test_hextech_zero_step_return_does_not_award_currency(self):
        self.enable_hextech()
        before = self.user()
        self.assertTrue(self.v3_service.start_adventure("u1", "浅海")["success"])
        self.assertTrue(self.v3_service.retreat("u1")["success"])
        after = self.user()
        self.assertEqual(after["premium_currency"], before["premium_currency"])
        self.assertEqual(after["coins"], before["coins"])


class DeepSeaEventRuleTests(unittest.TestCase):
    def make_state(self, zone="浅海区", round_no=1):
        fee = {"浅海区": 10000, "深海区": 55000, "深渊区": 100000}[zone]
        rounds = {"浅海区": 5, "深海区": 6, "深渊区": 8}[zone]
        return {
            "zone": zone, "entry_fee": fee, "round": round_no, "max_rounds": rounds,
            "oxygen": 100, "danger": 0, "injury_turns": 0, "buffs": [],
            "last_event": None, "cargo": {"coins": 0, "fish": [], "baits": [], "items": [], "premium": 0},
            "gold_cap": fee * 3, "total_value_cap": fee * 3, "premium_cap": 9,
        }

    def test_all_eighteen_event_types_and_zone_specific_weights_exist(self):
        self.assertEqual(len(deep_sea_events.EVENTS), 18)
        for event in deep_sea_events.EVENTS.values():
            self.assertEqual(set(event["weights"]), {"浅海区", "深海区", "深渊区"})

    def test_deep_lord_is_late_and_only_selected_once(self):
        state = self.make_state("深渊区", round_no=6)
        rng = _FixedRng(preferred="deep_lord")
        self.assertNotEqual(deep_sea_events.select_event(state, rng), "deep_lord")
        state["round"] = 7
        state["last_event"] = None
        self.assertEqual(deep_sea_events.select_event(state, rng), "deep_lord")
        self.assertTrue(state["deep_lord_seen"])
        state["last_event"] = None
        self.assertNotEqual(deep_sea_events.select_event(state, rng), "deep_lord")

    def test_probability_branches_and_shield_are_applied(self):
        win = self.make_state()
        result = deep_sea_events.resolve_event(win, "shark", "safe", "2", rng=_FixedRng(random_values=[0]))
        self.assertIn("搏斗成功", result)
        self.assertGreater(win["cargo"]["coins"], 0)

        loss = self.make_state()
        loss["cargo"]["coins"] = 1000
        result = deep_sea_events.resolve_event(loss, "shark", "safe", "2", rng=_FixedRng(random_values=[0.99]))
        self.assertEqual(loss["injury_turns"], 2)
        self.assertEqual(loss["cargo"]["coins"], 900)

        shielded = self.make_state()
        shielded["buffs"] = ["shield"]
        shielded["cargo"]["coins"] = 1000
        result = deep_sea_events.resolve_event(shielded, "storm", "adventure", "2", rng=_FixedRng(random_values=[0.99]))
        self.assertIn("护盾抵挡", result)
        self.assertEqual(shielded["cargo"]["coins"], 1000)

    def test_deep_lord_failure_forces_single_return_and_supply_choices_heal(self):
        failed = self.make_state("深渊区", round_no=7)
        failed["cargo"]["coins"] = 1000
        result = deep_sea_events.resolve_event(
            failed, "deep_lord", "adventure", "2", rng=_FixedRng(random_values=[0.99])
        )
        self.assertTrue(failed["force_retreat"])
        self.assertIn("立即返航", result)
        self.assertEqual(failed["cargo"]["coins"], 800)

        for event, oxygen in (("supply_station", 25), ("mermaid", 20)):
            state = self.make_state()
            state["oxygen"] = 50
            state["injury_turns"] = 2
            result = deep_sea_events.resolve_event(state, event, "safe", "1", rng=_FixedRng())
            self.assertEqual(state["oxygen"], 50 + oxygen)
            self.assertEqual(state["injury_turns"], 0)
            self.assertIn("解除受伤状态", result)

    def test_ghost_ship_requires_explicit_purchase_or_leave(self):
        templates = _Templates()
        state = self.make_state()
        state["cargo"]["coins"] = 5000
        pending = deep_sea_events.make_pending_event("ghost_ship", fee=10000, cargo_coins=5000)
        self.assertIn("1200金币", pending["options"][0]["label"])
        self.assertEqual(pending["options"][1]["label"], "离开商船")
        left = deep_sea_events.resolve_event(state, "ghost_ship", choice="2", rng=_FixedRng(),
                                             bait_catalog=templates.baits)
        self.assertEqual(state["cargo"]["coins"], 5000)
        self.assertIn("未消费", left)
        bought = deep_sea_events.resolve_event(state, "ghost_ship", choice="1", rng=_FixedRng(),
                                               bait_catalog=templates.baits)
        self.assertEqual(state["cargo"]["coins"], 3800)
        self.assertIn("支付本局1200金币", bought)
        self.assertIn("shield", state["buffs"])

        broke = self.make_state()
        result = deep_sea_events.resolve_event(broke, "ghost_ship", choice="1", rng=_FixedRng(),
                                               bait_catalog=templates.baits)
        self.assertEqual(broke["cargo"]["coins"], 0)
        self.assertEqual(broke["cargo"]["baits"], [])
        self.assertIn("余额不足1200金币", result)

        for event, buff in (("mermaid", "blessing"), ("supply_station", "shield")):
            chosen = self.make_state()
            result = deep_sea_events.resolve_event(chosen, event, "safe", "2", rng=_FixedRng())
            self.assertIn(buff, chosen["buffs"])

    def test_completion_bonus_is_once_and_inside_total_budget(self):
        state = self.make_state()
        templates = _Templates()
        amount = deep_sea_events.grant_completion_reward(state, templates.baits, templates.items)
        self.assertEqual(amount, 1000)
        self.assertEqual(deep_sea_events.grant_completion_reward(state, templates.baits, templates.items), 1000)
        self.assertEqual(state["cargo"]["coins"], 1000)

        capped = self.make_state()
        capped["cargo"]["coins"] = 29950
        amount = deep_sea_events.grant_completion_reward(capped, templates.baits, templates.items)
        self.assertEqual(amount, 50)
        self.assertLessEqual(deep_sea_events.cargo_value(capped, templates.baits, templates.items), 30000)

    def test_choice_events_are_shared_and_budget_clipping_is_explained(self):
        self.assertEqual(deep_sea_events.CHOICE_EVENTS, frozenset(deep_sea_events.CHOICES))
        self.assertTrue({"mermaid", "supply_station", "ghost_ship"}.issubset(deep_sea_events.CHOICE_EVENTS))
        state = self.make_state()
        state["cargo"]["coins"] = state["gold_cap"]
        result = deep_sea_events.resolve_event(state, "treasure_chest", rng=_FixedRng(random_values=[0.99, 0.99]),
                                              bait_catalog=_Templates().baits, item_catalog=_Templates().items)
        self.assertIn("货舱额度已满", result)

    def test_premium_has_no_cap_and_does_not_consume_other_reward_budget(self):
        state = self.make_state()
        state["premium_cap"] = 1  # Legacy sessions cannot restore the old ceiling.
        state["cargo"]["coins"] = state["gold_cap"]
        for _ in range(100):
            self.assertEqual(deep_sea_events._grant_premium(state, 1, [], []), 2)
        self.assertEqual(state["cargo"]["premium"], 200)
        self.assertEqual(state["cargo"]["coins"], 30000)
        state["cargo"]["coins"] = 0
        self.assertEqual(deep_sea_events._grant_coins(state, 30000, [], []), 30000)

    def test_zone_premium_quantities_and_fractional_progress_persist(self):
        for zone, expected in (("浅海区", [2, 2]), ("深海区", [2, 3]), ("深渊区", [2, 2])):
            state = self.make_state(zone=zone)
            first = deep_sea_events._grant_premium(state, 1, [], [])
            restored = json.loads(json.dumps(state))
            second = deep_sea_events._grant_premium(restored, 1, [], [])
            self.assertEqual([first, second], expected)
            self.assertEqual(restored["cargo"]["premium"], sum(expected))
        for strategy, expected in (("safe", 9), ("adventure", 10)):
            state = self.make_state(zone="深渊区")
            state["strategy"] = strategy
            for _ in range(4):
                deep_sea_events._grant_premium(state, 1, [], [])
            self.assertEqual(state["cargo"]["premium"], expected)

    def test_chest_premium_chance_is_sixty_five_percent(self):
        for roll, expected in ((0.64, 2), (0.65, 0)):
            state = self.make_state()
            deep_sea_events.resolve_event(state, "treasure_chest",
                                         rng=_FixedRng(random_values=[roll, 0.99]))
            self.assertEqual(state["cargo"]["premium"], expected)

    def test_reward_output_stays_within_gold_budget(self):
        state = self.make_state()
        templates = _Templates()
        for _ in range(100):
            deep_sea_events.resolve_event(
                state, "treasure_chest", rng=_FixedRng(random_values=[0.99, 0.99]),
                fish_catalog=templates.fish, bait_catalog=templates.baits, item_catalog=templates.items,
            )
        self.assertLessEqual(state["cargo"]["coins"], 30000)
        self.assertLessEqual(deep_sea_events.cargo_value(state, templates.baits, templates.items), 30000)

    def test_bait_quantity_is_limited_by_remaining_value_budget(self):
        state = self.make_state()
        state["total_value_cap"] = 500
        bait = SimpleNamespace(bait_id=9, name="贵重鱼饵", rarity=1, cost=300)
        count = deep_sea_events._add_bait(
            state, [bait], _FixedRng(), 3, 1, [], []
        )
        self.assertEqual(count, 1)
        self.assertLessEqual(deep_sea_events.cargo_value(state), 500)



if __name__ == "__main__":
    unittest.main()
