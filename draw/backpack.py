import asyncio
from datetime import datetime
from typing import Any, Dict

from PIL import Image

from ..utils import to_percentage
from .player_cards import (
    ACCENT, ALERT, ALERT_TINT, GOLD, INK, POSITIVE, RARITY_STAR, SECONDARY, TINT, PlayerCardLayout,
    avatar_badge, durability_line,
)
from .utils import get_user_avatar, run_in_thread


SECTIONS = (('rods', '鱼竿'), ('accessories', '饰品'), ('baits', '鱼饵'), ('items', '道具'))
REFINED = '#664188'


def _backpack_summary(layout, data):
    counts = [f"{label} {data.get(f'total_{key}', len(data.get(key, []))):,}"
              for key, label in SECTIONS]
    total_value = sum(
        entry.get('rarity', 1) * 1000 * (1 + max(entry.get('refine_level', 1) - 1, 0) * 0.5)
        for key in ('rods', 'accessories') for entry in data.get(key, [])
    )
    total_value += sum(
        entry.get('rarity', 1) * 100 * entry.get('quantity', 0)
        for key in ('baits', 'items') for entry in data.get(key, [])
    )
    value_label = '已显示物品估值' if data.get('is_truncated') else '物品估值'
    value = ((f'{value_label}  ', SECONDARY), (f'{int(total_value):,} 金币', GOLD))
    layout.row([
        ('  ·  '.join(counts), 24, INK),
        (value, 22, SECONDARY),
    ], fill=TINT)


def _equipment_lines(entry, is_rod):
    code = entry.get('display_code') or f"ID{entry.get('instance_id', 'N/A')}"
    equipped = entry.get('is_equipped', False)
    status = (('已装备' if equipped else '未装备', POSITIVE if equipped else SECONDARY),)
    if entry.get('is_locked'):
        status += ((' · ', SECONDARY), ('已锁定', ACCENT))
    rarity = entry.get('rarity', 1)
    refine = entry.get('refine_level', 1)
    identity = ((f'{RARITY_STAR} {rarity}', GOLD if rarity >= 8 else INK), (' · ', SECONDARY),
                (f'精炼 {refine}', REFINED if refine >= 6 else INK), (' · ', SECONDARY), (code, ACCENT))
    lines = [
        (entry['name'], 27, INK),
        (identity, 22, INK),
        (status, 21, SECONDARY),
    ]
    if is_rod:
        lines.append(durability_line(entry))
    modifiers = (
        ('bonus_fish_quality_modifier', '品质'),
        ('bonus_fish_quantity_modifier', '数量'),
    )
    bonuses = [(label, to_percentage(value)) for key, label in modifiers
               if (value := entry.get(key, 1.0)) and value > 0 and value != 1]
    if bonuses:
        lines.append(_bonus_line(*bonuses))
    if not is_rod and (value := entry.get('bonus_coin_modifier', 1.0)) and value > 0 and value != 1:
        lines.append(_bonus_line(('金币加成', to_percentage(value))))
    rare = entry.get('bonus_rare_fish_chance') or 0
    precision = entry.get('bonus_species_reroll_chance') or 0
    if rare > 0:
        lines.append(_bonus_line(('稀有权重', f'{rare * 100:.2f}%')))
    if precision > 0:
        lines.append(_bonus_line(('精准捕捞', f'{precision * 100:.2f}%')))
    description = entry.get('description')
    return lines, [(description, 20, SECONDARY)] if description else []


def _bonus_line(*bonuses):
    parts = []
    for label, value in bonuses:
        if parts:
            parts.append((' · ', SECONDARY))
        parts.extend(((f'{label} ', INK), (value, ACCENT)))
    return tuple(parts), 21, INK


def _supply_lines(entry, is_bait):
    code = f"B{entry.get('bait_id') or 0}" if is_bait else f"D{entry.get('item_id') or 0}"
    rarity = entry.get('rarity', 1)
    identity = ((f'{RARITY_STAR} {rarity}', GOLD if rarity >= 8 else INK), (' · ', SECONDARY), (code, ACCENT),
                (' · ', SECONDARY), (f"数量 {entry.get('quantity', 0):,}", INK))
    lines = [
        (entry['name'], 27, INK),
        (identity, 22, INK),
    ]
    if is_bait:
        duration = entry.get('duration_minutes', 0)
        if duration > 0:
            lines.append((f'持续 {duration} 分钟', 21, INK))
    else:
        lines.append(('消耗品' if entry.get('is_consumable') else '非消耗品', 21, SECONDARY))
    description = entry.get('effect_description')
    return lines, [(f'效果  {description}', 20, SECONDARY)] if description else []


