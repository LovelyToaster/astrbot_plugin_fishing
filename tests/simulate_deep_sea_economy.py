"""Run 100k+ pure-rule simulations per zone and exploration policy.

Example:
  python tests/simulate_deep_sea_economy.py --runs 100000

The simulator reads fish, bait, and item templates from the local plugin database
and imports the same draw, event, cargo-budget, and rescue functions used by the
service. It does not connect to or modify a user database.
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.services.deep_sea_events import (  # noqa: E402
    CHOICE_EVENTS,
    EVENTS,
    ZONE_REWARD_MULTIPLIER,
    advance_round,
    apply_rescue_loss,
    cargo_value,
    grant_completion_reward,
    prepare_sonar_preview,
    resolve_event,
    select_event,
)

ZONES = {
    "浅海区": {"fee": 10000, "rounds": 5},
    "深海区": {"fee": 55000, "rounds": 6},
    "深渊区": {"fee": 100000, "rounds": 8},
}
def load_catalogs(db_path: Path) -> tuple:
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        fish = [dict(row) for row in connection.execute(
            "SELECT fish_id, name, rarity, base_value FROM fish"
        )]
        baits = [dict(row) for row in connection.execute(
            "SELECT bait_id, name, rarity, cost FROM baits"
        )]
        items = [dict(row) for row in connection.execute(
            "SELECT item_id, name, rarity, cost, is_consumable, effect_type FROM items"
        )]
    finally:
        connection.close()
    return fish, baits, items


def zone_catalogs(zone: str, catalogs: tuple) -> tuple:
    fish, baits, items = catalogs
    fish_range = {"浅海区": (1, 3), "深海区": (2, 4), "深渊区": (3, 5)}[zone]
    bait_rarity = {"浅海区": 3, "深海区": 4, "深渊区": 5}[zone]
    return (
        [item for item in fish if fish_range[0] <= int(item["rarity"]) <= fish_range[1]],
        [item for item in baits if 0 < int(item["bait_id"]) and 0 < int(item["cost"]) <= 3000
         and int(item["rarity"]) <= bait_rarity],
        [item for item in items if bool(item["is_consumable"])
         and item["effect_type"] in {"RESET_FISHING_COOLDOWN", "FORECAST_WIPE_BOMB"}],
    )


def initial_state(zone: str, mode: str) -> Dict[str, Any]:
    values = ZONES[zone]
    cap = values["fee"] * 3
    return {
        "session_id": "simulation",
        "user_id": "simulation",
        "rules_version": 2,
        "zone": zone,
        "entry_fee": values["fee"],
        "round": 0,
        "max_rounds": values["rounds"],
        "oxygen": 100,
        "danger": 0,
        "injury_turns": 0,
        "buffs": [],
        "cargo": {"coins": 0, "fish": [], "baits": [], "items": [], "premium": 0},
        "pending_event": None,
        "last_event": None,
        "started_at": "simulation",
        "status": "active",
        "version": 0,
        "gold_cap": cap,
        "total_value_cap": cap,
        "last_mode": mode,
    }


def simulate_one(zone: str, mode: str, catalogs: tuple, rng: random.Random) -> Dict[str, Any]:
    fish, baits, items = zone_catalogs(zone, catalogs)
    fish_rarity = {int(item["fish_id"]): int(item["rarity"]) for item in fish}
    item_rarity = {int(item["item_id"]): int(item["rarity"]) for item in items}
    state = initial_state(zone, mode)
    rescued = False
    rounds = 0
    while int(state["round"]) < int(state["max_rounds"]):
        advance_round(state, mode)
        rounds += 1
        if int(state["oxygen"]) <= 0:
            apply_rescue_loss(state)
            rescued = True
            state["status"] = "rescued"
            break

        event_key = state.pop("sonar_event_key", None)
        if event_key and "sonar" in state["buffs"]:
            state["buffs"].remove("sonar")
        elif not event_key:
            event_key = select_event(state, rng)
        choice = None
        if event_key in CHOICE_EVENTS:
            choice = "1" if mode == "safe" else "2"
        resolve_event(
            state,
            event_key,
            mode,
            choice,
            rng=rng,
            fish_catalog=fish,
            bait_catalog=baits,
            item_catalog=items,
        )
        if state.get("force_retreat"):
            state.pop("force_retreat", None)
            state["status"] = "returned"
            break
        if int(state["oxygen"]) <= 0:
            apply_rescue_loss(state)
            rescued = True
            state["status"] = "rescued"
            break
        if int(state["round"]) >= int(state["max_rounds"]):
            state["status"] = "completed"
            grant_completion_reward(state, baits, items)
            break
        prepare_sonar_preview(state, rng)

    cargo = state["cargo"]
    equivalent = cargo_value(state, baits, items)
    return {
        "net_coins": int(cargo["coins"]) - int(state["entry_fee"]),
        "net_equivalent": equivalent - int(state["entry_fee"]),
        "coins": int(cargo["coins"]),
        "equivalent_value": equivalent,
        "premium": int(cargo["premium"]),
        "fish_count": sum(int(item["quantity"]) for item in cargo["fish"]),
        "rare_fish_count": sum(int(item["quantity"]) for item in cargo["fish"]
                                if fish_rarity.get(int(item["fish_id"]), 0) >= 4),
        "five_star_fish_count": sum(int(item["quantity"]) for item in cargo["fish"]
                                     if fish_rarity.get(int(item["fish_id"]), 0) >= 5),
        "fish_value": sum(int(item["unit_value"]) * int(item["quantity"]) for item in cargo["fish"]),
        "bait_count": sum(int(item["quantity"]) for item in cargo["baits"]),
        "item_count": sum(int(item["quantity"]) for item in cargo["items"]),
        "high_rarity_item_count": sum(int(item["quantity"]) for item in cargo["items"]
                                       if item_rarity.get(int(item["item_id"]), 0) >= 3),
        "rescued": rescued,
        "status": state["status"],
        "rounds": rounds,
        "completion_bonus": int(state.get("completion_reward_amount", 0)),
        "gold_cap_hit": int(cargo["coins"]) >= int(state["gold_cap"]),
        "total_value_cap_hit": equivalent - int(cargo["premium"]) * 5000 >= int(state["total_value_cap"]),
    }


def percentile(sorted_values: List[int], fraction: float) -> int:
    if not sorted_values:
        return 0
    index = max(0, min(len(sorted_values) - 1, int((len(sorted_values) - 1) * fraction)))
    return int(sorted_values[index])


def summarize(zone: str, mode: str, rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    net_coins = sorted(row["net_coins"] for row in rows)
    net_equivalent = sorted(row["net_equivalent"] for row in rows)
    count = len(rows)
    mean = lambda key: round(statistics.fmean(row[key] for row in rows), 2)
    return {
        "zone": zone,
        "strategy": mode,
        "runs": count,
        "entry_fee": ZONES[zone]["fee"],
        "rounds": ZONES[zone]["rounds"],
        "net_coin_percentiles": {
            "p05": percentile(net_coins, 0.05),
            "p25": percentile(net_coins, 0.25),
            "p50": percentile(net_coins, 0.50),
            "p75": percentile(net_coins, 0.75),
            "p95": percentile(net_coins, 0.95),
        },
        "net_equivalent_percentiles": {
            "p05": percentile(net_equivalent, 0.05),
            "p50": percentile(net_equivalent, 0.50),
            "p95": percentile(net_equivalent, 0.95),
        },
        "mean_net_coins": mean("net_coins"),
        "mean_net_equivalent": mean("net_equivalent"),
        "coin_loss_rate": round(sum(row["net_coins"] < 0 for row in rows) / count, 4),
        "equivalent_loss_rate": round(sum(row["net_equivalent"] < 0 for row in rows) / count, 4),
        "rescue_rate": round(sum(row["rescued"] for row in rows) / count, 4),
        "natural_completion_rate": round(sum(row["status"] == "completed" for row in rows) / count, 4),
        "mean_rounds_played": mean("rounds"),
        "completion_bonus": {
            "mean_per_run": mean("completion_bonus"),
            "completion_runs_with_bonus_rate": round(sum(row["completion_bonus"] > 0 for row in rows) / count, 4),
        },
        "premium": {
            "mean_per_run": mean("premium"),
            "runs_with_premium_rate": round(sum(row["premium"] > 0 for row in rows) / count, 4),
            "p95_per_run": percentile(sorted(row["premium"] for row in rows), 0.95),
            "max_per_run": max(row["premium"] for row in rows),
        },
        "other_cargo": {
            "mean_fish_count": mean("fish_count"),
            "mean_fish_value": mean("fish_value"),
            "mean_bait_count": mean("bait_count"),
            "mean_item_count": mean("item_count"),
        },
        "advanced_drops": {
            "mean_rarity_4_plus_fish": mean("rare_fish_count"),
            "runs_with_rarity_4_plus_fish_rate": round(sum(row["rare_fish_count"] > 0 for row in rows) / count, 4),
            "mean_five_star_fish": mean("five_star_fish_count"),
            "runs_with_five_star_fish_rate": round(sum(row["five_star_fish_count"] > 0 for row in rows) / count, 4),
            "mean_rarity_3_plus_items": mean("high_rarity_item_count"),
        },
        "cap_rates": {
            "gold_cap": round(sum(row["gold_cap_hit"] for row in rows) / count, 4),
            "total_value_cap": round(sum(row["total_value_cap_hit"] for row in rows) / count, 4),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=100000, help="runs per zone and strategy (minimum 100000)")
    parser.add_argument("--seed", type=int, default=20261013)
    parser.add_argument(
        "--db",
        type=Path,
        default=ROOT / "data" / "astrbot_plugin_fishing_again" / "fish.db",
        help="read-only source database used for live game templates",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "tests" / "deep_sea_economy_simulation_2026-10-13.json",
    )
    args = parser.parse_args()
    if args.runs < 100000:
        parser.error("--runs must be at least 100000 to meet the approved simulation requirement")
    if not args.db.exists():
        parser.error("template database does not exist: {}".format(args.db))

    catalogs = load_catalogs(args.db)
    started = time.time()
    summaries = []
    for zone_index, zone in enumerate(ZONES):
        for strategy_index, mode in enumerate(("safe", "adventure")):
            rng = random.Random(args.seed + zone_index * 1000 + strategy_index)
            rows = [simulate_one(zone, mode, catalogs, rng) for _ in range(args.runs)]
            summaries.append(summarize(zone, mode, rows))
            print("completed {} / {}".format(zone, mode), flush=True)

    try:
        database_label = str(args.db.relative_to(ROOT))
    except ValueError:
        database_label = str(args.db)
    result = {
        "date": "2026-10-13",
        "seed": args.seed,
        "runs_per_zone_strategy": args.runs,
        "strategies": {
            "safe": "稳妥每轮 + 九类选择事件选1；幽灵商船按标价购买护盾；深海之主时安全撤离",
            "adventure": "冒险每轮 + 九类选择事件选2；幽灵商船选择不消费离开",
        },
        "template_database": database_label,
        "template_counts": {
            "fish": len(catalogs[0]), "baits": len(catalogs[1]), "items": len(catalogs[2]),
            "safe_item_effect_types": sorted({
                item.get("effect_type") for item in catalogs[2]
                if item.get("is_consumable") and item.get("effect_type") in {"RESET_FISHING_COOLDOWN", "FORECAST_WIPE_BOMB"}
            }),
        },
        "event_types": len(EVENTS),
        "zone_event_coin_reward_multipliers": ZONE_REWARD_MULTIPLIER,
        "total_sessions": args.runs * len(ZONES) * 2,
        "results": summaries,
        "elapsed_seconds": round(time.time() - started, 2),
        "valuation_notes": [
            "Fish use stored template base_value and are reported separately from wallet coins.",
            "Bait uses template shop cost; allowed consumable items use max(template cost, 500) as a conservative estimate.",
            "Premium currency is valued at 5000 coins only for the equivalent-value metric; no premium cap or budget applies.",
            "This is a rules simulation with 100000 runs per zone and strategy, not player playtest or a claim of final balance.",
            "No per-round stipend is granted; coin income comes from encounter outcomes, bounded by session caps.",
            "Natural completion adds a one-time 10% entry-fee coin bonus, subject to the same gold and total-value caps.",
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("wrote {}".format(args.output))
    print("elapsed {:.1f}s".format(result["elapsed_seconds"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
