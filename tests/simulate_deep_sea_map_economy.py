"""Reproducible v3 map economy simulation using the production rule engine."""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import statistics
from collections import defaultdict
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.services import deep_sea_map as rules
from core.services.deep_sea_events import ITEM_EFFECT_WHITELIST


ZONES = ("浅海区", "深海区", "深渊区")
STRATEGIES = ("random", "gold", "fish", "supply", "danger", "early_return", "old_cell")
def load_actual_catalogs(zone):
    """Read the same local fish.db templates that main.py uses, in read-only mode."""
    database = Path(__file__).resolve().parents[1] / "data" / "fish.db"
    connection = sqlite3.connect("file:{}?mode=ro".format(database.as_posix()), uri=True)
    connection.row_factory = sqlite3.Row
    try:
        fish_min, fish_max = {"浅海区": (1, 3), "深海区": (2, 4), "深渊区": (3, 5)}[zone]
        bait_max = {"浅海区": 3, "深海区": 4, "深渊区": 5}[zone]
        fish = [dict(row) for row in connection.execute("SELECT * FROM fish")
                if fish_min <= int(row["rarity"]) <= fish_max]
        baits = [dict(row) for row in connection.execute("SELECT * FROM baits")
                 if 0 < int(row["bait_id"]) and 0 < int(row["cost"] or 0) <= 3000
                 and int(row["rarity"]) <= bait_max]
        items = [dict(row) for row in connection.execute("SELECT * FROM items")
                 if bool(row["is_consumable"]) and int(row["item_id"]) > 0
                 and row["effect_type"] in ITEM_EFFECT_WHITELIST]
        return fish, baits, items
    finally:
        connection.close()


def _valid_moves(state):
    return {direction: data for direction, data in rules.preview(state).items()
            if state["oxygen"] >= data["oxygen_cost"]}


def _choose(state, strategy, rng):
    options = _valid_moves(state)
    if not options:
        return None
    visited = set(state["visited"])
    new = {d: v for d, v in options.items() if not v["already_visited"]}
    if strategy == "old_cell":
        repeated = {d: v for d, v in options.items() if v["already_visited"]}
        return rng.choice(list(repeated or options))
    if strategy == "danger":
        dangerous = {d: v for d, v in new.items() if v["dangerous"]}
        if dangerous:
            return max(dangerous, key=lambda d: (new[d]["position"][0], d == "下潜"))
        return max(new or options, key=lambda d: (options[d]["position"][0], d == "下潜"))
    if strategy == "supply" and state["oxygen"] < 62:
        supplies = {d: v for d, v in new.items() if state["cells"]["{},{}".format(*v["position"])]["supply"]}
        if supplies:
            return next(iter(supplies))
    if strategy == "gold":
        valuables = {d: v for d, v in new.items() if v["event_key"] in
                     {"treasure_chest", "shipwreck", "ghost_ship", "submarine", "deep_lord"}}
        if valuables:
            return max(valuables, key=lambda d: options[d]["position"][0])
    if strategy == "fish":
        schools = {d: v for d, v in new.items() if v["event_key"] == "fish_school"}
        if schools:
            return rng.choice(list(schools))
    if strategy == "supply":
        safe = {d: v for d, v in new.items() if not v["dangerous"]}
        if safe:
            return rng.choice(list(safe))
    if new:
        if strategy == "random":
            return rng.choice(list(new))
        # Any complete-route policy explores new sites before looping.
        return min(new, key=lambda d: (options[d]["oxygen_cost"], -options[d]["position"][0]))
    return rng.choice(list(options))


