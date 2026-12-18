"""Pure v3 deep-sea map and reward rules.

The map is JSON-serializable and can be persisted as part of a session. Every
cell, including its reward seed, is fixed at session creation so retries and
process restarts cannot redraw a node.
"""

from __future__ import annotations

import copy
import random
from decimal import Decimal, ROUND_CEILING
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .deep_sea_events import EVENTS, ITEM_EFFECT_WHITELIST

MAP_SIZE = 5
START = (0, 2)
MAX_OXYGEN = 100
MAX_MOVES = 20
OXYGEN_COSTS = {"左游": 6, "右游": 6, "下潜": 14, "上浮": 8}
DELTAS = {"左游": (0, -1), "右游": (0, 1), "下潜": (1, 0), "上浮": (-1, 0)}
ZONE_MULTIPLIER = {"浅海区": 1.0, "深海区": 1.3, "深渊区": 1.6}
ZONE_KEY = {"浅海": "浅海区", "深海": "深海区", "深渊": "深渊区"}
ZONE_FEE = {"浅海区": 10000, "深海区": 55000, "深渊区": 100000}

# Keep every existing event theme, while turning it into a single map node.
# Values tune appearance only; rewards use the node families below.
EVENT_FAMILY = {
    "fish_school": "fish", "treasure_chest": "treasure", "current": "current",
    "shark": "shark", "giant_octopus": "octopus", "deep_lord": "boss",
    "mermaid": "mermaid", "volcano": "volcano", "shipwreck": "shipwreck",
    "algae": "algae", "rift": "rift", "jellyfish": "jellyfish",
    "supply_station": "supply", "ruins": "ruins", "ghost_ship": "ghost_ship",
    "pearl_bed": "pearl", "submarine": "submarine", "storm": "storm",
}
CONFIRM_EVENTS = {"deep_lord", "volcano", "rift"}
SAFE_EVENTS = ("fish_school", "treasure_chest", "mermaid", "algae", "supply_station",
               "ruins", "ghost_ship", "pearl_bed", "submarine")


def _zone(zone: str) -> str:
    zone = ZONE_KEY.get(str(zone), str(zone))
    if zone not in ZONE_MULTIPLIER:
        raise ValueError("invalid_zone")
    return zone


def _copy_state(state: Mapping[str, Any]) -> Dict[str, Any]:
    """Copy mutable session fields while sharing the immutable, persisted map."""
    result = dict(state)
    result["position"] = list(state.get("position", START))
    result["visited"] = list(state.get("visited", []))
    result["revealed"] = list(state.get("revealed", []))
    result["cargo"] = copy.deepcopy(state.get("cargo", {}))
    result["config"] = copy.deepcopy(state.get("config", {}))
    result["buffs"] = copy.deepcopy(state.get("buffs", []))
    result["sonar_revealed"] = copy.deepcopy(state.get("sonar_revealed", []))
    result["pending_target"] = copy.deepcopy(state.get("pending_target"))
    for key in ("hextech_snapshot", "hextech_runtime"):
        if key in state:
            result[key] = copy.deepcopy(state[key])
    # Cell specifications and seeds are immutable after map creation.
    result["cells"] = state["cells"]
    return result


def _key(row: int, col: int) -> str:
    return "{},{}".format(row, col)


def _weighted_event(zone: str, depth: int, rng: Any) -> str:
    candidates = []
    weights = []
    for key, entry in EVENTS.items():
        weight = float(entry["weights"].get(zone, 0))
        if not weight:
            continue
        if key == "deep_lord" and (zone != "深渊区" or depth < 3):
            continue
        # Prefer fish, treasure and peaceful discovery nodes for ordinary routes.
        family_bonus = {"fish_school": 1.7, "treasure_chest": 1.45, "supply_station": 0.9,
                        "deep_lord": 0.45}.get(key, 1.0)
        if entry["dangerous"]:
            family_bonus *= 0.62 if depth < 2 else 0.78
        elif depth >= 2:
            family_bonus *= 1.12
        candidates.append(key)
        weights.append(weight * family_bonus)
    return rng.choices(candidates, weights=weights, k=1)[0]


