from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any
from datetime import datetime, timedelta

# ---------------------------------
# 游戏配置实体 (Configuration Entities)
# ---------------------------------

@dataclass
class Fish:
    """代表一种鱼的模板信息"""
    fish_id: int
    name: str
    rarity: int
    base_value: int
    min_weight: int
    max_weight: int
    description: Optional[str] = None
    icon_url: Optional[str] = None
    is_event_only: bool = False
    event_tag: Optional[str] = None
    sell_currency: str = "coins"  # 'coins' (金币) 或 'premium' (高级货币)
    event_id: Optional[int] = None  # 所属节日活动编号

@dataclass
class Bait:
    """代表一种鱼饵的模板信息"""
    bait_id: int
    name: str
    rarity: int
    description: Optional[str] = None
    effect_description: Optional[str] = None  # 保留此字段用于向玩家展示

    # 新增的结构化效果字段
    duration_minutes: int = 0
    cost: int = 0
    required_rod_rarity: int = 0
    success_rate_modifier: float = 0.0 # 成功率加成
    rare_chance_modifier: float = 0.0 # 稀有鱼出现几率加成
    garbage_reduction_modifier: float = 0.0 # 垃圾鱼出现几率减少
    value_modifier: float = 1.0 # 渔获价值加成
    quantity_modifier: float = 1.0 # 渔获数量加成
    is_consumable: bool = True # 是否消耗品


@dataclass
class Rod:
    """代表一种鱼竿的模板信息"""
    rod_id: int
    name: str
    rarity: int
    source: str  # 'shop', 'gacha', 'event'
    description: Optional[str] = None
    purchase_cost: Optional[int] = None
    bonus_fish_quality_modifier: float = 1.0
    bonus_fish_quantity_modifier: float = 1.0
    bonus_rare_fish_chance: float = 0.0
    durability: Optional[int] = None
    icon_url: Optional[str] = None
    bonus_species_reroll_chance: float = 0.0

@dataclass
class Accessory:
    """代表一种饰品的模板信息"""
    accessory_id: int
    name: str
    rarity: int
    slot_type: str = "general"
    description: Optional[str] = None
    bonus_fish_quality_modifier: float = 1.0
    bonus_fish_quantity_modifier: float = 1.0
    bonus_rare_fish_chance: float = 0.0
    bonus_coin_modifier: float = 1.0
    other_bonus_description: Optional[str] = None
    icon_url: Optional[str] = None
    bonus_species_reroll_chance: float = 0.0

@dataclass
class Item:
    """代表一道具的模板信息（背包道具栏）"""
    item_id: int
    name: str
    rarity: int
    description: Optional[str] = None
    effect_description: Optional[str] = None
    item_type: str = "consumable"  # consumable, tool, key 等
    cost: int = 0
    is_consumable: bool = True
    icon_url: Optional[str] = None
    effect_type: Optional[str] = None
    effect_payload: Optional[str] = None

@dataclass
class Title:
    """代表一种称号的模板信息"""
    title_id: int
    name: str
    description: str
    display_format: str = "{name}"

@dataclass
class Achievement:
    """代表一个成就的模板信息"""
    achievement_id: int
    name: str
    description: str
    target_type: str
    target_value: int
    reward_type: str
    target_fish_id: Optional[int] = None
    reward_value: Optional[int] = None
    reward_quantity: int = 1
    is_repeatable: bool = False
    icon_url: Optional[str] = None

@dataclass
class GachaPoolItem:
    """代表抽卡池中的一个奖品项"""
    gacha_pool_item_id: int
    gacha_pool_id: int
    item_type: str
    item_id: int
    weight: int
    quantity: int = 1

