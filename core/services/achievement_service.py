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
    """实现可插拔的成就系统"""

    def __init__(
        self,
        achievement_repo: AbstractAchievementRepository,
        user_repo: AbstractUserRepository,
        inventory_repo: AbstractInventoryRepository,
        item_template_repo: AbstractItemTemplateRepository,
        log_repo: AbstractLogRepository
    ):
        self.achievement_repo = achievement_repo
        self.user_repo = user_repo
        self.inventory_repo = inventory_repo
        self.item_template_repo = item_template_repo
        self.log_repo = log_repo

        self.achievements: List[BaseAchievement] = self._load_achievements()

        self.achievement_check_thread: Optional[threading.Thread] = None
        self.achievement_check_running = False
        self._stop_event = threading.Event()
        self.notification_callback = None

    def _load_achievements(self) -> List[BaseAchievement]:
        """动态扫描并加载所有成就类。"""
        loaded_achievements = []
        # 成就模块都在 core.achievements 包下
        from .. import achievements as achievements_package

        for _, name, _ in pkgutil.walk_packages(achievements_package.__path__, achievements_package.__name__ + "."):
            module = __import__(name, fromlist="dummy")
            for _, obj in inspect.getmembers(module, inspect.isclass):
                if issubclass(obj, BaseAchievement) and obj is not BaseAchievement:
                    if obj.id in LEGACY_PREMIUM_REWARDS:
                        loaded_achievements.append(obj())
        logger.info(f"成功加载 {len(loaded_achievements)} 个成就模块。")
        loaded_achievements.extend(all_milestones())
        ids = [achievement.id for achievement in loaded_achievements]
        if len(ids) != len(set(ids)):
            raise ValueError("成就编号重复")
        return loaded_achievements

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
            max_wipe_bomb_multiplier=user.max_wipe_bomb_multiplier, # <--- 采用优化后的实现
            min_wipe_bomb_multiplier=user.min_wipe_bomb_multiplier, # <--- 采用优化后的实现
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
        # 启动后等待 120 秒再执行首次检查，避免在插件/机器人启动高峰期抢占 SQLite 和 CPU 资源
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
                    # 每处理一个用户微休 0.05 秒，避免密集并发查询打满 SQLite
                    if self._stop_event.wait(0.05):
                        break
                # 10分钟检查一次，使用 _stop_event.wait 支持毫秒级优雅退出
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

        for ach in self.achievements:
            completed = user_progress.get(ach.id, {}).get("completed_at")
            if completed or ach.check(user_context):
                try:
                    self.achievement_repo.complete_and_reward(
                        user_id, ach.id, ach.get_progress(user_context),
                        ach.reward, getattr(ach, "premium_reward", LEGACY_PREMIUM_REWARDS.get(ach.id)), ach.name,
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

        for ach in self.achievements:
            progress = user_progress.get(ach.id, {})
            if not progress:
                progress = {"progress": 0, "completed_at": None}
            achievements_data.append({
                "id": ach.id,
                "name": ach.name,
                "description": ach.description,
                "reward": ach.reward,
                "premium_reward": getattr(ach, "premium_reward", LEGACY_PREMIUM_REWARDS.get(ach.id)),
                "category": getattr(ach, "category", legacy_category(ach.id)),
                "hidden": ach.id == 39 and not progress.get("completed_at"),
                "progress": ach.get_progress(user_context),
                "target": ach.target_value,
                "completed_at": progress.get("completed_at")
            })

        return {
            "success": True,
            "achievements": achievements_data
        }
