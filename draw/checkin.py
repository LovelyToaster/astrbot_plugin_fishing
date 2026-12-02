import calendar
from typing import Any, Dict

from PIL import Image, ImageDraw

from .player_cards import (
    ACCENT, ALERT, ALERT_TINT, GOLD, INK, MARGIN, SECONDARY, SURFACE,
    TINT, WIDTH, PlayerCardLayout,
)
from .styles import load_font


WEEKDAYS = ('一', '二', '三', '四', '五', '六', '日')
CELL_GAP = 5
CELL_HEIGHT = 54
WEEKDAY_HEIGHT = 32


def _reward_lines(reward):
    lines = []
    for label, keys in (
        ('金币', ('coins_base', 'coins_linear', 'coins_milestone')),
        ('高级货币', ('prem_base', 'prem_linear', 'prem_milestone')),
    ):
        parts = [f'{kind} +{reward[key]:,}' for kind, key in zip(('保底', '连续', '里程碑'), keys)
                 if reward.get(key, 0) > 0]
        if parts:
            lines.append((f'{label}  ' + ' · '.join(parts), 20, SECONDARY))
    return lines


def draw_sign_in_image(data: Dict[str, Any], data_dir: str) -> Image.Image:
    year, month = data['year'], data['month']
    days = data['days_in_month']
    signed_dates = set(data.get('signed_dates', []))
    consecutive = data.get('consecutive_days', 0)
    today = data.get('today', 0)
    reward = data.get('reward') or {}
    signed = today in signed_dates or bool(reward)

    layout = PlayerCardLayout()
    layout.heading('每日签到', subtitle=f'{year} 年 {month} 月')
    status = '签到成功' if reward else '今日已签到' if signed else '今日未签到'
    summary = [
        (status, 28, ACCENT if signed else ALERT),
        (f'连续签到 {consecutive:,} 天  ·  本月 {len(signed_dates)} / {days} 天', 22, INK),
    ]
    if reward:
        total_coins = reward.get('total_coins', 0)
        total_premium = reward.get('total_premium', 0)
        total = f'+{total_coins:,} 金币'
        if total_premium > 0:
            total += f'  ·  +{total_premium:,} 高级货币'
        summary.append((total, 26, GOLD))
    layout.row(summary, fill=TINT if signed else ALERT_TINT, padding=12)
    if details := _reward_lines(reward):
        layout.row(details, padding=12)

    layout.section('签到日历')
    calendar_y = layout.y
    first_column, _ = calendar.monthrange(year, month)
    total_rows = (first_column + days + 6) // 7
    layout.y += WEEKDAY_HEIGHT + total_rows * (CELL_HEIGHT + CELL_GAP) - CELL_GAP + 12
    image = layout.finish('✓ 已签到  ·  描边为今天')
    _draw_calendar(image, calendar_y, first_column, days, today, signed_dates)
    return image


def _draw_calendar(image, y, first_column, days, today, signed_dates):
    draw = ImageDraw.Draw(image)
    cell_width = (WIDTH - 2 * MARGIN - 6 * CELL_GAP) // 7
    for col, label in enumerate(WEEKDAYS):
        x = MARGIN + col * (cell_width + CELL_GAP)
        draw.text((x + cell_width // 2, y + 11), label, font=load_font(20),
                  fill=SECONDARY, anchor='mm')
    y += WEEKDAY_HEIGHT
    for day in range(1, days + 1):
        row, col = divmod(first_column + day - 1, 7)
        x = MARGIN + col * (cell_width + CELL_GAP)
        top = y + row * (CELL_HEIGHT + CELL_GAP)
        checked = day in signed_dates
        current = day == today
        color = ACCENT if checked else ALERT if current else SECONDARY
        fill = TINT if checked else ALERT_TINT if current else SURFACE
        draw.rounded_rectangle(
            (x, top, x + cell_width - 1, top + CELL_HEIGHT - 1), radius=9,
            fill=fill, outline=color if current else None, width=2,
        )
        center = x + cell_width // 2
        draw.text((center, top + (16 if checked or current else 26)), str(day),
                  font=load_font(22), fill=color, anchor='mm')
        if checked:
            draw.line((center - 7, top + 36, center - 2, top + 41, center + 8, top + 30),
                      fill=ACCENT, width=3)
        elif current:
            draw.text((center, top + 38), '今日', font=load_font(16), fill=color, anchor='mm')
