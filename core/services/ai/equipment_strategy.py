"""Shared equipment valuation for drawing, refining, equipping and selling."""

from ...utils import calculate_after_refine


class EquipmentStrategy:
    def __init__(self, context):
        self.ctx = context

    @staticmethod
    def score(item):
        # Preserve the existing effective-attribute baseline across every action.
        # A missing multiplier is neutral, not an apparent improvement.
        return sum(float(item.get(key, default) or 0) for key, default in (
            ("bonus_fish_quality_modifier", 1.0),
            ("bonus_fish_quantity_modifier", 1.0),
            ("bonus_rare_fish_chance", 0.0),
            ("bonus_coin_modifier", 0.0),
            ("bonus_species_reroll_chance", 0.0),
        ))

    def inventory(self, kind):
        if kind == "rod":
            return self.ctx.inventory_service.get_user_rod_inventory(
                self.ctx.ai_user_id).get("rods", [])
        return self.ctx.inventory_service.get_user_accessory_inventory(
            self.ctx.ai_user_id).get("accessories", [])

    def template_entry(self, template, kind, level=1):
        keys = ["bonus_fish_quality_modifier", "bonus_fish_quantity_modifier",
                "bonus_rare_fish_chance"]
        if kind == "accessory":
            keys.append("bonus_coin_modifier")
        result = {key: calculate_after_refine(
            getattr(template, key, 0), refine_level=level,
            rarity=getattr(template, "rarity", 1)) for key in keys}
        result["bonus_species_reroll_chance"] = getattr(template, "bonus_species_reroll_chance", 0.0)
        return result

    def improves(self, template, kind):
        if template is None:
            return False
        best = max((self.score(x) for x in self.inventory(kind)), default=0.0)
        return self.score(self.template_entry(template, kind)) > best + 1e-9

    def best(self, kind, usable=False):
        entries = self.inventory(kind)
        if usable and kind == "rod":
            entries = [x for x in entries if x.get("current_durability") is None
                       or x["current_durability"] > 0]
        return max(entries, key=lambda x: (self.score(x), bool(x.get("is_equipped"))),
                   default=None)

    def retained(self, kind):
        entries = self.inventory(kind)
        ranked = sorted(entries, key=self.score, reverse=True)
        keep = {x["instance_id"] for x in entries if x.get("is_equipped") or x.get("is_locked")}
        # One production item and one backup/material; no unbounded hoarding.
        keep.update(x["instance_id"] for x in ranked[:2])
        best = ranked[0] if ranked else None
        if best and best.get("refine_level", 1) < 10:
            key = "rod_id" if kind == "rod" else "accessory_id"
            materials = [x for x in ranked if x.get(key) == best.get(key)]
            keep.update(x["instance_id"] for x in materials[:2])
        return keep

    def maintenance_costs(self):
        """Reserve known repair/refinement needs before paying for new draws."""
        repair, refinement = 0, 0
        rod = self.best("rod")
        if (self.ctx.ai_config.get("repair_enabled", True) and rod
                and rod.get("current_durability") is not None
                and rod.get("max_durability") is not None
                and rod["current_durability"] * 2 <= rod["max_durability"]):
            repair = int((rod["max_durability"] - rod["current_durability"])
                         * min(10, 1 + max(0, rod.get("rarity", 1) - 1) * .5))
        quote = getattr(self.ctx.inventory_service, "_get_refine_config_by_rarity", None)
        if self.ctx.ai_config.get("refine_enabled", True) and quote is not None:
            for kind in ("rod", "accessory"):
                best = self.best(kind)
                if best is None or best.get("is_locked") or best.get("refine_level", 1) >= 10:
                    continue
                key = "rod_id" if kind == "rod" else "accessory_id"
                materials = [x for x in self.inventory(kind)
                             if x.get(key) == best.get(key) and not x.get("is_locked")]
                if len(materials) < 2:
                    continue
                costs, _ = quote(best.get("rarity", 1), {
                    1: 10000, 2: 30000, 3: 50000, 4: 100000, 5: 200000,
                    6: 500000, 7: 1000000, 8: 2000000, 9: 5000000})
                refinement = costs.get(best.get("refine_level", 1), 0)
                break  # At most one refinement is allowed in this tick.
        return repair, refinement
