"""Read-only social previews using the same inventory and EV helpers as settlement."""

from ..electric_fish_rules import electric_fish_parameters
from ..hextech_game_balance import (
    first_effect, effect_params, ev_budget, clamp, budgeted_chance,
    expected_best_value, expected_conditional_reroll_gain,
    expected_electric_success_values,
)


def preview(context, target_id, operation, card, proposed_boost=None):
    mechanics = context.game_mechanics_service
    inventory = context.inventory_repo.get_fish_inventory(target_id)
    population, values, qualities, rarities = [], [], [], []
    for item in inventory:
        template = context.item_template_repo.get_fish_by_id(item.fish_id)
        if template is None:
            return None
        # Old rows require the same pricing fallback used by settlement.
        stored = int(getattr(item, "unit_value", 0) or 0)
        if stored <= 0:
            from ...utils import get_user_coins_chance_by_repo
            chance = get_user_coins_chance_by_repo(
                context.inventory_repo, context.item_template_repo, target_id)
            stored = mechanics._social_fish_unit_value(item, template, chance)
        values.append(float(stored))
        qualities.append(int(item.quality_level))
        rarities.append(getattr(template, "rarity", 0))
        population.append((int(item.quantity), float(stored), getattr(template, "rarity", 0) >= 5))
    if not values:
        return None
    if operation == "steal":
        base = sum(values) / len(values)  # Uniform inventory rows, not units.
        effect = first_effect(card, ("C21", "C22", "C23", "S11", "G11", "P11"))
        params = effect_params(effect)
        effect_id = (effect or {}).get("id")
        gain = 0.0
        if effect_id in ("C21", "G11"):
            gain = expected_best_value(values, 2 if effect_id == "C21" else 3) - base
        elif effect_id == "C22":
            gain = sum(v for v, q in zip(values, qualities) if q == 0) / len(values)
        elif effect_id == "S11":
            indexes = sorted(range(len(values)), key=values.__getitem__)[:max(1, -(-len(values) // 4))]
            gain = expected_conditional_reroll_gain(values, indexes)
        elif effect_id == "P11":
            indexes = [i for i, rarity in enumerate(rarities) if rarity == max(rarities)]
            gain = max(0, sum(values[i] for i in indexes) / len(indexes) - base)
        proc = budgeted_chance(base, gain, ev_budget(card, params), params.get("chance", 0))
        first = 0
        if params.get("first_rate"):
            previous = getattr(context.ai_user, "last_steal_time", None)
            day = mechanics.hextech_service.get_game_day
            if not previous or day(previous) < day():
                first = sum(min(int(v * params["first_rate"]), params["first_cap"])
                            for v in values) / len(values)
        return {"value": base + proc * gain + first, "probability": 1.0, "penalty": 0.0,
                "fish_count": sum(x[0] for x in population)}

    probability, max_rate = electric_fish_parameters(context.global_config)
    multiplier = 1.0
    buff_repo = getattr(mechanics, "buff_repo", None)
    buff = buff_repo.get_active_by_user_and_type(context.ai_user_id, "ELECTRIC_FISH_SUCCESS_BOOST") if buff_repo else None
    if buff or proposed_boost is not None:
        import json
        payload = json.loads(buff.payload or "{}") if buff else proposed_boost
        probability = min(clamp(payload.get("max_rate", 1)), probability + clamp(payload.get("bonus_rate", 0)))
        multiplier = max(1, float(payload.get("fish_count_multiplier", 1)))
    count = sum(x[0] for x in population)
    bands = expected_electric_success_values(population, count, multiplier)
    value = .3 * bands["great"] + .4 * bands["normal"] + .3 * bands["small"]
    conditional_penalty = max(0, context.ai_user.coins) * max_rate / 2
    flow = probability * value + (1 - probability) * conditional_penalty
    effect = first_effect(card, ("C24", "C25", "C26", "S12", "G12", "P12"))
    params = effect_params(effect)
    budget = ev_budget(card, params)
    effect_id = (effect or {}).get("id")
    if effect_id == "C24":
        gain = (1 - probability) * probability * (value + conditional_penalty)
        proc = budgeted_chance(flow, gain, budget, params.get("chance", 0))
        probability += (1 - probability) * proc * probability
    elif effect_id == "C25":
        penalty_flow = (1 - probability) * conditional_penalty
        fraction = min(clamp(params.get("fraction", 0)), budget * flow / penalty_flow if penalty_flow else 0)
        conditional_penalty *= 1 - fraction
    elif effect_id in ("S12", "P12"):
        gain = .3 * max(0, bands["normal"] - bands["small"])
        if effect_id == "P12":
            gain += .4 * max(0, bands["great"] - bands["normal"])
        proc = budgeted_chance(flow, probability * gain, budget, params.get("chance", 0))
        value += proc * gain
    elif effect_id == "C26" and all(k in params for k in ("fraction", "chance", "bonus_cap")):
        # 按三档成功均值估计封顶后的系统赏金。
        fraction = min(params["fraction"], budget * flow / (probability * value)
                       if probability * value else 0)
        value += params["chance"] * sum(
            w * min(int(bands[grade] * fraction), params["bonus_cap"])
            for grade, w in (("small", .3), ("normal", .4), ("great", .3)))
    # G12 remains a conservative lower bound until its capped bonus
    # distributions can be priced exactly; never promise their full EV budget.
    return {"value": value, "probability": probability,
            "penalty": (1 - probability) * conditional_penalty,
            "fish_count": count}
