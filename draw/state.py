import json
import math
from datetime import datetime
from typing import Any, Dict, Optional

from PIL import Image

from ..core.utils import format_remaining_time
from .player_cards import (
    ACCENT, ALERT, ALERT_TINT, GOLD, INK, POSITIVE, RARITY_STAR, SECONDARY, TINT, PlayerCardLayout,
    avatar_badge, durability_line,
)
from .utils import get_user_avatar


def _equipment_card(label, equipment, detail=None):
    name = equipment['name'] if equipment else '未使用' if label == '鱼饵' else '未装备'
    title = ((f'{label}  ', ACCENT), (name, INK if equipment else SECONDARY))
    lines = [(title, 24, INK)]
    if equipment:
        rarity = equipment.get('rarity', 1)
        if detail is None:
            detail = ((f'{RARITY_STAR} {rarity}', GOLD if rarity >= 8 else SECONDARY),
                      (f" · 精炼 {equipment.get('refine_level', 1)}", INK))
        lines.append((detail, 21, INK))
    return lines


def _status_line(label, value, color=INK):
    return (((f'{label}  ', INK), (value, color)), 22, INK)


async def draw_state_image(user_data: Dict[str, Any], data_dir: str, avatar_config: dict = None) -> Image.Image:
    avatar = None
    if user_id := user_data.get('user_id'):
        avatar = await get_user_avatar(user_id, data_dir, 48, avatar_config)
    title = user_data.get('current_title')
    if isinstance(title, dict):
        title = title.get('name', '未知称号')
    layout = PlayerCardLayout(rarity_stars=True)
    nickname = user_data.get('nickname') or '未知玩家'
    layout.heading('玩家状态', nickname, avatar_badge(nickname, avatar, size=48), title, compact=True)

    coins = user_data.get('coins', 0)
    pond = user_data.get('pond_info') or {}
    fish_count = pond.get('capacity_used', pond.get('total_count', 0))
    capacity = user_data.get('fish_pond_capacity')
    count_text = f'{fish_count:,}' if fish_count is not None else '未知'
    capacity_text = f'{count_text} / {capacity:,} 条' if capacity is not None else f'{count_text} 条'
    pond_full = capacity is not None and capacity > 0 and fish_count is not None and fish_count >= capacity
    balance = [('金币余额', 21, INK), (f'{coins:,}', 33, GOLD)]
    if 'premium_currency' in user_data:
        balance.append((f"高级货币 {user_data['premium_currency']:,}", 21, ACCENT))
    layout.row(
        balance,
        [('鱼塘容量', 21, INK), (capacity_text, 33, ALERT if pond_full else ACCENT),
         (f"估值 {pond.get('total_value', 0):,} 金币", 21, INK)],
        fill=TINT, padding=10,
    )

    unread = user_data.get('unread_notification_count', 0)
    signed = user_data.get('signed_in_today', False)
    matured = user_data.get('matured_fixed_count', 0)
    notices = f'未读通知 {unread:,} 条' if unread else '无未读通知'
    checkin = '今日已签到' if signed else '今日未签到'
    has_matured = matured and user_data.get('has_bank_account')
    reminders = ((notices, ALERT if unread else SECONDARY), ('  ·  ', SECONDARY),
                 (checkin, POSITIVE if signed else ALERT))
    if has_matured:
        reminders += (('  ·  ', SECONDARY), (f'定期到期 {matured:,} 笔', ALERT))
    has_reminder = unread or not signed or has_matured
    layout.row([(reminders, 23, SECONDARY)],
               fill=ALERT_TINT if has_reminder else TINT, padding=8)

    layout.section('当前装备')
    rod = user_data.get('current_rod')
    accessory = user_data.get('current_accessory')
    bait = user_data.get('current_bait')
    rod_lines = _equipment_card('鱼竿', rod)
    if rod:
        rod_lines.append(durability_line(rod))
    bait_info = ((f"{RARITY_STAR} {bait.get('rarity', 1)} · ", SECONDARY),
                 (f"剩余 {bait.get('quantity', 0):,}", ACCENT)) if bait else None
    zone = user_data.get('fishing_zone') or {}
    quota = zone.get('rare_fish_quota_per_cycle')
    caught = zone.get('rare_fish_caught_this_cycle')
    quota = zone.get('rare_fish_quota', 0) if quota is None else quota
    caught = zone.get('rare_fish_caught', 0) if caught is None else caught
    zone_lines = [((('区域  ', ACCENT), (zone.get('name') or '未知区域', INK)), 24, INK)]
    if zone:
        detail = f'本周期稀有鱼剩余 {quota - caught} 条' if quota > caught else (
            '此区域无稀有鱼' if quota == 0 else '本周期稀有鱼已捕完'
        )
        zone_lines.append((detail, 21, POSITIVE if quota > caught else SECONDARY))
    layout.row(rod_lines + _equipment_card('饰品', accessory),
               _equipment_card('鱼饵', bait, bait_info) + zone_lines, padding=10)

    layout.section('活动与冷却')
    auto = user_data.get('auto_fishing_enabled')
    steal = user_data.get('steal_cooldown_remaining', 0)
    electric = user_data.get('electric_fish_cooldown_remaining', 0)
    layout.row(
        [_status_line('自动钓鱼', '已开启' if auto else '已关闭', POSITIVE if auto else ALERT),
         _status_line('偷鱼', format_remaining_time(steal) if steal > 0 else '可用',
                      SECONDARY if steal > 0 else POSITIVE),
         _status_line('电鱼', format_remaining_time(electric) if electric > 0 else '可用',
                      SECONDARY if electric > 0 else POSITIVE),
         _status_line('累计钓鱼', f"{user_data.get('total_fishing_count', 0):,} 次")],
        [_status_line(label, f'剩余 {remaining} 次' if remaining > 0 else '已用完',
                      ACCENT if remaining > 0 else SECONDARY)
         for label, remaining in (('擦弹', user_data.get('wipe_bomb_remaining', 0)),
                                  ('命运之轮', user_data.get('wof_remaining_plays', 0)),
                                  ('深海探险', user_data.get('deep_sea_remaining', 0)))],
        padding=10,
    )

    layout.section('银行')
    if user_data.get('has_bank_account'):
        fixed = f'定期 {matured:,} 笔已到期' if matured else '定期 暂无到期存款'
        lines = [((('活期  ', INK), (f"{user_data.get('bank_current_balance', 0):,} 金币", GOLD)), 22, INK),
                 (fixed, 21, ALERT if matured else SECONDARY)]
        if countdown := user_data.get('settlement_countdown'):
            lines.append((f'下次结息 {countdown}', 21, SECONDARY))
    else:
        lines = [('暂无银行账户  ·  /存款 活期 金额', 21, SECONDARY)]
    layout.row(lines, padding=8)
    return layout.finish(f"生成时间 {datetime.now():%Y-%m-%d %H:%M:%S}")


