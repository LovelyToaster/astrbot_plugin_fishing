import importlib
import ast
import asyncio
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

from core.services.daily_activity_service import DailyActivityService, record_event


class DailyActivityTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix='.db')
        os.close(fd)
        self.addCleanup(lambda: os.remove(self.path))
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute('CREATE TABLE users (user_id TEXT PRIMARY KEY, is_ai INTEGER, coins INTEGER, premium_currency INTEGER, max_coins INTEGER)')
            conn.execute("INSERT INTO users VALUES ('u',0,0,0,0)")
            conn.execute("INSERT INTO users VALUES ('ai',1,0,0,0)")
            conn.execute('CREATE TABLE achievement_counters (user_id TEXT, metric TEXT, value INTEGER, PRIMARY KEY(user_id, metric))')
            importlib.import_module('core.database.migrations.075_add_daily_activity').up(conn.cursor())
        self.service = DailyActivityService(self.path)
        self.day = '2026-11-05'

    def event(self, metric, event_id, amount=1, user='u'):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            return record_event(conn, user, self.day, metric, event_id, amount)

    def test_deduplication_thresholds_and_rollback(self):
        self.assertTrue(self.event('fishing', 'a', 49))
        self.assertFalse(self.event('fishing', 'a', 49))
        self.assertFalse(self.event('fishing', 'ai-event', user='ai'))
        with closing(sqlite3.connect(self.path)) as conn, conn:
            record_event(conn, 'u', self.day, 'fishing', 'rolled-back', 1)
            conn.rollback()
        self.assertEqual(self.service.view('u', self.day)['points'], 0)
        self.event('fishing', 'b', 101)
        state = self.service.view('u', self.day)
        self.assertEqual(state['points'], 40)
        self.assertEqual(state['values']['fishing'], 150)

    def test_concurrent_claims_pay_once_and_notice_is_deduplicated(self):
        for metric, count in [('signin', 1), ('fishing', 150), ('fish_sold', 100), ('wheel', 1)]:
            self.event(metric, metric, count)
        with patch('core.services.daily_activity_service.get_today') as today:
            today.return_value.isoformat.return_value = self.day
            with ThreadPoolExecutor(max_workers=4) as executor:
                results = list(executor.map(lambda _: self.service.claim('u'), range(4)))
        self.assertEqual(sum(result['coins'] for result in results), 20000)
        self.assertEqual(sum(result['premium_currency'] for result in results), 6)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            self.assertEqual(conn.execute('SELECT coins,premium_currency FROM users WHERE user_id=?', ('u',)).fetchone(), (20000, 6))
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM daily_activity_notices').fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT value FROM achievement_counters WHERE user_id='u' AND metric='daily_activity_completed'").fetchone()[0], 1)

    def test_gacha_is_not_an_activity(self):
        with self.assertRaises(ValueError):
            self.event('gacha', 'draw')
        state = self.service.view('u', self.day)
        self.assertEqual(state['points'], 0)
        self.assertNotIn('gacha', [task[1] for task in state['snapshot']['tasks']])

    def test_daily_completion_counts_once_per_date_and_backfill_is_idempotent(self):
        for day in (self.day, '2026-11-06'):
            with closing(sqlite3.connect(self.path)) as conn, conn:
                for metric, count in [('signin', 1), ('fishing', 150), ('fish_sold', 100), ('wheel', 1)]:
                    record_event(conn, 'u', day, metric, day + ':' + metric, count)
                record_event(conn, 'u', day, 'deep_sea', day + ':extra', 1)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            row = conn.execute("SELECT value FROM achievement_counters WHERE user_id='u' AND metric='daily_activity_completed'").fetchone()
            self.assertEqual(row[0], 2)
            conn.execute("DELETE FROM achievement_counters WHERE user_id='u' AND metric='daily_activity_completed'")
            migration = importlib.import_module('core.database.migrations.077_backfill_daily_activity_achievements')
            migration.up(conn.cursor())
            migration.up(conn.cursor())
            self.assertEqual(conn.execute("SELECT value FROM achievement_counters WHERE user_id='u' AND metric='daily_activity_completed'").fetchone()[0], 2)

    def test_completion_counter_rolls_back_with_progress(self):
        for metric, count in [('signin', 1), ('fishing', 150), ('fish_sold', 100)]:
            self.event(metric, metric, count)
        with closing(sqlite3.connect(self.path)) as conn:
            record_event(conn, 'u', self.day, 'wheel', 'wheel', 1)
            conn.rollback()
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertIsNone(conn.execute("SELECT value FROM achievement_counters WHERE user_id='u' AND metric='daily_activity_completed'").fetchone())
        self.assertEqual(self.service.view('u', self.day)['points'], 80)

    def test_notice_targets_saved_session_and_expires_at_day_end(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute('CREATE TABLE achievement_user_sessions (user_id TEXT PRIMARY KEY, origin TEXT, platform_user_id TEXT)')
            conn.execute("INSERT INTO achievement_user_sessions VALUES ('u', 'group-origin', 'platform-user')")
        for metric, count in [('signin', 1), ('fishing', 150), ('fish_sold', 100), ('wheel', 1)]:
            self.event(metric, metric, count)
        with patch('core.services.daily_activity_service.get_today') as today:
            today.return_value.isoformat.return_value = self.day
            self.assertEqual(self.service.pending_notices(), [('u', self.day, 'group-origin', 'platform-user')])
            today.return_value.isoformat.return_value = '2026-11-06'
            self.assertEqual(self.service.pending_notices(), [])
            today.return_value.isoformat.return_value = self.day
            self.service.mark_notice_sent('u', self.day)
            self.assertEqual(self.service.pending_notices(), [])

    def test_notice_scheduler_mentions_player_and_acknowledges(self):
        tree = ast.parse((Path(__file__).parents[1] / 'main.py').read_text(encoding='utf-8'))
        plugin = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'FishingPlugin')
        method = next(node for node in plugin.body if isinstance(node, ast.AsyncFunctionDef) and node.name == '_daily_activity_notice_scheduler')
        module = ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[]))

        class Chain:
            def __init__(self):
                self.chain = []
            def message(self, text):
                self.chain.append(text)
                return self

        async def stop(_):
            raise asyncio.CancelledError()

        sent, acknowledged = [], []
        async def send(origin, chain):
            sent.append((origin, chain.chain))
            return True

        service = SimpleNamespace(
            prune_old_history=lambda: None,
            pending_notices=lambda: [('u', self.day, 'group', 'player')],
            mark_notice_sent=lambda user, date: acknowledged.append((user, date)),
        )
        owner = SimpleNamespace(daily_activity_enabled=True, daily_activity_service=service,
                                context=SimpleNamespace(send_message=send))
        namespace = {'asyncio': SimpleNamespace(sleep=stop), 'MessageChain': Chain,
                     'Comp': SimpleNamespace(At=lambda qq: ('at', qq)),
                     'get_now': lambda: SimpleNamespace(date=lambda: self.day),
                     'logger': SimpleNamespace(warning=lambda *args: None)}
        exec(compile(module, 'main.py', 'exec'), namespace)
        with self.assertRaises(asyncio.CancelledError):
            namespace['_daily_activity_notice_scheduler'](owner).send(None)
        self.assertEqual(sent[0][0], 'group')
        self.assertEqual(sent[0][1][0], ('at', 'player'))
        self.assertIn('/日常 领取', sent[0][1][1])
        self.assertEqual(acknowledged, [('u', self.day)])
