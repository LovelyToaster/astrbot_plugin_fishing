import ast
import logging
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, patch


def load_delivery_methods():
    source = (Path(__file__).parents[1] / 'main.py').read_text(encoding='utf-8')
    plugin = next(node for node in ast.parse(source).body
                  if isinstance(node, ast.ClassDef) and node.name == 'FishingPlugin')
    names = ('_send_initiative_image', '_send_sicbo_announcement')
    methods = [node for node in plugin.body if isinstance(node, ast.AsyncFunctionDef) and node.name in names]
    namespace = {
        '__package__': 'game_image_test',
        'logger': logging.getLogger(__name__),
        'MessageChain': lambda: SimpleNamespace(file_image=lambda path: ('image', path)),
    }
    module = ast.fix_missing_locations(ast.Module(body=methods, type_ignores=[]))
    exec(compile(module, 'main.py', 'exec'), namespace)
    return tuple(namespace[name] for name in names)


class GameImageDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_image_send_returns_false_when_platform_rejects_it(self):
        send_image, _ = load_delivery_methods()
        send = AsyncMock(return_value=False)
        owner = SimpleNamespace(context=SimpleNamespace(send_message=send))
        session = {'unified_msg_origin': 'test-group'}
        self.assertFalse(await send_image(owner, session, 'result.png'))
        send.assert_awaited_once_with('test-group', ('image', 'result.png'))
        send.return_value = None
        self.assertTrue(await send_image(owner, session, 'result.png'))

    async def test_sicbo_rejected_image_uses_settlement_text(self):
        _, announce = load_delivery_methods()
        rendering = ModuleType('game_image_test.draw.sicbo')
        rendering.draw_sicbo_result = lambda *args: object()
        rendering.save_image_to_temp = lambda *args: 'result.png'
        owner = SimpleNamespace(
            sicbo_service=SimpleNamespace(is_image_mode=lambda: True), data_dir='tmp',
            _send_initiative_image=AsyncMock(return_value=False),
            _send_initiative_message=AsyncMock(return_value=True),
        )
        session = {'unified_msg_origin': 'test-group'}
        result = {'success': True, 'dice': [2, 2, 2], 'message': '骰宝已开奖。'}
        with patch.dict(sys.modules, {rendering.__name__: rendering}):
            await announce(owner, session, result)
        owner._send_initiative_image.assert_awaited_once_with(session, 'result.png')
        owner._send_initiative_message.assert_awaited_once_with(session, result['message'])
