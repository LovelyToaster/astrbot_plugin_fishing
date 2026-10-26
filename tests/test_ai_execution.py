"""Stateful regressions for same-tick decisions and durable consumption limits."""

import copy
import importlib
import random
import sqlite3
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace as NS
from unittest.mock import Mock

from tests.test_ai_strategy import GachaContextStub, StatsStub
try:
    import requests
except ImportError:
    sys.modules["requests"] = types.ModuleType("requests")
from core.services.ai.ai_context import AIContext
from core.services.ai.actions import build_actions
from core.services.ai.actions.steal_fish import StealFishAction
from core.services.ai.actions.electric_fish import ElectricFishAction
from core.services.ai.actions.paid_gacha import PaidGachaAction
from core.services.ai.actions.refine import RefineAction
from core.services.ai.actions.repair_rod import RepairRodAction
from core.services.ai.actions.sell_equipment import SellEquipmentAction
from core.services.ai.actions.sell_fish import SellFishAction
from core.services.ai.actions.social_actions import SocialActions
from core.services.ai.actions.select_hextech import SelectHextechAction
from core.services.ai.actions.use_items import UseItemsAction
from core.services.ai.equipment_strategy import EquipmentStrategy
from core.services.ai.gacha_strategy import GachaStrategy
from core.services.ai.hextech_strategy import HextechStrategy
from core.services.ai.social_value import preview
from core.services.ai.target_strategy import SocialTargetScorer
from core.services.fishing_service import FishingService
from core.repositories.sqlite_ai_budget_repo import SqliteAIBudgetRepository
from core.services.hextech_service import HextechService
from core.repositories.sqlite_hextech_repo import SqliteHextechRepository
from core.utils import get_now


def gear(instance_id, power, **kwargs):
    return dict(instance_id=instance_id, rod_id=instance_id, name=str(instance_id), rarity=2,
                is_equipped=False, is_locked=False, refine_level=1,
                bonus_fish_quality_modifier=power, bonus_fish_quantity_modifier=1,
                bonus_rare_fish_chance=0, current_durability=None, **kwargs)


def context():
    events = []
    user = NS(user_id="AI", coins=2000000, fishing_zone_id=1, current_bait_id=None,
              fish_pond_capacity=100, last_steal_time=None, last_electric_fish_time=None)
    rods = [gear(1, 1)]
    rods[0]["is_equipped"] = True
    pool = NS(gacha_pool_id=1, name="free", cost_coins=0, cost_premium_currency=0,
              items=[NS(item_type="rod", item_id=2, quantity=1, weight=1)])
    paid = NS(gacha_pool_id=2, name="paid", cost_coins=10000, cost_premium_currency=0,
              items=[NS(item_type="rod", item_id=2, quantity=1, weight=1)])
    templates = NS(get_rod_by_id=lambda x: NS(rarity=2, bonus_fish_quality_modifier=3,
                                            bonus_fish_quantity_modifier=1, bonus_rare_fish_chance=0),
                   get_all_items=lambda: [], get_all_fish=lambda: [], get_by_id=lambda x: None)
    zone = NS(id=1, fishing_cost=10, is_active=True, available_from=None,
              available_until=None, requires_pass=False)
    inv_repo = NS(get_user_item_inventory=lambda uid: {}, get_user_bait_inventory=lambda uid: {},
                  get_fish_inventory=lambda uid: [], get_zone_by_id=lambda zid: zone,
                  get_all_zones=lambda: [zone])
    def equip(uid, iid, kind):
        events.append("equip")
        for rod in rods:
            rod["is_equipped"] = rod["instance_id"] == iid
        return {"success": True}
    inv = NS(get_user_rod_inventory=lambda uid: {"rods": rods},
             get_user_accessory_inventory=lambda uid: {"accessories": []},
             get_user_bait_inventory=lambda uid: {"baits": []},
             get_user_fish_pond_capacity=lambda uid: {"success": True, "current_fish_count": 0, "fish_pond_capacity": 100},
             equip_item=equip)
    def draw(uid, pid, n, **kwargs):
        events.append("draw")
        rods.append(gear(2, 3))
        return {"success": True, "results": [{"type": "rod", "quantity": 1}]}
    gacha = NS(pity_threshold=0, gacha_repo=NS(get_user_pity=lambda *a: None),
               get_daily_free_pools=lambda: [pool], get_all_pools=lambda: {"pools": [paid]},
               perform_draw=draw)
    state = NS(last_free_gacha_date=None, last_paid_gacha_ts=0, last_sell_fish_ts=0,
               last_steal_failure_ts=0, last_electric_failure_ts=0)
    state.set = lambda key, value: setattr(state, key, value)
    ctx = AIContext(ai_user_id="AI", ai_nickname="AI", ai_user=user,
                    user_repo=NS(get_by_id=lambda uid: user), inventory_repo=inv_repo,
                    item_template_repo=templates, statistics_repo=StatsStub(),
                    user_service=None, fishing_service=NS(log_repo=None),
                    game_mechanics_service=NS(calculate_sell_price=lambda *a: 100),
                    inventory_service=inv, gacha_service=gacha, state=state,
                    snapshot=NS(create=lambda **kwargs: 1, complete=lambda *a, **kw: None),
                    broadcast=Mock(), feature_extractor=NS(batch_extract=lambda **kw: []),
                    ai_config={"hextech_enabled": False}, global_config={})
    return ctx, events, rods, pool, paid


