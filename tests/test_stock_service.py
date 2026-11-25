"""通过真实 SQLite 迁移验证股票服务的完整资金链。"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import importlib
import logging
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest

try:
    from astrbot.api import logger
except ImportError:
    astrbot = sys.modules.setdefault("astrbot", types.ModuleType("astrbot"))
    api = sys.modules.setdefault("astrbot.api", types.ModuleType("astrbot.api"))
    api.logger = logging.getLogger("test_stock_service")
    astrbot.api = api

from core.database.connection_manager import DatabaseConnectionManager
from core.repositories.sqlite_log_repo import SqliteLogRepository
from core.repositories.sqlite_notification_repo import SqliteNotificationRepository
from core.repositories.sqlite_user_repo import SqliteUserRepository
from core.services.stock.service import StockError, StockService
from core.services.stock.rankings import get_rankings
from core.repositories.sqlite_achievement_repo import SqliteAchievementRepository
from core.services.achievement_service import AchievementService


class StockServiceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = str(Path(directory.name) / "fish.db")
        self.directory = directory.name
        migrations = Path(__file__).resolve().parents[1] / "core/database/migrations"
        with closing(sqlite3.connect(path)) as conn, conn:
            for file in sorted(migrations.glob("[0-9][0-9][0-9]_*.py")):
                importlib.import_module("core.database.migrations." + file.stem).up(conn.cursor())
            conn.execute("INSERT INTO users(user_id,nickname,coins,max_coins) VALUES('u','玩家',1000000,1000000)")
        self.db = DatabaseConnectionManager(path)
        self.addCleanup(self.db.close_connection)
        self.now = datetime(2026,11,22,11,0,tzinfo=timezone.utc)
        self.notifications = SqliteNotificationRepository(path)
        self.addCleanup(lambda: self.notifications._local.connection.close()
                        if hasattr(self.notifications._local,"connection") else None)
        self.service = StockService(self.db,SqliteUserRepository(path),SqliteLogRepository(path),
                                    account_fee=100,clock=lambda: self.now)

    def tick(self):
        self.service.run_window(self.service.due(self.now),lambda: False)

    def submit(self, action, symbol=None, qty=None, price=None):
        preview = self.service.preview("u","u","private",[action,symbol,qty,price])
        result = self.service.confirm("u","u","private",preview["code"])
        self.assertEqual(result,self.service.confirm("u","u","private",preview["code"]))
        return result

    def fetch(self, sql):
        with self.db.get_connection() as conn:
            return conn.execute(sql).fetchone()[0]

    def test_confirm_market_trade_and_expiry_boundary(self):
        self.tick()
        preview = self.service.preview("u","u","private",["open",None,None,None])
        with self.assertRaisesRegex(StockError,"无效"):
            self.service.confirm("u","u","other",preview["code"])
        self.now += timedelta(seconds=60)
        with self.assertRaisesRegex(StockError,"过期"):
            self.service.confirm("u","u","private",preview["code"])
        self.submit("open")
        self.submit("buy","FISH",1)
        self.assertEqual(self.fetch("SELECT quantity FROM stock_positions"),1)
        self.now += timedelta(hours=24)
        self.tick()
        self.submit("sell","FISH",1)
        self.assertEqual(self.fetch("SELECT quantity FROM stock_positions"),0)
        self.assertEqual(self.fetch("SELECT COUNT(*) FROM stock_trades"),2)

    def test_limit_order_fills_once_and_refunds_unfilled_order(self):
        self.tick()
        self.submit("open")
        self.submit("bid","FISH",1,25_000)
        before = self.fetch("SELECT coins FROM users")
        self.tick()
        self.assertEqual(self.fetch("SELECT status FROM stock_orders"),"open")
        self.now += timedelta(hours=1)
        self.tick()
        self.tick()
        self.assertEqual(self.fetch("SELECT status FROM stock_orders"),"filled")
        self.assertGreater(self.fetch("SELECT coins FROM users"),before)
        self.assertEqual(len(self.notifications.get_all_notifications("u")),1)
        self.submit("bid","BANK",1,1)
        self.now += timedelta(hours=73)
        self.tick()
        self.assertEqual(self.fetch("SELECT status FROM stock_orders WHERE id=2"),"expired")
        self.assertEqual(self.fetch("SELECT reserved FROM stock_orders WHERE id=2"),0)

    def test_legacy_cutover_is_atomic_and_idempotent(self):
        with self.db.write_transaction() as conn:
            conn.execute("INSERT INTO exchange_prices(date,time,commodity_id,price,created_at) VALUES(?,?,?,?,?)",
                         ("2026-11-22","11:00:00","dried_fish",800,self.now.isoformat()))
            conn.execute("INSERT INTO user_commodities(user_id,commodity_id,quantity,purchase_price,purchased_at,expires_at) "
                         "VALUES('u','dried_fish',3,900,?,?)",
                         (self.now.isoformat(),(self.now+timedelta(days=2)).isoformat()))
        self.service.stop_legacy_buys()
        self.assertFalse(self.service.enable_if_no_legacy_assets())
        with self.assertRaisesRegex(StockError,"24 小时"):
            self.service.cutover()
        self.now += timedelta(days=1)
        self.assertEqual(tuple(self.service.cutover("admin",self.directory)),(1,2400))
        self.assertEqual(tuple(self.service.cutover()),(1,2400))
        self.assertEqual(self.fetch("SELECT coins FROM users"),1002400)
        self.assertEqual(self.fetch("SELECT COUNT(*) FROM user_commodities"),0)
        self.assertEqual(self.fetch("SELECT COUNT(*) FROM legacy_user_commodities"),1)
        self.assertEqual(self.fetch("PRAGMA integrity_check"),"ok")
        backup = next(Path(self.directory).glob("stock-cutover-*.db"))
        with closing(sqlite3.connect(backup)) as conn:
            self.assertEqual(conn.execute("SELECT coins FROM users").fetchone()[0],1000000)
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0],"ok")

    def test_configuration_enables_market_immediately_with_empty_legacy_book(self):
        self.assertTrue(self.service.enable_if_no_legacy_assets())
        self.assertTrue(self.service.enable_if_no_legacy_assets())
        self.assertEqual(self.fetch("SELECT COUNT(*) FROM stock_admin_log"),1)
        self.assertEqual(self.fetch("SELECT coins FROM users"),1000000)
        self.tick()
        self.assertEqual(self.fetch("SELECT COUNT(*) FROM stock_quotes"),7)

    def test_immediate_cutover_settles_live_stock_without_prior_stop(self):
        with self.db.write_transaction() as conn:
            conn.execute("INSERT INTO exchange_prices(date,time,commodity_id,price,created_at) VALUES(?,?,?,?,?)",
                         ("2026-11-22","11:00:00","dried_fish",800,self.now.isoformat()))
            conn.execute("INSERT INTO user_commodities(user_id,commodity_id,quantity,purchase_price,purchased_at,expires_at) "
                         "VALUES('u','dried_fish',3,900,?,?)",
                         (self.now.isoformat(),(self.now+timedelta(days=2)).isoformat()))
        self.assertEqual(tuple(self.service.cutover("admin",self.directory,True)),(1,2400))
        self.assertEqual(tuple(self.service.cutover("admin",self.directory,True)),(1,2400))
        self.assertEqual(self.fetch("SELECT coins FROM users"),1002400)
        self.assertEqual(self.fetch("SELECT COUNT(*) FROM stock_admin_log"),1)
        self.assertTrue(self.service.enable_if_no_legacy_assets())

    def test_confirmation_rolls_back_if_trade_insert_fails(self):
        self.tick()
        self.submit("open")
        preview = self.service.preview("u","u","private",["buy","FISH",1,None])
        before = self.fetch("SELECT coins FROM users")
        with self.db.write_transaction() as conn:
            conn.execute("""CREATE TRIGGER reject_stock_trade BEFORE INSERT ON stock_trades
                          BEGIN SELECT RAISE(ABORT,'injected stock failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError,"injected stock failure"):
            self.service.confirm("u","u","private",preview["code"])
        self.assertEqual(self.fetch("SELECT coins FROM users"),before)
        self.assertEqual(self.fetch("SELECT COUNT(*) FROM stock_positions"),0)
        with self.db.write_transaction() as conn:
            conn.execute("DROP TRIGGER reject_stock_trade")
        self.service.confirm("u","u","private",preview["code"])
        self.assertEqual(self.fetch("SELECT COUNT(*) FROM stock_trades"),1)

    def test_dividend_remains_idempotent_and_appears_in_rankings(self):
        self.tick()
        self.submit("open")
        self.submit("buy","BANK",1)
        hour = int(self.now.timestamp())//3600
        with self.db.write_transaction() as conn:
            conn.execute("INSERT INTO stock_dividends VALUES(?, 'BANK', 'u', 25, 0)",(hour,))
            conn.execute("UPDATE stocks SET reserve=reserve-25 WHERE symbol='BANK'")
        before = self.fetch("SELECT coins FROM users")
        self.service._pay_dividend("u","BANK",hour)
        self.service._pay_dividend("u","BANK",hour)
        self.assertEqual(self.fetch("SELECT coins FROM users"),before+25)
        self.assertEqual(len(self.notifications.get_all_notifications("u")),1)
        with self.db.get_connection() as conn:
            assets, returns = get_rankings(conn,hour,minimum=1)
            self.assertEqual(assets[0][0], "u")
            self.assertEqual(returns[0][0], "u")

    def test_stock_chat_routes_to_service_and_protects_group_holdings(self):
        package = types.ModuleType("stock_chat_test_plugin")
        package.__path__ = [str(Path(__file__).resolve().parents[1])]
        sys.modules[package.__name__] = package
        handler_cls = importlib.import_module(package.__name__+".handlers.stock_handlers").StockHandlers
        handler = handler_cls(types.SimpleNamespace(stock_service=self.service))
        self.tick()
        args = ("u","u","conversation",True,False)
        self.assertIn("FSX",handler.handle([], *args))
        text = handler.handle(["开户"], *args)
        self.assertIn("1 分钟",text)
        code = text.split("确认 ",1)[1].splitlines()[0]
        self.assertIn("已开通",handler.handle(["确认",code], *args))
        self.assertIn("挂买",handler.handle(["帮助"], *args))
        self.assertIn("查看渔业集团的价格走势",handler.quote_shortcuts(""))
        self.assertIn("/股市 买 BANK 1",handler.quote_shortcuts("BANK"))
        self.assertEqual(handler.handle(["持仓"],"u","u","group",False,False), "暂无股票持仓。")
        self.assertIn("私聊",handler.handle(["订单"],"u","u","group",False,False))

    def test_code_optional_confirmation_uses_latest_preview_in_this_session(self):
        self.tick()
        self.submit("open")
        self.service.preview("u", "u", "group", ["buy", "FISH", 1, None])
        latest = self.service.preview("u", "u", "group", ["buy", "BANK", 1, None])
        with self.assertRaisesRegex(StockError, "没有交易预览"):
            self.service.confirm("u", "u", "private-other")
        result = self.service.confirm("u", "u", "group")
        self.assertIn("BANK", result["message"])
        self.assertEqual(self.service.confirm("u", "u", "group"), result)
        self.assertEqual(self.service.confirm("u", "u", "group", latest["code"]), result)
        self.assertEqual(self.fetch("SELECT COUNT(*) FROM stock_trades"), 1)

    def test_refreshed_preview_requires_new_code(self):
        self.tick()
        self.submit("open")
        self.now += timedelta(minutes=59, seconds=50)
        self.service.preview("u", "u", "group", ["buy", "FISH", 1, None])
        self.now += timedelta(seconds=10)
        self.tick()
        refreshed = self.service.confirm("u", "u", "group")
        self.assertTrue(refreshed["requires_code"])
        self.assertEqual(self.service.confirm("u", "u", "group"), refreshed)
        self.assertEqual(self.fetch("SELECT COUNT(*) FROM stock_trades"), 0)
        self.service.confirm("u", "u", "group", refreshed["code"])
        self.assertEqual(self.fetch("SELECT COUNT(*) FROM stock_trades"), 1)

    def test_market_buy_limit_matches_preview(self):
        self.tick()
        self.submit("open")
        now = int(self.now.timestamp())
        with self.db.get_connection() as conn:
            maximum = self.service.max_market_buy(conn, "u", "FISH", now)
        self.assertGreater(maximum, 0)
        with self.assertRaisesRegex(StockError, f"当前最多可市价买入 {maximum} 股"):
            self.service.preview("u", "u", "private", ["buy", "FISH", maximum + 1, None])
        self.submit("buy", "FISH", maximum)
        with self.db.get_connection() as conn:
            self.assertEqual(self.service.max_market_buy(conn, "u", "FISH", now), 0)

    def test_stock_achievements_reward_realtime_and_historical_progress_once(self):
        repo = SqliteAchievementRepository(self.db.db_path)
        self.addCleanup(lambda: repo._local.connection.close())
        self.addCleanup(lambda: self.service.users._local.connection.close())
        inventory = types.SimpleNamespace(
            get_user_rod_instances=lambda _: [], get_user_accessory_instances=lambda _: [],
        )
        service = AchievementService(repo, self.service.users, inventory, None, self.service.logs)
        service.achievements = [
            item for item in service.achievements if getattr(item, "metric", "").startswith("stock_")
        ]
        self.service.achievement_callback = service._process_user_achievements
        self.tick()
        self.submit("open")
        before = self.fetch("SELECT premium_currency FROM users")
        self.submit("buy", "FISH", 1)
        self.assertEqual(self.fetch("SELECT premium_currency FROM users"), before + 2)
        hour = int(self.now.timestamp()) // 3600
        with self.db.write_transaction() as conn:
            conn.execute(
                """INSERT INTO stock_trades(user_id,symbol,side,quantity,price,fee,tax,pnl,hour)
                   SELECT 'u',symbol,'buy',1,1,0,0,0,? FROM stocks""", (hour,),
            )
            conn.execute(
                """INSERT INTO stock_trades(user_id,symbol,side,quantity,price,fee,tax,pnl,hour)
                   VALUES('u','FISH','sell',1,1,0,0,-1,?)""", (hour,),
            )
            conn.executemany(
                """INSERT INTO stock_orders(user_id,symbol,side,quantity,remaining,price,reserved,status,created,expires)
                   VALUES('u','FISH','buy',2,?,1,0,?,0,1)""", [(1,"cancelled"), (0,"filled")],
            )
            conn.executemany(
                "INSERT INTO stock_dividends VALUES(?,?,'u',10,?)",
                [(hour,"FISH",1),(hour,"BANK",1),(hour+1,"FISH",1),
                 (hour+2,"FISH",0)],
            )
        metrics = repo.get_achievement_metrics("u")
        self.assertEqual(metrics["stock_bought_symbols"], 7)
        self.assertEqual(metrics["stock_dividend_hours"], 2)
        service._process_user_achievements("u")
        self.assertEqual(self.fetch("SELECT premium_currency FROM users"), before + 22)
        self.service._pay_dividend("u","FISH",hour+2)
        self.service._pay_dividend("u","FISH",hour+2)
        service._process_user_achievements("u")
        self.assertEqual(self.fetch("SELECT premium_currency FROM users"), before + 30)