def create_map(zone: str, session_id: str, seed: Optional[int] = None,
               max_moves: int = MAX_MOVES, entry_fee: Optional[int] = None) -> Dict[str, Any]:
    """Create a fully seeded 5x5 map, ready for persistence as JSON."""
    zone = _zone(zone)
    if seed is None:
        seed = random.SystemRandom().randrange(0, 2**63)
    rng = random.Random(int(seed))
    fee = max(1, int(entry_fee if entry_fee is not None else ZONE_FEE[zone]))
    cells: Dict[str, Dict[str, Any]] = {}
    # This reachable 2x3 pocket guarantees five safe new sites around the start.
    safe_pocket = {(0, 1), (0, 3), (1, 1), (1, 2), (1, 3)}
    supply_positions = set(rng.sample([(r, c) for r in range(1, 5) for c in range(5)
                                       if (r, c) not in safe_pocket], 2))
    for row in range(MAP_SIZE):
        for col in range(MAP_SIZE):
            depth = row
            cell_seed = rng.randrange(0, 2**63)
            cell_rng = random.Random(cell_seed)
            if (row, col) in supply_positions:
                event_key = "supply_station"
            elif (row, col) in safe_pocket:
                choices = [e for e in SAFE_EVENTS if e != "supply_station"]
                event_key = cell_rng.choice(choices)
            else:
                event_key = _weighted_event(zone, depth, cell_rng)
                if event_key == "supply_station":
                    event_key = cell_rng.choice(tuple(e for e in SAFE_EVENTS if e != "supply_station"))
            event_meta = EVENTS[event_key]
            cells[_key(row, col)] = {
                "event_key": event_key,
                "name": event_meta["name"],
                "family": EVENT_FAMILY[event_key],
                "depth": depth,
                "dangerous": bool(event_meta["dangerous"]),
                "requires_confirmation": event_key in CONFIRM_EVENTS,
                "seed": cell_seed,
                "supply": event_key == "supply_station",
            }
    # Start is a safe point and is marked seen without a reward or action.
    start_cell = cells[_key(*START)]
    if start_cell["dangerous"]:
        start_cell.update(event_key="fish_school", name=EVENTS["fish_school"]["name"],
                          family="fish", dangerous=False, requires_confirmation=False, supply=False)
    return {
        "rules_version": 3,
        "zone": zone,
        "session_id": str(session_id),
        "map_seed": int(seed),
        "cells": cells,
        "position": [START[0], START[1]],
        "visited": [_key(*START)],
        "revealed": [_key(*START)],
        "oxygen": MAX_OXYGEN,
        "actions": 0,
        "max_actions": max(1, min(MAX_MOVES, int(max_moves))),
        "base_coins": 0,
        "cargo": {"coins": 0, "fish": [], "baits": [], "items": [], "premium": 0},
        "buffs": [],
        "sonar_revealed": [],
        "supply_count": 0,
        "pending_target": None,
        "status": "active",
        "config": {"entry_fee": fee, "base_reward_ratio": 0.20,
                   "oxygen_cost_horizontal": 6, "oxygen_cost_down": 14,
                   "oxygen_cost_up": 8, "oxygen_supply_amount": 20,
                   "oxygen_cost_transit": 1, "oxygen_transit_cap": 3},
    }


def _direction_cost(state: Mapping[str, Any], direction: str) -> int:
    cfg = state.get("config", {})
    names = {"左游": "oxygen_cost_horizontal", "右游": "oxygen_cost_horizontal",
             "下潜": "oxygen_cost_down", "上浮": "oxygen_cost_up"}
    return max(0, int(cfg.get(names[direction], OXYGEN_COSTS[direction])))


