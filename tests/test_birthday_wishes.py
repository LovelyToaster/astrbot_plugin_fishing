import ast
import asyncio
import importlib
import json
import logging
import re
import sqlite3
import sys
import tempfile
import unittest
from collections import namedtuple
from contextlib import closing
from datetime import datetime
from functools import wraps
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, call, patch

if "astrbot.api" not in sys.modules:
    astrbot = sys.modules.setdefault("astrbot", ModuleType("astrbot"))
    api = ModuleType("astrbot.api")
    api.logger = logging.getLogger(__name__)
    astrbot.api = sys.modules["astrbot.api"] = api

from core.repositories.sqlite_birthday_repo import SqliteBirthdayRepository, birthday_date
from core.repositories.sqlite_user_repo import SqliteUserRepository
from core.scheduling import TaskScheduler
from core.services.birthday_service import (
    AT_ALL_UNVERIFIED, BirthdayService, birthday_group_route, blessing_text,
)
from core.services.operation_limit_service import OperationLimitService
from core.services.group_at_all import probe_group_at_all
from manager.server import create_app


At = namedtuple("At", "qq")
AtAll = namedtuple("AtAll", ())
Plain = namedtuple("Plain", "text")


def plugin_senders():
    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8"))
    plugin = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "FishingPlugin")
    methods = [node for node in plugin.body if isinstance(node, ast.AsyncFunctionDef)
               and node.name in ("_send_birthday_batch", "_retry_birthday_wishes",
                                 "_trigger_birthday_from_game_command", "_probe_birthday_at_all",
                                 "state", "sign_in")]
    wrapper = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                   and node.name == "_hextech_prompt_after_command")
    constants = [node for node in tree.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name)
                         and target.id in ("_HEXTECH_ADMIN_COMMANDS", "_ACHIEVEMENT_COMMANDS")
                         for target in node.targets)]
    for method in methods:
        method.decorator_list = [item for item in method.decorator_list
                                 if isinstance(item, ast.Name) and item.id == wrapper.name]
    namespace = {
        "MessageChain": lambda: SimpleNamespace(chain=[]),
        "Comp": SimpleNamespace(At=At, AtAll=AtAll, Plain=Plain),
        "blessing_text": blessing_text,
        "birthday_group_route": birthday_group_route,
        "probe_group_at_all": probe_group_at_all,
        "wraps": wraps,
        "AstrMessageEvent": object,
    }
    exec(compile(ast.Module(body=[*constants, wrapper, *methods], type_ignores=[]), "main.py", "exec"), namespace)
    return namespace


class BirthdayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name) / "fish.db")
        self.migrate = importlib.import_module("core.database.migrations.082_add_birthday_wishes").up
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.executescript("""
                CREATE TABLE users (user_id TEXT PRIMARY KEY, nickname TEXT, coins INTEGER,
                    premium_currency INTEGER, max_coins INTEGER, is_ai INTEGER, is_system INTEGER);
                INSERT INTO users VALUES ('u1', '锦鲤', 100, 7, 120, 0, 0),
                    ('u2', '海豚', 200, 8, 100000, 0, 0), ('ai', '助手', 0, 0, 0, 1, 0),
                    ('SYSTEM', '系统', 0, 0, 0, 0, 1);
            """)
            self.migrate(conn.cursor())
            importlib.import_module(
                "core.database.migrations.083_trigger_birthdays_from_game_commands"
            ).up(conn.cursor())
            importlib.import_module("core.database.migrations.084_add_birthday_at_all_delivery").up(conn.cursor())
        self.repository = SqliteBirthdayRepository(self.path, SqliteUserRepository(self.path))
        self.now = datetime(2026, 12, 7, 8, 59)
        self.service = BirthdayService(self.repository, lambda: self.now)
        self.sender = AsyncMock(return_value=True)
        self.form = {
            "user_id": "u1", "month": "12", "day": "7", "greeting": "", "enabled": "1",
        }
        self.origin = "bot-qq:GroupMessage:12345"

    def balance(self, player="u1"):
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute(
                "SELECT coins, premium_currency, max_coins FROM users WHERE user_id = ?", (player,),
            ).fetchone()

    def history(self):
        return self.repository.history(2026, 1, 30)[0]

    async def deliver(self, sender=None, service=None):
        service = service or self.service
        await service.retry_ready(asyncio.to_thread, sender or self.sender, lambda: False)

    async def stage(self, user_id="u1", origin=None, service=None):
        service = service or self.service
        return await service.stage_game_command(asyncio.to_thread, user_id, origin or self.origin)

    async def admin_client(self):
        app = create_app("test-secret", {"birthday_service": self.service})
        client = app.test_client()
        self.assertEqual((await client.get("/admin/birthdays")).status_code, 302)
        await client.post("/admin/login", form={"secret_key": "test-secret"})
        html = await self.body(await client.get("/admin/birthdays"))
        token = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        return client, token

    async def body(self, response, status=200):
        self.assertEqual(response.status_code, status)
        return await response.get_data(as_text=True)

    async def test_web_registration_to_first_qq_game_command(self):
        client, token = await self.admin_client()
        response = await client.post("/admin/birthdays", form={
            **self.form, "action": "save", "csrf_token": token,
        })
        self.assertEqual(response.status_code, 302)
        html = await self.body(await client.get("/admin/birthdays"))
        self.assertIn("2026-12-07", html)
        self.assertIn("/签到、/状态", html)
        self.assertIn("birthday-date-picker.js", html)
        self.assertNotIn("保存统一奖励", html)
        for removed in ("platform", "group_id", "qq_id", "send_time"):
            self.assertNotIn(f'name="{removed}"', html)
        self.service.save_profile({**self.form, "user_id": "u2"})

        sent = asyncio.Event()
        messages = []

        async def accept(origin, chain):
            messages.append((origin, chain))
            sent.set()
            return True

        async def reply(owner, event):
            yield "正常游戏回复"

        methods = plugin_senders()
        methods["common_handlers"] = SimpleNamespace(state=reply, sign_in=reply)
        scheduler = TaskScheduler()
        owner = SimpleNamespace(
            _scheduler=scheduler, birthday_service=self.service, _terminating=False,
            _birthday_pending_senders=set(),
            operation_limit_service=OperationLimitService({
                "user_interval_seconds": 0, "user_max_inflight": 0, "global_max_inflight": 0,
            }),
            _get_effective_user_id=lambda event: "u2",
            _schedule_achievement_check=lambda user_id: None,
            context=SimpleNamespace(send_message=accept),
            _send_birthday_batch=lambda batch: methods["_send_birthday_batch"](owner, batch),
            _trigger_birthday_from_game_command=lambda event: methods["_trigger_birthday_from_game_command"](owner, event),
        )
        scheduler.register_interval("birthday_retry", 20, lambda: methods["_retry_birthday_wishes"](owner))
        scheduler.start()
        event = SimpleNamespace(
            is_stopped=lambda: False, get_group_id=lambda: "12345",
            get_platform_name=lambda: "aiocqhttp",
            get_sender_id=lambda: "u1", get_self_id=lambda: "robot",
            unified_msg_origin="bot-qq:GroupMessage:u1_12345",
        )

        async def run_command(name, event):
            self.assertEqual([result async for result in methods[name](owner, event)], ["正常游戏回复"])

        @methods["_hextech_prompt_after_command"]
        async def modify_coins(owner, event):
            yield "正常游戏回复"

        try:
            await methods["_retry_birthday_wishes"](owner)
            self.assertEqual(self.history(), [])
            self.assertEqual([result async for result in modify_coins(owner, event)], ["正常游戏回复"])
            for change in (
                {"get_group_id": lambda: ""},
                {"get_platform_name": lambda: "qqofficial"},
                {"get_self_id": lambda: "u1"},
                {"is_stopped": lambda: True},
            ):
                await run_command("state", SimpleNamespace(**{**vars(event), **change}))
            self.assertEqual(self.history(), [])
            other_group = SimpleNamespace(**{
                **vars(event), "unified_msg_origin": "another-qq:GroupMessage:56789",
            })
            await asyncio.gather(run_command("state", event), run_command("sign_in", other_group))
            await asyncio.wait_for(sent.wait(), 5)
            await run_command("sign_in", other_group)
        finally:
            owner._terminating = True
            self.assertEqual(await scheduler.stop(), ())
        self.assertEqual(len(messages), 1)
        origin, chain = messages[0]
        self.assertEqual(origin, "bot-qq:GroupMessage:u1_12345")
        self.assertEqual([segment.qq for segment in chain.chain if isinstance(segment, At)], ["u1"])
        self.assertIsInstance(chain.chain[0], AtAll)
        text = "".join(part.text for part in chain.chain if isinstance(part, Plain))
        self.assertIn(
            "🎁 为你送上生日礼物：50,000 金币和 30 高级货币，已自动发放到你的钓鱼账号。",
            text,
        )
        self.assertIn("愿你新的一岁好运连连，开心常在，每次抛竿都有惊喜！", text)
        self.assertEqual(self.balance(), (50100, 37, 50100))
        self.assertEqual(self.balance("u2"), (200, 8, 100000))
        html = await self.body(await client.get("/admin/birthdays"))
        self.assertIn("12345 群", html)
        self.assertIn("已提交", html)
        self.assertIn("已入账 50,000 金币、30 高级货币", html)
        self.assertEqual(len({row["id"] for row in self.history()}), 1)

    async def test_admin_validation_preview_edit_and_toggle(self):
        client, token = await self.admin_client()

        async def post(action, status, **fields):
            response = await client.post("/admin/birthdays", form={
                "csrf_token": token, "action": action, **fields,
            })
            return await self.body(response, status)

        await post("rewards", 403, csrf_token="invalid", coins="10", premium="2")
        async with client.session_transaction() as session:
            session["is_admin"] = False
        await post("rewards", 302, coins="10", premium="2")
        self.assertEqual(self.repository.get_settings(), {"coins": 50000, "premium": 30})
        async with client.session_transaction() as session:
            session["is_admin"] = True
        await post("rewards", 400, coins="10", premium="2")
        self.assertEqual(self.repository.get_settings(), {"coins": 50000, "premium": 30})
        self.assertIn("生日月日无效", await post("save", 400, **{**self.form, "month": "4", "day": "31"}))
        for user_id in ("ai", "SYSTEM", "missing"):
            self.assertIn("真人钓鱼玩家", await post("save", 400, **{**self.form, "user_id": user_id}))
        preview = await post("preview", 200, **{**self.form, "greeting": "<script>示例</script>"})
        self.assertIn("&lt;script&gt;示例&lt;/script&gt;", preview)
        self.assertEqual(self.repository.list_profiles(), [])
        self.assertEqual(self.balance(), (100, 7, 120))
        self.assertIn("锦鲤", await self.body(await client.get("/admin/birthdays?q=u1")))
        await post("save", 302, **self.form)
        self.assertIn("已有生日登记", await post("save", 400, **self.form))
        editing = await self.body(await client.get("/admin/birthdays?edit=u1"))
        self.assertIn('value="12" selected>12 月', editing)
        self.assertIn('value="7" selected>7 日', editing)
        await post("save", 302, **{**self.form, "editing": "1", "day": "8"})
        self.assertEqual(self.repository.list_profiles()[0]["day"], 8)
        await post("toggle", 302, user_id="u1", enabled="0")
        self.assertFalse(self.repository.list_profiles()[0]["enabled"])
        self.now = self.now.replace(day=8)
        self.assertIsNone(await self.stage())

    async def test_cross_group_concurrency_and_reward_edit_during_retry(self):
        self.service.save_profile(self.form)
        self.service.save_profile({**self.form, "user_id": "u2"})
        self.now = self.now.replace(hour=9, minute=1)
        restart_repo = SqliteBirthdayRepository(self.path, SqliteUserRepository(self.path))
        restart = BirthdayService(restart_repo, lambda: self.now)
        claims = await asyncio.gather(
            self.stage(), self.stage(origin="bot-qq:GroupMessage:23456", service=restart),
        )
        self.assertEqual(sum(claim is not None for claim in claims), 1)
        self.sender.return_value = False
        await asyncio.gather(self.deliver(), self.deliver(service=restart))
        self.assertEqual(self.sender.await_count, 1)
        self.assertEqual(self.balance(), (50100, 37, 50100))
        self.assertEqual({row["reward_status"] for row in self.history()}, {"awarded"})
        self.service.configure_rewards({"birthday_rewards": {"coins": 80, "premium": 5}})
        with closing(sqlite3.connect(self.path)) as conn, conn:
            self.migrate(conn.cursor())
        self.assertEqual(self.repository.get_settings(), {"coins": 80, "premium": 5})
        self.sender.return_value = True
        self.now = self.now.replace(minute=31)
        self.assertIsNone(await self.stage(service=restart))
        await self.stage("u2", service=restart)
        await self.deliver(service=restart)
        self.assertEqual(self.sender.await_count, 3)
        self.assertEqual(self.balance(), (50100, 37, 50100))
        self.assertEqual(self.balance("u2"), (280, 13, 100000))
        self.assertEqual({row["awarded_coins"] for row in self.history() if row["awarded_coins"]}, {80, 50000})

    def test_plugin_settings_import_legacy_rewards_once_and_allow_reset(self):
        class Config(dict):
            saved = 0

            def save_config(self):
                self.saved += 1

        schema = json.loads((Path(__file__).parents[1] / "_conf_schema.json").read_text(encoding="utf-8"))
        defaults = {key: item["default"] for key, item in schema["birthday_rewards"]["items"].items()}
        self.assertEqual(defaults, {"coins": 50000, "premium": 30, "legacy_imported": False})
        self.repository.set_rewards(coins=62000, premium=35)
        config = Config(birthday_rewards=defaults.copy())
        self.service.configure_rewards(config)
        self.assertEqual(config["birthday_rewards"], {"coins": 62000, "premium": 35, "legacy_imported": True})
        self.assertEqual(config.saved, 1)
        config["birthday_rewards"].update(coins=0, premium=0)
        self.service.configure_rewards(config)
        self.assertEqual(self.repository.get_settings(), {"coins": 62000, "premium": 35})
        config["birthday_rewards"].update(coins=50000, premium=30)
        self.service.configure_rewards(config)
        self.assertEqual(self.repository.get_settings(), {"coins": 50000, "premium": 30})
        self.assertEqual(config.saved, 1)

    async def test_timeout_and_interrupted_send_require_manual_resolution(self):
        self.service.save_profile(self.form)
        self.now = self.now.replace(hour=9, minute=1)
        await self.stage()
        self.sender.side_effect = asyncio.TimeoutError
        await self.deliver()
        row = self.history()[0]
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(self.balance(), (50100, 37, 50100))
        self.now = self.now.replace(minute=2)
        await self.deliver()
        self.assertEqual(self.sender.await_count, 1)
        client, token = await self.admin_client()
        fields = {
            "csrf_token": token, "action": "resolve", "batch_id": str(row["id"]),
            "attempt": str(row["attempts"]), "resolution": "retry",
        }
        self.assertEqual((await client.post("/admin/birthdays", form=fields)).status_code, 302)
        self.assertEqual((await client.post("/admin/birthdays", form=fields)).status_code, 400)
        claimed = self.service._claim(row["id"])
        self.assertEqual(claimed["attempts"], 2)
        self.now = self.now.replace(minute=3)
        self.sender.side_effect = None
        await self.deliver()
        self.assertEqual(self.sender.await_count, 1)
        html = await self.body(await client.get("/admin/birthdays"))
        self.assertIn("发送结果待核对", html)
        fields.update(attempt="2", resolution="confirm")
        self.assertEqual((await client.post("/admin/birthdays", form=fields)).status_code, 302)
        self.assertEqual(self.history()[0]["status"], "confirmed")
        self.assertEqual(self.balance(), (50100, 37, 50100))

    async def test_failed_balance_update_rolls_back_only_affected_recipient(self):
        self.service.save_profile(self.form)
        self.service.save_profile({**self.form, "user_id": "u2"})
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("""
                CREATE TRIGGER reject_reward BEFORE UPDATE ON users WHEN old.user_id = 'u1'
                BEGIN SELECT RAISE(ABORT, 'test reward rollback'); END
            """)
        self.now = self.now.replace(hour=9, minute=1)
        await self.stage()
        await self.stage("u2")
        await self.deliver()
        self.assertEqual(self.balance(), (100, 7, 120))
        self.assertEqual(self.balance("u2"), (50200, 38, 100000))
        recipients = self.sender.await_args.args[0]["recipients"]
        self.assertEqual([row["user_id"] for row in recipients], ["u2"])
        failed = next(row for row in self.history() if row["user_id"] == "u1")
        self.assertEqual(failed["reward_status"], "failed")
        self.assertIsNone(failed["awarded_coins"])

    async def test_reject_adapter_records_error_without_blind_retry(self):
        class OneBotRejected(Exception):
            result = {"retcode": 1200}

        self.service.save_profile(self.form)
        self.now = self.now.replace(hour=9, minute=0)
        await self.stage()
        self.sender.side_effect = OneBotRejected
        with patch("core.services.birthday_service.OneBotActionFailed", OneBotRejected):
            await self.deliver()
            self.now = self.now.replace(minute=10)
            await self.deliver()
        self.assertEqual(self.sender.await_count, 1)
        self.assertEqual(self.history()[0]["status"], "unknown")
        self.assertIn("未确认实际送达", self.history()[0]["error"])

    async def test_overdue_and_cross_midnight_do_not_send(self):
        self.service.save_profile(self.form)
        self.now = self.now.replace(hour=11, minute=0)
        await self.deliver()
        self.sender.assert_not_awaited()
        self.now = self.now.replace(hour=23, minute=59)
        self.assertIsNotNone(await self.stage())
        self.now = self.now.replace(day=8, hour=0, minute=0)
        self.assertIsNone(await self.stage())
        await self.deliver()
        self.sender.assert_not_awaited()
        self.assertEqual(self.balance(), (100, 7, 120))
        self.assertEqual(self.balance("u2"), (200, 8, 100000))

    async def test_leap_day_and_registration_on_the_birthday(self):
        leap = {"month": 2, "day": 29}
        self.assertEqual(birthday_date(leap, 2026).isoformat(), "2026-02-28")
        self.assertEqual(birthday_date(leap, 2028).isoformat(), "2028-02-29")
        self.now = datetime(2026, 2, 27, 23, 59)
        self.service.save_profile({**self.form, "month": "2", "day": "29"})
        self.assertIsNone(await self.stage())
        self.now = datetime(2026, 2, 28, 22)
        await self.stage()
        await self.deliver()
        self.assertEqual(self.balance(), (50100, 37, 50100))
        self.assertEqual(self.balance("u2"), (200, 8, 100000))
        self.assertEqual(len(self.history()), 1)

    async def test_at_all_uses_origin_instance_and_sends_both_mentions_once(self):
        methods = plugin_senders()
        calls = AsyncMock(return_value={
            "can_at_all": True, "remain_at_all_count_for_uin": 1, "remain_at_all_count_for_group": 2,
        })
        platform = SimpleNamespace(meta=lambda: SimpleNamespace(name="aiocqhttp"),
                                   bot=SimpleNamespace(call_action=calls))
        selected = []

        def lookup(platform_id):
            selected.append(platform_id)
            return platform

        sent = AsyncMock(return_value=True)
        owner = SimpleNamespace(context=SimpleNamespace(get_platform_inst=lookup, send_message=sent))
        service = BirthdayService(
            self.repository, lambda: self.now,
            probe_at_all=lambda origin: methods["_probe_birthday_at_all"](owner, origin),
        )
        self.service.save_profile(self.form)
        self.service.save_profile({**self.form, "user_id": "u2"})
        origin = "second-bot:GroupMessage:u1_12345"
        self.assertIsNone(await self.stage(origin="second-bot:FriendMessage:12345", service=service))
        await self.stage(origin=origin, service=service)
        await self.stage("u2", origin="other-bot:GroupMessage:99999", service=service)
        await self.deliver(sender=lambda batch: methods["_send_birthday_batch"](owner, batch), service=service)
        self.assertEqual(selected, ["second-bot", "other-bot"])
        self.assertEqual(calls.await_args_list, [
            call("get_group_at_all_remain", group_id=12345),
            call("get_group_at_all_remain", group_id=99999),
        ])
        self.assertEqual(sent.await_count, 2)
        actual = {item.args[0]: item.args[1].chain for item in sent.await_args_list}
        self.assertEqual([part for part in actual[origin] if isinstance(part, (At, AtAll))], [AtAll(), At("u1")])
        self.assertEqual([part for part in actual["other-bot:GroupMessage:99999"]
                          if isinstance(part, (At, AtAll))], [AtAll(), At("u2")])
        client, _ = await self.admin_client()
        self.assertIn("发送方案包含 @全体成员", await self.body(await client.get("/admin/birthdays")))

    async def test_at_all_quota_probe_applies_only_known_zero_and_explicit_denial(self):
        methods = plugin_senders()
        reply = AsyncMock()
        platform = SimpleNamespace(meta=lambda: SimpleNamespace(name="aiocqhttp"),
                                   bot=SimpleNamespace(call_action=reply))
        owner = SimpleNamespace(context=SimpleNamespace(get_platform_inst=lambda platform_id: platform))
        probe = methods["_probe_birthday_at_all"]
        reply.return_value = {"can_at_all": False}
        self.assertEqual((await probe(owner, self.origin))[0], False)
        reply.return_value = {"can_at_all": True}
        self.assertEqual(await probe(owner, self.origin), (True, AT_ALL_UNVERIFIED))
        zero = {"can_at_all": True, "remain_at_all_count_for_uin": 0, "remain_at_all_count_for_group": 2}
        for backend, expected in [("NapCat.Onebot", False), ("go-cqhttp", False), ("other", True)]:
            with self.subTest(backend=backend):
                reply.reset_mock()
                reply.side_effect = [zero, {"app_name": backend}]
                self.assertEqual((await probe(owner, self.origin))[0], expected)
                self.assertEqual(reply.await_args_list, [
                    call("get_group_at_all_remain", group_id=12345), call("get_version_info"),
                ])

    async def test_at_all_rejection_persists_downgrade_across_restart(self):
        class Rejected(Exception):
            result = {"status": "failed", "retcode": 1200, "data": None, "message": "@全体成员剩余次数不足"}

        probe = AsyncMock(return_value=(True, ""))
        service = BirthdayService(self.repository, lambda: self.now, probe_at_all=probe)
        self.service.save_profile(self.form)
        await self.stage(service=service)
        with patch("core.services.birthday_service.OneBotActionFailed", Rejected):
            self.sender.side_effect = Rejected
            await self.deliver(service=service)
        history = self.history()[0]
        self.assertEqual((history["status"], history["at_all_requested"], history["at_all_used"]), ("ready", 1, 0))
        probe.assert_awaited_once()
        self.assertTrue(self.sender.await_args.args[0]["at_all_used"])
        restarted = BirthdayService(self.repository, lambda: self.now, probe_at_all=probe)
        self.sender.side_effect = None
        await self.deliver(service=restarted)
        self.assertEqual(self.sender.await_count, 2)
        self.assertFalse(self.sender.await_args.args[0]["at_all_used"])
        self.assertEqual(self.history()[0]["status"], "submitted")
        probe.assert_awaited_once()
        self.assertEqual(self.balance(), (50100, 37, 50100))
        self.assertIsNone(await self.stage(origin="other:GroupMessage:12345", service=restarted))

    async def test_at_all_denied_before_send_only_submits_the_birthday_mention(self):
        probe = AsyncMock(return_value=(False, "协议端报告全体提及不可用"))
        self.service.probe_at_all = probe
        self.service.save_profile(self.form)
        await self.stage()
        await self.deliver()
        self.sender.assert_awaited_once()
        self.assertFalse(self.sender.await_args.args[0]["at_all_used"])
        self.assertEqual(self.history()[0]["status"], "submitted")
        client, _ = await self.admin_client()
        self.assertIn("已降级为仅 @寿星", await self.body(await client.get("/admin/birthdays")))

    async def test_at_all_probe_timeout_and_ambiguous_send_never_resend(self):
        class TimedOut(Exception):
            result = {
                "status": "failed", "retcode": 1200, "data": None,
                "message": "发送超时", "wording": "@全体成员剩余次数不足",
            }

        probe = AsyncMock(side_effect=asyncio.TimeoutError)
        service = BirthdayService(self.repository, lambda: self.now, probe_at_all=probe)
        self.service.save_profile(self.form)
        await self.stage(service=service)
        with patch("core.services.birthday_service.OneBotActionFailed", TimedOut):
            self.sender.side_effect = TimedOut
            await self.deliver(service=service)
            await self.deliver(service=service)
        self.sender.assert_awaited_once()
        row = self.history()[0]
        self.assertEqual((row["status"], row["at_all_used"], row["at_all_note"]), ("unknown", 1, AT_ALL_UNVERIFIED))
        self.assertEqual(self.balance(), (50100, 37, 50100))
