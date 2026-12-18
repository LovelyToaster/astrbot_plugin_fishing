"""固定种子，四组独立实际发牌。比较每百竿的期望，按策略和鱼区分层。"""
import argparse
import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_hextech_fishing import FishingService
from core.services.hextech_service import HextechService


def run(n, version, keep):
    seed = 20261218 + 10 * version + keep
    rng = random.Random(seed)
    service = HextechService(None, rng=rng, config={"balance_v6": version})
    results = {}
    for index in range(n):
        mode = ("手动", "自动")[index % 2]
        top = (4, 6, 8)[index // 2 % 3]
        quota = bool(index // 6 % 2)
        equipment = (1, 4)[index // 12 % 2]
        group = service._make_offers()
        if keep:
            slot = max(range(3), key=lambda j: len(group[j]["effects"]))
            saved = group[slot]
            group = service._make_offers(retained=(slot, saved))
            assert group[slot] == saved
        chances = []
        for card in group:
            quality = FishingService._quality_chance_from_modifier(equipment, .35)
            rare = {4: .8, 6: .85, 8: .93}[top] if quota else .04
            freq = dict(C34=.7*rare, S17=.3, G17=.7*rare*quality,
                        P17=.7*rare*{4: 1, 6: .012, 8: .022}[top])
            chances.append(sum(e["params"].get("premium_base", 0)
                               + e["params"].get("premium_chance", 0)*freq[e["id"]]
                               for e in card["effects"] if e["id"] in freq))
        results.setdefault((mode, top, quota, equipment), []).append(max(chances)*100)
    print(seed, n, statistics.mean(x for vals in results.values() for x in vals),
          {k: round(statistics.mean(v), 4) for k, v in results.items()}, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--groups", type=int, default=100000)
    parser.add_argument("--case", type=int, choices=range(4))
    args = parser.parse_args()
    for case in range(4) if args.case is None else [args.case]:
        run(args.groups, case // 2, case % 2)
