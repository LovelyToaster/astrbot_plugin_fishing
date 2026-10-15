"""Pure event rules shared by deep-sea gameplay and its economy simulator."""

from __future__ import annotations

import math
import random
from typing import Any, Dict, Iterable, List, Optional


PREMIUM_VALUE = 5000  # Reporting estimate only; premium is outside the cargo budget.
PREMIUM_REWARD_QUARTERS = {"浅海区": 8, "深海区": 10, "深渊区": 9}
ITEM_EFFECT_WHITELIST = {"RESET_FISHING_COOLDOWN", "FORECAST_WIPE_BOMB"}
MAX_FISH_PER_SESSION = 8
MAX_BAIT_PER_SESSION = 12
MAX_ITEMS_PER_SESSION = 2
ZONE_REWARD_MULTIPLIER = {"浅海区": 7.0, "深海区": 7.0, "深渊区": 5.5}

EVENTS: Dict[str, Dict[str, Any]] = {
    "fish_school": {"name": "鱼群", "weights": {"浅海区": 22, "深海区": 18, "深渊区": 13}, "dangerous": False},
    "treasure_chest": {"name": "宝箱", "weights": {"浅海区": 9, "深海区": 8, "深渊区": 9}, "dangerous": False},
    "current": {"name": "暗流", "weights": {"浅海区": 8, "深海区": 9, "深渊区": 8}, "dangerous": True},
    "shark": {"name": "鲨鱼", "weights": {"浅海区": 7, "深海区": 8, "深渊区": 8}, "dangerous": True},
    "giant_octopus": {"name": "巨型章鱼", "weights": {"浅海区": 4, "深海区": 7, "深渊区": 8}, "dangerous": True},
    "deep_lord": {"name": "深海之主", "weights": {"浅海区": 0, "深海区": 0, "深渊区": 3}, "dangerous": True},
    "mermaid": {"name": "人鱼公主", "weights": {"浅海区": 7, "深海区": 6, "深渊区": 4}, "dangerous": False},
    "volcano": {"name": "海底火山", "weights": {"浅海区": 3, "深海区": 6, "深渊区": 8}, "dangerous": True},
    "shipwreck": {"name": "古代沉船", "weights": {"浅海区": 7, "深海区": 9, "深渊区": 8}, "dangerous": True},
    "algae": {"name": "发光海藻", "weights": {"浅海区": 12, "深海区": 7, "深渊区": 4}, "dangerous": False},
    "rift": {"name": "深渊裂隙", "weights": {"浅海区": 2, "深海区": 5, "深渊区": 7}, "dangerous": True},
    "jellyfish": {"name": "水母群", "weights": {"浅海区": 9, "深海区": 9, "深渊区": 9}, "dangerous": True},
    "supply_station": {"name": "补给站", "weights": {"浅海区": 8, "深海区": 6, "深渊区": 4}, "dangerous": False},
    "ruins": {"name": "海底遗迹", "weights": {"浅海区": 5, "深海区": 7, "深渊区": 9}, "dangerous": False},
    "ghost_ship": {"name": "幽灵商船", "weights": {"浅海区": 3, "深海区": 5, "深渊区": 5}, "dangerous": False},
    "pearl_bed": {"name": "珍珠贝场", "weights": {"浅海区": 6, "深海区": 5, "深渊区": 5}, "dangerous": False},
    "submarine": {"name": "废弃潜艇", "weights": {"浅海区": 2, "深海区": 5, "深渊区": 6}, "dangerous": False},
    "storm": {"name": "海底风暴", "weights": {"浅海区": 1, "深海区": 4, "深渊区": 7}, "dangerous": True},
}

