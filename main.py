import os
import json
import asyncio
from uuid import uuid4
from functools import partial, wraps
from datetime import datetime, timedelta
from threading import Lock

from astrbot.api import logger, AstrBotConfig
from astrbot.api.event import AstrMessageEvent, filter, MessageChain
import astrbot.api.message_components as Comp
from astrbot.api.star import Context, Star
from astrbot.core.star.filter.permission import PermissionType

# ==========================================================
# 导入所有仓储层 & 服务层（与旧版保持一致的精确导入）
# ==========================================================
from .core.repositories.sqlite_user_repo import SqliteUserRepository
from .core.repositories.sqlite_update_notice_repo import SqliteUpdateNoticeRepository
from .core.services.update_notice_service import UpdateNoticeService
from .core.repositories.sqlite_item_template_repo import SqliteItemTemplateRepository
from .core.repositories.sqlite_inventory_repo import SqliteInventoryRepository
from .core.repositories.sqlite_gacha_repo import SqliteGachaRepository
from .core.repositories.sqlite_market_repo import SqliteMarketRepository
from .core.repositories.sqlite_shop_repo import SqliteShopRepository
from .core.repositories.sqlite_log_repo import SqliteLogRepository
from .core.repositories.sqlite_achievement_repo import SqliteAchievementRepository
from .core.repositories.sqlite_birthday_repo import SqliteBirthdayRepository
from .core.services.birthday_service import (
    BirthdayService, birthday_group_route, blessing_text,
)
from .core.repositories.sqlite_user_buff_repo import SqliteUserBuffRepository
from .core.repositories.sqlite_red_packet_repo import SqliteRedPacketRepository
from .core.repositories.sqlite_loan_repo import SqliteLoanRepository
from .core.repositories.sqlite_bank_repo import SqliteBankRepository
from .core.repositories.sqlite_cat_repo import SQLiteCatRepository
from .core.repositories.sqlite_notification_repo import SqliteNotificationRepository
from .core.repositories.sqlite_statistics_repo import SqliteStatisticsRepository
from .core.repositories.sqlite_ai_state_repo import SqliteAIPlayerStateRepository
from .core.repositories.sqlite_ai_snapshot_repo import SqliteAIDecisionSnapshotRepository
from .core.repositories.sqlite_hextech_repo import SqliteHextechRepository
from .core.repositories.sqlite_festival_repo import SqliteFestivalRepository
from .core.services.statistics_service import StatisticsService
from .core.services.festival_broadcast import parse_broadcast_groups, send_festival_broadcast
from .core.services.festival_event_service import FestivalEventService
from .core.services.group_at_all import probe_group_at_all
from .core.utils import get_last_reset_time, get_now
from .draw.statistics import draw_period_report_image_async
from .draw.achievement import draw_achievement_completion

from .core.services.data_setup_service import DataSetupService
from .core.services.item_template_service import ItemTemplateService
from .core.services.user_service import UserService
from .core.services.fishing_service import FishingService
from .core.services.inventory_service import InventoryService
from .core.services.shop_service import ShopService
from .core.services.market_service import MarketService
from .core.services.gacha_service import GachaService
from .core.services.achievement_service import AchievementService
from .core.services.daily_activity_service import DailyActivityService
from .core.services.game_mechanics_service import GameMechanicsService
from .core.services.effect_manager import EffectManager
from .core.services.fishing_zone_service import FishingZoneService
from .core.services.stock.service import StockError, StockService
from .core.services.sicbo_service import SicboService
from .core.services.red_packet_service import RedPacketService
from .core.services.loan_service import LoanService
from .core.services.bank_service import BankService
from .core.services.fish_weight_service import FishWeightService
from .core.services.cat_service import CatService
from .core.services.blackjack_service import BlackjackService
from .core.services.slot_service import SlotService
from .core.services.showcase_service import ShowcaseService
from .core.services.hextech_service import HextechService
from .core.services.operation_limit_service import OperationLimitService

from .core.services.ai_player_service import AIPlayerService
from .core.services.ai.feature_extractor import FeatureExtractor
from .core.services.notification_service import NotificationService
from .core.services.ai.broadcast_helper import BroadcastEvent, MENTION_TOKEN

from .handlers.deep_sea_handlers import (
    deep_sea_start,
    deep_sea_explore,
    deep_sea_move_down,
    deep_sea_move_up,
    deep_sea_move_left,
    deep_sea_move_right,
    deep_sea_retreat,
    deep_sea_status,
)

from .core.database.migration import run_migrations
from .core.scheduling import TaskScheduler, latest_calendar_slot
from .core.database.connections import close_thread_connections
from .core.utils import get_server_now
from .core.database.connection_manager import DatabaseConnectionManager

# ==========================================================
# 导入所有指令函数
# ==========================================================
from .handlers import (
    admin_handlers, 
    common_handlers, 
    inventory_handlers, 
    fishing_handlers, 
    market_handlers, 
    social_handlers, 
    gacha_handlers, 
    aquarium_handlers, 
    sicbo_handlers,
    red_packet_handlers,
    loan_handlers,
    bank_handlers,
    blackjack_handlers,
    slot_handlers,
    statistics_handlers,
    showcase_handlers,
)
from .handlers.fishing_handlers import FishingHandlers
from .handlers.aquarium_handlers import AquariumHandlers
from .handlers.stock_handlers import StockHandlers
from .handlers.loan_handlers import LoanHandlers
from .handlers.bank_handlers import BankHandlers
from .handlers.cat_handlers import CatHandlers


_HEXTECH_ADMIN_COMMANDS = {
    "set_blackjack_mode", "toggle_game_module", "modify_coins", "modify_premium",
    "reward_premium", "deduct_premium", "reward_all_coins", "reward_all_premium",
    "deduct_all_coins", "deduct_all_premium", "reward_coins", "deduct_coins",
    "start_admin", "stop_admin", "sync_initial_data", "grant_title", "revoke_title",
    "create_title", "impersonate_start", "impersonate_stop", "reward_all_items",
    "replenish_fish_pools", "cleanup_red_packets", "force_settle_sicbo",
    "set_sicbo_countdown", "set_sicbo_mode", "set_slot_mode", "view_all_loans",
}

_ACHIEVEMENT_COMMANDS = {
    "fish", "sign_in", "makeup_sign_in", "refine_equipment", "gacha", "ten_gacha",
    "deep_sea", "deep_sea_explore", "deep_sea_down", "deep_sea_up",
    "deep_sea_left", "deep_sea_right", "deep_sea_retreat", "sell_all",
    "sell_keep", "sell_everything", "sell_by_rarity", "sell_equipment",
}


def _hextech_prompt_after_command(handler):
    """Apply shared command admission and append first-time Hextech offers."""
    @wraps(handler)
    async def wrapped(self, event, *args, **kwargs):
        sender_id = str(event.get_sender_id())
        is_hextech_reset = False
        is_admin_command = handler.__name__ in _HEXTECH_ADMIN_COMMANDS
        if handler.__name__ == "hextech":
            command_parts = (getattr(event, "message_str", "") or "").strip().split()
            if command_parts:
                first = command_parts[0].lstrip("/")
                action = command_parts[1] if first == "海克斯" and len(command_parts) > 1 else first
                is_hextech_reset = action in {"重置", "发放重置", "统计"}
                is_admin_command = action == "发放重置"

        if is_admin_command or is_hextech_reset:
            effective_user_id = sender_id
        else:
            effective_user_id = str(self._get_effective_user_id(event))

        limit_service = getattr(self, "operation_limit_service", None)
        admission = None
        if limit_service is not None:
            try:
                admission = limit_service.try_acquire(sender_id, effective_user_id)
            except Exception as exc:
                logger.error(f"操作限速检查失败，已拒绝本次操作: {exc}")
                yield event.plain_result("⏳ 当前暂时无法处理操作，请稍后重试。")
                return

            if not admission.accepted:
                if admission.should_notify and admission.notice:
                    yield event.plain_result(admission.notice)
                return

        async def run_command():
            if not is_admin_command:
                await self._trigger_birthday_from_game_command(event)
            async for result in handler(self, event, *args, **kwargs):
                yield result

        async def hextech_followup():
            # /海克斯 is the explicit card UI and handles its own first-use behavior.
            if handler.__name__ == "hextech":
                return

            service = getattr(self, "hextech_service", None)
            if service is None:
                return

            try:
                if handler.__name__ in _HEXTECH_ADMIN_COMMANDS:
                    actor_id = sender_id
                else:
                    actor_id = effective_user_id
                state, created = service.ensure_daily_state(actor_id)
                if created and state is not None:
                    yield event.plain_result(service.render_new_offer_prompt(state, str(actor_id)))
            except Exception as exc:
                logger.error(f"触发每日海克斯候选失败: {exc}")

        if admission is None:
            async for result in run_command():
                yield result
            async for result in hextech_followup():
                yield result
            if handler.__name__ in _ACHIEVEMENT_COMMANDS:
                self._schedule_achievement_check(effective_user_id)
            return

        try:
            command_iterator = run_command()
            limited_stream = limit_service.stream_reserved(
                admission.lease,
                command_iterator,
                after=hextech_followup,
                command_name=handler.__name__,
            )
            try:
                async for result in limited_stream:
                    yield result
                if handler.__name__ in _ACHIEVEMENT_COMMANDS:
                    self._schedule_achievement_check(effective_user_id)
            finally:
                await limit_service.close_iterator(limited_stream)
        finally:
            # stream_reserved is also responsible for release; this idempotent
            # guard covers an exception while constructing the handler iterator.
            admission.lease.release()

    return wrapped


def _close_connections_on_init_failure(initialize):
    @wraps(initialize)
    def wrapped(self, *args, **kwargs):
        try:
            return initialize(self, *args, **kwargs)
        except BaseException:
            close_thread_connections()
            raise
    return wrapped


