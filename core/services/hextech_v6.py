"""新版快照参数。旧快照只读，不在结算时重新生成。"""

TIERS = ("silver", "gold", "prismatic")
PRICE_SCALE = {
    "C06": .70, "G02": .78, "P05": .65, "P08": .60, "S03": .85,
    "C17": .60, "P04": .86, "P01": .83, "C10": 1.25,
    "S09": 1.2, "S10": 1.2, "G09": 1.2, "C19": 1.2, "C20": 1.2,
}
EXTRAS = {
    "low_value_reroll_chance": {
        "C04": (.23, .36, .52), "C03": (.18, .32, .46), "S02": (.32,)*3,
        "C16": (.07, .12, .18), "G08": (.24,)*3, "P02": (.35,)*3,
    },
    "empty_retry_chance": {
        "C02": (.07, .13, .19), "C01": (.06, .10, .15), "P10": (.26,)*3,
    },
    "rare_quality_chance": {
        "C13": (.04, .07, .10), "C14": (.03, .05, .08),
        "G03": (.07,)*3, "P09": (.09,)*3,
    },
    "species_reroll_chance": {"C08": (.09, .17, .28)},
}


def apply_balance(card, gift=False, side=False, fishing=True):
    """仅处理刚生成的卡，含预生成的隐藏赠卡。"""
    if fishing:
        card["balance_version"] = 6
    i = TIERS.index(card["tier"])
    scale = .25 if gift else 1
    for effect in card["effects"]:
        key, p = effect["id"], effect["params"]
        if side:
            apply_side(key, p, i, scale)
        if not fishing:
            continue
        for field in ("price_1_5", "price_6_8", "quality_price_1_5", "quality_price_6_8"):
            if field in p:
                p[field] *= PRICE_SCALE.get(key, 1)
        for field, values in EXTRAS.items():
            if key in values:
                p[field] = values[key][i] * scale
        if key in ("C11", "G05"):
            p.update(
                lucky_chance=((.30, .40, .50)[i] if key == "C11" else .40) * scale,
                lucky_price_1_5=(.25, .40, .55)[i] if key == "C11" else .63,
                lucky_price_6_8=(.04, .08, .11)[i] if key == "C11" else .09,
            )
        if key in ("C34", "S17", "G17", "P17"):
            p.update(premium_base=(.014, .017, .020)[i] * scale,
                     premium_chance=.0018 * scale)
        if key in ("P06", "G01", "S01"):
            p["empty_retry_chance"] *= .85
        if key in ("C16", "G08", "P02"):
            p["break_bonus"] *= 3
    for child in card.get("gifts", []):
        apply_balance(child, True, side, fishing)
    return card


def price_after_cap(value, tier, rarity):
    limits = (.20, .34, .45) if rarity <= 5 else (.035, .06, .08)
    limit = limits[TIERS.index(tier)]
    return min(value, limit) + max(0, value - limit) * .32


def apply_side(key, p, i, scale):
    if key in ("C21", "C22", "C23", "S11", "G11", "P11"):
        p.update(first_rate=(.15, .22, .30)[i] * scale,
                 first_cap=int((5000, 8000, 12000)[i] * scale))
    elif key == "C26":
        p.update(chance=(.4, .55, .7)[i], fraction=(.04, .06, .08)[i] * scale,
                 bonus_cap=int((15000, 30000, 55000)[i] * scale))
    elif key in ("S12", "P12"):
        p["chance"] = (.45 if key == "S12" else .42) * scale
    elif key in ("C27", "G13", "P13"):
        p["protect_free_value"] = True
    elif key in ("C29", "P14"):
        p.update(chance=(.25, .35, .45)[i] if key == "C29" else 1,
                 fraction=.2 * scale, bonus_cap=int((20000 if key == "C29" else 60000) * scale))
    elif key == "G15":
        p["chance"] *= .8
    elif key == "C31":
        p.update(chance=.5, fraction=(.06, .08, .10)[i] * scale)
    elif key == "C32":
        p["min_level"] = 2
    elif key == "G16":
        p["bonus_cap"] = .25 * scale
    elif key == "P15":
        p.update(chance=.6, fraction=.15 * scale)
    elif key == "P16":
        p["milestones"] = {"3": .1 * scale, "6": .2 * scale, "10": .3 * scale}
    elif key in ("DS02", "DS03", "DS04"):
        amounts = {"DS02": (6000, 11000, 16000), "DS03": (5000, 9500, 14000),
                   "DS04": (1200, 2100, 3000)}
        p["abyss_reward"] = int(amounts[key][i] * scale)


def diversify(original, rng, pure, counts, history, siblings, weight):
    """仅在实验开启时同档重抽，保留首次合法结果兜底。"""
    from .hextech_effects import EFFECTS, roll_card
    card = original
    for attempt in range(9):
        ids = {e["id"] for e in card["effects"]}
        mixed = any(EFFECTS[k]["operation"] not in ("bonus", "fishing") for k in ids)
        if (pure or mixed) and not ({"C11", "G05"} <= ids or {"C04", "G07"} <= ids):
            return card
        if attempt == 8:
            break
        try:
            card = roll_card(original["tier"], rng, fishing_only=pure, effect_counts=counts,
                             history_weights=history, sibling_effect_ids=siblings,
                             same_group_weight=weight)
        except ValueError:
            break
    return original