CHOICES: Dict[str, List[Dict[str, str]]] = {
    "shark": [
        {"id": "1", "label": "绕行", "detail": "损失6氧气，危险降低1级"},
        {"id": "2", "label": "搏斗", "detail": "成功率随危险下降；成功获得金币，失败受伤并损失部分货舱"},
    ],
    "giant_octopus": [
        {"id": "1", "label": "放弃少量货物脱身", "detail": "损失10%未保护战利品，损失5氧气"},
        {"id": "2", "label": "强行突围", "detail": "成功率50%；失败损失20%货物并受伤"},
    ],
    "deep_lord": [
        {"id": "1", "label": "安全撤离", "detail": "保全当前货舱，结束本局"},
        {"id": "2", "label": "挑战首领", "detail": "成功率会随危险降低；成功获得高额战利品，失败损失20%货舱"},
    ],
    "shipwreck": [
        {"id": "1", "label": "搜外围", "detail": "获得鱼饵并恢复5氧气"},
        {"id": "2", "label": "进入船舱", "detail": "成功率60%；成功获得金币，失败损失20%货舱"},
    ],
    "rift": [
        {"id": "1", "label": "绕行", "detail": "损失6氧气，危险降低1级"},
        {"id": "2", "label": "穿越", "detail": "成功率60%；成功获得金币和声呐，失败损失15%货舱并额外耗氧"},
    ],
    "storm": [
        {"id": "1", "label": "躲避风暴", "detail": "损失8氧气，危险降低1级"},
        {"id": "2", "label": "迎风突围", "detail": "成功率55%；成功获得金币，失败损失20%货舱并受伤"},
    ],
    "mermaid": [
        {"id": "1", "label": "接受氧气补给", "detail": "恢复20氧气；若受伤，解除受伤状态"},
        {"id": "2", "label": "接受人鱼祝福", "detail": "获得祝福：下次宝箱金币提高50%"},
    ],
    "supply_station": [
        {"id": "1", "label": "补充氧气", "detail": "恢复25氧气；若受伤，解除受伤状态"},
        {"id": "2", "label": "取得护盾", "detail": "抵挡一次货舱损失"},
    ],
    "ghost_ship": [
        {"id": "1", "label": "购买护盾", "detail": "按本局金币余额和明确标价购买"},
        {"id": "2", "label": "离开商船", "detail": "不花钱，保全当前货物"},
    ],
}
CHOICE_EVENTS = frozenset(CHOICES)


def select_event(state: Dict[str, Any], rng: Any = random) -> str:
    """Draw one weighted event, respecting the deep-lord gate and repeat rule."""
    zone = state["zone"]
    weights: Dict[str, float] = {}
    for key, event in EVENTS.items():
        weight = float(event["weights"].get(zone, 0))
        if key == "deep_lord" and state["round"] < int(state["max_rounds"]) - 1:
            weight = 0
        if key == "deep_lord" and state.get("deep_lord_seen"):
            weight = 0
        if key == state.get("last_event"):
            weight = 0
        if event["dangerous"]:
            weight *= 1 + 0.12 * int(state.get("danger", 0))
        else:
            weight *= max(0.65, 1 - 0.04 * int(state.get("danger", 0)))
        weights[key] = weight
    if not any(weights.values()):
        weights = {key: float(event["weights"].get(zone, 0)) for key, event in EVENTS.items()}
    key = rng.choices(list(weights), weights=list(weights.values()), k=1)[0]
    if key == "deep_lord":
        state["deep_lord_seen"] = True
    return key


