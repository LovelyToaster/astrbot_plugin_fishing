"""用实际鱼区快照和钓鱼结算比较鱼饵，快照只读。"""

import argparse
from dataclasses import replace
import json
from pathlib import Path
import random
import sqlite3
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.test_hextech_fishing import make_service
from core.initial_data import BAIT_DATA
from core.repositories.sqlite_inventory_repo import SqliteInventoryRepository
from core.repositories.sqlite_item_template_repo import SqliteItemTemplateRepository
from core.services.fishing_zone_service import FishingZoneService
from core.utils import get_now


def run_case(zone, catalog, gear, bait, fallback, *, casts, seed, exhausted, preserve):
    rod, accessory, refine = gear
    zone = replace(zone, rare_fish_caught_this_cycle=0, rare_fish_caught_today=0)
    fish = catalog.get_all_fish()
    card = {"tier": "silver", "effects": [
        {"id": "S10", "params": {"bait_preserve_chance": 0.20}},
    ]} if preserve else None
    service, user, _, inventory = make_service(card, fish, [], bait=bait)
    inventory.zone = zone
    user.fishing_zone_id = zone.id
    user.coins = 10 ** 10
    user.fish_pond_capacity = 100
    rod_instance = SimpleNamespace(rod_id=rod.rod_id, refine_level=refine, current_durability=10**9)
    user.equipped_rod_instance_id = 1
    inventory.get_user_equipped_rod = lambda *args, **kwargs: rod_instance
    inventory.get_user_rod_instance_by_id = inventory.get_user_equipped_rod
    inventory.update_rod_instance = lambda *args, **kwargs: None
    if accessory:
        inventory.get_user_equipped_accessory = lambda *args, **kwargs: SimpleNamespace(
            accessory_id=accessory.accessory_id, refine_level=refine,
        )
    service.item_template_repo.get_rod_by_id = lambda _: rod
    service.item_template_repo.get_accessory_by_id = lambda _: accessory
    if bait and fallback and bait.is_consumable:
        user.fallback_bait_id = fallback.bait_id
        inventory.bait_stock[fallback.bait_id] = 1
        service.item_template_repo.get_bait_by_id = {bait.bait_id: bait, fallback.bait_id: fallback}.get
    inventory.get_all_zones = lambda: [zone]
    service.fishing_zone_service = FishingZoneService(service.item_template_repo, inventory, {})
    strategy = service.fishing_zone_service.get_strategy(zone.id)
    distribution = strategy.get_fish_rarity_distribution(user)
    strategy.get_fish_rarity_distribution = lambda _: distribution
    candidates = service._get_zone_fish_candidates(zone)
    service._get_zone_fish_candidates = lambda *args: candidates
    if bait:
        inventory.bait_stock[bait.bait_id] = casts + 1

    start_coins = user.coins
    value = premium = caught = rare = fish_count = 0
    quota = zone.rare_fish_quota_per_cycle
    for cast in range(casts):
        random.seed(seed + cast)
        zone.rare_fish_caught_this_cycle = quota if exhausted else 0
        zone.rare_fish_caught_today = zone.rare_fish_caught_this_cycle
        result = service._go_fish_in_transaction(user, None, {"_automatic": True})
        if result["success"]:
            item = result["fish"]
            caught += 1
            fish_count += item["catches"]
            rare += item["catches"] if item["rarity"] >= 4 else 0
            if item["sell_currency"] == "premium":
                premium += item["value"]
            else:
                value += item["value"]
    wear = 10**9 - rod_instance.current_durability
    repair = wear * min(10, 1 + (rod.rarity - 1) * 0.5) if rod.durability else 0
    used = len(inventory.bait_updates)
    scale = 100 / casts
    return {
        "net_before_bait": round((value + user.coins - start_coins - repair) * scale, 2),
        "caught": round(caught * scale, 2),
        "fish": round(fish_count * scale, 2),
        "rare": round(rare * scale, 2),
        "premium": round(premium * scale, 2),
        "used": round(used * scale, 2),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--casts", type=int, default=20000)
    parser.add_argument("--seed", type=int, default=20261219)
    parser.add_argument("--balance", choices=["trial", "final"], default="final")
    parser.add_argument("--preserve", action="store_true")
    args = parser.parse_args()
    path = str(args.snapshot.resolve())
    uri = args.snapshot.resolve().as_uri() + "?mode=ro&immutable=1"
    with sqlite3.connect(uri, uri=True) as conn:
        conn.row_factory = sqlite3.Row
        catalog = SqliteItemTemplateRepository(path)
        catalog._get_connection = lambda: conn
        zones = SqliteInventoryRepository(path).get_all_zones(conn=conn)
        by_name = {bait.name: bait for bait in catalog.get_all_baits()}
        baits = {
            "无饵": None,
            "亮片": by_name["亮片拟饵"],
            "大师": by_name["大师拟饵"],
            "赚钱": by_name["价值连城饵"],
            "图鉴": by_name["活虾"],
        }
        if args.balance == "trial":
            seeds = {row[0]: row for row in BAIT_DATA}
            for name in ("亮片", "大师", "赚钱", "图鉴"):
                bait = baits[name]
                row = seeds[bait.name]
                baits[name] = replace(bait, is_consumable=row[12], success_rate_modifier=row[7],
                                      rare_chance_modifier=row[8], value_modifier=row[10])
        for zone in zones:
            if not zone.is_active:
                continue
            profiles = {1: (1, None, 0), 2: (3, 2, 0), 3: (5, 4, 3)}
            rod_id, acc_id, refine = profiles.get(zone.id, (24, 32, 3))
            rod = catalog.get_rod_by_id(rod_id)
            acc = catalog.get_accessory_by_id(acc_id) if acc_id is not None else None
            fallback = baits["大师"] if rod.rarity >= baits["大师"].required_rod_rarity else baits["亮片"]
            # 限时区用原开放日期回放，单独与日常鱼区比较。
            clock = zone.available_from
            for exhausted in [False, True]:
                with patch("core.services.fishing_service.get_now") as now:
                    now.return_value = clock or get_now()
                    result = {
                        name: run_case(zone, catalog, (rod, acc, refine), bait, fallback, casts=args.casts,
                                       seed=args.seed, exhausted=exhausted, preserve=args.preserve)
                        for name, bait in baits.items()
                        if not bait or bait.required_rod_rarity <= rod.rarity
                    }
                print(json.dumps({"zone": zone.name, "rod": rod.name, "quota_exhausted": exhausted,
                                  "preserve": args.preserve, "results_per_100_casts": result},
                                 ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
