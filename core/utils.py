import random
import math
from datetime import datetime, date, timedelta, timezone
from typing import List, Tuple, Any

DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"
GAME_TIMEZONE = timezone(timedelta(hours=8))
SERVER_TIMEZONE = timezone(timedelta(hours=-8))

# 获取当前的UTC+8时间
def get_now() -> datetime:
    return datetime.now(GAME_TIMEZONE)

def as_game_time(value, *, naive=False, source_timezone=GAME_TIMEZONE):
    """换算到 UTC+8；无偏移值按调用方指定的原始时区解释。"""
    if value is None:
        return None
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    if isinstance(value, str):
        value = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if value.tzinfo is None:
        value = value.replace(tzinfo=source_timezone)
    else:
        value = value.astimezone(GAME_TIMEZONE)
    return value.replace(tzinfo=None) if naive else value


def get_naive_now():
    """UTC+8 业务字段需要无时区值时，仍从统一业务时钟取值。"""
    return as_game_time(get_now(), naive=True)


def as_server_time(value, *, naive=True):
    """旧服务器无时区字段按已确认的 UTC-8 解释，保持其存储格式。"""
    value = as_game_time(value, source_timezone=SERVER_TIMEZONE)
    if value is None:
        return None
    value = value.astimezone(SERVER_TIMEZONE)
    return value.replace(tzinfo=None) if naive else value


def get_server_now():
    return as_server_time(get_now())


def get_today() -> date:
    return as_game_time(get_now()).date()

def format_remaining_time(seconds: float) -> str:
    """向上取整剩余冷却，避免尚未到期时显示为零。"""
    total = max(0, math.ceil(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours}小时")
    if minutes:
        parts.append(f"{minutes}分钟")
    if seconds or not parts:
        parts.append(f"{seconds}秒")
    return "".join(parts)


def get_last_reset_time(reset_hour: int = 0, *, now=None) -> datetime:
    """
    获取最近一次刷新时间点

    Args:
        reset_hour: 每日刷新的小时数（0-23），默认为0表示0点刷新

    Returns:
        最近一次刷新的时间点（datetime对象）

    Example:
        如果 reset_hour=6，当前时间是今天8点，返回今天6点
        如果 reset_hour=6，当前时间是今天5点，返回昨天6点
    """
    now = get_now() if now is None else now
    # 创建今天的刷新时间点
    today_reset = now.replace(hour=reset_hour, minute=0, second=0, microsecond=0)

    # 如果当前时间已经过了今天的刷新时间点，返回今天的刷新时间点
    if now >= today_reset:
        return today_reset
    else:
        # 否则返回昨天的刷新时间点
        return today_reset - timedelta(days=1)

def get_last_interval_reset_time(interval_hours: int = 1) -> datetime:
    """
    获取最近一次周期刷新的时间点。

    以当天 00:00 为基准，将小时向下对齐到 interval_hours 的倍数。
    示例：
    - 10:23, interval=1，返回 10:00
    - 11:23, interval=2，返回 10:00
    - 17:59, interval=6，返回 12:00

    Args:
        interval_hours: 周期小时数（1-24），非法值兜底为 1。

    Returns:
        最近一次周期刷新时间点（datetime 对象，UTC+8）。
    """
    if not isinstance(interval_hours, int) or interval_hours < 1 or interval_hours > 24:
        interval_hours = 1
    now = get_now()
    # 当天 00:00
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    # 从当天 00:00 到现在经过的小时数（浮点）
    hours_since_midnight = (now - day_start).total_seconds() / 3600
    # 向下取整到 interval 的倍数
    cycles = int(hours_since_midnight // interval_hours)
    return day_start + timedelta(hours=cycles * interval_hours)


def calculate_after_refine(before_value: float, refine_level: int, rarity: int = None) -> float:
    """
    计算经过精炼后的值
    根据装备稀有度使用不同的精炼加成比例

    精炼加成比例：
    - 1-2★装备: 15%/级 (让低星装备有更多成长空间)
    - 3★装备: 15%/级
    - 4★装备: 12%/级
    - 5★装备: 8%/级
    - 6★装备: 5%/级
    - 7★+装备: 3%/级

    Args:
        before_value: 精炼前的值
        refine_level: 精炼等级 (1-10)
        rarity: 装备稀有度 (如果不提供则使用默认10%)

    Returns:
        精炼后的值
    """
    # 如果没有提供稀有度，使用旧的10%逻辑保持兼容性
    if rarity is None:
        bonus_per_level = 0.1
    else:
        # 基于稀有度的差异化加成
        if rarity <= 3:
            bonus_per_level = 0.15  # 15%/级
        elif rarity == 4:
            bonus_per_level = 0.12  # 12%/级
        elif rarity == 5:
            bonus_per_level = 0.08  # 8%/级
        elif rarity == 6:
            bonus_per_level = 0.05  # 5%/级
        else:  # 7星+
            bonus_per_level = 0.03  # 3%/级

    # 计算总加成
    effective_refine_level = refine_level - 1 if refine_level <= 10 else 9
    total_bonus = bonus_per_level * effective_refine_level

    # 应用加成
    if before_value < 1:
        return before_value * (1 + total_bonus)
    return (before_value - 1) * (1 + total_bonus) + 1


def to_base36(n: int) -> str:
    """将整数转换为 36 进制大写字符串"""
    if n < 0:
        raise ValueError("n must be non-negative")
    if n == 0:
        return "0"
    digits = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    out = []
    while n:
        n, rem = divmod(n, 36)
        out.append(digits[rem])
    return "".join(reversed(out))


def from_base36(s: str) -> int:
    """将 36 进制字符串解析为整数"""
    s = (s or "").strip().upper()
    if not s:
        raise ValueError("empty")
    return int(s, 36)


def calculate_fish_unit_value(base_value: int, quality_level: int = 0, coins_chance: float = 0.0) -> int:
    """
    统一计算单条鱼在特定品质与金币加成下的单价。
    - 普通品质: base_value
    - 高品质 (quality_level=1): base_value * 2
    - 金币加成 (coins_chance): ceil(base_unit * (1.0 + coins_chance))
    """
    import math
    base_unit = base_value * (2 if quality_level == 1 else 1)
    if coins_chance > 0:
        return math.ceil(base_unit * (1.0 + coins_chance))
    return base_unit


def get_user_coins_chance_by_repo(inventory_repo, item_template_repo, user_id: str, *, conn=None) -> float:
    """
    通过库存与模板仓储获取用户的金币加成比例（如 0.3 代表 +30%）。
    """
    if not inventory_repo or not item_template_repo or not user_id:
        return 0.0
    try:
        equipped_acc = (inventory_repo.get_user_equipped_accessory(user_id, conn=conn)
                        if conn is not None else inventory_repo.get_user_equipped_accessory(user_id))
        if not equipped_acc:
            return 0.0
        acc_template = item_template_repo.get_accessory_by_id(equipped_acc.accessory_id)
        if not acc_template:
            return 0.0
        bonus_coin_mod = getattr(acc_template, "bonus_coin_modifier", 1.0) or 1.0
        if bonus_coin_mod <= 1.0:
            return 0.0
        refined_coin_mod = calculate_after_refine(
            bonus_coin_mod,
            refine_level=getattr(equipped_acc, "refine_level", 1) or 1,
            rarity=getattr(acc_template, "rarity", None)
        )
        return max(0.0, refined_coin_mod - 1.0)
    except Exception:
        return 0.0
