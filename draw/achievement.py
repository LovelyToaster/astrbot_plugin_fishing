"""成就总览、分类和详情图片。"""

from decimal import Decimal, ROUND_HALF_UP
import re

from PIL import Image, ImageDraw

from .styles import load_font


WIDTH = 800
MARGIN = 30
NAVY = (37, 65, 86)
MUTED = (111, 137, 152)
BLUE = (70, 137, 180)
GREEN = (55, 159, 142)
GOLD = (192, 144, 61)
BG = (238, 247, 251)
WHITE = (255, 255, 255)
LINE = (222, 235, 239)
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


def _bar(draw, x, y, width, ratio, color=GREEN):
    ratio = max(0.0, min(1.0, ratio))
    draw.rounded_rectangle((x, y, x + width, y + 9), radius=4, fill=(230, 239, 241))
    if ratio > 0:
        draw.rounded_rectangle((x, y, x + max(9, int(width * ratio)), y + 9), radius=4, fill=color)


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
    img = Image.new("RGB", (WIDTH, height), BG)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((MARGIN, 25, WIDTH - MARGIN, 170), radius=20, fill=NAVY)
    return img, draw


def _header(draw, title, subtitle, suffix):
    draw.text((58, 46), title, font=load_font(35), fill=WHITE)
    draw.text((60, 102), subtitle, font=load_font(18), fill=(185, 209, 219))
    font = load_font(22)
    width = draw.textlength(suffix, font=font)
    draw.text((WIDTH - 57 - width, 65), suffix, font=font, fill=(180, 225, 215))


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
        description = _wrap(measure, format_achievement_description(item.get("description", "")), load_font(16), 460)
        pending_rows.append((item, description, max(84, 44 + len(description) * 24)))
    height = max(680, 592 + sum(row_height + 12 for _, _, row_height in pending_rows) + 55)
    img, draw = _canvas(height)
    _header(draw, "成就总览", "每一次探索，都值得被记录", "{} / {}".format(done, total))
    _bar(draw, 60, 138, 680, done / total if total else 0)
    draw.text((35, 193), "探索进度", font=load_font(25), fill=NAVY)
    draw.text((WIDTH - 236, 199), "选择分类查看全部成就", font=load_font(16), fill=MUTED)
    for index, category in enumerate(CATEGORIES):
        x = 30 + (index % 2) * 375
        y = 234 + (index // 2) * 75
        items = [item for item in achievements if item.get("category") == category]
        complete = sum(bool(item.get("completed_at")) for item in items)
        draw.rounded_rectangle((x, y, x + 360, y + 64), radius=13, fill=WHITE, outline=LINE)
        draw.text((x + 17, y + 10), category, font=load_font(20), fill=NAVY)
        count = "{} / {}".format(complete, len(items))
        count_font = load_font(16)
        draw.text((x + 360 - 17 - draw.textlength(count, font=count_font), y + 12),
                  count, font=count_font, fill=MUTED)
        _bar(draw, x + 18, y + 45, 324, complete / len(items) if items else 0, BLUE)
    y = 548
    draw.text((35, y), "接近完成", font=load_font(25), fill=NAVY)
    y += 44
    if not pending:
        draw.text((37, y), "暂时没有进行中的成就", font=load_font(18), fill=MUTED)
    for item, description, row_height in pending_rows:
        ratio, label = _progress(item)
        draw.rounded_rectangle((30, y, 770, y + row_height), radius=12, fill=WHITE, outline=LINE)
        draw.text((48, y + 10), _fit(draw, item.get("name", "成就"), load_font(19), 460), font=load_font(19), fill=NAVY)
        for index, line in enumerate(description):
            draw.text((48, y + 42 + index * 24), line, font=load_font(16), fill=MUTED)
        label_font = load_font(16)
        label = _fit(draw, label, label_font, 200)
        draw.text((740 - draw.textlength(label, font=label_font), y + 12), label, font=label_font, fill=MUTED)
        _bar(draw, 540, y + 53, 200, ratio)
        y += row_height + 12
    draw.text((35, height - 42), "输入 /成就 分类 [页码]  ·  /成就 详情 编号", font=load_font(16), fill=MUTED)
    img.save(output_path)


def draw_achievement_page(achievements, title, page_label, output_path):
    row_height = 126
    height = 225 + max(1, len(achievements)) * row_height + 50
    img, draw = _canvas(height)
    _header(draw, title, "每一项进步，都是新的里程碑", page_label)
    y = 192
    for item in achievements:
        draw.rounded_rectangle((30, y, 770, y + 112), radius=15, fill=WHITE, outline=LINE)
        if item.get("hidden"):
            draw.text((50, y + 20), "隐藏成就", font=load_font(22), fill=NAVY)
            draw.text((50, y + 62), "完成后解锁详情  ·  编号 {}".format(item.get("id")), font=load_font(16), fill=MUTED)
            y += row_height
            continue
        completed = bool(item.get("completed_at"))
        name = _fit(draw, item.get("name", "成就"), load_font(22), 390)
        draw.text((50, y + 14), name, font=load_font(22), fill=NAVY)
        draw.text((470, y + 19), "#{}".format(item.get("id", "")), font=load_font(15), fill=MUTED)
        draw.text((565, y + 18), "已完成" if completed else "进行中", font=load_font(17), fill=GREEN if completed else BLUE)
        description = _fit(draw, format_achievement_description(item.get("description", "")), load_font(16), 560)
        draw.text((51, y + 48), description, font=load_font(16), fill=MUTED)
        ratio, label = _progress(item)
        _bar(draw, 51, y + 84, 315, ratio)
        draw.text((380, y + 76), _fit(draw, label, load_font(16), 175), font=load_font(16), fill=GREEN if completed else MUTED)
        reward = _fit(draw, format_achievement_reward(item, compact=True), load_font(16), 190)
        draw.text((570, y + 77), reward, font=load_font(16), fill=GOLD)
        y += row_height
    draw.text((35, height - 38), "输入 /成就 详情 编号 查看详情", font=load_font(16), fill=MUTED)
    img.save(output_path)


def draw_achievement_detail(item, output_path):
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    description = _wrap(measure, format_achievement_description(item.get("description", "")), load_font(18), 660)
    extra_height = max(0, len(description) - 1) * 28 if not item.get("hidden") else 0
    img, draw = _canvas(435 + extra_height)
    _header(draw, "成就详情", "记录你的每一个里程碑", "编号 {}".format(item.get("id", "")))
    draw.rounded_rectangle((30, 193, 770, 365 + extra_height), radius=16, fill=WHITE, outline=LINE)
    if item.get("hidden"):
        draw.text((55, 222), "隐藏成就", font=load_font(26), fill=NAVY)
        draw.text((56, 278), "完成后解锁详情", font=load_font(18), fill=MUTED)
    else:
        draw.text((55, 212), _fit(draw, item.get("name", "成就"), load_font(26), 620), font=load_font(26), fill=NAVY)
        for index, line in enumerate(description):
            draw.text((56, 256 + 28 * index), line, font=load_font(18), fill=MUTED)
        ratio, label = _progress(item)
        _bar(draw, 56, 303 + extra_height, 360, ratio)
        draw.text((432, 293 + extra_height), _fit(draw, label, load_font(17), 310), font=load_font(17), fill=GREEN if item.get("completed_at") else BLUE)
        draw.text((56, 331 + extra_height), _fit(draw, "奖励  " + format_achievement_reward(item), load_font(17), 470), font=load_font(17), fill=GOLD)
        if item.get("completed_at"):
            date = str(item["completed_at"])[:10]
            draw.text((536, 331 + extra_height), "完成于 " + date, font=load_font(16), fill=MUTED)
    draw.text((35, 395 + extra_height), "输入 /成就 查看总览", font=load_font(16), fill=MUTED)
    img.save(output_path)


def draw_achievement_completion(achievements, output_path):
    """Draw one completion card for all rewards in a notification batch."""
    measure = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    rows = []
    for item in achievements:
        description = format_achievement_description(item.get("description", ""))
        lines = _wrap(measure, description, load_font(16), 620) if description else []
        rows.append((item, lines, 62 + len(lines) * 25))
    height = 310 + sum(row_height + 10 for _, _, row_height in rows)
    img, draw = _canvas(height)
    _header(draw, "成就达成", "每一次努力，都值得庆祝", "{} 项".format(len(rows)))
    draw.text((35, 193), "恭喜解锁", font=load_font(25), fill=NAVY)
    draw.text((610, 199), "奖励已到账", font=load_font(17), fill=GREEN)
    y = 235
    for item, lines, row_height in rows:
        draw.rounded_rectangle((30, y, 770, y + row_height), radius=14, fill=WHITE, outline=LINE)
        draw.text((50, y + 12), _fit(draw, item.get("achievement_name", "成就"), load_font(21), 440),
                  font=load_font(21), fill=NAVY)
        reward = "+{} 高级货币".format(item.get("amount", 0))
        reward_font = load_font(17)
        draw.text((750 - draw.textlength(reward, font=reward_font), y + 17), reward,
                  font=reward_font, fill=GOLD)
        for index, line in enumerate(lines):
            draw.text((51, y + 45 + index * 25), line, font=load_font(16), fill=MUTED)
        y += row_height + 10
    total = sum(item.get("amount", 0) for item in achievements)
    draw.text((38, y + 8), "本次获得", font=load_font(18), fill=MUTED)
    total_text = "{} 高级货币".format(total)
    font = load_font(23)
    draw.text((750 - draw.textlength(total_text, font=font), y + 3), total_text, font=font, fill=GOLD)
    draw.text((35, height - 31), "输入 /成就 查看全部进度", font=load_font(16), fill=MUTED)
    img.save(output_path)
