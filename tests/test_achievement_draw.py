import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw
from draw.achievement import (
    _progress, achievement_sort_key, draw_achievement_detail, draw_achievement_overview, draw_achievement_page,
    format_achievement_number, format_achievement_description, draw_achievement_completion,
)


class AchievementDrawTests(unittest.TestCase):
    def test_progress_handles_weight_boolean_and_missing(self):
        self.assertEqual(_progress({'id': 30, 'progress': 5000000, 'target': 10000000}), (0.5, '5000 / 1万'))
        self.assertEqual(_progress({'progress': 0, 'target': True}), (0.0, '0 / 1'))
        self.assertEqual(_progress({'progress': None, 'target': 10}), (0.0, '暂无记录'))

    def test_numbers_do_not_use_scientific_notation(self):
        self.assertEqual(_progress({'progress': 840000, 'target': 1000000}), (0.84, '84万 / 100万'))
        self.assertEqual(format_achievement_number(239118), '23.9万')
        self.assertEqual(format_achievement_number(9.257168939702131), '9.3')
        self.assertEqual(format_achievement_number(100000000), '1亿')
        self.assertEqual(format_achievement_number(123456), '12.3万')
        self.assertEqual(format_achievement_number(0.002), '0')
        self.assertEqual(format_achievement_number(10.0), '10')
        self.assertEqual(format_achievement_number(10.05), '10.1')
        self.assertEqual(format_achievement_description('累计收益达到100000000金币'), '累计收益达到1亿金币')

    def test_views_render_and_hidden_details_are_not_exposed(self):
        hidden = {'id': 39, 'name': '不应显示的名字', 'description': '不应显示的条件',
                  'category': '趣味', 'progress': None, 'target': 0.002,
                  'completed_at': None, 'premium_reward': 3, 'hidden': True}
        known = {'id': 2, 'name': '钓鱼达人', 'description': '钓到100条鱼',
                 'category': '钓鱼', 'progress': 90, 'target': 100,
                 'completed_at': None, 'premium_reward': 2, 'hidden': False}
        text_calls = []
        original = ImageDraw.ImageDraw.text

        def capture(draw, xy, text, *args, **kwargs):
            text_calls.append(str(text))
            return original(draw, xy, text, *args, **kwargs)

        with tempfile.TemporaryDirectory() as temp, patch.object(ImageDraw.ImageDraw, 'text', capture):
            paths = [str(Path(temp) / name) for name in ('summary.png', 'page.png', 'detail.png')]
            draw_achievement_overview([known, hidden], paths[0])
            draw_achievement_page([known, hidden], '成就', '1 / 1', paths[1])
            draw_achievement_detail(hidden, paths[2])
            for path in paths:
                with Image.open(path) as image:
                    self.assertEqual(image.width, 800)
            self.assertIn('#2', text_calls)
            self.assertNotIn(hidden['name'], text_calls)
            self.assertNotIn(hidden['description'], text_calls)

    def test_detail_wraps_long_description(self):
        item = {'id': 2, 'name': '成就', 'description': '很长的说明' * 30, 'progress': 0,
                'target': 1, 'premium_reward': 2}
        with tempfile.TemporaryDirectory() as temp:
            path = str(Path(temp) / 'detail.png')
            draw_achievement_detail(item, path)
            with Image.open(path) as image:
                self.assertGreater(image.height, 435)

    def test_completion_card_displays_each_reward_and_total(self):
        items = [{'achievement_name': '百竿不空', 'description': '累计钓到1000条鱼', 'amount': 3},
                 {'achievement_name': '垂钓之路', 'description': '累计钓到10000条鱼', 'amount': 5}]
        text_calls = []
        original = ImageDraw.ImageDraw.text

        def capture(draw, xy, text, *args, **kwargs):
            text_calls.append(str(text))
            return original(draw, xy, text, *args, **kwargs)

        with tempfile.TemporaryDirectory() as temp, patch.object(ImageDraw.ImageDraw, 'text', capture):
            path = str(Path(temp) / 'completion.png')
            draw_achievement_completion(items, path)
            with Image.open(path) as image:
                self.assertEqual(image.width, 800)
        self.assertIn('百竿不空', text_calls)
        self.assertIn('累计钓到1万条鱼', text_calls)
        self.assertIn('8 高级货币', text_calls)

    def test_legacy_and_new_stages_sort_by_route_and_target(self):
        items = [{'id': 4, 'target': 10000}, {'id': 100, 'target': 10},
                 {'id': 1, 'target': 1}, {'id': 2, 'target': 100},
                 {'id': 30, 'target': 10000000}, {'id': 108, 'target': 1000}]
        self.assertEqual([item['id'] for item in sorted(items, key=achievement_sort_key)],
                         [1, 100, 2, 4, 108, 30])

    def test_overview_aligns_category_count_and_shows_task(self):
        item = {'id': 2, 'name': '小有所成', 'description': '累计钓到100条鱼',
                'category': '钓鱼', 'progress': 84, 'target': 100, 'completed_at': None}
        calls = []
        original = ImageDraw.ImageDraw.text

        def capture(draw, xy, text, *args, **kwargs):
            calls.append((draw, xy, str(text), kwargs.get('font')))
            return original(draw, xy, text, *args, **kwargs)

        with tempfile.TemporaryDirectory() as temp, patch.object(ImageDraw.ImageDraw, 'text', capture):
            draw_achievement_overview([item], str(Path(temp) / 'overview.png'))
        self.assertIn('累计钓到100条鱼', [entry[2] for entry in calls])
        draw, xy, text, font = next(entry for entry in calls if entry[2] == '0 / 1' and entry[1][1] == 246)
        self.assertAlmostEqual(xy[0] + draw.textlength(text, font=font), 30 + 360 - 17)


if __name__ == '__main__':
    unittest.main()
