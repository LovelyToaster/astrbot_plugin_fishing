import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from functools import partial
from threading import Event
from typing import Awaitable, Callable, Dict, Hashable, NamedTuple, Optional

from astrbot.api import logger

from .utils import get_now
from .database.connections import close_thread_connections


def latest_calendar_slot(now, at, weekday=None):
    """Return the most recent daily or weekly occurrence in the given clock."""
    slot = now.replace(hour=at.hour, minute=at.minute, second=0, microsecond=0)
    if weekday is None:
        return slot - timedelta(days=1) if slot > now else slot
    slot -= timedelta(days=(now.isoweekday() - weekday) % 7)
    return slot - timedelta(days=7) if slot > now else slot


class IntervalJob(NamedTuple):
    delay: float
    initial_delay: float
    retry_delay: float
    callback: Callable[[], Awaitable[None]]


class OneShotTimers:
    """Replace waiting callbacks by key while retaining running callbacks for shutdown."""

    def __init__(self):
        self._waiting: Dict[Hashable, asyncio.Task] = {}
        self._wake: Dict[Hashable, asyncio.Event] = {}
        self._tasks = set()
        self._draining = False

    def replace(self, key, delay, callback, *args):
        self.cancel(key)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + delay
        wake = asyncio.Event()

        async def run():
            task = asyncio.current_task()
            remaining = deadline - loop.time()
            if remaining > 0 and not self._draining:
                try:
                    await asyncio.wait_for(wake.wait(), timeout=remaining)
                except asyncio.TimeoutError:
                    pass
            if self._waiting.get(key) is not task:
                return
            self._waiting.pop(key)
            self._wake.pop(key)
            try:
                await callback(*args)
            except Exception:
                logger.error(f"倒计时 {key} 执行失败", exc_info=True)

        task = loop.create_task(run())
        self._waiting[key] = task
        self._wake[key] = wake
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def cancel(self, key):
        task = self._waiting.pop(key, None)
        if task is not None:
            self._wake.pop(key)
            task.cancel()

    def begin_draining(self):
        """Wake current timers and let timers created by the remaining turns run immediately."""
        self._draining = True
        for wake in self._wake.values():
            wake.set()

    async def drain(self, timeout=10):
        deadline = asyncio.get_running_loop().time() + timeout
        while self._tasks:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return False
            done, _ = await asyncio.wait(self._tasks, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)
            self._tasks.difference_update(done)
        return True


