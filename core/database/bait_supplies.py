"""鱼饵商店首批商品。已有商品的价格、限购和营业状态由后台管理。"""

BAIT_SHOP_NAME = "鱼饵商店"
BAIT_SUPPLY_CATEGORY = "bait_supply"

_OFFERS = (
    ("亮片拟饵", "亮片拟饵", "长期使用，上钩率 +4 个百分点。", 1, 50, 1),
    ("活虾图鉴包", "活虾", "冲四至五星图鉴。稀有配额耗尽时自动留存。", 10, 3500, None),
    ("价值连城补给包", "价值连城饵", "提高金币鱼估值，每竿增值最多 60 金币。", 30, 540, None),
)


def seed_bait_supplies(cursor):
    stock = dict(cursor.execute("SELECT name, bait_id FROM baits").fetchall())
    if not any(bait in stock for _, bait, *_ in _OFFERS):
        return
    cursor.execute("SELECT shop_id FROM shops WHERE name = ? ORDER BY shop_id LIMIT 1", (BAIT_SHOP_NAME,))
    shop = cursor.fetchone()
    if shop:
        shop_id = shop[0]
    else:
        cursor.execute("""
            INSERT INTO shops (name, description, shop_type, is_active, sort_order)
            VALUES (?, '提供常驻拟饵、图鉴用饵和金币补给。', 'normal', 1, 100)
        """, (BAIT_SHOP_NAME,))
        shop_id = cursor.lastrowid

    for position, (name, bait, description, quantity, price, limit) in enumerate(_OFFERS):
        if bait not in stock:
            continue
        cursor.execute("SELECT 1 FROM shop_items WHERE shop_id = ? AND name = ?", (shop_id, name))
        if cursor.fetchone():
            continue
        cursor.execute("""
            INSERT INTO shop_items (shop_id, name, description, category, per_user_limit, sort_order)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (shop_id, name, description, BAIT_SUPPLY_CATEGORY, limit, 10 + position))
        item_id = cursor.lastrowid
        cursor.execute("""
            INSERT INTO shop_item_costs (item_id, cost_type, cost_amount)
            VALUES (?, 'coins', ?)
        """, (item_id, price))
        cursor.execute("""
            INSERT INTO shop_item_rewards (item_id, reward_type, reward_item_id, reward_quantity)
            VALUES (?, 'bait', ?, ?)
        """, (item_id, stock[bait], quantity))
