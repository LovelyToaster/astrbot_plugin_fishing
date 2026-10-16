"""
AI tick 上下文 (AIContext)

单次 tick 内，各个 Action 共享的依赖与懒缓存：
- 各类 repo / service（构造时注入）
- 当前 tick 的 AI User 对象（可 refresh）
- 候选真人目标特征（首次访问时才拉取）
- AIStateHolder / SnapshotWriter / BroadcastHelper

设计要点：
- Action 不直接访问 AIPlayerService，只通过 AIContext 获取需要的依赖，
  这样重构后 Action 的 tests 也能独立构造 mock context。
- `refresh_ai_user()` 在装备/鱼饵变更后由动作主动调用。
- `get_candidates()` 采用 lazy + 每 tick 缓存，偷和电共用同一次查询。
"""

from typing import Any, Dict, List, Optional, Tuple

from astrbot.api import logger

from ...domain.models import User
from ...repositories.abstract_repository import (
    AbstractInventoryRepository,
    AbstractItemTemplateRepository,
    AbstractUserRepository,
)
from ..fishing_service import FishingService
from ..gacha_service import GachaService
from ..game_mechanics_service import GameMechanicsService
from ..inventory_service import InventoryService
from ..user_service import UserService
from .ai_state_holder import AIStateHolder
from .broadcast_helper import BroadcastHelper
from .feature_extractor import FeatureExtractor
from .gacha_strategy import GachaStrategy
from .equipment_strategy import EquipmentStrategy
from .item_strategy import AIItemStrategy
from .snapshot_writer import SnapshotWriter
from .target_strategy import SocialTargetScorer


class AIContext:
    """单次 tick 内共享的上下文对象。"""

    def __init__(
        self,
        *,
        ai_user_id: str,
        ai_nickname: str,
        ai_user: User,
        # repos
        user_repo: AbstractUserRepository,
        inventory_repo: AbstractInventoryRepository,
        item_template_repo: AbstractItemTemplateRepository,
        statistics_repo: Any,
        # services
        user_service: UserService,
        fishing_service: FishingService,
        game_mechanics_service: GameMechanicsService,
        inventory_service: InventoryService,
        gacha_service: GachaService,
        # AI 专属工具
        state: AIStateHolder,
        snapshot: SnapshotWriter,
        broadcast: BroadcastHelper,
        feature_extractor: FeatureExtractor,
        notification_service: Any = None,
        hextech_service: Any = None,
        budget_repo: Any = None,
        # config
        ai_config: Dict[str, Any],
        global_config: Dict[str, Any],
    ):
        self.ai_user_id = ai_user_id
        self.ai_nickname = ai_nickname
        self.ai_user = ai_user

        self.user_repo = user_repo
        self.inventory_repo = inventory_repo
        self.item_template_repo = item_template_repo
        # SqliteStatisticsRepository 没有抽象基类，此处用 Any 避免循环导入。
        # 需要提供 get_top_attacker_of / get_top_actor 两个方法。
        self.statistics_repo = statistics_repo
        self.notification_service = notification_service
        self.hextech_service = hextech_service
        self.budget_repo = budget_repo
        self.refresh_ok = True
        self.used_item_categories = set()
        self.social_targets_used = set()
        self.failed_repairs = set()
        self.emergency_sales = 0

        self.user_service = user_service
        self.fishing_service = fishing_service
        self.game_mechanics_service = game_mechanics_service
        self.inventory_service = inventory_service
        self.gacha_service = gacha_service

        self.state = state
        self.snapshot = snapshot
        self.broadcast = broadcast
        self.feature_extractor = feature_extractor

        self.ai_config = ai_config
        self.global_config = global_config

        # 懒缓存：候选特征
        self._candidates_cache: Optional[List[Tuple[str, Dict[str, float]]]] = None

        # 策略对象只持有当前 context，便于动作单测时替换/注入依赖。
        self.item_strategy = AIItemStrategy(self)
        self.target_strategy = SocialTargetScorer(self)
        self.gacha_strategy = GachaStrategy(self)
        self.equipment_strategy = EquipmentStrategy(self)

    # ---------- 用户对象刷新 ----------

    def refresh_ai_user(self) -> User:
        """
        重新从仓储拉取 AI User，装备/鱼饵/金币变化后需要调用。
        同时清空候选特征缓存——`attacker_rod_rarity` / `attacker_accessory_rarity`
        依赖 AI 自身装备状态，装备变更后旧缓存中的攻击者特征字段会失真。
        拉取失败时保留旧对象并记 debug。
        """
        self.refresh_ok = False
        try:
            refreshed = self.user_repo.get_by_id(self.ai_user_id)
            if refreshed is not None:
                self.ai_user = refreshed
                self.refresh_ok = True
        except Exception as e:
            logger.debug(f"[AI] refresh_ai_user 失败，沿用旧对象: {e}")
        # 装备/金币变化后候选特征缓存不再准确，强制下轮 get_candidates 重新拉取
        self._candidates_cache = None
        return self.ai_user

    def selected_card(self):
        if self.hextech_service is None:
            return None
        return self.hextech_service.get_selected_card(self.ai_user_id)

    def reserve_spending(self, category, amount):
        # Until source-complete operating accounts exist, only a small shared
        # development allocation is permitted. Never infer profit from fish EV.
        repair, refinement = self.equipment_strategy.maintenance_costs()
        reserve = self.item_strategy.coin_reserve() + repair
        if category == "paid_gacha":
            reserve += refinement
        free = max(0, int(self.ai_user.coins) - reserve)
        if not self.refresh_ok or self.budget_repo is None or amount > free:
            return None
        return self.budget_repo.reserve(self.ai_user_id, category, int(amount),
                                        int(free * 0.05))

    # ---------- 候选特征懒加载 ----------

    def get_candidates(self, force: bool = False) -> List[Tuple[str, Dict[str, float]]]:
        """
        懒加载所有候选真人目标的特征。tick 内多次调用只查一次。
        失败返回空列表并记 debug。
        """
        if force:
            self._candidates_cache = None
        if self._candidates_cache is not None:
            return self._candidates_cache

        try:
            self._candidates_cache = self.feature_extractor.batch_extract(
                attacker_user=self.ai_user,
                exclude_ids=[self.ai_user_id],
            )
        except Exception as e:
            logger.debug(f"[AI] 批量提取候选特征失败: {e}")
            self._candidates_cache = []

        return self._candidates_cache

    def refresh_candidates(self, force: bool = True) -> List[Tuple[str, Dict[str, float]]]:
        """显式刷新真人候选；force=False 时保留当前 tick 缓存。"""
        return self.get_candidates(force=force)

    # ---------- 目标信息 ----------

    def resolve_target_nickname(self, target_id: str) -> Optional[str]:
        """查目标用户昵称，失败返回 None。"""
        try:
            target = self.user_repo.get_by_id(target_id)
            return target.nickname if target else None
        except Exception:
            return None
