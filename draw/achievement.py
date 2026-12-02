"""成就总览、分类和详情图片。"""

from decimal import Decimal, ROUND_HALF_UP
import re

from PIL import Image, ImageDraw

from .player_cards import ACCENT, BACKGROUND, GOLD, INK, SECONDARY, SURFACE, TINT
from .styles import load_font


WIDTH = 800
MARGIN = 30
CATEGORIES = ("钓鱼", "收藏", "装备", "深海", "日常", "经济", "趣味", "节日")


def format_achievement_reward(item, compact=False):
    parts = []
    prem = int(item.get("premium_reward") or 0)
    rew = item.get("reward")
    coins = 0
    if isinstance(rew, (tuple, list)) and len(rew) >= 2 and rew[0] == "coins":
        coins = int(rew[1] or 0) * int(rew[2] if len(rew) >= 3 else 1)
    title = item.get("reward_title")
    if prem > 0:
        parts.append(f"+{prem} 高级货币")
    if coins > 0:
        parts.append(f"+{coins} 金币")
    if title:
        parts.append(f"称号「{title}」" if not compact else f"「{title}」")
    if not parts:
        return "+0 高级货币"
    return " ".join(parts)


def achievement_sort_key(item):
    """Keep the stages of each achievement route together in ascending order."""
    identifier = item.get("id", 0)
    group = 9
    if identifier in (1, 2, 3, 4) or 100 <= identifier <= 107:
        group = 0
    elif identifier == 30 or 108 <= identifier <= 112:
        group = 1
    elif identifier in (5, 6, 7) or 113 <= identifier <= 114:
        group = 0
    elif identifier == 32 or 115 <= identifier <= 117:
        group = 1
    elif identifier == 15 or 118 <= identifier <= 123:
        group = 0
    elif identifier == 18 or 124 <= identifier <= 129:
        group = 1
    elif 130 <= identifier <= 134:
        group = 2
    elif identifier == 12 or 149 <= identifier <= 152:
        group = 0
    elif 135 <= identifier <= 139 or 145 <= identifier <= 148:
        group = 0
    elif 140 <= identifier <= 144:
        group = 1
    elif 33 <= identifier <= 39:
        group = 0
    target = item.get("target") or 0
    if identifier == 30:
        target /= 1000
    elif identifier == 32:
        target = 100
    elif identifier == 15:
        target = 3
    elif identifier == 18:
        target = 5
    elif identifier == 39:
        target = float("inf")
    return group, target, identifier


def _fit(draw, text, font, width):
    text = str(text)
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def _bar(draw, x, y, width, ratio):
    ratio = max(0.0, min(1.0, ratio))
    draw.rounded_rectangle((x, y, x + width, y + 9), radius=4, fill=TINT)
    if ratio > 0:
        draw.rounded_rectangle((x, y, x + max(9, int(width * ratio)), y + 9), radius=4, fill=ACCENT)


def _wrap(draw, text, font, width):
    lines = []
    line = ""
    for character in str(text):
        if character == "\n":
            lines.append(line)
            line = ""
        elif line and draw.textlength(line + character, font=font) > width:
            lines.append(line)
            line = character
        else:
            line += character
    if line or not lines:
        lines.append(line)
    return lines


def format_achievement_number(value):
    """Display progress with at most one decimal and an optional Chinese unit."""
    if isinstance(value, bool):
        value = int(value)
    number = Decimal(str(value))
    unit = ""
    if abs(number) >= 100000000:
        number /= Decimal(100000000)
        unit = "亿"
    elif abs(number) >= 10000:
        number /= Decimal(10000)
        unit = "万"
    text = format(number.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP), "f")
    if text.endswith(".0"):
        text = text[:-2]
    return text + unit


def format_achievement_description(description):
    return re.sub(r"(?<![\d.,])\d{5,}(?![\d.,])",
                  lambda match: format_achievement_number(match.group()), str(description))


def _progress(item):
    current, target = item.get("progress"), item.get("target")
    if item.get("completed_at"):
        return 1.0, "已完成"
    if current is None or not isinstance(target, (int, float)) or target <= 0:
        return 0.0, "暂无记录"
    if item.get("id") == 30:
        current, target = current / 1000, target / 1000
    if item.get("id") == 39:
        return 0.0, "{} / {}".format(format_achievement_number(current), format_achievement_number(target))
    return max(0.0, min(1.0, current / target)), "{} / {}".format(
        format_achievement_number(min(current, target)), format_achievement_number(target))


def _canvas(height):
    img = Image.new("RGB", (WIDTH, height), BACKGROUND)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((MARGIN, 25, WIDTH - MARGIN, 170), radius=18, fill=SURFACE)
    return img, draw