def get_user_state_data(user_repo, inventory_repo, item_template_repo, log_repo, buff_repo, game_config, user_id: str, bank_service=None, notification_repo=None, hextech_service=None) -> Optional[Dict[str, Any]]:
    """
    获取用户状态数据
    
    Args:
        user_repo: 用户仓储
        inventory_repo: 库存仓储
        item_template_repo: 物品模板仓储
        log_repo: 日志仓储
        buff_repo: 用户增益仓储
        game_config: 游戏配置
        user_id: 用户ID
    
    Returns:
        包含用户状态信息的字典，如果用户不存在则返回None
    """
    from ..core.utils import get_now, get_today, calculate_fish_unit_value
    from ..core.services.hextech_game_balance import steal_cooldown
    
    # 获取用户基本信息
    user = user_repo.get_by_id(user_id)
    if not user:
        return None
    
    # 获取当前装备的鱼竿
    current_rod = None
    rod_instance = inventory_repo.get_user_equipped_rod(user_id)
    if rod_instance:
        rod_template = item_template_repo.get_rod_by_id(rod_instance.rod_id)
        if rod_template:
            # 计算精炼后的最大耐久度，与背包一致：原始 * (1.5)^(精炼等级-1)
            if rod_template.durability is not None:
                refined_max_durability = int(rod_template.durability * (1.5 ** (max(rod_instance.refine_level, 1) - 1)))
            else:
                refined_max_durability = None

            # 如果实例是无限耐久，则上限也视为 None
            if rod_instance.current_durability is None:
                refined_max_durability = None

            current_rod = {
                'name': rod_template.name,
                'rarity': rod_template.rarity,
                'refine_level': rod_instance.refine_level,
                'current_durability': rod_instance.current_durability,
                'max_durability': refined_max_durability
            }
    
    # 获取当前装备的饰品
    current_accessory = None
    accessory_instance = inventory_repo.get_user_equipped_accessory(user_id)
    if accessory_instance:
        accessory_template = item_template_repo.get_accessory_by_id(accessory_instance.accessory_id)
        if accessory_template:
            current_accessory = {
                'name': accessory_template.name,
                'rarity': accessory_template.rarity,
                'refine_level': accessory_instance.refine_level
            }
    
    # 获取当前使用的鱼饵
    current_bait = None
    if user.current_bait_id:
        bait_template = item_template_repo.get_bait_by_id(user.current_bait_id)
        if bait_template:
            # 获取用户的鱼饵库存
            bait_inventory = inventory_repo.get_user_bait_inventory(user_id)
            bait_quantity = bait_inventory.get(user.current_bait_id, 0)
            current_bait = {
                'name': bait_template.name,
                'rarity': bait_template.rarity,
                'quantity': bait_quantity
            }
    
    # 获取钓鱼区域信息
    fishing_zone = None
    if user.fishing_zone_id:
        zone = inventory_repo.get_zone_by_id(user.fishing_zone_id)
        if zone:
            quota = zone.rare_fish_quota_per_cycle if hasattr(zone, 'rare_fish_quota_per_cycle') and zone.rare_fish_quota_per_cycle is not None else (zone.daily_rare_fish_quota if hasattr(zone, 'daily_rare_fish_quota') else 0)
            caught = zone.rare_fish_caught_this_cycle if hasattr(zone, 'rare_fish_caught_this_cycle') and zone.rare_fish_caught_this_cycle is not None else (zone.rare_fish_caught_today if hasattr(zone, 'rare_fish_caught_today') else 0)
            fishing_zone = {
                'name': zone.name,
                'description': zone.description,
                'rare_fish_quota': quota,
                'rare_fish_caught': caught,
                'rare_fish_quota_per_cycle': quota,
                'rare_fish_caught_this_cycle': caught,
            }
    
    # 计算偷鱼剩余CD时间
    steal_cooldown_remaining = 0
    if user.last_steal_time:
        cooldown_seconds = game_config.get("steal", {}).get("cooldown_seconds", 14400)
        card = hextech_service.get_selected_card(user_id) if hextech_service else None
        cooldown_seconds, _ = steal_cooldown(cooldown_seconds, card)
        now = get_now()
        # 处理时区问题
        if user.last_steal_time.tzinfo is None and now.tzinfo is not None:
            now = now.replace(tzinfo=None)
        elif user.last_steal_time.tzinfo is not None and now.tzinfo is None:
            now = now.replace(tzinfo=user.last_steal_time.tzinfo)
        
        elapsed = (now - user.last_steal_time).total_seconds()
        if elapsed < cooldown_seconds:
            steal_cooldown_remaining = math.ceil(cooldown_seconds - elapsed)

    # 计算电鱼CD时间
    electric_fish_cooldown_remaining = 0
    if hasattr(user, 'last_electric_fish_time') and user.last_electric_fish_time:
        cooldown_seconds = game_config.get("electric_fish", {}).get("cooldown_seconds", 7200)
        now = get_now()
        if user.last_electric_fish_time.tzinfo is None and now.tzinfo is not None:
            now = now.replace(tzinfo=None)
        elif user.last_electric_fish_time.tzinfo is not None and now.tzinfo is None:
            now = now.replace(tzinfo=user.last_electric_fish_time.tzinfo)
        
        elapsed = (now - user.last_electric_fish_time).total_seconds()
        if elapsed < cooldown_seconds:
            electric_fish_cooldown_remaining = math.ceil(cooldown_seconds - elapsed)
    
    # 获取当前称号
    current_title = None
    if hasattr(user, 'current_title_id') and user.current_title_id:
        try:
            # 尝试从各种可能的来源获取称号信息
            title_info = None
            if hasattr(item_template_repo, 'get_title_by_id'):
                title_info = item_template_repo.get_title_by_id(user.current_title_id)
            
            if title_info:
                current_title = {
                    'id': user.current_title_id,
                    'name': title_info.name if hasattr(title_info, 'name') else str(title_info)
                }
            else:
                # 如果无法获取详细信息，至少显示称号ID
                current_title = {
                    'id': user.current_title_id,
                    'name': f"称号#{user.current_title_id}"
                }
        except:
            # 如果获取称号失败，忽略
            current_title = None
    
    # 获取总钓鱼次数
    total_fishing_count = getattr(user, 'total_fishing_count', 0)
    
    # 获取偷鱼总价值
    # steal_total_value = getattr(user, 'steal_total_value', 0)
    steal_total_value = '0' # 似乎没有偷鱼总价值字段？

    # 检查今日是否签到
    signed_in_today = log_repo.has_checked_in(user_id, get_today())
    
    # 计算擦弹剩余次数
    wipe_bomb_remaining = 0
    # 确保 user 对象有新添加的字段，做向后兼容
    if hasattr(user, 'last_wipe_bomb_date') and hasattr(user, 'wipe_bomb_attempts_today'):
        base_max_attempts = game_config.get("wipe_bomb", {}).get("max_attempts_per_day", 3)
        extra_attempts = 0
        boost_buff = buff_repo.get_active_by_user_and_type(user_id, "WIPE_BOMB_ATTEMPTS_BOOST")
        if boost_buff and boost_buff.payload:
            try:
                extra_attempts = json.loads(boost_buff.payload).get("amount", 0)
            except json.JSONDecodeError: pass
        
        total_max_attempts = base_max_attempts + extra_attempts
        
        today_str = get_today().strftime('%Y-%m-%d')
        used_attempts_today = 0
        # 如果记录的日期是今天，就使用记录的次数；否则次数为0
        if user.last_wipe_bomb_date == today_str:
            used_attempts_today = user.wipe_bomb_attempts_today

        wipe_bomb_remaining = max(0, total_max_attempts - used_attempts_today)
    else:
        # 如果数据库中的用户数据还没有新字段（例如，尚未迁移），提供一个默认值
        wipe_bomb_remaining = game_config.get("wipe_bomb", {}).get("max_attempts_per_day", 3)

    # 计算命运之轮剩余次数
    wheel_of_fate_daily_limit = game_config.get("wheel_of_fate_daily_limit", 3)
    wof_remaining_plays = 0
    if hasattr(user, 'last_wof_date') and hasattr(user, 'wof_plays_today'):
        today_str = get_today().strftime('%Y-%m-%d')
        if user.last_wof_date == today_str:
            wof_remaining_plays = max(0, wheel_of_fate_daily_limit - user.wof_plays_today)
        else:
            wof_remaining_plays = wheel_of_fate_daily_limit
    else:
        # 兼容旧数据，给予最大次数
        wof_remaining_plays = wheel_of_fate_daily_limit

    # 计算深海探险剩余次数
    deep_sea_daily_limit = game_config.get("deep_sea_daily_limit", 3)
    deep_sea_remaining = 0
    if hasattr(user, 'last_deep_sea_date') and hasattr(user, 'deep_sea_attempts_today'):
        today_str = get_today().strftime('%Y-%m-%d')
        if user.last_deep_sea_date == today_str:
            deep_sea_remaining = max(0, deep_sea_daily_limit - user.deep_sea_attempts_today)
        else:
            deep_sea_remaining = deep_sea_daily_limit
    else:
        deep_sea_remaining = deep_sea_daily_limit

    # 获取鱼塘信息
    capacity_used = None
    try:
        # 鱼塘库存保存了获得/转移时的固定结算单价。
        inventory_items = inventory_repo.get_fish_inventory(user_id)
        
        capacity_used = sum(item.quantity for item in inventory_items or [])
        total_count = 0
        total_value = 0
        if inventory_items:
            for item in inventory_items:
                template = item_template_repo.get_fish_by_id(item.fish_id)
                if template:
                    unit_val = item.unit_value or calculate_fish_unit_value(
                        template.base_value, item.quality_level, 0.0
                    )
                    total_value += unit_val * item.quantity
                    total_count += item.quantity
        
        pond_info = {
            'total_count': total_count,
            'total_value': total_value,
            'capacity_used': capacity_used,
        }
            
    except Exception:
        # 如果获取鱼塘信息失败，设置为默认值
        pond_info = {'total_count': 0, 'total_value': 0, 'capacity_used': capacity_used}

    # 获取银行信息
    bank_current_balance = 0  # 活期余额
    bank_fixed_balance = 0  # 定期余额
    settlement_countdown = ""  # 下次结算倒计时
    matured_fixed_count = 0  # 到期定期存款笔数
    has_bank_account = False  # 是否有银行账户

    if bank_service:
        try:
            account = bank_service.bank_repo.get_account(user_id)
            if account:
                has_bank_account = True
                bank_current_balance = account.current_balance
                bank_fixed_balance = account.fixed_balance
                settlement_countdown = bank_service._get_settlement_countdown()

                # 检查定期存款到期情况
                from ..core.domain.bank_models import DepositType
                fixed_records = bank_service.bank_repo.get_deposit_records_by_user(
                    user_id, DepositType.FIXED, "active"
                )
                matured_fixed_count = sum(1 for r in fixed_records if r.is_matured())
        except Exception as e:
            # 获取银行信息失败，使用默认值
            pass

    # 查询未读通知数量
    unread_notification_count = 0
    if notification_repo:
        try:
            unread_notification_count = notification_repo.get_unread_count(user_id)
        except Exception:
            pass

    return {
        'user_id': user.user_id,
        'nickname': user.nickname or user.user_id,
        'coins': user.coins,
        'premium_currency': getattr(user, 'premium_currency', 0),
        'current_rod': current_rod,
        'current_accessory': current_accessory,
        'current_bait': current_bait,
        'auto_fishing_enabled': user.auto_fishing_enabled,
        'steal_cooldown_remaining': steal_cooldown_remaining,
        'electric_fish_cooldown_remaining': electric_fish_cooldown_remaining,
        'fishing_zone': fishing_zone,
        'current_title': current_title,
        'total_fishing_count': total_fishing_count,
        'steal_total_value': steal_total_value,
        'signed_in_today': signed_in_today,
        'wipe_bomb_remaining': wipe_bomb_remaining,
        'pond_info': pond_info,
        'fish_pond_capacity': getattr(user, 'fish_pond_capacity', None),
        'wof_remaining_plays': wof_remaining_plays,
        'deep_sea_remaining': deep_sea_remaining,
        'bank_current_balance': bank_current_balance,  # 活期余额
        'bank_fixed_balance': bank_fixed_balance,  # 定期余额
        'settlement_countdown': settlement_countdown,  # 下次结算倒计时
        'matured_fixed_count': matured_fixed_count,  # 到期定期存款笔数
        'has_bank_account': has_bank_account,  # 是否有银行账户
        'unread_notification_count': unread_notification_count,  # 未读通知数
    }
