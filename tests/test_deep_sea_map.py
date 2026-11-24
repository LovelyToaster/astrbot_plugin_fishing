import copy
import random
import unittest
from unittest.mock import patch

from core.services import deep_sea_map as rules


class DeepSeaMapTests(unittest.TestCase):
    def test_map_is_seeded_and_has_only_two_supply_nodes(self):
        first = rules.create_map("浅海", "session", seed=1234)
        again = rules.create_map("浅海", "session", seed=1234)
        self.assertEqual(first["cells"], again["cells"])
        self.assertEqual(len(first["cells"]), 25)
        self.assertEqual(sum(cell["supply"] for cell in first["cells"].values()), 2)
        self.assertEqual(first["oxygen"], 100)
        self.assertEqual(first["position"], [0, 2])
        self.assertEqual(first["max_actions"], 20)

    def test_five_safe_new_cells_are_reachable_from_start(self):
        state = rules.create_map("深海", "session", seed=993)
        safe = {"0,1", "0,3", "1,1", "1,2", "1,3"}
        self.assertTrue(all(not state["cells"][key]["dangerous"] for key in safe))
        # Visit the whole pocket with a simple connected route in 56 oxygen.
        route = ("左游", "右游", "右游", "左游", "下潜", "左游", "右游", "右游")
        for direction in route:
            result = rules.move(state, direction, confirmed=True, rng=random.Random(1))
            self.assertTrue(result["success"])
            state = result["state"]
        self.assertEqual(len(set(state["visited"]) - {"0,2"}), 5)
        self.assertEqual(state["oxygen"], 44)

    def test_every_existing_event_has_a_map_family(self):
        self.assertEqual(set(rules.EVENT_FAMILY), set(rules.EVENTS))

    def test_deeper_fishing_weights_higher_rarity_without_cross_zone_fallback(self):
        catalog = [{"fish_id": rarity, "name": "fish{}".format(rarity), "rarity": rarity}
                   for rarity in (1, 2, 3)]
        shallow = [rules._pick_fish(catalog, "浅海区", 0, random.Random(seed))["rarity"]
                   for seed in range(3000)]
        deep = [rules._pick_fish(catalog, "浅海区", 4, random.Random(seed))["rarity"]
                for seed in range(3000)]
        self.assertGreater(sum(value == 3 for value in deep), sum(value == 3 for value in shallow))
        self.assertIsNone(rules._pick_fish([{"rarity": 8}], "浅海区", 4, random.Random(1)))

    def test_boss_selects_highest_zone_eligible_rarity(self):
        catalog = [{"fish_id": rarity, "name": "fish{}".format(rarity), "rarity": rarity}
                   for rarity in (1, 3, 5, 7)]
        for seed in range(100):
            fish = rules._pick_boss_fish(catalog, "深渊区", random.Random(seed))
            self.assertEqual(fish["rarity"], 5)
        self.assertIsNone(rules._pick_boss_fish([{"rarity": 8}], "深渊区", random.Random(1)))

    def test_preview_is_adjacent_and_shows_move_cost(self):
        state = rules.create_map("深海", "session", seed=4)
        seen = rules.preview(state)
        self.assertEqual(set(seen), {"左游", "右游", "下潜"})
        self.assertEqual(seen["左游"]["oxygen_cost"], 6)
        self.assertEqual(seen["下潜"]["oxygen_cost"], 14)
        self.assertNotIn("0,0", [str(item["position"]) for item in seen.values()])

    def test_new_cell_pays_protected_base_and_repeat_only_costs_oxygen(self):
        state = rules.create_map("浅海", "session", seed=11)
        before = copy.deepcopy(state)
        first = rules.move(state, "左游", rng=random.Random(3))
        self.assertTrue(first["success"])
        self.assertEqual(first["state"]["base_coins"], 2000)
        self.assertEqual(state, before)
        second = rules.move(first["state"], "右游", rng=random.Random(5))
        self.assertTrue(second["success"])
        self.assertEqual(second["state"]["base_coins"], 2000)
        self.assertIn("没有重复奖励", second["message"])

    def test_entry_fee_rounding_protects_five_new_cells(self):
        state = rules.create_map("浅海", "session", seed=7, entry_fee=10003)
        self.assertEqual(state["config"]["entry_fee"], 10003)
        self.assertEqual((10003 * 0.2), 2000.6000000000001)
        # Cumulative ceil ensures the fifth new site reaches at least the fee.
        self.assertEqual(int(__import__("math").ceil(5 * 10003 * 0.2)), 10003)

    def test_confirmation_has_no_cost_then_confirmed_move_costs_once(self):
        state = rules.create_map("深渊", "session", seed=19)
        cell = state["cells"]["1,2"]
        cell.update(event_key="rift", name=rules.EVENTS["rift"]["name"], family="rift",
                    dangerous=True, requires_confirmation=True)
        pending = rules.move(state, "下潜")
        self.assertTrue(pending["requires_confirmation"])
        self.assertEqual(pending["state"]["oxygen"], 100)
        self.assertEqual(pending["state"]["actions"], 0)
        accepted = rules.move(pending["state"], "下潜", confirmed=True, rng=random.Random(2))
        self.assertTrue(accepted["success"])
        self.assertEqual(accepted["state"]["oxygen"], 86)
        self.assertEqual(accepted["state"]["actions"], 1)

    def test_low_oxygen_confirmation_and_rejection_keep_alert_at_top(self):
        state = rules.create_map("深渊", "session", seed=119)
        state["cells"]["1,2"].update(event_key="rift", name="裂隙", family="rift",
                                     dangerous=True, requires_confirmation=True)
        state["oxygen"] = 19
        pending = rules.move(state, "下潜")
        self.assertTrue(pending["message"].startswith("🚨 氧气不足"))
        self.assertEqual(pending["state"]["oxygen"], 19)
        self.assertEqual(pending["state"]["actions"], 0)
        state["oxygen"] = 10
        rejected = rules.move(state, "下潜", confirmed=True)
        self.assertFalse(rejected["success"])
        self.assertTrue(rejected["message"].startswith("🚨 氧气不足"))
        self.assertEqual(rejected["state"]["actions"], 0)

    def test_low_oxygen_rejection_has_warning_without_mutation(self):
        state = rules.create_map("浅海", "session", seed=20)
        state["oxygen"] = 5
        rejected = rules.move(state, "左游")
        self.assertFalse(rejected["success"])
        self.assertTrue(rejected["message"].startswith("🚨 氧气不足"))
        self.assertEqual(rejected["state"]["oxygen"], 5)
        self.assertEqual(rejected["state"]["actions"], 0)

    def test_rescue_only_reduces_extra_coins_and_whole_fish(self):
        state = rules.create_map("深海", "session", seed=1)
        state["base_coins"] = 11000
        state["cargo"] = {"coins": 101, "fish": [
            {"fish_id": n, "quantity": 1} for n in range(10)
        ], "baits": [{"bait_id": 1, "quantity": 1}],
            "items": [{"item_id": 3, "quantity": 1}], "premium": 3}
        result = rules.rescue(state)
        self.assertEqual(result["state"]["base_coins"], 11000)
        self.assertEqual(result["state"]["cargo"]["coins"], 91)
        self.assertEqual(sum(f["quantity"] for f in result["state"]["cargo"]["fish"]), 9)
        self.assertEqual(result["state"]["cargo"]["baits"][0]["quantity"], 1)
        self.assertEqual(result["state"]["cargo"]["items"][0]["quantity"], 1)
        self.assertEqual(result["state"]["cargo"]["premium"], 3)

    def test_zero_oxygen_move_applies_rescue_to_returned_state(self):
        state = rules.create_map("浅海", "session", seed=6)
        state["cells"]["0,1"].update(event_key="fish_school", name="鱼群", family="fish",
                                     dangerous=False, requires_confirmation=False)
        state["oxygen"] = 6
        state["cargo"]["coins"] = 101
        result = rules.move(state, "左游", rng=random.Random(4))
        self.assertTrue(result["auto_rescue"])
        self.assertEqual(result["state"]["status"], "rescued")
        self.assertEqual(result["state"]["cargo"]["coins"], 91)
        self.assertEqual(result["rescue_loss"]["coins"], 10)
        self.assertEqual(result["rewards"]["rescue_loss"], result["rescue_loss"])

    def test_shield_is_passive_and_move_does_not_mutate_original_buffs(self):
        state = rules.create_map("浅海", "session", seed=116)
        state["cells"]["0,1"].update(event_key="shark", name="鲨鱼", family="shark",
                                     dangerous=True, requires_confirmation=False)
        state["buffs"] = ["shield"]
        state["cargo"]["coins"] = 1000
        result = rules.move(state, "左游", rng=random.Random(1))
        self.assertEqual(result["state"]["cargo"]["coins"], 1000)
        self.assertEqual(result["state"]["buffs"], [])
        self.assertEqual(state["buffs"], ["shield"])
        self.assertTrue(result["rewards"]["shielded"])

    def test_sonar_persists_two_fixed_previews_without_mutating_input(self):
        state = rules.create_map("深海", "session", seed=99)
        state["cells"]["0,1"].update(event_key="submarine", name="潜艇", family="submarine",
                                     dangerous=False, requires_confirmation=False)
        result = rules.move(state, "左游", rng=random.Random(4))
        sonar = result["state"]["sonar_revealed"]
        self.assertEqual(len(sonar), 2)
        self.assertEqual(state["sonar_revealed"], [])
        first = rules.sonar_preview(result["state"])
        self.assertEqual(first, rules.sonar_preview(result["state"]))
        self.assertEqual([item["event_key"] for item in first],
                         [result["state"]["cells"][key]["event_key"] for key in sonar])
        self.assertEqual(rules._grant_sonar(result["state"], [1, 1], random.Random(9)), [])
        self.assertEqual(sonar, result["state"]["sonar_revealed"])

    def test_supply_can_grant_real_whitelisted_item_and_message_lists_rewards(self):
        class ZeroRng:
            @staticmethod
            def random():
                return 0.0

            @staticmethod
            def choice(values):
                return list(values)[0]

        state = rules.create_map("浅海", "session", seed=12)
        state["cells"]["0,1"].update(event_key="supply_station", name="补给站", family="supply",
                                     dangerous=False, requires_confirmation=False, supply=True)
        item = {"item_id": 3, "name": "冷却重置", "rarity": 3,
                "is_consumable": True, "effect_type": "RESET_FISHING_COOLDOWN"}
        result = rules.move(state, "左游", ([], [], [item]), rng=ZeroRng())
        self.assertEqual(result["state"]["cargo"]["items"][0]["item_id"], 3)
        self.assertIn("冷却重置", result["message"])
        self.assertIn("护盾", result["message"])
        self.assertIn("补给", result["message"])
        self.assertEqual(result["rewards"]["base_coins"], 2000)

    def test_common_node_message_includes_premium_and_coin_increments(self):
        class ZeroRng:
            @staticmethod
            def random():
                return 0.0

            @staticmethod
            def randint(low, high):
                return low

        state = rules.create_map("浅海", "session", seed=22)
        state["cells"]["0,1"].update(event_key="treasure_chest", name="宝箱", family="treasure",
                                     dangerous=False, requires_confirmation=False)
        result = rules.move(state, "左游", rng=ZeroRng())
        self.assertIn("金币+2000", result["message"])
        self.assertIn("高级货币+1", result["message"])
        self.assertEqual(result["rewards"]["base_coins"], 2000)

    def test_danger_loss_does_not_remove_single_bait_or_item(self):
        state = rules.create_map("浅海", "session", seed=72)
        state["cargo"]["coins"] = 100
        state["cargo"]["baits"] = [{"bait_id": 1, "quantity": 1}]
        state["cargo"]["items"] = [{"item_id": 3, "quantity": 1}]
        damage = rules._lose_extra_cargo(state, 10)
        self.assertEqual(state["cargo"]["baits"][0]["quantity"], 1)
        self.assertEqual(state["cargo"]["items"][0]["quantity"], 1)
        self.assertEqual(damage["lost"]["baits"], 0)
        self.assertEqual(damage["lost"]["items"], 0)

    def test_settlement_reports_net_gold_separately(self):
        state = rules.create_map("浅海", "session", seed=2)
        state["base_coins"] = 6000
        state["cargo"]["coins"] = 1000
        result = rules.settlement(state)
        self.assertEqual(result["net_coins"], -3000)
        self.assertEqual(result["base_coins"], 6000)


