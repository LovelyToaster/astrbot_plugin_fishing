"""股票聊天入口。"""

from datetime import datetime, timedelta
from pathlib import Path
from secrets import token_hex
from statistics import pstdev

from ..core.services.stock.service import LISTINGS, StockError
from ..core.services.stock.rankings import get_rankings
from ..core.utils import GAME_TIMEZONE


HELP = (
    "【股市帮助】\n"
    "股市用游戏金币交易，行情每小时更新。\n\n"
    "【看行情】\n"
    "/股市　查看 FSX 指数和七只股票\n"
    "/股市 FISH　查看渔业集团的个股行情和 K 线\n"
    "/股市 新闻　查看近期事件和财报\n"
    "/股市 排行　查看资产和本周收益率排行\n\n"
    "【开户与市价交易】\n"
    "/股市 开户　查看开户费并确认开通，已有交易所账户可直接使用\n"
    "/股市 买 FISH 1　预览买入 1 股；个股行情会显示你当前最多可买多少\n"
    "/股市 卖 FISH 5　预览卖出 5 股\n"
    "/股市 卖 FISH 全部　预览卖出该股全部可卖股数\n"
    "市价预览会列出预计单价、费用和实扣或到账金额。1 分钟内在原会话发送 "
    "/股市 确认 或 /股市 取消，操作你在这里的最新预览。报价变化时，请按新预览提示确认。\n\n"
    "【限价挂单】\n"
    "/股市 挂买 FISH 10 25000　报价不高于 25,000 金币时，最多买 10 股\n"
    "/股市 挂卖 FISH 5 28000　报价不低于 28,000 金币时，最多卖 5 股\n"
    "确认挂单后，买单冻结金币，卖单冻结股数。整点检查限价，订单可能部分成交，有效期 72 小时。\n"
    "/股市 撤单 S1042　用自己的订单号撤销未成交部分，剩余冻结自动释放\n\n"
    "【查资产和消息】\n"
    "/股市 持仓　查看成本、市值、盈亏和可卖股数\n"
    "私聊 /股市 订单　查看订单号、成交进度、冻结和到期时间\n"
    "/消息　查看离线成交、到期退款和分红通知\n"
    "/成就　进入「经济」分类查看股票成就"
)


