import importlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import types
import unittest
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace


if "astrbot" not in sys.modules:
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = SimpleNamespace(
        debug=lambda *args, **kwargs: None,
        info=lambda *args, **kwargs: None,
        warning=lambda *args, **kwargs: None,
        error=lambda *args, **kwargs: None,
    )
    astrbot.api = api
    sys.modules["astrbot"] = astrbot
    sys.modules["astrbot.api"] = api

from core.repositories.sqlite_deep_sea_repo import (
    DeepSeaInventoryCapacityError,
    DeepSeaVersionConflictError,
    SqliteDeepSeaRepository,
)


deep_sea_migration = importlib.import_module(
    "core.database.migrations.066_add_deep_sea_sessions"
)


class SqliteDeepSeaRepositoryTests(unittest.TestCase):
    @contextmanager
    def connection(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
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
                base_value INTEGER NOT NULL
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
            INSERT INTO users
                (user_id, coins, fish_pond_capacity, deep_sea_attempts_today)
            VALUES ('u1', 1000, 480, 0);
            INSERT INTO fish (fish_id, name, base_value) VALUES (1, '银鱼', 100);
            INSERT INTO baits (bait_id, name) VALUES (1, '普通蚯蚓');
            INSERT INTO items (item_id, name) VALUES (1, '小型补给');
            INSERT INTO user_fish_inventory
                (user_id, fish_id, quality_level, unit_value, quantity)
            VALUES ('u1', 1, 0, 100, 2);
            INSERT INTO user_bait_inventory (user_id, bait_id, quantity)
            VALUES ('u1', 1, 3);
            INSERT INTO user_items (user_id, item_id, quantity)
            VALUES ('u1', 1, 1);
            """
        )
        deep_sea_migration.up(conn.cursor())
        conn.commit()
        conn.close()
        self.repo = SqliteDeepSeaRepository(self.db_path)

    def tearDown(self):
        os.unlink(self.db_path)

    @staticmethod
    def make_state(session_id="run-1", fee=100, cargo=None):
        return {
            "session_id": session_id,
            "user_id": "u1",
            "rules_version": 2,
            "zone": "浅海",
            "entry_fee": fee,
            "round": 0,
            "max_rounds": 5,
            "oxygen": 100,
            "danger": 0,
            "injury_turns": 0,
            "buffs": [],
            "cargo": cargo or {"coins": 0, "fish": [], "baits": [], "items": [], "premium": 0},
            "pending_event": None,
            "last_event": None,
            "started_at": "2026-10-13T12:00:00",
            "status": "active",
            "version": 0,
        }

    def fetch_user(self):
        with self.connection() as conn:
            return dict(conn.execute("SELECT * FROM users WHERE user_id = 'u1'").fetchone())

    def test_start_and_settlement_grant_exact_cargo_once(self):
        with self.connection() as conn:
            conn.execute("ALTER TABLE users ADD COLUMN is_ai INTEGER NOT NULL DEFAULT 0")
            importlib.import_module('core.database.migrations.075_add_daily_activity').up(conn.cursor())
            conn.commit()
        self.repo.daily_activity_enabled = True
        cargo = {
            "coins": 250,
            "premium": 2,
            "fish": [
                {"fish_id": 1, "quantity": 3, "unit_value": 100, "quality_level": 0},
                {"fish_id": 1, "quantity": 1, "unit_value": 150, "quality_level": 1},
            ],
            "baits": [{"bait_id": 1, "quantity": 4}],
            "items": [{"item_id": 1, "quantity": 2}],
        }
        state = self.make_state(cargo=cargo)
        with self.repo.transaction("u1") as tx:
            started = tx.start(state, fee=100, today="2026-10-13", daily_limit=3)
            self.assertEqual(tx.get_user()["coins"], 900)
            self.assertEqual(tx.get_active()["session_id"], "run-1")

        with self.repo.transaction("u1") as tx:
            settlement = tx.settle(started)
        self.assertEqual(settlement["coins"], 250)
        self.assertEqual(settlement["premium"], 2)
        self.assertEqual(settlement["entry_fee"], 100)
        self.assertEqual(settlement["wallet_delta"], 150)
        self.assertEqual(settlement["status"], "completed")

        # A retry with the original stale request returns the journaled result.
        with self.repo.transaction("u1") as tx:
            retry = tx.settle(started)
        self.assertEqual(retry, settlement)

        user = self.fetch_user()
        self.assertEqual(user["coins"], 1150)
        self.assertEqual(user["premium_currency"], 2)
        self.assertEqual(user["total_coins_earned"], 250)
        self.assertEqual(user["max_coins"], 1150)
        with self.connection() as conn:
            fish_rows = [tuple(row) for row in conn.execute(
                "SELECT quality_level, unit_value, quantity FROM user_fish_inventory "
                "WHERE user_id = 'u1' ORDER BY quality_level, unit_value"
            ).fetchall()]
            bait_qty = conn.execute(
                "SELECT quantity FROM user_bait_inventory WHERE user_id = 'u1' AND bait_id = 1"
            ).fetchone()[0]
            item_qty = conn.execute(
                "SELECT quantity FROM user_items WHERE user_id = 'u1' AND item_id = 1"
            ).fetchone()[0]
            settlement_count = conn.execute("SELECT COUNT(*) FROM deep_sea_settlements").fetchone()[0]
            activity = conn.execute("SELECT value FROM daily_activity_progress WHERE user_id='u1' AND metric='deep_sea'").fetchone()[0]
        self.assertEqual(fish_rows, [(0, 100, 5), (1, 150, 1)])
        self.assertEqual(bait_qty, 7)
        self.assertEqual(item_qty, 3)
        self.assertEqual(settlement_count, 1)
        self.assertEqual(activity, 1)

    def test_start_is_atomic_and_enforces_active_and_daily_limits(self):
        state = self.make_state()
        with self.repo.transaction("u1") as tx:
            tx.start(state, fee=100, today="2026-10-13", daily_limit=1)

        with self.assertRaisesRegex(ValueError, "^active_session$"):
            with self.repo.transaction("u1") as tx:
                tx.start(self.make_state("run-2"), fee=100, today="2026-10-13", daily_limit=1)
        user = self.fetch_user()
        self.assertEqual(user["coins"], 900)
        self.assertEqual(user["deep_sea_attempts_today"], 1)

        with self.repo.transaction("u1") as tx:
            tx.settle(state)
        with self.assertRaisesRegex(ValueError, "^daily_limit$"):
            with self.repo.transaction("u1") as tx:
                tx.start(self.make_state("run-2"), fee=100, today="2026-10-13", daily_limit=1)
        user = self.fetch_user()
        self.assertEqual(user["coins"], 900)
        self.assertEqual(user["deep_sea_attempts_today"], 1)

    def test_outer_rollback_reverts_fee_count_and_session(self):
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with self.repo.transaction("u1") as tx:
                tx.start(self.make_state(), fee=100, today="2026-10-13", daily_limit=3)
                raise RuntimeError("abort")
        user = self.fetch_user()
        self.assertEqual(user["coins"], 1000)
        self.assertEqual(user["deep_sea_attempts_today"], 0)
        with self.repo.transaction("u1") as tx:
            self.assertIsNone(tx.get_active())

    def test_v3_protected_base_coins_are_included_in_atomic_settlement_once(self):
        state = self.make_state(
            cargo={"coins": 250, "premium": 2, "fish": [], "baits": [], "items": []}
        )
        state["rules_version"] = 3
        state["base_coins"] = 300
        with self.repo.transaction("u1") as tx:
            started = tx.start(state, fee=100, today="2026-10-13", daily_limit=3)
            terminal = dict(started, status="returned")
            settlement = tx.settle(terminal)
        self.assertEqual(settlement["base_coins"], 300)
        self.assertEqual(settlement["extra_coins"], 250)
        self.assertEqual(settlement["coins"], 550)
        self.assertEqual(settlement["wallet_delta"], 450)
        self.assertEqual(self.fetch_user()["coins"], 1450)
        self.assertEqual(self.fetch_user()["total_coins_earned"], 550)

    def test_v2_settlement_cannot_receive_v3_base_coins(self):
        state = self.make_state()
        state["rules_version"] = 2
        state["base_coins"] = 100
        with self.repo.transaction("u1") as tx:
            started = tx.start(state, fee=100, today="2026-10-13", daily_limit=3)
        with self.assertRaisesRegex(ValueError, "^invalid_state:base_coins.rules_version$"):
            with self.repo.transaction("u1") as tx:
                tx.settle(dict(started, status="returned"))
        self.assertEqual(self.fetch_user()["coins"], 900)
        self.assertEqual(self.fetch_user()["total_coins_earned"], 0)
        with self.repo.transaction("u1") as tx:
            self.assertEqual(tx.get_active()["session_id"], "run-1")

    def test_submitted_rules_version_cannot_upgrade_a_stored_v2_session(self):
        state = self.make_state()
        state["rules_version"] = 2
        with self.repo.transaction("u1") as tx:
            started = tx.start(state, fee=100, today="2026-10-13", daily_limit=3)
        with self.assertRaisesRegex(ValueError, "^rules_version_mismatch$"):
            with self.repo.transaction("u1") as tx:
                tx.save(dict(started, rules_version=3, base_coins=100))
        forged = dict(started, status="returned", rules_version=3, base_coins=100)
        with self.assertRaisesRegex(ValueError, "^rules_version_mismatch$"):
            with self.repo.transaction("u1") as tx:
                tx.settle(forged)
        self.assertEqual(self.fetch_user()["coins"], 900)
        with self.repo.transaction("u1") as tx:
            self.assertEqual(tx.get_active()["rules_version"], 2)

    def test_entry_fee_refund_is_atomic_but_not_counted_as_earned_coins(self):
        state = self.make_state(
            cargo={"coins": 0, "premium": 0, "fish": [], "baits": [], "items": []}
        )
        state["rules_version"] = 3
        state["actions"] = 0
        state["entry_fee_refund"] = 100
        with self.repo.transaction("u1") as tx:
            started = tx.start(state, fee=100, today="2026-10-13", daily_limit=3)
            terminal = dict(started, status="returned")
            settlement = tx.settle(terminal)
        self.assertEqual(settlement["wallet_delta"], 0)
        self.assertEqual(settlement["entry_fee_refund"], 100)
        user = self.fetch_user()
        self.assertEqual(user["coins"], 1000)
        self.assertEqual(user["total_coins_earned"], 0)
        self.assertEqual(user["max_coins"], 1000)

    def test_entry_fee_refund_checks_stored_actions_and_zero_rewards(self):
        state = self.make_state()
        state["rules_version"] = 3
        state["actions"] = 0
        with self.repo.transaction("u1") as tx:
            started = tx.start(state, fee=100, today="2026-10-13", daily_limit=3)
            acted = dict(started, actions=1)
            acted = tx.save(acted)
        forged_no_action = dict(
            acted, actions=0, status="returned", entry_fee_refund=100
        )
        with self.assertRaisesRegex(ValueError, "^invalid_state:entry_fee_refund$"):
            with self.repo.transaction("u1") as tx:
                tx.settle(forged_no_action)
        self.assertEqual(self.fetch_user()["coins"], 900)

        # A separate zero-action session still cannot receive a refund if the
        # submitted terminal snapshot fabricates cargo.
        with self.repo.transaction("u1") as tx:
            tx.settle(dict(acted, status="returned"))
            fresh = dict(state, session_id="run-2")
            started_fresh = tx.start(fresh, fee=100, today="2026-10-13", daily_limit=3)
        forged_reward = dict(started_fresh, status="returned", entry_fee_refund=100)
        forged_reward["cargo"] = dict(forged_reward["cargo"], coins=1)
        with self.assertRaisesRegex(ValueError, "^invalid_state:entry_fee_refund$"):
            with self.repo.transaction("u1") as tx:
                tx.settle(forged_reward)

    def test_entry_fee_refund_rejects_rewards_in_stored_state(self):
        for session_id, reward_kind in (("run-base", "base"), ("run-cargo", "cargo")):
            state = self.make_state(session_id=session_id)
            state["rules_version"] = 3
            state["actions"] = 0
            if reward_kind == "base":
                state["base_coins"] = 50
            else:
                state["cargo"]["coins"] = 50
            with self.repo.transaction("u1") as tx:
                started = tx.start(state, fee=100, today="2026-10-13", daily_limit=3)
            forged = dict(started, status="returned", entry_fee_refund=100, base_coins=0)
            forged["cargo"] = {
                "coins": 0, "premium": 0, "fish": [], "baits": [], "items": [],
            }
            with self.assertRaisesRegex(ValueError, "^invalid_state:entry_fee_refund$"):
                with self.repo.transaction("u1") as tx:
                    tx.settle(forged)
            with self.repo.transaction("u1") as tx:
                tx.settle(dict(started, status="returned"))

    def test_inventory_foreign_key_failure_rolls_back_whole_settlement(self):
        state = self.make_state(
            cargo={
                "coins": 250,
                "premium": 2,
                "fish": [],
                "baits": [{"bait_id": 1, "quantity": 4}],
                "items": [{"item_id": 999, "quantity": 2}],
            }
        )
        with self.repo.transaction("u1") as tx:
            started = tx.start(state, fee=100, today="2026-10-13", daily_limit=3)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.repo.transaction("u1") as tx:
                tx.settle(started)
        user = self.fetch_user()
        self.assertEqual(user["coins"], 900)
        self.assertEqual(user["premium_currency"], 0)
        with self.connection() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT quantity FROM user_bait_inventory WHERE user_id = 'u1' AND bait_id = 1"
                ).fetchone()[0],
                3,
            )
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM deep_sea_settlements").fetchone()[0], 0)
        with self.repo.transaction("u1") as tx:
            self.assertEqual(tx.get_active()["session_id"], "run-1")

    def test_stale_version_is_rejected_and_concurrent_settlement_is_idempotent(self):
        state = self.make_state(
            cargo={"coins": 50, "premium": 0, "fish": [], "baits": [], "items": []}
        )
        state["rules_version"] = 3
        state["base_coins"] = 200
        with self.repo.transaction("u1") as tx:
            started = tx.start(
                state,
                fee=100,
                today="2026-10-13",
                daily_limit=3,
            )
        changed = dict(started)
        changed["round"] = 1
        with self.repo.transaction("u1") as tx:
            saved = tx.save(changed)
        self.assertEqual(saved["version"], 1)
        with self.assertRaises(DeepSeaVersionConflictError):
            with self.repo.transaction("u1") as tx:
                tx.save(changed)

        # Both requests race with the same final state; SQLite serializes them,
        # and the second one reads the unique settlement record.
        barrier = threading.Barrier(2)

        def settle_once():
            barrier.wait()
            with self.repo.transaction("u1") as tx:
                return tx.settle(saved)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: settle_once(), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0]["wallet_delta"], 150)
        self.assertEqual(self.fetch_user()["coins"], 1150)
        with self.connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM deep_sea_settlements").fetchone()[0], 1)

    def test_capacity_error_keeps_cargo_unsettled(self):
        with self.connection() as conn:
            conn.execute("UPDATE users SET fish_pond_capacity = 3 WHERE user_id = 'u1'")
            conn.commit()
        state = self.make_state(
            cargo={
                "coins": 50,
                "premium": 0,
                "fish": [{"fish_id": 1, "quantity": 2, "unit_value": 100, "quality_level": 0}],
                "baits": [],
                "items": [],
            }
        )
        with self.repo.transaction("u1") as tx:
            started = tx.start(state, fee=100, today="2026-10-13", daily_limit=3)
        with self.assertRaises(DeepSeaInventoryCapacityError) as caught:
            with self.repo.transaction("u1") as tx:
                tx.settle(started)
        self.assertEqual(caught.exception.code, "inventory_capacity")
        self.assertEqual(caught.exception.resources["fish"]["available"], 1)
        self.assertEqual(self.fetch_user()["coins"], 900)
        with self.repo.transaction("u1") as tx:
            self.assertEqual(tx.get_active()["session_id"], "run-1")

    def test_capacity_failure_saves_and_retries_frozen_terminal_settlement(self):
        with self.connection() as conn:
            conn.execute("UPDATE users SET fish_pond_capacity = 3 WHERE user_id = 'u1'")
            conn.commit()
        state = self.make_state(
            cargo={
                "coins": 70,
                "premium": 0,
                "fish": [{"fish_id": 1, "quantity": 2, "unit_value": 100, "quality_level": 0}],
                "baits": [],
                "items": [],
            }
        )
        with self.repo.transaction("u1") as tx:
            started = tx.start(state, fee=100, today="2026-10-13", daily_limit=3)
            terminal = dict(started)
            terminal["status"] = "rescued"
            terminal["rescue_loss"] = {"coins": 30, "fish": 0, "baits": 0, "items": 0, "premium": 0}
            try:
                tx.settle(terminal, rescued=True)
            except DeepSeaInventoryCapacityError:
                pending_state = tx.save_pending_settlement(terminal, "rescued")
            else:
                self.fail("capacity-limited settlement should be retained for retry")
            self.assertEqual(pending_state["status"], "active")
            self.assertEqual(pending_state["pending_settlement"]["kind"], "rescued")
            frozen = pending_state["pending_settlement"]["state"]
            self.assertEqual(frozen["status"], "rescued")
            self.assertEqual(frozen["version"], pending_state["version"])
            self.assertEqual(frozen["cargo"]["coins"], 70)
            self.assertEqual(frozen["rescue_loss"]["coins"], 30)

        self.assertEqual(self.fetch_user()["coins"], 900)
        with self.repo.transaction("u1") as tx:
            current = tx.get_active()
            self.assertEqual(current["pending_settlement"]["state"], frozen)
            altered = dict(frozen)
            altered["cargo"] = dict(frozen["cargo"], coins=100)
            with self.assertRaisesRegex(ValueError, "^pending_settlement_mismatch$"):
                tx.settle(altered, rescued=True)

        with self.connection() as conn:
            conn.execute("UPDATE users SET fish_pond_capacity = 10 WHERE user_id = 'u1'")
            conn.commit()
        with self.repo.transaction("u1") as tx:
            pending = tx.get_active()["pending_settlement"]
            settlement = tx.settle(pending["state"], rescued=pending["rescued"])
        self.assertEqual(settlement["status"], "rescued")
        self.assertEqual(settlement["coins"], 70)
        self.assertEqual(settlement["wallet_delta"], -30)
        self.assertEqual(self.fetch_user()["coins"], 970)
        with self.connection() as conn:
            row = conn.execute(
                "SELECT state_json, status FROM deep_sea_sessions WHERE session_id = 'run-1'"
            ).fetchone()
            self.assertEqual(row["status"], "rescued")
            self.assertNotIn("pending_settlement", json.loads(row["state_json"]))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM deep_sea_settlements").fetchone()[0], 1)

    def test_full_migration_chain_service_and_repository_integration(self):
        fd, db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        conn = None
        try:
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            migration_dir = Path(__file__).resolve().parents[1] / "core" / "database" / "migrations"
            migrations = sorted(
                (path for path in migration_dir.glob("[0-9][0-9][0-9]_*.py")),
                key=lambda path: int(path.name.split("_", 1)[0]),
            )
            for path in migrations:
                if path.name.startswith("042_"):
                    # Existing migration 042 creates cats without rarity, then
                    # indexes cats(rarity). Seed the pre-existing production
                    # schema shape so the remaining chain can be exercised.
                    conn.execute(
                        """
                        CREATE TABLE cats (
                            cat_id INTEGER PRIMARY KEY AUTOINCREMENT,
                            name TEXT NOT NULL,
                            description TEXT,
                            icon_url TEXT,
                            base_hunger INTEGER NOT NULL DEFAULT 100,
                            base_mood INTEGER NOT NULL DEFAULT 100,
                            base_health INTEGER NOT NULL DEFAULT 100,
                            fishing_bonus REAL NOT NULL DEFAULT 0.0,
                            rare_bonus REAL NOT NULL DEFAULT 0.0,
                            coin_bonus REAL NOT NULL DEFAULT 0.0,
                            rarity INTEGER NOT NULL DEFAULT 1
                        )
                        """
                    )
                module = importlib.import_module("core.database.migrations." + path.stem)
                module.up(conn.cursor())
                conn.commit()

            conn.execute(
                "INSERT INTO users (user_id, nickname, coins) VALUES ('full-user', 'Full User', 100000)"
            )
            conn.execute(
                "INSERT INTO fish (fish_id, name, rarity, base_value, min_weight, max_weight) "
                "VALUES (1, '测试鱼', 2, 120, 1, 100)"
            )
            conn.execute(
                "INSERT INTO baits (bait_id, name, rarity, cost) VALUES (1, '测试鱼饵', 1, 100)"
            )
            conn.execute(
                "INSERT INTO items (item_id, name, rarity, is_consumable, effect_type) "
                "VALUES (1, '测试补给', 1, 1, 'RESET_FISHING_COOLDOWN')"
            )
            conn.commit()
            conn.close()

            from core.services.deep_sea_service import DeepSeaService

            class SqliteTemplateCatalog:
                def _read(self, query):
                    db = sqlite3.connect(db_path)
                    try:
                        db.row_factory = sqlite3.Row
                        return [dict(row) for row in db.execute(query).fetchall()]
                    finally:
                        db.close()

                def get_all_fish(self):
                    return self._read("SELECT fish_id, name, rarity, base_value FROM fish")

                def get_all_baits(self):
                    return self._read("SELECT bait_id, name, rarity, cost FROM baits")

                def get_all(self):
                    return self._read(
                        "SELECT item_id, name, is_consumable, effect_type FROM items"
                    )

            repo = SqliteDeepSeaRepository(db_path)
            service = DeepSeaService(
                SimpleNamespace(db_path=db_path),
                None,
                SqliteTemplateCatalog(),
                None,
                None,
                {"deep_sea_entry_fee_shallow": 10000, "deep_sea_daily_limit": 3},
                adventure_repo=repo,
            )
            started = service.start_adventure("full-user", "浅海")
            self.assertTrue(started["success"], started)
            first_move = service.move("full-user", "右游")
            self.assertTrue(first_move["success"], first_move)
            with repo.transaction("full-user") as tx:
                state = tx.get_active()
                self.assertEqual(state["base_coins"], 2000)
                state["cargo"] = {
                    "coins": 50,
                    "premium": 1,
                    "fish": [{"fish_id": 1, "quantity": 2, "unit_value": 1, "quality_level": 0}],
                    "baits": [{"bait_id": 1, "quantity": 3}],
                    "items": [{"item_id": 1, "quantity": 1}],
                }
                tx.save(state)
            result = service.retreat("full-user")
            self.assertTrue(result["success"], result)
            self.assertEqual(result["settlement"]["wallet_delta"], -7950)

            db = sqlite3.connect(db_path)
            try:
                db.row_factory = sqlite3.Row
                fish_columns = db.execute("PRAGMA table_info(user_fish_inventory)").fetchall()
                primary_key = [row["name"] for row in sorted(fish_columns, key=lambda row: row["pk"]) if row["pk"]]
                fish_column_names = {row["name"] for row in fish_columns}
                inventory_foreign_keys = {
                    (row["table"], row["from"], row["to"], row["on_delete"])
                    for row in db.execute("PRAGMA foreign_key_list(user_fish_inventory)")
                }
                bait_columns = db.execute("PRAGMA table_info(user_bait_inventory)").fetchall()
                bait_primary_key = [row["name"] for row in sorted(bait_columns, key=lambda row: row["pk"]) if row["pk"]]
                bait_foreign_keys = {
                    (row["table"], row["from"], row["to"], row["on_delete"])
                    for row in db.execute("PRAGMA foreign_key_list(user_bait_inventory)")
                }
                item_columns = db.execute("PRAGMA table_info(user_items)").fetchall()
                item_primary_key = [row["name"] for row in sorted(item_columns, key=lambda row: row["pk"]) if row["pk"]]
                item_foreign_keys = {
                    (row["table"], row["from"], row["to"], row["on_delete"])
                    for row in db.execute("PRAGMA foreign_key_list(user_items)")
                }
                fish_rows = [tuple(row) for row in db.execute(
                    "SELECT fish_id, quality_level, unit_value, quantity FROM user_fish_inventory "
                    "WHERE user_id = 'full-user'"
                ).fetchall()]
                bait_qty = db.execute(
                    "SELECT quantity FROM user_bait_inventory WHERE user_id = 'full-user' AND bait_id = 1"
                ).fetchone()[0]
                item_qty = db.execute(
                    "SELECT quantity FROM user_items WHERE user_id = 'full-user' AND item_id = 1"
                ).fetchone()[0]
                fk_errors = db.execute("PRAGMA foreign_key_check").fetchall()
                user_coins = db.execute(
                    "SELECT coins FROM users WHERE user_id = 'full-user'"
                ).fetchone()[0]
            finally:
                db.close()
            self.assertEqual(primary_key, ["user_id", "fish_id", "quality_level", "unit_value"])
            self.assertTrue({"unit_value", "quantity", "no_sell_until"}.issubset(fish_column_names))
            self.assertEqual(
                inventory_foreign_keys,
                {
                    ("users", "user_id", "user_id", "CASCADE"),
                    ("fish", "fish_id", "fish_id", "CASCADE"),
                },
            )
            self.assertEqual(bait_primary_key, ["user_id", "bait_id"])
            self.assertEqual(
                bait_foreign_keys,
                {
                    ("users", "user_id", "user_id", "CASCADE"),
                    ("baits", "bait_id", "bait_id", "CASCADE"),
                },
            )
            self.assertEqual(item_primary_key, ["user_id", "item_id"])
            self.assertEqual(
                item_foreign_keys,
                {
                    ("users", "user_id", "user_id", "CASCADE"),
                    ("items", "item_id", "item_id", "CASCADE"),
                },
            )
            self.assertEqual(fish_rows, [(1, 0, 120, 2)])
            self.assertEqual(bait_qty, 3)
            self.assertEqual(item_qty, 1)
            self.assertEqual(user_coins, 92050)
            self.assertEqual(fk_errors, [])
        finally:
            if conn is not None:
                conn.close()
            os.unlink(db_path)


if __name__ == "__main__":
    unittest.main()
