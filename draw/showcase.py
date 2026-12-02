from typing import Any, Dict, List, Optional
from functools import lru_cache
from pathlib import Path
from io import BytesIO
from zipfile import ZipFile

from PIL import Image, ImageDraw, ImageFont

from .player_cards import GAP, MARGIN, WIDTH, avatar_badge
from .styles import load_font

try:
    from ..core.showcase_themes import get_showcase_theme
except ImportError:
    from core.showcase_themes import get_showcase_theme


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont):
    bbox = draw.textbbox((0, 0), text, font=font)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _fit_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
) -> str:
    """按像素宽度截断文字，避免中文名或签名溢出卡片。"""
    value = str(text or "").strip()
    if not value or _text_size(draw, value, font)[0] <= max_width:
        return value
    suffix = "…"
    while value and _text_size(draw, value + suffix, font)[0] > max_width:
        value = value[:-1]
    return value + suffix if value else suffix


def _wrap_text(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.ImageFont,
    max_width: int,
    max_lines: int,
) -> List[str]:
    """以像素宽度换行，并限制行数。"""
    value = str(text or "").strip()
    if not value:
        return []

    lines: List[str] = []
    current = ""
    for char in value:
        candidate = current + char
        if current and _text_size(draw, candidate, font)[0] > max_width:
            lines.append(current)
            current = char
        else:
            current = candidate
    if current:
        lines.append(current)

    if len(lines) <= max_lines:
        return lines
    lines = lines[:max_lines]
    lines[-1] = _fit_text(draw, lines[-1] + "…", font, max_width)
    return lines


@lru_cache(maxsize=1)
def _signature_emoji_assets():
    """离线 Twemoji 索引，兼容有无变体选择符的输入。"""
    archive = ZipFile(Path(__file__).parent / "resource" / "twemoji-17.0.2.zip")
    assets = {}
    for name in archive.namelist():
        sequence = "".join(chr(int(code, 16)) for code in name[:-4].split("-"))
        assets[sequence] = name
        assets[sequence.replace("\ufe0f", "")] = name
        if "\u20e3" in sequence:
            assets[sequence.replace("\ufe0f", "").replace("\u20e3", "\ufe0f\u20e3")] = name
    return archive, assets, max(map(len, assets))


@lru_cache(maxsize=512)
def _signature_emoji_image(name, size):
    archive, _, _ = _signature_emoji_assets()
    with Image.open(BytesIO(archive.read(name))) as source:
        return source.convert("RGBA").resize((size, size), Image.Resampling.LANCZOS)


def _signature_layout(text, font, max_width=390, max_lines=2):
    """最长匹配完整组合表情，使用图片实际宽度换行。"""
    _, assets, max_length = _signature_emoji_assets()
    lines, width, index = [[]], 0, 0
    emoji_size = font.size + 2
    while index < len(text):
        if text[index] == "\n":
            lines.append([])
            width = 0
            index += 1
            continue
        matched = None
        for length in range(min(max_length, len(text) - index), 0, -1):
            candidate = text[index:index + length]
            if candidate in assets:
                matched = candidate
                break
        if matched:
            unit = matched
            index += len(unit)
            if index < len(text) and text[index] == "\ufe0f":
                index += 1
            selected = _signature_emoji_image(assets[unit], emoji_size)
            advance = emoji_size
        else:
            unit = text[index]
            index += 1
            selected = font
            advance = font.getlength(unit)
        # 表情与相邻内容留出呼吸空间，中文之间保持原有字距。
        gap = 4 if lines[-1] and (
            isinstance(selected, Image.Image)
            or isinstance(lines[-1][-1][2], Image.Image)
        ) else 0
        if lines[-1] and width + gap + advance > max_width:
            lines.append([])
            width = 0
            gap = 0
        width += gap
        lines[-1].append((width, unit, selected))
        width += advance
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        last = lines[-1]
        def end_position(item):
            offset, unit, selected = item
            return offset + (selected.width if isinstance(selected, Image.Image)
                             else selected.getlength(unit))
        while last and end_position(last[-1]) + font.getlength("…") > max_width:
            last.pop()
        end = end_position(last[-1]) if last else 0
        last.append((end, "…", font))
    return lines


def _format_bonus(label: str, value: Any) -> Optional[str]:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    threshold = 1.0 if label != "稀有" else 0.0
    if numeric <= threshold:
        return None
    amount = (numeric - 1) * 100 if label != "稀有" else numeric * 100
    return f"{label} +{amount:.1f}%"


def _attribute_lines(slot_item: Dict[str, Any]) -> List[str]:
    lines = []
    for label, key in (
        ("品质", "bonus_quality"),
        ("渔获", "bonus_quantity"),
        ("稀有", "bonus_rare"),
        ("金币", "bonus_coin"),
    ):
        value = _format_bonus(label, slot_item.get(key))
        if value:
            lines.append(value)
    return lines[:2]