@dataclass
class GachaPool:
    """代表一个抽卡池的配置"""
    gacha_pool_id: int
    name: str
    description: Optional[str] = None
    cost_coins: int = 0
    cost_premium_currency: int = 0
    # 限时开放控制
    is_limited_time: int = 0  # 0/1 存储于数据库，前端按布尔使用
    open_until: Optional[str] = None  # 以文本存储的ISO时间（SQLite）
    # 这个字段让模型更丰富，可以在服务层组装，存放该池的所有奖品
    items: List[GachaPoolItem] = field(default_factory=list)

    def __getitem__(self, item):
        """允许通过属性名访问字段"""
        return getattr(self, item)

@dataclass
class UserGachaPity:
    """代表用户在某卡池的保底计数"""
    user_id: str
    gacha_pool_id: int
    current_pity: int = 0

@dataclass
class UserGachaUp:
    """代表用户在一个卡池中选择的个人 UP 奖品条目。"""
    user_id: str
    gacha_pool_id: int
    up_pool_item_id: int
    updated_at: Optional[str] = None

@dataclass
class Commodity:
    """代表一种大宗商品的模板信息"""
    commodity_id: str  # e.g., 'dried_fish', 'fish_roe', 'fish_oil'
    name: str
    description: str


# ---------------------------------
# 交易所实体 (Exchange Entities)
# ---------------------------------

@dataclass
class Exchange:
    """代表交易所的商品价格记录"""
    date: str  # YYYY-MM-DD
    time: str  # HH:MM:SS
    commodity_id: str
    price: int
    update_type: str = "auto"  # 'auto' 或 'manual'
    created_at: str = ""  # ISO格式时间戳

@dataclass
class UserCommodity:
    """代表用户持有的一个具体的大宗商品实例"""
    instance_id: int
    user_id: str
    commodity_id: str
    quantity: int
    purchase_price: int
    purchased_at: datetime
    expires_at: datetime

# ---------------------------------
# 用户数据实体 (User Data Entities)
# ---------------------------------

@dataclass
class UserRodInstance:
    """代表用户拥有的一个具体的鱼竿实例"""
    rod_instance_id: int
    user_id: str
    rod_id: int
    is_equipped: bool
    obtained_at: datetime
    refine_level: int = 1  # 精炼等级，默认为1
    current_durability: Optional[int] = None
    is_locked: bool = False  # 是否锁定保护，默认为False
    is_in_showcase: bool = False  # 是否在展示柜中

@dataclass
class UserAccessoryInstance:
    """代表用户拥有的一个具体的饰品实例"""
    accessory_instance_id: int
    user_id: str
    accessory_id: int
    is_equipped: bool
    obtained_at: datetime
    refine_level: int = 1
    is_locked: bool = False  # 是否锁定保护，默认为False
    is_in_showcase: bool = False  # 是否在展示柜中

@dataclass
class UserShowcaseItem:
    """代表用户展示柜中的一个槽位/物品项"""
    id: int
    user_id: str
    item_type: str  # 'rod' 或 'accessory'
    instance_id: int
    slot_index: int
    added_at: Optional[datetime] = None
    detail: Optional[Any] = None  # 关联填充 UserRodInstance 或 UserAccessoryInstance
    locked_before: bool = False  # 放入展示柜前的手动锁定状态
    theme: str = "ocean"  # 当前展示槽位的预设主题

