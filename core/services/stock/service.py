"""股票市场的报价、资金和订单结算。"""

from dataclasses import asdict, replace
from datetime import datetime
import json
import logging
from pathlib import Path
from secrets import randbits, token_hex
import sqlite3
from contextlib import closing

from ..account_lock import account_action
from ...domain.models import TaxRecord
from ...utils import get_now, get_server_now
from .engine import QuoteState, STOCK_RISK, calculate_quote, market_step, skip_hours
from .fundamentals import collect, events, observe_game_events, schedule_sector_events
from .legacy_settlement import preview_legacy_settlement


logger = logging.getLogger(__name__)


LISTINGS = {
    "FISH": ("渔业集团", 20, 6), "BAIT": ("饵料科技", 4, 4),
    "GEAR": ("渔具重工", 8, 4), "BANK": ("海岸银行", 10, 6),
    "DEEP": ("深海探险", 3, 3), "VOLT": ("电网科技", 2, 2),
    "LUCK": ("好运娱乐", 1, 2),
}


class StockError(ValueError):
    """可直接回显给玩家的拒绝原因。"""


class StockService:
    def __init__(
        self, db, users, logs, *, account_fee=100_000, allowed_users=(),
        game_version="", reserve_ratio=.25, clock=get_now, achievement_callback=None,
    ):
        self.db = db
        self.users = users
        self.logs = logs
        self.clock = clock
        self.account_fee = max(0, int(account_fee))
        self.allowed_users = {str(user).strip() for user in allowed_users if str(user).strip()}
        self.game_version = game_version
        self.reserve_ratio = reserve_ratio if 0 <= reserve_ratio <= 1 else .25
        self.achievement_callback = achievement_callback

    def _check_achievements(self, user_id):
        if self.achievement_callback:
            try:
                self.achievement_callback(user_id)
            except Exception:
                logger.exception("股票成就检查失败，将由定期扫描重试")

    @staticmethod
    def due(now):
        return now.replace(minute=0, second=0, microsecond=0)

    @staticmethod
    def _market(conn):
        return conn.execute("SELECT * FROM stock_market WHERE id=1").fetchone()

    def transition_status(self):
        with self.db.get_connection() as conn:
            return conn.execute("SELECT stopped,cutover FROM stock_transition WHERE id=1").fetchone()

    def enable_if_no_legacy_assets(self):
        now = int(self.clock().timestamp())
        with self.db.write_transaction() as conn:
            transition = conn.execute("SELECT cutover FROM stock_transition WHERE id=1").fetchone()
            if transition and transition["cutover"] is not None:
                return True
            if conn.execute(
                "SELECT 1 FROM user_commodities UNION ALL "
                "SELECT 1 FROM market WHERE item_type='commodity' LIMIT 1"
            ).fetchone():
                return False
            conn.execute(
                "INSERT INTO stock_transition VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET cutover=excluded.cutover",
                (now, now),
            )
            conn.execute(
                "INSERT INTO stock_admin_log(actor,action,detail,epoch) VALUES(?,?,?,?)",
                ("config", "直接启用股票", "无旧商品库存或集市挂单", now),
            )
            return True

    def administer(self, actor, action, values):
        now = int(self.clock().timestamp())
        with self.db.write_transaction() as conn:
            market = self._market(conn)
            if market is None:
                raise StockError("股市尚未上市。")
            if action in ("暂停","恢复") and not values:
                conn.execute("UPDATE stock_market SET paused=? WHERE id=1", (int(action=="暂停"),))
            elif action == "调参" and len(values)==2 and values[0]=="冲击":
                try:
                    coefficient = float(values[1])
                except ValueError as exc:
                    raise StockError("请输入 0 到 1 之间的冲击系数。") from exc
                if not 0 <= coefficient <= 1:
                    raise StockError("请输入 0 到 1 之间的冲击系数。")
                conn.execute("UPDATE stock_market SET impact=? WHERE id=1",(coefficient,))
            elif action == "触发事件" and len(values)==2 and values[0].upper() in STOCK_RISK:
                try:
                    shift = float(values[1])/100
                except ValueError as exc:
                    raise StockError("请输入 −8 到 8 之间的百分数。") from exc
                if not -.08 <= shift <= .08:
                    raise StockError("请输入 −8 到 8 之间的百分数。")
                due = max(market["hour"],now//3600)+1
                conn.execute("INSERT OR REPLACE INTO stock_news VALUES(?,?,?,?,?)",
                             (due,values[0].upper(),"admin",f"管理事件，基本面调整 {shift:+.1%}。",shift))
            else:
                raise StockError("/股市 管理 状态、暂停、恢复、调参 冲击 0.03 或 触发事件 FISH 2")
            conn.execute("INSERT INTO stock_admin_log(actor,action,detail,epoch) VALUES(?,?,?,?)",
                         (actor,action," ".join(values),now))
        return f"管理操作「{action}」已记录。"

    def stop_legacy_buys(self, actor="local"):
        now = int(self.clock().timestamp())
        with self.db.write_transaction() as conn:
            inserted = conn.execute("INSERT OR IGNORE INTO stock_transition VALUES(1,?,NULL)", (now,))
            if inserted.rowcount:
                conn.execute("INSERT INTO stock_admin_log(actor,action,detail,epoch) VALUES(?,?,?,?)",
                             (actor,"旧商品停买","",now))
            return conn.execute("SELECT stopped FROM stock_transition WHERE id=1").fetchone()[0]

    def cutover(self, actor="local", backup_directory=None, immediate=False):
        now = self.clock()
        epoch = int(now.timestamp())
        with self.db.write_transaction() as conn:
            transition = conn.execute("SELECT * FROM stock_transition WHERE id=1").fetchone()
            if transition is not None and transition["cutover"] is not None:
                return conn.execute("SELECT COUNT(*),COALESCE(SUM(amount),0) FROM stock_legacy_settlements").fetchone()
            if not immediate and (transition is None or epoch < transition["stopped"] + 86400):
                raise StockError("旧商品停买须满 24 小时。")
            if self._market(conn) is not None:
                raise StockError("此档案已开设股票市场，无法重新标定并切换。")
            rows = preview_legacy_settlement(conn, now)
            backup = self._backup(backup_directory, epoch) if backup_directory is not None else ""
            for row in rows:
                if row.amount:
                    self._balance(conn, row.user_id, row.amount)
                conn.execute("INSERT INTO stock_legacy_settlements VALUES(?,?,?,?,?,?,?,?)",
                             (row.source,row.source_id,row.user_id,row.commodity_id,row.quantity,
                              row.unit_price,row.amount,int(row.expired)))
            conn.execute("CREATE TABLE legacy_commodities AS SELECT * FROM commodities")
            conn.execute("CREATE TABLE legacy_exchange_prices AS SELECT * FROM exchange_prices")
            conn.execute("CREATE TABLE legacy_user_commodities AS SELECT * FROM user_commodities")
            conn.execute("CREATE TABLE legacy_market_commodities AS SELECT * FROM market WHERE item_type='commodity'")
            conn.execute("DELETE FROM market WHERE item_type='commodity'")
            conn.execute("DELETE FROM user_commodities")
            conn.execute(
                "INSERT INTO stock_transition VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET cutover=excluded.cutover",
                (epoch, epoch),
            )
            conn.execute("INSERT INTO stock_admin_log(actor,action,detail,epoch) VALUES(?,?,?,?)",
                         (actor,"旧商品即时切换" if immediate else "旧商品切换",backup,epoch))
            self._list(conn, epoch//3600)
            return len(rows), sum(row.amount for row in rows)

    def _backup(self, directory, epoch):
        target = Path(directory) / f"stock-cutover-{epoch}-{token_hex(4)}.db"
        source = Path(self.db.db_path).resolve().as_uri() + "?mode=ro"
        try:
            with closing(sqlite3.connect(source,uri=True)) as original, closing(sqlite3.connect(target)) as copy:
                original.backup(copy)
                if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise StockError("切换备份未通过完整性检查。")
        except (OSError, sqlite3.Error) as exc:
            raise StockError("无法建立切换备份，折现未执行。") from exc
        return target.name

    def _list(self, conn, hour):
        balances = [row[0] for row in conn.execute(
            "SELECT MAX(COALESCE(coins,0),0) FROM users WHERE COALESCE(is_ai,0)=0 ORDER BY 1"
        )]
        total = sum(balances)
        median = (balances[(len(balances)-1)//2] + balances[len(balances)//2]) // 2 if balances else 0
        conn.execute("INSERT INTO stock_market(id,hour,salt) VALUES(1,?,?)", (hour-1, randbits(63)))
        observe_game_events(conn,hour,self.game_version,baseline=True)
        for symbol, (_, price_ratio, float_ratio) in LISTINGS.items():
            price = max(100, min(1_000_000, median * price_ratio // 1000))
            shares = max(1, min(10**9, total * float_ratio // (100 * price)))
            conn.execute("INSERT INTO stocks VALUES(?,?,?,?,?)",
                         (symbol, shares, price, int(price * shares * self.reserve_ratio),
                          json.dumps(asdict(QuoteState.listed(price)))))

    def run_window(self, slot, should_stop):
        current = int(slot.timestamp()) // 3600
        with self.db.write_transaction() as conn:
            market = self._market(conn)
            if market is None:
                self._list(conn, current)
            elif market["hour"] > current:
                return
            elif market["ready"] and market["hour"] == current:
                return
        if market is not None and not market["ready"]:
            with self.db.get_connection() as conn:
                published = conn.execute(
                    "SELECT 1 FROM stock_quotes WHERE hour=? LIMIT 1", (market["hour"],),
                ).fetchone()
            if published:
                self._finish_hour(market["hour"], should_stop)
        while not should_stop():
            with self.db.write_transaction() as conn:
                market = self._market(conn)
                if market["hour"] >= current:
                    break
                hour = max(market["hour"] + 1, current - 71)
                regime = market_step(market["salt"], hour, market["regime"])
                metrics = collect(conn, hour)
                schedule_sector_events(conn,market["salt"],hour)
                if hour == current:
                    observe_game_events(conn,hour,self.game_version)
                for index, stock in enumerate(conn.execute("SELECT * FROM stocks ORDER BY symbol").fetchall()):
                    symbol = stock["symbol"]
                    state = QuoteState(**json.loads(stock["state"]))
                    skipped = hour-market["hour"]-1
                    if skipped:
                        state = skip_hours(state,skipped)
                    day_start = (hour + 8) // 24 != (market["hour"] + 8) // 24
                    jump = events(conn, symbol, index, market["salt"], hour, state, stock, hour == current)
                    quote = calculate_quote(symbol, state, salt=market["salt"], hour=hour,
                                            market=regime, shares=stock["shares"], day_start=day_start,
                                            metric=metrics[symbol], event_jump=jump,
                                            impact_lambda=market["impact"])
                    conn.execute("INSERT INTO stock_quotes VALUES(?,?,?,?,?,?)",
                                 (symbol, hour, quote.open, quote.high, quote.low, quote.state.price))
                    conn.execute("UPDATE stocks SET state=? WHERE symbol=?",
                                 (json.dumps(asdict(quote.state)), symbol))
                conn.execute("UPDATE stock_market SET hour=?,regime=?,ready=? WHERE id=1",
                             (hour, regime[0], int(hour != current)))
        if should_stop():
            return
        self._finish_hour(current, should_stop)

    def _finish_hour(self, hour, should_stop):
        now = int(self.clock().timestamp())
        with self.db.get_connection() as conn:
            orders = conn.execute(
                "SELECT id,user_id FROM stock_orders WHERE status='open' AND created<? ORDER BY id",
                (hour*3600,),
            ).fetchall()
            dividends = conn.execute(
                "SELECT hour,symbol,user_id FROM stock_dividends WHERE paid=0 AND hour<=? "
                "ORDER BY hour,symbol,user_id", (hour,),
            ).fetchall()
        for order in orders:
            if should_stop():
                return
            self._process_order(order["user_id"], order["id"], hour, now)
        for dividend in dividends:
            if should_stop():
                return
            self._pay_dividend(dividend["user_id"],dividend["symbol"],dividend["hour"])
        with self.db.write_transaction() as conn:
            conn.execute("UPDATE stock_market SET ready=1 WHERE hour=?", (hour,))
            conn.execute("DELETE FROM stock_confirmations WHERE expires<?", (now-86400,))

    @account_action
    def _pay_dividend(self, user_id, symbol, hour):
        with self.db.write_transaction() as conn:
            row = conn.execute(
                "SELECT amount FROM stock_dividends WHERE hour=? AND symbol=? AND user_id=? AND paid=0",
                (hour,symbol,user_id),
            ).fetchone()
            if row:
                self._balance(conn,user_id,row["amount"])
                conn.execute("UPDATE stock_dividends SET paid=1 WHERE hour=? AND symbol=? AND user_id=?",
                             (hour,symbol,user_id))
                self._notice(conn,user_id,f"{symbol} 分红到账 {row['amount']:,} 金币。",None)
        if row:
            self.users.record_balance_statistics(user_id,row["amount"],source="stock_dividend")
            self._check_achievements(user_id)

    def news(self):
        hour = int(self.clock().timestamp())//3600
        with self.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM stock_news WHERE hour>? AND hour<=? ORDER BY hour DESC,symbol LIMIT 20",
                (hour-48,hour),
            ).fetchall()
        if not rows:
            return "近 48 小时暂无股市新闻。"
        return "\n".join(f"{datetime.fromtimestamp(row['hour']*3600,self.clock().tzinfo):%m-%d %H:%M} "
                         f"{row['symbol']} · {row['message']}" for row in rows)

    @staticmethod
    def _fee(total):
        return (total * 2 + 999) // 1000

    @staticmethod
    def _stock(conn, symbol):
        stock = conn.execute("SELECT * FROM stocks WHERE symbol=?", (symbol,)).fetchone()
        if stock is None:
            raise StockError("股票代码无效。用 /股市 查看行情。")
        return stock, QuoteState(**json.loads(stock["state"]))

    @staticmethod
    def _position(conn, user_id, symbol):
        return conn.execute(
            "SELECT quantity,cost,last_buy FROM stock_positions WHERE user_id=? AND symbol=?",
            (user_id, symbol),
        ).fetchone() or (0, 0, -100)

    @staticmethod
    def _open_amount(conn, user_id, symbol, side, exclude=None):
        return conn.execute(
            "SELECT COALESCE(SUM(remaining),0) FROM stock_orders "
            "WHERE user_id=? AND symbol=? AND side=? AND status='open' AND id IS NOT ?",
            (user_id, symbol, side, exclude),
        ).fetchone()[0]

    def _account(self, conn, user_id):
        user = conn.execute(
            "SELECT coins,exchange_account_status,is_ai FROM users WHERE user_id=?", (user_id,),
        ).fetchone()
        if user is None or user["is_ai"]:
            raise StockError("该账号无法使用股票交易。")
        return user

    def _preview(self, conn, user_id, request, now):
        action, symbol, quantity, limit = request
        if self.allowed_users and user_id not in self.allowed_users:
            raise StockError("股票交易正在灰度开放。可以查询行情。")
        market = self._market(conn)
        if market is None or not market["ready"] or market["hour"] != now // 3600:
            raise StockError("正在更新行情。请稍后重试。")
        if market["paused"]:
            raise StockError("交易暂停。仍可查询和撤单。")
        user = self._account(conn, user_id)
        if action == "open":
            if user["exchange_account_status"]:
                raise StockError("已开通股票账户。")
            if user["coins"] < self.account_fee:
                raise StockError("金币不足，无法支付开户费。")
            return {"hour": market["hour"], "total": self.account_fee}
        if not user["exchange_account_status"]:
            raise StockError("请先使用 /股市 开户。")
        stock, state = self._stock(conn, symbol)
        held, cost, last_buy = self._position(conn, user_id, symbol)
        side = "buy" if action in ("buy", "bid") else "sell"
        available = held - self._open_amount(conn, user_id, symbol, "sell")
        quantity = available if quantity == "all" else quantity
        if not isinstance(quantity, int) or not 1 <= quantity <= stock["shares"]:
            raise StockError("请输入有效的股数。")
        if side == "sell" and quantity > available:
            raise StockError(f"当前可卖 {available} 股。可用 /股市 订单查看冻结。")
        if side == "buy" and quantity + held + self._open_amount(
            conn, user_id, symbol, side,
        ) > max(1, stock["shares"] // 20):
            raise StockError("超过该股票的持仓上限。")
        if side == "buy" and limit is None:
            owned = conn.execute(
                "SELECT COALESCE(SUM(quantity),0) FROM stock_positions WHERE symbol=?", (symbol,),
            ).fetchone()[0]
            if quantity > stock["shares"] - owned:
                raise StockError(f"当前可买 {stock['shares'] - owned} 股。")
        if limit is not None:
            count = conn.execute("SELECT COUNT(*) FROM stock_orders WHERE user_id=? AND status='open'",
                                 (user_id,)).fetchone()[0]
            if count >= 5:
                raise StockError("最多保留 5 笔挂单。")
            total = limit * quantity + self._fee(limit * quantity) if side == "buy" else 0
            if user["coins"] < total:
                raise StockError("金币不足以冻结本笔挂单。")
            return {"hour": market["hour"], "quantity": quantity, "price": limit, "total": total}

        direction = 1 if side == "buy" else -1
        previous = conn.execute(
            "SELECT COALESCE(SUM(quantity*price),0) FROM stock_trades "
            "WHERE symbol=? AND side=? AND hour=?", (symbol, side, market["hour"]),
        ).fetchone()[0]
        slip = .5 * ((previous + quantity * state.price) / (stock["shares"] * state.price)) ** .5
        price = max(1, round(state.price * (1 + direction * slip)))
        terms = self._terms(conn, user_id, stock, state, side, quantity, price, market["hour"],
                            held, cost, last_buy)
        if side == "buy" and user["coins"] < terms["total"]:
            raise StockError("金币不足以支付本笔成交。")
        return terms

    def _terms(self, conn, user_id, stock, state, side, quantity, price, hour, held, cost, last_buy):
        gross = quantity * price
        start = (hour + 8) // 24 * 24 - 8
        spent = conn.execute(
            "SELECT COALESCE(SUM(quantity*price),0) FROM stock_trades "
            "WHERE user_id=? AND symbol=? AND hour>=?", (user_id, stock["symbol"], start),
        ).fetchone()[0]
        ceiling = max(price, state.day_open * stock["shares"] // 50)
        if spent + gross > ceiling:
            raise StockError("超过该股票的当日成交额度。")
        fee = self._fee(gross)
        tax = pnl = allocated = 0
        if side == "sell":
            if stock["reserve"] < gross:
                raise StockError(f"做市资金当前最多可承接 {stock['reserve']//price} 股。")
            if hour - last_buy < 6:
                fee = min(gross, fee + (gross + 99) // 100)
            allocated = cost * quantity // held
            pnl = gross - fee - allocated
            tax = max(0, pnl) // 20
        return dict(hour=hour, quantity=quantity, price=price, fee=fee, tax=tax, pnl=pnl,
                    allocated=allocated, total=gross+fee if side == "buy" else gross-fee-tax)

    @account_action
    def preview(self, user_id, sender, session, request):
        now = int(self.clock().timestamp())
        with self.db.write_transaction() as conn:
            return self._save_preview(conn, user_id, sender, session, request, now)

    def max_market_buy(self, conn, user_id, symbol, now):
        stock, _ = self._stock(conn, symbol)
        low, high = 0, max(1, stock["shares"] // 20)
        while low < high:
            quantity = (low + high + 1) // 2
            try:
                self._preview(conn, user_id, ("buy", symbol, quantity, None), now)
            except StockError:
                high = quantity - 1
            else:
                low = quantity
        return low

    def _save_preview(self, conn, user_id, sender, session, request, now, *, refreshed=False):
        try:
            preview = self._preview(conn, user_id, request, now)
        except StockError as exc:
            action, symbol, quantity, _ = request
            if action != "buy" or not isinstance(quantity, int) or quantity < 1:
                raise
            if str(exc) in ("超过该股票的持仓上限。", "超过该股票的当日成交额度。",
                            "金币不足以支付本笔成交。", "请输入有效的股数。") or str(exc).startswith("当前可买"):
                maximum = self.max_market_buy(conn, user_id, symbol, now)
                raise StockError(f"{exc}\n当前最多可市价买入 {maximum} 股。") from exc
            raise
        if refreshed:
            preview["requires_code"] = True
        code = token_hex(5).upper()
        conn.execute("INSERT INTO stock_confirmations VALUES(?,?,?,?,?,?,?,NULL)",
                     (code, sender, session, user_id, now+60, json.dumps(request), json.dumps(preview)))
        return {**preview, "code": code, "action": request[0], "symbol": request[1]}

    @account_action
    def confirm(self, user_id, sender, session, code=None, cancel=False):
        now = int(self.clock().timestamp())
        with self.db.write_transaction() as conn:
            if code is None:
                row = conn.execute(
                    "SELECT * FROM stock_confirmations WHERE sender=? AND session=? AND user_id=? "
                    "ORDER BY rowid DESC LIMIT 1",
                    (sender, session, user_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM stock_confirmations WHERE code=? AND sender=? AND session=? AND user_id=?",
                    (code, sender, session, user_id),
                ).fetchone()
            if row is None:
                raise StockError("当前会话没有交易预览。" if code is None else "确认码无效。")
            if row["result"] is not None:
                return json.loads(row["result"])
            if row["expires"] <= now:
                raise StockError("确认码已过期，请重新下单。")
            request = json.loads(row["request"])
            if cancel:
                result = {"message": "已取消预览。"}
            else:
                previous = json.loads(row["preview"])
                requires_code = previous.pop("requires_code", False)
                if requires_code and code is None:
                    return {**previous, "requires_code": True, "code": row["code"],
                            "action": request[0], "symbol": request[1]}
                current = self._preview(conn, user_id, request, now)
                if current != previous:
                    result = self._save_preview(conn, user_id, sender, session, request, now, refreshed=True)
                else:
                    result = self._execute(conn, user_id, request, current, now)
            conn.execute("UPDATE stock_confirmations SET result=? WHERE code=?", (json.dumps(result), row["code"]))
        if result.get("delta"):
            self.users.record_balance_statistics(user_id, result["delta"], source="stock_trade")
        if "trade_id" in result:
            self._check_achievements(user_id)
        return result

    def _balance(self, conn, user_id, delta):
        if not self.users.apply_balance_delta(conn, user_id, coins_delta=delta, required_coins=max(0,-delta)):
            raise StockError("余额不足或账号已变化。")

    def _execute(self, conn, user_id, request, terms, now):
        action, symbol, _, limit = request
        if action == "open":
            self._balance(conn, user_id, -terms["total"])
            conn.execute("UPDATE users SET exchange_account_status=1 WHERE user_id=?", (user_id,))
            return {"message": f"股票账户已开通，扣费 {terms['total']:,} 金币。", "delta": -terms["total"]}
        side = "buy" if action in ("buy", "bid") else "sell"
        if limit is not None:
            self._balance(conn, user_id, -terms["total"])
            cursor = conn.execute(
                """INSERT INTO stock_orders(user_id,symbol,side,quantity,remaining,price,reserved,status,created,expires)
                   VALUES(?,?,?,?,?,?,?,'open',?,?)""",
                (user_id, symbol, side, terms["quantity"], terms["quantity"], limit,
                 terms["total"], now, now+259200),
            )
            return {"message": f"挂单 S{cursor.lastrowid} 已提交。用 /股市 订单查看冻结与到期时间。"}
        trade_id = self._trade(conn, user_id, symbol, side, terms)
        return {"trade_id": trade_id, "delta": -terms["total"] if side=="buy" else terms["total"],
                "message": f"成交 T{trade_id} · {symbol} × {terms['quantity']}\n"
                           f"成交价 {terms['price']:,} · 手续费 {terms['fee']:,} · 税 {terms['tax']:,}\n"
                           f"{'实扣' if side == 'buy' else '到账'} {terms['total']:,} 金币"}

    def _trade(self, conn, user_id, symbol, side, terms, order_id=None):
        quantity, price, hour = (terms[key] for key in ("quantity","price","hour"))
        held, cost, last_buy = self._position(conn, user_id, symbol)
        stock, state = self._stock(conn, symbol)
        gross = quantity * price
        if side == "buy":
            if order_id is None:
                self._balance(conn, user_id, -terms["total"])
            held, cost, last_buy = held+quantity, cost+terms["total"], hour
        else:
            self._balance(conn, user_id, terms["total"])
            held, cost, gross = held-quantity, cost-terms["allocated"], -gross
        conn.execute(
            """INSERT INTO stock_positions VALUES(?,?,?,?,?)
               ON CONFLICT(user_id,symbol) DO UPDATE SET quantity=excluded.quantity,
               cost=excluded.cost,last_buy=excluded.last_buy""",
            (user_id, symbol, held, cost, last_buy),
        )
        state = replace(state, net_flow=state.net_flow+gross)
        conn.execute("UPDATE stocks SET reserve=reserve+?,state=? WHERE symbol=?",
                     (gross, json.dumps(asdict(state)), symbol))
        cursor = conn.execute(
            """INSERT INTO stock_trades(user_id,symbol,side,quantity,price,fee,tax,pnl,hour,order_id)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (user_id,symbol,side,quantity,price,terms["fee"],terms["tax"],terms["pnl"],hour,order_id),
        )
        if terms["tax"]:
            coins = self._account(conn,user_id)["coins"]
            self.logs.add_tax_record_in_transaction(conn, TaxRecord(
                0,user_id,terms["tax"],.05,terms["pnl"],coins,self.clock(),"stock_sale",
            ))
        return cursor.lastrowid

    def _release(self, conn, order, status):
        if order["reserved"]:
            self._balance(conn, order["user_id"], order["reserved"])
        conn.execute("UPDATE stock_orders SET status=?,reserved=0 WHERE id=?", (status,order["id"]))

    @account_action
    def cancel(self, user_id, order_id):
        with self.db.write_transaction() as conn:
            order = conn.execute("SELECT * FROM stock_orders WHERE id=? AND user_id=?", (order_id,user_id)).fetchone()
            if order is None:
                raise StockError("未找到该订单。")
            if order["status"] != "open":
                return f"订单 S{order_id} 已结束，已成交 {order['quantity']-order['remaining']} 股。"
            self._release(conn, order, "cancelled")
            return (f"已撤单 S{order_id}，退回 {order['reserved']:,} 金币。"
                    if order["side"] == "buy" else f"已撤单 S{order_id}，解冻 {order['remaining']} 股。")

    @account_action
    def _process_order(self, user_id, order_id, hour, now):
        with self.db.write_transaction() as conn:
            order = conn.execute("SELECT * FROM stock_orders WHERE id=? AND user_id=?", (order_id,user_id)).fetchone()
            market = self._market(conn)
            if order is None or order["status"] != "open":
                return
            if order["expires"] <= max(now, int(self.clock().timestamp())):
                self._release(conn, order, "expired")
                released = (f"{order['reserved']:,} 金币" if order["side"]=="buy"
                            else f"{order['remaining']} 股")
                self._notice(conn, user_id, f"订单 S{order_id} 到期，已释放 {released}。", order_id)
                return
            if market["paused"] or market["hour"] != hour or order["last_hour"] == hour:
                return
            symbol, side = order["symbol"], order["side"]
            stock, state = self._stock(conn, symbol)
            price = state.price
            if (side == "buy" and price > order["price"]) or (side == "sell" and price < order["price"]):
                return
            filled = conn.execute(
                "SELECT COALESCE(SUM(quantity),0) FROM stock_trades WHERE symbol=? AND hour=? AND order_id IS NOT NULL",
                (symbol,hour),
            ).fetchone()[0]
            held, cost, last_buy = self._position(conn,user_id,symbol)
            quantity = min(order["remaining"], max(1,stock["shares"]//200)-filled)
            if side == "buy":
                owned = conn.execute("SELECT COALESCE(SUM(quantity),0) FROM stock_positions WHERE symbol=?", (symbol,)).fetchone()[0]
                quantity = min(quantity,stock["shares"]-owned,max(1,stock["shares"]//20)-held)
            else:
                quantity = min(quantity,held,stock["reserve"]//price)
            user = conn.execute("SELECT is_ai FROM users WHERE user_id=?", (user_id,)).fetchone()
            if quantity <= 0 or user is None or user["is_ai"]:
                return
            try:
                terms = self._terms(conn,user_id,stock,state,side,quantity,price,hour,held,cost,last_buy)
            except StockError:
                return
            remaining = order["remaining"]-quantity
            reserved = 0
            if side == "buy":
                previous = conn.execute(
                    "SELECT COALESCE(SUM(quantity*price),0) FROM stock_trades WHERE order_id=?", (order_id,),
                ).fetchone()[0]
                gross = quantity*price
                terms["fee"] = self._fee(previous+gross)-self._fee(previous)
                terms["total"] = gross+terms["fee"]
                maximum = remaining*order["price"]
                reserved = maximum+self._fee(previous+gross+maximum)-self._fee(previous+gross)
                self._balance(conn,user_id,order["reserved"]-terms["total"]-reserved)
            self._trade(conn,user_id,symbol,side,terms,order_id)
            conn.execute("UPDATE stock_orders SET remaining=?,reserved=?,status=?,last_hour=? WHERE id=?",
                         (remaining,reserved,"open" if remaining else "filled",hour,order_id))
            self._notice(conn,user_id,
                         f"S{order_id} 成交 {symbol} {quantity} 股，成交价 {price:,} 金币/股。"
                         f"累计 {order['quantity']-remaining}/{order['quantity']} 股，剩余 {remaining} 股。",
                         order_id)
        self.users.record_balance_statistics(
            user_id, -terms["total"] if side=="buy" else terms["total"], source="stock_limit",
        )
        self._check_achievements(user_id)

    def _notice(self, conn, user_id, text, order_id):
        conn.execute(
            """INSERT INTO notifications(recipient_id,sender_nickname,type,details,created_at)
               VALUES(?,?,?,?,?)""",
            (user_id,"股市","stock_order",json.dumps({"message":text,"order_id":order_id},ensure_ascii=False),
             get_server_now().strftime("%Y-%m-%d %H:%M:%S")),
        )
