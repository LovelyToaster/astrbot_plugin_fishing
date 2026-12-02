import unittest
from unittest.mock import patch

from PIL import Image, ImageColor, ImageDraw

from draw.player_cards import (
    ALERT, GAP, GOLD, INK, MARGIN, POSITIVE, RARITY_STAR, SECONDARY,
    PlayerCardLayout, avatar_badge, durability_line, round_avatar,
)


class PlayerCardLayoutTests(unittest.TestCase):
    def test_rarity_star_renders_asset_without_moving_the_text(self):
        plain = PlayerCardLayout()
        starred = PlayerCardLayout(rarity_stars=True)
        plain.row([((('9 星', GOLD), (' · 精炼 5 · RDG7', INK)), 22, INK)])
        starred.row([(((f'{RARITY_STAR} 9', GOLD), (' · 精炼 5 · RDG7', INK)), 22, INK)])
        self.assertEqual(starred.boxes, plain.boxes)

        image = starred.finish()
        with patch('draw.player_cards._rarity_star_image', return_value=None):
            fallback = starred.finish()
        self.assertEqual(image.size, fallback.size)
        self.assertNotEqual(image.tobytes(), fallback.tobytes())

    def test_durability_uses_original_warning_ranges(self):
        for current, expected in ((0, ALERT), (30, ALERT), (31, GOLD), (60, GOLD), (61, POSITIVE), (100, POSITIVE)):
            with self.subTest(current=current):
                text, _, color = durability_line({'current_durability': current, 'max_durability': 100})
                self.assertEqual(text, f'耐久 {current} / 100')
                self.assertEqual(color, expected)

    def test_inline_colors_preserve_wrap_and_card_dimensions(self):
        plain = PlayerCardLayout(width=205)
        styled = PlayerCardLayout(width=205)
        left, right = '已读 · ', '今日未签到，存款已到期'
        plain.row([(left + right, 23, SECONDARY)])
        styled.row([(((left, SECONDARY), (right, ALERT)), 23, SECONDARY)])

        self.assertEqual(styled.boxes, plain.boxes)
        self.assertEqual([line[:3] for line in styled.text], [line[:3] for line in plain.text])
        self.assertGreater(len(styled.text), 1)
        colors = {color for _, color in styled.finish().getcolors(65536)}
        self.assertIn(ImageColor.getrgb(SECONDARY), colors)
        self.assertIn(ImageColor.getrgb(ALERT), colors)

    def test_avatar_and_placeholder_use_same_circle(self):
        source = Image.new('RGBA', (90, 60), 'red')
        ImageDraw.Draw(source).rectangle((15, 0, 74, 59), fill=(36, 125, 75, 255))
        avatar = round_avatar(source, 60)
        placeholder = avatar_badge('钓客', size=60)

        self.assertEqual(avatar.getchannel('A').tobytes(), placeholder.getchannel('A').tobytes())
        for corner in ((0, 0), (59, 0), (0, 59), (59, 59)):
            self.assertEqual(avatar.getpixel(corner)[3], 0)
        self.assertEqual(avatar.getpixel((30, 30)), (36, 125, 75, 255))
        self.assertEqual(round_avatar(avatar, 60).tobytes(), avatar.tobytes())

    def test_avatar_keeps_transparent_pixels(self):
        source = Image.new('RGBA', (56, 56), (40, 70, 90, 255))
        source.putpixel((28, 28), (40, 70, 90, 90))
        self.assertEqual(avatar_badge('钓客', source, size=56).getpixel((28, 28))[3], 90)

    def test_nickname_block_centers_on_avatar_and_expands_as_needed(self):
        avatar = Image.new('RGBA', (56, 56))
        short = PlayerCardLayout()
        short.heading('背包', '望穿秋水的氢氧根', avatar)
        long = PlayerCardLayout()
        long.heading('背包', '望穿秋水的氢氧根' * 5, avatar, '珊瑚海的老朋友')

        for layout in (short, long):
            bounds = [(y + font.getbbox(line)[1], y + font.getbbox(line)[3])
                      for _, y, line, font, _ in layout.text[1:]]
            _, (_, avatar_y) = layout.images[0]
            center = (min(top for top, _ in bounds) + max(bottom for _, bottom in bounds)) / 2
            self.assertAlmostEqual(center, avatar_y + 28, delta=1)
            self.assertGreaterEqual(layout.y - GAP, max(bottom for _, bottom in bounds))
        self.assertEqual(len(short.text), 2)
        self.assertEqual(short.y, short.images[0][1][1] + 56 + GAP)
        self.assertGreater(long.y, short.y)

    def test_backpack_grid_keeps_same_dimensions_and_description_start(self):
        layout = PlayerCardLayout()
        layout.two_column_grid([
            ([('鱼竿甲', 24, INK)], [('说明一', 20, SECONDARY)]),
            ([('鱼竿乙', 24, INK), ('精准捕捞', 20, INK)], [('说明二', 20, SECONDARY)]),
            ([('鱼竿丙', 24, INK)], [('这是一段会自然换行的装备说明。' * 4, 20, SECONDARY)]),
        ])
        first, second, last = [box for box, _ in layout.boxes]
        self.assertEqual(first[:2], (MARGIN, MARGIN))
        self.assertEqual(second[0] - first[2] - 1, GAP)
        self.assertEqual(last[1] - first[3] - 1, GAP)
        self.assertEqual(len({(x2 - x1, y2 - y1) for x1, y1, x2, y2 in (first, second, last)}), 1)
        y_by_description = {line: y for _, y, line, _, _ in layout.text if line in ('说明一', '说明二')}
        self.assertEqual(y_by_description['说明一'], y_by_description['说明二'])
