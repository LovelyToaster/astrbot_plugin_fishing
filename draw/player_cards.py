from functools import lru_cache
from io import BytesIO
from itertools import groupby
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from PIL import Image, ImageChops, ImageDraw, ImageOps

from .styles import FONT_PATH_BOLD, load_font
from .text_utils import draw_text_smart, load_font_with_cjk_fallback, wrap_text_by_width_optimized


WIDTH = 640
MARGIN = 24
GAP = 12
INSET = 16
BACKGROUND = '#EEF5F7'
SURFACE = '#FFFFFF'
INK = '#183343'
SECONDARY = '#42616E'
ACCENT = '#16697A'
GOLD = '#79500E'
ALERT = '#9A402F'
POSITIVE = '#22623E'
TINT = '#E2F0F3'
ALERT_TINT = '#FBECE4'
RARITY_STAR = '⭐'


@lru_cache(maxsize=8)
def _rarity_star_image(size):
    archive_path = Path(__file__).with_name('resource') / 'twemoji-17.0.2.zip'
    try:
        with ZipFile(archive_path) as archive, Image.open(BytesIO(archive.read('2b50.png'))) as star:
            return star.convert('RGBA').resize((size, size), Image.Resampling.LANCZOS)
    except (OSError, KeyError, BadZipFile):
        return None


