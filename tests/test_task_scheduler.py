import asyncio
import logging
import sys
import threading
import types
import unittest
from datetime import datetime, time, timedelta, timezone

if "astrbot.api" not in sys.modules:
    astrbot = sys.modules.setdefault("astrbot", types.ModuleType("astrbot"))
    api = types.ModuleType("astrbot.api")
    api.logger = logging.getLogger(__name__)
    astrbot.api = sys.modules["astrbot.api"] = api

from core.scheduling import TaskScheduler, latest_calendar_slot


class TaskSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_io_pool_does_not_block_asset_workers_and_is_waited_on_shutdown(self):
        scheduler = TaskScheduler(max_workers=1, max_io_workers=1)
        scheduler.start()
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release = threading.Event()

        def upload():
            loop.call_soon_threadsafe(started.set)
            release.wait(3)

        scheduler.submit_coalesced("upload", scheduler.run_io, upload)
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            self.assertEqual(await asyncio.wait_for(scheduler.run_sync(lambda: 42), timeout=1), 42)
            self.assertEqual(await scheduler.stop(timeout=0), ("upload",))
        finally:
            release.set()
            self.assertEqual(await scheduler.stop(timeout=1), ())
        self.assertIsNone(scheduler._io_executor)

    async def test_immediate_requests_coalesce_and_shutdown_waits_for_running_check(self):
        scheduler = TaskScheduler()
        scheduler.start()
        started, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def check(value):
            calls.append(value)
            if len(calls) == 1:
                started.set()
                await release.wait()

        self.assertTrue(scheduler.submit_coalesced("user", check, 1))
        await started.wait()
        scheduler.submit_coalesced("user", check, 2)
        scheduler.submit_coalesced("user", check, 3)
        release.set()
        await scheduler._immediate_tasks["user"]
        self.assertEqual(calls, [1, 3])
        await scheduler.stop()
        self.assertFalse(scheduler.submit_coalesced("user", check, 4))

    async def test_stop_tracks_immediate_worker_and_discards_queued_recheck(self):
        scheduler = TaskScheduler()
        scheduler.start()
        started, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def check(value):
            calls.append(value)
            started.set()
            await release.wait()

        scheduler.submit_coalesced("user", check, 1)
        await started.wait()
        scheduler.submit_coalesced("user", check, 2)
        self.assertEqual(await scheduler.stop(timeout=0), ("user",))
        self.assertFalse(scheduler.submit_coalesced("other", check, 3))
        release.set()
        await scheduler._immediate_tasks["user"]
        await asyncio.sleep(0)
        self.assertEqual(calls, [1])
        self.assertIsNone(scheduler._executor)

    async def test_calendar_checks_window_and_ignores_older_slots_after_clock_rollback(self):
        due = datetime(2026, 11, 8, 22, tzinfo=timezone.utc)
        now = due - timedelta(seconds=1)
        scheduler = TaskScheduler(clock=lambda: now)
        runs = []

        async def report(slot):
            runs.append(slot)

        scheduler.register_calendar(
            "report", lambda clock: latest_calendar_slot(clock, time(22), weekday=7),
            report, window=timedelta(minutes=1),
        )
        check = scheduler._jobs["report"].callback
        await check()
        self.assertEqual(runs, [])
        now = due + timedelta(seconds=59)
        await check()
        await check()
        now = due - timedelta(days=7)
        await check()
        now = due + timedelta(days=7, minutes=1)
        await check()
        self.assertEqual(runs, [due])

    async def test_calendar_retries_failed_slot_without_replaying_earlier_periods(self):
        due = datetime(2026, 11, 8, 6, tzinfo=timezone.utc)
        now = due + timedelta(hours=4)
        scheduler = TaskScheduler(clock=lambda: now)
        attempts = []

        async def settle(slot):
            attempts.append(slot)
            if len(attempts) == 1:
                raise RuntimeError("injected failure")

        scheduler.register_calendar("tax", lambda clock: latest_calendar_slot(clock, time(6)), settle)
        check = scheduler._jobs["tax"].callback
        with self.assertRaises(RuntimeError):
            await check()
        await check()
        await check()
        self.assertEqual(attempts, [due, due])

    async def test_calendar_can_start_from_next_slot(self):
        due = datetime(2026, 11, 8, 6)
        now = due + timedelta(hours=4)
        scheduler = TaskScheduler()
        runs = []

        async def settle(slot):
            runs.append(slot)

        scheduler.register_calendar(
            "interest", lambda clock: latest_calendar_slot(clock, time(6)),
            settle, clock=lambda: now, include_current=False,
        )
        check = scheduler._jobs["interest"].callback
        await check()
        self.assertEqual(runs, [])
        now = due + timedelta(days=2)
        await check()
        self.assertEqual(runs, [now])

    async def test_delayed_job_is_cancelled_without_running(self):
        scheduler = TaskScheduler()

        async def job():
            self.fail("Delayed job should not start")

        scheduler.register_interval("cleanup", 3600, job, initial_delay=3600)
        scheduler.start()
        scheduler.start()
        self.assertEqual(await scheduler.stop(timeout=1), ())

    async def test_job_retries_after_an_error(self):
        scheduler = TaskScheduler()
        retried = asyncio.Event()
        calls = 0

        async def job():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError("injected failure")
            retried.set()

        scheduler.register_interval("retry", 3600, job, retry_delay=0.001)
        scheduler.start()
        try:
            await asyncio.wait_for(retried.wait(), timeout=1)
        finally:
            self.assertEqual(await scheduler.stop(timeout=1), ())
        self.assertEqual(calls, 2)

    async def test_shutdown_tracks_running_worker_and_prevents_replacement(self):
        scheduler = TaskScheduler(max_workers=1)
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()

        def worker():
            loop.call_soon_threadsafe(started.set)
            release.wait(3)

        async def job():
            await scheduler.run_sync(worker)

        scheduler.register_interval("worker", 3600, job)
        scheduler.start()
        try:
            await asyncio.wait_for(started.wait(), timeout=1)
            self.assertEqual(await scheduler.stop(timeout=0), ("worker",))
            with self.assertRaises(RuntimeError):
                scheduler.start()
        finally:
            release.set()
            self.assertEqual(await scheduler.stop(timeout=1), ())
        scheduler.start()
        self.assertEqual(await scheduler.stop(timeout=1), ())

    async def test_shutdown_skips_queued_round_and_signals_active_round(self):
        scheduler = TaskScheduler(max_workers=1)
        running = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        results = []

        def active(should_stop):
            loop.call_soon_threadsafe(running.set)
            release.wait(3)
            results.append(should_stop())

        def queued(_should_stop):
            results.append("queued round ran")

        scheduler.register_sync_interval("active", 3600, active)
        scheduler.register_sync_interval("queued", 3600, queued)
        scheduler.start()
        try:
            await asyncio.wait_for(running.wait(), timeout=1)
            self.assertEqual(await scheduler.stop(timeout=0), ("active", "queued"))
        finally:
            release.set()
            self.assertEqual(await scheduler.stop(timeout=1), ())
        self.assertEqual(results, [True])
