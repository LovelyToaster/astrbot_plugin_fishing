import ast
import importlib
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from core.repositories.sqlite_hextech_repo import SqliteHextechRepository
from core.services.hextech_service import HextechService

source = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8"))
plugin = next(n for n in source.body if isinstance(n, ast.ClassDef) and n.name == "FishingPlugin")
node = next(n for n in plugin.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "hextech")
node.decorator_list = []
namespace = {"AstrMessageEvent": object, "logger": SimpleNamespace(info=Mock(), error=Mock()),
             "Comp": SimpleNamespace(At=type("At", (), {}))}
exec(compile(ast.Module(body=[node], type_ignores=[]), "main.py", "exec"), namespace)
handler = namespace["hextech"]


class ResetRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = str(Path(self.directory.name) / "fish.db")
        with sqlite3.connect(self.path) as conn:
            for migration in ("062_add_hextech_daily", "064_add_hextech_offer_history",
                              "069_add_hextech_reset_credits"):
                importlib.import_module("core.database.migrations." + migration).up(conn.cursor())
            conn.execute("CREATE TABLE users(user_id TEXT PRIMARY KEY, is_ai INTEGER, wof_hextech_snapshot TEXT)")
            conn.executemany("INSERT INTO users VALUES (?,?,?)", [("a", 0, '{"old":1}'), ("b", 0, None), ("ai", 1, None)])
        conn.close()
        self.repo = SqliteHextechRepository(self.path)
        self.now = datetime(2026, 10, 22, 12, tzinfo=timezone(timedelta(hours=8)))
        self.service = HextechService(self.repo, clock=lambda: self.now)
        self.service.ensure_daily_state("a")
        self.service.choose("a", 1)
        self.service.ensure_daily_state("b")

    def tearDown(self):
        self.repo._get_connection().close()
        self.directory.cleanup()

    def grant(self, target="全体", amount=1, batch=None):
        return self.service.grant_reset_credits("admin", target, amount, batch)

    def test_grant_is_non_destructive_idempotent_and_excludes_ai(self):
        before = self.service.get_daily_state("a")
        self.grant(batch="one")
        self.grant(batch="one")
        self.assertEqual(self.service.get_reset_balance("a"), 1)
        self.assertEqual(self.service.get_reset_balance("b"), 1)
        self.assertEqual(self.service.get_reset_balance("ai"), 0)
        self.assertEqual(self.service.get_daily_state("a"), before)
        self.grant(amount=2)
        self.assertEqual(self.service.get_reset_balance("a"), 3)
        self.assertEqual(self.repo._get_connection().execute("SELECT wof_hextech_snapshot FROM users WHERE user_id='a'").fetchone()[0], '{"old":1}')

    def test_reset_selected_and_unselected_restore_two_refreshes(self):
        self.grant()
        self.service.reroll("b")
        self.service.reroll("b")
        other = self.service.get_daily_state("b")
        state, status = self.service.reset_for_user("a")
        self.assertEqual(status, "reset")
        self.assertIsNone(state["selected_index"])
        self.assertIsNone(self.service.get_selected_card("a"))
        self.assertEqual(self.service.get_daily_state("b"), other)
        self.assertEqual(self.service.get_reset_balance("a"), 0)
        self.assertEqual(self.service.reset_for_user("a")[1], "no_credits")
        self.assertEqual(self.service.reset_for_user("b")[1], "reset")
        self.assertEqual(self.service.reroll("b")[1], "rerolled")
        self.assertEqual(self.service.reroll("b")[1], "rerolled")
        self.assertEqual(self.service.reroll("b")[1], "limit_reached")

    def test_cross_day_reset_blocks_carried_card_and_preserves_history(self):
        self.grant(target="a", amount=2)
        self.now += timedelta(days=1)
        self.assertIsNotNone(self.service.get_selected_card("a"))
        self.assertEqual(self.service.reset_for_user("a")[1], "reset")
        self.assertIsNone(self.service.get_selected_card("a"))
        self.assertEqual(self.repo._get_connection().execute("SELECT count(*) FROM hextech_daily_choices WHERE actor_id='a'").fetchone()[0], 2)
        self.repo._get_connection().close()
        self.repo._local.connection = None
        self.assertEqual(self.service.get_reset_balance("a"), 1)

    def test_invalid_targets_and_amounts_never_grant(self):
        for target in ("missing", "ai"):
            with self.assertRaises(ValueError):
                self.grant(target=target)
        for amount in (0, -1, 101, 1.5, True):
            with self.assertRaises(ValueError):
                self.grant(amount=amount)
        self.assertEqual(self.service.get_reset_balance("a"), 0)

    def test_failed_ledger_write_rolls_back_credits_candidates_and_history(self):
        self.grant()
        before = self.service.get_daily_state("a")
        conn = self.repo._get_connection()
        history = [tuple(r) for r in conn.execute("SELECT * FROM hextech_offer_history")]
        with conn:
            conn.execute("CREATE TRIGGER deny_reset BEFORE INSERT ON hextech_reset_ledger WHEN NEW.reason='consume' BEGIN SELECT RAISE(ABORT,'blocked'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.service.reset_for_user("a")
        self.assertEqual(self.service.get_reset_balance("a"), 1)
        self.assertEqual(self.service.get_daily_state("a"), before)
        self.assertEqual([tuple(r) for r in conn.execute("SELECT * FROM hextech_offer_history")], history)

    def test_failed_grant_is_all_or_nothing(self):
        conn = self.repo._get_connection()
        with conn:
            conn.execute("CREATE TRIGGER deny_grant BEFORE INSERT ON hextech_reset_ledger WHEN NEW.actor_id='b' BEGIN SELECT RAISE(ABORT,'blocked'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.grant()
        self.assertEqual(self.service.get_reset_balance("a"), 0)

    def test_concurrent_consumers_of_same_state_only_one_wins(self):
        self.grant(amount=2)
        expected = self.service.get_daily_state("a")
        offers = self.service._make_offers("a", self.service.get_game_day())
        def consume(index):
            repo = SqliteHextechRepository(self.path)
            try:
                return repo.consume_reset_and_replace_today("a", self.service.get_game_day(), offers,
                    "unique-" + str(index), expected, "consume-" + str(index))[1]
            finally:
                repo._get_connection().close()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(consume, (1, 2)))
        self.assertCountEqual(results, ["reset", "conflict"])
        self.assertEqual(self.service.get_reset_balance("a"), 1)

    def test_candidate_generation_failure_does_not_spend(self):
        self.grant()
        self.service._make_offers = Mock(side_effect=RuntimeError("rng"))
        with self.assertRaises(RuntimeError):
            self.service.reset_for_user("a")
        self.assertEqual(self.service.get_reset_balance("a"), 1)


class ResetCommandTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, admin=False, text="/海克斯 重置", messages=None):
        service = SimpleNamespace(
            reset_for_user=Mock(return_value=({}, "reset")),
            render_offers=Mock(return_value="候选及剩余次数"),
            grant_reset_credits=Mock(return_value={"users": 2, "amount": 1, "batch_id": "batch"}))
        plugin = SimpleNamespace(hextech_service=service, _get_effective_user_id=Mock(return_value="proxy"))
        event = SimpleNamespace(message_str=text, is_admin=lambda: admin,
            get_sender_id=lambda: "real-sender", plain_result=lambda text: text,
            get_messages=lambda: messages or [])
        replies = [reply async for reply in handler(plugin, event)]
        return service, plugin, replies

    async def test_player_and_admin_reset_real_self(self):
        for admin in (False, True):
            service, plugin, replies = await self.invoke(admin)
            service.reset_for_user.assert_called_once_with("real-sender")
            plugin._get_effective_user_id.assert_not_called()
            self.assertIn("已消耗1次", replies[0])

    async def test_grant_requires_real_admin_and_does_not_generate_own_card(self):
        service, _, replies = await self.invoke(False, "/海克斯 发放重置 全体 1")
        service.grant_reset_credits.assert_not_called()
        self.assertIn("只有管理员", replies[0])
        service, plugin, replies = await self.invoke(True, "/海克斯 发放重置 全体 1")
        service.grant_reset_credits.assert_called_once_with("real-sender", "全体", 1)
        service.reset_for_user.assert_not_called()
        plugin._get_effective_user_id.assert_not_called()

    async def test_invalid_arguments_do_not_mutate(self):
        for text in ("/海克斯 重置 extra", "/海克斯 发放重置 全体 0",
                     "/海克斯 发放重置 全体 -1", "/海克斯 发放重置 全体 101",
                     "/海克斯 发放重置 全体 1.5", "/海克斯 发放重置 全体 1 extra"):
            service, _, replies = await self.invoke(True, text)
            service.reset_for_user.assert_not_called()
            service.grant_reset_credits.assert_not_called()
            self.assertIn("用法", replies[0])

    async def test_structured_mention_without_plain_target(self):
        mention = namespace["Comp"].At()
        mention.qq = "123"
        service, _, _ = await self.invoke(True, "/海克斯 发放重置 2", [mention])
        service.grant_reset_credits.assert_called_once_with("real-sender", "123", 2)
