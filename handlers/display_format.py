"""Player-facing formatting for gacha rewards and equipment inventories."""

from collections import OrderedDict


def _percentage(value):
    return f"{(value * 100 if value < 1 else (value - 1) * 100):.2f}%"


def equipment_entry(item, is_rod):
    rarity = item.get("rarity", 1)
    code = item.get("display_code") or f"ID{item.get('instance_id', '?')}"
    status = [f"编号 {code}"]
    if item.get("is_equipped"):
        status.append("✅ 已装备")
    status.append("🔒 已锁定" if item.get("is_locked") else "未锁定")
    lines = [f"{item.get('name', '未知装备')} · 精炼 {item.get('refine_level', 1)}  {'⭐' * max(0, int(rarity or 0))}", " · ".join(status)]
    bonuses = []
    for key, label in (("bonus_fish_quality_modifier", "鱼类品质"), ("bonus_fish_quantity_modifier", "鱼类数量"), ("bonus_coin_modifier", "金币")):
        value = item.get(key, 1.0)
        if value is not None and value > 0 and value != 1:
            bonuses.append(f"{label}加成 {_percentage(value)}")
    for key, label in (("bonus_rare_fish_chance", "稀有权重"), ("bonus_species_reroll_chance", "精准捕捞")):
        value = item.get(key, 0)
        if value is not None and value > 0:
            bonuses.append(f"{label}加成 {value * 100:.2f}%")
    if bonuses:
        lines.extend(["", "【加成】", *bonuses])
    if is_rod:
        maximum = item.get("max_durability")
        current = item.get("current_durability")
        if maximum is None:
            lines.extend(["", "耐久：无限"])
        else:
            lines.extend(["", f"耐久：{current if current is not None else '未知'}/{maximum}"])
    if item.get("description"):
        lines.extend(["", f"描述：{item['description']}"])
    return "\n".join(lines)


def equipment_pages(items, is_rod, limit=2500, per_page=10):
    """Split at equipment boundaries; exceptionally long entries get continuation pages."""
    pages, page, count, size = [], [], 0, 0
    for item in items:
        entry = equipment_entry(item, is_rod)
        if page and (count >= per_page or size + len(entry) + 2 > limit):
            pages.append(page)
            page, count, size = [], 0, 0
        while len(entry) > limit:
            split = entry.rfind("\n", 0, limit)
            if split < limit // 3:
                split = limit
            page.append(entry[:split])
            pages.append(page)
            entry = "（上件装备续）\n" + entry[split:].lstrip("\n")
            page, count, size = [], 0, 0
        page.append(entry)
        count += 1
        size += len(entry) + 2
    if page:
        pages.append(page)
    return pages


def equipment_message(items, is_rod, page_number):
    pages = equipment_pages(items, is_rod)
    if page_number < 1 or page_number > len(pages):
        return None
    name, unit, icon = ("鱼竿", "根", "🎣") if is_rod else ("饰品", "个", "💍")
    lines = [f"{icon} 我的{name} · 共 {len(items)} {unit}", f"第 {page_number}/{len(pages)} 页", "", "\n\n".join(pages[page_number - 1])]
    if page_number < len(pages):
        lines.extend(["", f"下一页：/{name} {page_number + 1}"])
    if page_number > 1:
        lines.append(f"上一页：/{name} {page_number - 1}")
    return "\n".join(lines)


def gacha_reward_lines(items):
    labels = {"rod": "🎣 鱼竿", "accessory": "💍 饰品", "bait": "🪱 鱼饵", "item": "🧰 道具", "title": "🏷️ 称号"}
    starred = [int(item.get("rarity", 0) or 0) for item in items if item.get("type") in ("rod", "accessory", "bait", "item")]
    highest = max(starred, default=0)
    grouped = OrderedDict()
    coins = 0
    for item in items:
        kind = item.get("type")
        if kind == "coins":
            coins += int(item.get("quantity", 0) or 0)
            continue
        rarity = int(item.get("rarity", 0) or 0) if kind != "title" else 0
        up = bool(item.get("is_up"))
        key = (kind, item.get("id"), item.get("name", "未知物品"), rarity, up)
        quantity = int(item.get("quantity", 1) or 1) if kind in ("item", "bait") else 1
        grouped[key] = grouped.get(key, 0) + quantity
    important, other = [], []
    for (kind, _item_id, name, rarity, up), quantity in grouped.items():
        prefix = labels.get(kind, f"🎁 {kind or '奖励'}")
        star = f"  {'⭐' * rarity}" if rarity > 0 else ""
        line = f"{prefix} · {name} ×{quantity}" + ("  🎯UP" if up else "") + star
        (important if up or (rarity and rarity == highest) else other).append(line)
    if coins:
        other.append(f"💰 金币 +{coins:,}")
    if len(items) == 1:
        return important + other
    lines = []
    if important:
        lines.extend(["【重点奖励】", *important])
    if other:
        if lines:
            lines.append("")
        lines.extend(["【其他奖励】", *other])
    return lines


def split_message(lines, limit=2500):
    """Keep lines intact where possible and never silently discard long text."""
    parts, current = [], ""
    for line in lines:
        while len(line) > limit:
            if current:
                parts.append(current)
                current = ""
            parts.append(line[:limit])
            line = "（续）" + line[limit:]
        candidate = current + ("\n" if current else "") + line
        if current and len(candidate) > limit:
            parts.append(current)
            current = line
        else:
            current = candidate
    if current:
        parts.append(current)
    if len(parts) > 1:
        return [f"第 {i}/{len(parts)} 段\n{part}" for i, part in enumerate(parts, 1)]
    return parts