@dataclass
class User:
    """代表一个完整的用户领域模型"""
    # --- 无默认值的字段放前面 ---
    user_id: str
    created_at: datetime
    nickname: Optional[str]

    # --- 有默认值的字段放后面 ---
    coins: int = 0
    premium_currency: int = 0
    total_fishing_count: int = 0
    total_weight_caught: int = 0
    total_coins_earned: int = 0
    max_coins: int = 0  # 历史最高金币数
    consecutive_login_days: int = 0
    fish_pond_capacity: int = 480
    aquarium_capacity: int = 50  # 水族箱容量
    showcase_capacity: int = 10  # 展示柜容量
    showcase_signature: str = "快来参观我的展示柜吧！"  # 展示柜个性签名
    fishing_zone_id: int = 1  # 默认钓鱼区域ID
    exchange_account_status: bool = False # 交易所账户状态

    makeup_count_month: Optional[int] = None  # 补签计数月份（YYYYMM格式）
    makeup_count: int = 0  # 当月已补签次数

    max_wipe_bomb_multiplier: float = 0.0
    min_wipe_bomb_multiplier: Optional[float] = None

    # 装备信息
    equipped_rod_instance_id: Optional[int] = None
    equipped_accessory_instance_id: Optional[int] = None
    current_title_id: Optional[int] = None
    current_bait_id: Optional[int] = None
    bait_start_time: Optional[datetime] = None

    # 状态信息
    auto_fishing_enabled: bool = False
    last_fishing_time: Optional[datetime] = None
    last_wipe_bomb_time: Optional[datetime] = None
    last_steal_time: Optional[datetime] = None
    last_electric_fish_time: Optional[datetime] = None
    last_login_time: Optional[datetime] = None
    last_stolen_at: Optional[datetime] = None
    wipe_bomb_forecast: Optional[str] = None  # 'good' or 'bad'

    # --- 新增：用于“命运之轮”游戏的状态字段 ---
    in_wheel_of_fate: bool = False
    wof_current_level: int = 0
    wof_current_prize: int = 0
    wof_entry_fee: int = 0
    last_wof_play_time: datetime | None = None
    wof_last_action_time: datetime | None = None
    wof_plays_today: int = 0
    last_wof_date: Optional[str] = None # YYYY-MM-DD 格式
    wof_used_protection: bool = False
    wof_hextech_snapshot: Optional[str] = None
    
    # --- 新增：用于“骰宝”游戏冷却 ---
    last_sicbo_time: Optional[datetime] = None
    
    # --- 新增：用于每日擦弹次数追踪 ---
    wipe_bomb_attempts_today: int = 0
    last_wipe_bomb_date: Optional[str] = None # YYYY-MM-DD 格式
    
    # --- 新增：用于每日深海探险次数追踪 ---
    deep_sea_attempts_today: int = 0
    last_deep_sea_date: Optional[str] = None # YYYY-MM-DD 格式

    # --- 新增：AI 玩家标志 ---
    is_ai: bool = False

    # --- 新增：系统账户标志（如银行托管、市场托管等，AI 选目标时跳过）---
    is_system: bool = False

    def can_afford(self, cost: int) -> bool:
        """判断用户金币是否足够"""
        return self.coins >= cost

# ---------------------------------
# 关联与日志实体 (Association & Log Entities)
# ---------------------------------

@dataclass
class UserFishInventoryItem:
    """用户鱼塘中的一项"""
    user_id: str
    fish_id: int
    quality_level: int  # 0=普通，1=高品质
    quantity: int
    unit_value: int = 0  # 该批鱼的固定结算单价

@dataclass
class UserAquariumItem:
    """用户水族箱中的一项"""
    user_id: str
    fish_id: int
    quality_level: int  # 0=普通，1=高品质
    quantity: int
    added_at: Optional[datetime] = None
    unit_value: int = 0  # 该批鱼的固定结算单价

@dataclass
class AquariumUpgrade:
    """水族箱升级配置"""
    upgrade_id: int
    level: int
    capacity: int
    cost_coins: int
    cost_premium: int = 0
    description: Optional[str] = None
    created_at: Optional[datetime] = None

@dataclass
class FishingRecord:
    """一条详细的钓鱼记录"""
    record_id: int
    user_id: str
    fish_id: int
    weight: int
    value: int
    timestamp: datetime
    rod_instance_id: Optional[int] = None
    accessory_instance_id: Optional[int] = None
    bait_id: Optional[int] = None
    location_id: Optional[int] = None
    is_king_size: bool = False

@dataclass
class GachaRecord:
    """一条抽卡记录"""
    record_id: int
    user_id: str
    gacha_pool_id: int
    item_type: str
    item_id: int
    item_name: str
    timestamp: datetime
    quantity: int = 1
    rarity: int = 1

    def __getitem__(self, item):
        """允许通过属性名访问字段"""
        return getattr(self, item)

