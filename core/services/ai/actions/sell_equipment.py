"""Sell only instances outside the shared production/material retention set."""

from .base import AIAction, record_ai_decision


class SellEquipmentAction(AIAction):
    name = "sell_equipment"

    def _execute(self, ctx):
        before = int(ctx.ai_user.coins)
        sold = []
        for kind in ("rod", "accessory"):
            keep = ctx.equipment_strategy.retained(kind)
            for item in ctx.equipment_strategy.inventory(kind):
                if item["instance_id"] in keep or item.get("is_equipped") or item.get("is_locked"):
                    continue
                seller = ctx.inventory_service.sell_rod if kind == "rod" else ctx.inventory_service.sell_accessory
                result = seller(ctx.ai_user_id, item["instance_id"])
                if result.get("success"):
                    sold.append({"type": kind, "instance_id": item["instance_id"]})
                ctx.refresh_ai_user()
                if not ctx.refresh_ok:
                    return
        if sold:
            gain = int(ctx.ai_user.coins) - before
            record_ai_decision(ctx, self.name, "outside_retention_set", features={"sold": sold},
                               executed=1, success=1, coins_before=before, reward_value=max(0, gain))
            ctx.broadcast.sold_equipment(len(sold), max(0, gain))
