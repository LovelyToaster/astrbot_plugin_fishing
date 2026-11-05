from typing import Any, Callable, Dict, List, Optional, Tuple
from .base import BaseAchievement, UserContext
from ..domain.models import FestivalAchievementSpec, Fish


FESTIVAL_CONDITION_TYPES = {
    "catch_specific_fish": "累计钓获指定鱼类(鱼编号) N 条",
    "catch_event_fish_count": "累计钓获指定活动(活动编号)限定鱼 N 条",
    "collect_event_all_fish": "集齐指定活动(活动编号)限定鱼图鉴",
    "event_zone_fish_count": "在指定专属海域(海域编号)累计出竿成功 N 次",
    "sell_event_fish_premium": "卖出高级货币鱼累计获得 N 高级货币",
    "sell_event_fish_coins": "卖出指定活动(活动编号)限定鱼累计获得 N 金币",
}


class DynamicFestivalAchievement(BaseAchievement):
    """网页可编辑的动态节日成就实例包装器"""

    id: int = 0  # 避免被旧版静态扫描器无参实例化

    def __init__(
        self,
        spec: FestivalAchievementSpec,
        item_template_repo: Any = None,
        is_event_active_fn: Optional[Callable[[Optional[int]], bool]] = None,
        get_event_fish_ids_fn: Optional[Callable[[int], Any]] = None,
    ):
        self.spec = spec
        self.item_template_repo = item_template_repo
        self.is_event_active_fn = is_event_active_fn
        self.get_event_fish_ids_fn = get_event_fish_ids_fn

        self.id = int(spec.achievement_id)
        self.name = spec.name
        self.description = spec.description
        self.icon = spec.icon or "🏆"
        self.tier = int(spec.tier or 2)
        self.category = "节日"
        self.event_id = spec.event_id
        self.condition_type = spec.condition_type
        self.condition_params: Dict[str, Any] = dict(spec.condition_params or {})
        self._target_value = max(1, int(spec.target_value or 1))
        self.is_hidden = bool(spec.is_hidden)
        self.only_during_event = bool(spec.only_during_event)

        # 金币奖励通过 old_reward 发放，高级货币通过 premium_reward 发放，称号通过 reward_title 发放
        if int(spec.reward_coins or 0) > 0:
            self.reward: Optional[Tuple[str, int, int]] = ("coins", int(spec.reward_coins), 1)
        else:
            self.reward = None
        self.premium_reward: int = max(0, int(spec.reward_premium or 0))
        self.reward_title: Optional[str] = spec.reward_title

        # 若为“集齐指定节日标签下的全部鱼类”，且未显式固定 target_value 或需要动态对齐鱼种数
        if self.condition_type == "collect_event_tag_all" and self.item_template_repo:
            tag = str(self.condition_params.get("event_tag") or "").strip()
            if tag and hasattr(self.item_template_repo, "get_fishes_by_event_tag"):
                tag_fishes = self.item_template_repo.get_fishes_by_event_tag(tag)
                if tag_fishes and int(self.condition_params.get("auto_target", 1)):
                    self.target_value = len(tag_fishes)

    def _get_tag_fishes(self, event_tag: str, min_rarity: int = 1) -> List[Fish]:
        if not self.item_template_repo or not event_tag:
            return []
        if hasattr(self.item_template_repo, "get_fishes_by_event_tag"):
            fishes = self.item_template_repo.get_fishes_by_event_tag(event_tag)
        else:
            fishes = [
                f for f in self.item_template_repo.get_all_fish()
                if (getattr(f, "event_tag", None) or "").strip() == event_tag
            ]
        if min_rarity > 1:
            fishes = [f for f in fishes if int(getattr(f, "rarity", 1)) >= min_rarity]
        return fishes

    def _get_event_fishes(self, event_id: int) -> List[Fish]:
        if not self.item_template_repo or not event_id:
            return []
        fishes = []
        if self.get_event_fish_ids_fn:
            return [fish for fid in self.get_event_fish_ids_fn(event_id)
                    for fish in [self.item_template_repo.get_fish_by_id(fid)] if fish]
        if hasattr(self.item_template_repo, "get_fishes_by_event_id"):
            fishes = list(self.item_template_repo.get_fishes_by_event_id(event_id))
        if not fishes:
            fishes = [
                f for f in self.item_template_repo.get_all_fish()
                if getattr(f, "event_id", None) == event_id
            ]
        return fishes

    @property
    def target_value(self) -> int:
        if self.condition_type in ("collect_event_all_fish", "collect_event_tag_all", "collect_tag_all"):
            event_id = int(self.condition_params.get("event_id") or self.event_id or 0)
            if event_id:
                return max(1, len(self._get_event_fishes(event_id)))
        return self._target_value

    @target_value.setter
    def target_value(self, value: int) -> None:
        self._target_value = value

    def get_progress(self, context: Optional[UserContext]) -> int:
        if not context:
            return 0
        metrics = context.metrics or {}
        counters: Dict[str, int] = metrics.get("counters") or {}
        caught_counts: Dict[int, int] = metrics.get("caught_fish_counts") or {}

        ctype = self.condition_type
        params = self.condition_params

        # 仅活动期间的行为计入活动限定成就，避免历史图鉴和场外出售直接达成。
        if self.only_during_event and self.event_id:
            prefix = f"fest_active:{self.event_id}"
            if ctype == "catch_specific_fish":
                raw = params.get("fish_id") or params.get("fish_ids") or []
                ids = raw if isinstance(raw, list) else str(raw).split(",")
                return sum(int(counters.get(f"{prefix}:fish:{int(fid)}", 0) or 0)
                           for fid in ids if str(fid).strip().isdigit())
            if ctype in ("catch_event_fish_count", "catch_event_tag_count", "catch_tag_count",
                         "collect_event_all_fish", "collect_event_tag_all", "collect_tag_all"):
                target_event = int(params.get("event_id") or self.event_id)
                ids = [fish.fish_id for fish in self._get_event_fishes(target_event)]
                values = [int(counters.get(f"{prefix}:fish:{fid}", 0) or 0) for fid in ids]
                return sum(v > 0 for v in values) if ctype.startswith("collect_") else sum(values)
            if ctype in ("event_zone_fish_count", "fish_in_event_zone"):
                return int(counters.get(f"{prefix}:zone:{int(params.get('zone_id') or 0)}", 0) or 0)
            if ctype in ("sell_event_fish_premium", "sell_festival_premium", "sell_event_fish_coins", "sell_festival_coins"):
                currency = "premium" if "premium" in ctype else "coins"
                target_event = int(params.get("event_id") or self.event_id)
                return sum(int(counters.get(f"{prefix}:sell:{currency}:{fish.fish_id}", 0) or 0)
                           for fish in self._get_event_fishes(target_event))

        # 1. 钓获指定鱼类（按鱼编号 fish_id）
        if ctype == "catch_specific_fish":
            raw_ids = params.get("fish_id") if "fish_id" in params else params.get("fish_ids")
            fish_ids = []
            if isinstance(raw_ids, (int, str)) and str(raw_ids).strip().lstrip("-").isdigit():
                fish_ids = [int(raw_ids)]
            elif isinstance(raw_ids, list):
                fish_ids = [int(x) for x in raw_ids if str(x).strip().lstrip("-").isdigit()]
            elif isinstance(raw_ids, str):
                fish_ids = [int(x.strip()) for x in raw_ids.split(",") if x.strip().lstrip("-").isdigit()]
            if not fish_ids:
                return 0
            stats_sum = sum(caught_counts.get(fid, 0) for fid in fish_ids)
            counter_sum = sum(int(counters.get(f"fest_fish_catch:{fid}", 0) or 0) for fid in fish_ids)
            return max(stats_sum, counter_sum)

        # 2. 钓获指定活动限定鱼（按活动编号 event_id）
        if ctype in ("catch_event_fish_count", "catch_event_tag_count", "catch_tag_count"):
            ev_id = int(params.get("event_id") or self.event_id or 0)
            if ev_id > 0:
                ev_fishes = self._get_event_fishes(ev_id)
                stats_sum = sum(caught_counts.get(f.fish_id, 0) for f in ev_fishes)
                counter_val = int(counters.get(f"fest_event_catch:{ev_id}", 0) or 0)
                return max(stats_sum, counter_val)
            tag = str(params.get("event_tag") or "").strip()
            if tag:
                tag_fishes = self._get_tag_fishes(tag)
                stats_sum = sum(caught_counts.get(f.fish_id, 0) for f in tag_fishes)
                counter_val = int(counters.get(f"fest_tag_catch:{tag}", 0) or 0)
                return max(stats_sum, counter_val)
            return 0

        # 3. 集齐指定活动限定鱼图鉴（按活动编号 event_id）
        if ctype in ("collect_event_all_fish", "collect_event_tag_all", "collect_tag_all"):
            ev_id = int(params.get("event_id") or self.event_id or 0)
            if ev_id > 0:
                ev_fishes = self._get_event_fishes(ev_id)
                if not ev_fishes:
                    return 0
                return sum(1 for f in ev_fishes if caught_counts.get(f.fish_id, 0) > 0)
            tag = str(params.get("event_tag") or "").strip()
            if tag:
                tag_fishes = self._get_tag_fishes(tag, min_rarity=1)
                return sum(1 for f in tag_fishes if caught_counts.get(f.fish_id, 0) > 0)
            return 0

        # 4. 在指定活动专属海域钓鱼（按海域编号 zone_id）
        if ctype in ("event_zone_fish_count", "fish_in_event_zone"):
            zone_id = int(params.get("zone_id") or 0)
            if zone_id <= 0:
                return 0
            return int(counters.get(f"fest_zone_fish:{zone_id}", 0) or 0)

        # 5. 卖出高级货币鱼（可选按活动编号 event_id）
        if ctype in ("sell_event_fish_premium", "sell_festival_premium"):
            ev_id = int(params.get("event_id") or self.event_id or 0)
            if ev_id > 0:
                return int(counters.get(f"fest_sell_premium_event:{ev_id}", 0) or 0)
            tag = str(params.get("event_tag") or "").strip()
            if tag:
                return int(counters.get(f"fest_sell_premium_tag:{tag}", 0) or 0)
            return int(counters.get("fest_sell_premium_all", 0) or 0)

        # 6. 卖出指定活动限定鱼获得金币（按活动编号 event_id）
        if ctype in ("sell_event_fish_coins", "sell_festival_coins"):
            ev_id = int(params.get("event_id") or self.event_id or 0)
            if ev_id > 0:
                return int(counters.get(f"fest_sell_coins_event:{ev_id}", 0) or 0)
            tag = str(params.get("event_tag") or "").strip()
            if tag:
                return int(counters.get(f"fest_sell_coins_tag:{tag}", 0) or 0)
            return int(counters.get("fest_sell_coins_all", 0) or 0)

        return 0

    def check(self, context: Optional[UserContext]) -> bool:
        if not context:
            return False
        if self.only_during_event and self.event_id and self.is_event_active_fn:
            if not self.is_event_active_fn(self.event_id):
                return False
        return self.get_progress(context) >= self.target_value
