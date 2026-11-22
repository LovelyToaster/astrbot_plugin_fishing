from ..database.connections import open_database_connection
from contextlib import nullcontext
from ..database.connection_manager import write_connection
import sqlite3
import threading
import json
from typing import List, Optional
from datetime import datetime

from ..domain.models import UserBuff
from .abstract_repository import AbstractUserBuffRepository
from ..utils import get_now

DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"


class SqliteUserBuffRepository(AbstractUserBuffRepository):
    def __init__(self, db_path: str):
        self.db_path = db_path
        self._local = threading.local()

    def _get_connection(self) -> sqlite3.Connection:
        conn = getattr(self._local, "connection", None)
        if conn is None or conn.closed:
            conn = open_database_connection(self.db_path, detect_types=sqlite3.PARSE_DECLTYPES)
            self._local.connection = conn
        return conn

    def _to_domain(self, row: sqlite3.Row) -> UserBuff:
        # 处理 started_at 字段
        started_at = row['started_at']
        if isinstance(started_at, str):
            started_at = datetime.strptime(started_at, DATETIME_FORMAT)
        
        # 处理 expires_at 字段
        expires_at = row['expires_at']
        if expires_at is not None:
            if isinstance(expires_at, str):
                expires_at = datetime.strptime(expires_at, DATETIME_FORMAT)
        
        return UserBuff(
            id=row['id'],
            user_id=row['user_id'],
            buff_type=row['buff_type'],
            payload=row['payload'],
            started_at=started_at,
            expires_at=expires_at,
        )

    def add(self, buff: UserBuff, *, conn=None):
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO user_buffs (user_id, buff_type, payload, started_at, expires_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    buff.user_id,
                    buff.buff_type,
                    buff.payload,
                    buff.started_at.strftime(DATETIME_FORMAT),
                    buff.expires_at.strftime(DATETIME_FORMAT) if buff.expires_at else None,
                ),
            )

    def get_active_by_user_and_type(
        self, user_id: str, buff_type: str, *, conn=None
    ) -> Optional[UserBuff]:
        with (nullcontext(conn) if conn is not None else self._get_connection()) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id, user_id, buff_type, payload, started_at, expires_at
                FROM user_buffs
                WHERE user_id = ? AND buff_type = ? AND (expires_at IS NULL OR expires_at > ?)
                ORDER BY expires_at DESC
                LIMIT 1
                """,
                (user_id, buff_type, get_now().strftime(DATETIME_FORMAT)),
            )
            row = cursor.fetchone()
            return self._to_domain(row) if row else None

    def update(self, buff: UserBuff, *, conn=None):
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE user_buffs
                SET payload = ?, expires_at = ?
                WHERE id = ?
                """,
                (
                    buff.payload,
                    buff.expires_at.strftime(DATETIME_FORMAT) if buff.expires_at else None,
                    buff.id,
                ),
            )

    def consume_charge_if_match(
        self,
        buff_id: int,
        old_payload: Optional[str],
        new_payload: Optional[str],
        *, conn=None,
    ) -> bool:
        """
        按旧 payload 原子消耗一次 Buff charge。

        new_payload 为 None 表示最后一次 charge，直接删除 Buff；否则更新为剩余
        charge 的 payload。返回 False 表示并发请求已经先修改了该 Buff。
        """
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()

            if new_payload is None:
                if old_payload is None:
                    cursor.execute(
                        "DELETE FROM user_buffs WHERE id = ? AND payload IS NULL",
                        (buff_id,),
                    )
                else:
                    cursor.execute(
                        "DELETE FROM user_buffs WHERE id = ? AND payload = ?",
                        (buff_id, old_payload),
                    )
            elif old_payload is None:
                cursor.execute(
                    "UPDATE user_buffs SET payload = ? WHERE id = ? AND payload IS NULL",
                    (new_payload, buff_id),
                )
            else:
                cursor.execute(
                    "UPDATE user_buffs SET payload = ? WHERE id = ? AND payload = ?",
                    (new_payload, buff_id, old_payload),
                )

            return cursor.rowcount > 0

    def get_all_active_by_user(self, user_id: str) -> List[UserBuff]:
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT id, user_id, buff_type, payload, started_at, expires_at
                FROM user_buffs
                WHERE user_id = ? AND (expires_at IS NULL OR expires_at > ?)
                """,
                (user_id, get_now().strftime(DATETIME_FORMAT)),
            )
            rows = cursor.fetchall()
            return [self._to_domain(row) for row in rows]

    def delete_expired(self):
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM user_buffs WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (get_now().strftime(DATETIME_FORMAT),),
            )
            conn.commit()

    def update_payload_if_match(self, buff_id: int, old_payload: Optional[str], new_payload: str, new_expires_at: Optional[datetime] = None, *, conn=None) -> bool:
        """
        乐观锁更新：仅当当前 payload 与 old_payload 匹配时才更新。
        返回 True 表示更新成功，False 表示并发冲突。
        """
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            expires_str = new_expires_at.strftime(DATETIME_FORMAT) if new_expires_at else None
            
            if old_payload is None:
                cursor.execute(
                    "UPDATE user_buffs SET payload = ?, expires_at = ? WHERE id = ? AND payload IS NULL",
                    (new_payload, expires_str, buff_id),
                )
            else:
                cursor.execute(
                    "UPDATE user_buffs SET payload = ?, expires_at = ? WHERE id = ? AND payload = ?",
                    (new_payload, expires_str, buff_id, old_payload),
                )
            return cursor.rowcount > 0

    def delete(self, buff_id: int, *, conn=None):
        with write_connection(self._get_connection, conn) as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM user_buffs WHERE id = ?", (buff_id,))
