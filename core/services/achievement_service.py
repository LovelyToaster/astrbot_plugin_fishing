import threading
import pkgutil
import inspect
from typing import Dict, Any, List, Optional, Set
from astrbot.api import logger

# 导入仓储接口和领域模型
from ..repositories.abstract_repository import (
    AbstractAchievementRepository,
    AbstractUserRepository,
    AbstractInventoryRepository,
    AbstractItemTemplateRepository,
    AbstractLogRepository
)
from ..achievements.base import BaseAchievement, UserContext
from ..achievements.milestones import all_milestones
from ..achievements.festival import DynamicFestivalAchievement
from .account_lock import account_action

# Legacy IDs retain their original reward; these are the additional rewards.
LEGACY_PREMIUM_REWARDS = {
    1: 1, 2: 2, 3: 3, 4: 5, 5: 2, 6: 3, 7: 5,
    12: 4, 15: 2, 18: 5, 30: 4, 32: 3,
    33: 2, 34: 3, 35: 4, 36: 5, 37: 6, 38: 8, 39: 3,
}


def legacy_category(achievement_id):
    if achievement_id in (1, 2, 3, 4, 30):
        return "钓鱼"
    if achievement_id in (5, 6, 7, 32):
        return "收藏"
    if achievement_id in (15, 18):
        return "装备"
    if achievement_id == 12:
        return "经济"
    return "趣味"