class TaskScheduler:
    """Manage the lifetime of one plugin instance's background jobs."""

    def __init__(self, max_workers: int = 2, clock=get_now, max_io_workers: int = 2):
        if max_workers < 1 or max_io_workers < 1:
            raise ValueError("后台线程数必须大于零")
        self._jobs: Dict[str, IntervalJob] = {}
        self._tasks: Dict[str, asyncio.Task] = {}
        self._immediate_tasks = {}
        self._pending_requests = {}
        self._max_workers = max_workers
        self._max_io_workers = max_io_workers
        self._io_executor = None
        self._executor: Optional[ThreadPoolExecutor] = None
        self._stopping: Optional[asyncio.Event] = None
        self._worker_stop = Event()
        self._clock = clock
        self.timers = OneShotTimers()

    def register_calendar(
        self, name, latest_due, callback, *, window=None, retry_delay=20,
        clock=None, include_current=True,
    ):
        """Run the current wall-clock slot once, optionally within a grace window."""
        last_completed = None
        clock = self._clock if clock is None else clock

        async def check_slot():
            nonlocal last_completed
            now = clock()
            slot = latest_due(now)
            if slot is None or slot > now or (last_completed is not None and slot <= last_completed):
                return
            if last_completed is None and not include_current:
                last_completed = slot
                return
            if window is not None and now - slot >= window:
                return
            await callback(slot)
            last_completed = slot

        self.register_interval(name, 20, check_slot, retry_delay=retry_delay)

    def register_sync_calendar(self, name, latest_due, callback, **timing):
        def run_slot(slot):
            if not self._worker_stop.is_set():
                callback(slot, self._worker_stop.is_set)

        async def run(slot):
            await self.run_sync(run_slot, slot)

        self.register_calendar(name, latest_due, run, **timing)

    def register_sync_interval(self, name, delay, callback, **timing):
        """Run a synchronous round with a cooperative stop check."""
        def run_round():
            if not self._worker_stop.is_set():
                callback(self._worker_stop.is_set)

        self.register_interval(name, delay, partial(self.run_sync, run_round), **timing)

    def register_interval(self, name, delay, callback, *, initial_delay=0, retry_delay=None):
        if self._stopping is not None:
            raise RuntimeError("Register jobs before starting the scheduler")
        if name in self._jobs:
            raise ValueError(f"Duplicate job: {name}")
        retry_delay = delay if retry_delay is None else retry_delay
        if delay <= 0 or initial_delay < 0 or retry_delay <= 0:
            raise ValueError("Invalid job delay")
        self._jobs[name] = IntervalJob(delay, initial_delay, retry_delay, callback)

    def start(self):
        if self._stopping is not None:
            if self._stopping.is_set():
                raise RuntimeError("Scheduler is stopping")
            return
        loop = asyncio.get_running_loop()
        self._worker_stop.clear()
        self._stopping = asyncio.Event()
        try:
            self._executor = ThreadPoolExecutor(
                max_workers=self._max_workers, thread_name_prefix="fishing-job",
            )
            self._io_executor = ThreadPoolExecutor(
                max_workers=self._max_io_workers, thread_name_prefix="fishing-io",
            )
            for name, job in self._jobs.items():
                coroutine = self._run_interval(name, job)
                try:
                    task = loop.create_task(coroutine, name=f"fishing:{name}")
                except BaseException:
                    coroutine.close()
                    raise
                self._tasks[name] = task
                task.add_done_callback(self._finish_stop)
        except BaseException:
            self._stopping.set()
            self._worker_stop.set()
            for task in self._tasks.values():
                task.cancel()
            self._tasks.clear()
            for executor in (self._executor, self._io_executor):
                if executor is not None:
                    executor.shutdown(wait=False)
            self._executor = self._io_executor = None
            self._stopping = None
            raise

    def submit_coalesced(self, key, callback, *args):
        """在事件循环中提交即时任务，同一键的排队请求合并为最新一次。"""
        if self._stopping is None or self._stopping.is_set():
            return False
        self._pending_requests[key] = (callback, args)
        if key in self._immediate_tasks:
            return True

        async def run():
            while key in self._pending_requests and not self._stopping.is_set():
                action, arguments = self._pending_requests.pop(key)
                try:
                    await action(*arguments)
                except Exception:
                    logger.error(f"即时任务 {key} 执行失败，将由后台兜底", exc_info=True)

        task = asyncio.get_running_loop().create_task(run(), name=f"fishing:{key}")
        self._immediate_tasks[key] = task

        def finished(completed):
            if self._immediate_tasks.get(key) is completed:
                self._immediate_tasks.pop(key)
                self._pending_requests.pop(key, None)
            self._finish_stop()

        task.add_done_callback(finished)
        return True

    async def _run_in_pool(self, executor, callback, args):
        if executor is None:
            raise RuntimeError("Scheduler is stopped")
        loop = asyncio.get_running_loop()
        def run():
            try:
                return callback(*args)
            finally:
                close_thread_connections()
        return await loop.run_in_executor(executor, run)

    async def run_sync(self, callback, *args):
        return await self._run_in_pool(self._executor, callback, args)

    async def run_io(self, callback, *args):
        """外部 I/O 使用独立的有限线程池，不占用金融结算工作线程。"""
        return await self._run_in_pool(self._io_executor, callback, args)

    async def _run_interval(self, name, job):
        delay = job.initial_delay
        while not self._stopping.is_set():
            if delay:
                try:
                    await asyncio.wait_for(self._stopping.wait(), timeout=delay)
                    return
                except asyncio.TimeoutError:
                    pass
            if self._stopping.is_set():
                return
            try:
                await job.callback()
                delay = job.delay
            except Exception:
                logger.error(f"后台任务 {name} 执行失败，将重试", exc_info=True)
                delay = job.retry_delay

    def _finish_stop(self, _task=None):
        if self._stopping is None or not self._stopping.is_set():
            return
        if any(not task.done() for task in (*self._tasks.values(), *self._immediate_tasks.values())):
            return
        self._executor.shutdown(wait=False)
        self._io_executor.shutdown(wait=False)
        self._executor = None
        self._io_executor = None
        self._stopping = None
        self._tasks.clear()
        self._pending_requests.clear()
        self._immediate_tasks.clear()

    async def stop(self, timeout: float = 10):
        """Stop scheduling and return the names of jobs still running at timeout."""
        if self._stopping is None:
            return ()
        self._stopping.set()
        self._worker_stop.set()
        tasks = (*self._tasks.items(), *((str(key), task) for key, task in self._immediate_tasks.items()))
        if tasks:
            await asyncio.wait([task for _, task in tasks], timeout=timeout)
        running = tuple(name for name, task in tasks if not task.done())
        self._finish_stop()
        return running