def _draw_backpack(user_data, avatar=None, *, timed_out=False):
    layout = PlayerCardLayout(rarity_stars=True)
    nickname = user_data.get('nickname') or '未知玩家'
    layout.heading('背包', nickname, avatar_badge(nickname, avatar, size=48), compact=True)
    _backpack_summary(layout, user_data)
    if timed_out:
        layout.row([
            ('背包图片生成超时', 24, ALERT),
            ('发送 /鱼竿、/饰品、/鱼饵 或 /道具 查看分类。', 20, INK),
        ], fill=ALERT_TINT)
    else:
        if user_data.get('is_truncated'):
            layout.row([('背包较满，图片仅显示部分物品。可用分类指令查看。', 20, ALERT)],
                       fill=ALERT_TINT, padding=12)
        for key, label in SECTIONS:
            entries = user_data.get(key, [])
            total = user_data.get(f'total_{key}', len(entries))
            count = f'{len(entries):,} / {total:,}' if total != len(entries) else f'{total:,}'
            layout.section(f'{label}  {count}')
            if not entries:
                layout.row([('暂无物品', 21, SECONDARY)], padding=12)
                continue
            if key in ('rods', 'accessories'):
                cards = [_equipment_lines(entry, key == 'rods') for entry in entries]
            else:
                cards = [_supply_lines(entry, key == 'baits') for entry in entries]
            layout.two_column_grid(cards)
    return layout.finish(f"生成时间 {datetime.now():%Y-%m-%d %H:%M:%S}")


async def draw_backpack_image(user_data: Dict[str, Any], data_dir: str, avatar_config: dict = None) -> Image.Image:
    total = sum(len(user_data.get(key, [])) for key, _ in SECTIONS)
    avatar = None

    async def render():
        nonlocal avatar
        if user_id := user_data.get('user_id'):
            avatar = await get_user_avatar(user_id, data_dir, 48, avatar_config)
        return await run_in_thread(_draw_backpack, user_data, avatar)

    try:
        return await asyncio.wait_for(render(), timeout=20.0 if total > 100 else 30.0)
    except asyncio.TimeoutError:
        return _draw_backpack(user_data, avatar, timed_out=True)


def get_user_backpack_data(inventory_service, user_id: str, max_items_per_category: int = 50) -> Dict[str, Any]:
    """
    获取用户背包数据（带智能过滤）
    
    当装备数量过多时，自动过滤只显示5星以上装备，以提升性能和可读性
    
    Args:
        inventory_service: 库存服务
        user_id: 用户ID
        max_items_per_category: 每个分类最多显示的物品数量（默认50）
    
    Returns:
        包含用户背包信息的字典
    """
    # 获取鱼竿库存
    rod_result = inventory_service.get_user_rod_inventory(user_id)
    all_rods = rod_result.get('rods', []) if rod_result.get('success') else []
    
    # 获取饰品库存
    accessory_result = inventory_service.get_user_accessory_inventory(user_id)
    all_accessories = accessory_result.get('accessories', []) if accessory_result.get('success') else []
    
    # 获取鱼饵库存
    bait_result = inventory_service.get_user_bait_inventory(user_id)
    all_baits = bait_result.get('baits', []) if bait_result.get('success') else []
    
    # 获取道具库存
    item_result = inventory_service.get_user_item_inventory(user_id)
    all_items = item_result.get('items', []) if item_result.get('success') else []
    
    # 智能过滤：装备过多时只显示5星以上
    filtered_rods = all_rods
    filtered_accessories = all_accessories
    rods_filtered = False
    accessories_filtered = False
    
    # 鱼竿过多时过滤
    if len(all_rods) > 30:
        high_rarity_rods = [r for r in all_rods if r.get('rarity', 1) >= 5]
        if len(high_rarity_rods) > 0:
            # 即使5星以上也限制最多100项
            filtered_rods = high_rarity_rods[:min(100, max_items_per_category)]
            rods_filtered = True
        else:
            # 如果没有5星以上，按稀有度排序取前N个
            filtered_rods = sorted(all_rods, key=lambda x: x.get('rarity', 1), reverse=True)[:max_items_per_category]
            rods_filtered = True
    else:
        filtered_rods = all_rods[:max_items_per_category]
    
    # 饰品过多时过滤
    if len(all_accessories) > 30:
        high_rarity_accessories = [a for a in all_accessories if a.get('rarity', 1) >= 5]
        if len(high_rarity_accessories) > 0:
            # 即使5星以上也限制最多100项
            filtered_accessories = high_rarity_accessories[:min(100, max_items_per_category)]
            accessories_filtered = True
        else:
            # 如果没有5星以上，按稀有度排序取前N个
            filtered_accessories = sorted(all_accessories, key=lambda x: x.get('rarity', 1), reverse=True)[:max_items_per_category]
            accessories_filtered = True
    else:
        filtered_accessories = all_accessories[:max_items_per_category]
    
    # 鱼饵和道具仍使用数量限制
    filtered_baits = all_baits[:max_items_per_category]
    filtered_items = all_items[:max_items_per_category]
    
    # 判断是否被截断或过滤
    is_truncated = (len(all_rods) > len(filtered_rods) or 
                   len(all_accessories) > len(filtered_accessories) or
                   len(all_baits) > len(filtered_baits) or
                   len(all_items) > len(filtered_items))
    
    return {
        'user_id': user_id,
        'nickname': user_id,
        'rods': filtered_rods,
        'accessories': filtered_accessories,
        'baits': filtered_baits,
        'items': filtered_items,
        'total_rods': len(all_rods),
        'total_accessories': len(all_accessories),
        'total_baits': len(all_baits),
        'total_items': len(all_items),
        'displayed_rods': len(filtered_rods),
        'displayed_accessories': len(filtered_accessories),
        'is_truncated': is_truncated,
        'rods_filtered': rods_filtered,
        'accessories_filtered': accessories_filtered
    }
