"""Choose an initial order, then recompute after each actual social action."""

from .base import AIAction
from .steal_fish import StealFishAction
from .electric_fish import ElectricFishAction


class SocialActions(AIAction):
    name = "social_actions"

    def _execute(self, ctx):
        actions = [("steal", 1, StealFishAction(1)),
                   ("electric_fish", 100, ElectricFishAction(100))]
        def value(entry):
            scores = ctx.target_strategy.score(entry[0], entry[1])
            return max((getattr(x, "decision_value", x.expected_net_value) for x in scores), default=0)
        actions.sort(key=value, reverse=True)
        for _, _, action in actions:
            ctx.refresh_ai_user()
            if not ctx.refresh_ok:
                return
            action.run(ctx)
            # Includes failures, shield consumption and fines, not only catches.
            ctx.refresh_ai_user()
            ctx.get_candidates(force=True)
