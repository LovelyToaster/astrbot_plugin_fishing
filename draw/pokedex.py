import asyncio
from datetime import datetime
from functools import lru_cache
from typing import Any, Dict

from PIL import Image, ImageDraw

from .player_cards import ACCENT, GOLD, INK, SECONDARY, TINT, PlayerCardLayout, avatar_badge
from .utils import async_save_image, get_fish_icon, get_user_avatar, run_in_thread


FISH_PER_PAGE = 20
ICON_SIZE = 60


def format_weight(g):
    """将克转换为更易读的单位 (kg, t)"""
    if g is None:
        return "0g"
    if g >= 1000000:
        return f"{g / 1000000:.2f}t"
    if g >= 1000:
        return f"{g / 1000:.2f}kg"
    return f"{g}g"

@lru_cache(maxsize=1)
def _fish_placeholder():
    icon = Image.new('RGBA', (ICON_SIZE, ICON_SIZE))
    draw = ImageDraw.Draw(icon)
    draw.rounded_rectangle((0, 0, 59, 59), radius=12, fill=TINT)
    draw.polygon(((21, 30), (12, 22), (12, 38)), fill=ACCENT)
    draw.ellipse((17, 20, 47, 40), fill=ACCENT)
    draw.ellipse((37, 26, 40, 29), fill=TINT)
    return icon


def _fish_lines(fish):
    first_caught = fish.get('first_caught_time')
    if isinstance(first_caught, datetime):
        first_caught = first_caught.strftime('%Y-%m-%d %H:%M')
    elif first_caught:
        first_caught = str(first_caught).split('.')[0]
    count = fish.get('total_caught', 0) or 0
    rarity = fish.get('rarity', 1)
    badges = [f'{rarity} 星']
    if tag := fish.get('event_tag'):
        badges.append(f'活动 · {tag}')
    if str(fish.get('sell_currency') or '').strip().lower() == 'premium':
        badges.append(f"基础价值 {fish.get('value', fish.get('base_value', 0))} 高级货币")
    lines = [
        (fish.get('name') or '未知鱼', 26, INK),
        ('  ·  '.join(badges), 20, GOLD),
        (f"累计 {count:,} 条 · 总重 {format_weight(fish.get('total_weight', 0))}", 20, INK),
        (f"最轻 {format_weight(fish.get('min_weight', 0))} · 最重 {format_weight(fish.get('max_weight', 0))}",
         20, SECONDARY),
        (f"首次捕获 {first_caught or '未知'}", 19, SECONDARY),
    ]
    if description := fish.get('description'):
        lines.append((description, 19, SECONDARY))
    return lines


def _render_pokedex(data, nickname, avatar, page, total_pages, fish, icons):
    tag = data.get('event_tag')
    layout = PlayerCardLayout()
    layout.heading('鱼类图鉴', nickname, avatar_badge(nickname, avatar, size=56), tag)
    unlocked = data.get('unlocked_fish_count', 0)
    total = data.get('total_fish_count', 0)
    remaining = max(0, total - unlocked)
    layout.row([
        (f'已收集 {unlocked:,} / {total:,} 种', 29, ACCENT),
        (f'未收集 {remaining:,} 种  ·  第 {page} / {total_pages} 页', 21, INK),
    ], fill=TINT, padding=12)
    if not fish:
        layout.row([('暂无已收集鱼类', 23, SECONDARY)], padding=12)
    for entry, icon in zip(fish, icons):
        layout.row(_fish_lines(entry), padding=12, icon=icon or _fish_placeholder())
    next_page = f" {tag}" if tag else ''
    return layout.finish(f'第 {page} / {total_pages} 页  ·  /图鉴{next_page} [页码]')


async def draw_pokedex(pokedex_data: Dict[str, Any], user_info: Dict[str, Any], output_path: str,
                       page: int = 1, data_dir: str = None, avatar_config: dict = None):
    entries = pokedex_data.get('pokedex', [])
    total_pages = max(1, (len(entries) + FISH_PER_PAGE - 1) // FISH_PER_PAGE)
    page = max(1, min(page, total_pages))
    start = (page - 1) * FISH_PER_PAGE
    fish = entries[start:start + FISH_PER_PAGE]

    async def fetch_icon(url):
        if not url or not data_dir:
            return None
        try:
            return await get_fish_icon(url, data_dir, ICON_SIZE)
        except Exception:
            return None

    avatar = None
    if data_dir and user_info.get('user_id'):
        avatar = await get_user_avatar(user_info['user_id'], data_dir, 56, avatar_config)
    icons = await asyncio.gather(*(fetch_icon(entry.get('icon_url')) for entry in fish))
    image = await run_in_thread(_render_pokedex, pokedex_data, user_info.get('nickname') or '玩家',
                                avatar, page, total_pages, fish, icons)
    await async_save_image(image, output_path, compress_level=2)
