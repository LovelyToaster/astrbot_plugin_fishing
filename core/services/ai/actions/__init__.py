"""
AI 动作集合。

`build_actions(ai_config)` 根据配置构造一个 AIAction 列表，
供 AIPlayerService.tick 按顺序调用。
"""

from typing import Any, Dict, List

from .base import AIAction
from .electric_fish import ElectricFishAction
from .equip_best_accessory import EquipBestAccessoryAction
from .equip_best_rod import EquipBestRodAction
from .free_gacha import FreeGachaAction
from .paid_gacha import PaidGachaAction
from .refine import RefineAction
from .repair_rod import RepairRodAction
from .sell_equipment import SellEquipmentAction
from .sell_fish import SellFishAction
from .steal_fish import StealFishAction
from .switch_zone import SwitchZoneAction
from .use_best_bait import UseBestBaitAction
from .use_items import UseItemsAction
from .select_hextech import SelectHextechAction
from .social_actions import SocialActions

__all__ = [
    "AIAction",
    "build_actions",
    "EquipBestRodAction",
    "EquipBestAccessoryAction",
    "UseBestBaitAction",
    "SellFishAction",
    "SellEquipmentAction",
    "RepairRodAction",
    "RefineAction",
    "SwitchZoneAction",
    "StealFishAction",
    "ElectricFishAction",
    "FreeGachaAction",
    "PaidGachaAction",
    "UseItemsAction",
]


def build_actions(ai_config: Dict[str, Any]) -> List[AIAction]:
    """One bounded pass: draw -> refine -> repair -> equip -> sell -> bait -> social."""
    actions: List[AIAction] = [
        SelectHextechAction(),
        SellFishAction(1800, .5),
    ]
    if ai_config.get("zone_switch_enabled", True):
        actions.append(SwitchZoneAction(200, 20, safety_only=True))
    if ai_config.get("item_strategy_enabled", True):
        actions.append(UseItemsAction("funding"))
    if ai_config.get("gacha_enabled", True):
        actions.extend([FreeGachaAction(), PaidGachaAction(3600, .05, False, 1)])
    if ai_config.get("refine_enabled", True):
        actions.append(RefineAction(reserve_coins=200000))
    if ai_config.get("repair_enabled", True):
        actions.append(RepairRodAction())
    actions.extend([EquipBestRodAction(), EquipBestAccessoryAction(), SellEquipmentAction()])
    if ai_config.get("zone_switch_enabled", True):
        actions.append(SwitchZoneAction(200, 20))
    actions.append(UseBestBaitAction())
    if ai_config.get("item_strategy_enabled", True):
        actions.extend([UseItemsAction("defense"), UseItemsAction("buff"), UseItemsAction("instant")])
    actions.extend([SocialActions(), SellFishAction(1800, .5)])
    if ai_config.get("item_strategy_enabled", True):
        actions.append(UseItemsAction("defense"))
    if ai_config.get("zone_switch_enabled", True):
        actions.append(SwitchZoneAction(200, 20, safety_only=True))
    return actions
