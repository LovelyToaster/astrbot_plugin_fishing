import unittest

from PIL import Image

from draw.showcase import _signature_layout
from draw.styles import load_font


class ShowcaseEmojiTests(unittest.TestCase):
    def test_color_and_complete_sequences(self):
        for text in ("😀", "❤️", "👨‍👩‍👧‍👦", "👍🏽", "🇨🇳", "1️⃣", "🏳️‍🌈"):
            with self.subTest(text=text):
                line = _signature_layout(text, load_font(12))[0]
                self.assertEqual(len(line), 1)
                sprite = line[0][2]
                self.assertIsInstance(sprite, Image.Image)
                self.assertTrue(any(
                    a > 0 and max(r, g, b) - min(r, g, b) > 30
                    for r, g, b, a in sprite.getdata()
                ))

    def test_wrapping_keeps_sequences_and_width(self):
        lines = _signature_layout("👨‍👩‍👧‍👦" * 30, load_font(12), 60)
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[-1][-1][1], "…")
        for line in lines:
            for x, text, renderer in line:
                width = renderer.width if isinstance(renderer, Image.Image) else renderer.getlength(text)
                self.assertLessEqual(x + width, 60)


if __name__ == "__main__":
    unittest.main()
