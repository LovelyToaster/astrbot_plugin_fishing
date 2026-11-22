"""Exercise the real async notification method without starting AstrBot."""

import ast
import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
import unittest


async def run_sync(callback, *args):
    return await asyncio.to_thread(callback, *args)


class Chain:
    def __init__(self):
        self.chain = []

    def message(self, text):
        self.chain.append(text)
        return self

    def file_image(self, path):
        self.chain.append(('image', path))
        return self


class FakeRepo:
    def __init__(self):
        self.rows = [dict(achievement_id=1, achievement_name='新手钓手', amount=2),
                     dict(achievement_id=2, achievement_name='小有所成', amount=5)]
        self.sent = []

    def pending_achievement_notifications(self, user_id):
        return {'origin': 'group', 'platform_user_id': user_id}, self.rows

    def mark_achievement_notifications_sent(self, user_id, ids):
        self.sent.append((user_id, ids))
        self.rows = []


def load_send_method(draw=None):
    tree = ast.parse((Path(__file__).parents[1] / 'main.py').read_text(encoding='utf-8'))
    cls = next(item for item in tree.body if isinstance(item, ast.ClassDef) and item.name == 'FishingPlugin')
    method = next(item for item in cls.body if isinstance(item, ast.AsyncFunctionDef) and item.name == '_send_achievement_notice')
    module = ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[]))
    namespace = {'asyncio': asyncio, 'os': os, 'uuid4': lambda: SimpleNamespace(hex='test'),
                 'draw_achievement_completion': draw or (lambda rows, path: None), 'MessageChain': Chain,
                 'Comp': SimpleNamespace(At=lambda qq: ('at', qq)),
                 'logger': SimpleNamespace(warning=lambda *args, **kwargs: None)}
    exec(compile(module, 'main.py', 'exec'), namespace)
    return namespace['_send_achievement_notice']


class AchievementNoticeTests(unittest.IsolatedAsyncioTestCase):
    async def test_at_and_batch_then_acknowledge(self):
        sent = []

        async def send(origin, chain):
            sent.append((origin, chain.chain))
            return True

        repo = FakeRepo()
        owner = SimpleNamespace(achievement_repo=repo, context=SimpleNamespace(send_message=send),
                                _achievement_notice_locks={}, _scheduler=SimpleNamespace(run_sync=run_sync), tmp_dir='tmp',
                                achievement_service=SimpleNamespace(achievements=[]))
        await load_send_method()(owner, 'player')
        self.assertEqual(sent[0][1][0], ('at', 'player'))
        self.assertEqual(sent[0][1][1][0], 'image')
        self.assertEqual(repo.sent, [('player', [1, 2])])

    async def test_failed_send_remains_pending(self):
        async def send(origin, chain):
            return False

        repo = FakeRepo()
        owner = SimpleNamespace(achievement_repo=repo, context=SimpleNamespace(send_message=send),
                                _achievement_notice_locks={}, _scheduler=SimpleNamespace(run_sync=run_sync), tmp_dir='tmp',
                                achievement_service=SimpleNamespace(achievements=[]))
        await load_send_method()(owner, 'player')
        self.assertFalse(repo.sent)
        self.assertEqual(len(repo.rows), 2)

    async def test_image_generation_failure_falls_back_to_text(self):
        sent = []

        async def send(origin, chain):
            sent.append(chain.chain)
            return True

        def fail(rows, path):
            raise OSError('image failed')

        repo = FakeRepo()
        owner = SimpleNamespace(achievement_repo=repo, context=SimpleNamespace(send_message=send),
                                _achievement_notice_locks={}, _scheduler=SimpleNamespace(run_sync=run_sync), tmp_dir='tmp',
                                achievement_service=SimpleNamespace(achievements=[]))
        await load_send_method(fail)(owner, 'player')
        self.assertEqual(sent[0][0], ('at', 'player'))
        self.assertIn('合计：7 高级货币', sent[0][1])
        self.assertEqual(repo.sent, [('player', [1, 2])])

    async def test_simultaneous_notifications_send_batch_once(self):
        sent = []

        async def send(origin, chain):
            sent.append(chain.chain)
            await asyncio.sleep(0)
            return True

        repo = FakeRepo()
        owner = SimpleNamespace(achievement_repo=repo, context=SimpleNamespace(send_message=send),
                                _achievement_notice_locks={}, _scheduler=SimpleNamespace(run_sync=run_sync), tmp_dir='tmp',
                                achievement_service=SimpleNamespace(achievements=[]))
        method = load_send_method()
        await asyncio.gather(method(owner, 'player'), method(owner, 'player'))
        self.assertEqual(len(sent), 1)
        self.assertEqual(repo.sent, [('player', [1, 2])])


if __name__ == '__main__':
    unittest.main()
