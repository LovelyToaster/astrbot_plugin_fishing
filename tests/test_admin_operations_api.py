import asyncio
import importlib
import io
import json
import logging
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch
from urllib.parse import urlencode

if "astrbot.api" not in sys.modules:
    astrbot = sys.modules.setdefault("astrbot", ModuleType("astrbot"))
    api = ModuleType("astrbot.api")
    api.logger = logging.getLogger(__name__)
    astrbot.api = sys.modules["astrbot.api"] = api

try:
    import requests
except ModuleNotFoundError:
    # 卖鱼用例仅使用本地库存和数据库。
    sys.modules["requests"] = ModuleType("requests")

from core.database.connections import close_thread_connections
from core.repositories.sqlite_festival_repo import SqliteFestivalRepository
from core.repositories.sqlite_gacha_repo import SqliteGachaRepository
from core.repositories.sqlite_inventory_repo import SqliteInventoryRepository
from core.repositories.sqlite_item_template_repo import SqliteItemTemplateRepository
from core.repositories.sqlite_log_repo import SqliteLogRepository
from core.repositories.sqlite_user_repo import SqliteUserRepository
from core.services.admin_operations_service import AdminOperationsService
from core.services.festival_event_service import FestivalEventService
from core.services.fishing_zone_service import FishingZoneService
from core.services.gacha_service import GachaService
from core.services.inventory_service import InventoryService
from core.services.item_template_service import ItemTemplateService
from core.utils import calculate_fish_unit_value, get_now
from manager.operations_api import load_operations_credentials
from manager.server import create_app
from scripts import fishing_admin


PREFIX = "/admin/api/v1"
TOKENS = {"operator": "a" * 36, "reader": "b" * 36, "other": "c" * 36, "editor": "d" * 36}


class AdminOperationsApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(close_thread_connections)
        self.db_path = str(Path(directory.name) / "fish.db")
        self.now = get_now().replace(microsecond=0)
        migrations = Path(__file__).resolve().parents[1] / "core/database/migrations"
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            for file in sorted(migrations.glob("[0-9][0-9][0-9]_*.py")):
                importlib.import_module("core.database.migrations." + file.stem).up(conn.cursor())
            conn.execute("INSERT INTO users (user_id, nickname, coins) VALUES ('player', '测试玩家', 100)")
            conn.execute("""
                INSERT INTO fish (fish_id, name, rarity, base_value, min_weight, max_weight)
                VALUES (1, '样本鱼', 4, 20, 1, 2)
            """)
            conn.execute("""
                INSERT INTO user_fish_inventory (user_id, fish_id, quality_level, unit_value, quantity)
                VALUES ('player', 1, 0, 22, 2)
            """)
            conn.execute("""
                INSERT INTO gacha_pools (gacha_pool_id, name, description, cost_coins, is_limited_time, open_until)
                VALUES (1, '测试卡池', '保留说明', 10, 1, '2099-01-01 00:00:00'), (2, '另一卡池', '', 15, 0, NULL)
            """)
            conn.execute("""
                INSERT INTO gacha_pool_items (gacha_pool_item_id, gacha_pool_id, item_type, item_id, quantity, weight)
                VALUES (1, 1, 'coins', 0, 2, 10), (2, 1, 'coins', 0, 2, 10), (3, 2, 'coins', 0, 3, 10)
            """)
        self.fish_repo = SqliteItemTemplateRepository(self.db_path)
        self.inventory = SqliteInventoryRepository(self.db_path)
        self.gacha_repo = SqliteGachaRepository(self.db_path)
        self.user_repo = SqliteUserRepository(self.db_path)
        self.templates = ItemTemplateService(self.fish_repo, self.gacha_repo)
        self.gacha = GachaService(
            self.gacha_repo, self.user_repo, self.inventory, self.fish_repo,
            SqliteLogRepository(self.db_path), None, pity_threshold=0,
        )
        self.zones = FishingZoneService(self.fish_repo, self.inventory, {})
        self.achievement = Mock()
        self.broadcast = Mock()
        self.festivals = FestivalEventService(
            SqliteFestivalRepository(self.db_path), self.fish_repo, self.zones, self.achievement,
            on_publication=self.broadcast,
        )
        self.service = AdminOperationsService(self.db_path, self.templates, self.gacha, self.festivals, self.zones)
        permissions = {
            "operator": ["read", "values:write", "events:write", "events:publish"],
            "reader": ["read"],
            "other": ["read", "values:write"],
            "editor": ["read", "events:write"],
        }
        credentials = load_operations_credentials(json.dumps({
            actor: {"token": token, "scopes": permissions[actor]} for actor, token in TOKENS.items()
        }))
        self.app = create_app("test-password", {
            "admin_operations_service": self.service,
            "admin_operations_credentials": credentials,
            "item_template_service": self.templates,
            "fishing_zone_service": self.zones,
            "festival_event_service": self.festivals,
        })
        self.client = self.app.test_client()

    async def request(self, path, *, method="GET", payload=None, actor="operator", status=200):
        headers = {"Authorization": "Bearer " + TOKENS[actor]} if actor else {}
        response = await self.client.open(PREFIX + path, method=method, headers=headers, json=payload)
        body = await response.get_json()
        self.assertEqual(response.status_code, status, body)
        return body

    async def preview(self, operation, fields, target_id=None, *, actor="operator", status=201):
        return await self.request(
            "/changes/preview", method="POST", actor=actor, status=status,
            payload={"operation": operation, "target_id": target_id, "fields": fields},
        )

    async def apply(self, change, *, actor="operator", status=200):
        return await self.request("/changes/" + change["change_id"] + "/apply", method="POST", status=status, actor=actor)

    def execute_sql(self, sql, parameters=()):
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            return conn.execute(sql, parameters).fetchall()

    async def test_read_access_and_write_permissions(self):
        disabled = create_app("test-password", {"admin_operations_service": self.service}).test_client()
        self.assertEqual((await disabled.get(PREFIX + "/health")).status_code, 404)
        self.assertEqual((await self.client.post("/admin/login", form={"secret_key": "test-password"})).status_code, 302)
        await self.request("/events", actor=None, status=401)
        health = await self.request("/health", actor="reader")
        self.assertEqual(health["scopes"], ["read"])
        found = await self.request("/fish?" + urlencode({"q": "样本", "limit": 1}))
        self.assertEqual(found["items"][0]["fish_id"], 1)
        self.assertTrue((await self.request("/zones"))["items"])
        price = {"currency": "coins", "amount": 30}
        await self.preview("gacha.update_price", price, 1, actor="reader", status=403)
        change = await self.preview("gacha.update_price", price, 1)
        await self.apply(change, actor="other", status=404)
        await self.request("/changes/" + change["change_id"], actor="other", status=404)

    async def test_price_conflict_with_web_edit_and_real_draw(self):
        change = await self.preview("gacha.update_price", {"currency": "coins", "amount": 30}, 1)
        self.assertEqual(change["before"]["cost_coins"], 10)
        await self.client.post("/admin/login", form={"secret_key": "test-password"})
        edited = await self.client.post("/admin/gacha/edit/1", form={
            "name": "网页修改", "description": "保留说明", "currency_type": "coins", "cost_amount": "15",
            "is_limited_time": "on", "open_until": "2099-01-01 00:00:00",
        })
        self.assertEqual(edited.status_code, 302)
        await self.apply(change, status=409)
        change = await self.preview("gacha.update_price", {"currency": "coins", "amount": 30}, 1)
        applied = await self.apply(change)
        self.assertEqual(applied, await self.apply(change))
        self.assertEqual(applied, await self.request("/changes/" + change["change_id"]))
        updated = await self.request("/gacha/pools/1")
        self.assertEqual((updated["name"], updated["cost_coins"], updated["is_limited_time"]), ("网页修改", 30, 1))
        html = await (await self.client.get("/admin/gacha")).get_data(as_text=True)
        self.assertIn("花费：金币 30", html)
        self.assertTrue(self.gacha.perform_draw("player", 1)["success"])
        self.assertEqual(self.user_repo.get_by_id("player").coins, 72)

    async def test_weights_rollback_expiry_and_revert(self):
        await self.preview("gacha.update_weights", {"weights": {"3": 5}}, 1, status=422)
        change = await self.preview("gacha.update_weights", {"weights": {"1": 30, "2": 10}}, 1)
        self.assertEqual(change["after"]["items"][0]["probability"], 0.75)
        self.execute_sql("""
            CREATE TRIGGER fail_receipt BEFORE UPDATE OF receipt ON admin_operation_changes
            BEGIN SELECT RAISE(ABORT, 'simulated rollback'); END
        """)
        await self.apply(change, status=500)
        self.assertEqual(self.gacha_repo.get_pool_items(1)[0].weight, 10)
        self.execute_sql("DROP TRIGGER fail_receipt")
        self.assertEqual((await self.apply(change))["runtime_refresh"], "completed")
        self.assertEqual((await self.request("/gacha/pools/1"))["base_odds"]["items"][0]["probability"], 0.75)
        reverse = await self.preview("gacha.update_weights", {"weights": {"1": 10}}, 1)
        self.execute_sql("UPDATE admin_operation_changes SET expires_at = 0 WHERE change_id = ?", (reverse["change_id"],))
        await self.apply(reverse, status=410)
        reverse = await self.preview("gacha.update_weights", {"weights": {"1": 10}}, 1)
        await self.apply(reverse)
        self.assertEqual(self.gacha_repo.get_pool_items(1)[0].weight, 10)

    async def test_fish_cache_and_concurrent_commit(self):
        self.assertEqual(self.fish_repo.get_fish_by_id(1).base_value, 20)
        self.fish_repo.get_all_fish()
        await self.preview("fish.update_value", {"base_value": True}, 1, status=422)
        change = await self.preview("fish.update_value", {"base_value": 45}, 1)
        first, second = await asyncio.gather(self.apply(change), self.apply(change))
        self.assertEqual(first["applied_at"], second["applied_at"])
        self.assertEqual(self.execute_sql("SELECT COUNT(*) FROM admin_operation_changes WHERE receipt IS NOT NULL"), [(1,)])
        self.assertEqual(calculate_fish_unit_value(self.fish_repo.get_fish_by_id(1).base_value), 45)
        self.assertEqual(self.inventory.get_fish_inventory("player")[0].unit_value, 22)
        selling = InventoryService(self.inventory, self.user_repo, self.fish_repo, None, None, {})
        self.assertTrue(selling.sell_all_fish("player")["success"])
        self.assertEqual(self.user_repo.get_by_id("player").coins, 144)
        reverse = await self.preview("fish.update_value", {"base_value": change["before"]["base_value"]}, 1)
        await self.apply(reverse)
        self.assertEqual(self.fish_repo.get_fish_by_id(1).base_value, 20)

    def event_fields(self):
        return {
            "name": "周末活动", "event_key": "weekend", "event_zone_id": 1,
            "start_time": (self.now + timedelta(hours=1)).isoformat(),
            "end_time": (self.now + timedelta(hours=3)).isoformat(),
            "global_drop_enabled": True, "global_drop_fish_ids": [1], "global_drop_zones": [1],
            "coins_multiplier": 1.5, "rarity_boost": 0.02,
        }

    async def test_event_draft_schedule_overlap_and_stop(self):
        self.festivals.create_event({
            "name": "同期", "event_key": "parallel",
            "start_time": self.now.isoformat(), "end_time": (self.now + timedelta(hours=2)).isoformat(),
            "coins_multiplier": 1.5,
        })
        self.broadcast.reset_mock()
        fields = self.event_fields()
        await self.preview("event.create_draft", dict(fields, event_zone_id=9999), status=422)
        await self.preview("event.create_draft", dict(fields, start_time="2099-01-01T00:00:00"), status=422)
        change = await self.preview("event.create_draft", fields, actor="editor")
        self.assertEqual(
            [row["coins_multiplier"] for row in change["impact_if_enabled"]["multiplier_windows"]], [2.25, 1.5],
        )
        draft = await self.apply(change, actor="editor")
        event_id = draft["target_id"]
        self.assertEqual((await self.apply(change, actor="editor"))["target_id"], event_id)
        when_active = self.now + timedelta(hours=1, minutes=30)
        self.assertFalse(self.festivals.is_zone_locked_by_inactive_event(1, self.now)[0])
        self.assertFalse(self.festivals.is_event_active(event_id, when_active))
        await self.preview("event.publish", {}, event_id, actor="editor", status=403)
        edit = await self.preview("event.update_draft", {"banner_text": "周末钓鱼"}, event_id)
        self.assertEqual((await self.apply(edit))["after"]["banner_text"], "周末钓鱼")
        release = await self.preview("event.publish", {}, event_id)
        self.broadcast.assert_not_called()
        self.achievement.reload_dynamic_achievements.side_effect = RuntimeError("刷新失败")
        self.assertEqual((await self.apply(release))["runtime_refresh"], "pending")
        self.assertEqual(self.broadcast.call_args.args[0].event_id, event_id)
        self.achievement.reload_dynamic_achievements.side_effect = None
        self.assertEqual((await self.apply(release))["status_at_apply"], "scheduled")
        self.assertEqual((await self.apply(release))["runtime_refresh"], "completed")
        event_info = await self.request(f"/events/{event_id}")
        self.assertEqual(event_info["status"], "scheduled")
        self.assertTrue(self.festivals.is_zone_locked_by_inactive_event(1, self.now)[0])
        self.assertEqual(self.festivals.get_active_multipliers(2, when_active)["coins_multiplier"], 2.25)
        self.assertEqual(self.festivals.get_zone_global_drop_injections(1, when_active), {1: 1.0})
        self.assertFalse(self.festivals.is_event_active(event_id, self.now + timedelta(hours=4)))
        stop = await self.preview("event.disable", {}, event_id)
        self.assertEqual((await self.apply(stop))["status_at_apply"], "disabled")
        self.assertFalse(self.festivals.is_event_active(event_id, when_active))
        self.assertGreaterEqual(self.achievement.reload_dynamic_achievements.call_count, 4)
        self.broadcast.assert_called_once()

    async def test_web_publication_is_shared_with_operations_api(self):
        await self.client.post("/admin/login", form={"secret_key": "test-password"})

        async def save(**fields):
            response = await self.client.post("/admin/events/save", json=dict(self.event_fields(), **fields))
            body = await response.get_json()
            self.assertEqual(response.status_code, 200, body)
            return body["event_id"]

        async def toggle(event_id, enabled):
            response = await self.client.post(
                f"/admin/events/toggle/{event_id}", json={"is_enabled": enabled},
            )
            self.assertEqual(response.status_code, 200, await response.get_json())

        def remember_committed(event):
            self.assertEqual(self.execute_sql(
                "SELECT publication_handled FROM festival_events WHERE id = ?", (event.event_id,),
            ), [(1,)])

        self.broadcast.side_effect = remember_committed
        created = await save()
        self.assertEqual(self.broadcast.call_args.args[0].event_id, created)
        await save(event_id=created)
        await toggle(created, False)
        await toggle(created, True)
        self.broadcast.assert_called_once()

        disabled = await save(event_key="disabled", is_enabled=False)
        self.broadcast.assert_called_once()
        await toggle(disabled, True)
        self.assertEqual(self.broadcast.call_args.args[0].event_id, disabled)

        await save(event_key="ended", end_time=(self.now - timedelta(hours=1)).isoformat())
        self.assertEqual(self.broadcast.call_count, 2)

        draft = await self.preview("event.create_draft", dict(self.event_fields(), event_key="web_draft"))
        draft_id = (await self.apply(draft))["target_id"]
        release = await self.preview("event.publish", {}, draft_id)
        self.assertEqual(self.broadcast.call_count, 2)
        await toggle(draft_id, True)
        self.assertEqual(self.broadcast.call_args.args[0].event_id, draft_id)
        await self.apply(release, status=409)
        released = await self.preview("event.publish", {}, draft_id)
        await self.apply(released)
        self.assertEqual(self.broadcast.call_count, 3)

    async def test_cli_runs_query_and_mutations_through_quart(self):
        loop = asyncio.get_running_loop()

        async def respond(request):
            response = await self.client.open(
                url_path(request.full_url), method=request.get_method(), data=request.data,
                headers=request.header_items(),
            )
            self.assertLess(response.status_code, 400, await response.get_data(as_text=True))
            return await response.get_data()

        def url_path(url):
            parts = fishing_admin.urlsplit(url)
            return parts.path + (f"?{parts.query}" if parts.query else "")

        def send(request, *, timeout):
            future = asyncio.run_coroutine_threadsafe(respond(request), loop)
            return io.BytesIO(future.result(timeout=timeout))

        def cli(*args):
            with patch.dict("os.environ", {"FISHING_ADMIN_API_TOKEN": TOKENS["operator"]}), patch("sys.stdout", io.StringIO()) as out:
                self.assertEqual(fishing_admin.main(["--url", "http://127.0.0.1:7777", *args]), 0)
                return json.loads(out.getvalue())

        with patch.object(fishing_admin, "build_opener", return_value=Mock(open=send)):
            pool = await asyncio.to_thread(cli, "get", "pools", "1")
            self.assertEqual(pool["cost_coins"], 10)
            path = Path(self.db_path).with_suffix(".json")
            path.write_text(json.dumps({
                "operation": "gacha.update_price", "target_id": 1, "fields": {"currency": "coins", "amount": 60},
            }), encoding="utf-8")
            proposed = await asyncio.to_thread(cli, "preview", str(path))
            await asyncio.to_thread(cli, "apply", proposed["change_id"])
            receipt = await asyncio.to_thread(cli, "change", proposed["change_id"])
            self.assertEqual(receipt["after"]["cost_coins"], 60)
            path.write_text(json.dumps({
                "operation": "event.create_draft", "fields": self.event_fields(),
            }), encoding="utf-8")
            proposed = await asyncio.to_thread(cli, "preview", str(path))
            draft = await asyncio.to_thread(cli, "apply", proposed["change_id"])
            path.write_text(json.dumps({
                "operation": "event.publish", "target_id": draft["target_id"], "fields": {},
            }), encoding="utf-8")
            proposed = await asyncio.to_thread(cli, "preview", str(path))
            published = await asyncio.to_thread(cli, "apply", proposed["change_id"])
            self.assertEqual(published["status_at_apply"], "scheduled")
