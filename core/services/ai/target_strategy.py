"""AI 社交目标评分。

按参与评分、反击倾向和成功率选择目标。电鱼的预期罚款以较低权重参与
决策，真实预期收益单独记录；偷鱼与电鱼动作只负责执行结果。
"""

from dataclasses import dataclass, field
import math
import random
from typing import Any, Dict, Iterable, List, Optional
from datetime import datetime

from .social_value import preview
from ...utils import get_now


@dataclass
class TargetScore:
    target_id: str
    operation: str
    score: float
    revenge_pressure: float
    expected_value: float
    success_probability: float
    expected_penalty: float
    expected_net_value: float
    repeat_count: int = 0
    protected: bool = False
    features: Dict[str, Any] = field(default_factory=dict)
    decision_value: float = 0.0

    def as_features(self) -> Dict[str, Any]:
        data = dict(self.features)
        data.update(
            {
                "operation": self.operation,
                "target_id": self.target_id,
                "revenge_pressure": round(self.revenge_pressure, 6),
                "expected_value": round(self.expected_value, 2),
                "success_probability": round(self.success_probability, 6),
                "expected_penalty": round(self.expected_penalty, 2),
                "expected_net_value": round(self.expected_net_value, 2),
                "decision_value": round(self.decision_value, 2),
                "repeat_count": self.repeat_count,
                "target_protected": self.protected,
                "score": round(self.score, 6),
            }
        )
        return data


