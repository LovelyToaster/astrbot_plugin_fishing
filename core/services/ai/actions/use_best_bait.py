"""动作：使用最优鱼饵（无饵或过期时才触发）。"""

from astrbot.api import logger

from ....utils import get_now
from ..ai_context import AIContext
from .base import AIAction


class UseBestBaitAction(AIAction):
    name = "use_best_bait"

    def _execute(self, ctx: AIContext) -> None:
        ai_user = ctx.ai_user

        bait_result = ctx.inventory_service.get_user_bait_inventory(ctx.ai_user_id)
        baits = bait_result.get("baits", [])
        if not baits:
            return

        choices = [bait for bait in baits if not bait.get("manual_only")]
        if any(bait["bait_id"] == ai_user.current_bait_id for bait in choices):
            return

        # 限时饵已扣库存时，保留本次有效期。
        if ai_user.active_timed_bait_id is not None:
            bait_template = ctx.item_template_repo.get_bait_by_id(
                ai_user.active_timed_bait_id
            )
            if bait_template:
                duration = bait_template.duration_minutes
                if duration > 0 and ai_user.bait_start_time is not None:
                    # 持续时间鱼饵：仍在有效期
                    if (get_now() - ai_user.bait_start_time).total_seconds() < duration * 60:
                        return
        rod = ctx.inventory_repo.get_user_equipped_rod(ctx.ai_user_id)
        template = ctx.item_template_repo.get_rod_by_id(rod.rod_id) if rod else None
        rarity = template.rarity if template else 0
        choices = [bait for bait in choices if bait.get("required_rod_rarity", 0) <= rarity]
        if not choices:
            return
        best_bait = min(choices, key=lambda bait: (bait.get("is_consumable", True), -bait.get("rarity", 0)))
        use_result = ctx.inventory_service.use_bait(ctx.ai_user_id, best_bait["bait_id"])
        if use_result.get("success"):
            logger.info(
                f"[AI] 使用鱼饵: {best_bait.get('name')} (rarity={best_bait.get('rarity')})"
            )
            ctx.broadcast.bait_used(
                best_bait.get("name", "未知"),
                int(best_bait.get("rarity", 0) or 0),
            )
            ctx.refresh_ai_user()
        elif use_result:
            ctx.broadcast.action_failed(
                "使用鱼饵", use_result.get("message", "未知错误")
            )
