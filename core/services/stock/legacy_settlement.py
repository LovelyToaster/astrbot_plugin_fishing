"""读取一致快照，生成旧商品逐笔折现明细。"""

from dataclasses import dataclass
from datetime import datetime

from ...utils import SERVER_TIMEZONE


@dataclass(frozen=True)
class Settlement:
    source: str
    source_id: int
    user_id: str
    commodity_id: str
    quantity: int
    unit_price: int
    expired: bool

    @property
    def amount(self):
        return self.unit_price * self.quantity


def _instant(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=SERVER_TIMEZONE)


def preview_legacy_settlement(conn, cutoff):
    """在调用方的读取或切换事务中检查旧仓，返回折现明细。"""
    if cutoff.utcoffset() is None:
        raise ValueError("切换时间须带时区")
    if not conn.in_transaction:
        raise ValueError("折现试算须在一致性事务中运行")
    prices = {}
    for price_id, commodity, price, created in conn.execute(
        "SELECT price_id, commodity_id, price, created_at FROM exchange_prices"
    ):
        try:
            instant = _instant(created)
        except (AttributeError, ValueError) as exc:
            raise ValueError(f"报价 {price_id} 的时间无效") from exc
        key = (instant, price_id)
        if instant <= cutoff and (commodity not in prices or key > prices[commodity][0]):
            prices[commodity] = (key, price)

    batches = conn.execute(
        """
        SELECT 'inventory', instance_id, user_id, commodity_id, quantity, expires_at
        FROM user_commodities
        UNION ALL
        SELECT 'market', market_id, user_id, item_id, quantity, expires_at
        FROM market WHERE item_type = 'commodity'
        ORDER BY 1, 2
        """
    )
    result = []
    registered = {user_id for user_id, in conn.execute("SELECT user_id FROM users")}
    known = {commodity for commodity, in conn.execute("SELECT commodity_id FROM commodities")}
    for source, source_id, user_id, commodity, quantity, expires in batches:
        identity = f"{source}/{source_id}"
        try:
            expired = _instant(expires) <= cutoff
        except (AttributeError, ValueError) as exc:
            raise ValueError(f"{identity} 的有效期无效") from exc
        if quantity <= 0 or user_id not in registered or commodity not in known:
            raise ValueError(f"{identity} 的数量、归属或商品无效")
        price = 0 if expired else prices.get(commodity, (None, 0))[1]
        if not expired and (price <= 0 or quantity * price > 2**63 - 1):
            raise ValueError(f"{identity} 缺少可用报价或折现金额越界")
        result.append(Settlement(source, source_id, user_id, commodity, quantity, price, expired))
    return result


def legacy_buy_stopped(conn):
    return _transition(conn, "")


def legacy_cutover_done(conn):
    return _transition(conn, " AND cutover IS NOT NULL")


def _transition(conn, condition):
    installed = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_transition'"
    ).fetchone()
    return installed is not None and conn.execute(
        "SELECT 1 FROM stock_transition WHERE id=1" + condition
    ).fetchone() is not None