def play(zone, strategy, seed, catalogs, hextech_snapshot=None):
    rng = random.Random(seed ^ 0x5DEECE66D)
    state = rules.create_map(zone, "sim-{}".format(seed), seed=seed)
    if hextech_snapshot is not None:
        state["hextech_snapshot"] = dict(hextech_snapshot)
        state["hextech_runtime"] = {"oxygen_used": False, "premium_granted": 0}
        state["oxygen"] = hextech_snapshot["oxygen_max"]
    if strategy == "early_return":
        target = rng.randint(1, 4)
    else:
        target = 8
    steps = 0
    horizontal_moves = down_moves = up_moves = 0
    shield_grants = sonar_awards = 0
    while state["status"] == "active" and steps < 30:
        new_sites = len(set(state["visited"]) - {"0,2"})
        if strategy == "early_return" and new_sites >= target:
            break
        if strategy != "old_cell" and new_sites >= target:
            break
        direction = _choose(state, strategy, rng)
        if direction is None:
            break
        outcome = rules.move(state, direction, catalogs, confirmed=True)
        if not outcome["success"]:
            break
        state = outcome["state"]
        shield_grants += outcome.get("rewards", {}).get("buffs_added", []).count("护盾")
        sonar_awards += len(outcome.get("rewards", {}).get("sonar", []))
        if direction in ("左游", "右游"):
            horizontal_moves += 1
        elif direction == "下潜":
            down_moves += 1
        else:
            up_moves += 1
        steps += 1
        # one deliberately repeated reverse loop checks that visits cannot be farmed
        if strategy == "old_cell" and steps >= 8:
            break
    settled = rules.settlement(state)
    fish_count = sum(int(f.get("quantity", 1)) for f in state["cargo"].get("fish", []))
    fish_rarity_sum = sum(int(f.get("rarity", 1)) * int(f.get("quantity", 1))
                          for f in state["cargo"].get("fish", []))
    item_count = sum(int(item.get("quantity", 1)) for item in state["cargo"].get("items", []))
    bait_count = sum(int(item.get("quantity", 1)) for item in state["cargo"].get("baits", []))
    return {"seed": seed, "strategy": strategy, "status": state["status"],
            "new_sites": settled["new_sites"], "actions": state["actions"],
            "oxygen_left": state["oxygen"], "net_coins": settled["net_coins"],
            "base_coins": settled["base_coins"], "extra_coins": state["cargo"]["coins"],
            "fish": fish_count, "premium": state["cargo"]["premium"],
            "hextech_premium": state.get("hextech_runtime", {}).get("premium_granted", 0),
            "fish_rarity_sum": fish_rarity_sum, "items": item_count, "baits": bait_count,
            "sonar_cells": len(state.get("sonar_revealed", [])),
            "shield_grants": shield_grants, "sonar_awards": sonar_awards,
            "horizontal_moves": horizontal_moves, "down_moves": down_moves,
            "up_moves": up_moves,
            "oxygen_per_new_site": state["oxygen"] if not settled["new_sites"] else
            round((100 - state["oxygen"]) / settled["new_sites"], 3)}


