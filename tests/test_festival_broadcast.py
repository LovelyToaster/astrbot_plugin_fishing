import ast
import asyncio
import logging
import sys
import unittest
from datetime import timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

if "astrbot.api" not in sys.modules:
    astrbot = sys.modules.setdefault("astrbot", ModuleType("astrbot"))
    api = ModuleType("astrbot.api")
    api.logger = logging.getLogger(__name__)
    astrbot.api = sys.modules["astrbot.api"] = api

from core.domain.models import FestivalEvent
from core.services.festival_broadcast import parse_broadcast_groups, send_festival_broadcast
from core.utils import get_naive_now


class FestivalBroadcastTests(unittest.IsolatedAsyncioTestCase):
    async def test_plugin_routing_and_real_mention_segment(self):
        source = (Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8")
        plugin = next(node for node in ast.parse(source).body
                      if isinstance(node, ast.ClassDef) and node.name == "FishingPlugin")

        class AtAll:
            pass

        namespace = {
            "parse_broadcast_groups": parse_broadcast_groups,
            "send_festival_broadcast": send_festival_broadcast,
            "MessageChain": lambda: SimpleNamespace(chain=[]),
            "Comp": SimpleNamespace(AtAll=AtAll, Plain=str),
        }
        names = {"_schedule_festival_broadcast", "_broadcast_festival", "_send_festival_announcement"}
        methods = [node for node in plugin.body if getattr(node, "name", None) in names]
        exec(compile(ast.Module(body=methods, type_ignores=[]), "main.py", "exec"), namespace)

        probe = AsyncMock(side_effect=[
            {"can_at_all": True, "remain_at_all_count_for_group": 1, "remain_at_all_count_for_uin": 2},
            {"can_at_all": False},
        ])
        platform = SimpleNamespace(
            meta=lambda: SimpleNamespace(name="aiocqhttp"), bot=SimpleNamespace(call_action=probe),
        )
        lookup = Mock(return_value=platform)
        sent = AsyncMock(return_value=True)
        loop = Mock()
        submit = Mock()
        owner = SimpleNamespace(
            config={}, context=SimpleNamespace(get_platform_inst=lookup, send_message=sent),
            _terminating=False, _main_loop=loop, _scheduler=SimpleNamespace(submit_coalesced=submit),
        )
        for name in names:
            setattr(owner, name, namespace[name].__get__(owner))

        now = get_naive_now()
        event = FestivalEvent(7, "周末钓鱼", start_time=now + timedelta(hours=1),
                              end_time=now + timedelta(days=1), banner_text="限定鱼开放")
        owner._schedule_festival_broadcast(event)
        loop.call_soon_threadsafe.assert_not_called()
        owner.config["festival_broadcast"] = {
            "platform_id": "qq-second", "group_ids": [" 12345 ", "99999", "12345", "", "-1"],
        }
        owner._schedule_festival_broadcast(event)
        action, key, callback, *args = loop.call_soon_threadsafe.call_args.args
        self.assertIs(action, submit)
        self.assertEqual(key, ("festival_broadcast", 7))
        await callback(*args)

        lookup.assert_called_once_with("qq-second")
        self.assertEqual([call.kwargs["group_id"] for call in probe.await_args_list], [12345, 99999])
        first, second = sent.await_args_list
        self.assertEqual([first.args[0], second.args[0]], [
            "qq-second:GroupMessage:12345", "qq-second:GroupMessage:99999",
        ])
        self.assertIsInstance(first.args[1].chain[0], AtAll)
        plain, = second.args[1].chain
        self.assertIn("周末钓鱼」已发布", plain)
        self.assertIn(f"{event.start_time:%Y-%m-%d %H:%M}", plain)
        self.assertIn("限定鱼开放", plain)

    async def test_only_explicit_rejection_retries_without_mention(self):
        class Rejected(Exception):
            def __init__(self, message):
                self.result = {"status": "failed", "retcode": 1200, "data": None, "message": message}

        platform = SimpleNamespace(
            meta=lambda: SimpleNamespace(name="aiocqhttp"),
            bot=SimpleNamespace(call_action=AsyncMock(return_value={})),
        )
        napcat_prefix = ("EventChecker Failed: NTEvent serviceAndMethod:NodeIKernelMsgService/sendMsg "
                         "ListenerName:NodeIKernelMsgListener/onMsgInfoListUpdate EventRet:\n")
        napcat_denial = napcat_prefix + '{"result": 121, "errMsg": "你暂无@全体成员权限\\u0000"}'
        napcat_unknown = napcat_prefix + '{"result": -1, "errMsg": "消息发送失败"}'
        send = AsyncMock(side_effect=[
            asyncio.TimeoutError(), Rejected("无权限@全体成员"), True,
            Rejected(napcat_denial), True, Rejected(napcat_unknown), True,
        ])
        with patch("core.services.festival_broadcast.OneBotActionFailed", Rejected):
            await send_festival_broadcast(FestivalEvent(1, "测试活动"), "qq", ("11", "22", "33", "44", "55"), platform, send)
        self.assertEqual([(call.args[0], call.args[2]) for call in send.await_args_list], [
            ("qq:GroupMessage:11", True),
            ("qq:GroupMessage:22", True),
            ("qq:GroupMessage:22", False),
            ("qq:GroupMessage:33", True),
            ("qq:GroupMessage:33", False),
            ("qq:GroupMessage:44", True),
            ("qq:GroupMessage:55", True),
        ])
