from typing import Dict, Any, Optional, List, Tuple
from datetime import datetime, timedelta, timezone
import copy
import sqlite3

from astrbot.api import logger

from .account_lock import account_action
from ..repositories.sqlite_inventory_repo import InsufficientFishQuantityError

# 导入仓储接口
from ..repositories.abstract_repository import (
    AbstractItemTemplateRepository,
    AbstractInventoryRepository,
    AbstractUserRepository,
    AbstractShopRepository,
)
from ..utils import calculate_fish_unit_value, get_now, get_user_coins_chance_by_repo, get_server_now, as_game_time, as_server_time


class ShopService:
    """封装与系统商店相关的业务逻辑（新设计：shops + shop_items）"""
    

    def __init__(
        self,
        item_template_repo: AbstractItemTemplateRepository,
        inventory_repo: AbstractInventoryRepository,
        user_repo: AbstractUserRepository,
        shop_repo: Optional[AbstractShopRepository] = None,
        config: Optional[Dict[str, Any]] = None,
    ):
        self.item_template_repo = item_template_repo
        self.inventory_repo = inventory_repo
        self.user_repo = user_repo
        self.shop_repo = shop_repo
        self.config = config or {}

    def _parse_datetime(self, dt_str: Optional[str]) -> Optional[datetime]:
        """解析时间字符串为 datetime 对象"""
        if not dt_str or not isinstance(dt_str, str):
            return None
        try:
            return as_server_time(dt_str)
        except Exception:
            return None

    def _check_shop_availability(self, shop: Dict[str, Any], now=None) -> Optional[str]:
        """检查商店是否可用，返回错误消息或None"""
        if not shop.get("is_active", True):
            return "商店未启用"
        
        now = as_server_time(now) if now is not None else get_server_now()
        
        # 检查日期范围
        start_time = self._parse_datetime(shop.get("start_time"))
        end_time = self._parse_datetime(shop.get("end_time"))
        if start_time and now < start_time:
            return "商店尚未开放"
        if end_time and now > end_time:
            return "商店已关闭"
        
        # 检查每日时段
        daily_start = shop.get("daily_start_time")
        daily_end = shop.get("daily_end_time")
        if daily_start and daily_end:
            current_time = now.time()
            try:
                start_hour, start_min = map(int, daily_start.split(":"))
                end_hour, end_min = map(int, daily_end.split(":"))
                start_time_today = datetime.combine(now.date(), datetime.min.time().replace(hour=start_hour, minute=start_min))
                end_time_today = datetime.combine(now.date(), datetime.min.time().replace(hour=end_hour, minute=end_min))
                
                # 处理跨日情况（如21:00-04:00）
                if start_time_today <= end_time_today:
                    # 同一天内的时间段
                    if not (start_time_today <= now <= end_time_today):
                        return f"商店营业时间：{daily_start}-{daily_end}"
                else:
                    # 跨日的时间段
                    if not (now >= start_time_today or now <= end_time_today):
                        return f"商店营业时间：{daily_start}-{daily_end}"
            except (ValueError, IndexError):
                pass  # 忽略时间格式错误
        
        return None

    def _check_item_availability(self, item: Dict[str, Any], now=None) -> Optional[str]:
        """检查商品是否可用，返回错误消息或None"""
        if not item.get("is_active", True):
            return "商品未启用"
        
        now = as_server_time(now) if now is not None else get_server_now()
        
        # 检查时间范围
        start_time = self._parse_datetime(item.get("start_time"))
        end_time = self._parse_datetime(item.get("end_time"))
        if start_time and now < start_time:
            return "商品尚未开售"
        if end_time and now > end_time:
            return "商品已过期"
        
        return None

    # ---- 商店管理 ----
    def get_shops(self) -> Dict[str, Any]:
        """获取所有活跃商店"""
        if not self.shop_repo:
            return {"success": True, "shops": []}
        
        shops = self.shop_repo.get_active_shops()
        return {"success": True, "shops": shops}

    def get_shop_details(self, shop_id: int) -> Dict[str, Any]:
        """获取商店详情和商品列表"""
        if not self.shop_repo:
            return {"success": False, "message": "商店系统未初始化"}
        
        shop = self.shop_repo.get_shop_by_id(shop_id)
        if not shop:
            return {"success": False, "message": "商店不存在"}
        
        # 检查商店可用性
        availability_error = self._check_shop_availability(shop)
        if availability_error:
            return {"success": False, "message": availability_error}
        
        # 获取商店商品
        items = self.shop_repo.get_shop_items(shop_id)
        items_with_details = []
        
        for item in items:
            # 检查商品可用性
            item_error = self._check_item_availability(item)
            if item_error:
                continue  # 跳过不可用的商品
            
            # 获取成本和奖励
            costs = self.shop_repo.get_item_costs(item["item_id"])
            rewards = self.shop_repo.get_item_rewards(item["item_id"])
            
            items_with_details.append({
                "item": item,
                "costs": costs,
                "rewards": rewards,
            })
        
        return {
            "success": True,
            "shop": shop,
            "items": items_with_details
        }

    # ---- 商品购买 ----
    @account_action
    def purchase_item(self, user_id: str, item_id: int, quantity: int = 1) -> Dict[str, Any]:
        """购买商店商品（已使用递归回溯算法优化OR逻辑）"""
        if not self.shop_repo:
            return {"success": False, "message": "商店系统未初始化"}
        
        if quantity <= 0:
            return {"success": False, "message": "数量必须大于0"}
        
        try:
            with self.user_repo.write_transaction() as conn:
                now_local = as_game_time(get_now())
                # 获取商品信息
                item = self.shop_repo.get_shop_item_by_id(item_id, conn=conn)
                if not item:
                    return {"success": False, "message": "商品不存在"}

                # 检查商品可用性
                item_error = self._check_item_availability(item, now=now_local)
                if item_error:
                    return {"success": False, "message": item_error}

                # 获取商店信息并检查可用性
                shop = self.shop_repo.get_shop_by_id(item["shop_id"], conn=conn)
                if not shop:
                    return {"success": False, "message": "商店不存在"}

                shop_error = self._check_shop_availability(shop, now=now_local)
                if shop_error:
                    return {"success": False, "message": shop_error}

                # 获取用户信息
                user = self.user_repo.get_by_id(user_id, conn=conn)
                if not user:
                    return {"success": False, "message": "找不到玩家资料，请确认已注册"}

                # 库存检查
                if item.get("stock_total") is not None:
                    available_stock = item["stock_total"] - item.get("stock_sold", 0)
                    if available_stock < quantity:
                        return {"success": False, "message": f"库存不足，剩余 {available_stock} 个"}

                # 限购检查
                if item.get("per_user_limit") is not None:
                    purchased_total = self.shop_repo.get_user_purchased_count(user_id, item_id, conn=conn)
                    if purchased_total + quantity > item["per_user_limit"]:
                        remaining = item["per_user_limit"] - purchased_total
                        if remaining <= 0:
                            return {"success": False, "message": f"该商品限购 {item['per_user_limit']} 个，你已购买完毕"}
                        else:
                            return {"success": False, "message": f"超过个人限购，还可购买 {remaining} 个"}

                if item.get("per_user_daily_limit") is not None and item["per_user_daily_limit"] > 0:
                    # 处理每日限购：数据库记录时间为UTC（SQLite CURRENT_TIMESTAMP），需将本地零点换算为UTC
                    local_midnight = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
                    start_of_day_utc = local_midnight.astimezone(timezone.utc).replace(tzinfo=None)
                    purchased_today = self.shop_repo.get_user_purchased_count(user_id, item_id, since=start_of_day_utc, conn=conn)
                    if purchased_today + quantity > item["per_user_daily_limit"]:
                        remaining = item["per_user_daily_limit"] - purchased_today
                        if remaining <= 0:
                            return {"success": False, "message": f"该商品每日限购 {item['per_user_daily_limit']} 个，你今日已购买完毕"}
                        else:
                            return {"success": False, "message": f"超过今日限购，今日还可购买 {remaining} 个"}

                # --- 核心购买逻辑重构 ---

                # 1. 解析成本结构
                costs_db = self.shop_repo.get_item_costs(item_id, conn=conn)
                cost_structure = self._get_cost_structure(costs_db, quantity)
                and_costs = cost_structure["and_costs"]
                or_choices = cost_structure["or_choices"]

                # 2. 获取用户可用资源的快照
                user_resources_copy = self._get_user_resources_copy(user, conn=conn)

                # 3. 检查并从快照中扣除必须的 AND 成本
                can_pay_and, resources_after_and = self._check_and_get_remaining_resources(user_resources_copy, and_costs)
                if not can_pay_and:
                    # 使用旧的检查方法来生成具体的错误消息
                    final_check = self._check_user_resources(user, and_costs, conn=conn)
                    return {"success": False, "message": f"核心资源不足: {final_check.get('message', '未知错误')}"}

                # 4. 使用回溯算法为 OR 部分寻找一个可行的支付组合
                or_solution = self._find_payable_combination(or_choices, resources_after_and)

                if or_solution is None:
                    return {"success": False, "message": "支付条件不足，无法找到满足所有选项的物品组合"}

                # 5. 合并最终成本
                final_total_costs = and_costs.copy()
                for cost_part in or_solution:
                    self._merge_costs(final_total_costs, cost_part)

                # 6. 执行真实的交易
                self._deduct_costs(user, final_total_costs, conn=conn)
                rewards = self.shop_repo.get_item_rewards(item_id, conn=conn)
                obtained_items, reward_coins = self._give_rewards(user_id, rewards, quantity, conn=conn)

                self.shop_repo.increase_item_sold(item_id, quantity, conn=conn)
                purchased_at = now_local.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                self.shop_repo.add_purchase_record(user_id, item_id, quantity, conn=conn, purchased_at=purchased_at)
        except (sqlite3.Error, InsufficientFishQuantityError, ValueError):
            logger.error(f"商店结算失败 ({user_id}, 商品 {item_id})", exc_info=True)
            return {"success": False, "message": "购买未完成，请稍后重试"}

        self.user_repo.record_balance_statistics(user_id, -final_total_costs.get("coins", 0), source="user_balance_update")
        self.user_repo.record_balance_statistics(user_id, reward_coins, source="user_balance_update")

        success_message = f"✅ 购买成功：{item['name']} x{quantity}"
        if obtained_items:
            unique_items = list(set(obtained_items))
            success_message += f"\n📦 获得物品：\n" + "\n".join([f"  • {item}" for item in unique_items])
        
        return {"success": True, "message": success_message}

    def _merge_costs(self, base_costs: Dict, new_costs: Dict) -> None:
        """Merge costs, keeping different qualities of the same fish separate."""
        base_costs["coins"] = base_costs.get("coins", 0) + new_costs.get("coins", 0)
        base_costs["premium"] = base_costs.get("premium", 0) + new_costs.get("premium", 0)

        for category in ["items", "fish", "rods", "accessories"]:
            merged = base_costs.setdefault(category, {})
            for item_id, quantity in new_costs.get(category, {}).items():
                merged[item_id] = merged.get(item_id, 0) + quantity

    def _get_cost_structure(self, costs: List[Dict[str, Any]], quantity: int) -> Dict[str, Any]:
        """解析数据库成本，返回包含必须成本(and_costs)和可选成本组(or_choices)的结构"""
        if not costs:
            return {"and_costs": {}, "or_choices": []}

        groups = {}
        for cost in costs:
            group_id = cost.get("group_id") or 0
            if group_id not in groups:
                groups[group_id] = []
            groups[group_id].append(cost)

        and_costs = {"coins": 0, "premium": 0, "items": {}, "fish": {}, "rods": {}, "accessories": {}}
        or_choices = []

        def _get_cost_dict(cost_item: Dict, qty: int) -> Dict:
            cost_type = cost_item["cost_type"]
            amount = cost_item["cost_amount"] * qty
            item_id = cost_item.get("cost_item_id")
            quality_level = cost_item.get("quality_level", 0)  # 获取品质等级
            plural_map = {"item": "items", "fish": "fish", "rod": "rods", "accessory": "accessories"}
            if cost_type in ["coins", "premium"]:
                return {cost_type: amount}
            elif cost_type in plural_map and item_id:
                key = (item_id, quality_level or 0) if cost_type == "fish" else item_id
                return {plural_map[cost_type]: {key: amount}}
            return {}

        # 确保OR选项按某种稳定顺序处理，例如group_id
        sorted_groups = sorted(groups.items(), key=lambda item: item[0])

        for group_id, group_costs in sorted_groups:
            relation = group_costs[0].get("cost_relation", "and") if len(group_costs) > 1 else "and"

            if relation == "and":
                for cost in group_costs:
                    self._merge_costs(and_costs, _get_cost_dict(cost, quantity))
            elif relation == "or":
                current_or_group = [_get_cost_dict(c, quantity) for c in group_costs if _get_cost_dict(c, quantity)]
                if current_or_group:
                    or_choices.append(current_or_group)

        return {"and_costs": and_costs, "or_choices": or_choices}
    
    def _get_user_resources_copy(self, user: Any, *, conn) -> Dict[str, Any]:
        """获取用户当前可用资源的快照字典，支持鱼类品质"""
        resources = {
            "coins": user.coins,
            "premium": user.premium_currency,
            "items": self.inventory_repo.get_user_item_inventory(user.user_id, conn=conn),
            "fish": {}, # 结构: {fish_id: {quality_level: count}}
            "rods": {},
            "accessories": {}
        }
        
        # 合并鱼塘和水族箱的鱼，并按品质区分
        fish_inventory = self.inventory_repo.get_fish_inventory(user.user_id, conn=conn)
        aquarium_inventory = self.inventory_repo.get_aquarium_inventory(user.user_id, conn=conn)
        
        for fish_item in fish_inventory + aquarium_inventory:
            fish_id = fish_item.fish_id
            quality = fish_item.quality_level
            if fish_id not in resources["fish"]:
                resources["fish"][fish_id] = {}
            resources["fish"][fish_id][quality] = resources["fish"][fish_id].get(quality, 0) + fish_item.quantity

        # 鱼竿和饰品只计入未锁定且未装备的
        for rod in self.inventory_repo.get_user_rod_instances(user.user_id, conn=conn):
            if not rod.is_in_showcase and not rod.is_locked and not rod.is_equipped:
                resources["rods"][rod.rod_id] = resources["rods"].get(rod.rod_id, 0) + 1
        for acc in self.inventory_repo.get_user_accessory_instances(user.user_id, conn=conn):
            if not acc.is_in_showcase and not acc.is_locked and not acc.is_equipped:
                resources["accessories"][acc.accessory_id] = resources["accessories"].get(acc.accessory_id, 0) + 1
        
        return resources

    def _check_and_get_remaining_resources(self, resources: Dict, cost: Dict) -> Tuple[bool, Optional[Dict]]:
        """在资源副本上检查并模拟扣除，返回是否成功和扣除后的新副本（支持鱼类品质）"""
        res_copy = copy.deepcopy(resources)
        
        if res_copy.get("coins", 0) < cost.get("coins", 0): return (False, None)
        res_copy["coins"] -= cost.get("coins", 0)

        if res_copy.get("premium", 0) < cost.get("premium", 0): return (False, None)
        res_copy["premium"] -= cost.get("premium", 0)

        for category in ["items", "rods", "accessories"]:
            if category in cost:
                for item_id_str, need_qty in cost[category].items():
                    item_id = int(item_id_str)
                    if res_copy.get(category, {}).get(item_id, 0) < need_qty:
                        return (False, None)
                    res_copy[category][item_id] -= need_qty
        
        # 单独处理鱼类，因为其结构特殊
        for (fish_id, quality), need_qty in cost.get("fish", {}).items():
            available = res_copy["fish"].get(fish_id, {})
            if available.get(quality, 0) < need_qty:
                return (False, None)
            available[quality] = available.get(quality, 0) - need_qty

        return (True, res_copy)

    def _find_payable_combination(
        self, or_choices: List[List[Dict]], resources: Dict
    ) -> Optional[List[Dict]]:
        """使用递归回溯寻找一个可行的支付组合"""
        if not or_choices:
            return []

        first_group = or_choices[0]
        remaining_groups = or_choices[1:]

        for option_cost in first_group:
            can_pay, resources_after_pay = self._check_and_get_remaining_resources(resources, option_cost)
            if can_pay:
                result = self._find_payable_combination(remaining_groups, resources_after_pay)
                if result is not None:
                    return [option_cost] + result
        
        return None

    def _check_user_resources(self, user: Any, costs: Dict[str, Any], *, conn) -> Dict[str, Any]:
        """检查用户是否有足够资源"""
        # 检查金币
        if costs.get("coins", 0) > 0 and user.coins < costs["coins"]:
            return {"success": False, "message": f"金币不足，需要 {costs['coins']} 金币"}
        
        # 检查高级货币
        if costs.get("premium", 0) > 0 and user.premium_currency < costs["premium"]:
            return {"success": False, "message": f"高级货币不足，需要 {costs['premium']}"}
        
        # 检查道具
        if costs.get("items"):
            inv_items = self.inventory_repo.get_user_item_inventory(user.user_id, conn=conn)
            for item_id, need_qty in costs["items"].items():
                if inv_items.get(item_id, 0) < need_qty:
                    tpl = self.item_template_repo.get_item_by_id(item_id)
                    name = tpl.name if tpl else str(item_id)
                    return {"success": False, "message": f"道具不足：{name} x{need_qty}"}
        
        if costs.get("fish"):
            owned_fish = self.inventory_repo.get_fish_inventory(user.user_id, conn=conn)
            owned_fish += self.inventory_repo.get_aquarium_inventory(user.user_id, conn=conn)
            for (fish_id, quality), required in costs["fish"].items():
                available = sum(
                    fish.quantity for fish in owned_fish
                    if fish.fish_id == fish_id and fish.quality_level == quality
                )
                if available < required:
                    template = self.item_template_repo.get_fish_by_id(fish_id)
                    name = template.name if template else str(fish_id)
                    label = "✨高品质" if quality == 1 else "普通"
                    return {"success": False, "message": f"{label}鱼类不足：{name} x{required}（当前有 {available} 条）"}

        # 检查鱼竿（排除上锁和装备中的）
        if costs.get("rods"):
            user_rods = self.inventory_repo.get_user_rod_instances(user.user_id, conn=conn)
            available_rods = {}
            
            for rod in user_rods:
                if not rod.is_in_showcase and not rod.is_locked and not rod.is_equipped:  # 排除展示柜、上锁和装备中的鱼竿
                    rod_id = rod.rod_id
                    available_rods[rod_id] = available_rods.get(rod_id, 0) + 1
            
            for rod_id, need_qty in costs["rods"].items():
                if available_rods.get(rod_id, 0) < need_qty:
                    rod_tpl = self.item_template_repo.get_rod_by_id(rod_id)
                    name = rod_tpl.name if rod_tpl else str(rod_id)
                    return {"success": False, "message": f"可用鱼竿不足：{name} x{need_qty}（已排除上锁和装备中的鱼竿）"}
        
        # 检查饰品（排除上锁和装备中的）
        if costs.get("accessories"):
            user_accessories = self.inventory_repo.get_user_accessory_instances(user.user_id, conn=conn)
            available_accessories = {}
            
            for accessory in user_accessories:
                if not accessory.is_in_showcase and not accessory.is_locked and not accessory.is_equipped:  # 排除展示柜、上锁和装备中的饰品
                    accessory_id = accessory.accessory_id
                    available_accessories[accessory_id] = available_accessories.get(accessory_id, 0) + 1
            
            for accessory_id, need_qty in costs["accessories"].items():
                if available_accessories.get(accessory_id, 0) < need_qty:
                    accessory_tpl = self.item_template_repo.get_accessory_by_id(accessory_id)
                    name = accessory_tpl.name if accessory_tpl else str(accessory_id)
                    return {"success": False, "message": f"可用饰品不足：{name} x{need_qty}（已排除上锁和装备中的饰品）"}
        
        return {"success": True}

    def _deduct_costs(self, user: Any, costs: Dict[str, Any], *, conn) -> None:
        """扣除用户资源"""
        coins = costs.get("coins", 0)
        premium = costs.get("premium", 0)
        if (coins or premium) and not self.user_repo.apply_balance_delta(
            conn, user.user_id, coins_delta=-coins, premium_currency_delta=-premium,
            required_coins=coins, required_premium_currency=premium,
        ):
            raise ValueError("商店结算时余额不足")

        # 扣除道具
        if costs.get("items"):
            for item_id, need_qty in costs["items"].items():
                self.inventory_repo.decrease_item_quantity(user.user_id, item_id, need_qty, conn=conn)
        
        for (fish_id, quality), required in costs.get("fish", {}).items():
            self.inventory_repo.deduct_fish_smart(user.user_id, fish_id, required, quality, conn=conn)

        # 扣除鱼竿（排除上锁和装备中的）
        if costs.get("rods"):
            user_rods = self.inventory_repo.get_user_rod_instances(user.user_id, conn=conn)
            for rod_id_str, need_qty in costs["rods"].items():
                rod_id = int(rod_id_str) # 确保 rod_id 是整数
                remaining_qty = need_qty
                for rod in user_rods:
                    if remaining_qty <= 0:
                        break
                    if (rod.rod_id == rod_id and 
                        not rod.is_in_showcase and
                        not rod.is_locked and 
                        not rod.is_equipped):
                        # 删除这个鱼竿实例
                        self.inventory_repo.delete_rod_instance(rod.rod_instance_id, conn=conn)
                        remaining_qty -= 1
                if remaining_qty:
                    raise ValueError("结算时可用鱼竿不足")
        
        # 扣除饰品（排除上锁和装备中的）
        if costs.get("accessories"):
            user_accessories = self.inventory_repo.get_user_accessory_instances(user.user_id, conn=conn)
            for accessory_id_str, need_qty in costs["accessories"].items():
                accessory_id = int(accessory_id_str) # 确保 accessory_id 是整数
                remaining_qty = need_qty
                for accessory in user_accessories:
                    if remaining_qty <= 0:
                        break
                    if (accessory.accessory_id == accessory_id and 
                        not accessory.is_in_showcase and
                        not accessory.is_locked and 
                        not accessory.is_equipped):
                        # 删除这个饰品实例
                        self.inventory_repo.delete_accessory_instance(accessory.accessory_instance_id, conn=conn)
                        remaining_qty -= 1
                if remaining_qty:
                    raise ValueError("结算时可用饰品不足")

    def _give_rewards(self, user_id: str, rewards: List[Dict[str, Any]], quantity: int, *, conn) -> Tuple[List[str], int]:
        """发放奖励并返回获得的物品列表"""
        obtained_items = []
        coins = 0
        
        for _ in range(quantity):
            for reward in rewards:
                reward_type = reward["reward_type"]
                reward_item_id = reward.get("reward_item_id")
                reward_quantity = reward.get("reward_quantity", 1)
                reward_refine_level = reward.get("reward_refine_level")
                
                if reward_type == "rod" and reward_item_id:
                    rod_tpl = self.item_template_repo.get_rod_by_id(reward_item_id)
                    self.inventory_repo.add_rod_instance(
                        user_id=user_id,
                        rod_id=reward_item_id,
                        durability=rod_tpl.durability if rod_tpl else None,
                        refine_level=reward_refine_level or 1,
                        conn=conn,
                    )
                    if rod_tpl:
                        obtained_items.append(f"🎣 {rod_tpl.name}")
                
                elif reward_type == "accessory" and reward_item_id:
                    accessory_tpl = self.item_template_repo.get_accessory_by_id(reward_item_id)
                    self.inventory_repo.add_accessory_instance(
                        user_id, reward_item_id, refine_level=reward_refine_level or 1, conn=conn,
                    )
                    if accessory_tpl:
                        obtained_items.append(f"💍 {accessory_tpl.name}")
                
                elif reward_type == "bait" and reward_item_id:
                    bait_tpl = self.item_template_repo.get_bait_by_id(reward_item_id)
                    self.inventory_repo.update_bait_quantity(user_id, reward_item_id, reward_quantity, conn=conn)
                    if bait_tpl:
                        obtained_items.append(f"🪱 {bait_tpl.name} x{reward_quantity}")
                
                elif reward_type == "item" and reward_item_id:
                    item_tpl = self.item_template_repo.get_item_by_id(reward_item_id)
                    self.inventory_repo.update_item_quantity(user_id, reward_item_id, reward_quantity, conn=conn)
                    if item_tpl:
                        obtained_items.append(f"🎁 {item_tpl.name} x{reward_quantity}")
                
                elif reward_type == "fish" and reward_item_id:
                    fish_tpl = self.item_template_repo.get_fish_by_id(reward_item_id)
                    if fish_tpl:
                        # 从数据库获取奖励的品质等级设置
                        quality_level = reward.get("quality_level", 0)
                        coins_chance = 0.0
                        if getattr(fish_tpl, "sell_currency", "coins") != "premium":
                            coins_chance = get_user_coins_chance_by_repo(
                                self.inventory_repo, self.item_template_repo, user_id
                            )
                        unit_value = calculate_fish_unit_value(
                            fish_tpl.base_value, quality_level, coins_chance
                        )
                        # 调用水族箱的库存更新方法
                        self.inventory_repo.update_aquarium_fish_quantity(
                            user_id,
                            reward_item_id,
                            reward_quantity,
                            quality_level,
                            unit_value,
                            conn=conn,
                        )
                        
                        quality_label = " ✨高品质" if quality_level == 1 else ""
                        obtained_items.append(f"🐠 {fish_tpl.name}{quality_label} x{reward_quantity} (放入水族箱)")
                
                elif reward_type == "coins":
                    coins += reward_quantity
                    obtained_items.append(f"💰 金币 x{reward_quantity}")
        if coins and not self.user_repo.apply_balance_delta(conn, user_id, coins_delta=coins):
            raise ValueError("商店金币奖励无法入账")
        return obtained_items, coins

    # ---- 兼容性方法（向后兼容旧系统） ----
    def get_shop_listings(self) -> Dict[str, Any]:
        """获取商店商品列表（兼容旧接口）"""
        result: Dict[str, Any] = {"success": True}
        if not self.shop_repo:
            result["offers"] = []
            return result
        
        offers = self.shop_repo.get_active_offers()
        offers_view: List[Dict[str, Any]] = []
        
        for offer in offers:
            costs = self.shop_repo.get_item_costs(offer["item_id"])
            rewards = self.shop_repo.get_item_rewards(offer["item_id"])
            offers_view.append({
                "offer": offer,
                "costs": costs,
                "rewards": rewards,
            })
        
        result["offers"] = offers_view
        return result

    def buy_item(self, user_id: str, item_type: str, item_template_id: int, quantity: int = 1) -> Dict[str, Any]:
        """旧商店购买接口（已废弃）"""
        return {"success": False, "message": "旧商店购买已废弃，请使用新的商店系统"}

    def purchase_offer(self, user_id: str, offer_id: int, quantity: int = 1) -> Dict[str, Any]:
        """购买商品（兼容旧接口）"""
        return self.purchase_item(user_id, offer_id, quantity)

    def purchase_in_shop(self, user_id: str, shop_id: int, offer_id: int, quantity: int = 1) -> Dict[str, Any]:
        """在指定商店购买商品（兼容旧接口）"""
        return self.purchase_item(user_id, offer_id, quantity)