class AIExecutionTests(unittest.TestCase):
    def test_negative_value_direct_upgrade_cannot_bypass_gate(self):
        ctx, events, _, _, _ = context()
        ctx.gacha_strategy.score_pool = lambda p: {"direct_upgrade": True, "net_value": -100, "score": -100}
        ctx.reserve_spending = Mock(side_effect=AssertionError("negative draw"))
        PaidGachaAction(3600, .05, True, 5)._execute(ctx)
        self.assertEqual(events, [])

    def test_exhausted_persistent_budget_prevents_positive_draw(self):
        ctx, events, _, _, _ = context()
        ctx.gacha_strategy.score_pool = lambda p: {"direct_upgrade": True, "net_value": 1000, "score": 1000}
        ctx.reserve_spending = Mock(return_value=None)
        PaidGachaAction(3600, .05, True, 5)._execute(ctx)
        ctx.reserve_spending.assert_called_once()
        self.assertEqual(events, [])

    def test_free_upgrade_is_equipped_in_same_tick_and_cancels_paid_need(self):
        ctx, events, rods, _, _ = context()
        ctx.reserve_spending = Mock(side_effect=AssertionError("unnecessary paid draw"))
        for action in build_actions({"refine_enabled": False, "repair_enabled": False,
                                     "item_strategy_enabled": False, "hextech_enabled": False}):
            action._execute(ctx)
        self.assertEqual(events, ["draw", "equip"])
        self.assertTrue(rods[-1]["is_equipped"])

    def test_draw_exception_does_not_prevent_equipping_existing_upgrade(self):
        ctx, events, rods, _, _ = context()
        rods.append(gear(3, 4))
        ctx.gacha_service.perform_draw = Mock(side_effect=RuntimeError("unavailable"))
        for action in build_actions({"refine_enabled": False, "repair_enabled": False,
                                     "item_strategy_enabled": False}):
            action.run(ctx)
        self.assertTrue(rods[-1]["is_equipped"])
        self.assertIn("equip", events)

    def test_disabled_gacha_still_equips_existing_upgrade(self):
        ctx, events, rods, _, _ = context()
        rods.append(gear(3, 4))
        for action in build_actions({"gacha_enabled": False, "refine_enabled": False,
                                     "repair_enabled": False, "item_strategy_enabled": False}):
            action._execute(ctx)
        self.assertEqual(events, ["equip"])

    def test_effective_attributes_not_star_rarity_determine_upgrade(self):
        ctx, _, _, _, _ = context()
        weak = NS(rarity=8, bonus_fish_quality_modifier=.1,
                  bonus_fish_quantity_modifier=1, bonus_rare_fish_chance=0)
        self.assertFalse(EquipmentStrategy(ctx).improves(weak, "rod"))

    def test_free_pool_and_disabled_pity_have_no_fake_pity_bonus(self):
        ctx, _, _, free, paid = context()
        ctx.gacha_service.pity_threshold = 0
        for pool in (free, paid):
            info = ctx.gacha_strategy.score_pool(pool)
            self.assertIsNone(info["draws_to_pity"])
            self.assertEqual(info["pity_bonus"], 0)
        ctx.gacha_service.pity_threshold = 80
        self.assertIsNone(ctx.gacha_strategy.score_pool(free)["draws_to_pity"])

    def test_forced_pity_uses_conditional_weighted_reward_not_best_outcome(self):
        ctx = GachaContextStub()
        ctx.gacha_service.gacha_repo.get_user_pity = lambda *a: NS(current_pity=79)
        ctx.item_template_repo.get_by_id = lambda iid: NS(rarity=5, cost=1000 if iid == 1 else 2000)
        items = [NS(item_type="item", item_id=i, quantity=1, weight=w) for i, w in ((1, 1), (2, 3))]
        # Known costs and missing inventory. IDs outside desired inventory return zero.
        strategy = GachaStrategy(ctx)
        strategy.item_value = lambda item: 1000 if item.item_id == 1 else 2000
        pool = NS(gacha_pool_id=1, cost_coins=100, items=items)
        self.assertEqual(strategy.score_pool(pool)["expected_value"], 1750)

    def test_stale_refresh_is_reported_and_cannot_reserve_money(self):
        ctx, *_ = context()
        ctx.user_repo.get_by_id = Mock(side_effect=RuntimeError("db"))
        ctx.refresh_ai_user()
        self.assertFalse(ctx.refresh_ok)
        self.assertIsNone(ctx.reserve_spending("paid_gacha", 1))

    def test_utility_phases_do_not_starve_or_repeat_each_other(self):
        ctx, *_ = context()
        phases = []
        ctx.item_strategy.use_one_utility_item = lambda phase: phases.append(phase) or {"success": True}
        for phase in ("funding", "buff", "instant", "defense", "defense"):
            UseItemsAction(phase)._execute(ctx)
        self.assertEqual(phases, ["funding", "buff", "instant", "defense"])

    def test_refinement_uses_new_material_then_final_equipment_stage(self):
        ctx, events, rods, _, _ = context()
        material = gear(2, 1)
        material["rod_id"] = 1
        rods.append(material)
        ctx.inventory_service._get_refine_config_by_rarity = lambda rarity, costs: (costs, {})
        ctx.reserve_spending = lambda *a: 1
        ctx.budget_repo = NS(complete=lambda rid: None)
        def refine(uid, iid, kind):
            events.append("refine")
            rods[0]["refine_level"] = 2
            rods[0]["bonus_fish_quality_modifier"] = 5
            rods.pop()
            ctx.ai_user.coins -= 10000
            return {"success": True}
        ctx.inventory_service.refine = refine
        RefineAction(200000)._execute(ctx)
        self.assertEqual(events, ["refine"])
        self.assertEqual(len(rods), 1)
        # No implicit equip call from the refinement action itself.

    def test_repair_ignores_worn_obsolete_rod(self):
        ctx, _, rods, _, _ = context()
        rods[0].update(current_durability=1, max_durability=100)
        rods.append(gear(2, 5))  # Better unlimited rod was obtained this tick.
        ctx.inventory_service.repair_rod = Mock(side_effect=AssertionError("obsolete repair"))
        RepairRodAction()._execute(ctx)
        ctx.inventory_service.repair_rod.assert_not_called()

    def test_equipment_sale_keeps_production_backup_and_refinement_material(self):
        ctx, _, rods, _, _ = context()
        rods.extend([gear(2, 4), gear(3, 3), gear(4, .1)])
        rods[1]["is_equipped"] = True
        rods[0]["is_equipped"] = False
        rods[2]["rod_id"] = 2
        sold = []
        ctx.inventory_service.sell_rod = lambda uid, iid: sold.append(iid) or {"success": True}
        SellEquipmentAction()._execute(ctx)
        self.assertEqual(set(sold), {1, 4})

    def test_emergency_sale_only_once_and_second_normal_check_obeys_interval(self):
        ctx, _, _, _, _ = context()
        ctx.inventory_service.get_user_fish_pond_capacity = lambda uid: {
            "success": True, "current_fish_count": 99, "fish_pond_capacity": 100}
        ctx.inventory_service.sell_all_fish = Mock(return_value={"success": True, "sold_value": 1000})
        action = SellFishAction(1800, .5)
        action._execute(ctx)
        action._execute(ctx)
        ctx.inventory_service.sell_all_fish.assert_called_once()

    def test_second_social_action_sees_first_failure_balance_change(self):
        ctx, *_ = context()
        seen = []
        ctx.target_strategy = NS(score=lambda op, minimum: [NS(expected_net_value=-100 if op == "electric_fish" else 1, decision_value=2 if op == "electric_fish" else 1)])
        from unittest.mock import patch
        def electric(action, current):
            current.ai_user.coins = 100
            seen.append("electric")
        def steal(action, current):
            seen.append(current.ai_user.coins)
        with patch("core.services.ai.actions.social_actions.ElectricFishAction._execute", electric), \
                patch("core.services.ai.actions.social_actions.StealFishAction._execute", steal):
            SocialActions()._execute(ctx)
        self.assertEqual(seen, ["electric", 100])

    def test_cooldown_reset_continues_to_same_tick_steal(self):
        ctx, _, _, _, _ = context()
        ctx.ai_user.last_steal_time = get_now()
        target = NS(target_id="victim", expected_net_value=10000, features={},
                    success_probability=1, as_features=lambda: {})
        ctx.target_strategy = NS(score=lambda *a, **kw: [target], choose=lambda scores: scores[0])
        ctx.item_strategy.use_steal_reset = lambda *a: setattr(ctx.ai_user, "last_steal_time", None) or {"success": True}
        ctx.item_strategy.prepare_social_target = lambda *a: {"ready": True}
        ctx.game_mechanics_service.steal_fish = Mock(return_value={"success": True, "victim_notification": {"value": 42}})
        ctx.get_candidates = lambda **kw: [("victim", {})]
        StealFishAction(1)._execute(ctx)
        ctx.game_mechanics_service.steal_fish.assert_called_once()
        self.assertIn("victim", ctx.social_targets_used)


class AIBudgetTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = self.tmp.name + "/budget.db"
        with sqlite3.connect(self.path) as con:
            importlib.import_module("core.database.migrations.068_add_ai_action_budget").up(con.cursor())
        con.close()
        self.repo = SqliteAIBudgetRepository(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_restart_failed_calls_and_refinement_share_rolling_limit(self):
        self.assertIsNotNone(self.repo.reserve("ai", "paid_gacha", 60, 100, now=100000))
        restarted = SqliteAIBudgetRepository(self.path)
        self.assertIsNone(restarted.reserve("ai", "refine", 50, 1000, now=100001))
        self.assertEqual(restarted.remaining("ai", 1000, now=100001), 40)
        self.assertIsNotNone(restarted.reserve("ai", "refine", 40, 100, now=100002))
        self.assertIsNotNone(restarted.reserve("ai", "paid_gacha", 100, 100, now=200000))

    def test_concurrent_reservations_cannot_overspend(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.repo.reserve("ai", "draw", 30, 100), range(4)))
        self.assertEqual(sum(x is not None for x in results), 3)

class AISocialValueTests(unittest.TestCase):
    def make_context(self, rows):
        ctx, *_ = context()
        ctx.inventory_repo.get_fish_inventory = lambda uid: rows
        ctx.item_template_repo.get_fish_by_id = lambda iid: NS(rarity=6 if iid == 6 else 2)
        ctx.game_mechanics_service.buff_repo = None
        ctx.global_config = {"electric_fish": {"base_success_rate": .7, "failure_penalty_max_rate": .05}}
        return ctx

    def test_electric_requires_positive_weighted_decision_value(self):
        from unittest.mock import patch
        ctx = self.make_context([NS(fish_id=1, quantity=151, unit_value=1000, quality_level=0)])
        ctx.ai_user.coins = 10000000
        ctx.get_candidates = lambda: [("v", {"target_fish_count": 151})]
        ctx.budget_repo = NS(social_window=lambda *a: (0, None), electric_losses=lambda *a: 0)
        for penalty, eligible in ((701, False), (700, False), (690, True)):
            with self.subTest(penalty=penalty), patch(
                    "core.services.ai.target_strategy.preview", return_value={
                        "value": 100, "probability": .7, "penalty": penalty,
                        "fish_count": 151, "tail_loss": 0}):
                scores = SocialTargetScorer(ctx).score("electric_fish", 100)
                self.assertEqual(bool(scores), eligible)

    def test_electric_accepts_moderate_catch_without_hiding_real_expected_loss(self):
        ctx = self.make_context([NS(fish_id=1, quantity=151, unit_value=5593, quality_level=0)])
        ctx.ai_user.coins = 47818750
        ctx.get_candidates = lambda: [("v", {"target_fish_count": 151})]
        scores = SocialTargetScorer(ctx).score("electric_fish", 100)
        self.assertEqual(len(scores), 1)
        self.assertAlmostEqual(scores[0].expected_value, 88089.75)
        self.assertAlmostEqual(scores[0].expected_net_value, -296977.8)
        self.assertAlmostEqual(scores[0].decision_value, 25798.7625)
        features = scores[0].as_features()
        self.assertLess(features["expected_net_value"], 0)
        self.assertGreater(features["decision_value"], 0)
        ctx.global_config["electric_fish"]["base_success_rate"] = 0
        self.assertEqual(SocialTargetScorer(ctx).score("electric_fish", 100), [])
        ctx.global_config["electric_fish"]["base_success_rate"] = .7
        ctx.inventory_repo.get_fish_inventory = lambda uid: [NS(fish_id=1, quantity=151, unit_value=1000, quality_level=0)]
        self.assertEqual(SocialTargetScorer(ctx).score("electric_fish", 100), [])

    def test_steal_is_uniform_over_rows_not_quantity(self):
        rows = [NS(fish_id=1, quantity=1000, unit_value=1, quality_level=0),
                NS(fish_id=6, quantity=1, unit_value=10001, quality_level=0)]
        self.assertEqual(preview(self.make_context(rows), "v", "steal", {})["value"], 5001)

    def test_success_rate_changes_recompute_decision_in_same_context(self):
        ctx = self.make_context([NS(fish_id=1, quantity=200, unit_value=10000, quality_level=0)])
        ctx.ai_user.coins = 10000000
        ctx.get_candidates = lambda: [("v", {"target_fish_count": 200})]
        scorer = SocialTargetScorer(ctx)
        settings = ctx.global_config["electric_fish"]
        for rate, eligible in ((0, False), (.3, True), (.7, True), (1, True), (.3, True)):
            with self.subTest(rate=rate):
                settings["base_success_rate"] = rate
                estimate = preview(ctx, "v", "electric_fish", {})
                self.assertEqual(estimate["probability"], rate)
                self.assertAlmostEqual(estimate["penalty"], (1-rate) * 250000)
                self.assertEqual(bool(scorer.score("electric_fish", 100)), eligible)

    def test_penalty_config_changes_recompute_decision_in_same_context(self):
        ctx = self.make_context([NS(fish_id=1, quantity=200, unit_value=10000, quality_level=0)])
        ctx.ai_user.coins = 10000000
        ctx.get_candidates = lambda: [("v", {"target_fish_count": 200})]
        scorer = SocialTargetScorer(ctx)
        for rate, eligible in ((.05, True), (.5, True), (2, False), (0, True)):
            with self.subTest(max_rate=rate):
                ctx.global_config["electric_fish"]["failure_penalty_max_rate"] = rate
                estimate = preview(ctx, "v", "electric_fish", {})
                self.assertAlmostEqual(estimate["penalty"], .3 * 10000000 * rate / 2)
                self.assertEqual(bool(scorer.score("electric_fish", 100)), eligible)

    def test_electric_small_pond_fixed_count_and_one_high_fish(self):
        rows = [NS(fish_id=6, quantity=200, unit_value=10000, quality_level=0)]
        value = preview(self.make_context(rows), "v", "electric_fish", {})
        self.assertEqual(value["value"], 10000)
        self.assertEqual(value["probability"], .7)
        self.assertAlmostEqual(value["penalty"], .3 * 2000000 * .025)

    def test_card_retry_and_penalty_relief_improve_actual_ev(self):
        rows = [NS(fish_id=1, quantity=200, unit_value=10000, quality_level=0)]
        ctx = self.make_context(rows)
        base = preview(ctx, "v", "electric_fish", {})
        card = {"balance_version": 4, "tier": "silver", "effects": [{"id": "C24", "params": {"chance": 1}}]}
        retry = preview(ctx, "v", "electric_fish", card)
        self.assertGreater(retry["probability"], base["probability"])
        card["effects"][0] = {"id": "C25", "params": {"fraction": .5}}
        reduced = preview(ctx, "v", "electric_fish", card)
        self.assertLess(reduced["penalty"], base["penalty"])

    def test_guaranteed_electric_catch_has_no_fine_risk(self):
        ctx = self.make_context([NS(fish_id=1, quantity=200, unit_value=10000, quality_level=0)])
        ctx.global_config["electric_fish"].update(base_success_rate=1, failure_penalty_max_rate=.5)
        ctx.get_candidates = lambda: [("v", {"target_fish_count": 200})]
        ctx.budget_repo = NS(social_window=lambda *a: (0, None), electric_losses=Mock(return_value=1000000))
        estimate = preview(ctx, "v", "electric_fish", {})
        self.assertEqual(estimate["penalty"], 0)
        self.assertEqual(len(SocialTargetScorer(ctx).score("electric_fish", 100)), 1)
        ctx.budget_repo.electric_losses.assert_not_called()

    def test_boost_to_guaranteed_success_removes_fine_risk(self):
        ctx = self.make_context([NS(fish_id=1, quantity=200, unit_value=10000, quality_level=0)])
        ctx.global_config["electric_fish"]["base_success_rate"] = .8
        boosted = preview(ctx, "v", "electric_fish", {},
                          {"bonus_rate": .2, "max_rate": 1, "fish_count_multiplier": 1.1})
        self.assertEqual(boosted["probability"], 1)

    def test_diagnostics_distinguish_inventory_and_unprofitable_targets(self):
        ctx = self.make_context([NS(fish_id=1, quantity=151, unit_value=1000, quality_level=0)])
        ctx.ai_user.coins = 47825767
        ctx.get_candidates = lambda: [("small", {"target_fish_count": 51}),
                                      ("v", {"target_fish_count": 151})]
        scorer = SocialTargetScorer(ctx)
        self.assertEqual(scorer.score("electric_fish", 100), [])
        self.assertEqual(scorer.last_diagnostics["candidate_count"], 2)
        self.assertEqual(scorer.last_diagnostics["rejections"],
                         {"insufficient_fish": 1, "non_positive_decision_value": 1})
        self.assertLess(scorer.last_diagnostics["best_rejected_value"]["expected_net_value"], 0)
        ctx.get_candidates = lambda: []
        scorer.score("electric_fish", 100)
        self.assertEqual(scorer.last_diagnostics, {"candidate_count": 0, "rejections": {}})

    def test_electric_skip_snapshot_keeps_actual_candidate_counts(self):
        ctx = self.make_context([NS(fish_id=1, quantity=151, unit_value=1000, quality_level=0)])
        ctx.ai_user.coins = 47825767
        ctx.get_candidates = lambda: [("small", {"target_fish_count": 51}),
                                      ("v", {"target_fish_count": 151})]
        ctx.snapshot.create = Mock(return_value=1)
        ElectricFishAction(100)._execute(ctx)
        features = ctx.snapshot.create.call_args.kwargs["features"]
        self.assertEqual(features["candidate_count"], 2)
        self.assertEqual(features["eligible_count"], 0)
        self.assertEqual(features["rejections"]["non_positive_decision_value"], 1)

    def test_electric_does_not_add_daily_fine_gate(self):
        ctx = self.make_context([NS(fish_id=1, quantity=200, unit_value=10000, quality_level=0)])
        ctx.ai_user.coins = 10000000
        ctx.get_candidates = lambda: [("v", {"target_fish_count": 200})]
        ctx.budget_repo = NS(social_window=lambda *a: (0, None), electric_losses=lambda *a: 1000000)
        scorer = SocialTargetScorer(ctx)
        self.assertEqual(len(scorer.score("electric_fish", 100)), 1)
        self.assertEqual(scorer.last_diagnostics["rejections"], {})

    def test_combined_target_limit_and_same_tick_limit_are_enforced(self):
        ctx = self.make_context([NS(fish_id=1, quantity=200, unit_value=10000, quality_level=0)])
        ctx.get_candidates = lambda: [("v", {"target_fish_count": 200, "target_fish_value": 2000000})]
        ctx.budget_repo = NS(social_window=lambda *a: (3, None), electric_losses=lambda *a: 0)
        self.assertEqual(SocialTargetScorer(ctx).score("steal", 1), [])
        ctx.budget_repo.social_window = lambda *a: (0, None)
        ctx.social_targets_used.add("v")
        self.assertEqual(SocialTargetScorer(ctx).score("steal", 1), [])