class FishingPlugin(Star):

    @_close_connections_on_init_failure
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self._terminating = False
        self._main_loop = asyncio.get_event_loop()
        self._ai_broadcast_futures = set()
        self._ai_broadcast_lock = Lock()
        self.config = config
        operation_limit_config = config.get("operation_limit", {})
        self.operation_limit_service = OperationLimitService(operation_limit_config)

        # --- 1. 加载配置 ---
        # 从新的嵌套结构中读取配置
        tax_config = config.get("tax", {})
        self.is_tax = tax_config.get("is_tax", True)  # 是否开启税收
        self.threshold = tax_config.get("threshold", 100000)  # 起征点
        self.step_coins = tax_config.get("step_coins", 100000)
        self.step_rate = tax_config.get("step_rate", 0.01)
        self.max_rate = tax_config.get("max_rate", 0.2)  # 最大税率
        self.min_rate = tax_config.get("min_rate", 0.001)  # 最小税率
        self.area2num = config.get("area2num", 2000)
        self.area3num = config.get("area3num", 500)
        
        # 插件ID
        self.plugin_id = "astrbot_plugin_fishing_again"

        # --- 1.1. 数据与临时文件路径管理 ---
        try:
            # 优先使用框架提供的 get_data_dir 方法
            self.data_dir = self.context.get_data_dir(self.plugin_id)
        except (AttributeError, TypeError):
            # 如果方法不存在或调用失败，则回退到旧的硬编码路径
            logger.warning(f"无法使用 self.context.get_data_dir('{self.plugin_id}'), 将回退到旧的 'data/' 目录。")
            self.data_dir = "data"
        
        self.tmp_dir = os.path.join(self.data_dir, "tmp")
        os.makedirs(self.tmp_dir, exist_ok=True)

        db_path = os.path.join(self.data_dir, "fish.db")
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self.db_manager = DatabaseConnectionManager(db_path)
        
        # --- 1.2. 配置数据完整性检查注释 ---
        # 以下配置项必须在此处从 AstrBotConfig 中提取并放入 game_config，
        # 以确保所有服务在接收 game_config 时能够正确读取配置值
        # 
        # 配置数据流：_conf_schema.json → AstrBotConfig (config) → game_config → 各个服务
        # 
        # 从框架读取嵌套配置
        # 注意：框架会自动解析 _conf_schema.json 中的嵌套对象
        fishing_config = config.get("fishing", {})
        steal_config = config.get("steal", {})
        electric_fish_config = config.get("electric_fish", {})
        deep_sea_config = config.get("deep_sea", {})
        game_global_config = config.get("game", {})
        user_config = config.get("user", {})
        market_config = config.get("market", {})
        sell_prices_config = config.get("sell_prices", {})
        loan_config = config.get("loan", {})  # 新增借贷配置
        avatar_config = config.get("avatar_config", {})
        
        self.game_config = {
            "fishing": {
                "cost": config.get("fish_cost", 10), 
                "cooldown_seconds": fishing_config.get("cooldown_seconds", 180),
                "overflow_breakthrough_enabled": fishing_config.get("overflow_breakthrough_enabled", False)
            },
            "quality_bonus_max_chance": fishing_config.get("quality_bonus_max_chance", 0.35),
            "steal": {
                "cooldown_seconds": steal_config.get("cooldown_seconds", 14400)
            },
            "electric_fish": {
                "enabled": electric_fish_config.get("enabled", True),
                "cooldown_seconds": electric_fish_config.get("cooldown_seconds", 7200),
                "base_success_rate": electric_fish_config.get("base_success_rate", 0.6),
                "failure_penalty_max_rate": electric_fish_config.get("failure_penalty_max_rate", 0.5)
            },
            "wipe_bomb": {
                "max_attempts_per_day": game_global_config.get("wipe_bomb_attempts", 3)
            },
            "wheel_of_fate_daily_limit": game_global_config.get("wheel_of_fate_daily_limit", 3),
            "deep_sea_daily_limit": game_global_config.get("deep_sea_daily_limit", 3),
            "deep_sea_entry_fee_shallow": deep_sea_config.get("entry_fee_shallow", 10000),
            "deep_sea_entry_fee_deep": deep_sea_config.get("entry_fee_deep", 55000),
            "deep_sea_entry_fee_abyss": deep_sea_config.get("entry_fee_abyss", 100000),
            "deep_sea_rounds_shallow": deep_sea_config.get("rounds_shallow", 5),
            "deep_sea_rounds_deep": deep_sea_config.get("rounds_deep", 6),
            "deep_sea_rounds_abyss": deep_sea_config.get("rounds_abyss", 8),
            "deep_sea_gold_cap_multiplier": deep_sea_config.get("gold_cap_multiplier", 3),
            "deep_sea_oxygen_cost_horizontal": deep_sea_config.get("oxygen_cost_horizontal", 6),
            "deep_sea_oxygen_cost_down": deep_sea_config.get("oxygen_cost_down", 14),
            "deep_sea_oxygen_cost_up": deep_sea_config.get("oxygen_cost_up", 8),
            "deep_sea_oxygen_supply_amount": deep_sea_config.get("oxygen_supply_amount", 20),
            "deep_sea_base_reward_ratio": deep_sea_config.get("base_reward_ratio", 0.2),
            "daily_reset_hour": game_global_config.get("daily_reset_hour", 0),
            "rare_fish_pool_refresh_interval_hours": game_global_config.get("rare_fish_pool_refresh_interval_hours", 1),
            "user": {
                "initial_coins": user_config.get("initial_coins", 200)
            },
            "market": {
                "listing_tax_rate": market_config.get("listing_tax_rate", 0.05)
            },
            "tax": {
                "is_tax": self.is_tax,
                "threshold": self.threshold,
                "step_coins": self.step_coins,
                "step_rate": self.step_rate,
                "min_rate": self.min_rate,
                "max_rate": self.max_rate
            },
            "pond_upgrades": [
                { "from": 480, "to": 999, "cost": 50000 },
                { "from": 999, "to": 9999, "cost": 500000 },
                { "from": 9999, "to": 99999, "cost": 50000000 },
                { "from": 99999, "to": 999999, "cost": 5000000000 },
            ],
            "sell_prices": {
                "rod": { 
                    "1": sell_prices_config.get("by_rarity_1", 100),
                    "2": sell_prices_config.get("by_rarity_2", 500),
                    "3": sell_prices_config.get("by_rarity_3", 2000),
                    "4": sell_prices_config.get("by_rarity_4", 5000),
                    "5": sell_prices_config.get("by_rarity_5", 10000),
                    "6": sell_prices_config.get("by_rarity_6", 20000),
                    "7": sell_prices_config.get("by_rarity_7", 50000),
                    "8": sell_prices_config.get("by_rarity_8", 100000),
                    "9": sell_prices_config.get("by_rarity_9", 200000),
                    "10": sell_prices_config.get("by_rarity_10", 500000)
                },
                "accessory": { 
                    "1": sell_prices_config.get("by_rarity_1", 100),
                    "2": sell_prices_config.get("by_rarity_2", 500),
                    "3": sell_prices_config.get("by_rarity_3", 2000),
                    "4": sell_prices_config.get("by_rarity_4", 5000),
                    "5": sell_prices_config.get("by_rarity_5", 10000),
                    "6": sell_prices_config.get("by_rarity_6", 20000),
                    "7": sell_prices_config.get("by_rarity_7", 50000),
                    "8": sell_prices_config.get("by_rarity_8", 100000),
                    "9": sell_prices_config.get("by_rarity_9", 200000),
                    "10": sell_prices_config.get("by_rarity_10", 500000)
                },
                "refine_multiplier": {
                    "1": 1.0, "2": 1.6, "3": 3.0, "4": 6.0, "5": 12.0,
                    "6": 25.0, "7": 55.0, "8": 125.0, "9": 280.0, "10": 660.0
                },
            },
            "avatar_config": {
                "source": avatar_config.get("source", "qq"),
                "server_url": avatar_config.get("server_url"),
                "access_token": avatar_config.get("access_token"),
            },
            "sicbo": config.get("sicbo", {}),  # 骰宝配置
            "blackjack": config.get("blackjack", {}),  # 21点配置
            "slot": config.get("slot", {}),  # 拉杆机配置
            "ai_player": config.get("ai_player", {}),  # AI 玩家配置
        }
        
        # 初始化数据库模式
        plugin_root_dir = os.path.dirname(__file__)
        migrations_path = os.path.join(plugin_root_dir, "core", "database", "migrations")
        run_migrations(db_path, migrations_path)

        # --- 2. 组合根：实例化所有仓储层 ---
        # 统计仓储先初始化，让用户仓储可以统一捕获所有金币余额变动。
        self.statistics_repo = SqliteStatisticsRepository(db_path)
        self.user_repo = SqliteUserRepository(db_path, statistics_repo=self.statistics_repo)
        self.update_notice_service = None
        try:
            self.update_notice_service = UpdateNoticeService(
                SqliteUpdateNoticeRepository(db_path), self.user_repo,
                os.path.join(plugin_root_dir, "internal_updates.json"),
            )
        except Exception as exc:
            logger.error(f"更新通知初始化失败: {exc}")
        self.item_template_repo = SqliteItemTemplateRepository(db_path)
        self.inventory_repo = SqliteInventoryRepository(db_path)
        self.gacha_repo = SqliteGachaRepository(db_path)
        self.market_repo = SqliteMarketRepository(db_path)
        self.shop_repo = SqliteShopRepository(db_path)
        self.user_repo.bait_stats_enabled = True
        self.log_repo = SqliteLogRepository(db_path)
        self.achievement_repo = SqliteAchievementRepository(db_path)
        self.daily_activity_enabled = config.get("daily_activity", {}).get("enabled", True)
        self.daily_activity_service = DailyActivityService(db_path)
        self.user_repo.daily_activity_enabled = self.daily_activity_enabled
        self.inventory_repo.daily_activity_enabled = self.daily_activity_enabled
        self.buff_repo = SqliteUserBuffRepository(db_path)
        self.bank_repo = SqliteBankRepository(db_path)
        self.cat_repo = SQLiteCatRepository(self.db_manager)

        # AI 玩家状态仓储
        self.ai_state_repo = SqliteAIPlayerStateRepository(db_path)
        # AI 决策快照仓储（供离线训练使用）
        self.ai_snapshot_repo = SqliteAIDecisionSnapshotRepository(db_path)

        # --- 3. 组合根：实例化所有服务层，并注入依赖 ---
        # 3.1 核心服务必须在效果管理器之前实例化，以解决依赖问题
        self.fishing_zone_service = FishingZoneService(self.item_template_repo, self.inventory_repo, self.game_config)
        self.game_mechanics_service = GameMechanicsService(self.user_repo, self.log_repo, self.inventory_repo,
                                                          self.item_template_repo, self.buff_repo, self.game_config,
                                                          statistics_repo=self.statistics_repo)

        # 3.3 实例化其他核心服务
        gacha_config = config.get("gacha", {})
        operation_limit_config = config.get("operation_limit", {})
        self.gacha_service = GachaService(self.gacha_repo, self.user_repo, self.inventory_repo, self.item_template_repo,
                                         self.log_repo, self.achievement_repo,
                                         pity_threshold=gacha_config.get("pity_threshold", 80),
                                         max_draws_per_request=operation_limit_config.get("max_draws_per_request", 100))
        # UserService 依赖 GachaService，因此在 GachaService 之后实例化
        self.user_service = UserService(
            self.user_repo, self.log_repo, self.inventory_repo,
            self.item_template_repo, self.gacha_service, self.game_config,
            self.achievement_repo, update_notice_service=self.update_notice_service,
        )
        self.inventory_service = InventoryService(
            self.inventory_repo,
            self.user_repo,
            self.item_template_repo,
            None,  # 先设为None，稍后设置
            self.game_mechanics_service,
            self.game_config,
            statistics_repo=self.statistics_repo,
        )
        self.shop_service = ShopService(self.item_template_repo, self.inventory_repo, self.user_repo, self.shop_repo, self.game_config)
        self.market_service = MarketService(self.market_repo, self.inventory_repo, self.user_repo, self.log_repo,
                                           self.item_template_repo, self.game_config)
        self.festival_repo = SqliteFestivalRepository(db_path)
        self.achievement_service = AchievementService(self.achievement_repo, self.user_repo, self.inventory_repo,
                                                     self.item_template_repo, self.log_repo)
        self.festival_event_service = FestivalEventService(
            self.festival_repo,
            self.item_template_repo,
            fishing_zone_service=self.fishing_zone_service,
            achievement_service=self.achievement_service,
            on_publication=self._schedule_festival_broadcast,
        )
        self.achievement_service.set_festival_event_service(self.festival_event_service)
        self.inventory_service.achievement_service = self.achievement_service
        self._achievement_notice_locks = {}
        self.achievement_service.notification_callback = self._schedule_achievement_notice
        self.fish_weight_service = FishWeightService()
        self.fishing_service = FishingService(
            self.user_repo,
            self.inventory_repo,
            self.item_template_repo,
            self.log_repo,
            self.buff_repo,
            self.fishing_zone_service,
            self.fish_weight_service,
            self.game_config,
            statistics_repo=self.statistics_repo,
            festival_event_service=self.festival_event_service,
            achievement_service=self.achievement_service,
        )

        self.hextech_repo = SqliteHextechRepository(db_path)
        self.hextech_service = HextechService(
            repository=self.hextech_repo,
            user_repo=self.user_repo,
            inventory_repo=self.inventory_repo,
            item_template_repo=self.item_template_repo,
            fishing_zone_service=self.fishing_zone_service,
            daily_reset_hour=self.game_config.get("daily_reset_hour", 0),
            config={"stats_enabled": True, "side_v6": True, "balance_v6": True, "keep_enabled": True, **(config.get("hextech") or {})},
            ai_actor_id=(self.game_config.get("ai_player", {}).get("user_id", "AI_FISHER_001")
                         if self.game_config.get("ai_player", {}).get("enabled", False)
                         and self.game_config.get("ai_player", {}).get("hextech_enabled", True)
                         else None),
        )
        self.fishing_service.hextech_service = self.hextech_service
        self.hextech_service.cooldown = self.fishing_service._get_effective_fishing_cooldown
        self.game_mechanics_service.hextech_service = self.hextech_service
        self.gacha_service.hextech_service = self.hextech_service
        self.gacha_service.game_config = self.game_config
        
        # 导入并初始化展示柜服务
        self.showcase_service = ShowcaseService(
            self.inventory_repo, self.user_repo, self.item_template_repo
        )

        # 导入并初始化水族箱服务
        from .core.services.aquarium_service import AquariumService
        self.aquarium_service = AquariumService(
            self.inventory_repo,
            self.user_repo,
            self.item_template_repo
        )
        
        stock_config = config.get("stock") or {}
        self.stock_service = StockService(
            self.db_manager, self.user_repo, self.log_repo,
            account_fee=stock_config.get("account_fee", (config.get("exchange") or {}).get("account_fee", 100000)),
            allowed_users=stock_config.get("allowed_user_ids", "").split(","),
            game_version=getattr(self.update_notice_service, "current_version", ""),
            reserve_ratio=stock_config.get("maker_reserve_ratio", 0.25),
            achievement_callback=self.achievement_service._process_user_achievements,
        )
        stock_requested = stock_config.get("enabled", False)
        self.stock_enabled = bool(stock_requested and self.stock_service.enable_if_no_legacy_assets())
        if stock_requested and not self.stock_enabled:
            logger.warning("存在旧商品库存或集市挂单，股票市场尚未切换。")
        
        # 初始化骰宝服务
        self._scheduler = TaskScheduler()
        self.birthday_service = BirthdayService(
            SqliteBirthdayRepository(db_path, self.user_repo),
            probe_at_all=self._probe_birthday_at_all,
        )
        self.birthday_service.configure_rewards(config)
        self._birthday_pending_senders = set()
        self._scheduler.register_interval("birthday_retry", 20, self._retry_birthday_wishes)
        self.game_mechanics_service.register_background_submitter(self._schedule_wipe_upload)
        self.sicbo_service = SicboService(
            self.user_repo, self.log_repo, self.game_config, timers=self._scheduler.timers,
        )
        
        # 设置骰宝服务的消息发送回调
        self.sicbo_service.set_message_callback(self._send_sicbo_announcement)
        
        # 初始化21点游戏服务
        self.blackjack_service = BlackjackService(
            self.user_repo, self.log_repo, self.game_config, timers=self._scheduler.timers,
        )
        self.blackjack_service.set_message_callback(self._send_blackjack_announcement)
        
        # 初始化拉杆机服务
        self.slot_service = SlotService(self.user_repo, self.log_repo, self.game_config, data_dir=self.data_dir)
        
        # 让骰宝的记录也写入统一的读博记录
        self.sicbo_service.set_gambling_record_callback(self.blackjack_service._add_gambling_record)
        # 让拉杆机的记录也写入统一的读博记录
        self.slot_service.set_gambling_record_callback(self.blackjack_service._add_gambling_record)
        
        # 初始化红包服务
        self.red_packet_repo = SqliteRedPacketRepository(db_path)
        self.red_packet_service = RedPacketService(self.red_packet_repo, self.user_repo)
        
        # 初始化借贷服务
        self.loan_repo = SqliteLoanRepository(db_path)
        self.loan_service = LoanService(
            self.loan_repo, 
            self.user_repo,
            default_interest_rate=loan_config.get("default_interest_rate", 0.05),
            system_loan_ratio=loan_config.get("system_loan_ratio", 0.10),
            system_loan_days=loan_config.get("system_loan_days", 7)
        )

        # 初始化通知仓储
        self.notification_repo = SqliteNotificationRepository(db_path)
        self.notification_service = NotificationService(self.notification_repo)

        # 初始化银行服务
        self.bank_service = BankService(
            self.bank_repo,
            self.user_repo,
            log_repo=self.log_repo,  # 日志仓储，用于记录税收
            # 活期利率配置
            current_interest_rate=self.game_config.get("bank_current_interest_rate", 0.001),  # 活期基础利率
            min_interest_rate=self.game_config.get("bank_min_interest_rate", 0.0008),  # 最低活期利率
            max_interest_rate=self.game_config.get("bank_max_interest_rate", 0.005),  # 最高活期利率
            rate_volatility=self.game_config.get("bank_rate_volatility", 0.0003),  # 利率波动幅度
            # 定期利率配置
            base_fixed_rate=self.game_config.get("bank_base_fixed_rate", 0.003),  # 基础定期利率
            max_fixed_rate=self.game_config.get("bank_max_fixed_rate", 0.15),  # 最高定期利率
            # 资金池影响参数
            pool_base_amount=self.game_config.get("bank_pool_base_amount", 10000000),  # 资金池基准值
            pool_exponent=self.game_config.get("bank_pool_exponent", 0.3),  # 资金池影响指数
            pool_factor_min=self.game_config.get("bank_pool_factor_min", 0.7),  # 资金池因子最小值
            # 游戏时间配置
            game_day_hours=1.0,  # 1 游戏日 = 1 现实小时
            daily_reset_hour=self.game_config.get("daily_reset_hour", 0),
            # 税收配置（统一使用税收系统的配置）
            tax_config=tax_config,  # 税收系统配置，包括银行利息税开关、起征点、税率
        )

        self.cat_service = CatService(
            cat_repo=self.cat_repo,
            user_repo=self.user_repo,
            inventory_repo=self.inventory_repo,
            item_template_repo=self.item_template_repo,
            log_repo=self.log_repo,
            buff_repo=self.buff_repo,
            config=self.config,
        )
        
        self.fishing_service.cat_service = self.cat_service
        self.cat_service._fishing_service = self.fishing_service

        # 初始化统计服务
        self.statistics_service = StatisticsService(self.statistics_repo, self.user_repo)
        
        self.stock_handlers = StockHandlers(self)
        
        # 初始化借贷处理器
        self.loan_handlers = LoanHandlers(self.loan_service, self.user_service)
        
        # 初始化银行处理器
        self.bank_handlers = BankHandlers(self.bank_service, self.user_service)
        
        #初始化钓鱼处理器
        self.fishing_handlers = FishingHandlers(self)
        self.aquarium_handlers = AquariumHandlers(self)
        self.cat_handlers = CatHandlers(self)

        # 初始化深海探险服务
        from .core.services.deep_sea_service import DeepSeaService
        self.deep_sea_service = DeepSeaService(
            user_repo=self.user_repo,
            inventory_repo=self.inventory_repo,
            item_template_repo=self.item_template_repo,
            log_repo=self.log_repo,
            buff_repo=self.buff_repo,
            config=self.game_config,
            hextech_service=self.hextech_service,
        )
        self.deep_sea_service.adventure_repo.daily_activity_enabled = self.daily_activity_enabled


        # 3.2 实例化效果管理器并自动注册所有效果（需要在fishing_service之后）
        self.effect_manager = EffectManager()
        self.effect_manager.discover_and_register(
            effects_package_path="data.plugins.astrbot_plugin_fishing.core.services.item_effects",
            dependencies={
                "user_repo": self.user_repo, 
                "buff_repo": self.buff_repo,
                "game_mechanics_service": self.game_mechanics_service,
                "fishing_service": self.fishing_service,
                "log_repo": self.log_repo,
                "game_config": self.game_config,
            },
        )
        
        # 设置inventory_service的effect_manager
        self.inventory_service.effect_manager = self.effect_manager

        self.item_template_service = ItemTemplateService(self.item_template_repo, self.gacha_repo)

        # --- 4. 启动后台任务 ---
        
        if self.stock_enabled:
            self._scheduler.register_sync_calendar(
                "stock_prices", self.stock_service.due, self.stock_service.run_window,
            )
        self._scheduler.register_sync_calendar(
            "bank_current_interest", self.bank_service.latest_interest_boundary,
            self.bank_service.run_interest_period,
            clock=get_server_now, include_current=False, retry_delay=60,
        )
        if self.is_tax:
            self._scheduler.register_sync_calendar(
                "daily_asset_tax",
                lambda now: get_last_reset_time(self.fishing_service.daily_reset_hour, now=now),
                self.fishing_service.run_daily_tax_period, retry_delay=600,
            )
        self._scheduler.register_sync_interval(
            "achievement_scan", 600, self.achievement_service.run_achievement_scan,
            initial_delay=120, retry_delay=60,
        )
        self._scheduler.register_sync_interval(
            "auto_fishing", 40, self.fishing_service.run_auto_fishing_round, retry_delay=60,
        )
        self._scheduler.register_sync_interval(
            "cat_maintenance", self.cat_service.maintenance_interval_seconds,
            self.cat_service.run_maintenance_round,
        )
        self._daily_activity_last_cleanup = None
        self._scheduler.register_interval(
            "red_packet_cleanup", 3600, self._cleanup_red_packets, initial_delay=3600,
        )
        if self.daily_activity_enabled:
            self._scheduler.register_interval("daily_activity_notice", 10, self._send_daily_activity_notices)

        # --- 5. 初始化核心游戏数据 ---
        data_setup_service = DataSetupService(
            self.item_template_repo, self.gacha_repo, self.shop_repo, self.user_repo
        )
        data_setup_service.setup_initial_data()
        # 确保初始道具存在（在已有数据库上也可幂等执行）
        try:
            data_setup_service.create_initial_items()
        except Exception:
            pass

        # 商店完全由后台管控，不再自动种子化

        # --- 6. (临时) 实例化数据服务，供调试命令使用 ---
        self.data_setup_service = data_setup_service

        # --- 6.1. 初始化 AI 玩家服务 ---
        ai_feature_extractor = FeatureExtractor(db_path)
        from .core.repositories.sqlite_ai_budget_repo import SqliteAIBudgetRepository
        self.ai_player_service = AIPlayerService(
            user_repo=self.user_repo,
            inventory_repo=self.inventory_repo,
            item_template_repo=self.item_template_repo,
            user_service=self.user_service,
            fishing_service=self.fishing_service,
            game_mechanics_service=self.game_mechanics_service,
            inventory_service=self.inventory_service,
            gacha_service=self.gacha_service,
            ai_state_repo=self.ai_state_repo,
            snapshot_repo=self.ai_snapshot_repo,
            feature_extractor=ai_feature_extractor,
            statistics_repo=self.statistics_repo,
            notification_service=self.notification_service,
            config=self.game_config,
            broadcast_callback=self._ai_broadcast_sync,
            hextech_service=self.hextech_service,
            budget_repo=SqliteAIBudgetRepository(db_path),
        )
        ai_cfg = self.game_config.get("ai_player", {})
        if ai_cfg.get("enabled", False):
            self.ai_player_service.ensure_ai_user_exists()
            self.ai_player_service.state.load_from_db()
            self._scheduler.register_sync_interval(
                "ai_player", self.ai_player_service.tick_seconds,
                self.ai_player_service.run_decision_round,
            )

        # --- Web后台配置 ---
        self.web_admin_task = None
        webui_config = config.get("webui", {})
        self.secret_key = webui_config.get("secret_key")
        if not self.secret_key:
            logger.error("安全警告：Web后台管理的'secret_key'未在配置中设置！强烈建议您设置一个长且随机的字符串以保证安全。")
            self.secret_key = None
        self.port = webui_config.get("port", 7777)

        # 管理员扮演功能
        self.impersonation_map = {}

        # --- 游戏模块开关（per-group 持久化） ---
        self._game_toggles_path = os.path.join(self.data_dir, "game_toggles.json")
        self.game_toggles: dict = self._load_game_toggles()

        # --- 每日/每周统计报表 ---
        self._statistics_report_config = config.get("statistics_report", {}) or {}
        self._statistics_default_group_path = os.path.join(
            self.data_dir, "statistics_report_default.json"
        )
        self._statistics_default_group_id = self._load_statistics_default_group_id()
        if self._statistics_report_config.get("enabled", False):
            self._register_statistics_reports()

    # =========== 游戏模块开关 ==========

    def _load_game_toggles(self) -> dict:
        """从JSON文件加载游戏模块开关配置"""
        try:
            if os.path.exists(self._game_toggles_path):
                with open(self._game_toggles_path, "r", encoding="utf-8") as f:
                    return json.load(f)
        except Exception as e:
            logger.warning(f"加载游戏开关配置失败: {e}")
        return {}

    def _save_game_toggles(self):
        """保存游戏模块开关配置到JSON文件"""
        try:
            with open(self._game_toggles_path, "w", encoding="utf-8") as f:
                json.dump(self.game_toggles, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"保存游戏开关配置失败: {e}")

    def _load_statistics_default_group_id(self) -> str:
        """读取未配置报表群号时使用的默认群号。"""
        try:
            if os.path.exists(self._statistics_default_group_path):
                with open(self._statistics_default_group_path, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                    group_id = saved.get("group_id", "")
                    if group_id:
                        return str(group_id).strip()

                    # 兼容旧版本保存的 unified_msg_origin。
                    origin = str(saved.get("unified_msg_origin", "")).strip()
                    return origin.rsplit(":", 1)[-1] if origin else ""
        except Exception as e:
            logger.warning(f"加载统计报表默认群失败: {e}")
        return ""

    def remember_statistics_default_group(self, event: AstrMessageEvent) -> None:
        """把群聊中的统计命令所在群记为自动报表的默认目标。"""
        try:
            group_id = event.get_group_id()
            if not group_id:
                return
            group_id = str(group_id).strip()
            if group_id == self._statistics_default_group_id:
                return
            self._statistics_default_group_id = group_id
            with open(self._statistics_default_group_path, "w", encoding="utf-8") as f:
                json.dump({"group_id": group_id}, f, ensure_ascii=False)
        except Exception as e:
            logger.debug(f"保存统计报表默认群失败: {e}")

    def _get_statistics_report_origin(self) -> str:
        """返回自动报表目标；平台使用统计报表自己的配置。"""
        group_id = str(
            self._statistics_report_config.get("group_id", "")
            or self._statistics_default_group_id
            or ""
        ).strip()
        if not group_id:
            return ""

        platform = str(
            self._statistics_report_config.get("platform", "aiocqhttp")
            or "aiocqhttp"
        ).strip()
        return f"{platform}:GroupMessage:{group_id}"

    @staticmethod
    def _parse_statistics_report_time(value, fallback: str):
        try:
            return datetime.strptime(str(value or fallback).strip(), "%H:%M").time()
        except (TypeError, ValueError):
            logger.warning(f"统计报表时间配置无效: {value!r}，将使用 {fallback}")
            return datetime.strptime(fallback, "%H:%M").time()

    def _register_statistics_reports(self):
        config = self._statistics_report_config
        daily_time = self._parse_statistics_report_time(config.get("daily_time"), "22:00")
        weekly_time = self._parse_statistics_report_time(config.get("weekly_time"), "22:00")
        try:
            weekly_day = min(7, max(1, int(config.get("weekly_day", 7))))
        except (TypeError, ValueError):
            weekly_day = 7

        if config.get("daily_enabled", True):
            self._scheduler.register_calendar(
                "statistics_daily", partial(latest_calendar_slot, at=daily_time),
                partial(self._send_scheduled_statistics_report, "today"),
                window=timedelta(minutes=1),
            )
        if config.get("weekly_enabled", True):
            self._scheduler.register_calendar(
                "statistics_weekly", partial(latest_calendar_slot, at=weekly_time, weekday=weekly_day),
                partial(self._send_scheduled_statistics_report, "week"),
                window=timedelta(minutes=1),
            )

    async def _send_scheduled_statistics_report(self, period, slot):
        origin = self._get_statistics_report_origin()
        if not origin:
            logger.warning("统计报表未发送：未配置群号，且还没有记录默认群聊")
            return

        data = await self._scheduler.run_sync(self.statistics_service.get_period_report, period)
        output_path = os.path.join(
            self.tmp_dir, f"statistics_report_auto_{period}_{uuid4().hex}.png",
        )
        await draw_period_report_image_async(
            data, output_path, self.data_dir, self.game_config.get("avatar_config"),
        )
        if not await self._scheduler.run_sync(self.statistics_repo.claim_report_delivery, period, slot):
            return

        status = "unknown"
        try:
            result = await self.context.send_message(origin, MessageChain().file_image(output_path))
            status = "rejected" if result is False else "sent"
        finally:
            await self._scheduler.run_sync(self.statistics_repo.finish_report_delivery, period, slot, status)

    def _get_game_session_id_from_event(self, event: AstrMessageEvent) -> str:
        """从事件获取游戏会话ID（群ID）"""
        group_id = event.get_group_id()
        if group_id:
            platform_name = getattr(event.platform_meta, 'platform_name', 'aiocqhttp')
            return f"{platform_name}:group:{group_id}"
        return event.unified_msg_origin

    def is_game_enabled(self, event: AstrMessageEvent, game_type: str) -> bool:
        """检查指定游戏模块在当前会话中是否开启
        
        Args:
            event: 消息事件
            game_type: 游戏类型 - "blackjack" / "sicbo" / "slot"
            
        Returns:
            True 表示开启（默认），False 表示关闭
        """
        session_id = self._get_game_session_id_from_event(event)
        session_toggles = self.game_toggles.get(session_id, {})
        return session_toggles.get(game_type, True)  # 默认开启

    def set_game_toggle(self, event: AstrMessageEvent, game_type: str, enabled: bool):
        """设置指定游戏模块在当前会话中的开关状态"""
        session_id = self._get_game_session_id_from_event(event)
        if session_id not in self.game_toggles:
            self.game_toggles[session_id] = {}
        self.game_toggles[session_id][game_type] = enabled
        self._save_game_toggles()

    async def _send_sicbo_announcement(self, session_info: dict, result_data: dict):
        """发送骰宝游戏结果公告 - 使用主动发送机制"""
        try:
            # 使用传入的会话信息主动发送
            if session_info and result_data.get("success"):
                try:
                    if self.sicbo_service.is_image_mode():
                        # 图片模式：生成骰宝结果图片
                        from .draw.sicbo import draw_sicbo_result, save_image_to_temp
                        
                        dice = result_data.get("dice", [1, 1, 1])
                        settlement = result_data.get("settlement", [])
                        
                        # 按用户统计总盈亏
                        user_profits = {}
                        for info in settlement:
                            user_id = info["user_id"]
                            profit = info["profit"]
                            if user_id not in user_profits:
                                user_profits[user_id] = 0
                            user_profits[user_id] += profit
                        
                        # 转换为图片所需的格式
                        player_results = []
                        for user_id, total_profit in user_profits.items():
                            user = self.user_repo.get_by_id(user_id)
                            username = user.nickname if user and user.nickname else "未知玩家"
                            player_results.append({
                                "username": username,
                                "profit": total_profit
                            })
                        
                        # 生成图片
                        image = draw_sicbo_result(dice[0], dice[1], dice[2], [], player_results)
                        image_path = save_image_to_temp(image, "sicbo_result", self.data_dir)
                        
                        # 发送图片消息
                        success = await self._send_initiative_image(session_info, image_path)
                        if success:
                            logger.info(f"🎲 骰宝结果公告图片已主动发送")
                            return
                except Exception as e:
                    logger.error(f"发送骰宝结果图片失败: {e}")
                message = result_data.get("message", "开奖失败")
                if await self._send_initiative_message(session_info, message):
                    logger.info("🎲 骰宝结果公告文本已主动发送")
                    return
            
            logger.warning("无法发送骰宝公告：缺少会话信息")
            
        except Exception as e:
            logger.error(f"发送骰宝公告失败: {e}")

    async def _send_initiative_image(self, session_info: dict, image_path: str) -> bool:
        """主动发送图片消息到指定会话"""
        try:
            # 获取保存的 unified_msg_origin
            umo = session_info.get('unified_msg_origin')
            
            if not umo:
                logger.error("缺少 unified_msg_origin，无法发送主动图片消息")
                return False
            
            # 构造图片消息链
            message_chain = MessageChain().file_image(image_path)
            
            # 使用 context.send_message 发送消息
            if await self.context.send_message(umo, message_chain) is False:
                logger.warning("平台未确认主动图片发送")
                return False
            logger.info(f"主动发送图片消息成功: {image_path}")
            return True
                
        except Exception as e:
            logger.error(f"主动发送图片消息时发生错误: {e}")
            return False

    async def _send_initiative_message(self, session_info: dict, message) -> bool:
        """主动发送消息到指定会话"""
        try:
            # 获取保存的 unified_msg_origin
            umo = session_info.get('unified_msg_origin')
            
            if not umo:
                logger.error("缺少 unified_msg_origin，无法发送主动消息")
                return False
            
            # 构造消息链。AI 广播中的 mention token 必须转换为结构化 At，
            # 不能把 @用户拼接在普通文本里，否则平台不会触发提醒。
            if isinstance(message, BroadcastEvent):
                message_chain = MessageChain()
                parts = message.text.split(MENTION_TOKEN)
                for index, part in enumerate(parts):
                    if index % 2 == 0:
                        if part:
                            message_chain.message(part)
                    else:
                        message_chain.chain.append(Comp.At(qq=part))
            else:
                message_chain = MessageChain().message(str(message))
            
            # 使用 context.send_message 发送消息
            await self.context.send_message(umo, message_chain)
            message_text = message.text if isinstance(message, BroadcastEvent) else str(message)
            logger.info(f"主动发送消息成功: {message_text[:50]}...")
            return True
                
        except Exception as e:
            logger.error(f"主动发送消息时发生错误: {e}")
            return False

    def _ai_broadcast_sync(self, message) -> None:
        """同步桥接方法：将 AI 广播消息通过事件循环发送到指定群。"""
        try:
            ai_cfg = self.game_config.get("ai_player", {})
            if not ai_cfg.get("broadcast_enabled", False):
                return
            group_id = ai_cfg.get("broadcast_group_id", "").strip()
            if not group_id:
                return
            platform = ai_cfg.get("broadcast_platform", "aiocqhttp")
            umo = f"{platform}:GroupMessage:{group_id}"
            session_info = {"unified_msg_origin": umo}
            loop = getattr(self, "_main_loop", None)
            if loop is None or not loop.is_running():
                logger.debug("事件循环未运行，跳过 AI 广播")
                return
            future = asyncio.run_coroutine_threadsafe(
                self._send_initiative_message(session_info, message),
                loop,
            )
            with self._ai_broadcast_lock:
                self._ai_broadcast_futures.add(future)
            future.add_done_callback(self._discard_ai_broadcast)
        except Exception:
            logger.debug("提交 AI 广播任务失败", exc_info=True)

    def _discard_ai_broadcast(self, future):
        with self._ai_broadcast_lock:
            self._ai_broadcast_futures.discard(future)

    async def _send_blackjack_announcement(self, session_info: dict, result_data: dict):
        """发送21点游戏结果公告"""
        try:
            if session_info and result_data.get("success"):
                try:
                    if self.blackjack_service.is_image_mode():
                        if result_data.get("settled"):
                            # 图片模式 + 结算消息 → 结算图片
                            from .draw.blackjack import draw_blackjack_result, save_image_to_temp
                            
                            dealer_cards = result_data.get("dealer_cards", [])
                            dealer_value = result_data.get("dealer_value", 0)
                            results = result_data.get("results", [])
                            banker_nickname = result_data.get("banker_nickname")
                            banker_profit = result_data.get("banker_profit")
                            
                            image = draw_blackjack_result(
                                dealer_cards, dealer_value,
                                results, banker_nickname, banker_profit
                            )
                            image_path = save_image_to_temp(image, "blackjack_result", self.data_dir)
                            
                            success = await self._send_initiative_image(session_info, image_path)
                            if success:
                                logger.info("🃏 21点结果公告图片已主动发送")
                                return
                        
                        elif result_data.get("game_state"):
                            # 图片模式 + 游戏过程 → 纯游戏状态图片
                            from .draw.blackjack import draw_blackjack_game, save_image_to_temp
                            gs = result_data["game_state"]
                            image = draw_blackjack_game(
                                dealer_cards=gs["dealer_cards"],
                                players=gs["players"],
                                hide_dealer_second=gs.get("hide_dealer_second", True),
                                banker_nickname=gs.get("banker_nickname"),
                                current_player=gs.get("current_player"),
                                action_hint=gs.get("action_hint"),
                            )
                            image_path = save_image_to_temp(image, "bj_game_auto", self.data_dir)
                            success = await self._send_initiative_image(session_info, image_path)
                            if success:
                                logger.info("🃏 21点游戏状态图片已主动发送")
                                return
                        
                        else:
                            # 图片模式 + 其他文本消息 → 通知图片
                            from .draw.blackjack import draw_blackjack_notification, save_image_to_temp
                            message = result_data.get("message", "")
                            if message:
                                image = draw_blackjack_notification(message)
                                image_path = save_image_to_temp(image, "bj_notify_auto", self.data_dir)
                                success = await self._send_initiative_image(session_info, image_path)
                                if success:
                                    logger.info("🃏 21点通知图片已主动发送")
                                    return
                    
                    # 文本模式：发送文字
                    message = result_data.get("message", "21点游戏结果")
                    success = await self._send_initiative_message(session_info, message)
                    if success:
                        logger.info("🃏 21点公告已主动发送")
                        return
                except Exception as e:
                    logger.error(f"发送21点结果失败: {e}")
                    # 回退到文本消息
                    message = result_data.get("message", "21点游戏结果")
                    success = await self._send_initiative_message(session_info, message)
                    if success:
                        logger.info("🃏 21点结果公告文本已主动发送（回退）")
                        return
            logger.warning("无法发送21点公告：缺少会话信息")
        except Exception as e:
            logger.error(f"发送21点公告失败: {e}")
    
    async def _cleanup_red_packets(self):
        cleaned_count = await self._scheduler.run_sync(self.red_packet_service.cleanup_expired_packets)
        if cleaned_count > 0:
            logger.info(f"定时清理了 {cleaned_count} 个过期红包")

    def _get_effective_user_id(self, event: AstrMessageEvent):
        """获取在当前上下文中应当作为指令执行者的用户ID。
        - 默认返回消息发送者ID
        - 若发送者是管理员且已开启代理，则返回被代理用户ID
        注意：仅在非管理员指令中调用该方法；管理员指令应使用真实管理员ID。
        """
        admin_id = event.get_sender_id()
        return self.impersonation_map.get(admin_id, admin_id)

    async def initialize(self):
        """可选择实现异步的插件初始化方法，当实例化该插件类之后会自动调用该方法。"""
        self._main_loop = asyncio.get_running_loop()
        self.ai_player_service.broadcast.attach_timers(self._scheduler.timers, self._main_loop)
        self._scheduler.start()
        await admin_handlers.autostart_operations_admin(self)
        logger.info("""
    _____ _     _     _
    |  ___(_)___| |__ (_)_ __   __ _
    | |_  | / __| '_ \\| | '_ \\ / _` |
    |  _| | \\__ \\ | | | | | | | (_| |
    |_|   |_|___/_| |_|_|_| |_|\\__, |
                               |___/
                               """)
    # =========== 基础与核心 ==========

    @filter.command("海克斯")
    @_hextech_prompt_after_command
    async def hextech(self, event: AstrMessageEvent):
        """海克斯查看、刷新、选择、自主重置；管理员可发放重置次数。"""
        raw_text = (getattr(event, "message_str", "") or "").strip()
        parts = raw_text.split()
        action = ""
        if parts:
            first = parts[0].lstrip("/")
            if first == "海克斯":
                action = parts[1] if len(parts) > 1 else ""
            elif first in {"统计", "刷新", "重抽", "1", "2", "3", "重置", "发放重置", "查看"}:
                action = first

        if action == "统计":
            args = parts[2:] if first == "海克斯" else parts[1:]
            yield event.plain_result(self.hextech_service.personal_stats(event.get_sender_id(), " ".join(args)))
            return

        if action == "发放重置":
            if not event.is_admin():
                yield event.plain_result("❌ 只有管理员可以发放海克斯重置次数。")
                return
            usage = "用法：/海克斯 发放重置 全体 1，或 /海克斯 发放重置 @用户/用户ID 2"
            args = parts[2:] if parts and parts[0].lstrip("/") == "海克斯" else parts[1:]
            mentions = []
            for component in event.get_messages() if hasattr(event, "get_messages") else []:
                if isinstance(component, Comp.At):
                    mentions.append(str(component.qq))
            # Structured mentions may be omitted from the plain message string.
            if len(mentions) == 1 and len(args) == 1:
                args = [mentions[0], args[0]]
            if (len(args) != 2 or len(mentions) > 1
                    or len(args[1]) > 3 or not args[1].isascii() or not args[1].isdigit()
                    or not 1 <= int(args[1]) <= 100):
                yield event.plain_result(usage)
                return
            target = args[0]
            if mentions:
                if target not in {mentions[0], "@" + mentions[0],
                                  "[At:qq=" + mentions[0] + "]"}:
                    yield event.plain_result(usage)
                    return
                target = mentions[0]
            elif target != "全体":
                target = target.lstrip("@")
            try:
                result = self.hextech_service.grant_reset_credits(
                    str(event.get_sender_id()), target, int(args[1]))
                logger.info(f"管理员 {event.get_sender_id()} 发放海克斯重置次数: {result}")
                yield event.plain_result(
                    f"✅ 已为 {result['users']} 位用户各增加 {result['amount']} 次海克斯重置。\n"
                    f"批次：{result['batch_id']}\n使用 /海克斯 重置 自行消耗，当前卡片保持生效。")
            except ValueError:
                yield event.plain_result("❌ 未找到可发放的已注册非AI用户。")
            except Exception as exc:
                logger.error(f"发放海克斯重置次数失败: {exc}")
                yield event.plain_result("❌ 发放失败，请检查日志后重试。")
            return

        if action == "重置":
            if len(parts) > (2 if parts[0].lstrip("/") == "海克斯" else 1):
                yield event.plain_result("用法：/海克斯 重置")
                return
            actor_id = str(event.get_sender_id())
            try:
                state, status = self.hextech_service.reset_for_user(actor_id)
                if status == "reset":
                    message = "✅ 已消耗1次重置，免费刷新恢复为2次，请重新选卡。\n\n"
                    try:
                        message += self.hextech_service.render_offers(state, actor_id)
                    except Exception as exc:
                        logger.error(f"重置成功但展示候选失败: {exc}")
                        message += "卡片已备好，请发送 /海克斯 查看，无需再次重置。"
                else:
                    message = {"no_credits": "❌ 没有可用的海克斯重置次数。",
                               "conflict": "❌ 海克斯状态刚刚发生变化，本次未扣次数，请重试。",
                               "unavailable": "❌ 请先注册，AI账号不能使用重置次数。"}.get(
                                   status, "❌ 当前无法重置，本次未扣次数。")
                yield event.plain_result(message)
            except Exception as exc:
                logger.error(f"个人海克斯重置失败: {exc}")
                yield event.plain_result("❌ 重置失败，请检查日志后重试。")
            return

        actor_id = self._get_effective_user_id(event)
        if action in {"", "查看"}:
            state, _ = self.hextech_service.ensure_daily_state(actor_id)
            if state is None:
                yield event.plain_result("❌ 暂时无法准备海克斯卡片，请稍后再试。")
            else:
                yield event.plain_result(self.hextech_service.render_offers(state, str(actor_id)))
            return

        if action in {"刷新", "重抽"}:
            args = parts[2:] if parts[0].lstrip("/") == "海克斯" else parts[1:]
            keep = None
            if args:
                if len(args) != 2 or args[0] != "保留" or args[1] not in ("1", "2", "3"):
                    yield event.plain_result("用法：/海克斯 刷新 保留 1/2/3")
                    return
                keep = int(args[1])
            state, status = self.hextech_service.reroll(actor_id, keep=keep)
            if status == "created" and state is not None:
                message = "今天的海克斯已备好，首次查看不消耗刷新次数。\n\n"
                message += self.hextech_service.render_offers(state, str(actor_id))
            elif status == "rerolled" and state is not None:
                message = (f"已保留第{keep}张，其余两张已换新。\n\n" if keep
                           else "✅ 三张海克斯已全部换新。\n\n")
                message += self.hextech_service.render_offers(state, str(actor_id))
            elif status in ("invalid_keep", "conflict"):
                message = "保留刷新未开启或候选已变化，未扣次数，请重新查看。"
            elif status == "limit_reached" and state is not None:
                message = "今日两次刷新机会已用完。\n\n"
                message += self.hextech_service.render_offers(state, str(actor_id))
            elif status == "selected" and state is not None:
                message = "已选择今日海克斯卡，不能再刷新。\n\n"
                message += self.hextech_service.render_offers(state, str(actor_id))
            else:
                message = "❌ 暂时无法刷新海克斯，请稍后再试。"
            yield event.plain_result(message)
            return

        if action in {"1", "2", "3"}:
            state, status = self.hextech_service.choose(actor_id, int(action))
            if status == "created" and state is not None:
                message = "今天的海克斯刚刚备好，请先看看卡片再选择。\n\n"
                message += self.hextech_service.render_offers(state, str(actor_id))
            elif status == "selected" and state is not None:
                message = f"✅ 已选择第 {int(action)} 张海克斯卡，今日效果已生效。\n\n"
                message += self.hextech_service.render_offers(state, str(actor_id))
            elif status == "already_selected" and state is not None:
                message = "今日已经选择过海克斯卡，可消耗重置次数重新选卡。\n\n"
                message += self.hextech_service.render_offers(state, str(actor_id))
            elif status == "invalid_index" and state is not None:
                message = "❌ 卡片编号无效，请使用 1、2 或 3。\n\n"
                message += self.hextech_service.render_offers(state, str(actor_id))
            else:
                message = "❌ 当前无法选择海克斯卡。"
            yield event.plain_result(message)
            return

        yield event.plain_result("用法：/海克斯 查看、刷新、1/2/3、重置；管理员：/海克斯 发放重置 全体/用户ID 次数。")

    def _schedule_wipe_upload(self, callback):
        if self._terminating or not self._main_loop.is_running():
            return
        self._main_loop.call_soon_threadsafe(
            self._scheduler.submit_coalesced, ("wipe_upload", uuid4().hex),
            self._scheduler.run_io, callback,
        )

    def _schedule_achievement_check(self, user_id):
        if self._terminating or not self._main_loop.is_running():
            return
        self._main_loop.call_soon_threadsafe(
            self._scheduler.submit_coalesced, ("achievement_check", str(user_id)),
            self._scheduler.run_sync, self.achievement_service._process_user_achievements, str(user_id),
        )

    def _schedule_festival_broadcast(self, event):
        config = self.config.get("festival_broadcast") or {}
        group_ids = parse_broadcast_groups(config.get("group_ids"))
        if not group_ids:
            return
        if self._terminating or not self._main_loop.is_running():
            logger.warning(f"活动 {event.event_id} 已发布，AstrBot 事件循环不可用，未提交广播")
            return
        platform_id = str(config.get("platform_id") or "").strip() or "aiocqhttp"
        self._main_loop.call_soon_threadsafe(
            self._scheduler.submit_coalesced, ("festival_broadcast", event.event_id),
            self._broadcast_festival, event, platform_id, group_ids,
        )

    async def _broadcast_festival(self, event, platform_id, group_ids):
        await send_festival_broadcast(
            event, platform_id, group_ids, self.context.get_platform_inst(platform_id),
            self._send_festival_announcement,
        )

    async def _send_festival_announcement(self, origin, announcement, at_all):
        chain = MessageChain()
        if at_all:
            chain.chain.append(Comp.AtAll())
        chain.chain.append(Comp.Plain(f" {announcement}" if at_all else announcement))
        return await self.context.send_message(origin, chain)

    async def _retry_birthday_wishes(self):
        await self.birthday_service.retry_ready(
            self._scheduler.run_sync, self._send_birthday_batch, lambda: self._terminating,
        )

    async def _trigger_birthday_from_game_command(self, event: AstrMessageEvent):
        if (self._terminating or event.is_stopped() or not event.get_group_id()
                or event.get_platform_name() != "aiocqhttp"):
            return
        sender_id = str(event.get_sender_id())
        origin = str(event.unified_msg_origin)
        if (not sender_id or sender_id == str(event.get_self_id())
                or ":GroupMessage:" not in origin or sender_id in self._birthday_pending_senders):
            return
        self._birthday_pending_senders.add(sender_id)
        try:
            batch_id = await self.birthday_service.stage_game_command(
                self._scheduler.run_sync, sender_id, origin,
            )
        except Exception:
            logger.warning("钓鱼游戏指令触发生日祝福失败", exc_info=True)
            return
        finally:
            self._birthday_pending_senders.discard(sender_id)
        if batch_id is not None:
            self._scheduler.submit_coalesced(
                ("birthday_delivery", batch_id), self.birthday_service.deliver_batch,
                self._scheduler.run_sync, self._send_birthday_batch, batch_id,
            )

    async def _probe_birthday_at_all(self, origin):
        route = birthday_group_route(origin)
        platform = self.context.get_platform_inst(route[0]) if route else None
        return await probe_group_at_all(platform, route[1] if route else None)

    async def _send_birthday_batch(self, batch):
        chain = MessageChain()
        if batch["at_all_used"]:
            chain.chain.append(Comp.AtAll())
        for index, recipient in enumerate(batch["recipients"]):
            chain.chain.append(Comp.Plain("\n\n🎂 " if index else "🎂 "))
            chain.chain.append(Comp.At(qq=recipient["qq_id"]))
            awarded = recipient["reward_status"] == "awarded"
            chain.chain.append(Comp.Plain(blessing_text(
                recipient["greeting"], batch["coins"] if awarded else 0,
                batch["premium"] if awarded else 0,
            )))
        return await self.context.send_message(batch["origin"], chain)

    async def _send_daily_activity_notices(self):
        service = self.daily_activity_service
        today = get_now().date()
        if today != self._daily_activity_last_cleanup:
            await self._scheduler.run_sync(service.prune_old_history)
            self._daily_activity_last_cleanup = today

        notices = await self._scheduler.run_sync(service.pending_notices)
        for user_id, activity_date, origin, platform_user_id in notices:
            chain = MessageChain()
            chain.chain.append(Comp.At(qq=platform_user_id))
            chain.message(" 🎉 今日活跃度已达到 100！使用 /日常 领取奖励。")
            try:
                result = await self.context.send_message(origin, chain)
                if result is not False:
                    await self._scheduler.run_sync(service.mark_notice_sent, user_id, activity_date)
            except Exception as exc:
                logger.warning(f"日常活跃提醒发送失败，将稍后重试: {exc}")

    def _schedule_achievement_notice(self, user_id):
        if self._terminating or not self._main_loop.is_running():
            return
        self._main_loop.call_soon_threadsafe(
            self._scheduler.submit_coalesced, ("achievement_notice", str(user_id)),
            self._send_achievement_notice, str(user_id),
        )

    async def _send_achievement_notice(self, user_id):
        session, rows = self.achievement_repo.pending_achievement_notifications(user_id)
        if not session or not rows:
            return
        lock = self._achievement_notice_locks.setdefault(user_id, asyncio.Lock())
        async with lock:
            session, rows = self.achievement_repo.pending_achievement_notifications(user_id)
            if not session or not rows:
                return
            lines = ["\n🏆 成就奖励已到账："]
            lines.extend("• {}：{} 高级货币".format(row["achievement_name"], row["amount"]) for row in rows)
            lines.append("合计：{} 高级货币".format(sum(row["amount"] for row in rows)))
            try:
                descriptions = {achievement.id: achievement.description
                                for achievement in self.achievement_service.achievements}
                image_rows = [dict(row, description=descriptions.get(row["achievement_id"], ""))
                              for row in rows]
                image_path = os.path.join(self.tmp_dir, "achievement_complete_{}.png".format(uuid4().hex))
                await self._scheduler.run_sync(draw_achievement_completion, image_rows, image_path)
                chain = MessageChain()
                chain.chain.append(Comp.At(qq=session["platform_user_id"]))
                chain.file_image(image_path)
            except Exception as exc:
                logger.warning(f"成就提醒图片生成失败，使用文字提醒: {exc}")
                chain = MessageChain()
                chain.chain.append(Comp.At(qq=session["platform_user_id"]))
                chain.message("\n".join(lines))
            try:
                sent = await self.context.send_message(session["origin"], chain)
                if sent is False:
                    raise RuntimeError("平台未确认发送")
                self.achievement_repo.mark_achievement_notifications_sent(user_id, [row["achievement_id"] for row in rows])
            except Exception as exc:
                logger.warning(f"成就提醒发送失败，将在后续重试: {exc}")

    @filter.event_message_type(filter.EventMessageType.ALL, priority=100)
    async def notify_internal_update(self, event: AstrMessageEvent):
        """Observe real senders without consuming messages or game commands."""
        if event.is_stopped():
            return
        sender_id = str(event.get_sender_id())
        if sender_id == str(event.get_self_id()):
            return
        platform = str(getattr(getattr(event, "platform_meta", None), "platform_name", ""))
        if platform in ("aiocqhttp", "qqofficial"):
            try:
                await common_handlers.sync_qq_nickname(self, event, sender_id)
            except Exception as exc:
                logger.warning(f"QQ 昵称同步失败: {exc}")
        if event.get_group_id():
            try:
                self.achievement_repo.save_achievement_session(
                    sender_id, platform, str(event.unified_msg_origin), sender_id)
                await self._send_achievement_notice(sender_id)
            except Exception as exc:
                logger.warning(f"成就提醒处理失败: {exc}")
        service = self.update_notice_service
        if service is None:
            return

        async def send_notice(text):
            chain = []
            if event.get_group_id():
                chain.append(Comp.At(qq=sender_id))
            chain.append(Comp.Plain(text))
            return await event.send(event.chain_result(chain))

        try:
            await service.notify(sender_id, send_notice)
        except Exception as exc:
            logger.warning(f"更新通知发送失败，将在下次消息重试: {exc}")

    @filter.command("更新日志")
    async def internal_update_log(self, event: AstrMessageEvent):
        await self._trigger_birthday_from_game_command(event)
        service = self.update_notice_service
        if service is None:
            yield event.plain_result("更新日志暂时不可用。")
            return
        for part in service.split_text(service.format_releases(service.releases)):
            yield event.plain_result(part)

    @filter.command("注册")
    @_hextech_prompt_after_command
    async def register_user(self, event: AstrMessageEvent):
        """注册成为钓鱼游戏玩家，开始你的钓鱼之旅"""
        async for r in common_handlers.register_user(self, event):
            yield r

    @filter.command("钓鱼")
    @_hextech_prompt_after_command
    async def fish(self, event: AstrMessageEvent):
        """进行一次钓鱼，消耗金币并获得鱼类或物品"""
        async for r in self.fishing_handlers.fish(event):
            yield r

    @filter.command("签到")
    @_hextech_prompt_after_command
    async def sign_in(self, event: AstrMessageEvent):
        """每日签到领取奖励，连续签到奖励更丰厚"""
        async for r in common_handlers.sign_in(self, event):
            yield r

    @filter.command("日常")
    async def daily_activity(self, event: AstrMessageEvent):
        """查看日常活跃度，或使用 /日常 领取 获取奖励。"""
        await self._trigger_birthday_from_game_command(event)
        if not self.daily_activity_enabled:
            yield event.plain_result("日常活跃系统当前未开启。")
            return
        user_id = self._get_effective_user_id(event)
        args = event.message_str.strip().split()
        if len(args) > 1 and args[1] == "领取":
            result = self.daily_activity_service.claim(user_id)
            if result is None:
                yield event.plain_result("请先注册后再使用日常活跃系统。")
            elif result["coins"] or result["premium_currency"]:
                yield event.plain_result(f"🎁 领取成功：{result['coins']} 金币、{result['premium_currency']} 高级货币。")
            else:
                yield event.plain_result("当前没有可领取的日常奖励。")
            return
        state = self.daily_activity_service.view(user_id)
        if state is None:
            yield event.plain_result("请先注册后再使用日常活跃系统。")
            return
        lines = [f"📅 {state['date']} 日常活跃度：{state['points']}/100"]
        for name, metric, target, points in state['snapshot']['tasks']:
            value = min(state['values'].get(metric, 0), target)
            lines.append(f"{'✅' if value >= target else '▫️'} {name} {value}/{target}（{points} 活跃度）")
        lines.append("\n活跃奖励：")
        for threshold, coins, premium in state['snapshot']['tiers']:
            status = "已领取" if threshold in state['claimed'] else ("可领取" if state['points'] >= threshold else "未达成")
            lines.append(f"{threshold}：{coins} 金币、{premium} 高级货币（{status}）")
        lines.append("使用 /日常 领取；未领取奖励于当日结束后过期。")
        yield event.plain_result("\n".join(lines))

    @filter.command("补签")
    @_hextech_prompt_after_command
    async def makeup_sign_in(self, event: AstrMessageEvent):
        """补签最近漏签的一天，消耗高级货币"""
        async for r in common_handlers.makeup_sign_in(self, event):
            yield r

    @filter.command("自动钓鱼")
    @_hextech_prompt_after_command
    async def auto_fish(self, event: AstrMessageEvent):
        """开启或关闭自动钓鱼功能，自动钓鱼会定期帮你钓鱼"""
        async for r in self.fishing_handlers.auto_fish(event): 
            yield r

    @filter.command("钓鱼记录", alias={"钓鱼日志", "钓鱼历史"})
    @_hextech_prompt_after_command
    async def fishing_log(self, event: AstrMessageEvent):
        """查看你的钓鱼历史记录"""
        async for r in common_handlers.fishing_log(self, event):
            yield r

    @filter.command("状态", alias={"我的状态"})
    @_hextech_prompt_after_command
    async def state(self, event: AstrMessageEvent):
        """查看你的游戏状态，包括金币、等级、装备等信息"""
        async for r in common_handlers.state(self, event):
            yield r

    @filter.command("钓鱼帮助", alias={"钓鱼菜单", "菜单"})
    @_hextech_prompt_after_command
    async def fishing_help(self, event: AstrMessageEvent):
        """查看钓鱼游戏的帮助信息和所有可用命令"""
        async for r in common_handlers.fishing_help(self, event):
            yield r

    # =========== 背包与资产 ==========

    @filter.command("背包", alias={"查看背包", "我的背包"})
    @_hextech_prompt_after_command
    async def user_backpack(self, event: AstrMessageEvent):
        """查看你的背包，包含所有物品和装备"""
        async for r in inventory_handlers.user_backpack(self, event):
            yield r

    @filter.command("鱼塘")
    @_hextech_prompt_after_command
    async def pond(self, event: AstrMessageEvent):
        """查看你的鱼塘，查看所有已钓到的鱼"""
        async for r in inventory_handlers.pond(self, event):
            yield r

    @filter.command("偷看鱼塘", alias={"查看鱼塘", "偷看"})
    @_hextech_prompt_after_command
    async def peek_pond(self, event: AstrMessageEvent):
        """偷看别人的鱼塘，查看其他玩家的鱼。用法：偷看鱼塘 @用户"""
        async for r in inventory_handlers.peek_pond(self, event):
            yield r

    @filter.command("鱼塘容量")
    @_hextech_prompt_after_command
    async def pond_capacity(self, event: AstrMessageEvent):
        """查看当前鱼塘容量和升级信息"""
        async for r in inventory_handlers.pond_capacity(self, event):
            yield r

    @filter.command("升级鱼塘", alias={"鱼塘升级"})
    @_hextech_prompt_after_command
    async def upgrade_pond(self, event: AstrMessageEvent):
        """升级鱼塘容量，可以存放更多的鱼"""
        async for r in inventory_handlers.upgrade_pond(self, event):
            yield r

    # 水族箱相关命令
    @filter.command("水族箱")
    @_hextech_prompt_after_command
    async def aquarium(self, event: AstrMessageEvent):
        """查看你的水族箱，欣赏展示的珍贵鱼类"""
        async for r in aquarium_handlers.aquarium(self, event):
            yield r

    @filter.command("放入水族箱", alias={"移入水族箱"})
    @_hextech_prompt_after_command
    async def add_to_aquarium(self, event: AstrMessageEvent):
        """将鱼从鱼塘放入水族箱展示。用法：放入水族箱 鱼的编号"""
        async for r in aquarium_handlers.add_to_aquarium(self, event):
            yield r

    @filter.command("移出水族箱", alias={"移回鱼塘"})
    @_hextech_prompt_after_command
    async def remove_from_aquarium(self, event: AstrMessageEvent):
        """将鱼从水族箱移回鱼塘。用法：移出水族箱 鱼的编号"""
        async for r in aquarium_handlers.remove_from_aquarium(self, event):
            yield r

    @filter.command("升级水族箱", alias={"水族箱升级"})
    @_hextech_prompt_after_command
    async def upgrade_aquarium(self, event: AstrMessageEvent):
        """升级水族箱容量，可以展示更多珍贵鱼类"""
        async for r in aquarium_handlers.upgrade_aquarium(self, event):
            yield r

    @filter.command("养猫帮助")
    @_hextech_prompt_after_command
    async def cat_help(self, event: AstrMessageEvent):
        async for r in self.cat_handlers.cat_help(event):
            yield r

    @filter.command("领养猫咪")
    @_hextech_prompt_after_command
    async def adopt_cat(self, event: AstrMessageEvent):
        async for r in self.cat_handlers.adopt_cat(event):
            yield r

    @filter.command("我的猫咪")
    @_hextech_prompt_after_command
    async def my_cats(self, event: AstrMessageEvent):
        async for r in self.cat_handlers.my_cats(event):
            yield r

    @filter.command("猫咪状态")
    @_hextech_prompt_after_command
    async def cat_status(self, event: AstrMessageEvent):
        async for r in self.cat_handlers.cat_status(event):
            yield r

    @filter.command("喂猫")
    @_hextech_prompt_after_command
    async def feed_cat(self, event: AstrMessageEvent):
        async for r in self.cat_handlers.feed_cat(event):
            yield r

    @filter.command("逗猫")
    @_hextech_prompt_after_command
    async def play_with_cat(self, event: AstrMessageEvent):
        async for r in self.cat_handlers.play_with_cat(event):
            yield r

    @filter.command("治疗猫咪")
    @_hextech_prompt_after_command
    async def treat_cat(self, event: AstrMessageEvent):
        async for r in self.cat_handlers.treat_cat(event):
            yield r

    @filter.command("猫咪改名")
    @_hextech_prompt_after_command
    async def rename_cat(self, event: AstrMessageEvent):
        async for r in self.cat_handlers.rename_cat(event):
            yield r

    @filter.command("放生猫咪")
    @_hextech_prompt_after_command
    async def release_cat(self, event: AstrMessageEvent):
        async for r in self.cat_handlers.release_cat(event):
            yield r

    @filter.command("一键逗猫")
    @_hextech_prompt_after_command
    async def batch_play_with_cats(self, event: AstrMessageEvent):
        async for r in self.cat_handlers.batch_play_with_cats(event):
            yield r

    @filter.command("一键喂猫")
    @_hextech_prompt_after_command
    async def batch_feed_cats(self, event: AstrMessageEvent):
        async for r in self.cat_handlers.batch_feed_cats(event):
            yield r

    @filter.command("鱼竿")
    @_hextech_prompt_after_command
    async def rod(self, event: AstrMessageEvent):
        """查看你拥有的所有鱼竿"""
        async for r in inventory_handlers.rod(self, event):
            yield r

    @filter.command("精炼", alias={"强化"})
    @_hextech_prompt_after_command
    async def refine_equipment(self, event: AstrMessageEvent):
        """精炼装备提升属性。用法：精炼 装备编号"""
        async for r in inventory_handlers.refine_equipment(self, event):
            yield r

    @filter.command("修复", alias={"修复鱼竿"})
    @_hextech_prompt_after_command
    async def repair_rod(self, event: AstrMessageEvent):
        """修复鱼竿耐久度。用法：修复 [鱼竿编号]"""
        async for r in inventory_handlers.repair_rod(self, event):
            yield r

    @filter.command("出售", alias={"卖出"})
    @_hextech_prompt_after_command
    async def sell_equipment(self, event: AstrMessageEvent):
        """出售装备换取金币。用法：出售 装备编号"""
        async for r in inventory_handlers.sell_equipment(self, event):
            yield r

    @filter.command("鱼饵")
    @_hextech_prompt_after_command
    async def bait(self, event: AstrMessageEvent):
        """查看你拥有的所有鱼饵"""
        async for r in inventory_handlers.bait(self, event):
            yield r

    @filter.command("道具", alias={"我的道具", "查看道具"})
    @_hextech_prompt_after_command
    async def items(self, event: AstrMessageEvent):
        """查看你拥有的所有道具"""
        async for r in inventory_handlers.items(self, event):
            yield r

    @filter.command("开启全部钱袋", alias={"打开全部钱袋", "打开所有钱袋"})
    @_hextech_prompt_after_command
    async def open_all_money_bags(self, event: AstrMessageEvent):
        """一次性打开所有钱袋，获得金币"""
        async for r in inventory_handlers.open_all_money_bags(self, event):
            yield r

    @filter.command("饰品")
    @_hextech_prompt_after_command
    async def accessories(self, event: AstrMessageEvent):
        """查看你拥有的所有饰品"""
        async for r in inventory_handlers.accessories(self, event):
            yield r

    @filter.command("锁定", alias={"上锁"})
    @_hextech_prompt_after_command
    async def lock_equipment(self, event: AstrMessageEvent):
        """锁定装备防止误操作。用法：锁定 装备编号"""
        async for r in inventory_handlers.lock_equipment(self, event):
            yield r

    @filter.command("解锁", alias={"开锁"})
    @_hextech_prompt_after_command
    async def unlock_equipment(self, event: AstrMessageEvent):
        """解锁已锁定的装备。用法：解锁 装备编号"""
        async for r in inventory_handlers.unlock_equipment(self, event):
            yield r

    @filter.command("使用", alias={"装备"})
    @_hextech_prompt_after_command
    async def use_equipment(self, event: AstrMessageEvent):
        """使用或装备物品。用法：使用 物品编号"""
        async for r in inventory_handlers.use_equipment(self, event):
            yield r

    @filter.command("金币", alias={"钱包", "余额"})
    @_hextech_prompt_after_command
    async def coins(self, event: AstrMessageEvent):
        """查看你当前拥有的金币数量"""
        async for r in inventory_handlers.coins(self, event):
            yield r

    @filter.command("转账", alias={"赠送"})
    @_hextech_prompt_after_command
    async def transfer_coins(self, event: AstrMessageEvent):
        """转账金币给其他玩家。用法：转账 @用户 金额"""
        async for r in common_handlers.transfer_coins(self, event):
            yield r

    @filter.command("更新昵称", alias={"修改昵称", "改昵称", "昵称"})
    @_hextech_prompt_after_command
    async def update_nickname(self, event: AstrMessageEvent):
        """更新你的游戏昵称。用法：更新昵称 新昵称"""
        async for r in common_handlers.update_nickname(self, event):
            yield r

    @filter.command("高级货币", alias={"钻石", "星石"})
    @_hextech_prompt_after_command
    async def premium(self, event: AstrMessageEvent):
        """查看你当前拥有的高级货币（钻石/星石）数量"""
        async for r in inventory_handlers.premium(self, event):
            yield r

    # =========== 钓鱼与图鉴 ==========

    @filter.command("钓鱼区域", alias={"区域"})
    @_hextech_prompt_after_command
    async def fishing_area(self, event: AstrMessageEvent):
        """查看所有钓鱼区域和切换钓鱼区域。用法：钓鱼区域 [区域编号]"""
        async for r in self.fishing_handlers.fishing_area(event):
            yield r

    @filter.command("鱼类图鉴", alias={"图鉴"})
    @_hextech_prompt_after_command
    async def fish_pokedex(self, event: AstrMessageEvent):
        """查看鱼类图鉴，了解所有可钓到的鱼（支持 /图鉴 [节日标签] [页码]）"""
        async for r in self.fishing_handlers.fish_pokedex(event): 
            yield r

    @filter.command("节日活动", alias={"活动", "当前活动"})
    @_hextech_prompt_after_command
    async def festival_events_info(self, event: AstrMessageEvent):
        """查看当前开启的节日专属活动、限定鱼类及节日成就信息"""
        async for r in self.fishing_handlers.festival_events_info(event):
            yield r

    # =========== 市场与商店 ==========

    @filter.command("全部卖出", alias={"全部出售", "卖出全部", "出售全部", "清空鱼"})
    @_hextech_prompt_after_command
    async def sell_all(self, event: AstrMessageEvent):
        """卖出鱼塘中所有的鱼，换取金币"""
        async for r in market_handlers.sell_all(self, event):
            yield r

    @filter.command("保留卖出", alias={"保留出售", "卖出保留", "出售保留"})
    @_hextech_prompt_after_command
    async def sell_keep(self, event: AstrMessageEvent):
        """卖出鱼塘中的鱼，但保留指定数量。用法：保留卖出 保留数量"""
        async for r in market_handlers.sell_keep(self, event):
            yield r

    @filter.command("砸锅卖铁", alias={"破产", "清空"})
    @_hextech_prompt_after_command
    async def sell_everything(self, event: AstrMessageEvent):
        """卖掉所有可以出售的物品，包括鱼、装备等"""
        async for r in market_handlers.sell_everything(self, event):
            yield r

    @filter.command("出售稀有度", alias={"稀有度出售", "出售星级"})
    @_hextech_prompt_after_command
    async def sell_by_rarity(self, event: AstrMessageEvent):
        """按稀有度出售鱼。用法：出售稀有度 星级"""
        async for r in market_handlers.sell_by_rarity(self, event):
            yield r

    @filter.command("出售所有鱼竿", alias={"出售全部鱼竿", "卖出所有鱼竿", "卖出全部鱼竿", "清空鱼竿"})
    @_hextech_prompt_after_command
    async def sell_all_rods(self, event: AstrMessageEvent):
        """出售所有未装备且未锁定的鱼竿"""
        async for r in market_handlers.sell_all_rods(self, event):
            yield r

    @filter.command("出售所有饰品", alias={"出售全部饰品", "卖出所有饰品", "卖出全部饰品", "清空饰品"})
    @_hextech_prompt_after_command
    async def sell_all_accessories(self, event: AstrMessageEvent):
        """出售所有未装备且未锁定的饰品"""
        async for r in market_handlers.sell_all_accessories(self, event):
            yield r

    @filter.command("商店")
    @_hextech_prompt_after_command
    async def shop(self, event: AstrMessageEvent):
        """查看所有可用的商店"""
        async for r in market_handlers.shop(self, event):
            yield r

    @filter.command("商店购买", alias={"购买商店商品", "购买商店"})
    @_hextech_prompt_after_command
    async def buy_in_shop(self, event: AstrMessageEvent):
        """从商店购买商品。用法：商店购买 商店编号 商品编号 [数量]"""
        async for r in market_handlers.buy_in_shop(self, event):
            yield r

    @filter.command("市场")
    @_hextech_prompt_after_command
    async def market(self, event: AstrMessageEvent):
        """查看玩家市场中的所有上架商品"""
        async for r in market_handlers.market(self, event):
            yield r

    @filter.command("上架")
    @_hextech_prompt_after_command
    async def list_any(self, event: AstrMessageEvent):
        """将物品上架到市场出售。用法：上架 物品编号 价格"""
        async for r in market_handlers.list_any(self, event):
            yield r

    @filter.command("购买")
    @_hextech_prompt_after_command
    async def buy_item(self, event: AstrMessageEvent):
        """从市场购买玩家上架的商品。用法：购买 订单编号"""
        async for r in market_handlers.buy_item(self, event):
            yield r

    @filter.command("我的上架", alias={"上架列表", "我的商品", "我的挂单"})
    @_hextech_prompt_after_command
    async def my_listings(self, event: AstrMessageEvent):
        """查看你在市场上架的所有商品"""
        async for r in market_handlers.my_listings(self, event):
            yield r

    @filter.command("下架")
    @_hextech_prompt_after_command
    async def delist_item(self, event: AstrMessageEvent):
        """从市场下架你上架的商品。用法：下架 订单编号"""
        async for r in market_handlers.delist_item(self, event):
            yield r

    # =========== 抽卡 ==========

    @filter.command("抽卡", alias={"抽奖"})
    @_hextech_prompt_after_command
    async def gacha(self, event: AstrMessageEvent):
        """进行一次抽卡，有机会获得稀有装备和道具"""
        async for r in gacha_handlers.gacha(self, event):
            yield r

    @filter.command("十连")
    @_hextech_prompt_after_command
    async def ten_gacha(self, event: AstrMessageEvent):
        """进行十次连续抽卡，有保底机制"""
        async for r in gacha_handlers.ten_gacha(self, event):
            yield r

    @filter.command("查看卡池", alias={"卡池"})
    @_hextech_prompt_after_command
    async def view_gacha_pool(self, event: AstrMessageEvent):
        """查看当前卡池中的所有物品及其概率"""
        async for r in gacha_handlers.view_gacha_pool(self, event):
            yield r

    @filter.command("抽卡记录")
    @_hextech_prompt_after_command
    async def gacha_history(self, event: AstrMessageEvent):
        """查看你的抽卡历史记录"""
        async for r in gacha_handlers.gacha_history(self, event):
            yield r

    @filter.command("擦弹")
    @_hextech_prompt_after_command
    async def wipe_bomb(self, event: AstrMessageEvent):
        """使用擦弹道具，有机会重置保底计数"""
        async for r in gacha_handlers.wipe_bomb(self, event):
            yield r

    @filter.command("擦弹记录", alias={"擦弹历史"})
    @_hextech_prompt_after_command
    async def wipe_bomb_history(self, event: AstrMessageEvent):
        """查看你的擦弹历史记录"""
        async for r in gacha_handlers.wipe_bomb_history(self, event):
            yield r

    @filter.command("命运之轮", alias={"wof", "命运"})
    @_hextech_prompt_after_command
    async def wheel_of_fate_start(self, event: AstrMessageEvent):
        """开始命运之轮游戏"""
        async for r in gacha_handlers.start_wheel_of_fate(self, event):
            yield r
        
    @filter.command("继续")
    @_hextech_prompt_after_command
    async def wheel_of_fate_continue(self, event: AstrMessageEvent):
        """在命运之轮游戏中选择继续冒险"""
        async for r in gacha_handlers.continue_wheel_of_fate(self, event):
            yield r

    @filter.command("放弃")
    @_hextech_prompt_after_command
    async def wheel_of_fate_stop(self, event: AstrMessageEvent):
        """在命运之轮游戏中选择放弃并结算奖励"""
        async for r in gacha_handlers.stop_wheel_of_fate(self, event):
            yield r

    # =========== 红包系统 ==========

    @filter.command("发红包", alias={"发放红包"})
    @_hextech_prompt_after_command
    async def send_red_packet(self, event: AstrMessageEvent):
        """发送红包。用法：发红包 [金额] [数量] [类型] [口令]"""
        async for r in red_packet_handlers.send_red_packet(self, event):
            yield r

    @filter.command("领红包", alias={"抢红包", "拿红包", "取红包", "领取红包"})
    @_hextech_prompt_after_command
    async def claim_red_packet(self, event: AstrMessageEvent):
        """领取红包。用法：领红包 [口令]"""
        async for r in red_packet_handlers.claim_red_packet(self, event):
            yield r

    @filter.command("红包列表", alias={"红包", "查看红包列表"})
    @_hextech_prompt_after_command
    async def list_red_packets(self, event: AstrMessageEvent):
        """查看当前群组可领取的红包列表"""
        async for r in red_packet_handlers.list_red_packets(self, event):
            yield r

    @filter.command("红包详情", alias={"查看红包"})
    @_hextech_prompt_after_command
    async def red_packet_details(self, event: AstrMessageEvent):
        """查看红包详情。用法：红包详情 [红包编号]"""
        async for r in red_packet_handlers.red_packet_details(self, event):
            yield r

    @filter.command("撤回红包", alias={"撤销红包", "取消红包"})
    @_hextech_prompt_after_command
    async def revoke_red_packet(self, event: AstrMessageEvent):
        """撤回红包并退还未领取的金额。用法：撤回红包 [红包编号]"""
        async for r in red_packet_handlers.revoke_red_packet(self, event):
            yield r

    # =========== 骰宝游戏 ==========

    @filter.command("开庄")
    @_hextech_prompt_after_command
    async def start_sicbo(self, event: AstrMessageEvent):
        """开启骰宝游戏（系统庄家），倒计时供玩家下注"""
        async for r in sicbo_handlers.start_sicbo_game(self, event):
            yield r

    @filter.command("玩家开庄", alias={"我来当庄", "我当庄"})
    @_hextech_prompt_after_command
    async def start_sicbo_player_banker(self, event: AstrMessageEvent):
        """玩家当庄开启骰宝游戏，胜负结果从庄家账上结算"""
        async for r in sicbo_handlers.start_sicbo_player_banker(self, event):
            yield r

    @filter.command("鸭大")
    @_hextech_prompt_after_command
    async def bet_big(self, event: AstrMessageEvent):
        """鸭大（总点数11-17）。用法：鸭大 金额"""
        async for r in sicbo_handlers.bet_big(self, event):
            yield r

    @filter.command("鸭小")
    @_hextech_prompt_after_command
    async def bet_small(self, event: AstrMessageEvent):
        """鸭小（总点数4-10）。用法：鸭小 金额"""
        async for r in sicbo_handlers.bet_small(self, event):
            yield r

    @filter.command("鸭单")
    @_hextech_prompt_after_command
    async def bet_odd(self, event: AstrMessageEvent):
        """鸭单（总点数为奇数）。用法：鸭单 金额"""
        async for r in sicbo_handlers.bet_odd(self, event):
            yield r

    @filter.command("鸭双")
    @_hextech_prompt_after_command
    async def bet_even(self, event: AstrMessageEvent):
        """鸭双（总点数为偶数）。用法：鸭双 金额"""
        async for r in sicbo_handlers.bet_even(self, event):
            yield r

    @filter.command("鸭豹子")
    @_hextech_prompt_after_command
    async def bet_triple(self, event: AstrMessageEvent):
        """鸭豹子（三个骰子相同）。用法：鸭豹子 金额"""
        async for r in sicbo_handlers.bet_triple(self, event):
            yield r

    @filter.command("鸭一点")
    @_hextech_prompt_after_command
    async def bet_one_point(self, event: AstrMessageEvent):
        """鸭一点（骰子出现1）。用法：鸭一点 金额"""
        async for r in sicbo_handlers.bet_one_point(self, event):
            yield r

    @filter.command("鸭二点")
    @_hextech_prompt_after_command
    async def bet_two_point(self, event: AstrMessageEvent):
        """鸭二点（骰子出现2）。用法：鸭二点 金额"""
        async for r in sicbo_handlers.bet_two_point(self, event):
            yield r

    @filter.command("鸭三点")
    @_hextech_prompt_after_command
    async def bet_three_point(self, event: AstrMessageEvent):
        """鸭三点（骰子出现3）。用法：鸭三点 金额"""
        async for r in sicbo_handlers.bet_three_point(self, event):
            yield r

    @filter.command("鸭四点")
    @_hextech_prompt_after_command
    async def bet_four_point(self, event: AstrMessageEvent):
        """鸭四点（骰子出现4）。用法：鸭四点 金额"""
        async for r in sicbo_handlers.bet_four_point(self, event):
            yield r

    @filter.command("鸭五点")
    @_hextech_prompt_after_command
    async def bet_five_point(self, event: AstrMessageEvent):
        """鸭五点（骰子出现5）。用法：鸭五点 金额"""
        async for r in sicbo_handlers.bet_five_point(self, event):
            yield r

    @filter.command("鸭六点")
    @_hextech_prompt_after_command
    async def bet_six_point(self, event: AstrMessageEvent):
        """鸭六点（骰子出现6）。用法：鸭六点 金额"""
        async for r in sicbo_handlers.bet_six_point(self, event):
            yield r

    @filter.command("鸭4点")
    @_hextech_prompt_after_command
    async def bet_4_points(self, event: AstrMessageEvent):
        """鸭总点数4点。用法：鸭4点 金额"""
        async for r in sicbo_handlers.bet_4_points(self, event):
            yield r

    @filter.command("鸭5点")
    @_hextech_prompt_after_command
    async def bet_5_points(self, event: AstrMessageEvent):
        """鸭总点数5点。用法：鸭5点 金额"""
        async for r in sicbo_handlers.bet_5_points(self, event):
            yield r

    @filter.command("鸭6点")
    @_hextech_prompt_after_command
    async def bet_6_points(self, event: AstrMessageEvent):
        """鸭总点数6点。用法：鸭6点 金额"""
        async for r in sicbo_handlers.bet_6_points(self, event):
            yield r

    @filter.command("鸭7点")
    @_hextech_prompt_after_command
    async def bet_7_points(self, event: AstrMessageEvent):
        """鸭总点数7点。用法：鸭7点 金额"""
        async for r in sicbo_handlers.bet_7_points(self, event):
            yield r

    @filter.command("鸭8点")
    @_hextech_prompt_after_command
    async def bet_8_points(self, event: AstrMessageEvent):
        """押总点数8点。用法：押8点 金额"""
        async for r in sicbo_handlers.bet_8_points(self, event):
            yield r

    @filter.command("鸭9点")
    @_hextech_prompt_after_command
    async def bet_9_points(self, event: AstrMessageEvent):
        """押总点数9点。用法：押9点 金额"""
        async for r in sicbo_handlers.bet_9_points(self, event):
            yield r

    @filter.command("鸭10点")
    @_hextech_prompt_after_command
    async def bet_10_points(self, event: AstrMessageEvent):
        """押总点数10点。用法：押10点 金额"""
        async for r in sicbo_handlers.bet_10_points(self, event):
            yield r

    @filter.command("鸭11点")
    @_hextech_prompt_after_command
    async def bet_11_points(self, event: AstrMessageEvent):
        """押总点数11点。用法：押11点 金额"""
        async for r in sicbo_handlers.bet_11_points(self, event):
            yield r

    @filter.command("鸭12点")
    @_hextech_prompt_after_command
    async def bet_12_points(self, event: AstrMessageEvent):
        """押总点数12点。用法：押12点 金额"""
        async for r in sicbo_handlers.bet_12_points(self, event):
            yield r

    @filter.command("鸭13点")
    @_hextech_prompt_after_command
    async def bet_13_points(self, event: AstrMessageEvent):
        """押总点数13点。用法：押13点 金额"""
        async for r in sicbo_handlers.bet_13_points(self, event):
            yield r

    @filter.command("鸭14点")
    @_hextech_prompt_after_command
    async def bet_14_points(self, event: AstrMessageEvent):
        """押总点数14点。用法：押14点 金额"""
        async for r in sicbo_handlers.bet_14_points(self, event):
            yield r

    @filter.command("鸭15点")
    @_hextech_prompt_after_command
    async def bet_15_points(self, event: AstrMessageEvent):
        """押总点数15点。用法：押15点 金额"""
        async for r in sicbo_handlers.bet_15_points(self, event):
            yield r

    @filter.command("鸭16点")
    @_hextech_prompt_after_command
    async def bet_16_points(self, event: AstrMessageEvent):
        """押总点数16点。用法：押16点 金额"""
        async for r in sicbo_handlers.bet_16_points(self, event):
            yield r

    @filter.command("鸭17点")
    @_hextech_prompt_after_command
    async def bet_17_points(self, event: AstrMessageEvent):
        """押总点数17点。用法：押17点 金额"""
        async for r in sicbo_handlers.bet_17_points(self, event):
            yield r

    @filter.command("骰宝状态", alias={"游戏状态"})
    @_hextech_prompt_after_command
    async def sicbo_status(self, event: AstrMessageEvent):
        """查看当前骰宝游戏状态"""
        async for r in sicbo_handlers.sicbo_status(self, event):
            yield r

    @filter.command("我的下注", alias={"下注情况"})
    @_hextech_prompt_after_command
    async def my_bets(self, event: AstrMessageEvent):
        """查看本局游戏中的下注情况"""
        async for r in sicbo_handlers.my_bets(self, event):
            yield r

    @filter.command("骰宝帮助", alias={"骰宝说明"})
    @_hextech_prompt_after_command
    async def sicbo_help(self, event: AstrMessageEvent):
        """查看骰宝游戏帮助"""
        async for r in sicbo_handlers.sicbo_help(self, event):
            yield r

    @filter.command("骰宝赔率", alias={"骰宝赔率表", "赔率"})
    @_hextech_prompt_after_command
    async def sicbo_odds(self, event: AstrMessageEvent):
        """查看骰宝赔率详情"""
        async for r in sicbo_handlers.sicbo_odds(self, event):
            yield r

    # =========== 深海探险 ==========

    @filter.command("深海", alias={"深海探险"})
    @_hextech_prompt_after_command
    async def deep_sea(self, event: AstrMessageEvent):
        """查看深海大厅或选择海域开始探险"""
        async for r in deep_sea_start(self, event):
            yield r

    @filter.command("探索")
    @_hextech_prompt_after_command
    async def deep_sea_explore(self, event: AstrMessageEvent):
        """过渡入口：仅用于完成旧规则下已开始的探险"""
        async for r in deep_sea_explore(self, event):
            yield r

    @filter.command("下潜")
    @_hextech_prompt_after_command
    async def deep_sea_down(self, event: AstrMessageEvent):
        """向下移动一格"""
        async for r in deep_sea_move_down(self, event):
            yield r

    @filter.command("上浮")
    @_hextech_prompt_after_command
    async def deep_sea_up(self, event: AstrMessageEvent):
        """向上移动一格"""
        async for r in deep_sea_move_up(self, event):
            yield r

    @filter.command("左游")
    @_hextech_prompt_after_command
    async def deep_sea_left(self, event: AstrMessageEvent):
        """向左移动一格"""
        async for r in deep_sea_move_left(self, event):
            yield r

    @filter.command("右游")
    @_hextech_prompt_after_command
    async def deep_sea_right(self, event: AstrMessageEvent):
        """向右移动一格"""
        async for r in deep_sea_move_right(self, event):
            yield r

    @filter.command("回头")
    @_hextech_prompt_after_command
    async def deep_sea_retreat(self, event: AstrMessageEvent):
        """结束当前深海探险并结算战利品"""
        async for r in deep_sea_retreat(self, event):
            yield r

    @filter.command("深海状态", alias={"探险状态"})
    @_hextech_prompt_after_command
    async def deep_sea_status(self, event: AstrMessageEvent):
        """查看当前深海探险状态"""
        async for r in deep_sea_status(self, event):
            yield r

    # =========== 21点游戏 ==========

    @filter.command("21点", alias={"二十一点", "blackjack"})
    @_hextech_prompt_after_command
    async def blackjack(self, event: AstrMessageEvent):
        """开始21点游戏（系统庄家）。用法：21点 [金额]"""
        async for r in blackjack_handlers.start_blackjack(self, event):
            yield r

    @filter.command("21点开庄", alias={"21点当庄", "21点玩家开庄"})
    @_hextech_prompt_after_command
    async def blackjack_banker(self, event: AstrMessageEvent):
        """玩家当庄开始21点游戏，其他人可加入"""
        async for r in blackjack_handlers.start_blackjack_banker(self, event):
            yield r

    @filter.command("21点加入", alias={"加入21点"})
    @_hextech_prompt_after_command
    async def blackjack_join(self, event: AstrMessageEvent):
        """加入21点游戏。用法：21点加入 [金额]"""
        async for r in blackjack_handlers.join_blackjack(self, event):
            yield r

    @filter.command("抽牌", alias={"要牌", "拿牌"})
    @_hextech_prompt_after_command
    async def blackjack_hit(self, event: AstrMessageEvent):
        """21点游戏中要一张牌"""
        async for r in blackjack_handlers.blackjack_hit(self, event):
            yield r

    @filter.command("停牌", alias={"不要了", "不要牌"})
    @_hextech_prompt_after_command
    async def blackjack_stand(self, event: AstrMessageEvent):
        """21点游戏中停止要牌"""
        async for r in blackjack_handlers.blackjack_stand(self, event):
            yield r

    @filter.command("21点状态", alias={"21点查看"})
    @_hextech_prompt_after_command
    async def blackjack_status(self, event: AstrMessageEvent):
        """查看当前21点游戏状态"""
        async for r in blackjack_handlers.blackjack_status(self, event):
            yield r

    @filter.command("21点开始", alias={"21点强制开始"})
    @_hextech_prompt_after_command
    async def blackjack_force_start(self, event: AstrMessageEvent):
        """跳过等待期直接开始21点游戏"""
        async for r in blackjack_handlers.blackjack_force_start(self, event):
            yield r

    @filter.command("21点帮助", alias={"21点规则", "21点说明"})
    @_hextech_prompt_after_command
    async def blackjack_help(self, event: AstrMessageEvent):
        """查看21点游戏帮助和规则"""
        async for r in blackjack_handlers.blackjack_help(self, event):
            yield r

    @filter.command("加倍", alias={"21点加倍", "doubledown"})
    @_hextech_prompt_after_command
    async def blackjack_double_down(self, event: AstrMessageEvent):
        """21点游戏中加倍下注，只能在初始两张牌时使用"""
        async for r in blackjack_handlers.blackjack_double_down(self, event):
            yield r

    @filter.command("分牌", alias={"21点分牌", "split"})
    @_hextech_prompt_after_command
    async def blackjack_split(self, event: AstrMessageEvent):
        """21点游戏中分牌，两张同点数牌时可用"""
        async for r in blackjack_handlers.blackjack_split(self, event):
            yield r

    @filter.command("买保险", alias={"21点保险", "insurance"})
    @_hextech_prompt_after_command
    async def blackjack_buy_insurance(self, event: AstrMessageEvent):
        """21点游戏中购买保险，庄家明牌为A时可用"""
        async for r in blackjack_handlers.blackjack_buy_insurance(self, event):
            yield r

    @filter.command("读博记录", alias={"读博历史", "gambling_records"})
    @_hextech_prompt_after_command
    async def blackjack_gambling_records(self, event: AstrMessageEvent):
        """查看最近的读博历史记录"""
        async for r in blackjack_handlers.blackjack_gambling_records(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("21点模式")
    @_hextech_prompt_after_command
    async def set_blackjack_mode(self, event: AstrMessageEvent):
        """[管理员] 设置21点消息模式（图片/文本）"""
        async for r in blackjack_handlers.set_blackjack_mode(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("游戏开关", alias={"功能开关"})
    @_hextech_prompt_after_command
    async def toggle_game_module(self, event: AstrMessageEvent):
        """[管理员] 开关游戏模块。用法：游戏开关 [21点/骰宝/拉杆机] [开/关]"""
        args = event.message_str.split()
        
        GAME_MAP = {
            "21点": "blackjack", "二十一点": "blackjack", "blackjack": "blackjack",
            "骰宝": "sicbo", "sicbo": "sicbo",
            "拉杆机": "slot", "拉杆": "slot", "slot": "slot", "老虎机": "slot",
        }
        GAME_NAMES = {"blackjack": "21点", "sicbo": "骰宝", "slot": "拉杆机"}
        
        if len(args) < 2:
            # 显示当前状态
            lines = ["📋 当前游戏模块开关状态：\n"]
            for game_type, display_name in GAME_NAMES.items():
                enabled = self.is_game_enabled(event, game_type)
                status = "✅ 开启" if enabled else "❌ 关闭"
                lines.append(f"  {display_name}：{status}")
            lines.append(f"\n💡 用法：/游戏开关 [21点/骰宝/拉杆机] [开/关]")
            yield event.plain_result("\n".join(lines))
            return
        
        game_input = args[1]
        game_type = GAME_MAP.get(game_input)
        if not game_type:
            yield event.plain_result(f"❌ 未知游戏模块「{game_input}」\n💡 支持：21点、骰宝、拉杆机")
            return
        
        display_name = GAME_NAMES[game_type]
        
        if len(args) < 3:
            # 切换当前状态
            current = self.is_game_enabled(event, game_type)
            self.set_game_toggle(event, game_type, not current)
            new_status = "❌ 关闭" if current else "✅ 开启"
            yield event.plain_result(f"🔧 已将本群「{display_name}」{new_status}")
            return
        
        action = args[2]
        if action in ("开", "开启", "启用", "on", "enable"):
            self.set_game_toggle(event, game_type, True)
            yield event.plain_result(f"✅ 已开启本群「{display_name}」功能")
        elif action in ("关", "关闭", "禁用", "off", "disable"):
            self.set_game_toggle(event, game_type, False)
            yield event.plain_result(f"❌ 已关闭本群「{display_name}」功能")
        else:
            yield event.plain_result(f"❌ 未知操作「{action}」\n💡 请使用：开/关")
    # =========== 社交 ==========

    @filter.command("排行榜", alias={"phb"})
    @_hextech_prompt_after_command
    async def ranking(self, event: AstrMessageEvent):
        """查看金币、鱼类等各种排行榜"""
        async for r in social_handlers.ranking(self, event):
            yield r

    @filter.command("偷鱼")
    @_hextech_prompt_after_command
    async def steal_fish(self, event: AstrMessageEvent):
        """偷取其他玩家的鱼，但有失败风险。用法：偷鱼 @用户"""
        async for r in social_handlers.steal_fish(self, event):
            yield r

    @filter.command("电鱼")
    @_hextech_prompt_after_command
    async def electric_fish(self, event: AstrMessageEvent):
        """对其他玩家使用电鱼，成功可获得金币。用法：电鱼 @用户"""
        async for r in social_handlers.electric_fish(self, event):
            yield r

    @filter.command("驱灵")
    @_hextech_prompt_after_command
    async def dispel_protection(self, event: AstrMessageEvent):
        """驱散目标玩家的保护效果。用法：驱灵 @用户"""
        async for r in social_handlers.dispel_protection(self, event):
            yield r

    @filter.command("查看称号", alias={"称号"})
    @_hextech_prompt_after_command
    async def view_titles(self, event: AstrMessageEvent):
        """查看你拥有的所有称号"""
        async for r in social_handlers.view_titles(self, event):
            yield r

    @filter.command("使用称号")
    @_hextech_prompt_after_command
    async def use_title(self, event: AstrMessageEvent):
        """装备或卸下称号。用法：使用称号 称号编号"""
        async for r in social_handlers.use_title(self, event):
            yield r

    @filter.command("查看成就", alias={"成就"})
    @_hextech_prompt_after_command
    async def view_achievements(self, event: AstrMessageEvent):
        """查看你的成就完成情况"""
        async for r in social_handlers.view_achievements(self, event):
            yield r

    @filter.command("税收记录")
    @_hextech_prompt_after_command
    async def tax_record(self, event: AstrMessageEvent):
        """查看你的税收缴纳记录"""
        async for r in social_handlers.tax_record(self, event):
            yield r

    @filter.command("消息", alias={"通知"})
    @_hextech_prompt_after_command
    async def view_notifications(self, event: AstrMessageEvent):
        """查看你的通知消息，包括被偷鱼和被电鱼的记录"""
        async for r in social_handlers.view_notifications(self, event):
            yield r

    @filter.command("统计")
    @_hextech_prompt_after_command
    async def statistics(self, event: AstrMessageEvent):
        """查看个人或群统计数据。手动群报表用法：/统计 总览 [今天/本周/本月]；也支持个人统计和排行榜。"""
        async for r in statistics_handlers.statistics(self, event):
            yield r

    # =========== 银行系统 ==========

    @filter.command("银行", alias={"银行帮助"})
    @_hextech_prompt_after_command
    async def bank_main(self, event: AstrMessageEvent):
        """查看银行帮助信息和所有可用命令"""
        async for r in self.bank_handlers.bank_help(event):
            yield r

    @filter.command("银行账户", alias={"我的银行账户", "查看银行账户"})
    @_hextech_prompt_after_command
    async def bank_account(self, event: AstrMessageEvent):
        """查看你的银行账户信息"""
        async for r in self.bank_handlers.bank_info(event):
            yield r

    @filter.command("利率信息", alias={"查看利率", "银行利率"})
    @_hextech_prompt_after_command
    async def bank_interest_rate(self, event: AstrMessageEvent):
        """查看当前银行利率信息"""
        async for r in self.bank_handlers.interest_rate_info(event):
            yield r

    @filter.command("存款")
    @_hextech_prompt_after_command
    async def bank_deposit(self, event: AstrMessageEvent):
        """存款操作（支持活期和定期）"""
        async for r in self.bank_handlers.deposit(event):
            yield r

    @filter.command("取款")
    @_hextech_prompt_after_command
    async def bank_withdraw(self, event: AstrMessageEvent):
        """取款操作（支持活期和定期）"""
        async for r in self.bank_handlers.withdraw(event):
            yield r

    @filter.command("存款详情", alias={"查看存款详情", "我的存款详情"})
    @_hextech_prompt_after_command
    async def bank_deposit_details(self, event: AstrMessageEvent):
        """查看存款详情（包含本金、利息和平均利率）"""
        async for r in self.bank_handlers.deposit_details(event):
            yield r

    @filter.command("存款记录")
    @_hextech_prompt_after_command
    async def bank_deposit_records(self, event: AstrMessageEvent):
        """查看存款记录"""
        async for r in self.bank_handlers.deposit_records(event):
            yield r

    @filter.command("股市", alias={"股票"})
    async def stock_market(self, event: AstrMessageEvent):
        args = event.message_str.split()[1:]
        if args in (["管理", "停买旧商品"], ["管理", "切换旧商品"], ["管理", "立即切换旧商品"]):
            if not event.is_admin():
                yield event.plain_result("仅管理员可操作。")
                return
            try:
                if args[-1] == "停买旧商品":
                    await self._scheduler.run_sync(self.stock_service.stop_legacy_buys, str(event.get_sender_id()))
                    yield event.plain_result("已记录停买时间，满 24 小时后可执行切换。")
                else:
                    count, total = await self._scheduler.run_sync(
                        self.stock_service.cutover, str(event.get_sender_id()), self.data_dir,
                        args[-1] == "立即切换旧商品",
                    )
                    yield event.plain_result(f"已折现 {count} 条旧仓记录，共 {total:,} 金币。若股市已在配置中启用，请重载插件。")
            except (StockError, ValueError) as exc:
                yield event.plain_result(str(exc))
            return
        await self._trigger_birthday_from_game_command(event)
        async for reply in self.stock_handlers.dispatch(event, args):
            yield reply

    @filter.command("交易所")
    @_hextech_prompt_after_command
    async def legacy_exchange_command(self, event: AstrMessageEvent):
        if len(event.message_str.split()) > 1:
            yield event.plain_result("旧商品交易已关闭。使用 /股市 帮助查看股票交易。")
            return
        async for reply in self.stock_handlers.dispatch(event, []):
            yield reply

    @filter.command("持仓")
    @_hextech_prompt_after_command
    async def view_inventory(self, event: AstrMessageEvent):
        async for reply in self.stock_handlers.dispatch(event, ["持仓"]):
            yield reply

    @filter.command("清仓")
    @_hextech_prompt_after_command
    async def clear_inventory(self, event: AstrMessageEvent):
        yield event.plain_result("用 /股市 卖 股票代码 全部 查看卖出预览。")

    # =========== 管理后台 ==========

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("修改金币")
    @_hextech_prompt_after_command
    async def modify_coins(self, event: AstrMessageEvent):
        """[管理员] 修改指定玩家的金币数量。用法：修改金币 @用户 数量"""
        async for r in admin_handlers.modify_coins(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("修改高级货币")
    @_hextech_prompt_after_command
    async def modify_premium(self, event: AstrMessageEvent):
        """[管理员] 修改指定玩家的高级货币数量。用法：修改高级货币 @用户 数量"""
        async for r in admin_handlers.modify_premium(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("奖励高级货币")
    @_hextech_prompt_after_command
    async def reward_premium(self, event: AstrMessageEvent):
        """[管理员] 奖励指定玩家高级货币。用法：奖励高级货币 @用户 数量"""
        async for r in admin_handlers.reward_premium(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("扣除高级货币")
    @_hextech_prompt_after_command
    async def deduct_premium(self, event: AstrMessageEvent):
        """[管理员] 扣除指定玩家的高级货币。用法：扣除高级货币 @用户 数量"""
        async for r in admin_handlers.deduct_premium(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("全体奖励金币")
    @_hextech_prompt_after_command
    async def reward_all_coins(self, event: AstrMessageEvent):
        """[管理员] 给所有玩家奖励金币。用法：全体奖励金币 数量"""
        async for r in admin_handlers.reward_all_coins(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("全体奖励高级货币")
    @_hextech_prompt_after_command
    async def reward_all_premium(self, event: AstrMessageEvent):
        """[管理员] 给所有玩家奖励高级货币。用法：全体奖励高级货币 数量"""
        async for r in admin_handlers.reward_all_premium(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("全体扣除金币")
    @_hextech_prompt_after_command
    async def deduct_all_coins(self, event: AstrMessageEvent):
        """[管理员] 扣除所有玩家的金币。用法：全体扣除金币 数量"""
        async for r in admin_handlers.deduct_all_coins(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("全体扣除高级货币")
    @_hextech_prompt_after_command
    async def deduct_all_premium(self, event: AstrMessageEvent):
        """[管理员] 扣除所有玩家的高级货币。用法：全体扣除高级货币 数量"""
        async for r in admin_handlers.deduct_all_premium(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("奖励金币")
    @_hextech_prompt_after_command
    async def reward_coins(self, event: AstrMessageEvent):
        """[管理员] 奖励指定玩家金币。用法：奖励金币 @用户 数量"""
        async for r in admin_handlers.reward_coins(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("扣除金币")
    @_hextech_prompt_after_command
    async def deduct_coins(self, event: AstrMessageEvent):
        """[管理员] 扣除指定玩家的金币。用法：扣除金币 @用户 数量"""
        async for r in admin_handlers.deduct_coins(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("开启钓鱼后台管理")
    @_hextech_prompt_after_command
    async def start_admin(self, event: AstrMessageEvent):
        """[管理员] 启动Web后台管理服务器"""
        async for r in admin_handlers.start_admin(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("关闭钓鱼后台管理")
    @_hextech_prompt_after_command
    async def stop_admin(self, event: AstrMessageEvent):
        """[管理员] 关闭Web后台管理服务器"""
        async for r in admin_handlers.stop_admin(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("同步初始设定", alias={"同步设定", "同步数据", "同步"})
    @_hextech_prompt_after_command
    async def sync_initial_data(self, event: AstrMessageEvent):
        """[管理员] 同步游戏初始设定数据到数据库"""
        async for r in admin_handlers.sync_initial_data(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("授予称号")
    @_hextech_prompt_after_command
    async def grant_title(self, event: AstrMessageEvent):
        """[管理员] 授予用户称号。用法：授予称号 @用户 称号名称"""
        async for r in admin_handlers.grant_title(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("移除称号")
    @_hextech_prompt_after_command
    async def revoke_title(self, event: AstrMessageEvent):
        """[管理员] 移除用户称号。用法：移除称号 @用户 称号名称"""
        async for r in admin_handlers.revoke_title(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("创建称号")
    @_hextech_prompt_after_command
    async def create_title(self, event: AstrMessageEvent):
        """[管理员] 创建自定义称号。用法：创建称号 称号名称 描述 [显示格式]"""
        async for r in admin_handlers.create_title(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("代理上线", alias={"login"})
    @_hextech_prompt_after_command
    async def impersonate_start(self, event: AstrMessageEvent):
        """[管理员] 代理其他玩家进行操作。用法：代理上线 @用户"""
        async for r in admin_handlers.impersonate_start(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("代理下线", alias={"logout"})
    @_hextech_prompt_after_command
    async def impersonate_stop(self, event: AstrMessageEvent):
        """[管理员] 结束代理模式，恢复为管理员身份"""
        async for r in admin_handlers.impersonate_stop(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("全体发放道具")
    @_hextech_prompt_after_command
    async def reward_all_items(self, event: AstrMessageEvent):
        """[管理员] 给所有玩家发放道具。用法：全体发放道具 道具编号 数量"""
        async for r in admin_handlers.reward_all_items(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("补充鱼池")
    @_hextech_prompt_after_command
    async def replenish_fish_pools(self, event: AstrMessageEvent):
        """[管理员] 重置所有钓鱼区域的稀有鱼剩余数量"""
        async for r in admin_handlers.replenish_fish_pools(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("清理红包")
    @_hextech_prompt_after_command
    async def cleanup_red_packets(self, event: AstrMessageEvent):
        """[管理员] 清理红包。用法：/清理红包 [所有]（不带参数清理当前群，带"所有"清理全局）"""
        async for r in red_packet_handlers.cleanup_red_packets(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("骰宝结算")
    @_hextech_prompt_after_command
    async def force_settle_sicbo(self, event: AstrMessageEvent):
        """[管理员] 跳过倒计时直接结算当前骰宝游戏"""
        async for r in sicbo_handlers.force_settle_sicbo(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("骰宝倒计时")
    @_hextech_prompt_after_command
    async def set_sicbo_countdown(self, event: AstrMessageEvent):
        """[管理员] 设置骰宝游戏倒计时时间"""
        async for r in sicbo_handlers.set_sicbo_countdown(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("骰宝模式")
    @_hextech_prompt_after_command
    async def set_sicbo_mode(self, event: AstrMessageEvent):
        """[管理员] 设置骰宝消息模式（图片/文本）"""
        async for r in sicbo_handlers.set_sicbo_mode(self, event):
            yield r

    @filter.command("骰宝记录", alias={"骰宝开奖记录"})
    @_hextech_prompt_after_command
    async def sicbo_draw_history(self, event: AstrMessageEvent):
        """查看当前群的骰宝开奖记录（最近5期）"""
        async for r in sicbo_handlers.sicbo_draw_history(self, event):
            yield r

    # =========== 拉杆机游戏 ==========

    @filter.command("拉杆", alias={"拉杆机", "slot"})
    @_hextech_prompt_after_command
    async def slot_spin(self, event: AstrMessageEvent):
        """拉杆机游戏。用法：拉杆 [铜/银/金/至尊]"""
        async for r in slot_handlers.slot_spin(self, event):
            yield r

    @filter.command("连转", alias={"拉杆连转", "multi_spin"})
    @_hextech_prompt_after_command
    async def slot_multi_spin(self, event: AstrMessageEvent):
        """连续拉杆。用法：连转 [档位] [次数]"""
        async for r in slot_handlers.slot_multi_spin(self, event):
            yield r

    @filter.command("奖池", alias={"拉杆奖池", "jackpot"})
    @_hextech_prompt_after_command
    async def slot_jackpot(self, event: AstrMessageEvent):
        """查看拉杆机累积奖池与档位信息"""
        async for r in slot_handlers.slot_jackpot(self, event):
            yield r

    @filter.command("拉杆记录", alias={"拉杆历史"})
    @_hextech_prompt_after_command
    async def slot_history(self, event: AstrMessageEvent):
        """查看拉杆历史记录"""
        async for r in slot_handlers.slot_history(self, event):
            yield r

    @filter.command("拉杆帮助", alias={"拉杆说明"})
    @_hextech_prompt_after_command
    async def slot_help(self, event: AstrMessageEvent):
        """查看拉杆机帮助"""
        async for r in slot_handlers.slot_help(self, event):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("拉杆模式")
    @_hextech_prompt_after_command
    async def set_slot_mode(self, event: AstrMessageEvent):
        """[管理员] 设置拉杆机消息模式（图片/文本）"""
        async for r in slot_handlers.set_slot_mode(self, event):
            yield r

    @filter.regex(r"^借[他她它]")
    @_hextech_prompt_after_command
    async def borrow_money(self, event: AstrMessageEvent):
        """借钱给其他玩家。用法：借他@用户 金额"""
        async for r in self.loan_handlers.handle_borrow_money(event, []):
            yield r

    @filter.regex(r"^还[他她它]")
    @_hextech_prompt_after_command
    async def repay_money(self, event: AstrMessageEvent):
        """还钱给放贷人。用法：还他@用户 金额"""
        async for r in self.loan_handlers.handle_repay_money(event, []):
            yield r

    @filter.command("还系统", alias={"还钱"})
    @_hextech_prompt_after_command
    async def repay_system(self, event: AstrMessageEvent):
        """还系统借款。用法：还系统 金额 或 还钱 金额"""
        async for r in self.loan_handlers.handle_repay_money(event, []):
            yield r

    @filter.regex(r"^收[他她它]")
    @_hextech_prompt_after_command
    async def force_collect(self, event: AstrMessageEvent):
        """强制收款。用法：收他@用户 [金额]"""
        async for r in self.loan_handlers.handle_force_collect(event, []):
            yield r

    @filter.command("确认借款")
    @_hextech_prompt_after_command
    async def confirm_loan(self, event: AstrMessageEvent):
        """确认别人发起的借款申请。用法：确认借款 #借条编号"""
        async for r in self.loan_handlers.handle_confirm_loan(event, []):
            yield r

    @filter.command("一键还债", alias={"全部还清", "一键还清"})
    @_hextech_prompt_after_command
    async def repay_all_loans(self, event: AstrMessageEvent):
        """一键偿还所有债务。优先系统，其次高利率。"""
        async for r in self.loan_handlers.handle_repay_all(event, []):
            yield r

    @filter.command("借条", alias={"我的借条", "查看借条"})
    @_hextech_prompt_after_command
    async def view_loans(self, event: AstrMessageEvent):
        """查看自己的借贷记录"""
        async for r in self.loan_handlers.handle_view_loans(event, []):
            yield r

    @filter.permission_type(PermissionType.ADMIN)
    @filter.command("所有借条")
    @_hextech_prompt_after_command
    async def view_all_loans(self, event: AstrMessageEvent):
        """[管理员] 查看所有借条记录"""
        async for r in self.loan_handlers.handle_view_all_loans(event, []):
            yield r

    @filter.command("系统借款", alias={"借钱", "应急借款"})
    @_hextech_prompt_after_command
    async def system_loan(self, event: AstrMessageEvent):
        """向系统借款。用法：系统借款 [金额]"""
        async for r in self.loan_handlers.handle_system_loan(event, []):
            yield r

    # ==================== 展示柜指令 ====================
    @filter.command("展示柜", alias={"我的展示柜", "查看展示柜"})
    @_hextech_prompt_after_command
    async def showcase_view(self, event: AstrMessageEvent):
        """查看展示柜。用法：/展示柜 或 /查看展示柜 @用户"""
        async for r in showcase_handlers.showcase(self, event):
            yield r

    @filter.command("放入展示柜", alias={"展示柜放入"})
    @_hextech_prompt_after_command
    async def put_in_showcase(self, event: AstrMessageEvent):
        """将装备放入展示柜。用法：/放入展示柜 <装备编号>"""
        async for r in showcase_handlers.put_in_showcase(self, event):
            yield r

    @filter.command("取出展示柜", alias={"展示柜取出"})
    @_hextech_prompt_after_command
    async def take_out_showcase(self, event: AstrMessageEvent):
        """将装备从展示柜移回背包。用法：/取出展示柜 <装备编号>"""
        async for r in showcase_handlers.take_out_showcase(self, event):
            yield r

    @filter.command("展示柜签名", alias={"展示柜宣言"})
    @_hextech_prompt_after_command
    async def set_showcase_signature(self, event: AstrMessageEvent):
        """修改展示柜个性宣言。用法：/展示柜签名 <宣言内容>"""
        async for r in showcase_handlers.set_showcase_signature(self, event):
            yield r

    @filter.command("展示柜颜色", alias={"展示柜主题", "设置展示柜颜色"})
    @_hextech_prompt_after_command
    async def set_showcase_theme(self, event: AstrMessageEvent):
        """设置单个展示位置颜色。用法：/展示柜颜色 <位置编号或装备编号> <颜色>"""
        async for r in showcase_handlers.set_showcase_theme(self, event):
            yield r

    async def _check_port_active(self):
        """验证端口是否实际已激活"""
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", self.port),
                timeout=1
            )
            writer.close()
            return True
        except:
            return False

    async def terminate(self):
        """插件被卸载/停用时调用"""
        logger.info("钓鱼插件正在终止...")
        self._terminating = True
        self.sicbo_service.accepting_actions = False
        self.blackjack_service.accepting_actions = False
        pending_jobs = await self._scheduler.stop()
        if pending_jobs:
            logger.error(f"以下后台任务未在关闭期限内退出：{', '.join(pending_jobs)}")
        if "ai_player" not in pending_jobs:
            self.ai_player_service.broadcast.flush()
        self._scheduler.timers.begin_draining()
        timers_finished = await self._scheduler.timers.drain()
        unsettled_games = [
            game.game_id for game in self.sicbo_service.games.values() if not game.is_settled
        ] + [
            game.game_id for game in self.blackjack_service.games.values() if not game.settled
        ]
        if unsettled_games:
            logger.error(f"以下牌局未完成结算：{', '.join(unsettled_games)}")
        if not timers_finished:
            logger.error("有倒计时回调未在关闭期限内退出")
        with self._ai_broadcast_lock:
            broadcasts = tuple(asyncio.wrap_future(future) for future in self._ai_broadcast_futures)
        broadcasts_pending = set()
        if broadcasts:
            _, broadcasts_pending = await asyncio.wait(broadcasts, timeout=10)
        if broadcasts_pending:
            logger.error("有 AI 广播未在关闭期限内发送完成")

        web_pending = False
        if self.web_admin_task:
            self.web_admin_task.cancel()
            _, pending = await asyncio.wait((self.web_admin_task,), timeout=10)
            web_pending = bool(pending)
            if web_pending:
                logger.error("Web 后台未在关闭期限内退出")
            elif not self.web_admin_task.cancelled():
                error = self.web_admin_task.exception()
                if error is not None:
                    logger.warning(f"Web 后台退出时发生异常: {error}")
        if not pending_jobs and timers_finished and not unsettled_games and not broadcasts_pending and not web_pending:
            close_thread_connections()
            logger.info("钓鱼插件已成功终止。")