@dataclass
class WipeBombLog:
    """一条擦弹记录"""
    log_id: int
    user_id: str
    contribution_amount: int
    reward_multiplier: float
    reward_amount: int
    timestamp: datetime

@dataclass
class MarketListing:
    """一个市场商品条目"""
    market_id: int
    user_id: str
    seller_nickname: str
    item_type: str
    item_id: int
    item_name: str
    item_description: Optional[str]
    quantity: int
    price: int
    listed_at: datetime
    item_instance_id: Optional[int] = None  # 实例ID，用于显示短码
    refine_level: int = 1
    quality_level: int = 0  # 品质等级（仅对鱼类有效，0=普通，1=高品质）
    expires_at: Optional[datetime] = None  # 腐败日期，主要用于大宗商品
    is_anonymous: bool = False  # 是否为匿名上架
    unit_value: Optional[int] = None  # 鱼类在上架时的结算单价

    def __getitem__(self, item):
        """允许通过属性名访问字段"""
        return getattr(self, item)

@dataclass
class TaxRecord:
    """一条税收记录"""
    tax_id: int
    user_id: str
    tax_amount: int
    tax_rate: float
    original_amount: int
    balance_after: int
    timestamp: datetime
    tax_type: str = "daily"

@dataclass
class FishingZone:
    id: int
    name: str
    description: str
    # 当天稀有鱼（4星及以上）的配额（旧字段，兼容保留）
    daily_rare_fish_quota: int
    # 今天已被钓走的稀有鱼数量（旧字段，兼容保留）
    rare_fish_caught_today: int = 0
    # 每周期稀有鱼（4星及以上）的配额（新字段）
    rare_fish_quota_per_cycle: Optional[int] = None
    # 当前周期已捕获稀有鱼数量（新字段）
    rare_fish_caught_this_cycle: Optional[int] = None
    # 最近一次鱼池刷新周期起点（新字段，可空）
    rare_fish_quota_last_reset_at: Optional[datetime] = None
    # 区域的特定配置
    configs: Dict[str, Any] = field(default_factory=dict)
    is_active: bool = True
    available_from: Optional[datetime] = None
    available_until: Optional[datetime] = None
    specific_fish_ids: List[int] = field(default_factory=list)
    # 通行证要求相关字段
    required_item_id: Optional[int] = None  # 需要的通行证道具ID
    requires_pass: bool = False  # 是否需要通行证
    # 钓鱼消耗相关字段
    fishing_cost: int = 10  # 在该区域钓鱼消耗的金币

    def __post_init__(self):
        if isinstance(self.is_active, int):
            self.is_active = bool(self.is_active)
        # 处理 reset 时间字符串转 datetime
        if isinstance(self.rare_fish_quota_last_reset_at, str):
            try:
                from ..utils import DATETIME_FORMAT
                self.rare_fish_quota_last_reset_at = datetime.strptime(
                    self.rare_fish_quota_last_reset_at, DATETIME_FORMAT
                )
            except (ValueError, TypeError):
                self.rare_fish_quota_last_reset_at = None
        # 新字段为空时从旧字段补齐
        if self.rare_fish_quota_per_cycle is None:
            self.rare_fish_quota_per_cycle = self.daily_rare_fish_quota
        if self.rare_fish_caught_this_cycle is None:
            self.rare_fish_caught_this_cycle = self.rare_fish_caught_today

    def __getitem__(self, item):
        """允许通过属性名访问字段"""
        return getattr(self, item)

@dataclass
class UserBuff:
    id: int
    user_id: str
    buff_type: str
    payload: Optional[str]
    started_at: datetime
    expires_at: Optional[datetime]


@dataclass
class UserItem:
    user_id: str

