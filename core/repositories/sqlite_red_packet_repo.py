from ..database.time_values import server_time_sql
from ..utils import get_server_now, as_server_time
"""
红包数据仓储层
"""
from ..database.connections import open_database_connection

import sqlite3
import threading
from contextlib import nullcontext
from datetime import datetime, timedelta
from typing import Optional, List

from astrbot.api import logger

from ..database.connection_manager import write_connection, write_transaction
from ..domain.models import RedPacket, RedPacketRecord


class SqliteRedPacketRepository:
    """红包数据仓储的SQLite实现"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._local = threading.local()

    def _get_connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "connection", None)
        if conn is None or conn.closed:
            conn = open_database_connection(self.db_path, detect_types=sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES)
            self._local.connection = conn
        return conn

    def _parse_datetime(self, dt_val):
        if dt_val is None:
            return None
        try:
            return as_server_time(dt_val, naive=True)
        except (ValueError, TypeError, AttributeError):
            return None

    def _row_to_red_packet(self, row: sqlite3.Row) -> Optional[RedPacket]:
        """将数据库行转换为RedPacket对象"""
        if not row:
            return None
        
        return RedPacket(
            packet_id=row["packet_id"],
            sender_id=row["sender_id"],
            group_id=row["group_id"],
            packet_type=row["packet_type"],
            total_amount=row["total_amount"],
            total_count=row["total_count"],
            remaining_amount=row["remaining_amount"],
            remaining_count=row["remaining_count"],
            password=row["password"],
            created_at=self._parse_datetime(row["created_at"]),
            expires_at=self._parse_datetime(row["expires_at"]),
            is_expired=bool(row["is_expired"])
        )

    def _row_to_record(self, row: sqlite3.Row) -> Optional[RedPacketRecord]:
        """将数据库行转换为RedPacketRecord对象"""
        if not row:
            return None
        
        return RedPacketRecord(
            record_id=row["record_id"],
            packet_id=row["packet_id"],
            user_id=row["user_id"],
            amount=row["amount"],
            claimed_at=self._parse_datetime(row["claimed_at"])
        )

    def create_red_packet(self, packet: RedPacket, *, conn=None) -> int:
        """创建红包"""
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO red_packets (
                    sender_id, group_id, packet_type, total_amount, total_count,
                    remaining_amount, remaining_count, password, created_at, expires_at, is_expired
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                packet.sender_id, packet.group_id, packet.packet_type,
                packet.total_amount, packet.total_count,
                packet.remaining_amount, packet.remaining_count,
                packet.password, packet.created_at, packet.expires_at, packet.is_expired
            ))
            return cursor.lastrowid

    def get_red_packet_by_id(self, packet_id: int, *, conn=None) -> Optional[RedPacket]:
        """根据ID获取红包"""
        with (nullcontext(conn) if conn is not None else self._get_connection()) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM red_packets WHERE packet_id = ?", (packet_id,))
            row = cursor.fetchone()
            return self._row_to_red_packet(row)

    def get_active_red_packets_in_group(self, group_id: str, *, conn=None) -> List[RedPacket]:
        """获取群组中的活跃红包"""
        with (nullcontext(conn) if conn is not None else self._get_connection()) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM red_packets 
                WHERE group_id = ? AND is_expired = 0 AND remaining_count > 0
                ORDER BY created_at DESC
            """, (group_id,))
            return [self._row_to_red_packet(row) for row in cursor.fetchall()]

    def update_red_packet(self, packet: RedPacket, *, conn=None) -> None:
        """更新红包信息"""
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                UPDATE red_packets SET
                    remaining_amount = ?,
                    remaining_count = ?,
                    is_expired = ?
                WHERE packet_id = ?
            """, (
                packet.remaining_amount,
                packet.remaining_count,
                packet.is_expired,
                packet.packet_id
            ))

    def create_claim_record(self, record: RedPacketRecord, *, conn=None) -> int:
        """创建领取记录"""
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO red_packet_records (packet_id, user_id, amount, claimed_at)
                VALUES (?, ?, ?, ?)
            """, (record.packet_id, record.user_id, record.amount, record.claimed_at))
            return cursor.lastrowid

    def has_user_claimed(self, packet_id: int, user_id: str, *, conn=None) -> bool:
        """检查用户是否已领取"""
        with (nullcontext(conn) if conn is not None else self._get_connection()) as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT COUNT(*) FROM red_packet_records 
                WHERE packet_id = ? AND user_id = ?
            """, (packet_id, user_id))
            count = cursor.fetchone()[0]
            return count > 0

    def get_claim_records_by_packet(self, packet_id: int) -> List[RedPacketRecord]:
        """获取红包的所有领取记录"""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM red_packet_records 
                WHERE packet_id = ?
                ORDER BY claimed_at ASC
            """, (packet_id,))
            return [self._row_to_record(row) for row in cursor.fetchall()]

    def expire_old_packets(self, current_time: datetime, *, conn=None) -> int:
        with write_connection(self._get_connection, conn) as conn:
            return conn.execute(f"""UPDATE red_packets SET is_expired=1
                WHERE {server_time_sql("expires_at")} < julianday(?) AND is_expired=0""",
                (as_server_time(current_time, naive=False).isoformat(),)).rowcount

    def clean_old_red_packets(self, days_to_keep: int = 7) -> int:
        """
        清理过期的红包记录（保留最近N天）
        
        Args:
            days_to_keep: 保留最近多少天的记录，默认7天
        
        Returns:
            删除的红包数量
        """
        with self._get_connection() as conn:
            cursor = conn.cursor()
            
            # 计算截止时间
            from datetime import timedelta
            cutoff_time = get_server_now() - timedelta(days=days_to_keep)
            
            # 先获取要删除的红包ID列表
            cursor.execute(f"""
                SELECT packet_id FROM red_packets 
                WHERE is_expired = 1 AND {server_time_sql("expires_at")} < julianday(?)
            """, (as_server_time(cutoff_time, naive=False).isoformat(),))
            packet_ids = [row[0] for row in cursor.fetchall()]
            
            if not packet_ids:
                return 0
            
            # 删除这些红包的领取记录
            placeholders = ','.join('?' * len(packet_ids))
            cursor.execute(f"""
                DELETE FROM red_packet_records 
                WHERE packet_id IN ({placeholders})
            """, packet_ids)
            
            # 删除红包本身
            cursor.execute(f"""
                DELETE FROM red_packets 
                WHERE packet_id IN ({placeholders})
            """, packet_ids)
            
            # 检查是否还有红包记录
            cursor.execute("SELECT COUNT(*) FROM red_packets")
            remaining_count = cursor.fetchone()[0]
            
            # 如果没有红包记录了，重置自增ID
            if remaining_count == 0:
                cursor.execute(f"""
                    DELETE FROM sqlite_sequence WHERE name = 'red_packets'
                """)
                logger.info("已重置红包ID计数器")
            
            conn.commit()
            deleted_count = len(packet_ids)
            
            logger.info(f"清理了 {deleted_count} 个过期红包记录（{days_to_keep}天前）")
            return deleted_count

    def get_group_red_packets(self, group_id: str) -> List[RedPacket]:
        """获取指定群组的所有红包（包括已过期的）"""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM red_packets 
                WHERE group_id = ?
                ORDER BY created_at DESC
            """, (group_id,))
            return [self._row_to_red_packet(row) for row in cursor.fetchall()]

    def get_refundable_packets(self, group_id=None, *, conn=None):
        with (nullcontext(conn) if conn is not None else self._get_connection()) as conn:
            sql = f"""SELECT sender_id, remaining_amount FROM red_packets
                WHERE is_expired=0 AND remaining_amount>0
                  AND {server_time_sql("expires_at")} >= julianday(?)"""
            params = (as_server_time(get_server_now(), naive=False).isoformat(),)
            if group_id is not None:
                sql += " AND group_id = ?"
                params += (group_id,)
            return conn.execute(sql, params).fetchall()

    def delete_group_red_packets(self, group_id: str, *, conn=None) -> int:
        """
        删除指定群组的所有红包记录
        
        Returns:
            删除的红包数量
        """
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            
            cursor.execute("""
                DELETE FROM red_packet_records WHERE packet_id IN (
                    SELECT packet_id FROM red_packets WHERE group_id = ?
                )
            """, (group_id,))
            
            # 删除红包
            cursor.execute("""
                DELETE FROM red_packets WHERE group_id = ?
            """, (group_id,))
            deleted_count = cursor.rowcount
            if not deleted_count:
                return 0
            
            # 检查是否还有红包记录
            cursor.execute("SELECT COUNT(*) FROM red_packets")
            remaining_count = cursor.fetchone()[0]
            
            # 如果没有红包记录了，重置自增ID
            if remaining_count == 0:
                cursor.execute("""
                    DELETE FROM sqlite_sequence WHERE name = 'red_packets'
                """)
                logger.info("已重置红包ID计数器")
            
            
            return deleted_count

    def delete_all_red_packets(self, *, conn=None) -> int:
        """
        删除所有红包记录并重置ID计数器
        
        Returns:
            删除的红包数量
        """
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            
            # 获取红包总数
            cursor.execute("SELECT COUNT(*) FROM red_packets")
            count = cursor.fetchone()[0]
            
            # 删除所有领取记录
            cursor.execute("DELETE FROM red_packet_records")
            
            # 删除所有红包
            cursor.execute("DELETE FROM red_packets")
            
            # 重置自增ID计数器
            cursor.execute("""
                DELETE FROM sqlite_sequence WHERE name = 'red_packets'
            """)
            
            
            logger.info(f"已删除 {count} 个红包记录并重置红包ID计数器")
            
            return count

    def cleanup_expired_red_packets(self) -> int:
        """清理到期超过 24 小时的红包及领取记录。"""
        now = get_server_now()
        cutoff = as_server_time(now - timedelta(hours=24)).isoformat()
        with write_transaction(self._get_connection()) as conn:
            self.expire_old_packets(now, conn=conn)
            conn.execute(f"""DELETE FROM red_packet_records WHERE packet_id IN (
                SELECT packet_id FROM red_packets
                WHERE {server_time_sql("expires_at")} < julianday(?)
            )""", (cutoff,))
            return conn.execute(f"""DELETE FROM red_packets
                WHERE {server_time_sql("expires_at")} < julianday(?)""", (cutoff,)).rowcount
