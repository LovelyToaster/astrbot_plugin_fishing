import sqlite3
import threading
from contextlib import contextmanager

from astrbot.api import logger
from .connections import open_database_connection


@contextmanager
def write_transaction(conn: sqlite3.Connection):
    """Own a write transaction on a connection without an active transaction."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


@contextmanager
def write_connection(open_connection, conn=None):
    """Join the supplied transaction or commit a standalone repository write."""
    if conn is not None:
        yield conn
        return

    with open_connection() as owned:
        try:
            yield owned
            owned.commit()
        except BaseException:
            owned.rollback()
            raise


class DatabaseConnectionManager:
    """按线程缓存、统一初始化的 SQLite 连接管理器"""
    
    def __init__(self, db_path: str, timeout: int = 30):
        self.db_path = db_path
        self.timeout = timeout
        self._local = threading.local()
    
    def _get_connection(self) -> sqlite3.Connection:
        """获取一个线程安全的数据库连接"""
        conn = getattr(self._local, "connection", None)
        if conn is None or conn.closed:
            conn = self._create_connection()
            self._local.connection = conn
        return conn
    
    def _create_connection(self) -> sqlite3.Connection:
        return open_database_connection(
            self.db_path, timeout=self.timeout,
            detect_types=sqlite3.PARSE_DECLTYPES | sqlite3.PARSE_COLNAMES,
        )

    @contextmanager
    def write_transaction(self):
        with self.get_connection() as conn, write_transaction(conn):
            yield conn
    
    @contextmanager
    def get_connection(self):
        """在当前线程提供连接；异常向事务拥有方传播"""
        conn = self._get_connection()
        try:
            yield conn
        except sqlite3.OperationalError as e:
            if "database is locked" in str(e).lower():
                logger.warning(f"数据库锁定，操作无法在超时 ({self.timeout}s) 内完成: {e}")
            
            # 发生严重错误时，关闭并移除线程中的无效连接
            if conn:
                try:
                    conn.close()
                except:
                    pass
            if hasattr(self._local, "connection"):
                delattr(self._local, "connection")
            raise
        except Exception as e:
            logger.error(f"数据库操作发生未知错误: {e}")
            raise
    
    def close_connection(self):
        """关闭当前线程的数据库连接"""
        if hasattr(self._local, "connection"):
            try:
                self._local.connection.close()
            except:
                pass
            finally:
                delattr(self._local, "connection")
