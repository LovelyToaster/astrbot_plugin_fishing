import asyncio
import ast
import importlib
import json
import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.repositories.sqlite_update_notice_repo import SqliteUpdateNoticeRepository
from core.services.update_notice_service import UpdateNoticeService, parse_version


ROOT = Path(__file__).resolve().parents[1]


class UpdateNoticeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.db = str(Path(self.temp.name) / "test.db")
        self.log = Path(self.temp.name) / "updates.json"
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE users (user_id TEXT PRIMARY KEY, is_ai INTEGER)")
            conn.executemany("INSERT INTO users VALUES (?, ?)", [("p", 0), ("ai", 1)])
            importlib.import_module(
                "core.database.migrations.067_add_update_notices"
            ).up(conn.cursor())
        self.repo = SqliteUpdateNoticeRepository(self.db)
        self.users = SimpleNamespace(get_by_id=lambda uid: {
            "p": SimpleNamespace(is_ai=False), "ai": SimpleNamespace(is_ai=True),
            "new": SimpleNamespace(is_ai=False),
        }.get(uid))
        self.releases = [{"version": "1.0.0", "date": "2026-10-13", "changes": ["首版"]}]
        self.service = self.make_service()
        self.sent = []

    def make_service(self):
        self.log.write_text(json.dumps(self.releases), encoding="utf-8")
        return UpdateNoticeService(self.repo, self.users, self.log)

    def upgrade(self, version="1.0.1"):
        self.releases.append({"version": version, "date": "2026-10-14", "changes": ["新内容"]})
        self.service = self.make_service()

    async def send(self, text):
        await asyncio.sleep(0)
        self.sent.append(text)

    async def test_first_release_and_upgrade_survive_restart(self):
        self.assertTrue(await self.service.notify("p", self.send))
        self.assertIn("首版", self.sent[0])
        self.service = self.make_service()
        self.assertFalse(await self.service.notify("p", self.send))
        self.upgrade()
        self.service = self.make_service()
        self.assertTrue(await self.service.notify("p", self.send))
        self.assertNotIn("首版", self.sent[1])
        self.service = self.make_service()
        self.assertFalse(await self.service.notify("p", self.send))
        self.assertEqual(len(self.sent), 2)

    async def test_old_silent_baseline_is_reset_only_once(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("DELETE FROM update_notice_state WHERE key = 'first_notice_enabled'")
            conn.execute("UPDATE user_update_notice SET last_notified_version = '1.0.0'")
        self.service = self.make_service()
        self.assertTrue(await self.service.notify("p", self.send))
        self.service = self.make_service()
        self.assertFalse(await self.service.notify("p", self.send))
        self.assertEqual(len(self.sent), 1)

    async def test_concurrent_messages_only_send_once(self):
        self.upgrade()
        results = await asyncio.gather(*[
            self.service.notify("p", self.send) for _ in range(10)
        ])
        self.assertEqual(sum(results), 1)
        self.assertEqual(len(self.sent), 1)

    async def test_failure_retries_and_false_result_does_not_ack(self):
        self.upgrade()
        async def fail(text):
            raise OSError("offline")
        with self.assertRaises(OSError):
            await self.service.notify("p", fail)
        async def false(text):
            return False
        with self.assertRaises(RuntimeError):
            await self.service.notify("p", false)
        self.assertEqual(self.repo.get_version("p"), "0.0.0")
        self.assertTrue(await self.service.notify("p", self.send))

    async def test_skipped_versions_and_numeric_comparison(self):
        self.upgrade("1.0.9")
        self.upgrade("1.0.10")
        await self.service.notify("p", self.send)
        self.assertIn("1.0.9", self.sent[0])
        self.assertIn("1.0.10", self.sent[0])
        self.assertLess(parse_version("1.0.9"), parse_version("1.0.10"))

    async def test_downgrade_preserves_acknowledgement(self):
        self.upgrade()
        await self.service.notify("p", self.send)
        self.releases.pop()
        self.service = self.make_service()
        self.assertFalse(await self.service.notify("p", self.send))
        self.assertEqual(self.repo.get_version("p"), "1.0.1")

    async def test_nonplayers_ai_and_new_players(self):
        self.upgrade()
        self.assertFalse(await self.service.notify("missing", self.send))
        self.assertFalse(await self.service.notify("ai", self.send))
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("INSERT INTO users VALUES ('new', 0)")
        self.assertFalse(await self.service.notify("new", self.send))
        self.upgrade("1.0.2")
        self.assertTrue(await self.service.notify("new", self.send))

    async def test_partial_send_failure_is_not_acknowledged(self):
        self.upgrade()
        self.releases[-1]["changes"] = ["内容" * 2000]
        self.service = self.make_service()
        async def fail_second(text):
            if self.sent:
                raise OSError("offline")
            self.sent.append(text)
        with self.assertRaises(OSError):
            await self.service.notify("p", fail_second)
        self.assertEqual(self.repo.get_version("p"), "0.0.0")

    def test_invalid_logs_rejected(self):
        for version in ("1.0", "x", "1.0.0", "0.9.0"):
            self.releases = [self.releases[0], {
                "version": version, "date": "2026-10-14", "changes": ["内容"]
            }]
            with self.assertRaises(ValueError):
                self.make_service()

    def test_registration_and_admin_creation_initialize_current_version(self):
        tree = ast.parse((ROOT / "core/services/user_service.py").read_text(encoding="utf-8"))
        cls = next(node for node in tree.body if isinstance(node, ast.ClassDef))
        methods = [node for node in cls.body if isinstance(node, ast.FunctionDef)
                   and node.name in {"register", "create_user_for_admin"}]
        for method in methods:
            method.returns = None
            for arg in method.args.args:
                arg.annotation = None
        namespace = {"User": lambda **kw: SimpleNamespace(**kw), "get_now": lambda: None}
        exec(compile(ast.Module(body=methods, type_ignores=[]), "registration", "exec"), namespace)
        calls = []
        owner = SimpleNamespace(
            config={}, user_repo=SimpleNamespace(check_exists=lambda uid: False, add=lambda user: None),
            update_notice_service=SimpleNamespace(initialize_user=calls.append),
        )
        self.assertTrue(namespace["register"](owner, "new", "玩家")["success"])
        self.assertTrue(namespace["create_user_for_admin"](owner, {"user_id": "admin-new"})["success"])
        self.assertEqual(calls, ["new", "admin-new"])

    async def test_listener_mentions_real_sender_and_does_not_stop_event(self):
        # Exercise the real listener without importing unrelated plugin modules.
        tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8-sig"))
        plugin = next(node for node in tree.body if isinstance(node, ast.ClassDef)
                      and node.name == "FishingPlugin")
        listener = next(node for node in plugin.body if isinstance(node, ast.AsyncFunctionDef)
                        and node.name == "notify_internal_update")
        self.assertTrue(any("ALL" in ast.unparse(item) for item in listener.decorator_list))
        listener.decorator_list = []
        synchronized = []

        async def sync_qq_nickname(owner, event, sender_id):
            synchronized.append(sender_id)

        namespace = {
            "AstrMessageEvent": object,
            "Comp": SimpleNamespace(At=lambda **kw: ("at", kw["qq"]), Plain=lambda text: ("plain", text)),
            "logger": SimpleNamespace(warning=lambda text: None),
            "common_handlers": SimpleNamespace(sync_qq_nickname=sync_qq_nickname),
        }
        exec(compile(ast.Module(body=[listener], type_ignores=[]), "listener", "exec"), namespace)
        self.upgrade()
        messages = []
        async def send(chain):
            messages.append(chain)
        event = SimpleNamespace(
            get_sender_id=lambda: "p", get_self_id=lambda: "bot",
            get_group_id=lambda: "group", is_stopped=lambda: False,
            chain_result=lambda chain: chain, send=send,
            platform_meta=SimpleNamespace(platform_name="aiocqhttp"),
        )
        owner = SimpleNamespace(update_notice_service=self.service)
        await namespace["notify_internal_update"](owner, event)
        self.assertEqual(messages[0][0], ("at", "p"))
        self.assertEqual(synchronized, ["p"])
        event.get_group_id = lambda: "other-group"
        event.platform_meta.platform_name = "other"
        await namespace["notify_internal_update"](owner, event)
        self.assertEqual(len(messages), 1)
        self.assertEqual(synchronized, ["p"])
        self.upgrade("1.0.2")
        owner.update_notice_service = self.service
        event.get_group_id = lambda: ""
        await namespace["notify_internal_update"](owner, event)
        self.assertEqual(messages[-1][0][0], "plain")


if __name__ == "__main__":
    unittest.main()