class StockHandlers:
    def __init__(self, plugin):
        self.plugin = plugin
        self.service = plugin.stock_service

    async def dispatch(self, event, args=None):
        if not self.plugin.stock_enabled:
            yield event.plain_result("股票市场尚未开放。")
            return
        parts = event.message_str.split()[1:] if args is None else args
        try:
            result = await self.plugin._scheduler.run_sync(
                self.handle, parts, self.plugin._get_effective_user_id(event),
                str(event.get_sender_id()), str(event.unified_msg_origin),
                not event.get_group_id(), event.is_admin(),
            )
        except StockError as exc:
            result = str(exc)
        if ((not parts or parts[0].upper() in LISTINGS or parts == ["持仓"])
                and "\n" in result):
            try:
                from ..draw.stock import draw_stock_card
                from ..draw.utils import async_save_image
                candles = None
                if parts and parts[0].upper() in LISTINGS:
                    candles = await self.plugin._scheduler.run_sync(self.candles, parts[0].upper())
                image = await self.plugin._scheduler.run_sync(draw_stock_card, result, candles)
                path = str(Path(self.plugin.tmp_dir) / f"stock-{token_hex(8)}.png")
                await async_save_image(image, path, compress_level=2)
                yield event.image_result(path)
                if not parts or parts[0].upper() in LISTINGS:
                    symbol = parts[0].upper() if parts else ""
                    trading = bool(symbol and f"/股市 买 {symbol} " in result)
                    yield event.plain_result(self.quote_shortcuts(symbol, trading))
                return
            except (ImportError, OSError, RuntimeError, ValueError):
                pass
        yield event.plain_result(result)

    @staticmethod
    def quote_shortcuts(symbol, trading=True):
        if symbol:
            buy = f"/股市 买 {symbol} 1　预览买入 1 股，确认后成交\n" if trading else ""
            return (
                buy +
                "/股市　返回七只股票的行情总览\n"
                "/股市 帮助　查看卖出、挂单和撤单用法"
            )
        return (
            "看完行情，可以这样操作\n"
            "/股市 FISH　查看渔业集团的价格走势，FISH 可换成图上的股票代码\n"
            "/股市 持仓　查看你的股票、成本和盈亏\n"
            "/股市 帮助　查看开户、买卖和挂单示例"
        )

    def candles(self, symbol):
        with self.service.db.get_connection() as conn:
            rows = conn.execute(
                "SELECT open,high,low,close FROM stock_quotes WHERE symbol=? ORDER BY hour DESC LIMIT 24",
                (symbol,),
            ).fetchall()
        return tuple(map(tuple,reversed(rows)))

    def handle(self, parts, user_id, sender, session, private, admin):
        action = parts[0] if parts else ""
        if action in ("帮助", "help"):
            return HELP
        if not parts or action.upper() in LISTINGS:
            return self.quotes(action.upper(), user_id)
        if action in ("持仓", "订单"):
            if action == "订单" and not private:
                return "请在私聊使用 /股市 " + action + " 查看个人数据。"
            return self.portfolio(user_id, action == "订单")
        if action in ("确认", "取消") and len(parts) <= 2:
            return self.render(self.service.confirm(
                user_id, sender, session, parts[1].upper() if len(parts) == 2 else None,
                cancel=action == "取消",
            ))
        if action == "撤单" and len(parts) == 2:
            raw = parts[1].upper()
            return self.service.cancel(user_id, self._number(raw[1:] if raw.startswith("S") else raw))
        if action == "开户" and len(parts) == 1:
            return self.render(self.service.preview(user_id,sender,session,["open",None,None,None]))
        types = {"买":"buy","卖":"sell","挂买":"bid","挂卖":"ask"}
        if action in types and len(parts) == (4 if len(action)==2 else 3):
            quantity = "all" if action == "卖" and parts[2] == "全部" else self._number(parts[2])
            limit = self._number(parts[3]) if len(parts)==4 else None
            return self.render(self.service.preview(
                user_id,sender,session,[types[action],parts[1].upper(),quantity,limit],
            ))
        if action == "管理":
            if not admin:
                raise StockError("仅管理员可操作。")
            if parts[1:] == ["状态"]:
                return self.quotes("")
            return self.service.administer(sender,parts[1] if len(parts)>1 else "",parts[2:])
        if action == "新闻":
            return self.news()
        if action == "排行":
            return self.rank()
        return "指令或参数有误。发送 /股市 帮助 查看用法和示例。"

    @staticmethod
    def _number(text):
        if not text.isascii() or not text.isdecimal() or len(text) > 9 or int(text) <= 0:
            raise StockError("请输入有效的正整数。用 /股市 帮助查看命令。")
        return int(text)

    @staticmethod
    def render(result):
        if "message" in result:
            return result["message"]
        action = result["action"]
        if action == "open":
            details = f"开户费用 {result['total']:,} 金币"
        else:
            label = {"buy":"市价买入","sell":"市价卖出","bid":"限价买入","ask":"限价卖出"}[action]
            details = (f"确认{label} · {result['symbol']} × {result['quantity']}\n"
                       f"单价 {result['price']:,} 金币/股")
            if action in ("buy","sell"):
                details += (f" · 手续费 {result['fee']:,} · 税 {result['tax']:,}\n"
                            f"{'合计' if action == 'buy' else '预计到账'} {result['total']:,} 金币")
            elif action == "bid":
                details += f"\n最多冻结 {result['total']:,} 金币 · 72 小时有效"
            else:
                details += f"\n冻结 {result['quantity']} 股 · 72 小时有效"
        code = result["code"]
        if result.get("requires_code"):
            return f"交易条件已更新，请核对新预览。\n{details}\n1 分钟内发送 /股市 确认 {code}\n取消 /股市 取消"
        return f"{details}\n1 分钟内发送 /股市 确认\n取消 /股市 取消\n指定这笔预览 /股市 确认 {code}"

    def quotes(self, symbol, user_id=None):
        with self.service.db.get_connection() as conn:
            market = self.service._market(conn)
            if market is None:
                return "正在生成首轮行情，请稍后再查。"
            updated = datetime.fromtimestamp(market["hour"]*3600,GAME_TIMEZONE)
            current_hour = int(self.service.clock().timestamp())//3600
            ready = market["ready"] and market["hour"] == current_hour
            status = "交易暂停" if market["paused"] else ("交易中" if ready else "恢复中")
            lines = [f"股市 · {updated:%m-%d %H:%M} 报价 · {status}"]
            if ready:
                next_hour = updated+timedelta(hours=1)
                lines.append(f"下次更新 {next_hour:%H:%M}")
            current = previous = 0
            for code, (name, _, _) in LISTINGS.items():
                stock, state = self.service._stock(conn,code)
                current += stock["shares"]*state.price
                previous += stock["shares"]*stock["initial_price"]
                if not symbol or symbol == code:
                    change = state.price/state.day_open-1
                    lines.append(f"{code}  {name}  {state.price:,}  {change:+.2%}")
            if not symbol:
                day_open = sum(
                    row["shares"]*row["day_open"] for row in conn.execute(
                        "SELECT shares,json_extract(state,'$.day_open') AS day_open FROM stocks"
                    )
                )
                lines.insert(1,f"FSX {1000*current/previous:,.1f} · 今日 {current/day_open-1:+.2%}")
                lines.append("/股市 FISH   /股市 持仓   /股市 帮助")
            else:
                rows = conn.execute(
                    "SELECT hour,open,high,low,close FROM stock_quotes "
                    "WHERE symbol=? ORDER BY hour DESC LIMIT 168",(symbol,),
                ).fetchall()
                if rows:
                    day = (market["hour"]+8)//24
                    day_quotes = [row for row in rows if (row["hour"]+8)//24==day]
                    if day_quotes:
                        lines.append(f"开盘 {day_quotes[-1]['open']:,} · "
                                     f"最高 {max(row['high'] for row in day_quotes):,} · "
                                     f"最低 {min(row['low'] for row in day_quotes):,}")
                    prices = [row["close"] for row in reversed(rows)]
                    lo, hi = min(prices), max(prices)
                    stride = max(1,len(prices)//24)
                    lines.append("近 7 日 " + "".join("▁▂▃▄▅▆▇█"[7*(p-lo)//max(1,hi-lo)]
                                                        for p in prices[::stride]))
                    if len(prices) >= 25 and rows[0]["hour"]-rows[24]["hour"]==24:
                        returns = [b/a-1 for a,b in zip(prices[-25:-1],prices[-24:])]
                        changes = [b-a for a,b in zip(prices[-15:-1],prices[-14:])]
                        movement = sum(map(abs,changes))
                        rsi = 100*sum(max(0,change) for change in changes)/movement if movement else 50
                        lines.append(f"SMA24 {sum(prices[-24:])/24:,.0f} · RSI14 {rsi:.0f} · "
                                     f"小时波动率 {pstdev(returns):.2%}")
                    if any(new["hour"]-old["hour"]>1 for new,old in zip(rows,rows[1:])):
                        lines.append("历史行情有停机断档。")
                if ready and not market["paused"] and user_id is not None:
                    maximum = self.service.max_market_buy(
                        conn, user_id, symbol, int(self.service.clock().timestamp()),
                    )
                    lines.append(f"你当前最多可市价买入 {maximum} 股")
                    if maximum:
                        lines.append(f"/股市 买 {symbol} 1   /股市 订单")
            return "\n".join(lines)

    def portfolio(self, user_id, orders):
        with self.service.db.get_connection() as conn:
            if orders:
                rows = conn.execute("SELECT * FROM stock_orders WHERE user_id=? AND status='open' ORDER BY id",
                                    (user_id,)).fetchall()
                lines = ["我的挂单"]
                for row in rows:
                    expires = datetime.fromtimestamp(row["expires"],GAME_TIMEZONE)
                    frozen = f"{row['reserved']:,} 金币" if row["side"]=="buy" else f"{row['remaining']} 股"
                    lines.append(f"S{row['id']} {row['symbol']} @ {row['price']:,} · "
                                 f"已成 {row['quantity']-row['remaining']}/{row['quantity']} · "
                                 f"冻结 {frozen} · {expires:%m-%d %H:%M} 到期")
                return "\n".join(lines) if rows else "暂无挂单。"
            rows = conn.execute("SELECT * FROM stock_positions WHERE user_id=? AND quantity>0 ORDER BY symbol",
                                (user_id,)).fetchall()
            lines = ["我的股票"]
            frozen_coins = conn.execute(
                "SELECT COALESCE(SUM(reserved),0) FROM stock_orders WHERE user_id=? AND status='open'",(user_id,),
            ).fetchone()[0]
            value = cost = 0
            for row in rows:
                _, state = self.service._stock(conn,row["symbol"])
                quantity = row["quantity"]
                frozen = self.service._open_amount(conn,user_id,row["symbol"],"sell")
                value += state.price*quantity
                cost += row["cost"]
                lines.append(f"{row['symbol']} · {quantity} 股 · 可卖 {quantity-frozen} · 冻结 {frozen}\n"
                             f"成本 {row['cost']:,} · 市值 {state.price*quantity:,} · "
                             f"浮盈 {state.price*quantity-row['cost']:+,}")
            lines.insert(1,f"持仓市值 {value:,} · 浮盈 {value-cost:+,} · 挂买冻结 {frozen_coins:,} 金币")
            return "\n".join(lines) if rows or frozen_coins else "暂无股票持仓。"

    def news(self):
        return self.service.news()

    def rank(self):
        with self.service.db.get_connection() as conn:
            market = self.service._market(conn)
            if market is None:
                return "暂无股票行情。"
            assets, returns = get_rankings(conn,market["hour"])
        if not assets:
            return "暂无符合 100,000 金币本金门槛的记录。"
        return "\n".join([
            "股票账户资产排行", *(f"{name} · {value:,}" for _,name,value in assets),
            "本周收益率排行", *(f"{name} · {value:+.2%}" for _,name,value in returns),
        ])
