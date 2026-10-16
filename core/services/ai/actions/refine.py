"""动作：抽卡后精炼一次，遵守持久预算；换装由随后的统一阶段处理。"""

from ..ai_context import AIContext
from .base import AIAction, record_ai_decision


class RefineAction(AIAction):
    name = "refine"

    def __init__(self, reserve_coins: int):
        self.reserve_coins = int(reserve_coins)

    def _execute(self, ctx: AIContext) -> None:
        # 预算闸门：金币不足储备金则整轮放弃（无时间节流）
        ctx.refresh_ai_user()
        if ctx.ai_user.coins < self.reserve_coins:
            record_ai_decision(ctx, self.name, "below_refine_reserve")
            return

        rod_res = ctx.inventory_service.get_user_rod_inventory(ctx.ai_user_id)
        acc_res = ctx.inventory_service.get_user_accessory_inventory(ctx.ai_user_id)
        rods = rod_res.get("rods", [])
        accessories = acc_res.get("accessories", [])

        rod_groups = self._group_by_template(rods)
        acc_groups = self._group_by_template(accessories)

        targets = []
        for item_type, groups in (("rod", rod_groups), ("accessory", acc_groups)):
            for template_id, instances in groups.items():
                # 候选组：未锁定实例数 ≥ 2 且至少 1 个 refine_level < 10
                if len(instances) < 2:
                    continue
                if not any(inst.get("refine_level", 1) < 10 for inst in instances):
                    continue
                # 组内选"精炼等级最高且 < 10"的作目标
                eligible = [i for i in instances if i.get("refine_level", 1) < 10]
                if not eligible:
                    continue
                target = dict(max(eligible, key=lambda i: i.get("refine_level", 1)))
                target["_item_type"] = item_type
                targets.append(target)

        if not targets:
            record_ai_decision(ctx, self.name, "no_refine_candidate")
            return

        # 排序：优先精炼未装备、高稀有度、低精炼等级
        targets.sort(
            key=lambda r: (
                r.get("is_equipped", False),
                -r.get("rarity", 0),
                r.get("refine_level", 1),
            )
        )

        for target in targets:
            item_type = target.get("_item_type")
            best = ctx.equipment_strategy.best(item_type)
            key = "rod_id" if item_type == "rod" else "accessory_id"
            if (best is None or best.get("is_locked") or best.get("refine_level", 1) >= 10
                    or target.get(key) != best.get(key)):
                continue
            base_costs = {1:10000,2:30000,3:50000,4:100000,5:200000,6:500000,7:1000000,8:2000000,9:5000000}
            costs, _ = ctx.inventory_service._get_refine_config_by_rarity(target.get("rarity", 1), base_costs)
            cost = costs.get(target.get("refine_level", 1), 0)
            before = int(ctx.ai_user.coins)
            reservation = ctx.reserve_spending("refine", cost)
            if reservation is None:
                continue
            result = ctx.inventory_service.refine(
                ctx.ai_user_id, target["instance_id"], item_type
            )
            result = result or {}
            ctx.budget_repo.complete(reservation)
            ctx.refresh_ai_user()
            message = result.get("message", "") or ""

            # 成功（含 success 且非 failed）
            if result.get("success") and not result.get("failed"):
                new_level = target["refine_level"] + 1
                ctx.broadcast.refined(target.get("name", "未知"), new_level)
                record_ai_decision(
                    ctx,
                    self.name,
                    "refine_candidate_available",
                    features={
                        "instance_id": target.get("instance_id"),
                        "item_type": item_type,
                        "old_level": target.get("refine_level", 1),
                    },
                    executed=1,
                    success=1,
                    coins_before=before,
                )
                break

            # 金币不足 → 整体放弃本轮
            if "金币不足" in message:
                break

            # 材料/满级不匹配 → 试下一个候选
            if "需要至少两个" in message or "最高精炼" in message:
                break

            # 随机失败（已扣费）→ 跳出
            if result.get("failed"):
                ctx.broadcast.action_failed("精炼装备", message or "精炼失败")
                record_ai_decision(
                    ctx,
                    self.name,
                    "refine_random_failed",
                    features={"instance_id": target.get("instance_id")},
                    coins_before=before,
                    executed=1,
                    success=0,
                )
                break

    @staticmethod
    def _group_by_template(items) -> dict:
        """按模板（rod_id/accessory_id）分组，仅未锁定实例纳入。"""
        groups = {}
        for inst in items:
            if inst.get("is_locked", False):
                continue
            template_id = inst.get("rod_id") or inst.get("accessory_id")
            if template_id is None:
                continue
            groups.setdefault(template_id, []).append(inst)
        return groups