class AIHextechTests(unittest.TestCase):
    def test_selection_broadcast_shows_complete_committed_card_and_gifts_once(self):
        from unittest.mock import patch
        ctx, *_ = context()
        ctx.ai_config["hextech_enabled"] = True
        card = {"balance_version": 4, "tier": "gold", "effects": [
            {"id": "C01", "params": {"cost_discount": .2}},
            {"id": "C05", "params": {"price_1_5": .12, "price_6_8": .03}},
        ], "gifts": [{"balance_version": 4, "tier": "silver", "effects": [
            {"id": "C23", "params": {"cooldown_reduction": .01}},
        ]}]}
        state = {"offers": [{}, card, {}], "selected_index": None}
        service = HextechService(repository=None)
        service.ensure_daily_state = lambda actor: (state, False)
        def choose(actor, number):
            state["selected_index"] = number - 1
            return state, "selected"
        service.choose = choose
        ctx.hextech_service = service
        with patch("core.services.ai.actions.select_hextech.HextechStrategy.choose",
                   return_value=(1, [{"score": 0}] * 3)):
            SelectHextechAction()._execute(ctx)
            SelectHextechAction()._execute(ctx)
        ctx.broadcast.send.assert_called_once()
        message = ctx.broadcast.send.call_args.args[0]
        self.assertIn("AI 今日海克斯已选择第 2 张", message)
        self.assertIn(service.render_card(card, "AI", number=2, reveal_gifts=True), message)
        self.assertIn("【黄金卡】", message)
        self.assertIn("赠卡1【白银卡】", message)
        self.assertIn("20", message)

    def test_gacha_preview_is_pure_and_matches_execution_guards(self):
        from tests.test_hextech_expansion_gacha import make_pool, make_service, FakeHextechService
        from core.domain.models import GachaPoolItem
        cases = {
            "C27": {"chance": 1}, "P13": {"chance": 1},
            "C28": {"chance": .5, "fraction": .2},
            "S13": {"fraction": .05, "bonus_cap": 500},
            "S14": {"chance": .5, "bonus_cap": .05},
            "G13": {"weight_multiplier": 1.15},
        }
        for effect, params in cases.items():
            with self.subTest(effect=effect):
                pool = make_pool([
                    GachaPoolItem(1, 3, "coins", 0, 1, 100),
                    GachaPoolItem(2, 3, "item", 7, 1, 1),
                    GachaPoolItem(3, 3, "bait", 5, 1, 1),
                ])
                service, repo, users, inventory, log = make_service(
                    pool, FakeHextechService(effect, params), threshold=80)
                before_rng = random.getstate()
                prediction = service.preview_ai_draw("player", pool, True)
                self.assertEqual(random.getstate(), before_rng)
                self.assertEqual(users.updates, 0)
                self.assertEqual(repo.pity_writes, [])
                self.assertEqual(log.records, [])
                result = service.perform_draw("player", 3, 1)
                self.assertTrue(result["success"])
                self.assertAlmostEqual(prediction[1], result["hextech_effect"]["chance"])
                self.assertAlmostEqual(prediction[2], result["hextech_effect"]["weight_multiplier"])
                if effect == "S13":
                    self.assertEqual(prediction[3], result["hextech_refund_coins"])

    def test_visible_scoring_cannot_peek_at_hidden_gifts(self):
        ctx, *_ = context()
        ctx.ai_config["gacha_enabled"] = False
        ctx.fishing_service = FishingService.__new__(FishingService)
        ctx.target_strategy = NS(score=lambda *a, **kw: [])
        card = {"balance_version": 4, "tier": "silver", "effects": [{"id": "C01", "params": {"cost_discount": .2}}]}
        hidden = {**copy.deepcopy(card), "gifts": [{"effects": [{"id": "C01", "params": {"cost_discount": 1}}]}]}
        self.assertEqual(HextechStrategy(ctx).score(card), HextechStrategy(ctx).score(hidden))

    def test_only_explicitly_enabled_ai_can_create_choices_and_restart_keeps_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = tmp + "/hex.db"
            with sqlite3.connect(path) as con:
                importlib.import_module("core.database.migrations.062_add_hextech_daily").up(con.cursor())
            con.close()
            repo = SqliteHextechRepository(path)
            users = NS(get_by_id=lambda uid: NS(is_ai=True))
            service = HextechService(repo, user_repo=users, ai_actor_id="enabled")
            self.assertEqual(service.ensure_daily_state("disabled"), (None, False))
            service.ensure_daily_state("enabled")
            service.choose("enabled", 2)
            restarted = HextechService(repo, user_repo=users, ai_actor_id="enabled")
            self.assertEqual(restarted.ensure_daily_state("enabled")[0]["selected_index"], 1)
            self.assertEqual(restarted.reroll("enabled")[1], "selected")
            repo._get_connection().close()


if __name__ == "__main__":
    unittest.main()