@dataclass
class UserFishStat:
    """用户对某鱼种的聚合统计，用于图鉴与个人纪录"""
    user_id: str
    fish_id: int
    first_caught_at: Optional[datetime]
    last_caught_at: Optional[datetime]
    max_weight: int
    min_weight: int
    total_caught: int
    total_weight: int

# ---------------------------------
# 商店实体 (Shop Entities) - 新设计
# ---------------------------------

@dataclass
class Shop:
    """商店实体"""
    shop_id: int
    name: str
    description: Optional[str] = None
    shop_type: str = "normal"  # 'normal' | 'premium' | 'limited'
    is_active: bool = True
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    daily_start_time: Optional[str] = None  # 格式: "09:00"
    daily_end_time: Optional[str] = None    # 格式: "18:00"
    sort_order: int = 100
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


@dataclass
class ShopItem:
    """商店商品实体"""
    item_id: int
    shop_id: int
    name: str
    description: Optional[str] = None
    category: str = "general"
    stock_total: Optional[int] = None
    stock_sold: int = 0
    per_user_limit: Optional[int] = None
    per_user_daily_limit: Optional[int] = None
    is_active: bool = True
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    sort_order: int = 100
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


@dataclass
class ShopItemCost:
    """商店商品成本实体（支持AND/OR关系）"""
    cost_id: int
    item_id: int
    cost_type: str  # 'coins' | 'premium' | 'item' | 'fish' | 'rod' | 'accessory'
    cost_amount: int
    cost_item_id: Optional[int] = None
    cost_relation: str = "and"  # 'and' | 'or'
    group_id: Optional[int] = None
    quality_level: int = 0  # 品质等级（仅对鱼类有效，0=普通，1=高品质）


@dataclass
class ShopItemReward:
    """商店商品奖励实体"""
    reward_id: int
    item_id: int
    reward_type: str  # 'rod' | 'accessory' | 'bait' | 'item' | 'fish' | 'coins'
    reward_item_id: Optional[int] = None
    reward_quantity: int = 1
    reward_refine_level: Optional[int] = None
    quality_level: int = 0  # 品质等级（仅对鱼类有效，0=普通，1=高品质）


@dataclass
class ShopPurchaseRecord:
    """商店购买记录实体"""
    record_id: int
    user_id: str
    item_id: int  # 现在引用 shop_items.item_id
    quantity: int
    timestamp: datetime


# ---------------------------------
# 兼容性模型（向后兼容旧系统）
# ---------------------------------

@dataclass
class ShopOfferCost:
    """商店消耗项（兼容旧接口）"""
    cost_id: int
    offer_id: int
    cost_type: str  # 'coins' | 'premium' | 'item' | 'fish'
    amount: int
    item_id: Optional[int] = None


@dataclass
class ShopOffer:
    """商店在售条目（兼容旧接口）"""
    offer_id: int
    name: str
    category: Optional[str] = None
    description: Optional[str] = None
    is_active: bool = True
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    per_user_limit: Optional[int] = None
    per_user_daily_limit: Optional[int] = None
    stock_total: Optional[int] = None
    stock_sold: int = 0
    sort_order: int = 0
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


@dataclass
class ShopOfferReward:
    """商店奖励项（兼容旧接口）"""
    reward_id: int
    offer_id: int
    item_type: str
    item_id: int
    quantity: int
    refine_level: Optional[int] = None


# ---------------------------------
# 红包系统实体 (Red Packet Entities)
# ---------------------------------

@dataclass
class RedPacket:
    """红包实体"""
    packet_id: int
    sender_id: str
    group_id: str
    packet_type: str  # 'normal' 普通红包, 'lucky' 拼手气红包, 'password' 口令红包
    total_amount: int
    total_count: int
    remaining_amount: int
    remaining_count: int
    password: Optional[str] = None  # 口令红包的口令
    created_at: Optional[datetime] = None
    expires_at: Optional[datetime] = None
    is_expired: bool = False

