"""Paired-seed deep-sea Hextech comparison against the production engine."""
import argparse
import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.simulate_deep_sea_map_economy import play, load_actual_catalogs
from core.services.deep_sea_hextech import build_deep_sea_snapshot, roll_deep_sea_params


def simulate(runs=200, seed=20261022, premium_only=False):
    variants = {"baseline": None}
    for tier in ("silver", "gold", "prismatic"):
        for label, ids in (("coins", ["DS01"]), ("emergency", ["DS02"]),
                           ("insurance", ["DS03"]), ("oxygen", ["DS04"]),
                           ("premium", ["DS05"]), ("both_oxygen", ["DS02", "DS04"])):
            if premium_only and label != "premium":
                continue
            variants[tier + ":" + label] = build_deep_sea_snapshot({
                "effects": [{"id": key, "params": roll_deep_sea_params(key, tier)} for key in ids]})
    result = {"runs_per_variant_zone": runs, "seed": seed,
              "catalog_source": "local data/fish.db read-only",
              "variant_snapshots": variants, "zones": {}}
    strategies = ("gold", "supply", "danger")
    for zone in ("浅海区", "深海区", "深渊区"):
        catalogs = load_actual_catalogs(zone)
        metrics = {}
        for label, snapshot in variants.items():
            rows = [play(zone, strategies[i % len(strategies)], seed + i, catalogs, snapshot)
                    for i in range(runs)]
            coins = sorted(row["net_coins"] for row in rows)
            extra = [row["hextech_premium"] for row in rows]
            if snapshot:
                assert max(extra) <= snapshot["premium_limit"]
            metrics[label] = {
                "net_median": statistics.median(coins),
                "net_p95": coins[int((len(coins) - 1) * .95)],
                "loss_rate": round(sum(x < 0 for x in coins) / runs, 4),
                "rescue_rate": round(sum(x["status"] == "rescued" for x in rows) / runs, 4),
                "sites_mean": round(statistics.mean(x["new_sites"] for x in rows), 3),
                "premium_event_mean": round(statistics.mean(x["premium"] - x["hextech_premium"] for x in rows), 3),
                "premium_hextech_mean": round(statistics.mean(extra), 3),
                "premium_hextech_max": max(extra),
            }
        result["zones"][zone] = metrics
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=200)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--premium-only", action="store_true")
    args = parser.parse_args()
    if args.runs <= 0:
        parser.error("--runs must be positive")
    data = simulate(args.runs, premium_only=args.premium_only)
    rendered = json.dumps(data, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    else:
        print(rendered)
