"""动作：本轮抽卡与精炼后，按共用有效属性评分装备最优饰品。"""

from astrbot.api import logger

from ..ai_context import AIContext
from .base import AIAction
from ..equipment_strategy import EquipmentStrategy


def _acc_score(a: dict) -> float:
    return EquipmentStrategy.score(a)


class EquipBestAccessoryAction(AIAction):
    name = "equip_best_accessory"

    def _execute(self, ctx: AIContext) -> None:
        result = ctx.inventory_service.get_user_accessory_inventory(ctx.ai_user_id)
        accessories = result.get("accessories", [])
        if not accessories:
            return

        best = ctx.equipment_strategy.best("accessory", usable=True)
        if best is None:
            return
        if best.get("is_equipped", False):
            return

        equip_result = ctx.inventory_service.equip_item(
            ctx.ai_user_id, best["instance_id"], "accessory"
        )
        if equip_result.get("success"):
            name = best.get("name", "未知")
            rarity = int(best.get("rarity", 0) or 0)
            logger.info(f"[AI] 装备最优饰品: {name} (rarity={rarity})")
            ctx.broadcast.equipped_accessory(name, rarity)
            ctx.refresh_ai_user()
        else:
            ctx.broadcast.action_failed(
                "装备饰品", equip_result.get("message", "未知错误")
            )
