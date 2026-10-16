"""Choose once per game day, before drawing or using items."""

from .base import AIAction
from ..hextech_strategy import HextechStrategy


class SelectHextechAction(AIAction):
    name = "select_hextech"

    def _execute(self, ctx):
        service = ctx.hextech_service
        if service is None or not ctx.ai_config.get("hextech_enabled", True):
            return
        state, _ = service.ensure_daily_state(ctx.ai_user_id)
        if state is None or state["selected_index"] is not None:
            return
        index, scores = HextechStrategy(ctx).choose(state["offers"])
        snapshot = ctx.snapshot.create(
            action_type=self.name, target_id=None,
            features={"game_day": service.get_game_day(), "scores": scores,
                      "visible_offers": [{"tier": offer.get("tier"),
                                          "effects": offer.get("effects", [])}
                                         for offer in state["offers"]],
                      "selected_number": index + 1},
            decision_reason="visible_conservative_value",
            estimated_value=scores[index]["score"], coins_before=int(ctx.ai_user.coins))
        # ensure_daily_state above deliberately resolves the service's created branch.
        selected, status = service.choose(ctx.ai_user_id, index + 1)
        success = selected is not None and selected["selected_index"] == index
        ctx.snapshot.complete(snapshot, executed=1, success=int(success),
                              fail_reason=None if success else status, reward_value=0,
                              coins_after=int(ctx.ai_user.coins))
        if success:
            # Render the committed card, including revealed gifts and exact
            # parameters, through the same formatter used by the player command.
            card_text = service.render_card(
                selected["offers"][index], ctx.ai_user_id,
                number=index + 1, reveal_gifts=True)
            ctx.broadcast.send(
                "🎴 {} 今日海克斯已选择第 {} 张：\n\n{}".format(
                    ctx.ai_nickname, index + 1, card_text))
        ctx.refresh_ai_user()