def preview(state: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Preview exact destinations, skipping visited cells for new sessions."""
    row, col = map(int, state["position"])
    cells = state["cells"]
    visited = set(state.get("visited", []))
    result: Dict[str, Dict[str, Any]] = {}
    for direction, (dr, dc) in DELTAS.items():
        nr, nc = row + dr, col + dc
        if not (0 <= nr < MAP_SIZE and 0 <= nc < MAP_SIZE):
            continue
        skipped = 0
        if int(state.get("movement_version", 1)) >= 2:
            while 0 <= nr < MAP_SIZE and 0 <= nc < MAP_SIZE and _key(nr, nc) in visited:
                skipped += 1
                nr, nc = nr + dr, nc + dc
            if not (0 <= nr < MAP_SIZE and 0 <= nc < MAP_SIZE):
                result[direction] = {"available": False, "reason": "explored"}
                continue
        key = _key(nr, nc)
        cell = cells[key]
        result[direction] = {
            "position": [nr, nc], "name": cell["name"],
            "event_key": cell["event_key"], "oxygen_cost": _direction_cost(state, direction) + min(
                skipped * max(0, int(state.get("config", {}).get("oxygen_cost_transit", 1))),
                max(0, int(state.get("config", {}).get("oxygen_transit_cap", 3)))),
            "skipped": skipped, "available": True,
            "already_visited": key in visited,
            "dangerous": bool(cell["dangerous"]),
            "requires_confirmation": bool(cell.get("requires_confirmation")),
        }
    return result


def sonar_preview(state: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """Return only the up-to-two map cells already disclosed by sonar."""
    result = []
    for key in state.get("sonar_revealed", [])[:2]:
        cell = state.get("cells", {}).get(str(key))
        if not cell:
            continue
        row, col = (int(part) for part in str(key).split(",", 1))
        result.append({"position": [row, col], "name": cell["name"],
                       "event_key": cell["event_key"], "dangerous": bool(cell["dangerous"]),
                       "already_visited": key in set(state.get("visited", []))})
    return result


def _value(template: Any, name: str, default: Any = None) -> Any:
    if isinstance(template, Mapping):
        return template.get(name, default)
    return getattr(template, name, default)


def _pick_fish(catalog: Iterable[Any], zone: str, depth: int, rng: Any) -> Optional[Any]:
    minimum, maximum = {"浅海区": (1, 3), "深海区": (2, 4), "深渊区": (3, 5)}[zone]
    candidates = [f for f in catalog if minimum <= int(_value(f, "rarity", 0) or 0) <= maximum]
    if not candidates:
        return None
    depth_factor = max(0, min(4, int(depth))) / 4.0
    weights = [1.0 + depth_factor * (int(_value(f, "rarity", 0)) - minimum) for f in candidates]
    return rng.choices(candidates, weights=weights, k=1)[0]


def _pick_boss_fish(catalog: Iterable[Any], zone: str, rng: Any) -> Optional[Any]:
    minimum, maximum = {"浅海区": (1, 3), "深海区": (2, 4), "深渊区": (3, 5)}[zone]
    candidates = [f for f in catalog if minimum <= int(_value(f, "rarity", 0) or 0) <= maximum]
    if not candidates:
        return None
    highest = max(int(_value(f, "rarity", 0) or 0) for f in candidates)
    return rng.choice([f for f in candidates if int(_value(f, "rarity", 0) or 0) == highest])


def _pick_item(catalog: Iterable[Any], rng: Any) -> Optional[Any]:
    candidates = [item for item in catalog
                  if int(_value(item, "item_id", 0) or 0) > 0
                  and bool(_value(item, "is_consumable", False))
                  and _value(item, "effect_type") in ITEM_EFFECT_WHITELIST]
    return rng.choice(candidates) if candidates else None


def _add_fish(fish: Any) -> Dict[str, Any]:
    item_id = _value(fish, "fish_id", _value(fish, "item_id", _value(fish, "id", 0)))
    return {"fish_id": int(item_id), "name": str(_value(fish, "name", "海鱼")),
            "rarity": int(_value(fish, "rarity", 1) or 1), "quantity": 1}


def _grant_buff(state: Dict[str, Any], buff: str) -> bool:
    buffs = state.setdefault("buffs", [])
    if buff in buffs:
        return False
    buffs.append(buff)
    return True


def _grant_sonar(state: Dict[str, Any], position: List[int], rng: Any) -> List[Dict[str, Any]]:
    """Persist two chosen cells within two map steps, never rerolling the preview."""
    row, col = position
    already = set(state.get("sonar_revealed", []))
    if len(already) >= 2:
        return []
    visited = set(state.get("visited", []))
    candidates = []
    for r in range(MAP_SIZE):
        for c in range(MAP_SIZE):
            key = _key(r, c)
            distance = abs(r - row) + abs(c - col)
            if 0 < distance <= 2 and key not in already and key not in visited:
                candidates.append((distance, r, c, key))
    candidates.sort()
    selected = rng.sample(candidates, k=min(2, len(candidates))) if candidates else []
    selected_keys = [item[3] for item in selected]
    state.setdefault("sonar_revealed", []).extend(selected_keys)
    state["sonar_revealed"] = state["sonar_revealed"][:2]
    # Report only the newly disclosed cells for this event. The persisted
    # preview remains fixed and capped at two cells for the whole session.
    preview_by_key = {_key(*cell["position"]): cell for cell in sonar_preview(state)}
    return [preview_by_key[key] for key in selected_keys if key in preview_by_key]


def _reward_cell(state: Dict[str, Any], cell: Mapping[str, Any], catalogs: Tuple[Iterable[Any], ...], rng: Any) -> Dict[str, Any]:
    fish_catalog, bait_catalog, item_catalog = catalogs
    family = cell["family"]
    zone = state["zone"]
    multiplier = ZONE_MULTIPLIER[zone]
    depth = int(cell["depth"])
    depth_multiplier = 1.0 if depth < 2 else (1.3 if depth == 2 else 1.6)
    coins = 0
    fish: List[Dict[str, Any]] = []
    baits: List[Dict[str, Any]] = []
    items: List[Dict[str, Any]] = []
    premium = 0
    details: List[str] = []
    loss = {"coins": 0, "fish": 0, "baits": 0, "items": 0}
    shielded = False
    sonar: List[Dict[str, Any]] = []
    buffs_added: List[str] = []

    if family == "fish":
        for _ in range(2):
            selected = _pick_fish(fish_catalog, zone, depth, rng)
            if selected is not None:
                fish.append(_add_fish(selected))
    elif family in ("treasure", "shipwreck", "ghost_ship", "submarine"):
        low, high = {"浅海区": (2000, 5000), "深海区": (10000, 25000), "深渊区": (20000, 50000)}[zone]
        coins = int(round(rng.randint(low, high) * depth_multiplier))
        if family != "treasure":
            selected = _pick_fish(fish_catalog, zone, depth, rng)
            if selected is not None:
                fish.append(_add_fish(selected))
        if family == "submarine":
            sonar = _grant_sonar(state, list(state["position"]), rng)
            selected_item = _pick_item(item_catalog, rng) if rng.random() < 0.25 else None
            if selected_item is not None:
                items.append({"item_id": int(_value(selected_item, "item_id")),
                              "name": str(_value(selected_item, "name", "消耗道具")), "quantity": 1})
    elif family in ("mermaid", "ruins", "pearl"):
        p = {"浅海区": 0.45, "深海区": 0.65, "深渊区": 0.75}[zone]
        if rng.random() < p:
            premium = 1
        if family == "ruins" and rng.random() < 0.18:
            premium += 1
        if family == "mermaid" and rng.random() < 0.35:
            selected = _pick_fish(fish_catalog, zone, depth, rng)
            if selected is not None:
                fish.append(_add_fish(selected))
        if family == "ruins":
            sonar = _grant_sonar(state, list(state["position"]), rng)
            if _grant_buff(state, "shield"):
                buffs_added.append("护盾")
            selected_item = _pick_item(item_catalog, rng) if rng.random() < 0.30 else None
            if selected_item is not None:
                items.append({"item_id": int(_value(selected_item, "item_id")),
                              "name": str(_value(selected_item, "name", "消耗道具")), "quantity": 1})
    elif family == "supply":
        oxygen_max = int(state.get("hextech_snapshot", {}).get("oxygen_max", MAX_OXYGEN))
        oxygen = min(oxygen_max - int(state["oxygen"]),
                     int(state.get("config", {}).get("oxygen_supply_amount", 20)))
        state["oxygen"] += max(0, oxygen)
        state["supply_count"] = int(state.get("supply_count", 0)) + 1
        if _grant_buff(state, "shield"):
            buffs_added.append("护盾")
        selected_item = _pick_item(item_catalog, rng) if rng.random() < 0.20 else None
        if selected_item is not None:
            items.append({"item_id": int(_value(selected_item, "item_id")),
                          "name": str(_value(selected_item, "name", "消耗道具")), "quantity": 1})
        details.append("氧气+{}".format(max(0, oxygen)))
    elif family == "algae":
        baits = list(bait_catalog)
        selected_bait = rng.choice(baits) if baits else None
        if selected_bait is not None:
            bait_id = int(_value(selected_bait, "bait_id", 0))
            selected_bait = {"bait_id": bait_id, "name": str(_value(selected_bait, "name", "鱼饵")), "quantity": 1}
            baits = [selected_bait]
        selected_fish = _pick_fish(fish_catalog, zone, depth, rng)
        if selected_fish is not None and rng.random() < 0.25:
            fish.append(_add_fish(selected_fish))
    elif family == "boss":
        success_chance = max(0.45, 0.72 - 0.05 * max(0, depth - 3))
        if rng.random() < success_chance:
            coins = int(round(rng.randint(10000, 25000) * multiplier * depth_multiplier))
            premium = 1 + int(rng.random() < 0.5)
            selected = _pick_boss_fish(fish_catalog, zone, rng)
            if selected is not None:
                fish.append(_add_fish(selected))
            details.append("首领挑战成功")
        else:
            damage = _lose_extra_cargo(state, 20)
            loss, shielded = damage["lost"], damage["shielded"]
            details.append("护盾抵挡了首领战利品损失" if shielded else "首领挑战失败")
    else:
        if family in ("current", "jellyfish"):
            oxygen_loss = min(5, rng.randint(1, 5))
            state["oxygen"] = max(0, int(state["oxygen"]) - oxygen_loss)
            details.append("额外耗氧{}".format(oxygen_loss))
        elif family in ("shark", "octopus", "volcano", "rift", "storm"):
            loss_pct = rng.randint(5, 10)
            damage = _lose_extra_cargo(state, loss_pct)
            loss, shielded = damage["lost"], damage["shielded"]
            details.append("护盾抵挡了额外战利品损失" if shielded else "损失{}%额外战利品".format(loss_pct))

    if family in {"fish", "treasure", "shipwreck", "ghost_ship", "submarine", "algae"}:
        p = {"浅海区": 0.40, "深海区": 0.55, "深渊区": 0.70}[zone]
        if rng.random() < p:
            premium += 1
    snapshot = state.get("hextech_snapshot", {})
    if coins > 0:
        coins += int(Decimal(coins) * Decimal(str(snapshot.get("coin_bonus", 0))))
    runtime = state.setdefault("hextech_runtime", {}) if snapshot else {}
    if (snapshot.get("premium_chance", 0) > 0
            and runtime.get("premium_granted", 0) < snapshot.get("premium_limit", 0)
            and rng.random() < snapshot["premium_chance"]):
        premium += 1
        runtime["premium_granted"] = runtime.get("premium_granted", 0) + 1
        details.append("海克斯·深海秘藏：额外获得1点高级货币（本局{}/{}）".format(
            runtime["premium_granted"], snapshot["premium_limit"]))
    state["cargo"]["coins"] = int(state["cargo"].get("coins", 0)) + coins
    state["cargo"]["fish"].extend(fish)
    state["cargo"].setdefault("baits", []).extend(baits)
    state["cargo"].setdefault("items", []).extend(items)
    state["cargo"]["premium"] = int(state["cargo"].get("premium", 0)) + premium

    if coins:
        details.append("金币+{}".format(coins))
    fish_count = sum(int(item.get("quantity", 1)) for item in fish)
    if fish_count:
        fish_details = []
        for item in fish:
            fish_details.append("{}×{}".format(item.get("name", "海鱼"), int(item.get("quantity", 1))))
        details.append("鱼「{}」".format("、".join(fish_details)))
    if baits:
        details.append("鱼饵「{}」".format("、".join(
            "{}×{}".format(item.get("name", "鱼饵"), int(item.get("quantity", 1))) for item in baits)))
    if items:
        details.append("道具「{}」".format("、".join(
            "{}×{}".format(item.get("name", "消耗道具"), int(item.get("quantity", 1))) for item in items)))
    if premium:
        details.append("高级货币+{}".format(premium))
    if buffs_added:
        details.extend(buffs_added)
    if sonar:
        details.append("声呐标记{}处".format(len(sonar)))
    if family == "fish" and not fish:
        details.append("本海域没有可用鱼种")
    if not details:
        details.append("未发现额外战利品")
    message = "{}：{}".format(cell["name"], "、".join(details))
    return {"coins": coins, "fish": fish, "baits": baits, "items": items,
            "premium": premium, "loss": loss, "shielded": shielded,
            "sonar": sonar, "buffs_added": buffs_added, "message": message}


def _lose_extra_cargo(state: Dict[str, Any], percent: int, *, allow_buffs: bool = True,
                      coins_and_fish_only: bool = False) -> Dict[str, Any]:
    cargo = state["cargo"]
    percent = max(0, min(100, int(percent)))
    loss = {"coins": int(cargo.get("coins", 0)) * percent // 100,
            "fish": 0, "baits": 0, "items": 0}
    groups = ("fish",) if coins_and_fish_only else ("fish", "baits", "items")
    for group in groups:
        loss[group] = sum(max(0, int(item.get("quantity", 1))) for item in cargo.get(group, [])) * percent // 100
    has_loss = any(loss.values())
    if allow_buffs and has_loss and "shield" in state.get("buffs", []):
        state["buffs"].remove("shield")
        return {"lost": {key: 0 for key in loss}, "shielded": True}
    for group in groups:
        rows = cargo.get(group, [])
        remaining = loss[group]
        for item in reversed(rows):
            if remaining <= 0:
                break
            quantity = max(0, int(item.get("quantity", 1)))
            removed = min(quantity, remaining)
            item["quantity"] = quantity - removed
            remaining -= removed
        cargo[group] = [item for item in rows if int(item.get("quantity", 0)) > 0]
    cargo["coins"] = max(0, int(cargo.get("coins", 0)) - loss["coins"])
    return {"lost": loss, "shielded": False}


def move(state: Mapping[str, Any], direction: str, catalogs: Tuple[Iterable[Any], ...] = ((), (), ()),
         rng: Any = None, confirmed: bool = False, config: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """Apply one direction action. Input state is never mutated."""
    new_state = _copy_state(state)
    if config:
        new_state.setdefault("config", {}).update(config)
    if direction not in DELTAS or new_state.get("status") != "active":
        return {"success": False, "state": new_state, "message": "无法朝这个方向移动，或本次探险已经结束。", "event": None, "rewards": {}}
    pending = new_state.get("pending_target")
    if pending and pending.get("direction") != direction:
        new_state["pending_target"] = None
    info = preview(new_state).get(direction)
    if info is None:
        return {"success": False, "state": new_state, "message": "该方向已到地图边界。", "event": None, "rewards": {}}
    if not info.get("available", True):
        return {"success": False, "state": new_state,
                "message": "该方向直到地图边界均已探索。本次未移动，不消耗氧气和行动次数。",
                "event": None, "rewards": {}}
    target_key = _key(*info["position"])
    skips_visited = int(state.get("movement_version", 1)) >= 2
    if not skips_visited and new_state["actions"] >= int(new_state.get("max_actions", MAX_MOVES)):
        new_state["status"] = "returned"
        return {"success": False, "state": new_state, "message": "已达到本局移动上限，自动返航。", "event": None, "rewards": {}, "auto_return": True}
    cost = info["oxygen_cost"]
    if int(new_state["oxygen"]) < cost:
        new_state["pending_target"] = None
        low = "🚨 氧气不足！剩余{}，该方向需要{}氧气，请寻找补给或 /回头结算。\n".format(new_state["oxygen"], cost) if int(new_state["oxygen"]) < 20 else ""
        return {"success": False, "state": new_state, "message": low + "氧气不足以移动{}。".format(direction), "event": None, "rewards": {}}
    binding = {"direction": direction, "position": info["position"],
               "origin": list(state["position"]), "oxygen_cost": cost,
               "skipped": info.get("skipped", 0)}
    if skips_visited:
        confirmed = confirmed and state.get("pending_target") == binding
    if info["requires_confirmation"] and target_key not in set(new_state.get("visited", [])) and not confirmed:
        new_state["pending_target"] = binding
        alert = "🚨 氧气不足！剩余{}，请寻找补给或 /回头结算。\n".format(new_state["oxygen"]) if int(new_state["oxygen"]) < 20 else ""
        route_hint = ""
        if info.get("skipped"):
            route_hint = "跳过{}个已探索地点，直达{}，共需{}点氧气。\n".format(
                info["skipped"], info["name"], cost)
        return {"success": False, "state": new_state,
                "message": alert + route_hint + "⚠️ 前方{}，确认前进会挑战高风险地点；再次发送{}确认，确认不额外耗氧或行动。".format(info["name"], direction),
                "event": None, "rewards": {}, "requires_confirmation": True}
    new_state["oxygen"] -= cost
    new_state["actions"] += 1
    new_state["position"] = list(info["position"])
    visited = set(new_state.get("visited", []))
    is_new = target_key not in visited
    new_state["pending_target"] = None
    rewards: Dict[str, Any] = {"coins": 0, "fish": [], "baits": [], "items": [],
                               "premium": 0, "base_coins": 0,
                               "loss": {"coins": 0, "fish": 0, "baits": 0, "items": 0}}
    event = dict(new_state["cells"][target_key])
    if is_new:
        visited.add(target_key)
        new_state["visited"] = sorted(visited)
        new_state.setdefault("revealed", []).append(target_key)
        old_base = int(new_state.get("base_coins", 0))
        fee = int(new_state.get("config", {}).get("entry_fee", ZONE_FEE[new_state["zone"]]))
        ratio = float(new_state.get("config", {}).get("base_reward_ratio", 0.20))
        raw_base = Decimal(len(visited - {_key(*START)}) * fee) * Decimal(str(ratio))
        new_base = int(raw_base.to_integral_value(rounding=ROUND_CEILING))
        new_state["base_coins"] = new_base
        rewards["base_coins"] = new_base - old_base
        if rng is None:
            rng = random.Random(int(event["seed"]))
        actual_catalogs = tuple(list(c) for c in catalogs)
        earned = _reward_cell(new_state, event, actual_catalogs, rng)
        rewards.update({k: earned[k] for k in
                        ("coins", "fish", "baits", "items", "premium", "loss", "shielded", "sonar", "buffs_added")})
        rewards["message"] = earned["message"]
    else:
        rewards["message"] = "已探索地点：{}，没有重复奖励。".format(event["name"])
    snapshot = new_state.get("hextech_snapshot", {})
    runtime = new_state.setdefault("hextech_runtime", {}) if snapshot else {}
    emergency = int(snapshot.get("emergency_oxygen", 0))
    if emergency and not runtime.get("oxygen_used") and int(new_state["oxygen"]) <= 20:
        restored = min(emergency, int(snapshot.get("oxygen_max", 100)) - int(new_state["oxygen"]))
        new_state["oxygen"] += restored
        runtime["oxygen_used"] = True
        rewards["message"] += "\n海克斯·应急氧舱：氧气+{}（本局已用）".format(restored)
    auto_rescue = int(new_state["oxygen"]) <= 0
    rescue_loss = {"coins": 0, "fish": 0}
    if auto_rescue:
        new_state["status"] = "rescued"
        rescued = rescue(new_state)
        new_state = rescued["state"]
        rescue_loss = rescued["actual_loss"]
    elif skips_visited and len(set(new_state["visited"])) == len(new_state["cells"]):
        new_state["status"] = "completed"
    elif not skips_visited and new_state["actions"] >= int(new_state["max_actions"]):
        new_state["status"] = "returned"
    warning = "🚨 氧气不足！剩余{}，请寻找补给或 /回头结算。\n".format(new_state["oxygen"]) if 0 < int(new_state["oxygen"]) < 20 else ""
    message = "🛟 氧气耗尽，救援队已将你带回。" if auto_rescue else warning + "{}｜氧气{} (-{})".format(rewards["message"], new_state["oxygen"], cost)
    rewards["rescue_loss"] = rescue_loss
    return {"success": True, "state": new_state, "message": message,
            "event": event, "rewards": rewards, "auto_rescue": auto_rescue,
            "oxygen_cost": cost, "skipped": info.get("skipped", 0),
            "auto_complete": new_state["status"] == "completed",
            "rescue_loss": rescue_loss,
            "auto_return": new_state["status"] == "returned"}


def rescue(state: Mapping[str, Any]) -> Dict[str, Any]:
    """Apply snapshotted insurance to extra coins/fish, preserving base/premium."""
    new_state = _copy_state(state)
    percent = int(new_state.get("hextech_snapshot", {}).get("rescue_loss_percent", 10))
    result = _lose_extra_cargo(new_state, percent, allow_buffs=False, coins_and_fish_only=True)
    actual_loss = {key: int(result["lost"].get(key, 0)) for key in ("coins", "fish")}
    return {"state": new_state, "lost": actual_loss, "actual_loss": actual_loss,
            "rescue_loss": actual_loss, "base_coins": int(new_state.get("base_coins", 0)),
            "premium": int(new_state.get("cargo", {}).get("premium", 0))}


def abyss_bonus(state, rescued):
    if state.get("zone") != "深渊区":
        return 0
    amounts = state.get("hextech_snapshot", {}).get("abyss_rewards", {})
    sites = len(set(state.get("visited", [])) - {_key(*START)})
    bonus = min(10, max(0, sites - 3)) * amounts.get("DS04", 0)
    if sites >= 6:
        bonus += amounts.get("DS02", 0)
        if not rescued:
            bonus += amounts.get("DS03", 0)
    return bonus


def settlement(state: Mapping[str, Any]) -> Dict[str, Any]:
    """Return separately-accounted protected and extra rewards."""
    fee = int(state.get("config", {}).get("entry_fee", ZONE_FEE[state["zone"]]))
    base = int(state.get("base_coins", 0))
    extra = int(state.get("cargo", {}).get("coins", 0))
    extra += abyss_bonus(state, state.get("status") == "rescued")
    return {"base_coins": base, "cargo": copy.deepcopy(state.get("cargo", {})),
            "entry_fee": fee, "net_coins": base + extra - fee,
            "new_sites": max(0, len(set(state.get("visited", [])) - {_key(*START)}))}