@dataclass
class RedPacketRecord:
    """红包领取记录"""
    record_id: int
    packet_id: int
    user_id: str
    amount: int
    claimed_at: Optional[datetime] = None


@dataclass
class CatTemplate:
    cat_id: int
    name: str
    description: Optional[str] = None
    icon_url: Optional[str] = None
    base_hunger: int = 100
    base_mood: int = 100
    base_health: int = 100
    fishing_bonus: float = 0.0
    rare_bonus: float = 0.0
    coin_bonus: float = 0.0


@dataclass
class UserCatInstance:
    cat_instance_id: int
    user_id: str
    cat_id: int
    nickname: str
    obtained_at: datetime
    hunger: int = 100
    mood: int = 100
    health: int = 100
    level: int = 1
    exp: int = 0
    star: int = 1
    rare_bonus_extra: float = 0.0
    coin_bonus_extra: float = 0.0
    last_feed_time: Optional[datetime] = None
    last_play_time: Optional[datetime] = None
    color: str = "橙色"
    pattern: str = "纯色"


@dataclass
class CatDisease:
    disease_id: int
    name: str
    description: str
    symptom: str
    min_health_threshold: int = 0
    min_hunger_threshold: int = 0
    min_mood_threshold: int = 0
    onset_chance: float = 0.1
    treatment_cost: int = 0
    health_decay_per_hour: int = 0
    fishing_bonus_modifier: float = 0.0


@dataclass
class UserCatDisease:
    id: int
    user_id: str
    cat_instance_id: int
    disease_id: int
    disease_name: str
    started_at: datetime
    is_treated: bool = False
    treatment_start: Optional[datetime] = None


@dataclass
class CatEvent:
    event_id: int
    name: str
    description: str
    event_type: str
    trigger_actions: List[str]
    weight: int
    reward_type: Optional[str] = None
    reward_value: Optional[int] = None
    reward_item_id: Optional[str] = None
    penalty_type: Optional[str] = None
    penalty_value: Optional[int] = None
    buff_type: Optional[str] = None
    buff_duration_minutes: Optional[int] = None
    is_common: bool = False


@dataclass
class UserCatEventRecord:
    record_id: int
    user_id: str
    cat_instance_id: int
    event_id: int
    event_name: str
    event_type: str
    description: str
    triggered_at: datetime
    reward_info: Optional[str] = None


# ---------------------------------
# 深海探险实体 (Deep Sea Adventure Entities)
# ---------------------------------

@dataclass
class DeepSeaAdventure:
    """深海探险状态"""
    user_id: str
    zone: str  # "浅海区" / "深海区" / "深渊区"
    entry_fee: int
    depth: int
    current_reward: int
    current_loss: int
    started_at: datetime
    max_depth: int
    status: str  # "active" / "completed" / "failed"
    position_x: int = 0  # 水平位置
    position_y: int = 0  # 垂直位置
    moves: int = 0  # 移动步数
    horizontal_range: int = 0  # 水平边界限制，0=无限制
    premium_currency_earned: int = 0  # 本局已获得高级货币
    premium_currency_cap: int = 0  # 本局高级货币上限，0=无上限


@dataclass
class AIPlayerState:
    """AI 玩家状态：持久化节流/惩罚时间戳，防止重启后滥用"""
    user_id: str
    last_sell_fish_ts: float = 0.0
    last_sell_equipment_ts: float = 0.0
    last_paid_gacha_ts: float = 0.0
    last_free_gacha_date: str = ""
    last_steal_failure_ts: float = 0.0
    last_electric_failure_ts: float = 0.0