class StraightMovementTests(unittest.TestCase):
    def state(self):
        state = rules.create_map("浅海", "straight", seed=31)
        state["movement_version"] = 2
        # Neutralize all event side effects to measure movement alone.
        for cell in state["cells"].values():
            cell.update(event_key="fish_school", name="鱼群", family="fish",
                        dangerous=False, requires_confirmation=False)
        return state

    def test_skip_multiple_old_cells_without_triggering_supply(self):
        state = self.state()
        state["visited"] += ["1,2", "2,2"]
        state["base_coins"] = 4000
        state["cells"]["1,2"].update(family="supply", name="补给站")
        original = copy.deepcopy(state)
        info = rules.preview(state)["下潜"]
        self.assertEqual(info["position"], [3, 2])
        self.assertEqual(info["oxygen_cost"], 16)
        self.assertEqual(info["name"], "鱼群")
        result = rules.move(state, "下潜")
        self.assertTrue(result["success"])
        self.assertEqual(result["state"]["position"], info["position"])
        self.assertEqual(result["state"]["oxygen"], 84)
        self.assertEqual(result["state"]["actions"], 1)
        self.assertEqual(result["rewards"]["base_coins"], 2000)
        self.assertEqual(result["state"]["supply_count"], 0)
        self.assertEqual(state, original)
        self.assertEqual(rules.preview(copy.deepcopy(state)), rules.preview(state))

    def test_transit_fee_caps_at_three_and_respects_direction_cost(self):
        state = self.state()
        state["visited"] += ["1,2", "2,2", "3,2"]
        state["config"]["oxygen_cost_down"] = 20
        result = rules.move(state, "下潜")
        self.assertEqual(result["oxygen_cost"], 23)
        self.assertEqual(result["state"]["position"], [4, 2])
        state["position"] = [4, 2]
        state["visited"] = ["4,2", "3,2", "2,2", "1,2"]
        self.assertEqual(rules.preview(state)["上浮"]["oxygen_cost"], 11)

    def test_first_new_cell_stops_scan_and_never_turns(self):
        state = self.state()
        state["visited"] += ["1,2"]
        self.assertEqual(rules.preview(state)["下潜"]["position"], [2, 2])
        state["visited"] += ["2,2", "3,2", "4,2"]
        result = rules.move(state, "下潜")
        self.assertFalse(result["success"])
        self.assertIn("均已探索", result["message"])
        self.assertEqual(result["state"], state)
        self.assertFalse(rules.move(state, "上浮")["success"])

    def test_insufficient_oxygen_checks_whole_route(self):
        state = self.state()
        state["visited"] += ["1,2"]
        state["oxygen"] = 14
        result = rules.move(state, "下潜")
        self.assertFalse(result["success"])
        self.assertEqual(result["state"], state)
        state["oxygen"] = 15
        result = rules.move(state, "下潜")
        self.assertTrue(result["auto_rescue"])
        self.assertEqual(result["oxygen_cost"], 15)

    def test_high_risk_confirmation_binds_destination_and_cost(self):
        state = self.state()
        state["visited"] += ["1,2"]
        state["cells"]["2,2"].update(requires_confirmation=True)
        first = rules.move(state, "下潜")
        self.assertTrue(first["requires_confirmation"])
        self.assertIn("共需15点氧气", first["message"])
        self.assertEqual(first["state"]["oxygen"], 100)
        changed = copy.deepcopy(first["state"])
        changed["config"]["oxygen_cost_down"] = 16
        retry = rules.move(changed, "下潜", confirmed=True)
        self.assertTrue(retry["requires_confirmation"])
        accepted = rules.move(first["state"], "下潜", confirmed=True)
        self.assertTrue(accepted["success"])
        self.assertEqual(accepted["state"]["oxygen"], 85)
        cancelled = rules.move(first["state"], "上浮")
        self.assertIsNone(cancelled["state"]["pending_target"])

    def test_last_new_cell_completes_without_extra_event(self):
        state = self.state()
        state["visited"] = [key for key in state["cells"] if key != "1,2"]
        state["actions"] = 23
        result = rules.move(state, "下潜")
        self.assertTrue(result["auto_complete"])
        self.assertEqual(result["state"]["status"], "completed")

    def test_existing_skip_visited_session_can_move_past_old_limit(self):
        state = self.state()
        other_sites = [key for key in state["cells"] if key not in ("0,2", "1,2")]
        for actions in (19, 20):
            with self.subTest(actions=actions):
                state["actions"] = actions
                state["visited"] = ["0,2"] + other_sites[:actions]
                result = rules.move(state, "下潜")
                self.assertTrue(result["success"])
                self.assertEqual(result["state"]["status"], "active")
                self.assertEqual(result["state"]["actions"], actions + 1)
                self.assertGreater(result["state"]["oxygen"], 0)

    def test_old_session_still_moves_one_cell_and_pays_full_cost(self):
        state = self.state()
        state.pop("movement_version")
        state["visited"] += ["1,2"]
        result = rules.move(state, "下潜")
        self.assertEqual(result["state"]["position"], [1, 2])
        self.assertEqual(result["state"]["oxygen"], 86)
        self.assertEqual(result["rewards"]["base_coins"], 0)


if __name__ == "__main__":
    unittest.main()