class SocialTargetScorer:
    """为偷鱼/电鱼动作提供统一目标评分。"""

    REVENGE_WEIGHT = 0.25
    VALUE_WEIGHT = 0.60
    SUCCESS_WEIGHT = 0.15
    ELECTRIC_FAILURE_COST_WEIGHT = 0.1

    def __init__(self, context):
        self.ctx = context
        self.last_diagnostics = {}

    def _counts(self, operation: str):
        stats = self.ctx.statistics_repo
        action_type = "electric_fish" if operation == "electric_fish" else "steal"
        try:
            actor_counts = stats.get_user_action_counts_in_window(action_type, 24)
        except Exception:
            actor_counts = {}
        try:
            victim_counts = stats.get_victim_counts_in_window(action_type, 24)
        except Exception:
            victim_counts = {}
        try:
            targeted = stats.get_actor_target_counts_in_window(
                self.ctx.ai_user_id, action_type, 24
            )
        except Exception:
            targeted = {}
        try:
            incoming = stats.get_incoming_attacker_counts(
                self.ctx.ai_user_id, action_type, 24
            )
        except Exception:
            incoming = {}
        try:
            top_attacker = stats.get_top_attacker_of(
                self.ctx.ai_user_id, action_type, 24
            )
        except Exception:
            top_attacker = None
        try:
            target_rates = stats.get_target_success_rates(action_type, 168)
        except Exception:
            target_rates = {}
        return actor_counts, victim_counts, targeted, incoming, top_attacker, target_rates

    def score(
        self,
        operation: str,
        min_target_fish_count: int,
        candidates: Optional[Iterable] = None,
        card=None,
    ) -> List[TargetScore]:
        candidates = list(
            self.ctx.get_candidates() if candidates is None else candidates
        )
        diagnostics = {"candidate_count": len(candidates), "rejections": {}}
        self.last_diagnostics = diagnostics

        def reject(reason):
            counts = diagnostics["rejections"]
            counts[reason] = counts.get(reason, 0) + 1

        if not candidates:
            return []

        _, victim_counts, targeted, incoming, top_attacker, target_rates = self._counts(operation)
        if card is None:
            card = self.ctx.selected_card() if hasattr(self.ctx, "selected_card") else None
        results: List[TargetScore] = []
        for target_id, raw_features in candidates:
            features = dict(raw_features)
            fish_count = float(features.get("target_fish_count", 0) or 0)
            if fish_count < min_target_fish_count:
                reject("insufficient_fish")
                continue

            layers = int(features.get("target_protection_layers", 0) or 0)
            protected = layers > 0
            if target_id in getattr(self.ctx, "social_targets_used", set()):
                reject("same_tick_target")
                continue
            budget_repo = getattr(self.ctx, "budget_repo", None)
            if budget_repo is not None:
                count, last = budget_repo.social_window(self.ctx.ai_user_id, target_id)
                if count >= 3:
                    reject("target_daily_limit")
                    continue
                if last:
                    last_dt = datetime.fromisoformat(last)
                    now_dt = get_now()
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=now_dt.tzinfo)
                    if (now_dt - last_dt).total_seconds() < 7200:
                        reject("target_cooldown")
                        continue
            # Missing full inventory cannot safely be replaced by a pond-total heuristic.
            try:
                estimate = preview(self.ctx, target_id, operation, card)
            except Exception:
                reject("preview_failed")
                continue
            if estimate is None or estimate["fish_count"] < min_target_fish_count:
                reject("inventory_unavailable_or_insufficient")
                continue
            boost_cost = 0.0
            if operation == "electric_fish" and hasattr(self.ctx.item_strategy, "_find_by_effect"):
                active = self.ctx.item_strategy._has_active_buff("ELECTRIC_FISH_SUCCESS_BOOST")
                if not active:
                    options = self.ctx.item_strategy._find_by_effect("ELECTRIC_FISH_SUCCESS_BOOST")
                    best_net = estimate["probability"] * estimate["value"] - estimate["penalty"] * self.ELECTRIC_FAILURE_COST_WEIGHT
                    for template, quantity in options:
                        if quantity <= 0:
                            continue
                        payload = self.ctx.item_strategy._effect_payload(template)
                        payload = {"bonus_rate": payload.get("bonus_rate", .2),
                                   "max_rate": payload.get("max_rate", 1),
                                   "fish_count_multiplier": payload.get("fish_count_multiplier", 1.1)}
                        improved = preview(self.ctx, target_id, operation, card, payload)
                        opportunity = max(0, float(getattr(template, "cost", 0)))
                        net = improved["probability"] * improved["value"] - improved["penalty"] * self.ELECTRIC_FAILURE_COST_WEIGHT - opportunity
                        if net > best_net:
                            estimate, best_net, boost_cost = improved, net, opportunity
                            features["boost_item_id"] = template.item_id
            expected_value = estimate["value"]
            probability = estimate["probability"]
            expected_penalty = estimate["penalty"]
            item_cost = boost_cost
            try:
                item_cost += float(
                    self.ctx.item_strategy.estimate_social_item_cost(
                        operation, features
                    )
                )
            except Exception:
                pass
            expected_net = probability * expected_value - expected_penalty - item_cost
            failure_weight = self.ELECTRIC_FAILURE_COST_WEIGHT if operation == "electric_fish" else 1.0
            decision_value = probability * expected_value - expected_penalty * failure_weight - item_cost
            features["failure_cost_weight"] = failure_weight

            direct_target_count = int(incoming.get(target_id, 0) or 0)
            revenge = min(1.0, direct_target_count / 3.0)
            if target_id == top_attacker:
                revenge = min(1.0, revenge + 0.35)
            # 主动施暴较多的人仍得到额外反击压力，但不超过 1。
            revenge = min(
                1.0,
                revenge
                + min(0.25, math.log1p(float(features.get("target_actor_count", 0) or 0)) / 12.0),
            )

            repeat_count = int(features.get("target_ai_action_count", 0) or 0)
            if protected:
                # A penetration item may only damage a shield and yield no fish.
                # Only price a protected catch when immediate full removal exists.
                finder = getattr(self.ctx.item_strategy, "_find_by_effect", None)
                if finder is None or not finder("STEAL_PROTECTION_REMOVAL"):
                    reject("target_protected")
                    continue
                try:
                    can_handle = self.ctx.item_strategy.can_handle_protection(
                        operation, features
                    )
                except Exception:
                    can_handle = False
                if not can_handle:
                    reject("protection_preparation_unavailable")
                    continue

            if probability <= 0 or decision_value <= 0:
                reject("non_positive_decision_value")
                best = diagnostics.get("best_rejected_value")
                if best is None or expected_net > best["expected_net_value"]:
                    diagnostics["best_rejected_value"] = {
                        "expected_value": expected_value,
                        "success_probability": probability,
                        "expected_penalty": expected_penalty,
                        "item_cost": item_cost,
                        "expected_net_value": expected_net,
                        "decision_value": decision_value,
                    }
                continue

            features.update(
                {
                    "target_ai_action_count": repeat_count,
                    "target_actor_count": int(features.get("target_actor_count", 0) or 0),
                    "target_victim_count": int(victim_counts.get(target_id, 0) or 0),
                    "target_protection_layers": layers,
                    "weight_reason": "weighted_electric_value" if operation == "electric_fish" else "revenge_value_success",
                }
            )
            results.append(
                TargetScore(
                    target_id=target_id,
                    operation=operation,
                    score=0.0,
                    revenge_pressure=revenge,
                    expected_value=expected_value,
                    success_probability=probability,
                    expected_penalty=expected_penalty,
                    expected_net_value=expected_net,
                    decision_value=decision_value,
                    repeat_count=repeat_count,
                    protected=protected,
                    features=features,
                )
            )
        # Normalize each action against comparable candidate net values.
        scale = max((x.decision_value for x in results), default=1.0)
        for result in results:
            fairness = math.exp(-.15 * int(victim_counts.get(result.target_id, 0) or 0)) / (1 + .25 * result.repeat_count)
            result.score = (self.REVENGE_WEIGHT * result.revenge_pressure
                            + self.VALUE_WEIGHT * result.decision_value / max(1, scale)
                            + self.SUCCESS_WEIGHT * result.success_probability) * fairness
        return sorted(results, key=lambda item: item.score, reverse=True)

    @staticmethod
    def choose(scores: List[TargetScore]) -> Optional[TargetScore]:
        if not scores:
            return None
        weights = [max(0.001, score.score) for score in scores]
        return random.choices(scores, weights=weights, k=1)[0]
