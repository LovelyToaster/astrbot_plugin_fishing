"""统一 SQLite 初始化，同时保留各仓储的类型转换和结果格式契约。"""

import os
import sqlite3
import threading
from weakref import WeakSet


DEFAULT_TIMEOUT = 30
_setup_locks = tuple(threading.Lock() for _ in range(31))
_thread_connections = threading.local()


class DatabaseConnection(sqlite3.Connection):
    closed = False

    def close(self):
        super().close()
        self.closed = True


def open_database_connection(
    db_path, *, detect_types=0, timeout=DEFAULT_TIMEOUT, foreign_keys=True,
    row_factory=sqlite3.Row, cache_size=None,
):
    """创建连接；调用方负责事务及关闭，缓存连接须检查 closed 状态。"""
    conn = sqlite3.connect(
        db_path, timeout=timeout, detect_types=detect_types, factory=DatabaseConnection,
    )
    try:
        conn.row_factory = row_factory
        conn.execute("PRAGMA foreign_keys = " + ("ON" if foreign_keys else "OFF"))
        key = os.path.normcase(os.path.abspath(os.fspath(db_path)))
        with _setup_locks[hash(key) % len(_setup_locks)]:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            if mode not in ("wal", "memory"):
                conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        if cache_size is not None:
            conn.execute(f"PRAGMA cache_size = {int(cache_size)}")
    except BaseException:
        conn.close()
        raise
    connections = getattr(_thread_connections, "connections", None)
    if connections is None:
        connections = _thread_connections.connections = WeakSet()
    connections.add(conn)
    return conn


def close_thread_connections():
    """工作轮次结束后，在创建连接的同一线程释放连接。"""
    for conn in tuple(getattr(_thread_connections, "connections", ())):
        if not conn.closed:
            conn.close()