def draw_showcase_image(
    data: Dict[str, Any], avatar_img: Optional[Image.Image] = None
) -> Image.Image:
    nickname = str(data.get("nickname") or "未知钓客")
    signature = str(data.get("signature") or "快来参观我的展示柜吧！")
    try:
        capacity = max(1, int(data.get("capacity", 10) or 10))
    except (TypeError, ValueError):
        capacity = 10
    slots = list(data.get("slots") or [])
    slot_themes = list(data.get("slot_themes") or [])
    count = sum(slot is not None for slot in slots[:capacity])
    theme = get_showcase_theme(data.get("theme"))
    colors = theme["colors"]

    signature_font = load_font(20)
    signature_lines = _signature_layout(signature, signature_font, WIDTH - 2 * MARGIN - 32, 3)
    signature_height = 27 * len(signature_lines)
    header_bottom = MARGIN + 134 + signature_height
    grid_y = header_bottom + 48
    card_height = 174
    card_width = (WIDTH - 2 * MARGIN - GAP) // 2
    grid_rows = (capacity + 1) // 2
    footer_y = grid_y + grid_rows * (card_height + GAP) + 8
    image = Image.new("RGBA", (WIDTH, footer_y + 70), colors["bg_top"])
    draw = ImageDraw.Draw(image)

    primary = colors["text_primary"]
    secondary = colors["text_secondary"]
    draw.rounded_rectangle((MARGIN, MARGIN, WIDTH - MARGIN, header_bottom),
                           radius=14, fill=colors["panel_fill"][:3])
    draw.text((MARGIN + 16, MARGIN + 12), "展示柜", font=load_font(36), fill=primary)

    avatar_size = 48
    avatar_x, avatar_y = MARGIN + 16, MARGIN + 62
    avatar = avatar_badge(nickname, avatar_img, size=avatar_size,
                         background=colors["avatar_fill"], foreground=primary)
    image.paste(avatar, (avatar_x, avatar_y), avatar)

    stat_right = WIDTH - MARGIN - 16
    draw.rounded_rectangle((stat_right - 126, MARGIN + 14, stat_right, MARGIN + 108),
                           radius=12, fill=colors["stat_fill"][:3])
    draw.text((stat_right - 63, MARGIN + 41), "展出数量", font=load_font(18), fill=secondary, anchor="mm")
    draw.text((stat_right - 63, MARGIN + 76), f"{count} / {capacity}", font=load_font(28), fill=primary, anchor="mm")
    name_x = avatar_x + avatar_size + 12
    name_font = load_font(24)
    name = "\n".join(_wrap_text(draw, nickname, name_font, stat_right - 136 - name_x, 2))
    _, name_top, _, name_bottom = draw.multiline_textbbox((0, 0), name, font=name_font, spacing=4)
    name_y = avatar_y + (avatar_size - name_top - name_bottom) // 2
    draw.multiline_text((name_x, name_y), name, font=name_font, fill=primary, spacing=4)

    for index, line in enumerate(signature_lines):
        for offset, text, font in line:
            x = round(MARGIN + 16 + offset)
            y = MARGIN + 123 + index * 27
            if isinstance(font, Image.Image):
                image.alpha_composite(font, (x, y + 1))
            else:
                draw.text((x, y), text, font=font, fill=secondary)

    draw.text((MARGIN, header_bottom + 13), "展示位", font=load_font(25), fill=primary)
    for index in range(capacity):
        row, col = divmod(index, 2)
        x = MARGIN + col * (card_width + GAP)
        y = grid_y + row * (card_height + GAP)
        item = slots[index] if index < len(slots) else None
        slot_theme = item.get("theme") if item else slot_themes[index] if index < len(slot_themes) else None
        slot_colors = get_showcase_theme(slot_theme)["colors"]
        _draw_slot(draw, x, y, card_width, card_height, index + 1, item, slot_colors)

    draw.text((MARGIN, footer_y), "/放入展示柜 编号  ·  /取出展示柜 编号",
              font=load_font(19), fill=primary)
    draw.text((MARGIN, footer_y + 25), "/展示柜签名 文本", font=load_font(19), fill=secondary)
    return image.convert("RGB")


def _draw_slot(draw, x, y, width, height, position, item, colors):
    right = x + width - 1
    primary, secondary = colors["text_primary"], colors["text_secondary"]
    fill = colors["panel_fill"] if item else colors["empty_fill"]
    draw.rounded_rectangle((x, y, right, y + height - 1), radius=14, fill=fill[:3],
                           outline=colors["accent"] if item else colors["empty_border"][:3])
    left = x + 13
    if not item:
        draw.text((x + width // 2, y + 70), f"位置 {position}", font=load_font(22), fill=primary, anchor="mm")
        draw.text((x + width // 2, y + 102), "空位", font=load_font(20), fill=secondary, anchor="mm")
        return

    kind = "鱼竿" if item.get("item_type") == "rod" else "饰品"
    code = item.get("display_code") or "EQ"
    meta_font = load_font(18)
    meta = _fit_text(draw, f"{position} · {kind} · {code}", meta_font, width - 26)
    draw.text((left, y + 12), meta, font=meta_font, fill=secondary)
    name_font = load_font(23)
    name = item.get("name") or "未命名装备"
    for index, line in enumerate(_wrap_text(draw, name, name_font, width - 26, 2)):
        draw.text((left, y + 35 + 26 * index), line, font=name_font, fill=primary)
    rarity = item.get("rarity", 1)
    refine = item.get("refine_display") or f"精炼 {item.get('refine_level') or 1}"
    detail = _fit_text(draw, f"{rarity} 星 · {refine}", meta_font, width - 26)
    draw.text((left, y + 93), detail, font=meta_font, fill=primary)
    attributes = " · ".join(_attribute_lines(item)) or "暂无额外属性"
    draw.text((left, y + 116), _fit_text(draw, attributes, meta_font, width - 26),
              font=meta_font, fill=secondary)
    draw.text((left, y + 143), "展示中，防止误售", font=meta_font, fill=secondary)
