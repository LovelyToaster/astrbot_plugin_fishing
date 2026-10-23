import copy
import random
import unittest
from unittest.mock import Mock

from core.services import deep_sea_map as rules
from core.services.deep_sea_hextech import build_deep_sea_snapshot, roll_deep_sea_params
from core.services.hextech_effects import EFFECTS, roll_card, describe_card, _v4_params


def card(effect_ids, tier="gold"):
    return {"tier": tier, "effects": [{"id": key, "tier": tier,
        "params": roll_deep_sea_params(key, tier)} for key in effect_ids]}


def state_with(effect_ids=(), tier="gold"):
    state = rules.create_map("浅海", "test", seed=1234)
    state["hextech_snapshot"] = build_deep_sea_snapshot(card(effect_ids, tier))
    state["hextech_runtime"] = {"oxygen_used": False, "premium_granted": 0}
    state["oxygen"] = state["hextech_snapshot"]["oxygen_max"]
    return state


class DeepSeaHextechTests(unittest.TestCase):
    def test_parameters_and_gift_maximum(self):
        for tier, extra, limit in (("silver", 10, 2), ("gold", 20, 4), ("prismatic", 30, 6)):
            snapshot = build_deep_sea_snapshot(card(["DS04", "DS05"], tier))
            self.assertEqual(snapshot["oxygen_max"], 100 + extra)
            self.assertEqual(snapshot["premium_limit"], limit)
        parent = card(["DS04", "DS05"], "silver")
        parent["gifts"] = [card(["DS04", "DS05"], "prismatic"), card(["DS04"], "gold")]
        snapshot = build_deep_sea_snapshot(parent)
        self.assertEqual(snapshot["extra_oxygen"], 30)
        self.assertEqual(snapshot["premium_limit"], 6)
        self.assertEqual(snapshot["premium_chance"], .38)

    def test_premium_expected_reward_is_about_half_cap_after_eight_sites(self):
        from math import comb
        for tier in ("silver", "gold", "prismatic"):
            params = roll_deep_sea_params("DS05", tier)
            probability, limit = params["premium_chance"], params["premium_limit"]
            expected = sum(min(k, limit) * comb(8, k) * probability ** k
                           * (1 - probability) ** (8 - k) for k in range(9))
            self.assertAlmostEqual(expected, limit / 2, delta=.05)

    def test_deep_effects_roll_and_describe_but_never_enter_fishing_only_card(self):
        seen = set()
        rng = random.Random(22)
        for tier in ("silver", "gold", "prismatic"):
            for _ in range(150):
                generated = roll_card(tier, rng)
                describe_card(generated, [1, 3, 5])
                seen.update(e["id"] for e in generated["effects"] if e["id"].startswith("DS"))
                pure = roll_card(tier, rng, fishing_only=True)
                self.assertTrue(all(EFFECTS[e["id"]]["operation"] == "fishing" for e in pure["effects"]))
        self.assertEqual(seen, {"DS01", "DS02", "DS03", "DS04", "DS05"})
        self.assertEqual(_v4_params("DS05", "gold", rng, gift=True)["premium_limit"], 4)

    def test_coin_bonus_only_affects_extra_coins(self):
        base = state_with()
        boosted = state_with(["DS01"])
        cell = {"family": "treasure", "depth": 1, "name": "宝藏"}
        normal = rules._reward_cell(base, cell, ([], [], []), random.Random(5))
        enhanced = rules._reward_cell(boosted, cell, ([], [], []), random.Random(5))
        self.assertEqual(enhanced["coins"], normal["coins"] + normal["coins"] // 5)
        self.assertEqual(base["base_coins"], boosted["base_coins"])
        self.assertEqual(normal["premium"], enhanced["premium"])

    def test_supply_respects_extended_maximum(self):
        state = state_with(["DS04"])
        state["oxygen"] = 115
        rules._reward_cell(state, {"family": "supply", "depth": 0, "name": "补给"},
                           ([], [], []), random.Random(2))
        self.assertEqual(state["oxygen"], 120)
        self.assertEqual(state["max_actions"], 20)

    def test_emergency_fires_before_zero_oxygen_rescue_only_once(self):
        state = state_with(["DS02", "DS04"])
        state["oxygen"] = rules.preview(state)["左游"]["oxygen_cost"]
        state["cells"]["0,1"]["family"] = "fish"
        result = rules.move(state, "左游", confirmed=True, rng=random.Random(1))
        self.assertFalse(result["auto_rescue"])
        self.assertFalse(state["hextech_runtime"]["oxygen_used"])
        self.assertEqual(result["state"]["oxygen"], 12)
        self.assertTrue(result["state"]["hextech_runtime"]["oxygen_used"])
        next_state = result["state"]
        next_state["oxygen"] = rules.preview(next_state)["右游"]["oxygen_cost"]
        target = rules.preview(next_state)["右游"]["position"]
        next_state["cells"]["{},{}".format(*target)]["family"] = "fish"
        result = rules.move(next_state, "右游", confirmed=True, rng=random.Random(1))
        self.assertTrue(result["auto_rescue"])

    def test_premium_cap_is_separate_from_event_currency_and_survives_rescue(self):
        state = state_with(["DS05"])
        state["hextech_snapshot"]["premium_chance"] = 1
        cell = {"family": "pearl", "depth": 0, "name": "珍珠"}
        rng = Mock()
        rng.random.return_value = 0
        for _ in range(8):
            rules._reward_cell(state, cell, ([], [], []), rng)
        self.assertEqual(state["hextech_runtime"]["premium_granted"], 4)
        self.assertEqual(state["cargo"]["premium"], 12)  # 8 original + 4 Hextech
        self.assertEqual(rules.rescue(state)["premium"], 12)

    def test_zero_chance_invalid_move_and_confirmation_do_not_proc(self):
        state = state_with(["DS02", "DS05"])
        state["hextech_snapshot"]["premium_chance"] = 0
        state["oxygen"] = 10
        before = copy.deepcopy(state)
        self.assertFalse(rules.move(state, "上浮")["success"])
        self.assertEqual(state, before)
        rules._reward_cell(state, {"family": "fish", "depth": 0, "name": "鱼群"},
                           ([], [], []), random.Random(1))
        self.assertEqual(state["hextech_runtime"]["premium_granted"], 0)

    def test_all_premium_tiers_enforce_exact_cap(self):
        for tier, limit in (("silver", 2), ("gold", 4), ("prismatic", 6)):
            state = state_with(["DS05"], tier)
            state["hextech_snapshot"]["premium_chance"] = 1
            for _ in range(20):
                rules._reward_cell(state, {"family": "fish", "depth": 0, "name": "鱼群"},
                                   ([], [], []), random.Random(1))
            self.assertEqual(state["hextech_runtime"]["premium_granted"], limit)

    def test_rescue_insurance_and_original_no_card_rules(self):
        for tier, loss in (("silver", 8), ("gold", 5), ("prismatic", 0)):
            state = state_with(["DS03"], tier)
            state["cargo"]["coins"] = 100
            state["cargo"]["premium"] = 3
            state["base_coins"] = 200
            result = rules.rescue(state)
            self.assertEqual(result["lost"]["coins"], loss)
            self.assertEqual(result["premium"], 3)
            self.assertEqual(result["base_coins"], 200)
        old = rules.create_map("浅海", "old", seed=1234)
        neutral = copy.deepcopy(old)
        neutral["hextech_snapshot"] = build_deep_sea_snapshot(None)
        for direction in ("左游", "右游", "下潜"):
            a = rules.move(old, direction, confirmed=True)
            b = rules.move(neutral, direction, confirmed=True)
            old, neutral = a["state"], b["state"]
            self.assertEqual(a["rewards"], b["rewards"])
            self.assertEqual(old["oxygen"], neutral["oxygen"])
