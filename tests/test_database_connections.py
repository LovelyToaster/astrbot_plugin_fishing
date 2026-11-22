import logging
import sqlite3
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

if "astrbot.api" not in sys.modules:
    astrbot = sys.modules.setdefault("astrbot", types.ModuleType("astrbot"))
    api = types.ModuleType("astrbot.api")
    api.logger = logging.getLogger(__name__)
    astrbot.api = sys.modules["astrbot.api"] = api

from core.database.connections import close_thread_connections, open_database_connection
from core.repositories.sqlite_user_repo import SqliteUserRepository
from core.scheduling import TaskScheduler


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(close_thread_connections)
        self.path = str(Path(directory.name) / "connections.db")

    def test_configuration_and_explicit_timestamp_conversion_are_preserved(self):
        conn = open_database_connection(self.path)
        self.assertEqual(conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)
        self.assertEqual(conn.execute("PRAGMA busy_timeout").fetchone()[0], 30000)
        with conn:
            conn.execute("CREATE TABLE times(value TIMESTAMP)")
            conn.execute("INSERT INTO times VALUES ('2026-11-16 12:30:00')")
        typed = open_database_connection(self.path, detect_types=sqlite3.PARSE_DECLTYPES)
        self.assertEqual(typed.execute("SELECT value FROM times").fetchone()[0], datetime(2026, 11, 16, 12, 30))
        self.assertEqual(conn.execute("SELECT value FROM times").fetchone()[0], "2026-11-16 12:30:00")
        tuples = open_database_connection(self.path, row_factory=None, foreign_keys=False)
        self.assertEqual(tuples.execute("SELECT 1").fetchone(), (1,))
        self.assertEqual(tuples.execute("PRAGMA foreign_keys").fetchone()[0], 0)

    def test_setup_failure_closes_the_new_connection(self):
        connection = Mock()
        connection.execute.side_effect = sqlite3.OperationalError("injected setup failure")
        with patch("core.database.connections.sqlite3.connect", return_value=connection):
            with self.assertRaises(sqlite3.OperationalError):
                open_database_connection(self.path)
        connection.close.assert_called_once()

    def test_worker_cleanup_is_thread_local_and_cached_repositories_reopen(self):
        repository = SqliteUserRepository(self.path)
        first = repository._get_connection()
        with first:
            first.execute("CREATE TABLE values_table(value INTEGER)")
            first.execute("INSERT INTO values_table VALUES (7)")

        def worker():
            connection = repository._get_connection()
            value = connection.execute("SELECT value FROM values_table").fetchone()[0]
            close_thread_connections()
            return value, connection.closed

        with ThreadPoolExecutor(max_workers=1) as executor:
            self.assertEqual(executor.submit(worker).result(), (7, True))
        self.assertFalse(first.closed)
        close_thread_connections()
        second = repository._get_connection()
        self.assertIsNot(first, second)
        self.assertEqual(second.execute("SELECT value FROM values_table").fetchone()[0], 7)


class WorkerConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_scheduler_closes_failed_round_connections_and_reopens_for_next_round(self):
        with tempfile.TemporaryDirectory() as directory:
            repository = SqliteUserRepository(str(Path(directory) / "worker.db"))
            scheduler = TaskScheduler(max_workers=1)
            scheduler.start()
            try:
                def initialize():
                    connection = repository._get_connection()
                    with connection:
                        connection.execute("CREATE TABLE values_table(value INTEGER)")
                    return connection

                connection = await scheduler.run_sync(initialize)
                self.assertTrue(connection.closed)

                def fail():
                    connection = repository._get_connection()
                    connection.execute("INSERT INTO values_table VALUES (1)")
                    raise RuntimeError("injected worker failure")

                with self.assertRaises(RuntimeError):
                    await scheduler.run_sync(fail)
                count = await scheduler.run_sync(
                    lambda: repository._get_connection().execute("SELECT COUNT(*) FROM values_table").fetchone()[0],
                )
                self.assertEqual(count, 0)
            finally:
                await scheduler.stop()
