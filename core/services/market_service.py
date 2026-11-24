from ..utils import get_server_now, as_server_time
from .stock.legacy_settlement import legacy_buy_stopped
from typing import Dict, Any, Optional
from datetime import datetime, timedelta
import sqlite3

from astrbot.api import logger
# 导入仓储接口和领域模型
from ..repositories.abstract_repository import (
    AbstractMarketRepository,
    AbstractInventoryRepository,
    AbstractUserRepository,
    AbstractLogRepository,
    AbstractItemTemplateRepository,
    AbstractExchangeRepository,
)
from ..domain.models import MarketListing, TaxRecord, UserCommodity
from .account_lock import account_action, locked_accounts


class MarketService:
    """封装与玩家交易市场相关的业务逻辑"""
    

    def __init__(
        self,
        market_repo: AbstractMarketRepository,
        inventory_repo: AbstractInventoryRepository,
        user_repo: AbstractUserRepository,
        log_repo: AbstractLogRepository,
        item_template_repo: AbstractItemTemplateRepository,
        exchange_repo: AbstractExchangeRepository,
        config: Dict[str, Any]
    ):
        self.market_repo = market_repo
        self.inventory_repo = inventory_repo
        self.user_repo = user_repo
        self.log_repo = log_repo
        self.item_template_repo = item_template_repo
        self.exchange_repo = exchange_repo
        self.config = config
        
        # 确保虚拟市场用户存在（用于托管上架的装备）
        self._ensure_market_user_exists()

    def _ensure_market_user_exists(self):
        """确保虚拟市场用户存在，用于托管上架的装备实例"""
        market_user_id = "MARKET"
        
        # 检查市场用户是否已存在
        if not self.user_repo.check_exists(market_user_id):
            # 创建虚拟市场用户
            from ..domain.models import User
            market_user = User(
                user_id=market_user_id,
                nickname="[系统-市场托管]",
                created_at=get_server_now(),
                coins=0,
                premium_currency=0,
                is_system=True,
            )
            self.user_repo.add(market_user)
            logger.info("创建虚拟市场用户(MARKET)用于托管上架装备")

    def cleanup_expired_listings(self):
        """Return old listings and discard spoiled commodities."""
        listings, _ = self.market_repo.get_all_listings()
        now = get_server_now()
        for listing in listings:
            if self._listing_due(listing, now):
                self._delist(listing.market_id, due_only=True)

    def get_market_listings(self) -> Dict[str, Any]:
        """
        提供查看市场所有商品的功能。
        """
        try:
            # 每次查看市场前，先执行清理
            self.cleanup_expired_listings()

            # 获取所有商品（不分页）
            listings, _ = self.market_repo.get_all_listings()
            # 按物品类型分组，便于前端展示
            rods = [item for item in listings if item.item_type == "rod"]
            accessories = [item for item in listings if item.item_type == "accessory"]
            items = [item for item in listings if item.item_type == "item"]
            fish = [item for item in listings if item.item_type == "fish"]
            commodities = [item for item in listings if item.item_type == "commodity"]
            return {
                "success": True,
                "rods": rods,
                "accessories": accessories,
                "items": items,
                "fish": fish,
                "commodities": commodities
            }
        except Exception as e:
            return {"success": False, "message": f"获取市场列表失败: {e}"}

    def _validate_rod_listing(self, user_id: str, item_instance_id: int, *, conn) -> Dict[str, Any]:
        """验证鱼竿上架"""
        user_items = self.inventory_repo.get_user_rod_instances(user_id, conn=conn)
        item_to_list = next((i for i in user_items if i.rod_instance_id == item_instance_id), None)
        if not item_to_list:
            return {"success": False, "message": "鱼竿不存在或不属于你"}
        if item_to_list.is_equipped:
            return {"success": False, "message": "不能上架正在装备的鱼竿"}
        if getattr(item_to_list, 'is_in_showcase', False):
            return {"success": False, "message": "该鱼竿正处于展示柜中，请先将其从展示柜取出后再上架"}
        if item_to_list.is_locked:
            return {"success": False, "message": "该鱼竿已锁定，无法上架"}
        
        item_template_id = item_to_list.rod_id
        rod_template = self.item_template_repo.get_rod_by_id(item_template_id)
        return {
            "success": True,
            "item_template_id": item_template_id,
            "item_name": rod_template.name if rod_template else None,
            "item_description": rod_template.description if rod_template else None,
            "item_refine_level": item_to_list.refine_level,
            "expires_at": None
        }

    def _validate_accessory_listing(self, user_id: str, item_instance_id: int, *, conn) -> Dict[str, Any]:
        """验证饰品上架"""
        user_items = self.inventory_repo.get_user_accessory_instances(user_id, conn=conn)
        item_to_list = next((i for i in user_items if i.accessory_instance_id == item_instance_id), None)
        if not item_to_list:
            return {"success": False, "message": "饰品不存在或不属于你"}
        if item_to_list.is_equipped:
            return {"success": False, "message": "不能上架正在装备的饰品"}
        if getattr(item_to_list, 'is_in_showcase', False):
            return {"success": False, "message": "该饰品正处于展示柜中，请先将其从展示柜取出后再上架"}
        if item_to_list.is_locked:
            return {"success": False, "message": "该饰品已锁定，无法上架"}
        
        item_template_id = item_to_list.accessory_id
        accessory_template = self.item_template_repo.get_accessory_by_id(item_template_id)
        return {
            "success": True,
            "item_template_id": item_template_id,
            "item_name": accessory_template.name if accessory_template else None,
            "item_description": accessory_template.description if accessory_template else None,
            "item_refine_level": item_to_list.refine_level,
            "expires_at": None
        }

    def _validate_item_listing(self, user_id: str, item_instance_id: int, quantity: int, *, conn) -> Dict[str, Any]:
        """验证道具上架"""
        user_item_inventory = self.inventory_repo.get_user_item_inventory(user_id, conn=conn)
        if item_instance_id not in user_item_inventory or user_item_inventory[item_instance_id] <= 0:
            return {"success": False, "message": "道具不存在或数量不足"}
        
        current_quantity = user_item_inventory[item_instance_id]
        if current_quantity < quantity:
            return {"success": False, "message": f"道具数量不足，当前有 {current_quantity} 个，需要 {quantity} 个"}
        
        item_template_id = item_instance_id
        item_template = self.item_template_repo.get_item_by_id(item_template_id)
        return {
            "success": True,
            "item_template_id": item_template_id,
            "item_name": item_template.name if item_template else None,
            "item_description": item_template.description if item_template else None,
            "item_refine_level": 1,
            "expires_at": None
        }

    def _validate_fish_listing(self, user_id: str, item_instance_id: int, quantity: int, quality_level: int, *, conn) -> Dict[str, Any]:
        """验证鱼类上架"""
        fish_inventory = self.inventory_repo.get_fish_inventory(user_id, conn=conn)
        fish_item = next(
            (item for item in fish_inventory
             if item.fish_id == item_instance_id
             and item.quality_level == quality_level
             and item.quantity >= quantity),
            None,
        )
        
        if not fish_item or fish_item.quantity < quantity:
            quality_label = "✨高品质" if quality_level == 1 else "普通"
            available_quantity = fish_item.quantity if fish_item else 0
            return {"success": False, "message": f"{quality_label}鱼类数量不足，当前有 {available_quantity} 条，需要 {quantity} 条"}
        
        item_template_id = item_instance_id
        fish_template = self.item_template_repo.get_fish_by_id(item_template_id)
        return {
            "success": True,
            "item_template_id": item_template_id,
            "item_name": fish_template.name if fish_template else None,
            "item_description": fish_template.description if fish_template else None,
            "item_refine_level": 1,
            "expires_at": None,
            "unit_value": fish_item.unit_value,
        }

    def _validate_commodity_listing(self, user_id: str, item_instance_id: int, quantity: int, *, conn) -> Dict[str, Any]:
        """验证大宗商品上架"""
        user_commodity = self.exchange_repo.get_user_commodity_by_instance_id(item_instance_id, conn=conn)
        if not user_commodity or user_commodity.user_id != user_id:
            return {"success": False, "message": "大宗商品不存在或不属于你"}
        if user_commodity.quantity < quantity:
            return {"success": False, "message": f"数量不足，你只有 {user_commodity.quantity} 份"}
        
        commodity_template = self.exchange_repo.get_commodity_by_id(user_commodity.commodity_id, conn=conn)
        item_template_id = user_commodity.commodity_id
        
        if self._commodity_expired(user_commodity.expires_at, get_server_now()):
            return {"success": False, "message": "大宗商品已腐败，无法上架"}
        if not commodity_template:
            return {"success": False, "message": "大宗商品模板不存在"}

        return {
            "success": True,
            "item_template_id": item_template_id,
            "item_name": commodity_template.name,
            "item_description": commodity_template.description,
            "item_refine_level": 1,
            "expires_at": user_commodity.expires_at,
            "remaining_quantity": user_commodity.quantity - quantity
        }

    @account_action
    def put_item_on_sale(
        self, user_id: str, item_type: str, item_instance_id: int, price: int,
        is_anonymous: bool = False, quantity: int = 1, quality_level: int = 0,
    ) -> Dict[str, Any]:
        if price <= 0:
            return {"success": False, "message": "上架价格必须大于0"}
        if quantity <= 0:
            return {"success": False, "message": "上架数量必须大于0"}
        if item_type in ("rod", "accessory") and quantity != 1:
            return {"success": False, "message": "每笔装备挂单只能上架一个实例"}

        tax_rate = self.config.get("market", {}).get("listing_tax_rate", 0.02)
        tax_cost = int(price * tax_rate)
        try:
            with self.user_repo.write_transaction() as conn:
                seller = self.user_repo.get_by_id(user_id, conn=conn)
                if item_type == "commodity" and legacy_buy_stopped(conn):
                    return {"success": False, "message": "旧商品已停止上架。"}
                if not seller:
                    return {"success": False, "message": "找不到玩家资料，请确认已注册"}
                if not seller.can_afford(tax_cost):
                    return {"success": False, "message": f"金币不足以支付上架手续费: {tax_cost} 金币"}

                validators = {
                    "rod": (self._validate_rod_listing, ()),
                    "accessory": (self._validate_accessory_listing, ()),
                    "item": (self._validate_item_listing, (quantity,)),
                    "fish": (self._validate_fish_listing, (quantity, quality_level)),
                    "commodity": (self._validate_commodity_listing, (quantity,)),
                }
                if item_type not in validators:
                    return {"success": False, "message": "该类型的物品无法上架"}
                validate, args = validators[item_type]
                details = validate(user_id, item_instance_id, *args, conn=conn)
                if not details["success"]:
                    return details

                now = get_server_now()
                listing = MarketListing(
                    market_id=0, user_id=user_id, seller_nickname=seller.nickname,
                    item_type=item_type, item_id=details["item_template_id"],
                    item_instance_id=item_instance_id if item_type not in ("item", "fish") else None,
                    quantity=quantity, item_name=details["item_name"],
                    item_description=details["item_description"], price=price, listed_at=now,
                    expires_at=details["expires_at"], refine_level=details["item_refine_level"],
                    quality_level=quality_level if item_type == "fish" else 0,
                    is_anonymous=is_anonymous, unit_value=details.get("unit_value"),
                )
                self._take_listing_asset(listing, details.get("remaining_quantity", 0), conn)
                if tax_cost and not self.user_repo.apply_balance_delta(
                    conn, user_id, coins_delta=-tax_cost, required_coins=tax_cost,
                ):
                    raise ValueError("无法扣除市场上架手续费")
                self.log_repo.add_tax_record_in_transaction(conn, TaxRecord(
                    tax_id=0, user_id=user_id, tax_amount=tax_cost, tax_rate=tax_rate,
                    original_amount=price, balance_after=seller.coins - tax_cost,
                    tax_type="市场交易税", timestamp=now,
                ))
                self.market_repo.add_listing(listing, conn=conn)
        except (sqlite3.Error, ValueError):
            logger.error(f"市场上架失败 ({user_id})", exc_info=True)
            return {"success": False, "message": "上架未完成，请稍后重试"}

        self.user_repo.record_balance_statistics(user_id, -tax_cost, source="user_balance_update")
        quantity_text = f" x{quantity}" if quantity > 1 else ""
        return {
            "success": True,
            "message": f"成功将【{listing.item_name}】上架市场{quantity_text}，总价 {price} 金币 (手续费: {tax_cost} 金币)",
        }

    def _take_listing_asset(self, listing, remaining_commodity, conn):
        owner = listing.user_id
        if listing.item_type == "rod":
            self.inventory_repo.transfer_rod_instance_ownership(
                listing.item_instance_id, "MARKET", expected_owner=owner, conn=conn,
            )
        elif listing.item_type == "accessory":
            self.inventory_repo.transfer_accessory_instance_ownership(
                listing.item_instance_id, "MARKET", expected_owner=owner, conn=conn,
            )
        elif listing.item_type == "item":
            self.inventory_repo.update_item_quantity(owner, listing.item_id, -listing.quantity, conn=conn)
        elif listing.item_type == "fish":
            self.inventory_repo.update_fish_quantity(
                owner, listing.item_id, -listing.quantity, listing.quality_level, listing.unit_value, conn=conn,
            )
        elif remaining_commodity:
            self.exchange_repo.update_user_commodity_quantity(
                listing.item_instance_id, remaining_commodity, conn=conn,
            )
        else:
            self.exchange_repo.delete_user_commodity(listing.item_instance_id, conn=conn)

    def get_market_id_by_instance_id(self, item_type: str, instance_id: int) -> Optional[int]:
        """
        根据实例ID查找市场ID
        
        Args:
            item_type: 物品类型 ("rod", "accessory", "commodity")
            instance_id: 实例ID
            
        Returns:
            市场ID，如果未找到返回None
        """
        try:
            listings, _ = self.market_repo.get_all_listings()
            for listing in listings:
                if (listing.item_type == item_type and 
                    listing.item_instance_id == instance_id):
                    return listing.market_id
            return None
        except Exception as e:
            logger.error(f"查找市场ID失败: {e}")
            return None

    def get_market_id_by_fish_id(self, fish_id: int) -> Optional[int]:
        """
        根据鱼类ID查找市场ID
        
        Args:
            fish_id: 鱼类ID
            
        Returns:
            市场ID，如果未找到返回None
        """
        try:
            listings, _ = self.market_repo.get_all_listings()
            for listing in listings:
                if (listing.item_type == "fish" and 
                    listing.item_id == fish_id):
                    return listing.market_id
            return None
        except Exception as e:
            logger.error(f"查找鱼类市场ID失败: {e}")
            return None

    def get_market_id_by_item_id(self, item_id: int) -> Optional[int]:
        """
        根据道具ID查找市场ID
        
        Args:
            item_id: 道具ID
            
        Returns:
            市场ID，如果未找到返回None
        """
        try:
            listings, _ = self.market_repo.get_all_listings()
            for listing in listings:
                if (listing.item_type == "item" and 
                    listing.item_id == item_id):
                    return listing.market_id
            return None
        except Exception as e:
            logger.error(f"查找道具市场ID失败: {e}")
            return None

    def buy_market_item(self, buyer_id: str, market_id: int) -> Dict[str, Any]:
        try:
            candidate = self.market_repo.get_listing_by_id(market_id)
            if not candidate:
                return {"success": False, "message": "该商品不存在或已被购买"}
            if buyer_id == candidate.user_id:
                return {"success": False, "message": "不能购买自己上架的物品，请先下架"}

            with locked_accounts(buyer_id, candidate.user_id), self.user_repo.write_transaction() as conn:
                listing = self.market_repo.get_listing_by_id(market_id, conn=conn)
                if not listing or listing.user_id != candidate.user_id:
                    return {"success": False, "message": "该商品不存在或已被购买"}
                if listing.price != candidate.price:
                    return {"success": False, "message": "商品价格已变化，请查看后重试"}
                if listing.item_type == "commodity" and legacy_buy_stopped(conn):
                    return {"success": False, "message": "旧商品已停止买入。"}
                now = get_server_now()
                if self._listing_due(listing, now):
                    return {"success": False, "message": "该挂单已过期，无法购买"}
                buyer = self.user_repo.get_by_id(buyer_id, conn=conn)
                if not buyer:
                    return {"success": False, "message": "找不到买家的玩家资料"}
                if not self.user_repo.get_by_id(listing.user_id, conn=conn):
                    return {"success": False, "message": "卖家信息丢失，交易无法进行"}
                if listing.item_type == "commodity" and not buyer.exchange_account_status:
                    return {"success": False, "message": "你需要先开通交易所账户才能购买大宗商品"}
                if listing.price <= 0:
                    raise ValueError("挂单价格无效")

                if not self.user_repo.apply_balance_delta(
                    conn, buyer_id, coins_delta=-listing.price, required_coins=listing.price,
                ):
                    return {"success": False, "message": f"金币不足，需要 {listing.price} 金币"}
                if not self.user_repo.apply_balance_delta(conn, listing.user_id, coins_delta=listing.price):
                    raise ValueError("卖家余额无法入账")
                self._deliver_listing_asset(listing, buyer_id, conn, returning=False)
                self.market_repo.remove_listing(market_id, conn=conn)
        except (sqlite3.Error, ValueError):
            logger.error(f"市场购买失败 ({market_id})", exc_info=True)
            return {"success": False, "message": "购买未完成，请稍后重试"}

        self.user_repo.record_balance_statistics(buyer_id, -listing.price, source="user_balance_update")
        self.user_repo.record_balance_statistics(listing.user_id, listing.price, source="user_balance_update")
        quantity_text = f" x{listing.quantity}" if listing.quantity > 1 else ""
        quality_text = " ✨高品质" if listing.item_type == "fish" and listing.quality_level == 1 else ""
        message = f"✅ 成功购买【{listing.item_name}{quality_text}】{quantity_text}，花费 {listing.price} 金币！"
        if listing.item_type == "fish":
            message += "\n🐠 请前往水族箱查收你的鱼类！"
        return {"success": True, "message": message}

    def _deliver_listing_asset(self, listing, user_id, conn, *, returning):
        if listing.item_type == "rod":
            self.inventory_repo.transfer_rod_instance_ownership(
                listing.item_instance_id, user_id, expected_owner="MARKET", conn=conn,
            )
        elif listing.item_type == "accessory":
            self.inventory_repo.transfer_accessory_instance_ownership(
                listing.item_instance_id, user_id, expected_owner="MARKET", conn=conn,
            )
        elif listing.item_type == "item":
            self.inventory_repo.update_item_quantity(user_id, listing.item_id, listing.quantity, conn=conn)
        elif listing.item_type == "fish":
            self.inventory_repo.add_fish_to_aquarium(
                user_id, listing.item_id, listing.quantity, listing.quality_level, listing.unit_value, conn=conn,
            )
        elif listing.item_type == "commodity":
            if returning:
                capacity = self.config.get("exchange", {}).get("capacity", 1000)
                owned = self.exchange_repo.get_user_commodities(user_id, conn=conn)
                if sum(item.quantity for item in owned) + listing.quantity > capacity:
                    raise ValueError("卖家交易所容量不足，无法返还物品")
            now = get_server_now()
            self.exchange_repo.add_user_commodity(UserCommodity(
                instance_id=0, user_id=user_id, commodity_id=listing.item_id, quantity=listing.quantity,
                purchase_price=0 if returning else listing.price, purchased_at=now,
                expires_at=listing.expires_at or now + timedelta(days=3),
            ), conn=conn)
        else:
            raise ValueError(f"不支持的物品类型: {listing.item_type}")

    @staticmethod
    def _local_naive(value):
        return as_server_time(value)

    @classmethod
    def _commodity_expired(cls, expires_at, now):
        return expires_at is not None and cls._local_naive(expires_at) <= now

    @classmethod
    def _listing_due(cls, listing, now):
        return (
            (listing.item_type == "commodity" and cls._commodity_expired(listing.expires_at, now))
            or (listing.listed_at is not None and cls._local_naive(listing.listed_at) < now - timedelta(days=5))
        )

    def _delist(self, market_id, *, owner_id=None, due_only=False):
        try:
            candidate = self.market_repo.get_listing_by_id(market_id)
            if not candidate:
                return {"success": False, "message": "该商品不存在或已被下架"}
            with locked_accounts(candidate.user_id), self.user_repo.write_transaction() as conn:
                listing = self.market_repo.get_listing_by_id(market_id, conn=conn)
                if not listing or listing.user_id != candidate.user_id:
                    return {"success": False, "message": "该商品不存在或已被下架"}
                if owner_id is not None and listing.user_id != owner_id:
                    return {"success": False, "message": "你只能下架自己的商品"}

                now = get_server_now()
                if due_only and not self._listing_due(listing, now):
                    return {"success": False, "message": "该挂单尚未过期"}

                seller = self.user_repo.get_by_id(listing.user_id, conn=conn)
                expired = listing.item_type == "commodity" and self._commodity_expired(listing.expires_at, now)
                if seller and not expired:
                    self._deliver_listing_asset(listing, listing.user_id, conn, returning=True)
                elif owner_id is not None and not seller:
                    return {"success": False, "message": "找不到玩家资料，请确认已注册"}
                self.market_repo.remove_listing(market_id, conn=conn)
        except (sqlite3.Error, ValueError) as exc:
            logger.error(f"市场下架失败 ({market_id})", exc_info=True)
            return {"success": False, "message": f"下架失败: {exc}"}

        if expired:
            message = "商品已下架（大宗商品已腐败）"
        elif not seller:
            message = "商品已下架（卖家不存在，物品已清除）"
        elif owner_id is None:
            message = f"商品已下架，已返还给卖家 {seller.nickname}"
        else:
            quantity_text = f" x{listing.quantity}" if listing.quantity > 1 else ""
            message = f"✅ 成功下架【{listing.item_name}】{quantity_text}，物品已返还到背包/水族箱"
        return {"success": True, "message": message}

    def delist_item(self, user_id: str, market_id: int) -> Dict[str, Any]:
        return self._delist(market_id, owner_id=user_id)

    def get_user_listings(self, user_id: str) -> Dict[str, Any]:
        """
        获取用户在市场上架的所有商品
        """
        try:
            # 获取用户所有商品列表
            all_listings, _ = self.market_repo.get_all_listings()
            user_listings = [listing for listing in all_listings if listing.user_id == user_id]
            
            return {
                "success": True,
                "listings": user_listings,
                "count": len(user_listings)
            }
        except Exception as e:
            logger.error(f"获取用户商品列表时发生错误: {e}")
            return {"success": False, "message": f"获取商品列表失败: {str(e)}"}

    # --- 管理员功能 ---

    def get_all_market_listings_for_admin(self, page: int = 1, per_page: int = 20, 
                                         item_type: str = None, min_price: int = None, 
                                         max_price: int = None, search: str = None) -> Dict[str, Any]:
        """
        为管理员提供分页的市场商品列表，支持筛选和搜索。
        """
        try:
            # 验证分页参数
            if page < 1:
                page = 1
            if per_page < 1:
                per_page = 20
            
            # 从数据库层获取筛选和分页后的数据
            listings, total_items = self.market_repo.get_all_listings(
                page=page,
                per_page=per_page,
                item_type=item_type,
                min_price=min_price,
                max_price=max_price,
                search=search
            )
            
            # 计算分页信息
            total_pages = (total_items + per_page - 1) // per_page if total_items > 0 else 1
            
            # 验证页面范围
            if page > total_pages and total_pages > 0:
                page = total_pages
                # 重新获取数据
                listings, total_items = self.market_repo.get_all_listings(
                    page=page,
                    per_page=per_page,
                    item_type=item_type,
                    min_price=min_price,
                    max_price=max_price,
                    search=search
                )
            
            # 获取统计信息
            all_listings, total_count = self.market_repo.get_all_listings()
            stats = {
                "total_listings": total_count, 
                "filtered_listings": total_items,
                "total_value": sum(item.price * item.quantity for item in listings),
                "rod_count": len([i for i in all_listings if i.item_type == "rod"]),
                "accessory_count": len([i for i in all_listings if i.item_type == "accessory"]),
                "item_count": sum(i.quantity for i in all_listings if i.item_type == "item"),
                "fish_count": sum(i.quantity for i in all_listings if i.item_type == "fish"),
                "commodity_count": sum(i.quantity for i in all_listings if i.item_type == "commodity")
            }
            
            return {
                "success": True, 
                "listings": listings,
                "pagination": {
                    "current_page": page, 
                    "total_pages": total_pages, 
                    "total_items": total_items,
                    "per_page": per_page, 
                    "has_prev": page > 1, 
                    "has_next": page < total_pages
                },
                "stats": stats
            }
        except Exception as e:
            logger.error(f"获取管理员市场列表失败: {e}")
            return {"success": False, "message": f"获取市场列表失败: {e}"}

    def update_market_item_price(self, market_id: int, new_price: int) -> Dict[str, Any]:
        if new_price <= 0:
            return {"success": False, "message": "价格必须大于0"}
        try:
            with self.user_repo.write_transaction() as conn:
                listing = self.market_repo.get_listing_by_id(market_id, conn=conn)
                if not listing:
                    return {"success": False, "message": "商品不存在"}
                old_price = listing.price
                listing.price = new_price
                self.market_repo.update_listing(listing, conn=conn)
        except sqlite3.Error:
            logger.error(f"修改商品价格失败 ({market_id})", exc_info=True)
            return {"success": False, "message": "修改价格失败，请稍后重试"}
        return {"success": True, "message": f"商品价格已从 {old_price} 金币修改为 {new_price} 金币"}

    def remove_market_item_by_admin(self, market_id: int) -> Dict[str, Any]:
        return self._delist(market_id)