def make_pending_event(event_key: str, danger: int = 0, fee: int = 0,
                       cargo_coins: int = 0, has_shield: bool = False) -> Dict[str, Any]:
    event = EVENTS[event_key]
    options = [dict(option) for option in CHOICES[event_key]]
    probability = {
        "shark": max(30, 62 - danger * 8),
        "giant_octopus": max(25, 50 - danger * 6),
        "deep_lord": max(30, 68 - danger * 8),
        "shipwreck": max(35, 60 - danger * 5),
        "rift": max(30, 60 - danger * 6),
        "storm": max(25, 55 - danger * 7),
    }.get(event_key)
    details = {
        "shark": "成功率{}%；失败受伤并损失10%货舱".format(probability),
        "giant_octopus": "成功率{}%；失败损失20%货舱并受伤".format(probability),
        "deep_lord": "成功率{}%；成功获金币、高级货币和五星鱼，失败损失20%货舱并受伤".format(probability),
        "shipwreck": "成功率{}%；成功获金币，失败损失20%货舱".format(probability),
        "rift": "成功率{}%；成功获金币和声呐，失败损失15%货舱并额外耗氧".format(probability),
        "storm": "成功率{}%；成功获金币，失败损失20%货舱并受伤".format(probability),
    }
    if event_key in details:
        options[1]["detail"] = details[event_key]
    if event_key == "ghost_ship":
        price = max(1, int(fee) * 12 // 100)
        if has_shield:
            options[0]["label"] = "离开商船"
            options[0]["detail"] = "你已有护盾；不收费，保全当前货物"
        elif int(cargo_coins) >= price:
            options[0]["label"] = "购买护盾（{}金币）".format(price)
            options[0]["detail"] = "支付本局货舱金币，取得一次护盾"
        else:
            options[0]["label"] = "余额不足，离开商船"
            options[0]["detail"] = "护盾标价{}金币；余额不足，不收费并保全货物".format(price)
    return {
        "key": event_key,
        "name": event["name"],
        "options": options,
    }


def advance_round(state: Dict[str, Any], mode: str) -> tuple:
    """Apply the shared oxygen, injury, danger, and round-count rules."""
    # Adventure increases danger and reward potential through encounters; oxygen
    # cost stays at the documented safe-round baseline so 8-round abyss runs
    # can reach the late-game boss without an automatic rescue.
    base_cost = 10
    injury_cost = 5 if int(state.get("injury_turns", 0)) > 0 else 0
    if injury_cost:
        state["injury_turns"] = max(0, int(state["injury_turns"]) - 1)
    oxygen_cost = base_cost + injury_cost
    state["oxygen"] = max(0, int(state["oxygen"]) - oxygen_cost)
    state["round"] = min(int(state["max_rounds"]), int(state["round"]) + 1)
    if mode == "adventure":
        state["danger"] = min(3, int(state.get("danger", 0)) + 1)
    else:
        state["danger"] = max(0, int(state.get("danger", 0)) - 1)
    state["last_mode"] = mode
    return oxygen_cost, injury_cost


def apply_rescue_loss(state: Dict[str, Any]) -> Dict[str, Any]:
    """Apply the one-time 30% loss to unprotected cargo; quantities round down."""
    cargo = state["cargo"]
    before = {
        "coins": int(cargo["coins"]),
        "premium": int(cargo["premium"]),
        "fish": sum(int(item["quantity"]) for item in cargo["fish"]),
        "baits": sum(int(item["quantity"]) for item in cargo["baits"]),
        "items": sum(int(item["quantity"]) for item in cargo["items"]),
    }
    buffs = state.setdefault("buffs", [])
    protected = "shield" in buffs
    if protected:
        buffs.remove("shield")
    else:
        cargo["coins"] -= int(cargo["coins"]) * 30 // 100
        cargo["premium"] -= int(cargo["premium"]) * 30 // 100
        for key in ("fish", "baits", "items"):
            for item in cargo[key]:
                item["quantity"] -= int(item["quantity"]) * 30 // 100
            cargo[key][:] = [item for item in cargo[key] if int(item["quantity"]) > 0]
    loss = {
        "protected": protected,
        "coins": before["coins"] - int(cargo["coins"]),
        "premium": before["premium"] - int(cargo["premium"]),
        "fish": before["fish"] - sum(int(item["quantity"]) for item in cargo["fish"]),
        "baits": before["baits"] - sum(int(item["quantity"]) for item in cargo["baits"]),
        "items": before["items"] - sum(int(item["quantity"]) for item in cargo["items"]),
    }
    state["rescue_loss"] = loss
    return loss


def _catalog_value(template: Any, key: str, default: Any = 0) -> Any:
    if isinstance(template, dict):
        return template.get(key, default)
    return getattr(template, key, default)


def cargo_value(state: Dict[str, Any], bait_catalog: Iterable[Any] = (), item_catalog: Iterable[Any] = ()) -> int:
    cargo = state["cargo"]
    need_bait_values = any("unit_value" not in item for item in cargo["baits"])
    need_item_values = any("unit_value" not in item for item in cargo["items"])
    bait_values = ({int(_catalog_value(item, "bait_id")): int(_catalog_value(item, "cost", 0)) for item in bait_catalog}
                   if need_bait_values else {})
    item_values = ({int(_catalog_value(item, "item_id")): max(500, int(_catalog_value(item, "cost", 0))) for item in item_catalog}
                   if need_item_values else {})
    fish_value = sum(max(0, int(item.get("unit_value", 0))) * max(0, int(item.get("quantity", 0))) for item in cargo["fish"])
    bait_value = sum(int(item.get("unit_value", bait_values.get(int(item["bait_id"]), 0))) * max(0, int(item["quantity"])) for item in cargo["baits"])
    item_value = sum(int(item.get("unit_value", item_values.get(int(item["item_id"]), 500))) * max(0, int(item["quantity"])) for item in cargo["items"])
    return max(0, int(cargo["coins"])) + fish_value + bait_value + item_value + max(0, int(cargo["premium"])) * PREMIUM_VALUE


def _space(state: Dict[str, Any], bait_catalog: Iterable[Any], item_catalog: Iterable[Any]) -> int:
    cap = int(state.get("total_value_cap", int(state["entry_fee"]) * 3))
    ordinary_value = cargo_value(state, bait_catalog, item_catalog) - max(0, int(state["cargo"]["premium"])) * PREMIUM_VALUE
    return max(0, cap - ordinary_value)


def _grant_coins(state: Dict[str, Any], amount: int, bait_catalog: Iterable[Any], item_catalog: Iterable[Any]) -> int:
    cargo = state["cargo"]
    gold_cap = int(state.get("gold_cap", int(state["entry_fee"]) * 3))
    total_room = _space(state, bait_catalog, item_catalog)
    actual = max(0, min(int(amount), gold_cap - int(cargo["coins"]), total_room))
    cargo["coins"] += actual
    return actual


def _coin_limit_note(state: Dict[str, Any], requested: int, actual: int,
                     bait_catalog: Iterable[Any], item_catalog: Iterable[Any]) -> str:
    return "" if actual >= requested else "（货舱额度已满）"


def _cargo_limit_note(state: Dict[str, Any], kind: str, bait_catalog: Iterable[Any],
                      item_catalog: Iterable[Any]) -> str:
    cargo = state["cargo"]
    if kind == "鱼" and sum(int(item["quantity"]) for item in cargo["fish"]) >= MAX_FISH_PER_SESSION:
        return "本局鱼获上限{}条已达".format(MAX_FISH_PER_SESSION)
    if kind == "鱼饵" and sum(int(item["quantity"]) for item in cargo["baits"]) >= MAX_BAIT_PER_SESSION:
        return "本局鱼饵上限{}个已达".format(MAX_BAIT_PER_SESSION)
    if kind == "道具" and sum(int(item["quantity"]) for item in cargo["items"]) >= MAX_ITEMS_PER_SESSION:
        return "本局道具上限{}件已达".format(MAX_ITEMS_PER_SESSION)
    if _space(state, bait_catalog, item_catalog) <= 0:
        return "货舱额度已满"
    if kind == "鱼":
        return "没有可装舱的鱼种"
    if kind == "鱼饵":
        return "没有可装舱的鱼饵"
    if kind == "道具":
        return "没有可装舱的道具"
    return "没有符合海域等级且能放入预算的{}".format(kind)


def grant_completion_reward(state: Dict[str, Any], bait_catalog: Iterable[Any] = (),
                            item_catalog: Iterable[Any] = ()) -> int:
    """Award the documented one-time 10% entry-fee completion bonus."""
    if state.get("completion_reward_granted"):
        return int(state.get("completion_reward_amount", 0))
    requested = max(0, int(state["entry_fee"]) // 10)
    actual = _grant_coins(state, requested, bait_catalog, item_catalog)
    state["completion_reward_granted"] = True
    state["completion_reward_amount"] = actual
    state["completion_reward_requested"] = requested
    return actual


def prepare_sonar_preview(state: Dict[str, Any], rng: Any = random) -> Optional[str]:
    """Lock the next event now so sonar provides a persistent, actionable forecast."""
    if "sonar" not in state.get("buffs", []) or state.get("sonar_event_key"):
        return state.get("sonar_event_key")
    next_round = int(state.get("round", 0)) + 1
    if next_round > int(state.get("max_rounds", 0)):
        return None
    probe = dict(state)
    probe["round"] = next_round
    probe["last_event"] = state.get("last_event")
    key = select_event(probe, rng)
    state["sonar_event_key"] = key
    if probe.get("deep_lord_seen"):
        state["deep_lord_seen"] = True
    return key


def _grant_premium(state: Dict[str, Any], amount: int, bait_catalog: Iterable[Any], item_catalog: Iterable[Any]) -> int:
    # Accumulate fractional reward weights across drops within a session.
    # The remainder is persisted so reloads cannot reset the next bonus.
    quarters = PREMIUM_REWARD_QUARTERS[state["zone"]]
    if state["zone"] == "深渊区" and state.get("strategy", state.get("last_mode")) == "adventure":
        quarters = 10
    progress = max(0, int(state.get("premium_reward_remainder", 0))) + max(0, int(amount)) * quarters
    actual, state["premium_reward_remainder"] = divmod(progress, 4)
    state["cargo"]["premium"] += actual
    return actual


def _add_fish(state: Dict[str, Any], fish_catalog: Iterable[Any], rng: Any, min_rarity: int, max_rarity: int,
              bait_catalog: Iterable[Any], item_catalog: Iterable[Any]) -> Optional[Dict[str, Any]]:
    cargo_fish = state["cargo"]["fish"]
    if sum(int(item["quantity"]) for item in cargo_fish) >= MAX_FISH_PER_SESSION:
        return None
    available_space = _space(state, bait_catalog, item_catalog)
    candidates = [fish for fish in fish_catalog
                  if min_rarity <= int(_catalog_value(fish, "rarity", 0)) <= max_rarity
                  and int(_catalog_value(fish, "base_value", 0)) <= available_space]
    if not candidates:
        return None
    fish = rng.choice(candidates)
    record = {
        "fish_id": int(_catalog_value(fish, "fish_id")),
        "quantity": 1,
        "unit_value": max(0, int(_catalog_value(fish, "base_value", 0))),
        "quality_level": 0,
    }
    for existing in cargo_fish:
        if existing["fish_id"] == record["fish_id"] and existing["unit_value"] == record["unit_value"]:
            existing["quantity"] += 1
            return record
    cargo_fish.append(record)
    return record


def _add_bait(state: Dict[str, Any], bait_catalog: Iterable[Any], rng: Any, count: int,
              max_rarity: int, fish_catalog: Iterable[Any], item_catalog: Iterable[Any]) -> int:
    cargo = state["cargo"]["baits"]
    current = sum(int(item["quantity"]) for item in cargo)
    if current >= MAX_BAIT_PER_SESSION:
        return 0
    available_space = _space(state, bait_catalog, item_catalog)
    candidates = [bait for bait in bait_catalog
                  if 0 < int(_catalog_value(bait, "bait_id", 0))
                  and int(_catalog_value(bait, "rarity", 0)) <= max_rarity
                  and 0 < int(_catalog_value(bait, "cost", 0)) <= available_space]
    if not candidates:
        return 0
    bait = rng.choice(candidates)
    unit_value = max(1, int(_catalog_value(bait, "cost", 0)))
    actual = min(max(0, int(count)), MAX_BAIT_PER_SESSION - current, available_space // unit_value)
    if actual <= 0:
        return 0
    bait_id = int(_catalog_value(bait, "bait_id"))
    for existing in cargo:
        if int(existing["bait_id"]) == bait_id:
            existing["quantity"] += actual
            return actual
    cargo.append({"bait_id": bait_id, "quantity": actual, "unit_value": unit_value})
    return actual


def _safe_item_catalog(item_catalog: Iterable[Any], rarity_limit: int) -> List[Any]:
    return [item for item in item_catalog
            if bool(_catalog_value(item, "is_consumable", False))
            and _catalog_value(item, "effect_type") in ITEM_EFFECT_WHITELIST
            and int(_catalog_value(item, "rarity", 0)) <= rarity_limit]


def _add_item(state: Dict[str, Any], item_catalog: Iterable[Any], rng: Any, rarity_limit: int,
              bait_catalog: Iterable[Any]) -> Optional[Dict[str, int]]:
    cargo = state["cargo"]["items"]
    if sum(int(item["quantity"]) for item in cargo) >= MAX_ITEMS_PER_SESSION:
        return None
    candidates = _safe_item_catalog(item_catalog, rarity_limit)
    available_space = _space(state, bait_catalog, item_catalog)
    candidates = [item for item in candidates if max(500, int(_catalog_value(item, "cost", 0))) <= available_space]
    if not candidates:
        return None
    template = rng.choice(candidates)
    item_id = int(_catalog_value(template, "item_id"))
    for existing in cargo:
        if int(existing["item_id"]) == item_id:
            return None  # Keep the same item from becoming a repeated, unbounded reward.
    cargo.append({"item_id": item_id, "quantity": 1,
                  "unit_value": max(500, int(_catalog_value(template, "cost", 0)))})
    return {"item_id": item_id, "quantity": 1}


def _add_buff(state: Dict[str, Any], buff: str) -> None:
    buffs = state.setdefault("buffs", [])
    if buff in buffs:
        return
    if len(buffs) >= 2:
        buffs.pop(0)
    buffs.append(buff)


def _consume_buff(state: Dict[str, Any], buff: str) -> bool:
    buffs = state.setdefault("buffs", [])
    if buff not in buffs:
        return False
    buffs.remove(buff)
    return True


def _damage_cargo(state: Dict[str, Any], percent: int) -> str:
    if _consume_buff(state, "shield"):
        return "护盾抵挡了货舱损失。"
    cargo = state["cargo"]
    cargo["coins"] -= math.floor(int(cargo["coins"]) * percent / 100)
    for key in ("fish", "baits", "items"):
        for item in cargo[key]:
            item["quantity"] -= math.floor(int(item["quantity"]) * percent / 100)
        cargo[key][:] = [item for item in cargo[key] if int(item["quantity"]) > 0]
    cargo["premium"] -= math.floor(int(cargo["premium"]) * percent / 100)
    return ""


def _injure(state: Dict[str, Any]) -> None:
    state["injury_turns"] = 2


def resolve_event(state: Dict[str, Any], event_key: str, mode: str = "safe", choice: Optional[str] = None,
                  rng: Any = random, fish_catalog: Iterable[Any] = (), bait_catalog: Iterable[Any] = (),
                  item_catalog: Iterable[Any] = ()) -> str:
    """Resolve a saved event. Mutates only the supplied in-session state."""
    zone = state["zone"]
    fee = int(state["entry_fee"])
    danger = int(state.get("danger", 0))
    risky = mode == "adventure"
    zone_factor = ZONE_REWARD_MULTIPLIER[zone]
    reward_factor = zone_factor
    message = EVENTS[event_key]["name"] + "："

    if event_key == "fish_school":
        rarity = {"浅海区": (1, 3), "深海区": (2, 4), "深渊区": (3, 5)}[zone]
        found = _add_fish(state, fish_catalog, rng, *rarity, bait_catalog, item_catalog)
        if found:
            name = next((_catalog_value(fish, "name", "鱼") for fish in fish_catalog
                         if int(_catalog_value(fish, "fish_id", -1)) == found["fish_id"]), "鱼")
            message += f"获得{name}（估值{found['unit_value']}）。"
        else:
            message += "没有获得鱼（" + _cargo_limit_note(state, "鱼", bait_catalog, item_catalog) + "）。"

    elif event_key == "treasure_chest":
        blessing = _consume_buff(state, "blessing")
        amount = int(fee * rng.uniform(0.25, 0.45) * reward_factor * (1.5 if blessing else 1.0))
        actual = _grant_coins(state, amount, bait_catalog, item_catalog)
        message += f"获得 {actual} 金币{_coin_limit_note(state, amount, actual, bait_catalog, item_catalog)}。"
        if rng.random() < 0.65:
            premium = _grant_premium(state, 1, bait_catalog, item_catalog)
            message += f" 高级货币：+{premium}。"
        if rng.random() < 0.12:
            item = _add_item(state, item_catalog, rng, 3, bait_catalog)
            message += ("找到一件实用补给道具。" if item else
                        "额外道具未能装舱（" + _cargo_limit_note(state, "道具", bait_catalog, item_catalog) + "）。")

    elif event_key == "current":
        oxygen_loss = rng.randint(6, 10)
        state["oxygen"] = max(0, int(state["oxygen"]) - oxygen_loss)
        if rng.random() < 0.35:
            state["danger"] = min(3, danger + 1)
        message += "暗流卷走了{}点氧气。".format(oxygen_loss)

    elif event_key == "shark":
        if choice == "1":
            state["oxygen"] = max(0, int(state["oxygen"]) - 6)
            state["danger"] = max(0, danger - 1)
            message += "你绕开鲨鱼，消耗6氧气。"
        else:
            chance = max(0.30, 0.62 - danger * 0.08)
            if rng.random() < chance:
                requested = int(fee * rng.uniform(0.35, 0.65) * reward_factor)
                coins = _grant_coins(state, requested, bait_catalog, item_catalog)
                message += f"搏斗成功，获得 {coins} 金币{_coin_limit_note(state, requested, coins, bait_catalog, item_catalog)}。"
            else:
                _injure(state)
                loss = _damage_cargo(state, 10)
                state["danger"] = min(3, danger + 1)
                message += "被鲨鱼咬伤，受伤2轮（每轮耗氧+5）；货舱损失10%。" + loss

    elif event_key == "giant_octopus":
        if choice == "1":
            loss = _damage_cargo(state, 10)
            state["oxygen"] = max(0, int(state["oxygen"]) - 5)
            message += "舍弃少量货物脱身。" + loss
        elif rng.random() < max(0.25, 0.50 - danger * 0.06):
            message += "你成功挣脱，危险降低1级。"
            state["danger"] = max(0, danger - 1)
        else:
            loss = _damage_cargo(state, 20)
            _injure(state)
            state["oxygen"] = max(0, int(state["oxygen"]) - 6)
            message += "突围失败，货舱损失20%并受伤。" + loss

    elif event_key == "deep_lord":
        if choice == "1":
            state["force_retreat"] = True
            message += "你安全撤离，带回已有战利品。"
        elif rng.random() < max(0.30, 0.68 - danger * 0.08):
            requested = int(fee * 0.8 * reward_factor)
            coins = _grant_coins(state, requested, bait_catalog, item_catalog)
            premium = _grant_premium(state, 2, bait_catalog, item_catalog)
            fish = _add_fish(state, fish_catalog, rng, 5, 5, bait_catalog, item_catalog)
            message += f"挑战成功，获得{coins}金币{_coin_limit_note(state, requested, coins, bait_catalog, item_catalog)}、{premium}高级货币"
            message += ("和一条五星鱼。" if fish else
                        "；没有获得五星鱼（" + _cargo_limit_note(state, "鱼", bait_catalog, item_catalog) + "）。")
        else:
            state["oxygen"] = max(0, int(state["oxygen"]) - 15)
            loss = _damage_cargo(state, 20)
            _injure(state)
            state["force_retreat"] = True
            message += "挑战失败，被迫立即返航，损失20%货舱并受伤。" + loss

    elif event_key == "mermaid":
        if choice == "1":
            before = int(state["oxygen"])
            state["oxygen"] = min(100, before + 20)
            recovered = int(state["oxygen"]) - before
            healed = int(state.get("injury_turns", 0)) > 0
            if healed:
                state["injury_turns"] = 0
            message += f"人鱼为你补充{recovered}点氧气" + ("并解除受伤状态。" if healed else "。")
        else:
            _add_buff(state, "blessing")
            message += "人鱼赐予祝福，下次宝箱金币+50%。"

    elif event_key == "volcano":
        if risky and rng.random() < 0.45:
            fish = _add_fish(state, fish_catalog, rng, 4 if zone != "深渊区" else 5, 5,
                             bait_catalog, item_catalog)
            message += "你冒险接近火山采集。" + ("获得稀有鱼。" if fish else
                        "没有获得鱼（" + _cargo_limit_note(state, "鱼", bait_catalog, item_catalog) + "）。")
        elif rng.random() < 0.7:
            state["oxygen"] = max(0, int(state["oxygen"]) - 6)
            message += "你及时绕行，消耗6氧气。"
        else:
            _injure(state)
            loss = _damage_cargo(state, 10)
            state["oxygen"] = max(0, int(state["oxygen"]) - 4)
            message += "喷发冲击让你受伤并损失10%货舱。" + loss

    elif event_key == "shipwreck":
        if choice == "1":
            count = _add_bait(state, bait_catalog, rng, 2, 3, fish_catalog, item_catalog)
            state["oxygen"] = min(100, int(state["oxygen"]) + 5)
            message += f"在外围找到{count}个鱼饵" + ("。" if count else
                        "（" + _cargo_limit_note(state, "鱼饵", bait_catalog, item_catalog) + "）。") + "并恢复5氧气。"
        elif rng.random() < max(0.35, 0.60 - danger * 0.05):
            requested = int(fee * rng.uniform(0.45, 0.70) * reward_factor)
            amount = _grant_coins(state, requested, bait_catalog, item_catalog)
            message += f"在船舱找到 {amount} 金币{_coin_limit_note(state, requested, amount, bait_catalog, item_catalog)}。"
            if rng.random() < 0.65:
                premium = _grant_premium(state, 1, bait_catalog, item_catalog)
                message += f" 高级货币：+{premium}。"
        else:
            loss = _damage_cargo(state, 20)
            state["oxygen"] = max(0, int(state["oxygen"]) - 7)
            message += "船体坍塌，货舱损失20%。" + loss

    elif event_key == "algae":
        count = _add_bait(state, bait_catalog, rng, 2, 2 if zone == "浅海区" else 4, fish_catalog, item_catalog)
        before = int(state["oxygen"])
        state["oxygen"] = min(100, before + 5)
        message += f"采集到{count}个鱼饵" + ("。" if count else
                    "（" + _cargo_limit_note(state, "鱼饵", bait_catalog, item_catalog) + "）。")
        message += f"并恢复{int(state['oxygen']) - before}氧气。"

    elif event_key == "rift":
        if choice == "1":
            state["oxygen"] = max(0, int(state["oxygen"]) - 6)
            state["danger"] = max(0, danger - 1)
            message += "你绕开裂隙，消耗6氧气。"
        elif rng.random() < max(0.30, 0.60 - danger * 0.06):
            requested = int(fee * 0.55 * reward_factor)
            amount = _grant_coins(state, requested, bait_catalog, item_catalog)
            _add_buff(state, "sonar")
            message += f"穿越成功，获得{amount}金币{_coin_limit_note(state, requested, amount, bait_catalog, item_catalog)}并获得声呐预警。"
        else:
            loss = _damage_cargo(state, 15)
            state["oxygen"] = max(0, int(state["oxygen"]) - 10)
            state["danger"] = min(3, danger + 1)
            message += "穿越失败，损失15%货舱并额外耗氧。" + loss

    elif event_key == "jellyfish":
        if _consume_buff(state, "shield"):
            message += "护盾挡住了水母毒刺。"
        else:
            state["oxygen"] = max(0, int(state["oxygen"]) - 8)
            if rng.random() < 0.25:
                _injure(state)
                message += "你被蜇伤，受伤2轮（每轮耗氧+5）；水母刺击消耗8氧气。"
            else:
                message += "你躲开毒刺，但消耗8氧气。"

    elif event_key == "supply_station":
        if choice == "1":
            before = int(state["oxygen"])
            state["oxygen"] = min(100, before + 25)
            recovered = int(state["oxygen"]) - before
            healed = int(state.get("injury_turns", 0)) > 0
            if healed:
                state["injury_turns"] = 0
            message += f"补给站为你恢复{recovered}氧气" + ("并解除受伤状态。" if healed else "。")
        else:
            _add_buff(state, "shield")
            message += "补给站找到一枚可抵挡一次损失的护盾。"

    elif event_key == "ruins":
        if risky and rng.random() < max(0.50, 0.85 - danger * 0.05):
            premium = _grant_premium(state, 1, bait_catalog, item_catalog)
            message += f"解开遗迹机关，获得{premium}高级货币"
            message += "。"
        else:
            requested = int(fee * 0.12)
            coins = _grant_coins(state, requested, bait_catalog, item_catalog)
            message += f"安全记录遗迹，获得{coins}金币{_coin_limit_note(state, requested, coins, bait_catalog, item_catalog)}。"

    elif event_key == "ghost_ship":
        price = max(1, fee * 12 // 100)
        if choice == "1" and "shield" not in state.get("buffs", []) and int(state["cargo"]["coins"]) >= price:
            state["cargo"]["coins"] -= price
            _add_buff(state, "shield")
            message += f"支付本局{price}金币，买到护盾。"
        elif choice == "1" and "shield" in state.get("buffs", []):
            message += "你已有护盾，未收费，保全当前货物。"
        elif choice == "1":
            message += f"余额不足{price}金币，未收费并离开商船，保全当前货物。"
        else:
            message += "离开商船，未消费。"

    elif event_key == "pearl_bed":
        requested = int(fee * rng.uniform(0.12, 0.22) * reward_factor)
        amount = _grant_coins(state, requested, bait_catalog, item_catalog)
        premium_attempted = rng.random() < 0.50
        premium = _grant_premium(state, 1, bait_catalog, item_catalog) if premium_attempted else 0
        message += f"采集珍珠，获得{amount}金币{_coin_limit_note(state, requested, amount, bait_catalog, item_catalog)}"
        if premium:
            message += f"和{premium}高级货币。"
        else:
            message += "。"

    elif event_key == "submarine":
        if rng.random() < 0.55:
            _add_buff(state, "sonar")
            message += "找到声呐设备，可预警下一轮事件。"
        elif _add_item(state, item_catalog, rng, 4, bait_catalog):
            message += "从舱内找到一件实用道具。"
        else:
            count = _add_bait(state, bait_catalog, rng, 2, 4, fish_catalog, item_catalog)
            message += f"搜到{count}个鱼饵" + ("。" if count else
                        "（" + _cargo_limit_note(state, "鱼饵", bait_catalog, item_catalog) + "）。")

    elif event_key == "storm":
        if choice == "1":
            state["oxygen"] = max(0, int(state["oxygen"]) - 8)
            state["danger"] = max(0, danger - 1)
            message += "你躲进岩缝，消耗8氧气。"
        elif rng.random() < max(0.25, 0.55 - danger * 0.07):
            requested = int(fee * 0.65 * reward_factor)
            amount = _grant_coins(state, requested, bait_catalog, item_catalog)
            message += f"迎风突围成功，获得{amount}金币{_coin_limit_note(state, requested, amount, bait_catalog, item_catalog)}。"
        else:
            loss = _damage_cargo(state, 20)
            state["oxygen"] = max(0, int(state["oxygen"]) - 12)
            _injure(state)
            state["danger"] = min(3, danger + 1)
            message += "突围失败，损失20%货舱并受伤。" + loss

    if event_key in {"fish_school", "algae", "mermaid", "supply_station", "submarine", "ruins"}:
        chance = {"浅海区": 0.35, "深海区": 0.50, "深渊区": 0.65}[zone]
        if rng.random() < chance:
            premium = _grant_premium(state, 1, bait_catalog, item_catalog)
            message += f" 高级货币：+{premium}。"
    state["oxygen"] = max(0, min(100, int(state["oxygen"])))
    state["danger"] = max(0, min(3, int(state["danger"])))
    state["last_event"] = event_key
    return message