class AchievementService:
    """实现可插拔的成就系统（含静态成就、里程碑成就与网页配置的动态节日成就）"""

    def __init__(
        self,
        achievement_repo: AbstractAchievementRepository,
        user_repo: AbstractUserRepository,
        inventory_repo: AbstractInventoryRepository,
        item_template_repo: AbstractItemTemplateRepository,
        log_repo: AbstractLogRepository,
        festival_event_service: Any = None,
    ):
        self.achievement_repo = achievement_repo
        self.user_repo = user_repo
        self.inventory_repo = inventory_repo
        self.item_template_repo = item_template_repo
        self.log_repo = log_repo
        self.festival_event_service = festival_event_service

        self._ach_lock = threading.Lock()
        self._static_achievements: List[BaseAchievement] = self._load_achievements()
        self._dynamic_achievements: List[BaseAchievement] = []
        self.achievements: List[BaseAchievement] = list(self._static_achievements)

        self.achievement_check_thread: Optional[threading.Thread] = None
        self.achievement_check_running = False
        self._stop_event = threading.Event()
        self.notification_callback = None

        if self.festival_event_service is not None:
            self.reload_dynamic_achievements()

    def set_festival_event_service(self, festival_event_service: Any) -> None:
        self.festival_event_service = festival_event_service
        self.reload_dynamic_achievements()

    def _load_achievements(self) -> List[BaseAchievement]:
        """动态扫描并加载所有静态成就类。"""
        loaded_achievements = []
        from .. import achievements as achievements_package

        for _, name, _ in pkgutil.walk_packages(achievements_package.__path__, achievements_package.__name__ + "."):
            module = __import__(name, fromlist="dummy")
            for _, obj in inspect.getmembers(module, inspect.isclass):
                if issubclass(obj, BaseAchievement) and obj is not BaseAchievement:
                    if getattr(obj, "id", 0) in LEGACY_PREMIUM_REWARDS:
                        loaded_achievements.append(obj())
        logger.info(f"成功加载 {len(loaded_achievements)} 个成就模块。")
        loaded_achievements.extend(all_milestones())
        ids = [achievement.id for achievement in loaded_achievements]
        if len(ids) != len(set(ids)):
            raise ValueError("成就编号重复")
        return loaded_achievements

    def reload_dynamic_achievements(self) -> int:
        """从数据库重新加载所有启用的动态节日成就（支持后台热更新）"""
        if not self.festival_event_service:
            return 0
        try:
            specs = self.festival_event_service.get_all_festival_achievements(include_disabled=False)
            dynamic_list: List[BaseAchievement] = []
            static_ids = {a.id for a in self._static_achievements}
            seen_ids = set(static_ids)
            for spec in specs:
                if spec.achievement_id in seen_ids:
                    logger.warning(f"[AchievementService] 跳过冲突的节日成就 ID: {spec.achievement_id}")
                    continue
                seen_ids.add(spec.achievement_id)
                dynamic_list.append(
                    DynamicFestivalAchievement(
                        spec=spec,
                        item_template_repo=self.item_template_repo,
                        is_event_active_fn=self.festival_event_service.is_event_active,
                        get_event_fish_ids_fn=self.festival_event_service.get_event_fish_ids,
                    )
                )
            with self._ach_lock:
                self._dynamic_achievements = dynamic_list
                self.achievements = list(self._static_achievements) + list(self._dynamic_achievements)
            logger.info(f"[AchievementService] 已热加载 {len(dynamic_list)} 个动态节日成就。")
            return len(dynamic_list)
        except Exception as e:
            logger.error(f"[AchievementService] 加载动态节日成就失败: {e}")
            return 0

    def record_festival_fish_catch(
        self,
        user_id: str,
        fish_id: int,
        event_tag: Optional[str],
        rarity: int,
        catches: int = 1,
        zone_id: Optional[int] = None,
        event_id: Optional[int] = None,
    ) -> None:
        """记录钓鱼事件相关的节日成就计数器，并即时检查动态节日成就"""
        if str(user_id) in {"SYSTEM", "MARKET"} or catches <= 0:
            return
        deltas: Dict[str, int] = {}
        if fish_id > 0:
            deltas[f"fest_fish_catch:{fish_id}"] = catches
            if not event_id and self.item_template_repo:
                try:
                    f_tmpl = self.item_template_repo.get_fish_by_id(fish_id)
                    if f_tmpl:
                        event_id = getattr(f_tmpl, "event_id", None)
                except Exception:
                    pass
        if event_id and int(event_id) > 0:
            deltas[f"fest_event_catch:{int(event_id)}"] = catches
        if self.festival_event_service:
            for event in self.festival_event_service.get_all_events():
                if fish_id in self.festival_event_service.get_event_fish_ids(event.event_id):
                    deltas[f"fest_event_catch:{event.event_id}"] = catches
        tag = (event_tag or "").strip()
        if tag:
            deltas[f"fest_tag_catch:{tag}"] = catches
            for r in range(2, int(rarity or 1) + 1):
                deltas[f"fest_tag_catch:{tag}:r{r}"] = catches
        if zone_id and int(zone_id) > 0:
            deltas[f"fest_zone_fish:{int(zone_id)}"] = 1

        if self.festival_event_service:
            for event in self.festival_event_service.get_active_events():
                prefix = f"fest_active:{event.event_id}"
                deltas[f"{prefix}:fish:{fish_id}"] = catches
                if zone_id:
                    deltas[f"{prefix}:zone:{int(zone_id)}"] = 1

        if deltas and hasattr(self.achievement_repo, "increment_counters_batch"):
            try:
                self.achievement_repo.increment_counters_batch(user_id, deltas)
            except Exception as e:
                logger.warning(f"[AchievementService] 写入节日钓鱼成就计数失败: {e}")

        if self._dynamic_achievements:
            try:
                self._process_dynamic_achievements_only(user_id)
            except Exception as e:
                logger.debug(f"[AchievementService] 即时检查节日成就失败: {e}")

    def record_festival_fish_sell(self, user_id: str, sold_records: List[Dict[str, Any]]) -> None:
        """记录卖鱼事件相关的节日成就计数器，并即时检查动态节日成就"""
        if str(user_id) in {"SYSTEM", "MARKET"} or not sold_records:
            return
        deltas: Dict[str, int] = {}
        for rec in sold_records:
            currency = str(rec.get("sell_currency") or "coins").strip().lower()
            val = int(rec.get("value") or 0)
            tag = str(rec.get("event_tag") or "").strip()
            ev_id = rec.get("event_id")
            if not ev_id and rec.get("fish_id") and self.item_template_repo:
                try:
                    f_tmpl = self.item_template_repo.get_fish_by_id(rec["fish_id"])
                    if f_tmpl:
                        ev_id = getattr(f_tmpl, "event_id", None)
                except Exception:
                    pass
            if val <= 0:
                continue
            related_events = {int(ev_id)} if ev_id else set()
            if self.festival_event_service:
                related_events.update(
                    event.event_id for event in self.festival_event_service.get_all_events()
                    if rec.get("fish_id") in self.festival_event_service.get_event_fish_ids(event.event_id)
                )
            if self.festival_event_service:
                for event in self.festival_event_service.get_active_events():
                    key = f"fest_active:{event.event_id}:sell:{currency}:{rec.get('fish_id')}"
                    deltas[key] = deltas.get(key, 0) + val
            if currency == "premium":
                deltas["fest_sell_premium_all"] = deltas.get("fest_sell_premium_all", 0) + val
                for related_id in related_events:
                    key = f"fest_sell_premium_event:{related_id}"
                    deltas[key] = deltas.get(key, 0) + val
                if tag:
                    deltas[f"fest_sell_premium_tag:{tag}"] = deltas.get(f"fest_sell_premium_tag:{tag}", 0) + val
            else:
                deltas["fest_sell_coins_all"] = deltas.get("fest_sell_coins_all", 0) + val
                for related_id in related_events:
                    key = f"fest_sell_coins_event:{related_id}"
                    deltas[key] = deltas.get(key, 0) + val
                if tag:
                    deltas[f"fest_sell_coins_tag:{tag}"] = deltas.get(f"fest_sell_coins_tag:{tag}", 0) + val

        if deltas and hasattr(self.achievement_repo, "increment_counters_batch"):
            try:
                self.achievement_repo.increment_counters_batch(user_id, deltas)
            except Exception as e:
                logger.warning(f"[AchievementService] 写入节日卖鱼成就计数失败: {e}")

        if self._dynamic_achievements:
            try:
                self._process_dynamic_achievements_only(user_id)
            except Exception as e:
                logger.debug(f"[AchievementService] 即时检查节日卖鱼成就失败: {e}")

    def _process_dynamic_achievements_only(self, user_id: str) -> None:
        """仅针对当前动态节日成就进行快速检查与发奖"""
        with self._ach_lock:
            dyn_list = list(self._dynamic_achievements)
        if not dyn_list:
            return
        user_context = self._build_user_context(user_id)
        if not user_context or getattr(user_context.user, "is_ai", False):
            return
        user_progress = self.achievement_repo.get_user_progress(user_id)
        newly_unlocked = False
        for ach in dyn_list:
            completed = user_progress.get(ach.id, {}).get("completed_at")
            if not completed and ach.check(user_context):
                try:
                    self.achievement_repo.complete_and_reward(
                        user_id,
                        ach.id,
                        ach.get_progress(user_context),
                        ach.reward,
                        getattr(ach, "premium_reward", 0),
                        ach.name,
                        extra_title_name=getattr(ach, "reward_title", None),
                    )
                    newly_unlocked = True
                except Exception:
                    logger.error(f"动态节日成就发奖失败: {user_id}, {ach.id}", exc_info=True)
        if newly_unlocked and self.notification_callback:
            self.notification_callback(user_id)

    def _build_user_context(self, user_id: str) -> Optional[UserContext]:
        """为用户构建一个包含所有检查所需数据的上下文对象。"""
        user = self.user_repo.get_by_id(user_id)
        if not user:
            return None

        owned_rod_rarities: Set[int] = set()
        for rod_instance in self.inventory_repo.get_user_rod_instances(user_id):
            rod_template = self.item_template_repo.get_rod_by_id(rod_instance.rod_id)
            if rod_template:
                owned_rod_rarities.add(rod_template.rarity)

        owned_accessory_rarities: Set[int] = set()
        for acc_instance in self.inventory_repo.get_user_accessory_instances(user_id):
            acc_template = self.item_template_repo.get_accessory_by_id(acc_instance.accessory_id)
            if acc_template:
                owned_accessory_rarities.add(acc_template.rarity)

        metrics = self.achievement_repo.get_achievement_metrics(user_id)
        metrics.update(fish_count=user.total_fishing_count,
                       weight_kg=user.total_weight_caught / 1000,
                       earned_coins=user.total_coins_earned)
        return UserContext(
            user=user,
            unique_fish_count=metrics["fish_species"],
            garbage_count=0,
            max_wipe_bomb_multiplier=user.max_wipe_bomb_multiplier,
            min_wipe_bomb_multiplier=user.min_wipe_bomb_multiplier,
            owned_rod_rarities=owned_rod_rarities,
            owned_accessory_rarities=owned_accessory_rarities,
            has_heavy_fish=self.achievement_repo.has_caught_heavy_fish(user_id, 100000),
            metrics=metrics,
        )

    # --- 后台任务与核心逻辑 ---

    def start_achievement_check_task(self):
        """启动成就检查的后台线程。"""
        if self.achievement_check_thread and self.achievement_check_thread.is_alive():
            return
        self.achievement_check_running = True
        self._stop_event.clear()
        self.achievement_check_thread = threading.Thread(target=self._achievement_check_loop, daemon=True)
        self.achievement_check_thread.start()

    def stop_achievement_check_task(self):
        """停止成就检查的后台线程。"""
        self.achievement_check_running = False
        self._stop_event.set()
        if self.achievement_check_thread:
            self.achievement_check_thread.join(timeout=1.0)

    def _achievement_check_loop(self):
        """成就检查循环任务。"""
        if self._stop_event.wait(120):
            return

        while self.achievement_check_running and not self._stop_event.is_set():
            try:
                all_user_ids = self.user_repo.get_all_user_ids()
                for user_id in all_user_ids:
                    if not self.achievement_check_running or self._stop_event.is_set():
                        break
                    try:
                        self._process_user_achievements(user_id)
                    except Exception:
                        logger.error(f"成就检查失败，用户 {user_id} 将在下次重试", exc_info=True)
                    if self._stop_event.wait(0.05):
                        break
                self._stop_event.wait(600)
            except Exception as e:
                logger.error(f"成就检查任务出错: {e}")
                logger.error("堆栈信息:", exc_info=True)
                self._stop_event.wait(60)

    @account_action
    def _process_user_achievements(self, user_id: str):
        """处理单个用户的成就检查和发放流程。"""
        if str(user_id) in {"SYSTEM", "MARKET"}:
            return
        user_context = self._build_user_context(user_id)
        if not user_context or getattr(user_context.user, "is_ai", False):
            return

        user_progress = self.achievement_repo.get_user_progress(user_id)
        with self._ach_lock:
            current_achievements = list(self.achievements)

        for ach in current_achievements:
            completed = user_progress.get(ach.id, {}).get("completed_at")
            if completed or ach.check(user_context):
                try:
                    self.achievement_repo.complete_and_reward(
                        user_id,
                        ach.id,
                        ach.get_progress(user_context),
                        ach.reward,
                        getattr(ach, "premium_reward", LEGACY_PREMIUM_REWARDS.get(ach.id)),
                        ach.name,
                        extra_title_name=getattr(ach, "reward_title", None),
                    )
                except Exception:
                    logger.error(f"成就发奖失败，将重试: {user_id}, {ach.id}", exc_info=True)
        if self.notification_callback:
            self.notification_callback(user_id)
                
    # --- 成就相关的API接口 ---

    def get_user_achievements(self, user_id: str) -> Dict[str, Any]:
        """
        获取用户的成就列表和进度。
        """
        user = self.user_repo.get_by_id(user_id)
        user_context = self._build_user_context(user_id)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        user_progress = self.achievement_repo.get_user_progress(user_id)
        achievements_data = []
        with self._ach_lock:
            current_achievements = list(self.achievements)

        for ach in current_achievements:
            progress = user_progress.get(ach.id, {})
            if not progress:
                progress = {"progress": 0, "completed_at": None}
            is_hidden_ach = (ach.id == 39 or bool(getattr(ach, "is_hidden", False))) and not progress.get("completed_at")
            achievements_data.append({
                "id": ach.id,
                "name": ach.name,
                "description": ach.description,
                "icon": getattr(ach, "icon", "🏆"),
                "reward": ach.reward,
                "premium_reward": getattr(ach, "premium_reward", LEGACY_PREMIUM_REWARDS.get(ach.id)),
                "reward_title": getattr(ach, "reward_title", None),
                "category": getattr(ach, "category", legacy_category(ach.id)),
                "event_id": getattr(ach, "event_id", None),
                "hidden": is_hidden_ach,
                "progress": ach.get_progress(user_context),
                "target": ach.target_value,
                "completed_at": progress.get("completed_at")
            })

        return {
            "success": True,
            "achievements": achievements_data
        }
