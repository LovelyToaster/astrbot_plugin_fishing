"""Pure deep-sea card parameters; active adventures own immutable snapshots."""

DEEP_SEA_EFFECTS = {
    "DS01": ("深海寻金", "每个新地点的额外金币提高"),
    "DS02": ("应急氧舱", "低氧时每局自动补氧一次"),
    "DS03": ("救援保险", "降低救援的额外金币和鱼损失"),
    "DS04": ("扩容氧瓶", "增加初始氧气及本局氧气上限"),
    "DS05": ("深海秘藏", "新地点有概率额外获得1点高级货币"),
}


def roll_deep_sea_params(effect_id, tier):
    index = ("silver", "gold", "prismatic").index(tier)
    return {
        "DS01": {"coin_bonus": (0.10, 0.20, 0.30)[index]},
        "DS02": {"emergency_oxygen": (8, 12, 16)[index]},
        "DS03": {"rescue_loss_percent": (8, 5, 0)[index]},
        "DS04": {"extra_oxygen": (10, 20, 30)[index]},
        # About half of the per-run cap after eight newly explored locations.
        "DS05": {"premium_chance": (0.14, 0.26, 0.38)[index],
                 "premium_limit": (2, 4, 6)[index]},
    }[effect_id]


def build_deep_sea_snapshot(card):
    result = {"schema_version": 1, "coin_bonus": 0.0, "emergency_oxygen": 0,
              "extra_oxygen": 0, "oxygen_max": 100, "rescue_loss_percent": 10,
              "premium_chance": 0.0, "premium_limit": 0, "sources": []}
    cards = [card] if card else []
    while cards:
        current = cards.pop()
        cards.extend(current.get("gifts", []))
        for effect in current.get("effects", []):
            effect_id = effect.get("id")
            if effect_id not in DEEP_SEA_EFFECTS:
                continue
            params = effect.get("params", {})
            if params.get("abyss_reward"):
                rewards = result.setdefault("abyss_rewards", {})
                rewards[effect_id] = max(rewards.get(effect_id, 0), params["abyss_reward"])
            result["sources"].append(DEEP_SEA_EFFECTS[effect_id][0])
            for key in ("coin_bonus", "emergency_oxygen", "extra_oxygen"):
                result[key] = max(result[key], params.get(key, 0))
            result["rescue_loss_percent"] = min(
                result["rescue_loss_percent"], params.get("rescue_loss_percent", 10))
            if params.get("premium_limit", 0) > result["premium_limit"]:
                result["premium_limit"] = params["premium_limit"]
                result["premium_chance"] = params["premium_chance"]
    result["oxygen_max"] += result["extra_oxygen"]
    result["sources"] = sorted(set(result["sources"]))
    return result


def describe_deep_sea(effect):
    key = effect["id"]
    p = effect["params"]
    text = {
        "DS01": lambda: "首次探索地点额外金币提高{:.0%}".format(p["coin_bonus"]),
        "DS02": lambda: "氧气不高于20时自动补充{}氧气，每局一次".format(p["emergency_oxygen"]),
        "DS03": lambda: "救援仅损失{}%额外金币和鱼".format(p["rescue_loss_percent"]),
        "DS04": lambda: "初始氧气和本局上限增加{}".format(p["extra_oxygen"]),
        "DS05": lambda: "首次探索地点有{:.0%}概率额外获得1点高级货币，每局最多{}点".format(
            p["premium_chance"], p["premium_limit"]),
    }[key]()
    if p.get("abyss_reward"):
        condition = {"DS02": "探索至少6个新地点", "DS03": "探索至少6个新地点且未被救援",
                     "DS04": "第4至13个新地点每处"}[key]
        text += f"，深渊区{condition}另奖{p['abyss_reward']}金币"
    return DEEP_SEA_EFFECTS[key][0] + "：" + text