def _draw_card_text(image, draw, position, text, font, color, rarity_stars):
    if not rarity_stars or not text.startswith(f'{RARITY_STAR} '):
        draw_text_smart(draw, position, text, font, color)
        return

    x, y = position
    size = max(1, font.size - 2)
    rest = text[len(RARITY_STAR):]
    icon = _rarity_star_image(size)
    if icon is None:
        draw_text_smart(draw, position, '★', font, GOLD)
    else:
        _, top, _, bottom = font.getbbox('9')
        icon_x = x + (round(font.getlength(RARITY_STAR)) - size) // 2
        image.paste(icon, (icon_x, y + (top + bottom - size) // 2), icon)
    draw_text_smart(draw, (x + round(font.getlength(RARITY_STAR)), y), rest, font, color)


@lru_cache(maxsize=16)
def _avatar_mask(size):
    large = size * 4
    mask = Image.new('L', (large, large))
    ImageDraw.Draw(mask).ellipse((0, 0, large - 1, large - 1), fill=255)
    return mask.resize((size, size), Image.Resampling.LANCZOS)


def round_avatar(avatar, size):
    badge = ImageOps.fit(avatar.convert('RGBA'), (size, size), Image.Resampling.LANCZOS)
    badge.putalpha(ImageChops.darker(_avatar_mask(size), badge.getchannel('A')))
    return badge


def avatar_badge(name, avatar=None, size=46, *, background='#D6E7F5', foreground=ACCENT):
    if avatar is None:
        avatar = Image.new('RGBA', (size, size), background)
        initial = (str(name or '').strip() or '—')[0]
        ImageDraw.Draw(avatar).text((size // 2, size // 2), initial, font=load_font(size // 2),
                                    fill=foreground, anchor='mm')
    return round_avatar(avatar, size)


def durability_line(equipment):
    current = equipment.get('current_durability')
    maximum = equipment.get('max_durability')
    if current is None:
        return '耐久 无限', 22, INK
    if maximum is None:
        return f'耐久 {current:,}', 22, INK
    if maximum <= 0 or current * 10 <= maximum * 3:
        color = ALERT
    elif current * 10 <= maximum * 6:
        color = GOLD
    else:
        color = POSITIVE
    return f'耐久 {current:,} / {maximum:,}', 22, color


class PlayerCardLayout:
    """先测量每行内容，再一次性分配画布。"""

    def __init__(self, width=WIDTH, *, background=BACKGROUND, ink=INK, secondary=SECONDARY,
                 accent=ACCENT, rarity_stars=False):
        self.width = width
        self.background = background
        self.ink = ink
        self.secondary = secondary
        self.accent = accent
        self.rarity_stars = rarity_stars
        self.y = MARGIN
        self.text = []
        self.boxes = []
        self.images = []
        self.text_widths = {}

    def _measure_text(self, lines, width, align_right=False):
        measured = []
        y = 0
        for value, size, color in lines:
            font = load_font_with_cjk_fallback(FONT_PATH_BOLD, size)
            colors = None
            if isinstance(value, tuple):
                # 同一行按原文字测宽，颜色片段随换行切分。
                colors = [tint for fragment, tint in value for _ in fragment]
                value = ''.join(fragment for fragment, _ in value)
            start = 0
            for paragraph in str(value).splitlines(keepends=True) or ['']:
                text = (paragraph.splitlines() or [''])[0]
                wrapped = wrap_text_by_width_optimized(text, font, width, self.text_widths)
                offset = start
                for line in wrapped or ['']:
                    text_x = width - round(font.getlength(line)) if align_right else 0
                    fill = color
                    if colors is not None and line:
                        end = offset + len(line)
                        runs = [(tint, sum(1 for _ in chars)) for tint, chars in groupby(colors[offset:end])]
                        fill = runs[0][0] if len(runs) == 1 else runs
                        offset = end
                    measured.append((text_x, y, line, font, fill))
                    y += size + 6
                start += len(paragraph)
        return measured, y

    def _place_text(self, measured, x, y, *, center=None):
        if center is not None and measured:
            bounds = []
            for _, offset, line, font, _ in measured:
                if line.strip():
                    _, top, _, bottom = font.getbbox(line)
                    bounds.append((offset + top, offset + bottom))
            if bounds:
                y = center - (min(top for top, _ in bounds) + max(bottom for _, bottom in bounds)) // 2
        self.text.extend((x + dx, y + dy, line, font, color) for dx, dy, line, font, color in measured)

    def _add_text(self, lines, x, y, width):
        measured, height = self._measure_text(lines, width)
        self._place_text(measured, x, y)
        return y + height

    def heading(self, title, nickname=None, avatar=None, subtitle=None, *, compact=False):
        self.y = self._add_text([(title, 30 if compact else 38, self.ink)], MARGIN, self.y,
                                self.width - 2 * MARGIN) + (4 if compact else 8)
        if nickname is None and subtitle is None and avatar is None:
            return
        lines = [(nickname, 26 if compact else 27, self.ink)] if nickname else []
        if subtitle:
            lines.append((subtitle, 20, self.secondary))
        x = MARGIN + (avatar.width + GAP if avatar is not None else 0)
        measured, height = self._measure_text(lines, self.width - MARGIN - x)
        center = None
        if avatar is not None:
            height = max(height, avatar.height)
            center = self.y + height // 2
            self.images.append((avatar, (MARGIN, center - avatar.height // 2)))
        self._place_text(measured, x, self.y, center=center)
        self.y += height + (8 if compact else GAP)

    def section(self, title):
        self.y = self._add_text([(title, 26, self.accent)], MARGIN, self.y + 5, self.width - 2 * MARGIN) + 4

    def row(self, *columns, fill=SURFACE, column_count=None, padding=INSET, icon=None, align_right=()):
        count = column_count or len(columns)
        width = (self.width - 2 * MARGIN - GAP * (count - 1)) // count
        end = self.y
        measured = []
        for index, lines in enumerate(columns):
            x = MARGIN + index * (width + GAP)
            icon_inset = icon.width + GAP if index == 0 and icon is not None else 0
            text, height = self._measure_text(lines, width - 2 * padding - icon_inset, index in align_right)
            measured.append((x + padding + icon_inset, text))
            end = max(end, self.y + height + 2 * padding - 3)
        center = None
        if icon is not None:
            end = max(end, self.y + 2 * padding + icon.height)
            center = (self.y + end) // 2
            self.images.append((icon, (MARGIN + padding, center - icon.height // 2)))
        for index, (x, text) in enumerate(measured):
            self._place_text(text, x, self.y + padding, center=center if index == 0 else None)
        for index in range(len(columns)):
            x = MARGIN + index * (width + GAP)
            self.boxes.append(((x, self.y, x + width - 1, end - 1), fill))
        self.y = end + GAP

    def two_column_grid(self, cards, *, padding=12):
        width = (self.width - 2 * MARGIN - GAP) // 2
        content_width = width - 2 * padding
        measured = [(self._measure_text(main, content_width), self._measure_text(detail, content_width))
                    for main, detail in cards]
        if not measured:
            return
        main_height = max(main[1] for main, _ in measured)
        detail_height = max(detail[1] for _, detail in measured)
        detail_offset = main_height + (4 if detail_height else 0)
        height = 2 * padding + detail_offset + detail_height - 3
        for index, (main, detail) in enumerate(measured):
            row, col = divmod(index, 2)
            x = MARGIN + col * (width + GAP)
            y = self.y + row * (height + GAP)
            self.boxes.append(((x, y, x + width - 1, y + height - 1), SURFACE))
            self._place_text(main[0], x + padding, y + padding)
            self._place_text(detail[0], x + padding, y + padding + detail_offset)
        self.y += ((len(measured) + 1) // 2) * (height + GAP)

    def finish(self, footer=None):
        if footer:
            self.y = self._add_text([(footer, 19, self.secondary)], MARGIN, self.y, self.width - 2 * MARGIN)
        image = Image.new('RGB', (self.width, self.y + MARGIN), self.background)
        draw = ImageDraw.Draw(image)
        for box, fill in self.boxes:
            draw.rounded_rectangle(box, radius=14, fill=fill)
        for x, y, line, font, color in self.text:
            if isinstance(color, list):
                start = 0
                for tint, length in color:
                    end = start + length
                    dx = round(font.getlength(line[:start]))
                    _draw_card_text(image, draw, (x + dx, y), line[start:end], font, tint, self.rarity_stars)
                    start = end
            else:
                _draw_card_text(image, draw, (x, y), line, font, color, self.rarity_stars)
        for overlay, position in self.images:
            image.paste(overlay, position, overlay if overlay.mode == 'RGBA' else None)
        return image