def _header(draw, title, subtitle, suffix):
    title_font = load_font(42)
    draw.text((58, 46), _fit(draw, title, title_font, WIDTH - 110), font=title_font, fill=INK)
    font = load_font(25)
    draw.text((60, 101), subtitle, font=load_font(22), fill=SECONDARY)
    suffix = _fit(draw, suffix, font, 375)
    draw.text((WIDTH - 57, 99), suffix, anchor="rt", font=font, fill=ACCENT)


def draw_achievement_overview(achievements, output_path):
    total = len(achievements)
    done = sum(bool(item.get("completed_at")) for item in achievements)
    pending = [item for item in achievements if not item.get("completed_at")
               and not item.get("hidden") and item.get("progress") is not None and item.get("target")]
    pending.sort(key=lambda item: _progress(item)[0], reverse=True)
    pending = pending[:3]
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    pending_rows = []
    for item in pending:
        description = _wrap(measure, format_achievement_description(item.get("description", "")), load_font(20), 460)
        pending_rows.append((item, description, max(84, 44 + len(description) * 24)))
    height = max(680, 592 + sum(row_height + 12 for _, _, row_height in pending_rows) + 55)
    img, draw = _canvas(height)
    _header(draw, "成就总览", "已完成 / 总成就", "{} / {}".format(done, total))
    _bar(draw, 60, 138, 680, done / total if total else 0)
    draw.text((35, 193), "探索进度", font=load_font(25), fill=INK)
    draw.text((WIDTH - 236, 199), "选择分类查看全部成就", font=load_font(20), fill=SECONDARY)
    for index, category in enumerate(CATEGORIES):
        x = 30 + (index % 2) * 375
        y = 234 + (index // 2) * 75
        items = [item for item in achievements if item.get("category") == category]
        complete = sum(bool(item.get("completed_at")) for item in items)
        draw.rounded_rectangle((x, y, x + 360, y + 64), radius=13, fill=SURFACE, outline=TINT)
        draw.text((x + 17, y + 10), category, font=load_font(20), fill=INK)
        count = "{} / {}".format(complete, len(items))
        count_font = load_font(20)
        draw.text((x + 360 - 17 - draw.textlength(count, font=count_font), y + 12),
                  count, font=count_font, fill=SECONDARY)
        _bar(draw, x + 18, y + 45, 324, complete / len(items) if items else 0)
    y = 548
    draw.text((35, y), "接近完成", font=load_font(25), fill=INK)
    y += 44
    if not pending:
        draw.text((37, y), "暂时没有进行中的成就", font=load_font(18), fill=SECONDARY)
    for item, description, row_height in pending_rows:
        ratio, label = _progress(item)
        draw.rounded_rectangle((30, y, 770, y + row_height), radius=12, fill=SURFACE, outline=TINT)
        draw.text((48, y + 10), _fit(draw, item.get("name", "成就"), load_font(19), 460), font=load_font(19), fill=INK)
        for index, line in enumerate(description):
            draw.text((48, y + 42 + index * 24), line, font=load_font(20), fill=SECONDARY)
        label_font = load_font(20)
        label = _fit(draw, label, label_font, 200)
        draw.text((740 - draw.textlength(label, font=label_font), y + 12), label, font=label_font, fill=SECONDARY)
        _bar(draw, 540, y + 53, 200, ratio)
        y += row_height + 12
    draw.text((35, height - 42), "输入 /成就 分类 [页码]  ·  /成就 详情 编号", font=load_font(20), fill=SECONDARY)
    img.save(output_path, compress_level=2)


def draw_achievement_page(achievements, title, page_label, output_path):
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    heading_font = load_font(26)
    body_font = load_font(21)
    rows = []
    for item in achievements:
        if item.get("hidden"):
            rows.append((item, [], [], [], 88))
            continue
        names = _wrap(measure, item.get("name") or "成就", heading_font, 690)
        description = _wrap(measure, format_achievement_description(item.get("description") or ""), body_font, 690)
        rewards = _wrap(measure, "奖励  " + format_achievement_reward(item, compact=True), body_font, 690)
        height = 78 + len(names) * 32 + (len(description) + len(rewards)) * 28
        rows.append((item, names, description, rewards, height))

    height = 245 + sum(row[-1] + 12 for row in rows) + (70 if not rows else 0)
    img, draw = _canvas(height)
    _header(draw, title, "分类列表", page_label)
    y = 192
    if not rows:
        draw.text((50, y + 12), "这一页暂无成就", font=body_font, fill=SECONDARY)
    for item, names, description, rewards, row_height in rows:
        draw.rounded_rectangle((30, y, 770, y + row_height), radius=15, fill=SURFACE)
        if item.get("hidden"):
            draw.text((50, y + 12), "隐藏成就", font=heading_font, fill=INK)
            draw.text((50, y + 48), f"完成后解锁详情  ·  编号 {item.get('id')}", font=body_font, fill=SECONDARY)
        else:
            completed = bool(item.get("completed_at"))
            ratio, label = _progress(item)
            status = "已完成" if completed else "进行中"
            draw.text((50, y + 12), status, font=body_font, fill=ACCENT if completed else SECONDARY)
            draw.text((750, y + 12), f"#{item.get('id', '')}", anchor="rt",
                      font=body_font, fill=SECONDARY)
            text_y = y + 41
            for line in names:
                draw.text((50, text_y), line, font=heading_font, fill=INK)
                text_y += 32
            for line in description:
                draw.text((50, text_y), line, font=body_font, fill=SECONDARY)
                text_y += 28
            _bar(draw, 50, text_y + 10, 350, ratio)
            draw.text((419, text_y), _fit(draw, label, body_font, 330), font=body_font, fill=ACCENT)
            text_y += 30
            for line in rewards:
                draw.text((50, text_y), line, font=body_font, fill=GOLD)
                text_y += 28
        y += row_height + 12
    draw.text((35, height - 36), "输入 /成就 详情 编号 查看详情", font=body_font, fill=SECONDARY)
    img.save(output_path, compress_level=2)


def draw_achievement_detail(item, output_path):
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    heading_font = load_font(29)
    body_font = load_font(23)
    hidden = item.get("hidden")
    if hidden:
        names = ["隐藏成就"]
        description = ["完成后解锁详情"]
        rewards = []
    else:
        names = _wrap(measure, item.get("name") or "成就", heading_font, 680)
        description = _wrap(measure, format_achievement_description(item.get("description") or ""), body_font, 680)
        rewards = _wrap(measure, "奖励  " + format_achievement_reward(item), body_font, 680)
    completed_at = item.get("completed_at") if not hidden else None
    row_height = 48 + len(names) * 38 + (len(description) + len(rewards)) * 31
    if not hidden:
        row_height += 36 + (31 if completed_at else 0)
    height = 251 + row_height
    img, draw = _canvas(height)
    _header(draw, "成就详情", "进度与奖励", f"编号 {item.get('id', '')}")
    draw.rounded_rectangle((30, 192, 770, 192 + row_height), radius=16, fill=SURFACE)
    y = 212
    for line in names:
        draw.text((55, y), line, font=heading_font, fill=INK)
        y += 38
    for line in description:
        draw.text((55, y), line, font=body_font, fill=SECONDARY)
        y += 31
    if not hidden:
        ratio, label = _progress(item)
        _bar(draw, 55, y + 11, 355, ratio)
        draw.text((428, y), _fit(draw, label, body_font, 310), font=body_font, fill=ACCENT)
        y += 36
        for line in rewards:
            draw.text((55, y), line, font=body_font, fill=GOLD)
            y += 31
        if completed_at:
            draw.text((55, y), f"完成于 {str(completed_at)[:10]}", font=body_font, fill=SECONDARY)
    draw.text((35, height - 40), "输入 /成就 查看总览", font=body_font, fill=SECONDARY)
    img.save(output_path, compress_level=2)


def draw_achievement_completion(achievements, output_path):
    """Draw one completion card for all rewards in a notification batch."""
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    rows = []
    for item in achievements:
        description = format_achievement_description(item.get("description", ""))
        lines = _wrap(measure, description, load_font(20), 620) if description else []
        rows.append((item, lines, 62 + len(lines) * 25))
    height = 274 + sum(row_height + 10 for _, _, row_height in rows)
    total = sum(item.get("amount", 0) for item in achievements)
    img, draw = _canvas(height)
    _header(draw, "成就达成", f"解锁 {len(rows)} 项", f"{total} 高级货币")
    draw.text((35, 193), "恭喜解锁", font=load_font(25), fill=INK)
    draw.text((610, 199), "奖励已到账", font=load_font(17), fill=ACCENT)
    y = 235
    for item, lines, row_height in rows:
        draw.rounded_rectangle((30, y, 770, y + row_height), radius=14, fill=SURFACE, outline=TINT)
        name_font = load_font(25)
        draw.text((50, y + 12), _fit(draw, item.get("achievement_name", "成就"), name_font, 440),
                  font=name_font, fill=INK)
        reward = "+{} 高级货币".format(item.get("amount", 0))
        reward_font = load_font(21)
        draw.text((750 - draw.textlength(reward, font=reward_font), y + 17), reward,
                  font=reward_font, fill=GOLD)
        for index, line in enumerate(lines):
            draw.text((51, y + 45 + index * 25), line, font=load_font(20), fill=SECONDARY)
        y += row_height + 10
    draw.text((35, height - 31), "输入 /成就 查看全部进度", font=load_font(20), fill=SECONDARY)
    img.save(output_path, compress_level=2)
