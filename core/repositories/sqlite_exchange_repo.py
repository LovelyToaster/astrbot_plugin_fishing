from ..database.time_values import server_time_sql
from ..utils import get_server_now, as_server_time
from ..database.connections import open_database_connection
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import List, Optional

from ..database.connection_manager import write_connection, write_transaction
from ..domain.models import Commodity, Exchange, UserCommodity
from .abstract_repository import AbstractExchangeRepository


class SqliteExchangeRepository(AbstractExchangeRepository):
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._local = threading.local()

    def _get_connection(self):
        conn = getattr(self._local, "connection", None)
        if conn is None or conn.closed:
            conn = open_database_connection(self.db_path, foreign_keys=False, row_factory=None)
            self._local.connection = conn
        return conn

    def get_all_commodities(self) -> List[Commodity]:
        conn = self._get_connection()
        c = conn.cursor()
        c.execute("SELECT commodity_id, name, description FROM commodities")
        rows = c.fetchall()
        return [Commodity(*row) for row in rows]

    def get_commodity_by_id(self, commodity_id: str, *, conn=None) -> Optional[Commodity]:
        if conn is None:
            conn = self._get_connection()
        c = conn.cursor()
        c.execute("SELECT commodity_id, name, description FROM commodities WHERE commodity_id=?", (commodity_id,))
        row = c.fetchone()
        return Commodity(*row) if row else None

    def write_transaction(self):
        return write_transaction(self._get_connection())

    def get_prices_for_date(self, date: str, *, conn=None) -> List[Exchange]:
        if conn is None:
            conn = self._get_connection()
        c = conn.cursor()
        c.execute("SELECT date, time, commodity_id, price, update_type, created_at FROM exchange_prices WHERE date=? ORDER BY time", (date,))
        rows = c.fetchall()
        return [Exchange(*row) for row in rows]

    def add_exchange_price(self, price: Exchange, *, conn=None) -> None:
        with write_connection(self._get_connection, conn) as conn:
            conn.execute(
                """INSERT INTO exchange_prices (date, time, commodity_id, price, update_type, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (price.date, price.time, price.commodity_id, price.price, price.update_type, price.created_at),
            )
    
    def delete_prices_for_date(self, date: str, *, conn=None) -> None:
        """删除指定日期的所有价格"""
        with write_connection(self._get_connection, conn) as conn:
            conn.execute("DELETE FROM exchange_prices WHERE date=?", (date,))

    def get_user_commodities(self, user_id: str, *, conn=None) -> List[UserCommodity]:
        if conn is None:
            conn = self._get_connection()
        c = conn.cursor()
        c.execute("""
            SELECT instance_id, user_id, commodity_id, quantity, purchase_price, purchased_at, expires_at
            FROM user_commodities WHERE user_id=?
        """, (user_id,))
        rows = c.fetchall()
        
        commodities = []
        for row in rows:
            try:
                # 安全解析日期
                purchased_at = as_server_time(row[5], naive=True) if row[5] else get_server_now()
                expires_at = as_server_time(row[6], naive=True) if row[6] else get_server_now() + timedelta(days=1)
                
                commodity = UserCommodity(
                    instance_id=row[0], user_id=row[1], commodity_id=row[2], quantity=row[3],
                    purchase_price=row[4], purchased_at=purchased_at, expires_at=expires_at
                )
                commodities.append(commodity)
            except Exception as e:
                from astrbot.api import logger
                logger.error(f"解析用户商品数据失败: {e}, 行数据: {row}")
                continue
                
        return commodities

    def add_user_commodity(self, user_commodity: UserCommodity, *, conn=None) -> UserCommodity:
        with write_connection(self._get_connection, conn) as conn:
            c = conn.cursor()
            c.execute("""
                INSERT INTO user_commodities (user_id, commodity_id, quantity, purchase_price, purchased_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                user_commodity.user_id, user_commodity.commodity_id, user_commodity.quantity,
                user_commodity.purchase_price, user_commodity.purchased_at.isoformat(),
                user_commodity.expires_at.isoformat()
            ))
            user_commodity.instance_id = c.lastrowid
            return user_commodity

    def update_user_commodity_quantity(self, instance_id: int, new_quantity: int, *, conn=None) -> None:
        with write_connection(self._get_connection, conn) as conn:
            c = conn.cursor()
            c.execute("UPDATE user_commodities SET quantity=? WHERE instance_id=?", (new_quantity, instance_id))

    def delete_user_commodity(self, instance_id: int, *, conn=None) -> None:
        with write_connection(self._get_connection, conn) as conn:
            c = conn.cursor()
            c.execute("DELETE FROM user_commodities WHERE instance_id=?", (instance_id,))

    def get_user_commodity_by_instance_id(self, instance_id: int, *, conn=None) -> Optional[UserCommodity]:
        if conn is None:
            conn = self._get_connection()
        c = conn.cursor()
        c.execute("""
            SELECT instance_id, user_id, commodity_id, quantity, purchase_price, purchased_at, expires_at
            FROM user_commodities WHERE instance_id=?
        """, (instance_id,))
        row = c.fetchone()
        if row:
            return UserCommodity(
                instance_id=row[0], user_id=row[1], commodity_id=row[2], quantity=row[3],
                purchase_price=row[4], purchased_at=as_server_time(row[5], naive=True),
                expires_at=as_server_time(row[6], naive=True)
            )
        return None

    def get_all_user_commodities(self) -> List[UserCommodity]:
        """获取所有用户的大宗商品持仓"""
        conn = self._get_connection()
        c = conn.cursor()
        c.execute("""
            SELECT instance_id, user_id, commodity_id, quantity, purchase_price, purchased_at, expires_at
            FROM user_commodities
        """)
        rows = c.fetchall()
        return [
            UserCommodity(
                instance_id=row[0], user_id=row[1], commodity_id=row[2], quantity=row[3],
                purchase_price=row[4], purchased_at=as_server_time(row[5], naive=True),
                expires_at=as_server_time(row[6], naive=True)
            )
            for row in rows
        ]

    def clear_expired_commodities(self, user_id: str, *, conn=None) -> int:
        """清理用户库存中的腐败商品，返回清理的数量"""
        with write_connection(self._get_connection, conn) as conn:
            c = conn.cursor()
            now = get_server_now()
        
            # 先查询要删除的商品数量
            c.execute(f"""
                SELECT COUNT(*) FROM user_commodities
                WHERE user_id = ? AND {server_time_sql("expires_at")} <= julianday(?)
            """, (user_id, as_server_time(now, naive=False).isoformat()))
            count = c.fetchone()[0]
        
            # 删除腐败商品
            c.execute(f"""
                DELETE FROM user_commodities
                WHERE user_id = ? AND {server_time_sql("expires_at")} <= julianday(?)
            """, (user_id, as_server_time(now, naive=False).isoformat()))
        
            return count
