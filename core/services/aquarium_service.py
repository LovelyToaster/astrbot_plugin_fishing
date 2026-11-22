from .account_lock import account_action
from typing import Dict, Any, List, Optional
from datetime import datetime

from ..repositories.abstract_repository import AbstractInventoryRepository, AbstractUserRepository, AbstractItemTemplateRepository
from ..domain.models import User, UserAquariumItem, AquariumUpgrade, Fish
from ..utils import calculate_fish_unit_value



class AquariumService:
    """水族箱服务，处理水族箱相关的业务逻辑"""

    def __init__(self, inventory_repo: AbstractInventoryRepository, 
                 user_repo: AbstractUserRepository, 
                 item_template_repo: AbstractItemTemplateRepository):
        self.inventory_repo = inventory_repo
        self.user_repo = user_repo
        self.item_template_repo = item_template_repo

    def get_user_aquarium(self, user_id: str) -> Dict[str, Any]:
        """获取用户水族箱信息"""
        aquarium_items = self.inventory_repo.get_aquarium_inventory(user_id)
        total_value = self.inventory_repo.get_aquarium_inventory_value(user_id)
        total_count = self.inventory_repo.get_aquarium_total_count(user_id)

        # 获取用户信息以获取容量
        user = self.user_repo.get_by_id(user_id)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        # 为了丰富信息，可以从模板仓储获取鱼的详细信息
        enriched_items = []
        for item in aquarium_items:
            if fish_template := self.item_template_repo.get_fish_by_id(item.fish_id):
                actual_value = item.unit_value or calculate_fish_unit_value(
                    fish_template.base_value, item.quality_level, 0.0
                )
                enriched_items.append({
                    "fish_id": item.fish_id,
                    "name": fish_template.name,
                    "rarity": fish_template.rarity,
                    "base_value": fish_template.base_value,
                    "quantity": item.quantity,
                    "quality_level": item.quality_level,  # 添加品质等级
                    "actual_value": actual_value,  # 添加实际价值
                    "quality_label": "✨高品质" if item.quality_level == 1 else "普通",  # 添加品质标签
                    "added_at": item.added_at
                })

        # 总价值严格等于每项加成单价 x 数量之和
        calculated_total_value = sum(item["actual_value"] * item["quantity"] for item in enriched_items)

        return {
            "success": True,
            "fishes": enriched_items,
            "stats": {
                "total_count": total_count,
                "total_value": calculated_total_value,
                "capacity": user.aquarium_capacity,
                "available_space": user.aquarium_capacity - total_count
            }
        }

    def _run_transaction(self, user_id, action, *args):
        with self.user_repo.write_transaction() as conn:
            before = self.user_repo.get_by_id(user_id, conn=conn)
            result = action(user_id, *args, conn=conn)
            after = self.user_repo.get_by_id(user_id, conn=conn)
        if before and after:
            self.user_repo.record_balance_statistics(user_id, after.coins - before.coins, source="aquarium")
        return result

    @account_action
    def add_fish_to_aquarium(self, user_id: str, fish_id: int, quantity: int = 1, quality_level: int = 0) -> Dict[str, Any]:
        return self._run_transaction(user_id, self._add_fish_to_aquarium, fish_id, quantity, quality_level)

    def _add_fish_to_aquarium(self, user_id: str, fish_id: int, quantity: int = 1, quality_level: int = 0, *, conn) -> Dict[str, Any]:
        """将鱼添加到水族箱"""
        if quantity <= 0:
            return {"success": False, "message": "数量必须大于0"}
        # 检查用户是否存在
        user = self.user_repo.get_by_id(user_id, conn=conn)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        # 检查鱼是否存在
        fish_template = self.item_template_repo.get_fish_by_id(fish_id)
        if not fish_template:
            return {"success": False, "message": "鱼类不存在"}

        # 检查水族箱容量
        current_count = self.inventory_repo.get_aquarium_total_count(user_id, conn=conn)
        if current_count + quantity > user.aquarium_capacity:
            return {
                "success": False, 
                "message": f"水族箱容量不足！当前容量：{user.aquarium_capacity}，已有：{current_count}，需要：{quantity}"
            }

        # 检查鱼塘中是否有足够的鱼（指定品质）
        fish_inventory = self.inventory_repo.get_fish_inventory(user_id, conn=conn)
        matching_items = [
            item for item in fish_inventory
            if item.fish_id == fish_id and item.quality_level == quality_level and item.quantity > 0
        ]
        if sum(item.quantity for item in matching_items) < quantity:
            quality_label = "✨高品质" if quality_level == 1 else "普通"
            return {"success": False, "message": f"鱼塘中没有足够的{quality_label}{fish_template.name}"}

        # 逐批转移，保留每一批鱼在获得时记录的单位价值。
        remaining = quantity
        for fish_item in matching_items:
            if remaining <= 0:
                break
            transfer_quantity = min(remaining, fish_item.quantity)
            self.inventory_repo.update_fish_quantity(
                user_id, fish_id, -transfer_quantity, quality_level, fish_item.unit_value, conn=conn
            )
            self.inventory_repo.add_fish_to_aquarium(
                user_id, fish_id, transfer_quantity, quality_level, fish_item.unit_value, conn=conn
            )
            remaining -= transfer_quantity

        quality_label = "✨高品质" if quality_level == 1 else "普通"
        return {
            "success": True, 
            "message": f"已将 {quality_label}{fish_template.name} x{quantity} 放入水族箱！"
        }

    @account_action
    def remove_fish_from_aquarium(self, user_id: str, fish_id: int, quantity: int = 1, quality_level: int = 0) -> Dict[str, Any]:
        return self._run_transaction(user_id, self._remove_fish_from_aquarium, fish_id, quantity, quality_level)

    def _remove_fish_from_aquarium(self, user_id: str, fish_id: int, quantity: int = 1, quality_level: int = 0, *, conn) -> Dict[str, Any]:
        """从水族箱移除鱼到鱼塘"""
        if quantity <= 0:
            return {"success": False, "message": "数量必须大于0"}
        # 检查用户是否存在
        user = self.user_repo.get_by_id(user_id, conn=conn)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        # 检查鱼是否存在
        fish_template = self.item_template_repo.get_fish_by_id(fish_id)
        if not fish_template:
            return {"success": False, "message": "鱼类不存在"}

        # 检查水族箱中是否有足够的鱼（指定品质）
        aquarium_items = self.inventory_repo.get_aquarium_inventory(user_id, conn=conn)
        matching_items = [
            item for item in aquarium_items
            if item.fish_id == fish_id and item.quality_level == quality_level and item.quantity > 0
        ]
        if sum(item.quantity for item in matching_items) < quantity:
            quality_label = "✨高品质" if quality_level == 1 else "普通"
            return {"success": False, "message": f"水族箱中没有足够的{quality_label}{fish_template.name}"}

        # 逐批转移，避免不同历史单价在进出水族箱时被混合。
        remaining = quantity
        for fish_item in matching_items:
            if remaining <= 0:
                break
            transfer_quantity = min(remaining, fish_item.quantity)
            self.inventory_repo.remove_fish_from_aquarium(
                user_id, fish_id, transfer_quantity, quality_level, fish_item.unit_value, conn=conn
            )
            self.inventory_repo.add_fish_to_inventory(
                user_id, fish_id, transfer_quantity, quality_level, fish_item.unit_value, conn=conn
            )
            remaining -= transfer_quantity

        quality_label = "✨高品质" if quality_level == 1 else "普通"
        return {
            "success": True, 
            "message": f"已将 {quality_label}{fish_template.name} x{quantity} 从水族箱移回鱼塘！"
        }

    def get_aquarium_upgrades(self, *, conn=None) -> List[AquariumUpgrade]:
        """获取所有水族箱升级配置"""
        return self.inventory_repo.get_aquarium_upgrades(conn=conn)

    @account_action
    def upgrade_aquarium(self, user_id: str) -> Dict[str, Any]:
        return self._run_transaction(user_id, self._upgrade_aquarium)

    def _upgrade_aquarium(self, user_id: str, *, conn) -> Dict[str, Any]:
        """升级水族箱容量"""
        user = self.user_repo.get_by_id(user_id, conn=conn)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        # 获取当前等级的下一个升级配置
        current_level = self._get_current_aquarium_level(user.aquarium_capacity, conn=conn)
        next_level = current_level + 1
        upgrade_config = self.inventory_repo.get_aquarium_upgrade_by_level(next_level, conn=conn)

        if not upgrade_config:
            return {"success": False, "message": "已达到最高等级"}

        # 检查用户是否有足够的金币
        if user.coins < upgrade_config.cost_coins:
            return {
                "success": False, 
                "message": f"金币不足！需要 {upgrade_config.cost_coins} 金币，当前只有 {user.coins} 金币"
            }

        # 检查用户是否有足够的钻石
        if user.premium_currency < upgrade_config.cost_premium:
            return {
                "success": False, 
                "message": f"钻石不足！需要 {upgrade_config.cost_premium} 钻石，当前只有 {user.premium_currency} 钻石"
            }

        # 扣除费用并升级
        user.coins -= upgrade_config.cost_coins
        user.premium_currency -= upgrade_config.cost_premium
        user.aquarium_capacity = upgrade_config.capacity

        if not self.user_repo.apply_balance_delta(
            conn, user_id, coins_delta=-upgrade_config.cost_coins,
            premium_currency_delta=-upgrade_config.cost_premium,
            required_coins=upgrade_config.cost_coins, required_premium_currency=upgrade_config.cost_premium,
        ):
            raise ValueError("水族箱升级扣款失败")
        self.user_repo.update_player_fields(user_id, {"aquarium_capacity": user.aquarium_capacity}, conn=conn)

        # 验证更新是否生效
        updated_user = self.user_repo.get_by_id(user_id, conn=conn)
        if updated_user and updated_user.aquarium_capacity != upgrade_config.capacity:
            return {
                "success": False,
                "message": f"升级失败：数据库更新异常（当前容量：{updated_user.aquarium_capacity}，期望容量：{upgrade_config.capacity}）"
            }

        return {
            "success": True,
            "message": f"水族箱升级成功！新容量：{upgrade_config.capacity}，花费：{upgrade_config.cost_coins} 金币"
        }

    def _get_current_aquarium_level(self, capacity: int, *, conn=None) -> int:
        """根据容量获取当前等级"""
        upgrades = self.get_aquarium_upgrades(conn=conn)
        return next(
            (
                upgrade.level
                for upgrade in reversed(upgrades)
                if capacity >= upgrade.capacity
            ),
            1,
        )

    def get_aquarium_upgrade_info(self, user_id: str) -> Dict[str, Any]:
        """获取用户水族箱升级信息"""
        user = self.user_repo.get_by_id(user_id)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        current_level = self._get_current_aquarium_level(user.aquarium_capacity)
        next_level = current_level + 1
        next_upgrade = self.inventory_repo.get_aquarium_upgrade_by_level(next_level)

        upgrades = self.get_aquarium_upgrades(conn=conn)
        current_upgrade = self.inventory_repo.get_aquarium_upgrade_by_level(current_level)

        return {
            "success": True,
            "current_level": current_level,
            "current_capacity": user.aquarium_capacity,
            "current_upgrade": current_upgrade,
            "next_upgrade": next_upgrade,
            "all_upgrades": upgrades
        }

    def can_afford_upgrade(self, user_id: str) -> Dict[str, Any]:
        """检查用户是否可以承担升级费用"""
        user = self.user_repo.get_by_id(user_id)
        if not user:
            return {"success": False, "message": "找不到玩家资料，请确认已注册"}

        current_level = self._get_current_aquarium_level(user.aquarium_capacity)
        next_level = current_level + 1
        next_upgrade = self.inventory_repo.get_aquarium_upgrade_by_level(next_level)

        if not next_upgrade:
            return {"success": False, "message": "已达到最高等级"}

        can_afford_coins = user.coins >= next_upgrade.cost_coins
        can_afford_premium = user.premium_currency >= next_upgrade.cost_premium

        return {
            "success": True,
            "can_afford": can_afford_coins and can_afford_premium,
            "can_afford_coins": can_afford_coins,
            "can_afford_premium": can_afford_premium,
            "required_coins": next_upgrade.cost_coins,
            "required_premium": next_upgrade.cost_premium,
            "user_coins": user.coins,
            "user_premium": user.premium_currency
        }