@dataclass
class AIDecisionSnapshot:
    """AI 决策快照：记录每次决策的目标特征、预测概率与执行结果，供离线训练使用"""
    action_type: str
    features_json: str
    id: Optional[int] = None
    ai_user_id: str = ""
    target_user_id: Optional[str] = None
    predicted_prob: Optional[float] = None
    executed: int = 0
    success: Optional[int] = None
    fail_reason: Optional[str] = None
    reward_value: Optional[int] = None
    created_at: Optional[str] = None
    completed_at: Optional[str] = None
    decision_reason: Optional[str] = None
    estimated_value: Optional[float] = None
    coins_before: Optional[int] = None
    coins_after: Optional[int] = None
    item_id: Optional[int] = None
    gacha_pool_id: Optional[int] = None
    item_delta_json: Optional[str] = None
    result_json: Optional[str] = None
    strategy_version: str = "v2"


# ---------------------------------
# 节日专属活动与节日成就实体 (Festival Event & Achievement Entities)
# ---------------------------------

@dataclass
class FestivalEvent:
    """代表一个节日专属活动配置"""
    event_id: int
    name: str
    event_key: str = ""
    event_tag: str = ""
    banner_text: str = ""
    description: str = ""
    is_enabled: bool = True
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    event_zone_id: Optional[int] = None
    global_drop_enabled: bool = False
    global_drop_fish_ids: List[int] = field(default_factory=list)
    global_drop_zones: List[int] = field(default_factory=list)
    global_drop_weight_multiplier: float = 1.0
    rarity_boost: float = 0.0
    coins_multiplier: float = 1.0
    created_at: Optional[datetime] = None

    def is_active(self, now: Optional[datetime] = None) -> bool:
        """判断活动在指定时间是否处于开启状态"""
        if not self.is_enabled:
            return False
        if now is None:
            now = datetime.now()
        check_now = now.replace(tzinfo=None) if now.tzinfo else now
        if self.start_time:
            st = self.start_time.replace(tzinfo=None) if self.start_time.tzinfo else self.start_time
            if check_now < st:
                return False
        if self.end_time:
            et = self.end_time.replace(tzinfo=None) if self.end_time.tzinfo else self.end_time
            if check_now > et:
                return False
        return True

    def is_currently_active(self) -> bool:
        return self.is_active()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "name": self.name,
            "event_key": self.event_key or self.event_tag,
            "event_tag": self.event_tag or self.event_key,
            "banner_text": self.banner_text,
            "description": self.description,
            "is_enabled": self.is_enabled,
            "is_currently_active": self.is_currently_active(),
            "start_time": self.start_time.strftime("%Y-%m-%d %H:%M:%S") if self.start_time else None,
            "end_time": self.end_time.strftime("%Y-%m-%d %H:%M:%S") if self.end_time else None,
            "event_zone_id": self.event_zone_id,
            "global_drop_enabled": self.global_drop_enabled,
            "global_drop_fish_ids": self.global_drop_fish_ids,
            "global_drop_zones": self.global_drop_zones,
            "global_drop_weight_multiplier": self.global_drop_weight_multiplier,
            "rarity_boost": self.rarity_boost,
            "coins_multiplier": self.coins_multiplier,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else None,
        }


@dataclass
class FestivalAchievementSpec:
    """代表网页配置的动态节日成就规格"""
    achievement_id: int
    name: str
    description: str
    condition_type: str
    target_value: int = 1
    event_id: Optional[int] = None
    icon: str = "🏆"
    tier: int = 2
    condition_params: Dict[str, Any] = field(default_factory=dict)
    reward_coins: int = 0
    reward_premium: int = 0
    reward_title: Optional[str] = None
    is_hidden: bool = False
    only_during_event: bool = True
    is_enabled: bool = True
    created_at: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "achievement_id": self.achievement_id,
            "event_id": self.event_id,
            "name": self.name,
            "description": self.description,
            "icon": self.icon,
            "tier": self.tier,
            "condition_type": self.condition_type,
            "condition_params": self.condition_params,
            "target_value": self.target_value,
            "reward_coins": self.reward_coins,
            "reward_premium": self.reward_premium,
            "reward_title": self.reward_title,
            "is_hidden": self.is_hidden,
            "only_during_event": self.only_during_event,
            "is_enabled": self.is_enabled,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else None,
        }
