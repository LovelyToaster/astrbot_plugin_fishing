"""Conservative, visible-only card valuation; never reads hidden gifts."""

class HextechStrategy:
    def __init__(self, context):
        self.ctx = context

    def score(self, card):
        """Only price effects with defensible inputs; unknown effects contribute zero.

        The first version deliberately does not reroll: replacing a whole offer
        set requires a validated distribution, not peeking at future offers.
        """
        service = self.ctx.fishing_service
        zone = self.ctx.inventory_repo.get_zone_by_id(self.ctx.ai_user.fishing_zone_id)
        cost = max(0, int(getattr(zone, "fishing_cost", 0)))
        cooldown = max(60, self.ctx.item_strategy._fishing_cooldown())
        casts = min(86400 // cooldown, max(0, int(self.ctx.ai_user.coins)) // max(1, cost))
        # Use visible effects only, never effective_card(card), which reveals gifts.
        effects = [x for x in card.get("effects", []) if isinstance(x, dict)]
        paid, _ = service._hextech_payment(
            cost, effects, card.get("tier", "silver"), card.get("balance_version", 1))
        savings = casts * (cost - paid)
        gross = max(0, self.ctx.item_strategy._recent_fishing_gross_value())
        # General price bonuses are usable regardless of the randomly caught star.
        general = {"C05", "C17", "C19", "C20", "S06", "S08", "S09", "S10", "G07", "G09", "P01"}
        price = sum(min(float((x.get("params") or {}).get("price_1_5", 0)),
                        float((x.get("params") or {}).get("price_6_8", 0)))
                    for x in effects if x.get("id") in general)
        cap = {"silver": .06, "gold": .10, "prismatic": .15}.get(card.get("tier"), .06)
        if card.get("balance_version", 1) >= 4:
            cap *= .9
        hit = .7
        price = min(cap, max(0, price))
        premium = 0.0
        if card.get("balance_version", 1) >= 6:
            from ..hextech_v6 import price_after_cap
            from math import prod
            params = [x.get("params") or {} for x in effects]
            retry = 1 - prod(1 - p.get("empty_retry_chance", 0) for p in params)
            hit += .3 * retry * .7
            tier = card.get("tier", "silver")
            # 独立暴击按触发和未触发两个分支分别截顶。
            branches = [(1., price)]
            for p in params:
                if "lucky_chance" in p:
                    chance = p["lucky_chance"]
                    bonus = min(p["lucky_price_1_5"], p["lucky_price_6_8"])
                    branches = [(w*q, min(cap, value+b)) for w, value in branches
                                for q, b in ((chance, bonus), (1-chance, 0))]
                if paid and "premium_base" in p:
                    premium = casts * min(1., p["premium_base"] * cooldown / 120)
            price = sum(w * price_after_cap(value, tier, 6) for w, value in branches)
        price_value = casts * gross * (hit * price + (hit - .7))
        # Social EV is evaluated by the same rule calculator used at execution.
        social = 0.0
        visible = {**card, "effects": effects}
        for operation, minimum in (("steal", 1), ("electric_fish", 100)):
            base = self.ctx.target_strategy.score(operation, minimum, card={})
            boosted = self.ctx.target_strategy.score(operation, minimum, card=visible)
            before = max((getattr(x, "decision_value", x.expected_net_value) for x in base), default=0)
            after = max((getattr(x, "decision_value", x.expected_net_value) for x in boosted), default=0)
            # One validated opportunity is a lower-bound forecast, not infinite attacks.
            social += max(0, after - before)
        # One free draw and at most one already-affordable development draw.
        # A card can improve the chosen draw, never create additional draw budget.
        gacha_gain = 0.0
        if self.ctx.ai_config.get("gacha_enabled", True):
            service_gacha = self.ctx.gacha_service
            free = service_gacha.get_daily_free_pools()
            from ...utils import get_today
            if self.ctx.state.last_free_gacha_date != get_today() and free:
                base = max(self.ctx.gacha_strategy.score_pool(p, card={})["expected_value"] for p in free)
                after = max(self.ctx.gacha_strategy.score_pool(p, card=visible)["expected_value"] for p in free)
                gacha_gain += max(0, after - base)
            available = max(0, int(self.ctx.ai_user.coins) - self.ctx.item_strategy.coin_reserve())
            allowance = self.ctx.budget_repo.remaining(self.ctx.ai_user_id, int(available * .05)) if self.ctx.budget_repo else 0
            for pool in service_gacha.get_all_pools().get("pools", []):
                if not (0 < pool.cost_coins <= allowance) or pool.cost_premium_currency:
                    continue
                base = self.ctx.gacha_strategy.score_pool(pool, card={})
                if base["net_value"] <= 0 or not base.get("direct_upgrade"):
                    continue
                after = self.ctx.gacha_strategy.score_pool(pool, card=visible)
                gacha_gain += max(0, after["expected_value"] - base["expected_value"])
                break
        known = general | {"C01", "C02", "P01", "P10", "C21", "C22", "C23", "S11", "G11", "P11",
                           "C24", "C25", "C26", "S12", "G12", "P12"}
        known |= {"C27", "C28", "S13", "S14", "G13", "P13"}
        return {"score": savings + price_value + social + gacha_gain,
                "premium_floor": premium, "cost_savings": savings, "price_gain": price_value,
                "social_gain": social, "gacha_gain": gacha_gain, "forecast_casts": casts,
                "unpriced_effects": [x.get("id") for x in effects if x.get("id") not in known]}

    def choose(self, offers):
        scores = [self.score(card) for card in offers]
        return max(range(len(scores)), key=lambda i: (
            scores[i]["score"], scores[i].get("premium_floor", 0))), scores
