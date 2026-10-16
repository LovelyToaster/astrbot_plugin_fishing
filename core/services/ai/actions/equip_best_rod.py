"""动作：本轮抽卡与精炼后，按共用有效属性评分装备最优可用鱼竿。"""

from astrbot.api import logger

from ..ai_context import AIContext
from .base import AIAction
from ..equipment_strategy import EquipmentStrategy


def _rod_score(r: dict) -> float:
    return EquipmentStrategy.score(r)


class EquipBestRodAction(AIAction):
    name = "equip_best_rod"

    def _execute(self, ctx: AIContext) -> None:
        result = ctx.inventory_service.get_user_rod_inventory(ctx.ai_user_id)
        rods = result.get("rods", [])
        if not rods:
            return

        # 按精炼后综合属性评分选出理论最优，忽略"已装备"标志
        best = ctx.equipment_strategy.best("rod", usable=True)
        if best is None:
            return

        # 已经装备着最优的？跳过
        if best.get("is_equipped", False):
            return

        equip_result = ctx.inventory_service.equip_item(
            ctx.ai_user_id, best["instance_id"], "rod"
        )
        if equip_result.get("success"):
            name = best.get("name", "未知")
            rarity = int(best.get("rarity", 0) or 0)
            logger.info(f"[AI] 装备最优鱼竿: {name} (rarity={rarity})")
            ctx.broadcast.equipped_rod(name, rarity)
            # 装备变化，刷新用户对象（同时清候选缓存）
            ctx.refresh_ai_user()
        else:
            ctx.broadcast.action_failed(
                "装备鱼竿", equip_result.get("message", "未知错误")
            )