def summarize(rows):
    if not rows:
        return {"count": 0}
    gold = [r["net_coins"] for r in rows]
    fish = [r["fish"] for r in rows]
    premium = [r["premium"] for r in rows]
    sorted_gold = sorted(gold)
    q10 = sorted_gold[int((len(sorted_gold) - 1) * 0.10)]
    return {
        "count": len(rows),
        "new_sites_mean": round(statistics.mean(r["new_sites"] for r in rows), 3),
        "coins_mean": round(statistics.mean(gold), 2),
        "coins_median": statistics.median(gold),
        "coins_p10": q10,
        "coins_loss_rate_pct": round(100 * sum(v < 0 for v in gold) / len(gold), 3),
        "fish_mean": round(statistics.mean(fish), 3),
        "premium_mean": round(statistics.mean(premium), 3),
        "premium_zero_rate_pct": round(100 * sum(v == 0 for v in premium) / len(premium), 3),
        "fish_mean_rarity": round(sum(r["fish_rarity_sum"] for r in rows) /
                                   max(1, sum(r["fish"] for r in rows)), 3),
        "items_mean": round(statistics.mean(r["items"] for r in rows), 3),
        "baits_mean": round(statistics.mean(r["baits"] for r in rows), 3),
        "sonar_cells_mean": round(statistics.mean(r["sonar_cells"] for r in rows), 3),
        "sonar_awards_mean": round(statistics.mean(r["sonar_awards"] for r in rows), 3),
        "shield_grants_mean": round(statistics.mean(r["shield_grants"] for r in rows), 3),
        "avg_oxygen_per_new_site": round(statistics.mean(r["oxygen_per_new_site"] for r in rows), 3),
        "horizontal_moves_mean": round(statistics.mean(r["horizontal_moves"] for r in rows), 3),
        "down_moves_mean": round(statistics.mean(r["down_moves"] for r in rows), 3),
        "up_moves_mean": round(statistics.mean(r["up_moves"] for r in rows), 3),
        "horizontal_oxygen_mean": round(statistics.mean(r["horizontal_moves"] * 6 for r in rows), 3),
        "vertical_oxygen_mean": round(statistics.mean(r["down_moves"] * 14 + r["up_moves"] * 8 for r in rows), 3),
        "at_least_5_sites_loss_rate_pct": round(100 * sum(r["net_coins"] < 0 for r in rows
                                                              if r["new_sites"] >= 5) /
                                                     max(1, sum(r["new_sites"] >= 5 for r in rows)), 3),
    }


def simulate(per_zone, seed_base):
    output = {"engine": "core.services.deep_sea_map", "catalog_source": "data/fish.db (SQLite read-only)",
              "runs_per_zone": per_zone,
              "strategy_mix": {}, "zones": {}}
    counts = {name: per_zone // len(STRATEGIES) for name in STRATEGIES}
    for name in STRATEGIES[:per_zone % len(STRATEGIES)]:
        counts[name] += 1
    output["strategy_mix"] = counts
    for z_index, zone in enumerate(ZONES):
        catalogs = load_actual_catalogs(zone)
        output.setdefault("catalog_counts", {})[zone] = {
            "fish": len(catalogs[0]), "baits": len(catalogs[1]), "items": len(catalogs[2])}
        rows_by_strategy = defaultdict(list)
        for s_index, strategy in enumerate(STRATEGIES):
            for i in range(counts[strategy]):
                seed = seed_base + z_index * 10_000_000 + s_index * 1_000_000 + i
                rows_by_strategy[strategy].append(play(zone, strategy, seed, catalogs))
        complete = [row for key in STRATEGIES[:4] for row in rows_by_strategy[key]
                    if row["new_sites"] >= 5]
        full = [row for key in STRATEGIES[:4] for row in rows_by_strategy[key]
                if row["new_sites"] >= 6]
        pressure = [row for key in STRATEGIES[4:] for row in rows_by_strategy[key]]
        output["zones"][zone] = {
            "overall": summarize([r for group in rows_by_strategy.values() for r in group]),
            "normal_complete_5plus": summarize(complete),
            "normal_full_6plus": summarize(full),
            "pressure_tests": summarize(pressure),
            "strategies": {key: summarize(value) for key, value in rows_by_strategy.items()},
            "normal_complete_targets": {
                "fish_3_to_6": bool(summarize(complete).get("fish_mean", 0) >= 3 and
                                     summarize(complete).get("fish_mean", 0) <= 6),
                "premium_expected": {"浅海区": (2, 3), "深海区": (3, 4), "深渊区": (4, 5)}[zone],
                "premium_in_range": ({"浅海区": (2, 3), "深海区": (3, 4), "深渊区": (4, 5)}[zone][0]
                                      <= summarize(complete).get("premium_mean", 0)
                                      <= {"浅海区": (2, 3), "深海区": (3, 4), "深渊区": (4, 5)}[zone][1]),
            },
        }
    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs-per-zone", type=int, default=100000)
    parser.add_argument("--seed", type=int, default=20261014)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = simulate(args.runs_per_zone, args.seed)
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
