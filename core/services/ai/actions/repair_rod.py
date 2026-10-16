"""动作：耐久降到 ≤1/2 时修复鱼竿（无节流，装备中优先）。"""

from ..ai_context import AIContext
from .base import AIAction, record_ai_decision


class RepairRodAction(AIAction):
    name = "repair_rod"

    def __init__(self):
        pass

    def _execute(self, ctx: AIContext) -> None:
        result = ctx.inventory_service.get_user_rod_inventory(ctx.ai_user_id)
        rods = result.get("rods", [])
        if not rods:
            record_ai_decision(ctx, self.name, "no_rods")
            return

        # 候选：耐久 ≤ 1/2 且未锁定（无限耐久 current_durability=None 会被跳过）
        best = ctx.equipment_strategy.best("rod")
        candidates = [
            r
            for r in rods
            if r.get("current_durability") is not None
            and r.get("max_durability") is not None
            and r.get("current_durability") * 2 <= r.get("max_durability")
            and best is not None and r["instance_id"] == best["instance_id"]
        ]
        if not candidates:
            record_ai_decision(ctx, self.name, "no_rod_below_half_durability")
            return

        # 装备中的优先（is_equipped=True 排在前）
        candidates = sorted(
            candidates,
            key=lambda r: (not r.get("is_equipped", False), r.get("instance_id")),
        )

        for r in candidates:
            before = int(ctx.ai_user.coins)
            cost = int((r["max_durability"] - r["current_durability"]) * min(10, 1 + max(0, r.get("rarity", 1) - 1) * .5))
            emergency = r.get("current_durability") == 0 and ctx.equipment_strategy.best("rod", usable=True) is None
            required = 0 if emergency else ctx.item_strategy.coin_reserve()
            if before - cost < required:
                return
            res = ctx.inventory_service.repair_rod(ctx.ai_user_id, r["instance_id"])
            if res.get("success"):
                ctx.broadcast.repaired(
                    r.get("name", "未知"),
                    res.get("new_durability", r.get("max_durability")),
                )
                # 修复扣金币，刷新用户对象
                ctx.refresh_ai_user()
                record_ai_decision(
                    ctx,
                    self.name,
                    "durability_below_half",
                    features={"instance_id": r.get("instance_id")},
                    executed=1,
                    success=1,
                    reward_value=0,
                    coins_before=before,
                )
                break
            ctx.broadcast.action_failed("维修鱼竿", res.get("message", "未知错误"))
