"""执行主类真实生命周期方法，框架边界使用替身，不启动线上插件。"""

import ast
import asyncio
import logging
import tempfile
import threading
import unittest
from functools import wraps
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from core.database.connections import close_thread_connections, open_database_connection
from core.scheduling import TaskScheduler


def load_lifecycle():
    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text(encoding="utf-8"))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "FishingPlugin")
    methods = [node for node in owner.body if isinstance(node, ast.AsyncFunctionDef)
               and node.name in ("initialize", "terminate")]
    wrapper = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                   and node.name == "_close_connections_on_init_failure")
    namespace = {"asyncio": asyncio, "logger": logging.getLogger(__name__),
                 "close_thread_connections": close_thread_connections, "wraps": wraps}
    exec(compile(ast.Module(body=[wrapper, *methods], type_ignores=[]), "main.py", "exec"), namespace)
    return namespace


class PluginLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_initialize_starts_once_and_terminate_drains_timers_and_web(self):
        namespace = load_lifecycle()
        scheduler = TaskScheduler()

        async def idle():
            pass

        scheduler.register_interval("idle", 3600, idle, initial_delay=3600)
        broadcast = SimpleNamespace(attach_timers=Mock(), flush=Mock())
        web_finished = []

        async def web():
            try:
                await asyncio.Future()
            finally:
                web_finished.append(True)

        owner = SimpleNamespace(
            _scheduler=scheduler, _terminating=False,
            ai_player_service=SimpleNamespace(broadcast=broadcast),
            sicbo_service=SimpleNamespace(accepting_actions=True, games={}),
            blackjack_service=SimpleNamespace(accepting_actions=True, games={}),
            _ai_broadcast_lock=threading.Lock(), _ai_broadcast_futures=set(),
            web_admin_task=asyncio.create_task(web()),
        )
        await asyncio.sleep(0)
        await namespace["initialize"](owner)
        first = scheduler._tasks["idle"]
        await namespace["initialize"](owner)
        self.assertIs(scheduler._tasks["idle"], first)
        callbacks = []

        async def settle():
            callbacks.append(True)

        scheduler.timers.replace("game", 3600, settle)
        await namespace["terminate"](owner)
        self.assertEqual(callbacks, [True])
        self.assertEqual(web_finished, [True])
        self.assertTrue(owner.web_admin_task.cancelled())
        self.assertFalse(owner.sicbo_service.accepting_actions)
        self.assertFalse(owner.blackjack_service.accepting_actions)
        self.assertIsNone(scheduler._executor)
        self.assertIsNone(scheduler._io_executor)
        broadcast.flush.assert_called_once()

    async def test_failed_constructor_releases_connections_and_rolls_back_uncommitted_work(self):
        namespace = load_lifecycle()
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "initialize.db")
            connections = []

            @namespace["_close_connections_on_init_failure"]
            def initialize(owner):
                conn = open_database_connection(path)
                connections.append(conn)
                conn.execute("CREATE TABLE probe(value INTEGER)")
                conn.execute("INSERT INTO probe VALUES (1)")
                raise RuntimeError("injected initialize failure")

            with self.assertRaises(RuntimeError):
                initialize(SimpleNamespace())
            self.assertTrue(connections[0].closed)
            conn = open_database_connection(path)
            try:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM probe").fetchone()[0], 0)
            finally:
                conn.close()
