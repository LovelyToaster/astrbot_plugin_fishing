"""Provision the approved nine-star pool against an explicitly selected database.

Run only after migration 072. All checks and inserts occur in one transaction;
existing templates, pools, player data, UP choices and pity are never modified.
"""
import argparse
import os
import sqlite3

POOL_NAME = "创世装备补给池"
EXISTING = {
    ("rod", 6): ("深渊主宰", "时渊垂钓者", "万界归墟"),
    ("accessory", 6): ("星海秘纹", "永潮核心", "深界王冠"),
    ("rod", 7): ("天穹垂世者", "终焉海神裁决"),
    ("accessory", 7): ("寰宇渔神遗物", "归墟星海圣印"),
    ("rod", 8): ("海皇至尊竿", "星海龙吟竿", "归墟垂仙杆", "创世海神竿"),
    ("accessory", 8): ("海皇聚宝珠", "潮汐神印", "龙宫辟水符", "海神金冠"),
}
NEW_RODS = (
    ("万象归海竿", 1.78, 1.50, 0.58, 4500, 0.18),
    ("太初星潮竿", 1.72, 1.55, 0.54, 4300, 0.22),
)
NEW_ACCESSORIES = (
    ("太初海神印", 2.20, 1.60, 0.48, 1.55, 0.18),
    ("万潮聚宝珠", 2.12, 1.54, 0.44, 1.65, 0.22),
)
WEIGHTS = {6: 1300, 7: 300, 8: 75, 9: 100}


def provision(conn, apply=False):
    """Check all inputs and return the proposed IDs; rollback unless apply=True."""
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("BEGIN IMMEDIATE")
    try:
        integrity = conn.execute("PRAGMA integrity_check(1)").fetchone()
        if not integrity or integrity[0] != "ok":
            raise ValueError("数据库完整性检查失败: {}".format(integrity[0] if integrity else "无结果"))
        if conn.execute("SELECT 1 FROM gacha_pools WHERE name=?", (POOL_NAME,)).fetchone():
            raise ValueError("创世装备池名称已存在，请先核对，未作任何更改")
        entries = []
        for (kind, rarity), names in EXISTING.items():
            table, key = ("rods", "rod_id") if kind == "rod" else ("accessories", "accessory_id")
            for name in names:
                row = conn.execute("SELECT {}, rarity FROM {} WHERE name=?".format(key, table), (name,)).fetchone()
                if row is None or row[1] != rarity:
                    raise ValueError("缺少或星级不匹配: {} {}".format(kind, name))
                entries.append((kind, row[0], rarity))
        for name, quality, quantity, rare, durability, chance in NEW_RODS:
            if conn.execute("SELECT 1 FROM rods WHERE name=?", (name,)).fetchone():
                raise ValueError("鱼竿名称已存在: " + name)
            cursor = conn.execute("""INSERT INTO rods
                (name,description,rarity,source,bonus_fish_quality_modifier,bonus_fish_quantity_modifier,
                 bonus_rare_fish_chance,durability,bonus_species_reroll_chance)
                VALUES (?, ?, 9, 'gacha', ?, ?, ?, ?, ?)""",
                (name, "蕴含星海之力的九星鱼竿。", quality, quantity, rare, durability, chance))
            entries.append(("rod", cursor.lastrowid, 9))
        for name, quality, quantity, rare, coin, chance in NEW_ACCESSORIES:
            if conn.execute("SELECT 1 FROM accessories WHERE name=?", (name,)).fetchone():
                raise ValueError("饰品名称已存在: " + name)
            cursor = conn.execute("""INSERT INTO accessories
                (name,description,rarity,slot_type,bonus_fish_quality_modifier,bonus_fish_quantity_modifier,
                 bonus_rare_fish_chance,bonus_coin_modifier,bonus_species_reroll_chance)
                VALUES (?, ?, 9, 'general', ?, ?, ?, ?, ?)""",
                (name, "汇聚海洋力量的九星饰品。", quality, quantity, rare, coin, chance))
            entries.append(("accessory", cursor.lastrowid, 9))
        cursor = conn.execute("""INSERT INTO gacha_pools
            (name,description,cost_coins,cost_premium_currency,is_limited_time,open_until)
            VALUES (?, ?, 1200000, 0, 0, NULL)""",
            (POOL_NAME, "六至九星装备补给，九星基础概率4%。"))
        pool_id = cursor.lastrowid
        conn.executemany("""INSERT INTO gacha_pool_items
            (gacha_pool_id,item_type,item_id,quantity,weight) VALUES (?,?,?,1,?)""",
            [(pool_id, kind, item_id, WEIGHTS[rarity]) for kind, item_id, rarity in entries])
        if len(entries) != 22 or sum(WEIGHTS[rarity] for _, _, rarity in entries) != 10000:
            raise ValueError("奖品数量或总权重异常")
        if conn.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("外键检查失败")
        if conn.execute("PRAGMA integrity_check(1)").fetchone()[0] != "ok":
            raise ValueError("写入后的完整性检查失败")
        result = {"pool_id": pool_id, "entries": len(entries), "weight": 10000, "applied": apply}
        if apply:
            conn.commit()
        else:
            conn.rollback()
        return result
    except Exception:
        conn.rollback()
        raise


def main():
    parser = argparse.ArgumentParser(description="检查或写入九星装备及创世池；默认仅演练并回滚")
    parser.add_argument("database", help="现有数据库路径")
    parser.add_argument("--apply", action="store_true", help="确认写入指定数据库")
    args = parser.parse_args()
    if not os.path.isfile(args.database):
        parser.error("数据库文件不存在")
    with sqlite3.connect(args.database) as conn:
        print(provision(conn, apply=args.apply))


if __name__ == "__main__":
    main()
