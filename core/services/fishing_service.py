from contextlib import nullcontext
from functools import partial
from .account_lock import account_action
from .zone_policy import check_zone_availability
import json
from copy import copy
import math
import random
import threading
from typing import Any, Dict, List, Optional
from datetime import timedelta
from astrbot.api import logger

# 导入仓储接口和领域模型
from ..repositories.abstract_repository import (
    AbstractUserRepository,
    AbstractInventoryRepository,
    AbstractItemTemplateRepository,
    AbstractLogRepository,
    AbstractUserBuffRepository,
)
from ..domain.models import FishingRecord, TaxRecord, FishingZone
from ..services.fishing_zone_service import FishingZoneService
from .fish_weight_service import FishWeightService
from .hextech_effects import EFFECTS as HEXTECH_EFFECTS, high_weight_multiplier, upgrade_chance
from ..utils import (
    calculate_after_refine,
    calculate_fish_unit_value,
    as_game_time,
    get_last_interval_reset_time,
    get_now,
)


class FishingService:
    """封装核心的钓鱼动作及后台任务"""

    def __init__(
        self,
        user_repo: AbstractUserRepository,
        inventory_repo: AbstractInventoryRepository,
        item_template_repo: AbstractItemTemplateRepository,
        log_repo: AbstractLogRepository,
        buff_repo: AbstractUserBuffRepository,
        fishing_zone_service: FishingZoneService,
        fish_weight_service: FishWeightService,
        config: Dict[str, Any],
        statistics_repo=None,
        festival_event_service=None,
        achievement_service=None,
    ):
        self.user_repo = user_repo
        self.inventory_repo = inventory_repo
        self.item_template_repo = item_template_repo
        self.log_repo = log_repo
        self.buff_repo = buff_repo
        self.fish_weight_service = fish_weight_service
        self.fishing_zone_service = fishing_zone_service
        self.config = config
        self.statistics_repo = statistics_repo
        self.cat_service: Any = None
        # Injected by the daily Hextech selection service after construction.
        self.hextech_service: Any = None
        # 节日活动服务与成就服务
        self.festival_event_service: Any = festival_event_service
        self.achievement_service: Any = achievement_service

        # 获取每日刷新时间配置
        self.daily_reset_hour = self.config.get("daily_reset_hour", 0)
        # 稀有鱼池周期刷新配置
        self.rare_fish_pool_refresh_interval_hours = self.config.get("rare_fish_pool_refresh_interval_hours", 1)
        # 初始化为 None，确保服务启动后首次检查会补齐各区域的周期刷新时间
        self.last_rare_fish_pool_reset_time = None
        self.rare_fish_reset_lock = threading.Lock()  # 防止稀有鱼重置并发执行的锁
        # 可选的消息通知回调：签名 (target: str, message: str) -> None，用于消息通知
        self._notifier = None
        # 通知目标可配置，默认群聊。可由 config['notifications']['relocation_target'] 覆盖
        notifications_cfg = self.config.get("notifications", {}) if isinstance(self.config, dict) else {}
        self._notification_target = notifications_cfg.get("relocation_target", "group")
        

    def register_notifier(self, notifier, default_target: Optional[str] = None):
        """
        注册一个用于发送系统消息的回调（如群聊推送）。
        回调应为同步函数，签名为 (target: str, message: str) -> None。
        默认目标可通过参数或配置指定。
        """
        self._notifier = notifier
        if default_target:
            self._notification_target = default_target

    @account_action
    def toggle_auto_fishing(self, user_id: str) -> Dict[str, Any]:
        """
        切换用户的自动钓鱼状态。

        Args:
            user_id: 用户ID。

        Returns:
            一个包含操作结果的字典。
        """
        user = self.user_repo.get_by_id(user_id)
        if not user:
            return {"success": False, "message": "❌你还没有注册，请先使用 /注册 命令注册。"}

        enabled = not user.auto_fishing_enabled
        if not self.user_repo.update_player_fields(user_id, {"auto_fishing_enabled": enabled}):
            return {"success": False, "message": "❌你还没有注册，请先使用 /注册 命令注册。"}

        if enabled:
            return {"success": True, "message": "🎣 自动钓鱼已开启！"}
        else:
            return {"success": True, "message": "🚫 自动钓鱼已关闭！"}

    def calculate_cat_fishing_bonus(self, user_id: str) -> Dict[str, float]:
        """
        计算用户所有猫咪提供的钓鱼加成

        Returns:
            Dict包含 rare_bonus 和 coin_bonus
        """
        bonus = {
            "rare_bonus": 0.0,
            "coin_bonus": 0.0,
        }

        try:
            cat_service: Any = getattr(self, "cat_service", None)
            if not cat_service:
                return bonus

            cats = cat_service.list_user_cats(user_id)
            for cat in cats:
                status = cat_service.get_cat_status(user_id, cat.cat_instance_id)
                if status.get("success"):
                    bonus["rare_bonus"] += status.get("fishing_bonus", 0.0)
                    bonus["coin_bonus"] += status.get("coin_bonus", 0.0)
        except Exception as e:
            logger.error(f"计算猫咪加成失败: {e}")

        return bonus

    def _get_selected_hextech_card(self, user_id: str) -> Optional[Dict[str, Any]]:
        service = getattr(self, "hextech_service", None)
        if service is None:
            return None
        try:
            card = service.get_selected_card(user_id)
            return card if isinstance(card, dict) else None
        except Exception as e:
            logger.warning(f"读取用户 {user_id} 的海克斯卡失败: {e}")
            return None

    @staticmethod
    def _get_hextech_effects(card: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        effects = card.get("effects", []) if isinstance(card, dict) else []
        return [effect for effect in effects if isinstance(effect, dict)
                and effect.get("id") in HEXTECH_EFFECTS
                and isinstance(effect.get("params", {}), dict)]

    @staticmethod
    def _hextech_values(effects: List[Dict[str, Any]], key: str) -> List[float]:
        values = []
        for effect in effects:
            value = (effect.get("params") or {}).get(key)
            if isinstance(value, (int, float)):
                values.append(float(value))
        return values

    @classmethod
    def _hextech_sum(cls, effects: List[Dict[str, Any]], key: str) -> float:
        return sum(cls._hextech_values(effects, key))

    @staticmethod
    def _hextech_balance_version(card: Optional[Dict[str, Any]]) -> int:
        """Cards without a version keep the original settlement rules."""
        version = card.get("balance_version", 1) if isinstance(card, dict) else 1
        return version if isinstance(version, int) and version >= 2 else 1

    @staticmethod
    def _hextech_savings_cap(tier: str, balance_version: int) -> float:
        if balance_version < 2:
            return 1.0
        return {"silver": 0.60, "gold": 0.75, "prismatic": 0.85}.get(tier, 0.60) * (0.9 if balance_version >= 4 else 1.0)

    @classmethod
    def _hextech_payment(cls, cost: int, effects: List[Dict[str, Any]], tier: str,
                         balance_version: int) -> tuple:
        """Return (paid amount, remaining refund budget) for one cast."""
        original_cost = max(0, int(cost))
        discount = min(1.0, max(0.0, cls._hextech_sum(effects, "cost_discount")))
        if balance_version < 2:
            paid = max(0, int(math.ceil(original_cost * (1.0 - discount))))
            return paid, paid

        savings_limit = int(math.floor(original_cost * cls._hextech_savings_cap(tier, balance_version)))
        paid = max(0, int(math.ceil(original_cost * (1.0 - discount))))
        paid = max(original_cost - savings_limit, min(original_cost, paid))
        upfront_savings = original_cost - paid
        return paid, max(0, savings_limit - upfront_savings)

    @classmethod
    def _hextech_refund_amount(cls, proposed: int, original_cost: int, paid: int,
                               tier: str, balance_version: int) -> int:
        proposed = max(0, int(proposed))
        paid = max(0, int(paid))
        if balance_version < 2:
            return min(paid, proposed)
        original_cost = max(0, int(original_cost))
        savings_limit = int(math.floor(original_cost * cls._hextech_savings_cap(tier, balance_version)))
        upfront_savings = max(0, original_cost - paid)
        refund_budget = max(0, savings_limit - upfront_savings)
        return min(paid, refund_budget, proposed)

    @classmethod
    def _hextech_independent_chance(cls, effects: List[Dict[str, Any]], key: str) -> float:
        remaining = 1.0
        for chance in cls._hextech_values(effects, key):
            remaining *= 1.0 - max(0.0, min(1.0, chance))
        return 1.0 - remaining

    def get_hextech_discounted_cost(self, user_id: str, cost: int) -> int:
        """Return the pre-payment cost used by manual and automatic fishing."""
        card = self._get_selected_hextech_card(user_id)
        effects = self._get_hextech_effects(card)
        tier = (card or {}).get("tier", "silver")
        if tier not in ("silver", "gold", "prismatic"):
            tier = "silver"
        paid, _ = self._hextech_payment(cost, effects, tier, self._hextech_balance_version(card))
        return paid

    def _get_zone_fish_candidates(self, zone: FishingZone, now=None) -> Dict[int, List[Any]]:
        """Build strict zone candidates so Hextech cannot promote into a ghost star,
        while isolating is_event_only fish from normal global pools and injecting active event drops.
        """
        specific_ids = getattr(zone, "specific_fish_ids", None)
        if specific_ids is None:
            try:
                specific_ids = self.inventory_repo.get_specific_fish_ids_for_zone(zone.id)
            except Exception:
                specific_ids = None
            zone.specific_fish_ids = specific_ids
        if specific_ids:
            fish_list = [self.item_template_repo.get_fish_by_id(fish_id) for fish_id in specific_ids]
        else:
            if hasattr(self.item_template_repo, "get_global_pool_fishes"):
                fish_list = list(self.item_template_repo.get_global_pool_fishes())
            else:
                fish_list = [
                    f for f in self.item_template_repo.get_all_fish()
                    if not getattr(f, "is_event_only", False)
                ]

        # 注入当前生效节日活动的全服/指定区域混入掉落鱼类
        fest_service = getattr(self, "festival_event_service", None)
        injections = {}
        if fest_service is not None:
            try:
                injections = fest_service.get_zone_global_drop_injections(zone.id, now)
                if injections:
                    existing_ids = {f.fish_id for f in (fish_list or []) if f}
                    for fid in injections.keys():
                        if fid not in existing_ids:
                            injected_fish = self.item_template_repo.get_fish_by_id(fid)
                            if injected_fish:
                                fish_list.append(injected_fish)
                                existing_ids.add(fid)
            except Exception as e:
                logger.warning(f"[FishingService] 注入节日活动混入鱼类失败: {e}")

        if fest_service is not None:
            fish_list = [fish for fish in fish_list if fish and (
                not getattr(fish, "is_event_only", False)
                or (getattr(fish, "event_id", None) is not None
                    and fest_service.is_event_active(fish.event_id, now))
                or fish.fish_id in injections
            )]

        by_rarity: Dict[int, List[Any]] = {}
        for fish in fish_list or []:
            if fish and int(getattr(fish, "rarity", 0)) > 0:
                by_rarity.setdefault(int(fish.rarity), []).append(fish)
        return by_rarity

    @staticmethod
    def _normalize_fish_distribution(distribution: List[float], valid_rarities) -> List[float]:
        valid = set(valid_rarities)
        result = [max(0.0, float(weight)) if index + 1 in valid else 0.0
                  for index, weight in enumerate(distribution)]
        total = sum(result)
        return [weight / total for weight in result] if total > 0 else result

    @staticmethod
    def _transfer_weight_to_rarities(distribution: List[float], rarities, amount: float) -> List[float]:
        """Transfer a fraction of ordinary-star mass to a dynamic rarity group."""
        result = list(distribution)
        target_indices = [rarity - 1 for rarity in rarities
                          if 1 <= rarity <= len(result) and result[rarity - 1] > 0]
        source_indices = [index for index, weight in enumerate(result)
                          if index < 3 and weight > 0]
        if not target_indices or not source_indices:
            return result
        source_total = sum(result[index] for index in source_indices)
        target_total = sum(result[index] for index in target_indices)
        transfer = source_total * max(0.0, min(0.8, amount))
        for index in source_indices:
            result[index] -= transfer * result[index] / source_total
        for index in target_indices:
            result[index] += transfer * result[index] / target_total
        total = sum(result)
        return [weight / total for weight in result] if total > 0 else result

    @staticmethod
    def _multiply_rarity_weights(distribution: List[float], rarities, multiplier: float) -> List[float]:
        result = list(distribution)
        for rarity in rarities:
            index = rarity - 1
            if 0 <= index < len(result):
                result[index] *= max(0.0, multiplier)
        total = sum(result)
        return [weight / total for weight in result] if total > 0 else result

    @staticmethod
    def _quality_chance_from_modifier(quality_modifier: float, configured_max: float) -> float:
        if quality_modifier <= 1.0:
            return 0.0
        configured_max = max(0.0, min(1.0, float(configured_max)))
        return min(configured_max, math.log2(quality_modifier) * configured_max / 2.0)

    @staticmethod
    def _overflow_breakthrough_chance(rare_chance: float, quality_modifier: float) -> float:
        rare = 0.06 * (1.0 - math.exp(-max(0.0, rare_chance - 0.8) / 0.4))
        quality = 0.04 * max(0.0, 1.0 - 4.0 / quality_modifier) if quality_modifier > 0 else 0.0
        return 1.0 - (1.0 - rare) * (1.0 - quality)

    @staticmethod
    def _hextech_combined_quality_chance(base_chance: float, extra_chance: float,
                                         balance_version: int) -> float:
        cap = 0.50 if balance_version >= 2 else 0.60
        return min(cap, 1.0 - (1.0 - base_chance) * (1.0 - extra_chance))

    @classmethod
    def _hextech_price_bonus(cls, effects, rarity, quality_level, raw_weight,
                             fish_template, rare_rarities, high_rarities,
                             top_rarity, was_upgraded, quota_breakthrough,
                             lucky_triggered_ids, fate_choice, tier="silver",
                             balance_version=1, contributions=None):
        """Sum card price bonuses before the per-star safety cap is applied."""
        general = {"C05", "C17", "C19", "C20", "S06", "S08", "S09", "S10", "G07", "G09", "P01"}
        rare = {"C06", "S03", "G02", "G08", "P05", "P08"}
        high = {"C07", "S04"}
        top = {"C08", "G03", "P03", "P09"}
        quality = {"C09", "S07", "G06", "P04"}
        low = {"S02"}
        upgraded = {"S05", "G04"}
        bonuses = []
        is_top_weight = raw_weight > fish_template.min_weight + 0.75 * (fish_template.max_weight - fish_template.min_weight)
        for effect in effects:
            effect_id = effect.get("id")
            params = effect.get("params") or {}
            if effect_id in general:
                key = "price"
            elif effect_id in rare and rarity in rare_rarities and (effect_id != "G08" or quota_breakthrough):
                key = "price"
            elif effect_id in high and rarity in high_rarities:
                key = "price"
            elif effect_id in top and rarity == top_rarity:
                key = "price"
            elif effect_id in quality and quality_level == 1:
                key = "quality_price"
            elif effect_id == "C10" and is_top_weight:
                key = "price"
            elif effect_id in low and rarity <= 3:
                key = "price"
            elif effect_id in upgraded and was_upgraded:
                key = "upgrade_price"
            elif effect_id in ("C11", "G05") and effect_id in lucky_triggered_ids:
                key = "lucky_price"
            elif effect_id == "P07" and fate_choice == "price":
                key = "fate_price"
            else:
                continue
            suffix = "1_5" if rarity <= 5 else "6_8"
            value = params.get("{}_{}".format(key, suffix))
            if isinstance(value, (int, float)):
                bonuses.append(max(0.0, float(value)))
                if contributions is not None and value > 0:
                    contributions[effect_id] = float(value)
        if balance_version >= 2:
            cap = ({"silver": 0.40, "gold": 0.70, "prismatic": 1.00}.get(tier, 0.40)
                   if rarity <= 5 else
                   {"silver": 0.06, "gold": 0.10, "prismatic": 0.15}.get(tier, 0.06))
        else:
            cap = 2.0 if rarity <= 5 else 0.40
        if balance_version >= 4:
            cap *= 0.9
        total = min(cap, sum(bonuses))
        if balance_version >= 6:
            from .hextech_v6 import price_after_cap
            return price_after_cap(total, tier, rarity)
        return total

    def _get_effective_fishing_cooldown(self, user_id: str, *, conn=None) -> float:
        """获取用户当前实际钓鱼冷却时间（秒），用于海克斯概率缩放。"""
        fishing_cfg = self.config.get("fishing", {}) if isinstance(self.config, dict) else {}
        base_cd = 180.0
        if isinstance(fishing_cfg, dict) and "cooldown_seconds" in fishing_cfg:
            try:
                base_cd = float(fishing_cfg["cooldown_seconds"])
            except (TypeError, ValueError):
                base_cd = 180.0
        elif isinstance(self.config, dict) and "cooldown_seconds" in self.config:
            try:
                base_cd = float(self.config["cooldown_seconds"])
            except (TypeError, ValueError):
                base_cd = 180.0
        if not math.isfinite(base_cd) or base_cd <= 0:
            base_cd = 180.0

        equipped_accessory = self.inventory_repo.get_user_equipped_accessory(user_id, conn=conn)
        if equipped_accessory:
            acc_template = self.item_template_repo.get_accessory_by_id(equipped_accessory.accessory_id)
            if acc_template and getattr(acc_template, "name", "") == "海洋之心":
                base_cd /= 2.0
        return max(0.0, base_cd)

    @staticmethod
    def _calculate_effective_premium_chance(stored_chance: Any, cooldown_seconds: float) -> float:
        """根据实际钓鱼冷却时间缩放高级货币触发概率。

        基准为 120 秒；60 秒时概率减半。结果限制在 [0.0, 1.0]。
        非法或非有限数值安全返回 0.0。
        """
        try:
            stored_val = float(stored_chance)
        except (TypeError, ValueError):
            return 0.0
        if not math.isfinite(stored_val) or stored_val <= 0.0:
            return 0.0
        if not isinstance(cooldown_seconds, (int, float)) or not math.isfinite(cooldown_seconds) or cooldown_seconds <= 0.0:
            return 0.0
        effective = stored_val * (float(cooldown_seconds) / 120.0)
        if not math.isfinite(effective):
            return 0.0
        return max(0.0, min(1.0, effective))

    def _evaluate_hextech_premium(
        self,
        user: Any,
        hextech_effects: List[Dict[str, Any]],
        condition_type: str,
        context: Dict[str, Any],
        *, conn=None,
    ) -> Optional[Dict[str, Any]]:
        """判定并结算海克斯高级货币效果。

        仅当存在对应效果且触发条件满足时才调用随机数，避免扰动旧卡随机流。
        返回包含 amount 和 effect_id 的字典，未触发返回 None。
        """
        premium_effect = next(
            (e for e in hextech_effects if e.get("id") in ("C34", "S17", "G17", "P17")),
            None,
        )
        if not premium_effect:
            return None

        effect_id = premium_effect.get("id")
        params = premium_effect.get("params") or {}
        stored_chance = params.get("premium_chance", 0.0)

        is_satisfied = False
        if condition_type == "empty":
            # S17: 实际付费钓鱼最终空竿（paid > 0）
            if effect_id == "S17" and context.get("paid", 0) > 0:
                is_satisfied = True
        elif condition_type == "caught":
            rarity = context.get("rarity", 0)
            quality_level = context.get("quality_level", 0)
            top_rarity = context.get("top_rarity", 0)
            if effect_id == "C34":
                # C34: 最终钓到稀有鱼四星及以上
                is_satisfied = (rarity >= 4)
            elif effect_id == "G17":
                # G17: 最终为高品质且四星以上
                is_satisfied = (rarity >= 4 and quality_level == 1)
            elif effect_id == "P17":
                # P17: 最终鱼星级等于当前鱼区最高可抽星级且最高>=4
                is_satisfied = (top_rarity >= 4 and rarity == top_rarity)

        if "premium_base" in params:
            if context.get("paid", 0) <= 0:
                return None
            stored_chance = params["premium_base"] + (stored_chance if is_satisfied else 0)
        elif not is_satisfied:
            return None

        cooldown_seconds = self._get_effective_fishing_cooldown(user.user_id, conn=conn)
        effective_chance = self._calculate_effective_premium_chance(stored_chance, cooldown_seconds)
        context.update(expected=effective_chance, condition=int(is_satisfied))
        if effective_chance <= 0.0:
            return None

        if random.random() < effective_chance:
            current_premium = getattr(user, "premium_currency", 0)
            try:
                user.premium_currency = int(current_premium) + 1
            except (TypeError, ValueError):
                user.premium_currency = 1
            return {"amount": 1, "effect_id": effect_id}

        return None

    @account_action
    def go_fish(
        self, user_id: str, *, conn=None, postcommit_actions=None,
        automatic=False, bait_id=None, cooldown_seconds=None,
    ) -> Dict[str, Any]:
        """整次钓鱼可独立结算，也可加入道具使用事务。"""
        if automatic and bait_id is not None:
            return {"success": False, "message": "临时鱼饵只能手动使用。"}
        owns_transaction = conn is None
        if owns_transaction:
            self.prepare_fishing_period()
        elif postcommit_actions is None:
            raise ValueError("外部钓鱼事务必须登记提交后动作")
        reports = {"_automatic": automatic}
        with (self.user_repo.write_transaction() if owns_transaction else nullcontext(conn)) as active:
            user = self.user_repo.get_by_id(user_id, conn=active)
            if not user:
                return {"success": False, "message": "找不到玩家资料，请确认已注册，无法钓鱼。"}
            if cooldown_seconds is not None and user.last_fishing_time:
                remaining = cooldown_seconds - (get_now() - as_game_time(user.last_fishing_time)).total_seconds()
                if remaining > 0:
                    return {"success": False, "message": f"⏳ 你还需要等待 {math.ceil(remaining)} 秒才能再次钓鱼。"}
            before = copy(user)
            result = self._go_fish_in_transaction(user, active, reports, requested_bait_id=bait_id)
            reports.pop("_automatic", None)
            self.user_repo.settle_fishing(active, before, user, caught=bool(result.get("success")))
            if (getattr(self.user_repo, "bait_stats_enabled", False) is True
                    and result.get("cast_paid") is not None and not (user.is_ai or user.is_system)):
                self.user_repo.record_bait_cast(active, user, result, automatic)
        if owns_transaction:
            self.user_repo.record_balance_statistics(user_id, user.coins - before.coins, source="fishing")
            if reports:
                self._record_fishing_statistics(**reports)
        elif reports:
            postcommit_actions.append(partial(self._record_fishing_statistics, **reports))
        return result

    def prepare_fishing_period(self):
        """进入钓鱼或钓鱼道具事务前检查鱼池周期。"""
        self._reset_rare_fish_pool_quota()

    def _select_cast_bait(self, user, requested_id, rod_rarity, rare_chance, zone, now, conn):
        """点名只作用于本竿，常用选择则开启背包鱼饵的顺序续用。"""
        if requested_id is None and user.current_bait_id is None:
            return None, 0, False, None

        stock = self.inventory_repo.get_user_bait_inventory(user.user_id, conn=conn)
        active_id = getattr(user, "active_timed_bait_id", None)
        started_at = as_game_time(user.bait_start_time)
        bait_ids = {requested_id} if requested_id is not None else set(stock)
        if requested_id is None and active_id is not None:
            bait_ids.add(active_id)

        preferences = []
        for bait_id in bait_ids:
            template = self.item_template_repo.get_bait_by_id(bait_id)
            if not template or (requested_id is None and template.manual_only):
                continue
            active = (
                bait_id == active_id and started_at is not None and template.is_consumable
                and template.duration_minutes > 0
                and now < started_at + timedelta(minutes=template.duration_minutes)
            )
            quantity = stock.get(bait_id, 0)
            if quantity > 0 or active:
                preferences.append((template, quantity, active))

        fallback_id = getattr(user, "fallback_bait_id", None)
        lure_priority = {"大师拟饵": 0, "亮片拟饵": 1}
        preferences.sort(key=lambda entry: (
            not entry[0].is_consumable, not entry[2],
            2 if entry[0].is_consumable else lure_priority.get(entry[0].name, 2),
            entry[0].bait_id != user.current_bait_id, entry[0].bait_id != fallback_id,
            entry[0].rarity, entry[0].bait_id,
        ))
        quota = zone.rare_fish_quota_per_cycle
        caught = zone.rare_fish_caught_this_cycle
        if quota is None:
            quota = zone.daily_rare_fish_quota
        if caught is None:
            caught = zone.rare_fish_caught_today
        for template, quantity, active in preferences:
            if template.required_rod_rarity > rod_rarity:
                if requested_id is not None:
                    return None, 0, False, f"【{template.name}】需装备至少 {template.required_rod_rarity} 星鱼竿。"
                continue
            if template.requires_rare_quota:
                if caught >= quota:
                    if requested_id is not None:
                        return None, 0, False, f"本区稀有配额已用完，已保留【{template.name}】。"
                    continue
                distribution = self.fishing_zone_service.get_strategy(zone.id).get_fish_rarity_distribution(user)
                candidates = self._get_zone_fish_candidates(zone, now)
                if (rare_chance >= 0.8
                        or not any(candidates.get(star) and weight > 0
                                   for star, weight in enumerate(distribution[:3], 1))
                        or not any(candidates.get(star) and weight > 0
                                   for star, weight in enumerate(distribution[3:5], 4))):
                    if requested_id is not None:
                        return None, 0, False, f"当前鱼区或配装已无法提高四至五星鱼出率，已保留【{template.name}】。"
                    continue
            return template, quantity, active, None

        error = "没有可用的这款鱼饵，请用 /鱼饵 查看库存。" if requested_id is not None else None
        return None, 0, False, error

    def _go_fish_in_transaction(self, user, conn, reports, *, requested_bait_id=None):
        user_id = user.user_id
        # 1. 检查成本（从区域配置中读取）
        zone = self.inventory_repo.get_zone_by_id(user.fishing_zone_id, conn=conn)
        if not zone:
            return {"success": False, "message": "钓鱼区域不存在"}
        
        now = get_now()
        fest_service = getattr(self, "festival_event_service", None)
        reason, message = check_zone_availability(zone, now, fest_service)
        if reason:
            if reason in ("expired", "festival_closed"):
                user.fishing_zone_id = 1
                first_zone = self.inventory_repo.get_zone_by_id(1, conn=conn)
                first_zone_name = first_zone.name if first_zone else "初始区域"
                message += f"，已自动传送回{first_zone_name}"
            elif reason == "inactive":
                message = "该钓鱼区域被浓雾隐匿了，暂时无法进入"
            return {"success": False, "message": message}

        fishing_cost = zone.fishing_cost
        hextech_card = self._get_selected_hextech_card(user_id)
        hextech_effects = self._get_hextech_effects(hextech_card)
        hextech_tier = (hextech_card or {}).get("tier", "silver")
        if hextech_tier not in ("silver", "gold", "prismatic"):
            hextech_tier = "silver"
        hextech_balance_version = self._hextech_balance_version(hextech_card)
        fate_choice = None
        if any(effect.get("id") == "P07" for effect in hextech_effects):
            fate_choice = random.choice(("refund", "price", "quality"))

        fishing_cost_paid, _ = self._hextech_payment(
            fishing_cost, hextech_effects, hextech_tier, hextech_balance_version
        )
        if not user.can_afford(fishing_cost_paid):
            return {"success": False, "message": f"金币不足，需要 {fishing_cost_paid} 金币。"}

        metrics = {"casts": 1, "discount": fishing_cost - fishing_cost_paid}
        contributions = {}
        premium_context = {"paid": fishing_cost_paid, "cost": fishing_cost}

        def record_cast(caught, refund, premium):
            if not hextech_card or getattr(getattr(self, "hextech_service", None),
                                           "stats_enabled", False) is not True:
                return
            from .hextech_stats_service import record, fishing_parts
            metrics.update(low=int(caught and fish_template.rarity <= 3),
                           fate=int(fate_choice == "refund"), caught=int(caught), empty=int(not caught), refund=refund,
                           expected=premium_context.get("expected", 0),
                           condition=premium_context.get("condition", 0),
                           premium=int(bool(premium)), retry_hit=int(caught and "retry" in metrics))
            record(self, conn, user.user_id, "fishing", metrics, card=hextech_card,
                   event=user.last_fishing_time.isoformat(timespec="microseconds"),
                   zone=zone.id, mode="自动" if reports.get("_automatic") else "手动",
                   parts=fishing_parts(hextech_card, metrics, contributions))

        bait_preserve_chance = self._hextech_independent_chance(hextech_effects, "bait_preserve_chance")

        # 2. 计算各种加成和修正值
        base_success_rate = 0.7 # 基础成功率70%
        quality_modifier = 1.0 # 品质加成
        quantity_modifier = 1.0 # 数量加成
        rare_chance = 0.0 # 稀有鱼出现几率
        coins_chance = 0.0 # 增加同稀有度高金币出现几率
        equipment_reroll_chance = 0.0
        festival_coins_multiplier = 1.0

        # 叠加当前生效节日活动的加成
        if fest_service is not None:
            try:
                fest_mults = fest_service.get_active_multipliers(zone.id, now)
                rare_chance += float(fest_mults.get("rarity_boost", 0.0))
                festival_coins_multiplier = float(fest_mults.get("coins_multiplier", 1.0) or 1.0)
            except Exception as e:
                logger.warning(f"[FishingService] 读取节日活动倍率失败: {e}")

        # --- 新增：应用 Buff 效果 ---
        active_buffs = self.buff_repo.get_all_active_by_user(user_id)
        for buff in active_buffs:
            if buff.buff_type == "RARE_FISH_BOOST":
                try:
                    payload = json.loads(buff.payload) if buff.payload else {}
                    multiplier = payload.get("multiplier", 1.0)
                    # 这里的实现是直接增加到 rare_chance
                    # 注意：如果基础值是0，乘法无意义，所以用加法或更复杂的逻辑
                    # 假设 payload 的 multiplier 是一个额外的概率加成
                    rare_chance += multiplier
                    logger.info(
                        f"用户 {user_id} 的 RARE_FISH_BOOST 生效，稀有几率增加 {multiplier}"
                    )
                except (json.JSONDecodeError, TypeError):
                    logger.error(f"解析 buff payload 失败: {buff.payload}")
        # --- Buff 应用结束 ---

        logger.debug(
            f"当前钓鱼概率： base_success_rate={base_success_rate}, quality_modifier={quality_modifier}, quantity_modifier={quantity_modifier}, rare_chance={rare_chance}, coins_chance={coins_chance}"
        )
        # 获取装备鱼竿并应用加成
        equipped_rod_instance = self.inventory_repo.get_user_equipped_rod(user.user_id, conn=conn)
        rod_template = None
        if equipped_rod_instance:
            rod_template = self.item_template_repo.get_rod_by_id(equipped_rod_instance.rod_id)
            if rod_template:
                quality_modifier *= calculate_after_refine(rod_template.bonus_fish_quality_modifier, refine_level= equipped_rod_instance.refine_level, rarity=rod_template.rarity)
                quantity_modifier *= calculate_after_refine(rod_template.bonus_fish_quantity_modifier, refine_level= equipped_rod_instance.refine_level, rarity=rod_template.rarity)
                rare_chance += calculate_after_refine(rod_template.bonus_rare_fish_chance, refine_level= equipped_rod_instance.refine_level, rarity=rod_template.rarity)
                equipment_reroll_chance = max(0.0, min(1.0, float(getattr(rod_template, "bonus_species_reroll_chance", 0.0) or 0.0)))
        logger.debug(f"装备鱼竿加成后： quality_modifier={quality_modifier}, quantity_modifier={quantity_modifier}, rare_chance={rare_chance}")
        # 获取装备饰品并应用加成
        equipped_accessory_instance = self.inventory_repo.get_user_equipped_accessory(user.user_id, conn=conn)
        if equipped_accessory_instance:
            acc_template = self.item_template_repo.get_accessory_by_id(equipped_accessory_instance.accessory_id)
            if acc_template:
                quality_modifier *= calculate_after_refine(acc_template.bonus_fish_quality_modifier, refine_level= equipped_accessory_instance.refine_level, rarity=acc_template.rarity)
                quantity_modifier *= calculate_after_refine(acc_template.bonus_fish_quantity_modifier, refine_level= equipped_accessory_instance.refine_level, rarity=acc_template.rarity)
                rare_chance += calculate_after_refine(acc_template.bonus_rare_fish_chance, refine_level= equipped_accessory_instance.refine_level, rarity=acc_template.rarity)
                coins_chance += calculate_after_refine(acc_template.bonus_coin_modifier, refine_level= equipped_accessory_instance.refine_level, rarity=acc_template.rarity) - 1
                acc_reroll = max(0.0, min(1.0, float(getattr(acc_template, "bonus_species_reroll_chance", 0.0) or 0.0)))
                equipment_reroll_chance = 1.0 - (1.0 - equipment_reroll_chance) * (1.0 - acc_reroll)
        logger.debug(f"装备饰品加成后： quality_modifier={quality_modifier}, quantity_modifier={quantity_modifier}, rare_chance={rare_chance}, coins_chance={coins_chance}")
        # 先收集配装和猫咪加成，避免在稀有权重已到上限时消耗活虾。
        try:
            cat_service: Any = getattr(self, "cat_service", None)
            if cat_service:
                cat_bonus = cat_service.calculate_cat_fishing_bonus(user_id)
                rare_chance += cat_bonus.get("rare_bonus", 0.0)
                coins_chance += cat_bonus.get("coin_bonus", 0.0)
        except Exception as e:
            logger.error(f"获取猫咪加成失败: {e}")

        rod_rarity = rod_template.rarity if rod_template else 0
        bait_template, bait_quantity, active_timed_bait, bait_error = self._select_cast_bait(
            user, requested_bait_id, rod_rarity, rare_chance, zone, now, conn,
        )
        if bait_error:
            return {"success": False, "message": bait_error}

        user.coins -= fishing_cost_paid
        garbage_reduction_modifier = None
        bait_value_bonus = 0.0
        if bait_template:
            quantity_modifier *= bait_template.quantity_modifier
            rare_chance += bait_template.rare_chance_modifier
            base_success_rate += bait_template.success_rate_modifier
            garbage_reduction_modifier = bait_template.garbage_reduction_modifier
            bait_value_bonus = bait_template.value_modifier - 1

        def settle_bait(caught):
            if not bait_template:
                return None
            starts_timed_bait = (
                caught and requested_bait_id is None
                and bait_template.is_consumable and bait_template.duration_minutes > 0
                and not active_timed_bait
            )
            consumed = int(
                caught and bait_template.is_consumable and not active_timed_bait
                and (bait_preserve_chance <= 0 or random.random() >= bait_preserve_chance)
            )
            if consumed:
                self.inventory_repo.update_bait_quantity(
                    user_id, bait_template.bait_id, -1, conn=conn,
                )
                metrics["bait"] = 1
            if starts_timed_bait:
                user.active_timed_bait_id = bait_template.bait_id
                user.bait_start_time = now
            return {
                "bait_id": bait_template.bait_id,
                "name": bait_template.name,
                "remaining": bait_quantity - consumed,
                "consumed": consumed,
                "reusable": not bait_template.is_consumable,
                "timed": starts_timed_bait or active_timed_bait,
            }

        # 3. 判断是否成功钓到。免费重试最多一次，不会递归触发自己。
        did_catch = random.random() < base_success_rate
        if not did_catch:
            retry_chance = self._hextech_independent_chance(hextech_effects, "empty_retry_chance")
            if retry_chance > 0 and random.random() < retry_chance:
                metrics["retry"] = 1
                did_catch = random.random() < base_success_rate

        if not did_catch:
            # 失败逻辑
            refund_fraction = min(1.0, max(0.0, self._hextech_sum(hextech_effects, "empty_refund")))
            if fate_choice == "refund":
                refund_fraction += self._hextech_sum(hextech_effects, "fate_refund")
            proposed_refund = int(math.ceil(fishing_cost_paid * min(1.0, max(0.0, refund_fraction))))
            refund = self._hextech_refund_amount(
                proposed_refund, fishing_cost, fishing_cost_paid,
                hextech_tier, hextech_balance_version,
            )
            user.coins += refund
            user.last_fishing_time = get_now()
            premium_reward = self._evaluate_hextech_premium(
                user, hextech_effects, condition_type="empty",
                context=premium_context, conn=conn,
            )
            bait_result = settle_bait(False)
            record_cast(False, refund, premium_reward)
            result = {"success": False, "message": "💨 什么都没钓到...", "bait": bait_result,
                      "cast_paid": fishing_cost_paid - refund}
            if refund:
                result["refund"] = refund
            if premium_reward:
                result["hextech_premium_reward"] = premium_reward["amount"]
                result["hextech_premium_effect_id"] = premium_reward["effect_id"]
                result["hextech_premium_message"] = "💎 海克斯惊喜：获得1点高级货币！"
                result["message"] += "\n💎 海克斯惊喜：获得1点高级货币！"
            return result

        # 4. 成功，先构造严格受当前区域鱼种与星级概率约束的鱼池。
        strategy = self.fishing_zone_service.get_strategy(user.fishing_zone_id)
        full_distribution = strategy.get_fish_rarity_distribution(user)
        zone = self.inventory_repo.get_zone_by_id(user.fishing_zone_id, conn=conn)
        candidates_by_rarity = self._get_zone_fish_candidates(zone, now)
        fest_weight_multipliers: Dict[int, float] = {}
        if fest_service is not None:
            try:
                fest_weight_multipliers = fest_service.get_zone_global_drop_injections(zone.id, now)
            except Exception:
                fest_weight_multipliers = {}
        festival_strict = bool(fest_weight_multipliers)
        if fest_service is not None and not festival_strict:
            for fish_id in (getattr(zone, "specific_fish_ids", None) or []):
                fish = self.item_template_repo.get_fish_by_id(fish_id)
                if fish and getattr(fish, "is_event_only", False):
                    festival_strict = True
                    break

        overflow_enabled = self.config.get("fishing", {}).get("overflow_breakthrough_enabled", False)
        if hextech_card or overflow_enabled or festival_strict:
            eligible_rarities = sorted(
                rarity for rarity in candidates_by_rarity
                if rarity <= len(full_distribution) and full_distribution[rarity - 1] > 0
            )
        else:
            # Without a selected card, retain the legacy distribution and its
            # repository fallback behavior exactly.
            eligible_rarities = [rarity for rarity, weight in enumerate(full_distribution, 1) if weight > 0]
        if not eligible_rarities:
            refund = fishing_cost_paid
            user.coins += refund
            user.last_fishing_time = get_now()
            return {"success": False, "message": "错误：当前区域没有可钓的鱼，已退还钓鱼费用。"}

        full_distribution = self._normalize_fish_distribution(full_distribution, eligible_rarities)
        rare_rarities = [rarity for rarity in eligible_rarities if rarity >= 4]
        high_rarities = rare_rarities[-2:]
        top_rarity = max(eligible_rarities)

        quota = zone.rare_fish_quota_per_cycle if zone.rare_fish_quota_per_cycle is not None else zone.daily_rare_fish_quota
        caught = zone.rare_fish_caught_this_cycle if zone.rare_fish_caught_this_cycle is not None else zone.rare_fish_caught_today
        quota_exhausted = caught >= quota
        quota_breakthrough = False
        hextech_breakthrough = False
        hextech_break_probability = 0.0
        if quota_exhausted and rare_rarities and hextech_card:
            if hextech_balance_version >= 2:
                base_break, normal_cap, boosted_cap = {
                    "silver": (0.01, 0.015, 0.025),
                    "gold": (0.02, 0.03, 0.045),
                    "prismatic": (0.03, 0.045, 0.07),
                }[hextech_tier]
            else:
                base_break, normal_cap, boosted_cap = {
                    "silver": (0.015, 0.02, 0.04),
                    "gold": (0.03, 0.04, 0.07),
                    "prismatic": (0.05, 0.07, 0.11),
                }[hextech_tier]
            break_bonus = max(self._hextech_values(hextech_effects, "break_bonus") or [0.0])
            extra_quality = self._hextech_independent_chance(hextech_effects, "quality_extra_chance")
            if fate_choice == "quality":
                extra_quality = 1.0 - (1.0 - extra_quality) * (1.0 - self._hextech_sum(hextech_effects, "fate_quality_chance"))
            rare_quality = self._hextech_independent_chance(hextech_effects, "rare_quality_chance")
            extra_quality = 1.0 - (1.0 - extra_quality) * (1.0 - rare_quality)
            quality_base = self._quality_chance_from_modifier(
                quality_modifier, min(0.35, self.config.get("quality_bonus_max_chance", 0.35))
            )
            expected_quality = self._hextech_combined_quality_chance(
                quality_base, extra_quality, hextech_balance_version
            )
            break_limit = boosted_cap if break_bonus > 0 else normal_cap
            break_probability = min(break_limit, (base_break + break_bonus) * (1.0 + expected_quality))
            hextech_break_probability = break_probability

        if quota_exhausted and rare_rarities:
            # A breakthrough can only restore actual, positive-weight zone candidates.
            has_real_rare = any(r in candidates_by_rarity for r in rare_rarities)
            overflow_probability = self._overflow_breakthrough_chance(rare_chance, quality_modifier) if overflow_enabled and has_real_rare else 0.0
            combined = min(0.15, 1.0 - (1.0 - hextech_break_probability) * (1.0 - overflow_probability))
            if combined > 0:
                roll = random.random()
                hextech_breakthrough = roll < hextech_break_probability
                quota_breakthrough = roll < combined
                logger.debug("鱼池突破: 海克斯概率=%.4f 溢出概率=%.4f 合并概率=%.4f 成功=%s",
                             hextech_break_probability, overflow_probability, combined, quota_breakthrough)

        allowed_rarities = set(eligible_rarities)
        if quota_exhausted and not quota_breakthrough:
            allowed_rarities.difference_update(rare_rarities)
        rarity_distribution = self._normalize_fish_distribution(full_distribution, allowed_rarities)
        if sum(rarity_distribution) <= 0:
            refund = fishing_cost_paid
            user.coins += refund
            user.last_fishing_time = get_now()
            return {"success": False, "message": "稀有鱼配额已用完，当前鱼池没有可钓鱼种，已退还钓鱼费用。"}

        # 先沿用现有装备/鱼饵加成，再叠加海克斯动态 R/T 权重。
        adjusted_distribution = self._apply_rare_chance_to_distribution(
            rarity_distribution, rare_chance
        ) if rare_chance > 0 else rarity_distribution
        rare_transfer = self._hextech_sum(hextech_effects, "rare_transfer")
        if rare_transfer > 0:
            adjusted_distribution = self._transfer_weight_to_rarities(
                adjusted_distribution, rare_rarities, rare_transfer
            )
        strengths = [
            effect
            for effect in hextech_effects
            if (effect.get("id") in ("C14", "S04", "G03", "P09")
                or (effect.get("id") == "P02" and hextech_breakthrough))
            and isinstance((effect.get("params") or {}).get("high_weight_strength", 0.5), (int, float))
        ]
        if strengths and high_rarities:
            multiplier = 1.0
            for effect in strengths:
                params = effect.get("params") or {}
                multiplier *= high_weight_multiplier(
                    effect.get("tier", hextech_tier), params.get("high_weight_strength", 0.5), top_rarity,
                    balance_version=hextech_balance_version,
                    strength_scale=params.get("strength_scale", 1.0),
                )
            adjusted_distribution = self._multiply_rarity_weights(
                adjusted_distribution, high_rarities, multiplier
            )

        positive_indices = [index for index, weight in enumerate(adjusted_distribution) if weight > 0]
        if not positive_indices:
            user.coins += fishing_cost_paid
            user.last_fishing_time = get_now()
            return {"success": False, "message": "当前鱼池没有可钓鱼种，已退还钓鱼费用。"}
        rarity_index = random.choices(
            positive_indices,
            weights=[adjusted_distribution[index] for index in positive_indices],
            k=1,
        )[0]
        rarity = rarity_index + 1

        # 升星只到鱼池内下一个真实可抽星级；配额耗尽且突破失败时不能升入 R。
        upgrade_effects = [effect for effect in hextech_effects
                           if effect.get("id") in ("C15", "S05", "G04", "P03")]
        was_upgraded = False
        if upgrade_effects:
            target_rarity = next((candidate for candidate in eligible_rarities if candidate > rarity), None)
            if target_rarity is not None and not (quota_exhausted and not quota_breakthrough and target_rarity >= 4):
                strength = float((upgrade_effects[0].get("params") or {}).get("upgrade_strength", 0.5))
                if random.random() < upgrade_chance(
                    upgrade_effects[0].get("tier", hextech_tier), strength, target_rarity,
                    balance_version=hextech_balance_version,
                    strength_scale=(upgrade_effects[0].get("params") or {}).get("strength_scale", 1.0),
                ):
                    rarity = target_rarity
                    was_upgraded = True

        fish_candidates = candidates_by_rarity.get(rarity, [])
        if hextech_card or festival_strict:
            fish_template = self.fish_weight_service.choose_fish(
                fish_candidates, coins_chance, weight_multipliers=fest_weight_multipliers
            )
        else:
            fish_template = self._get_fish_template(
                rarity, zone, coins_chance, weight_multipliers=fest_weight_multipliers
            )
        if not fish_template:
            user.coins += fishing_cost_paid
            user.last_fishing_time = get_now()
            return {"success": False, "message": "错误：当前条件下没有可钓的鱼，已退还钓鱼费用。"}

        # 原有垃圾鱼保护仍可换鱼，但只在当前区域有效候选和本竿可用星级中重抽。
        if garbage_reduction_modifier is not None and fish_template.base_value < 5 and getattr(fish_template, "sell_currency", "coins") == "coins":
            if random.random() < garbage_reduction_modifier:
                new_indices = [index for index, weight in enumerate(rarity_distribution) if weight > 0]
                if new_indices:
                    new_index = random.choices(
                        new_indices,
                        weights=[rarity_distribution[index] for index in new_indices],
                        k=1,
                    )[0]
                    new_fish = (self.fish_weight_service.choose_fish(
                        candidates_by_rarity.get(new_index + 1, []),
                        coins_chance,
                        weight_multipliers=fest_weight_multipliers,
                    ) if (hextech_card or festival_strict) else self._get_fish_template(
                        new_index + 1, zone, coins_chance, weight_multipliers=fest_weight_multipliers
                    ))
                    if new_fish:
                        fish_template = new_fish

        # Species filters share a single same-star reroll budget per cast.
        fish_candidates = candidates_by_rarity.get(fish_template.rarity, [])
        if (hextech_card or equipment_reroll_chance > 0) and len(fish_candidates) > 1:
            low_reroll = self._hextech_independent_chance(hextech_effects, "low_value_reroll_chance")
            preferred_reroll = self._hextech_independent_chance(hextech_effects, "species_reroll_chance")
            sorted_values = sorted(int(fish.base_value) for fish in fish_candidates)
            lower_quartile = sorted_values[max(0, int(math.ceil(len(sorted_values) * 0.25)) - 1)]
            low_value_candidate = fish_template.base_value <= lower_quartile
            reroll_chance = max(low_reroll if low_value_candidate else 0.0, preferred_reroll)
            reroll_chance = 1.0 - (1.0 - reroll_chance) * (1.0 - equipment_reroll_chance)
            reroll_roll = random.random() if reroll_chance > 0 else 1.0
            if reroll_roll < reroll_chance:
                if reroll_roll >= equipment_reroll_chance:
                    metrics["reroll"] = 1
                    metrics["low_reroll"] = int(low_value_candidate and low_reroll > preferred_reroll)
                alternatives = [fish for fish in fish_candidates if fish.fish_id != fish_template.fish_id]
                alternate = self.fish_weight_service.choose_fish(
                    alternatives, coins_chance, weight_multipliers=fest_weight_multipliers
                )
                if alternate and alternate.base_value > fish_template.base_value:
                    fish_template = alternate

        # 计算最终属性
        weight = random.randint(fish_template.min_weight, fish_template.max_weight)
        raw_weight = weight
        value = fish_template.base_value

        # 4.2 按品质加成给予额外品质（重量/价值）奖励
        # 品质加成来自：鱼竿 × 饰品 × 鱼饵（乘法累积）
        # 使用对数压缩避免概率过高，保持高品质鱼的稀有性
        quality_base_chance = self._quality_chance_from_modifier(
            quality_modifier,
            min(0.35, self.config.get("quality_bonus_max_chance", 0.35))
            if hextech_card else self.config.get("quality_bonus_max_chance", 0.35),
        )
        quality_bonus = False
        if hextech_card:
            extra_quality_chance = self._hextech_independent_chance(hextech_effects, "quality_extra_chance")
            if fate_choice == "quality":
                fate_quality = min(1.0, self._hextech_sum(hextech_effects, "fate_quality_chance"))
                extra_quality_chance = 1.0 - (1.0 - extra_quality_chance) * (1.0 - fate_quality)
            if fish_template.rarity in rare_rarities:
                rare_quality = self._hextech_independent_chance(hextech_effects, "rare_quality_chance")
                extra_quality_chance = 1.0 - (1.0 - extra_quality_chance) * (1.0 - rare_quality)
            final_quality_chance = self._hextech_combined_quality_chance(
                quality_base_chance, extra_quality_chance, hextech_balance_version
            )
            quality_roll = random.random()
            quality_bonus = quality_roll <= final_quality_chance
            if quality_bonus and quality_roll > quality_base_chance:
                metrics["quality"] = 1
                metrics["quality_fate"] = int(fate_choice == "quality")
                metrics["quality_rare"] = int(fish_template.rarity in rare_rarities)
        elif quality_modifier > 1.0:
            quality_bonus = random.random() <= quality_base_chance
        quality_level = 0  # 默认普通品质
        if quality_bonus:
            extra_weight = random.randint(fish_template.min_weight, fish_template.max_weight)
            weight += extra_weight
            # 标记为高品质鱼，价值在出售时按2倍计算
            quality_level = 1

        # 4.3 按数量加成决定额外渔获数量
        total_catches = 1
        if quantity_modifier > 1.0:
            # 整数部分-1 为保证的额外数量；小数部分为额外+1的概率
            guaranteed_extra = max(0, int(quantity_modifier) - 1)
            total_catches += guaranteed_extra
            fractional = quantity_modifier - int(quantity_modifier)
            if fractional > 0 and random.random() < fractional:
                total_catches += 1

        # 4.4 计算结算单价快照（区分金币鱼与高级货币鱼）
        sell_currency = str(getattr(fish_template, "sell_currency", "coins") or "coins").strip().lower()
        bait_value_added = 0
        if sell_currency == "premium":
            # 高级货币鱼：仅受高品质翻倍影响，不叠加金币倍率、海克斯金币加成与金币价值保底，防止高级货币通胀
            final_unit_value = int(calculate_fish_unit_value(fish_template.base_value, quality_level))
            final_total_value = final_unit_value * total_catches
        else:
            sell_currency = "coins"
            base_unit_value = calculate_fish_unit_value(
                fish_template.base_value, quality_level, coins_chance + bait_value_bonus,
            )
            lucky_triggered_ids = set()
            for effect in hextech_effects:
                effect_id = effect.get("id")
                if effect_id in ("C11", "G05"):
                    chance = float((effect.get("params") or {}).get("lucky_chance", 0))
                    if chance > 0 and random.random() < chance:
                        lucky_triggered_ids.add(effect_id)
            hextech_price_bonus = self._hextech_price_bonus(
                hextech_effects,
                fish_template.rarity,
                quality_level,
                raw_weight,
                fish_template,
                rare_rarities,
                high_rarities,
                top_rarity,
                was_upgraded,
                hextech_breakthrough,
                lucky_triggered_ids,
                fate_choice,
                tier=hextech_tier, contributions=contributions,
                balance_version=hextech_balance_version,
            )
            final_unit_value = int(math.ceil(base_unit_value * (1.0 + hextech_price_bonus)))
            if festival_coins_multiplier > 0 and abs(festival_coins_multiplier - 1.0) > 1e-6:
                final_unit_value = int(math.ceil(final_unit_value * festival_coins_multiplier))

            # 数量加成结算后计算本竿总价值保底
            final_total_value = final_unit_value * total_catches
            baseline = base_unit_value
            if festival_coins_multiplier > 0 and abs(festival_coins_multiplier - 1.0) > 1e-6:
                baseline = math.ceil(baseline * festival_coins_multiplier)
            metrics.update(price=final_total_value - baseline * total_catches,
                           cap=int(sum(contributions.values()) > hextech_price_bonus + 1e-10))
            before_floor = final_total_value
            floor_multiple = max(self._hextech_values(hextech_effects, "value_floor_multiple") or [0.0])
            minimum_total = 0
            if fish_template.rarity <= 3 and floor_multiple > 0:
                minimum_total = int(math.ceil(fishing_cost * floor_multiple))
                if final_total_value < minimum_total:
                    final_unit_value = int(math.ceil(minimum_total / total_catches))
                    final_total_value = final_unit_value * total_catches

            metrics["floor"] = final_total_value - before_floor
            if bait_value_bonus:
                unbaited_unit = calculate_fish_unit_value(fish_template.base_value, quality_level, coins_chance)
                unbaited_unit = math.ceil(unbaited_unit * (1.0 + hextech_price_bonus))
                if festival_coins_multiplier > 0 and abs(festival_coins_multiplier - 1.0) > 1e-6:
                    unbaited_unit = math.ceil(unbaited_unit * festival_coins_multiplier)
                unbaited_total = max(unbaited_unit, math.ceil(minimum_total / total_catches)) * total_catches
                if bait_template.value_bonus_cap is not None:
                    final_total_value = min(
                        final_total_value,
                        unbaited_total + bait_template.value_bonus_cap // total_catches * total_catches,
                    )
                    final_unit_value = final_total_value // total_catches
                bait_value_added = final_total_value - unbaited_total

        refund_fraction = 0.0
        if fish_template.rarity <= 3:
            refund_fraction += self._hextech_sum(hextech_effects, "low_fish_refund")
            refund_fraction += self._hextech_sum(hextech_effects, "ordinary_refund")
        if fate_choice == "refund":
            refund_fraction += self._hextech_sum(hextech_effects, "fate_refund")
        proposed_refund = int(math.ceil(fishing_cost_paid * min(1.0, max(0.0, refund_fraction))))
        refund = self._hextech_refund_amount(
            proposed_refund, fishing_cost, fishing_cost_paid,
            hextech_tier, hextech_balance_version,
        )
        user.coins += refund

        # 5. 处理鱼塘容量（在确定总渔获量后）
        user_fish_inventory = self.inventory_repo.get_fish_inventory(user.user_id, conn=conn)
        current_fish_count = sum(item.quantity for item in user_fish_inventory)
        
        # 计算放入新鱼后是否会溢出，以及溢出多少
        overflow_amount = (current_fish_count + total_catches) - user.fish_pond_capacity

        if overflow_amount > 0:
            # 鱼塘空间不足，需要移除 `overflow_amount` 条鱼
            # 采用循环随机移除的策略，确保腾出足够空间
            for _ in range(overflow_amount):
                # 每次循环都重新获取一次库存，防止某个种类的鱼被移除完
                current_inventory_for_removal = self.inventory_repo.get_fish_inventory(user.user_id, conn=conn)
                if not current_inventory_for_removal:
                    break # 如果鱼塘已经空了，就停止移除
                
                # 随机选择一个鱼种（堆叠）来移除
                random_fish_stack = random.choice(current_inventory_for_removal)
                self.inventory_repo.update_fish_quantity(
                    user.user_id,
                    random_fish_stack.fish_id,
                    -1,
                    random_fish_stack.quality_level,
                    random_fish_stack.unit_value,
                    conn=conn,
                )

        if fish_template.rarity >= 4:
            # 如果是4星及以上稀有鱼，增加用户的稀有鱼捕获计数
            zone = self.inventory_repo.get_zone_by_id(user.fishing_zone_id, conn=conn)
            if zone:
                if zone.rare_fish_caught_this_cycle is not None:
                    zone.rare_fish_caught_this_cycle += total_catches
                else:
                    zone.rare_fish_caught_this_cycle = zone.rare_fish_caught_today + total_catches
                zone.rare_fish_caught_today = zone.rare_fish_caught_this_cycle  # 同步旧字段
                self.inventory_repo.update_fishing_zone(zone, conn=conn)

        # 6. 更新数据库
        self.inventory_repo.add_fish_to_inventory(
            user.user_id,
            fish_template.fish_id,
            quantity=total_catches,
            quality_level=quality_level,
            unit_value=final_unit_value,
            conn=conn,
        )

        # 更新用户统计数据
        user.total_fishing_count += total_catches
        user.total_weight_caught += weight
        # 仅当鱼结算货币为金币时累加 total_coins_earned
        if sell_currency == "coins":
            user.total_coins_earned += final_total_value
        user.last_fishing_time = get_now()
        
        # 处理装备耐久度消耗
        equipment_broken_messages = []
        rod_preserve_chance = self._hextech_independent_chance(hextech_effects, "rod_preserve_chance")

        # 判断用户的鱼竿是否存在并处理耐久度
        if user.equipped_rod_instance_id:
            rod_instance = self.inventory_repo.get_user_rod_instance_by_id(user.user_id, user.equipped_rod_instance_id, conn=conn)
            if not rod_instance:
                user.equipped_rod_instance_id = None
            else:
                # 减少鱼竿耐久度（仅当为有限耐久时）
                if rod_instance.current_durability is not None and rod_instance.current_durability > 0:
                    if rod_preserve_chance <= 0 or random.random() >= rod_preserve_chance:
                        rod_instance.current_durability -= 1
                        self.inventory_repo.update_rod_instance(rod_instance, conn=conn)
                    else:
                        metrics["rod"] = 1

                # 无论是刚减为0，还是之前就是0，都进行一次破损检查与卸下，保证一致性
                if rod_instance.current_durability is not None and rod_instance.current_durability <= 0:
                    # 鱼竿损坏，自动卸下（同步 user 与实例 is_equipped 状态）
                    user.equipped_rod_instance_id = None
                    # 统一使用仓储方法重置装备状态，避免前端/状态页不一致
                    self.inventory_repo.set_equipment_status(
                        user.user_id,
                        rod_instance_id=None,
                        accessory_instance_id=user.equipped_accessory_instance_id,
                        conn=conn,
                    )
                    rod_template = self.item_template_repo.get_rod_by_id(rod_instance.rod_id)
                    rod_name = rod_template.name if rod_template else "鱼竿"
                    equipment_broken_messages.append(f"⚠️ 你的{rod_name}已损坏，自动卸下！")
        
        # 判断用户的饰品是否存在（饰品暂时不消耗耐久度）
        if user.equipped_accessory_instance_id:
            accessory_instance = self.inventory_repo.get_user_accessory_instance_by_id(user.user_id, user.equipped_accessory_instance_id, conn=conn)
            if not accessory_instance:
                user.equipped_accessory_instance_id = None

        premium_context.update(rarity=fish_template.rarity, quality_level=quality_level,
                               top_rarity=top_rarity)
        premium_reward = self._evaluate_hextech_premium(
            user, hextech_effects, condition_type="caught", context=premium_context, conn=conn)
        metrics.update(upgrade=int(was_upgraded), breakthrough=int(hextech_breakthrough))
        bait_result = settle_bait(True)
        if bait_result:
            bait_result["extra_value"] = bait_value_added
        record_cast(True, refund, premium_reward)

        # 记录日志
        record = FishingRecord(
            record_id=0, # DB自增
            user_id=user.user_id,
            fish_id=fish_template.fish_id,
            weight=weight,
            value=final_unit_value,
            timestamp=user.last_fishing_time,
            rod_instance_id=user.equipped_rod_instance_id,
            accessory_instance_id=user.equipped_accessory_instance_id,
            bait_id=bait_template.bait_id if bait_template else None
        )
        self.log_repo.add_fishing_record(record, conn=conn)

        # 用于后续发奖的计数与本竿捕获一起提交。
        if self.achievement_service:
            self.achievement_service.record_festival_fish_catch(
                user.user_id, fish_id=int(fish_template.fish_id),
                event_tag=getattr(fish_template, "event_tag", None),
                rarity=int(fish_template.rarity), catches=int(total_catches),
                zone_id=int(zone.id), conn=conn,
            )

        reports.update(user_id=user.user_id, fish_template=fish_template,
                       total_catches=total_catches, final_total_value=final_total_value,
                       sell_currency=sell_currency, quality_level=quality_level, coins_chance=coins_chance)

        # 7. 构建成功返回结果
        result = {
            "success": True,
            "fish": {
                "fish_id": fish_template.fish_id,
                "name": fish_template.name,
                "rarity": fish_template.rarity,
                "weight": weight,
                "value": final_total_value,  # 该批鱼的总价值（单位由 sell_currency 决定）
                "unit_value": final_unit_value,
                "sell_currency": sell_currency,
                "is_event_only": bool(getattr(fish_template, "is_event_only", False)),
                "event_tag": getattr(fish_template, "event_tag", None),
                "catches": total_catches,
                "quality_level": quality_level,  # 添加品质等级
                "quality_label": "✨高品质" if quality_level == 1 else "普通"  # 添加品质标签
            },
            "zone_id": zone.id,
            "bait": bait_result,
            "cast_paid": fishing_cost_paid - refund,
        }
        
        if premium_reward:
            result["hextech_premium_reward"] = premium_reward["amount"]
            result["hextech_premium_effect_id"] = premium_reward["effect_id"]
            result["hextech_premium_message"] = "💎 海克斯惊喜：获得1点高级货币！"
            result["message"] = "💎 海克斯惊喜：获得1点高级货币！"

        # 添加装备损坏消息
        if equipment_broken_messages:
            result["equipment_broken_messages"] = equipment_broken_messages
        
        return result

    def _record_fishing_statistics(self, user_id, fish_template, total_catches,
                                   final_total_value, sell_currency, quality_level, coins_chance):
        if self.achievement_service and getattr(self.achievement_service, "_dynamic_achievements", None):
            try:
                self.achievement_service._process_dynamic_achievements_only(user_id)
            except Exception as exc:
                logger.debug(f"[FishingService] 即时检查节日成就失败: {exc}")
        # 记录本次实际钓获数量和鱼的估算价值，供日报/周报聚合。
        if self.statistics_repo:
            try:
                fish_value = final_total_value if sell_currency == "coins" else 0
                self.statistics_repo.add_log(
                    user_id=user_id,
                    action_type="fish",
                    success=True,
                    fish_count=total_catches,
                    coin_amount=fish_value,
                    details={
                        "fish_id": fish_template.fish_id,
                        "fish_name": fish_template.name,
                        "rarity": fish_template.rarity,
                        "quality_level": quality_level,
                        "coins_chance": coins_chance,
                        "sell_currency": sell_currency,
                    },
                )
            except Exception as e:
                logger.warning(f"[统计] 写入钓鱼统计日志失败: {e}")


    def get_user_pokedex(self, user_id: str, event_tag: Optional[str] = None) -> Dict[str, Any]:
        """获取用户的图鉴信息。支持按节日标签 (event_tag) 筛选。"""
        user = self.user_repo.get_by_id(user_id)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        stats = self.log_repo.get_user_fish_stats(user_id) or []
        stats_by_fish_id = {stat.fish_id: stat for stat in stats}
        all_fishes = self.item_template_repo.get_all_fish()

        filter_tag = (event_tag or "").strip()
        active_tags = set()
        fest_service = getattr(self, "festival_event_service", None)
        if fest_service is not None:
            try:
                active_tags = fest_service.get_active_event_tags()
            except Exception:
                active_tags = set()

        if filter_tag:
            # 筛选指定节日标签下的所有鱼类
            target_fishes = [
                f for f in all_fishes if (getattr(f, "event_tag", None) or "").strip() == filter_tag
            ]
        else:
            # 默认图鉴：包含所有常规鱼 + 已解锁的节日限定鱼 + 当前生效活动的节日限定鱼
            target_fishes = [
                f for f in all_fishes
                if (not getattr(f, "is_event_only", False))
                or (f.fish_id in stats_by_fish_id)
                or ((getattr(f, "event_tag", None) or "").strip() in active_tags)
            ]

        all_fish_count = len(target_fishes)
        target_fish_ids = {f.fish_id for f in target_fishes}

        pokedex = []
        for fid, stat in stats_by_fish_id.items():
            if fid not in target_fish_ids:
                continue
            fish_template = self.item_template_repo.get_fish_by_id(stat.fish_id)
            if fish_template:
                pokedex.append({
                    "fish_id": stat.fish_id,
                    "name": fish_template.name,
                    "rarity": fish_template.rarity,
                    "description": fish_template.description,
                    "value": fish_template.base_value,
                    "sell_currency": getattr(fish_template, "sell_currency", "coins"),
                    "is_event_only": bool(getattr(fish_template, "is_event_only", False)),
                    "event_tag": getattr(fish_template, "event_tag", None),
                    "icon_url": fish_template.icon_url,
                    "first_caught_time": stat.first_caught_at,
                    "last_caught_time": stat.last_caught_at,
                    "max_weight": stat.max_weight,
                    "min_weight": stat.min_weight,
                    "total_caught": stat.total_caught,
                    "total_weight": stat.total_weight,
                })
        unlock_fish_count = len(pokedex)
        # 将图鉴按稀有度从大到小排序
        pokedex.sort(key=lambda x: x["rarity"], reverse=True)
        return {
            "success": True,
            "pokedex": pokedex,
            "event_tag": filter_tag or None,
            "total_fish_count": all_fish_count,
            "unlocked_fish_count": unlock_fish_count,
            "unlocked_percentage": (unlock_fish_count / all_fish_count) if all_fish_count > 0 else 0
        }

    def get_user_fish_log(self, user_id: str, limit: int = 10) -> Dict[str, Any]:
        """
        获取用户的钓鱼记录。

        Args:
            user_id: 用户ID。
            limit: 返回记录的数量限制。

        Returns:
            包含钓鱼记录的字典。
        """
        records = self.log_repo.get_fishing_records(user_id, limit)
        # 根据records中的 fish_id 获取鱼类名称 rod_instance_id 和 accessory_instance_id 以及 bait_id 获取鱼竿、饰品、鱼饵信息
        fish_details = []
        for record in records:
            fish_template = self.item_template_repo.get_fish_by_id(record.fish_id)
            bait_template = self.item_template_repo.get_bait_by_id(record.bait_id) if record.bait_id else None

            user_rod = self.inventory_repo.get_user_rod_instance_by_id(user_id, record.rod_instance_id) if record.rod_instance_id else None
            rod_instance = self.item_template_repo.get_rod_by_id(user_rod.rod_id) if user_rod else None
            user_accessory = self.inventory_repo.get_user_accessory_instance_by_id(user_id, record.accessory_instance_id) if record.accessory_instance_id else None
            accessory_instance = self.item_template_repo.get_accessory_by_id(user_accessory.accessory_id) if user_accessory else None

            fish_details.append({
                "fish_name": fish_template.name if fish_template else "未知鱼类",
                "fish_rarity": fish_template.rarity if fish_template else "未知稀有度",
                "fish_weight": record.weight,
                "fish_value": record.value,
                "sell_currency": getattr(fish_template, "sell_currency", "coins") if fish_template else "coins",
                "timestamp": record.timestamp,
                "rod": rod_instance.name if rod_instance else "未装备鱼竿",
                "accessory": accessory_instance.name if accessory_instance else "未装备饰品",
                "bait": bait_template.name if bait_template else "未使用鱼饵",
            })
        return {
            "success": True,
            "records": fish_details
        }

    def get_user_fishing_zones(self, user_id: str) -> Dict[str, Any]:
        """
        获取用户的钓鱼区域信息。

        Args:
            user_id: 用户ID。

        Returns:
            包含钓鱼区域信息的字典。
        """
        user = self.user_repo.get_by_id(user_id)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        fishing_zones = self.inventory_repo.get_all_zones()
        zones_info = []
        fest_service = getattr(self, "festival_event_service", None)
        now = get_now()
        
        for zone in fishing_zones:
            # 获取通行证道具名称
            required_item_name = None
            if zone.requires_pass and zone.required_item_id:
                item_template = self.item_template_repo.get_item_by_id(zone.required_item_id)
                required_item_name = item_template.name if item_template else f"道具编号{zone.required_item_id}"
            
            fest_locked = False
            fest_reason = ""
            if fest_service is not None:
                fest_locked, fest_reason = fest_service.is_zone_locked_by_inactive_event(zone.id, now)

            quota = zone.rare_fish_quota_per_cycle if zone.rare_fish_quota_per_cycle is not None else zone.daily_rare_fish_quota
            caught = zone.rare_fish_caught_this_cycle if zone.rare_fish_caught_this_cycle is not None else zone.rare_fish_caught_today
            zones_info.append({
                "zone_id": zone.id,
                "name": zone.name,
                "description": zone.description,
                "daily_rare_fish_quota": quota,
                "rare_fish_caught_today": caught,
                "rare_fish_quota_per_cycle": quota,
                "rare_fish_caught_this_cycle": caught,
                "rare_fish_quota_last_reset_at": zone.rare_fish_quota_last_reset_at,
                "whether_in_use": zone.id == user.fishing_zone_id,
                "is_active": zone.is_active and not fest_locked,
                "festival_locked": fest_locked,
                "festival_lock_reason": fest_reason,
                "requires_pass": zone.requires_pass,
                "required_item_id": zone.required_item_id,
                "required_item_name": required_item_name,
                "fishing_cost": zone.fishing_cost,
                "available_from": zone.available_from,
                "available_until": zone.available_until,
            })

        return {
            "success": True,
            "zones": zones_info
        }

    def _apply_rare_chance_to_distribution(self, distribution: list, rare_chance: float) -> list:
        """
        应用稀有度加成，调整鱼类稀有度分布权重。
        """
        if len(distribution) < 6:
            return distribution.copy()
        
        TRANSFER_FACTOR = 1.0
        actual_boost = min(rare_chance * TRANSFER_FACTOR, 0.8)
        new_distribution = distribution.copy()
        
        low_star_total = sum(new_distribution[:3])
        mid_high_star_total = sum(new_distribution[3:5])
        
        if mid_high_star_total <= 0 or low_star_total <= 0:
            return new_distribution
        
        transfer_amount = low_star_total * actual_boost
        
        for i in range(3):
            if low_star_total > 0:
                ratio = new_distribution[i] / low_star_total
                new_distribution[i] = max(0, new_distribution[i] - transfer_amount * ratio)
        
        for i in range(3, 5):
            if mid_high_star_total > 0:
                ratio = new_distribution[i] / mid_high_star_total
                new_distribution[i] = new_distribution[i] + transfer_amount * ratio
        
        new_distribution = [x / sum(new_distribution) for x in new_distribution]
        return new_distribution

    def _get_fish_template(
        self,
        rarity: int,
        zone: FishingZone,
        coins_chance: float = 0.0,
        weight_multipliers: Optional[Dict[int, float]] = None,
    ):
        """根据稀有度和区域配置获取鱼类模板（隔离非活动限定鱼，并合并当前活动混入鱼）"""
        specific_fish_ids = getattr(zone, 'specific_fish_ids', [])

        if specific_fish_ids:
            fish_list = [self.item_template_repo.get_fish_by_id(fish_id) for fish_id in specific_fish_ids]
            fish_list = [fish for fish in fish_list if fish and fish.rarity == rarity]
        else:
            if hasattr(self.item_template_repo, "get_global_pool_fishes_by_rarity"):
                fish_list = list(self.item_template_repo.get_global_pool_fishes_by_rarity(rarity))
            else:
                fish_list = [
                    f for f in self.item_template_repo.get_fishes_by_rarity(rarity)
                    if not getattr(f, "is_event_only", False)
                ]

        if weight_multipliers:
            existing_ids = {f.fish_id for f in fish_list if f}
            for fid in weight_multipliers.keys():
                if fid not in existing_ids:
                    injected = self.item_template_repo.get_fish_by_id(fid)
                    if injected and injected.rarity == rarity:
                        fish_list.append(injected)
                        existing_ids.add(fid)

        if not fish_list:
            return self.item_template_repo.get_random_fish(rarity)

        return self.fish_weight_service.choose_fish(
            fish_list, coins_chance, weight_multipliers=weight_multipliers
        )

    def _get_random_high_rarity(self, zone: FishingZone = None) -> int:
        """从6星及以上鱼类中随机选择一个稀有度，兼容区域限定鱼"""
        specific_fish_ids = getattr(zone, 'specific_fish_ids', []) if zone else []
        
        if specific_fish_ids:
            fish_list = [self.item_template_repo.get_fish_by_id(fish_id) for fish_id in specific_fish_ids]
            fish_list = [fish for fish in fish_list if fish]
        else:
            if hasattr(self.item_template_repo, "get_global_pool_fishes"):
                fish_list = self.item_template_repo.get_global_pool_fishes()
            else:
                fish_list = [
                    f for f in self.item_template_repo.get_all_fish()
                    if not getattr(f, "is_event_only", False)
                ]
        
        high_rarities = set()
        for fish in fish_list:
            if fish.rarity >= 6:
                high_rarities.add(fish.rarity)
        
        if not high_rarities:
            return 5
            
        return random.choice(list(high_rarities))

    @account_action
    def set_user_fishing_zone(self, user_id: str, zone_id: int) -> Dict[str, Any]:
        """
        设置用户的钓鱼区域。
        """
        user = self.user_repo.get_by_id(user_id)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        zone = self.inventory_repo.get_zone_by_id(zone_id)
        if not zone:
            return {"success": False, "message": "钓鱼区域不存在"}

        reason, message = check_zone_availability(
            zone, get_now(), getattr(self, "festival_event_service", None),
        )
        if reason:
            return {"success": False, "message": message}

        # 检查通行证要求（从数据库读取）
        if zone.requires_pass and zone.required_item_id:
            # 获取用户道具库存
            user_items = self.inventory_repo.get_user_item_inventory(user_id)
            current_quantity = user_items.get(zone.required_item_id, 0)
            
            if current_quantity < 1:
                # 获取道具名称用于显示
                item_template = self.item_template_repo.get_item_by_id(zone.required_item_id)
                item_name = item_template.name if item_template else f"道具编号{zone.required_item_id}"
                return {
                    "success": False, 
                    "message": f"❌ 进入该区域需要 {item_name}，你当前拥有 {current_quantity} 个"
                }
            
            # 获取道具名称用于提示
            item_template = self.item_template_repo.get_item_by_id(zone.required_item_id)
            item_name = item_template.name if item_template else f"道具编号{zone.required_item_id}"
            
            # 记录日志
            self.log_repo.add_log(user_id, "zone_entry", f"进入通行证区域 {zone.name}")

        if not self.user_repo.update_player_fields(user_id, {"fishing_zone_id": zone.id}):
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        # 构建成功消息
        success_message = f"✅已将钓鱼区域设置为 {zone.name}"
        if zone.requires_pass and zone.required_item_id:
            item_template = self.item_template_repo.get_item_by_id(zone.required_item_id)
            item_name = item_template.name if item_template else f"道具编号{zone.required_item_id}"
            success_message += f"\n🔑 每日将自动消耗 1 张 {item_name}"

        return {"success": True, "message": success_message}

    def run_daily_tax_period(self, period_start, should_stop):
        tax = self.config.get("tax", {})
        if not tax.get("is_tax", False):
            return

        period_end = period_start + timedelta(days=1)
        threshold = tax.get("threshold", 1000000)
        collected = 0
        failed = 0
        for candidate in self.user_repo.get_high_value_users(threshold):
            if should_stop() or not period_start <= get_now() < period_end:
                return
            try:
                collected += self._collect_daily_tax(candidate.user_id, tax, threshold, period_start, period_end)
            except Exception:
                failed += 1
                logger.error(f"每日资产税结算失败 ({candidate.user_id})", exc_info=True)
        logger.info(f"每日资产税结算完成，税期 {period_start}，共计 {collected} 金币")
        if failed:
            raise RuntimeError(f"{failed} 个玩家的每日资产税等待重试")

    @account_action
    def _collect_daily_tax(self, user_id, tax, threshold, period_start, period_end):
        with self.user_repo.write_transaction() as conn:
            now = get_now()
            if not period_start <= now < period_end:
                return 0
            user = self.user_repo.get_by_id(user_id, conn=conn)
            if user is None or user.coins < threshold:
                return 0
            if self.log_repo.has_daily_asset_tax(conn, user_id, period_start, period_end):
                return 0

            steps = (user.coins - threshold) // tax.get("step_coins", 1000000)
            rate = min(tax.get("min_rate", 0.001) + steps * tax.get("step_rate", 0.01),
                       tax.get("max_rate", 0.2))
            if rate <= 0:
                return 0
            amount = max(int(user.coins * rate), 1)
            if not self.user_repo.apply_balance_delta(conn, user_id, coins_delta=-amount, required_coins=amount):
                raise RuntimeError(f"每日资产税扣款失败 ({user_id})")
            self.log_repo.add_tax_record_in_transaction(conn, TaxRecord(
                tax_id=0, user_id=user_id, tax_amount=amount, tax_rate=rate,
                original_amount=user.coins, balance_after=user.coins - amount,
                timestamp=now, tax_type="每日资产税",
            ))

        self.user_repo.record_balance_statistics(user_id, -amount, source="user_balance_update")
        return amount

    def enforce_zone_pass_requirements_for_all_users(self) -> None:
        """
        每日检查：若用户当前所在钓鱼区域需要通行证，但其背包中已无对应道具，
        则将用户传送回 1 号钓鱼地，并通过群聊@通知相关玩家。
        """
        logger.info("开始执行每日区域通行证检查...")
        try:
            all_user_ids = self.user_repo.get_all_user_ids()
            logger.info(f"找到 {len(all_user_ids)} 个用户需要检查")
        except Exception as e:
            logger.error(f"获取用户列表失败: {e}")
            return

        relocated_users = []

        for user_id in all_user_ids:
            try:
                relocated = self._check_zone_pass(user_id)
                if relocated is not None:
                    relocated_users.append(relocated)
            except Exception:
                continue

        logger.info(f"每日检查完成：{len(relocated_users)} 个用户被传送（缺少通行证）")
        if relocated_users:
            logger.info(f"被传送用户详情：{relocated_users}")

    @account_action
    def _check_zone_pass(self, user_id):
        user = self.user_repo.get_by_id(user_id)
        if not user:
            return None

        zone = self.inventory_repo.get_zone_by_id(user.fishing_zone_id)
        if not zone or not getattr(zone, "requires_pass", False) or not getattr(zone, "required_item_id", None):
            return None

        user_items = self.inventory_repo.get_user_item_inventory(user_id)
        current_quantity = user_items.get(zone.required_item_id, 0) if user_items else 0

        if current_quantity < 1:
            if not self.user_repo.update_player_fields(user_id, {"fishing_zone_id": 1}):
                return None

            try:
                item_template = self.item_template_repo.get_item_by_id(zone.required_item_id)
                item_name = item_template.name if item_template else f"道具编号{zone.required_item_id}"
            except Exception:
                item_name = f"道具编号{zone.required_item_id}"
            self.log_repo.add_log(user_id, "zone_relocation", f"缺少 {item_name}，已被传送至 1 号钓鱼地")

            return {
                "user_id": user_id,
                "nickname": user.nickname,
                "zone_name": zone.name,
                "item_name": item_name
            }
        else:
            try:
                item_template = self.item_template_repo.get_item_by_id(zone.required_item_id)
                item_name = item_template.name if item_template else f"道具编号{zone.required_item_id}"
            except Exception:
                item_name = f"道具编号{zone.required_item_id}"

            self.inventory_repo.decrease_item_quantity(user_id, zone.required_item_id, 1)
            self.log_repo.add_log(user_id, "zone_access_check", f"消耗1张{item_name}，剩余{current_quantity - 1}，继续留在{zone.name}")

    def _reset_rare_fish_pool_quota(self) -> bool:
        """
        检查并重置所有区域的稀有鱼周期配额计数。
        """
        current_reset_time = get_last_interval_reset_time(self.rare_fish_pool_refresh_interval_hours)
        if current_reset_time == self.last_rare_fish_pool_reset_time:
            return False
        
        with self.rare_fish_reset_lock:
            current_reset_time = get_last_interval_reset_time(self.rare_fish_pool_refresh_interval_hours)
            if current_reset_time != self.last_rare_fish_pool_reset_time:
                interval = self.rare_fish_pool_refresh_interval_hours
                logger.info(f"检测到周期刷新时间点变更（每{interval}小时刷新），从 {self.last_rare_fish_pool_reset_time} 到 {current_reset_time}，开始执行稀有鱼配额重置...")
                reset_count, updated_reset_time_count = self.inventory_repo.reset_fishing_zone_quotas(current_reset_time)
                self.last_rare_fish_pool_reset_time = current_reset_time

                logger.info(f"稀有鱼周期配额重置完成，共重置 {reset_count} 个区域的计数，更新 {updated_reset_time_count} 个区域的周期时间")
                return True
        
        return False

    def run_auto_fishing_round(self, should_stop):
        """Run one pass over the eligible automatic fishing accounts."""
        cooldown = self.config.get("fishing", {}).get("cooldown_seconds", 180)

        if self._reset_rare_fish_pool_quota():
            logger.info("自动钓鱼检测到新周期，开始执行周期任务...")
            self.enforce_zone_pass_requirements_for_all_users()

        auto_users_ids = self.user_repo.get_all_user_ids(auto_fishing_only=True)

        for user_id in auto_users_ids:
            if should_stop():
                return
            self._run_auto_fishing_account(user_id, cooldown)

    @account_action
    def _run_auto_fishing_account(self, user_id, cooldown):
        user = self.user_repo.get_by_id(user_id)
        if not user or not user.auto_fishing_enabled:
            return

        now_ts = get_now().timestamp()
        last_ts = 0
        if user.last_fishing_time and user.last_fishing_time.year > 1:
            last_ts = user.last_fishing_time.timestamp()
        elif user.last_fishing_time and user.last_fishing_time.year <= 1:
            user.last_fishing_time = get_now() - timedelta(seconds=cooldown)
            self.user_repo.update_player_fields(user_id, {"last_fishing_time": user.last_fishing_time})
            last_ts = user.last_fishing_time.timestamp()
        _cooldown = cooldown
        equipped_accessory = self.inventory_repo.get_user_equipped_accessory(user_id)
        if equipped_accessory:
            accessory_template = self.item_template_repo.get_accessory_by_id(equipped_accessory.accessory_id)
            if accessory_template and accessory_template.name == "海洋之心":
                _cooldown /= 2
        if now_ts - last_ts < _cooldown:
            return

        zone = self.inventory_repo.get_zone_by_id(user.fishing_zone_id)
        if not zone:
            return
        fishing_cost = zone.fishing_cost
        actual_cost = self.get_hextech_discounted_cost(user_id, fishing_cost)
        if not user.can_afford(actual_cost):
            self.user_repo.update_player_fields(user_id, {"auto_fishing_enabled": False})
            logger.warning(f"用户 {user_id} 金币不足（需要 {actual_cost} 金币），已关闭自动钓鱼")
            return

        result = self.go_fish(user_id, automatic=True)

        if result and not result.get("success") and "已自动传送回" in result.get("message", ""):
            try:
                if self._notifier:
                    self._notifier(user_id, f"🌅 {result['message']}")
            except Exception:
                pass

        if result and result.get("equipment_broken_messages"):
            for msg in result["equipment_broken_messages"]:
                try:
                    if self._notifier:
                        self._notifier(user_id, msg)
                except Exception:
                    pass

        if result and result.get("hextech_premium_reward"):
            premium_msg = result.get("hextech_premium_message") or "💎 海克斯惊喜：获得1点高级货币！"
            try:
                if self._notifier:
                    self._notifier(user_id, premium_msg)
            except Exception:
                pass
