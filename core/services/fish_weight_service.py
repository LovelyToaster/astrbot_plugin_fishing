import random
import threading
from collections import OrderedDict
from typing import Dict, List, Optional

from astrbot.api import logger

# 导入领域模型用于类型注释
from ..domain.models import Fish


class FishWeightService:
    """处理鱼类权重计算与期望价值拟合的服务"""
    
    def __init__(self, max_cache_size: int = 1000):
        self.weight_cache: OrderedDict = OrderedDict() # 核心改动：采用正规的有序字典
        self.max_cache_size: int = max_cache_size # 设定最大缓存条目数
        self._cache_lock: threading.Lock = threading.Lock() # 缓存读写互斥锁

    def _calculate_ev(self, fish_list: List[Fish], weights: List[float]) -> float:
        """
        计算给定鱼类列表和对应权重的数学期望价值 (Expected Value)。

        Args:
            fish_list: 包含鱼类实体模型的列表。
            weights: 与鱼类列表对应的权重列表。

        Returns:
            计算出的期望价值。
        """
        total_weight = sum(weights)
        if total_weight <= 0:
            return 0
        return sum(f.base_value * w for f, w in zip(fish_list, weights)) / total_weight

    def get_weights(self, fish_list: List[Fish], coins_chance: float = 0.0) -> List[float]:
        """
        返回候选鱼类的权重列表。
        现已采用公平随机抽取，避免赢者通吃导致低价鱼概率归零。
        """
        return [1.0 for _ in fish_list]

    def choose_fish(
        self,
        new_fish_list: List[Fish],
        coins_chance: float = 0.0,
        weight_multipliers: Optional[Dict[int, float]] = None,
    ) -> Optional[Fish]:
        """
        从候选鱼类列表中随机抽取一条鱼。
        支持按节日活动混入倍率 (weight_multipliers) 调整特定鱼种的抽取权重。
        """
        if not new_fish_list:
            return None
        if len(new_fish_list) == 1:
            return new_fish_list[0]

        if weight_multipliers:
            weights = [
                max(0.01, float(weight_multipliers.get(f.fish_id, 1.0)))
                for f in new_fish_list
            ]
            if any(abs(w - 1.0) > 1e-6 for w in weights):
                return random.choices(new_fish_list, weights=weights, k=1)[0]

        return random.choice(new_fish_list)
