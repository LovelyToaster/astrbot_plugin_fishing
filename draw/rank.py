from typing import Dict, List

from .player_cards import ACCENT, GOLD, INK, SECONDARY, SURFACE, TINT, PlayerCardLayout, avatar_badge


def format_large_number(number):
    """将大数字格式化为带单位的字符串（K、M、B等）"""
    if number < 1000:
        return str(number)
    elif number < 1000000:
        return f"{number/1000:.1f}K".replace(".0K", "K")
    elif number < 1000000000:
        return f"{number/1000000:.1f}M".replace(".0M", "M")
    else:
        return f"{number/1000000000:.1f}B".replace(".0B", "B")

def draw_fishing_ranking(user_data: List[Dict], output_path: str, ranking_type: str = "coins", avatars=None):
    field, title, unit = {
        "coins": ("coins", "钓鱼金币榜", "金币"),
        "max_coins": ("max_coins", "历史金币榜", "金币"),
        "fish_count": ("fish_count", "钓获数量榜", "条"),
        "total_weight_caught": ("total_weight_caught", "钓获重量榜", "克"),
    }.get(ranking_type, ("coins", "钓鱼金币榜", "金币"))
    layout = PlayerCardLayout()
    layout.heading(title, subtitle="前 10 名")
    if not user_data:
        layout.row([("暂无排行记录", 24, SECONDARY)])
    for index, user in enumerate(user_data[:10], start=1):
        value = user.get(field, 0) or 0
        name = user.get("nickname") or "未知玩家"
        identity = [(f"第 {index} 名", 19, GOLD if index <= 3 else ACCENT), (name, 25, INK)]
        if player_title := user.get("title"):
            identity.append((str(player_title), 20, SECONDARY))
        equipment = f"{user.get('fishing_rod') or '普通鱼竿'} / {user.get('accessory') or '无饰品'}"
        identity.append((equipment, 19, SECONDARY))
        figures = [(f"{value:,} {unit}", 25, INK)]
        if field != "fish_count":
            figures.append((f"钓获 {user.get('fish_count', 0):,} 条", 19, SECONDARY))
        if field != "total_weight_caught":
            figures.append((f"总重 {user.get('total_weight_caught', 0):,} 克", 19, SECONDARY))
        if field != "coins":
            figures.append((f"当前 {user.get('coins', 0):,} 金币", 19, SECONDARY))
        icon = None
        if ranking_type == "max_coins":
            icon = avatar_badge(name, (avatars or {}).get(str(user.get("user_id") or "")))
        layout.row(identity, figures, fill=TINT if index <= 3 else SURFACE,
                   align_right=(1,), padding=12, icon=icon)
    layout.finish().save(output_path, compress_level=2)
