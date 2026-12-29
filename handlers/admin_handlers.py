import asyncio
import os
from pathlib import Path
from hypercorn.config import Config
from hypercorn.asyncio import serve

from astrbot.api import logger
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.core.star.filter.permission import PermissionType
from astrbot.api.message_components import At, Node, Plain

from ..utils import parse_target_user_id, _is_port_available, parse_amount
from ..manager.server import create_app
from ..manager.operations_api import load_operations_credentials
from ..core.services.admin_operations_service import AdminOperationsService
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..main import FishingPlugin


async def modify_coins(plugin: "FishingPlugin", event: AstrMessageEvent):
    """修改用户金币"""
    args = event.message_str.split(" ")

    # 解析目标用户ID（支持@和用户ID两种方式）
    target_user_id, error_msg = parse_target_user_id(event, args, 1)
    if error_msg:
        yield event.plain_result(error_msg)
        return

    # 检查金币数量参数
    if len(args) < 3:
        yield event.plain_result(
            "❌ 请指定金币数量，例如：/修改金币 @用户 1000 或 /修改金币 123456789 1000"
        )
        return

    coins = args[2]
    if not coins.isdigit():
        yield event.plain_result("❌ 金币数量必须是数字，请检查后重试。")
        return

    if plugin.user_service.modify_user_coins(target_user_id, int(coins)).get("success"):
        yield event.plain_result(
            f"✅ 成功修改用户 {target_user_id} 的金币数量为 {coins} 金币"
        )
    else:
        yield event.plain_result("❌ 出错啦！请稍后再试。")


async def modify_premium(plugin: "FishingPlugin", event: AstrMessageEvent):
    """修改用户高级货币"""
    args = event.message_str.split(" ")

    # 解析目标用户ID（支持@和用户ID两种方式）
    target_user_id, error_msg = parse_target_user_id(event, args, 1)
    if error_msg:
        yield event.plain_result(error_msg)
        return

    # 检查高级货币数量参数
    if len(args) < 3:
        yield event.plain_result(
            "❌ 请指定高级货币数量，例如：/修改高级货币 @用户 100 或 /修改高级货币 123456789 100"
        )
        return

    premium = args[2]
    if not premium.isdigit():
        yield event.plain_result("❌ 高级货币数量必须是数字，请检查后重试。")
        return

    user = plugin.user_repo.get_by_id(target_user_id)
    if not user:
        yield event.plain_result("❌ 找不到这位玩家，请确认对方已注册。")
        return
    if not plugin.user_repo.update_player_fields(target_user_id, {"premium_currency": int(premium)}):
        yield event.plain_result("❌ 找不到这位玩家，请确认对方已注册。")
        return
    yield event.plain_result(f"✅ 成功修改用户 {target_user_id} 的高级货币为 {premium}")


async def reward_premium(plugin: "FishingPlugin", event: AstrMessageEvent):
    """奖励用户高级货币"""
    args = event.message_str.split(" ")

    # 解析目标用户ID（支持@和用户ID两种方式）
    target_user_id, error_msg = parse_target_user_id(event, args, 1)
    if error_msg:
        yield event.plain_result(error_msg)
        return

    # 检查高级货币数量参数
    if len(args) < 3:
        yield event.plain_result(
            "❌ 请指定高级货币数量，例如：/奖励高级货币 @用户 100 或 /奖励高级货币 123456789 100"
        )
        return

    premium = args[2]
    if not premium.isdigit():
        yield event.plain_result("❌ 高级货币数量必须是数字，请检查后重试。")
        return

    user = plugin.user_repo.get_by_id(target_user_id)
    if not user:
        yield event.plain_result("❌ 找不到这位玩家，请确认对方已注册。")
        return
    if not plugin.user_repo.adjust_balance(target_user_id, premium_currency_delta=int(premium)):
        yield event.plain_result("❌ 找不到这位玩家，请确认对方已注册。")
        return
    yield event.plain_result(f"✅ 成功给用户 {target_user_id} 奖励 {premium} 高级货币")


async def deduct_premium(plugin: "FishingPlugin", event: AstrMessageEvent):
    """扣除用户高级货币"""
    args = event.message_str.split(" ")

    # 解析目标用户ID（支持@和用户ID两种方式）
    target_user_id, error_msg = parse_target_user_id(event, args, 1)
    if error_msg:
        yield event.plain_result(error_msg)
        return

    # 检查高级货币数量参数
    if len(args) < 3:
        yield event.plain_result(
            "❌ 请指定高级货币数量，例如：/扣除高级货币 @用户 100 或 /扣除高级货币 123456789 100"
        )
        return

    premium = args[2]
    if not premium.isdigit():
        yield event.plain_result("❌ 高级货币数量必须是数字，请检查后重试。")
        return

    user = plugin.user_repo.get_by_id(target_user_id)
    if not user:
        yield event.plain_result("❌ 找不到这位玩家，请确认对方已注册。")
        return
    if int(premium) > user.premium_currency:
        yield event.plain_result("❌ 扣除的高级货币不能超过用户当前拥有数量")
        return
    if not plugin.user_repo.adjust_balance(target_user_id, premium_currency_delta=-int(premium)):
        yield event.plain_result("❌ 扣除的高级货币不能超过用户当前拥有数量")
        return
    yield event.plain_result(f"✅ 成功扣除用户 {target_user_id} 的 {premium} 高级货币")


async def reward_all_coins(plugin: "FishingPlugin", event: AstrMessageEvent):
    """给所有注册用户发放金币"""
    args = event.message_str.split(" ")
    if len(args) < 2:
        yield event.plain_result("❌ 请指定奖励的金币数量，例如：/全体奖励金币 1000 或 /全体奖励金币 一万")
        return
    
    try:
        amount_int = parse_amount(args[1])
        if amount_int <= 0:
            yield event.plain_result("❌ 奖励数量必须是正整数，请检查后重试。")
            return
    except ValueError as e:
        yield event.plain_result(f"❌ 数量格式错误：{str(e)}")
        return
    user_ids = plugin.user_repo.get_all_user_ids()
    if not user_ids:
        yield event.plain_result("❌ 当前没有注册用户。")
        return
    updated = 0
    for uid in user_ids:
        if plugin.user_repo.adjust_balance(uid, coins_delta=amount_int):
            updated += 1
    yield event.plain_result(f"✅ 已向 {updated} 位用户每人发放 {amount_int} 金币")


async def reward_all_premium(plugin: "FishingPlugin", event: AstrMessageEvent):
    """给所有注册用户发放高级货币"""
    args = event.message_str.split(" ")
    if len(args) < 2:
        yield event.plain_result(
            "❌ 请指定奖励的高级货币数量，例如：/全体奖励高级货币 100"
        )
        return
    amount = args[1]
    if not amount.isdigit() or int(amount) <= 0:
        yield event.plain_result("❌ 奖励数量必须是正整数，请检查后重试。")
        return
    amount_int = int(amount)
    user_ids = plugin.user_repo.get_all_user_ids()
    if not user_ids:
        yield event.plain_result("❌ 当前没有注册用户。")
        return
    updated = 0
    for uid in user_ids:
        if plugin.user_repo.adjust_balance(uid, premium_currency_delta=amount_int):
            updated += 1
    yield event.plain_result(f"✅ 已向 {updated} 位用户每人发放 {amount_int} 高级货币")


async def deduct_all_coins(plugin: "FishingPlugin", event: AstrMessageEvent):
    """从所有注册用户扣除金币（不低于0）"""
    args = event.message_str.split(" ")
    if len(args) < 2:
        yield event.plain_result("❌ 请指定扣除的金币数量，例如：/全体扣除金币 1000")
        return
    amount = args[1]
    if not amount.isdigit() or int(amount) <= 0:
        yield event.plain_result("❌ 扣除数量必须是正整数，请检查后重试。")
        return
    amount_int = int(amount)
    user_ids = plugin.user_repo.get_all_user_ids()
    if not user_ids:
        yield event.plain_result("❌ 当前没有注册用户。")
        return
    affected = 0
    total_deducted = 0
    for uid in user_ids:
        deduct = plugin.user_repo.deduct_balance_up_to(uid, amount_int, currency="coins")
        if deduct:
            affected += 1
            total_deducted += deduct
    yield event.plain_result(
        f"✅ 已从 {affected} 位用户总计扣除 {total_deducted} 金币（每人至多 {amount_int}）"
    )


async def deduct_all_premium(plugin: "FishingPlugin", event: AstrMessageEvent):
    """从所有注册用户扣除高级货币（不低于0）"""
    args = event.message_str.split(" ")
    if len(args) < 2:
        yield event.plain_result(
            "❌ 请指定扣除的高级货币数量，例如：/全体扣除高级货币 100"
        )
        return
    amount = args[1]
    if not amount.isdigit() or int(amount) <= 0:
        yield event.plain_result("❌ 扣除数量必须是正整数，请检查后重试。")
        return
    amount_int = int(amount)
    user_ids = plugin.user_repo.get_all_user_ids()
    if not user_ids:
        yield event.plain_result("❌ 当前没有注册用户。")
        return
    affected = 0
    total_deducted = 0
    for uid in user_ids:
        deduct = plugin.user_repo.deduct_balance_up_to(uid, amount_int, currency="premium_currency")
        if deduct:
            affected += 1
            total_deducted += deduct
    yield event.plain_result(
        f"✅ 已从 {affected} 位用户总计扣除 {total_deducted} 高级货币（每人至多 {amount_int}）"
    )


async def reward_coins(plugin: "FishingPlugin", event: AstrMessageEvent):
    """奖励用户金币"""
    args = event.message_str.split(" ")

    # 解析目标用户ID（支持@和用户ID两种方式）
    target_user_id, error_msg = parse_target_user_id(event, args, 1)
    if error_msg:
        yield event.plain_result(error_msg)
        return

    # 检查金币数量参数
    if len(args) < 3:
        yield event.plain_result(
            "❌ 请指定金币数量，例如：/奖励金币 @用户 1000 或 /奖励金币 @用户 一万"
        )
        return

    try:
        coins = parse_amount(args[2])
        if coins <= 0:
            yield event.plain_result("❌ 金币数量必须是正整数，请检查后重试。")
            return
    except ValueError as e:
        yield event.plain_result(f"❌ 数量格式错误：{str(e)}")
        return

    current_coins = plugin.user_service.get_user_currency(target_user_id)
    if not current_coins or not current_coins.get("success"):
        yield event.plain_result("❌ 找不到这位玩家，请确认对方已注册。")
        return
    if plugin.user_repo.adjust_balance(target_user_id, coins_delta=coins):
        yield event.plain_result(f"✅ 成功给用户 {target_user_id} 奖励 {coins} 金币")
    else:
        yield event.plain_result("❌ 出错啦！请稍后再试。")


async def deduct_coins(plugin: "FishingPlugin", event: AstrMessageEvent):
    """扣除用户金币"""
    args = event.message_str.split(" ")

    # 解析目标用户ID（支持@和用户ID两种方式）
    target_user_id, error_msg = parse_target_user_id(event, args, 1)
    if error_msg:
        yield event.plain_result(error_msg)
        return

    # 检查金币数量参数
    if len(args) < 3:
        yield event.plain_result(
            "❌ 请指定金币数量，例如：/扣除金币 @用户 1000 或 /扣除金币 123456789 1000"
        )
        return

    coins = args[2]
    if not coins.isdigit():
        yield event.plain_result("❌ 金币数量必须是数字，请检查后重试。")
        return

    current_coins = plugin.user_service.get_user_currency(target_user_id)
    if not current_coins or not current_coins.get("success"):
        yield event.plain_result("❌ 找不到这位玩家，请确认对方已注册。")
        return
    if int(coins) > current_coins.get("coins"):
        yield event.plain_result("❌ 扣除的金币数量不能超过用户当前拥有的金币数量")
        return
    if plugin.user_repo.adjust_balance(target_user_id, coins_delta=-int(coins)):
        yield event.plain_result(f"✅ 成功扣除用户 {target_user_id} 的 {coins} 金币")
    else:
        yield event.plain_result("❌ 出错啦！请稍后再试。")


def _operations_file(plugin: "FishingPlugin") -> Path:
    return Path(plugin.data_dir) / "fishing_admin_credentials.json"


def _operations_credentials(path: Path, *, file_only=False):
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raw = None if file_only else os.environ.get("FISHING_ADMIN_API_CREDENTIALS")
    except (OSError, UnicodeError):
        logger.warning("无法读取运营 API 凭据文件。")
        return {}
    try:
        return load_operations_credentials(raw)
    except ValueError as error:
        logger.warning(f"运营 API 配置无效，运营接口未启用：{error}")
        return {}


async def _start_admin_server(plugin: "FishingPlugin", credentials, *, host):
    if not await _is_port_available(plugin.port):
        raise RuntimeError(f"端口 {plugin.port} 已被占用")
    services_to_inject = {
        "item_template_service": plugin.item_template_service,
        "user_service": plugin.user_service,
        "market_service": plugin.market_service,
        "fishing_zone_service": plugin.fishing_zone_service,
        "shop_service": plugin.shop_service,
        "stock_service": plugin.stock_service,
        "festival_event_service": getattr(plugin, "festival_event_service", None),
        "achievement_service": getattr(plugin, "achievement_service", None),
        "hextech_service": getattr(plugin, "hextech_service", None),
        "birthday_service": getattr(plugin, "birthday_service", None),
    }
    if credentials:
        services_to_inject["admin_operations_credentials"] = credentials
        services_to_inject["admin_operations_service"] = AdminOperationsService(
            plugin.db_manager.db_path, plugin.item_template_service, plugin.gacha_service,
            plugin.festival_event_service, plugin.fishing_zone_service,
        )
    app = create_app(secret_key=plugin.secret_key, services=services_to_inject)
    config = Config()
    config.bind = [f"{host}:{plugin.port}"]
    task = asyncio.create_task(serve(app, config))
    plugin.web_admin_task = task
    try:
        for _ in range(10):
            if task.done():
                await task
                raise RuntimeError("后台进程提前退出")
            if await plugin._check_port_active():
                return
            await asyncio.sleep(0.5)
        raise TimeoutError("后台服务启动超时")
    except BaseException:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        plugin.web_admin_task = None
        raise


async def autostart_operations_admin(plugin: "FishingPlugin"):
    credentials = _operations_credentials(_operations_file(plugin), file_only=True)
    if credentials:
        try:
            await _start_admin_server(plugin, credentials, host="127.0.0.1")
            logger.info(f"钓鱼运营 API 已启动，监听 127.0.0.1:{plugin.port}。")
        except Exception:
            logger.error("启动钓鱼运营 API 失败。", exc_info=True)


async def start_admin(plugin: "FishingPlugin", event: AstrMessageEvent):
    if plugin.web_admin_task and not plugin.web_admin_task.done():
        yield event.plain_result("❌ 钓鱼后台管理已经在运行中")
        return
    yield event.plain_result("🔄 正在启动钓鱼插件Web管理后台...")
    try:
        credentials_file = _operations_file(plugin)
        credentials = _operations_credentials(credentials_file)
        host = "127.0.0.1" if credentials and credentials_file.is_file() else "0.0.0.0"
        await _start_admin_server(plugin, credentials, host=host)
        yield event.plain_result(
            f"✅ 钓鱼后台已启动！\n🔗 http://localhost:{plugin.port}/admin\n"
            f"监听地址：{host}:{plugin.port}。网页登录密钥请到配置文件中查看。"
        )
    except Exception as e:
        logger.error(f"启动后台失败: {e}", exc_info=True)
        yield event.plain_result(f"❌ 启动后台失败: {e}")


async def stop_admin(plugin: "FishingPlugin", event: AstrMessageEvent):
    """关闭钓鱼后台管理"""
    if (
        not hasattr(plugin, "web_admin_task")
        or not plugin.web_admin_task
        or plugin.web_admin_task.done()
    ):
        yield event.plain_result("❌ 钓鱼后台管理没有在运行中")
        return

    try:
        # 1. 请求取消任务
        plugin.web_admin_task.cancel()
        # 2. 等待任务实际被取消
        await plugin.web_admin_task
    except asyncio.CancelledError:
        # 3. 捕获CancelledError，这是成功关闭的标志
        logger.info("钓鱼插件Web管理后台已成功关闭")
        yield event.plain_result("✅ 钓鱼后台已关闭")
    except Exception as e:
        # 4. 捕获其他可能的意外错误
        logger.error(f"关闭钓鱼后台管理时发生意外错误: {e}", exc_info=True)
        yield event.plain_result(f"❌ 关闭钓鱼后台管理失败: {e}")


async def sync_initial_data(plugin: "FishingPlugin", event: AstrMessageEvent):
    """从 initial_data.py 同步所有初始设定（道具、商店等）。"""
    try:
        plugin.data_setup_service.sync_all_initial_data()
        yield event.plain_result("✅ 所有初始设定数据同步成功！")
    except Exception as e:
        logger.error(f"同步初始设定数据时出错: {e}")
        yield event.plain_result(f"❌ 同步初始设定数据失败: {e}")


async def impersonate_start(plugin: "FishingPlugin", event: AstrMessageEvent):
    """管理员开始扮演一名用户。"""
    admin_id = event.get_sender_id()
    args = event.message_str.split(" ")

    # 如果已经在线，则显示当前状态
    if admin_id in plugin.impersonation_map:
        target_user_id = plugin.impersonation_map[admin_id]
        target_user = plugin.user_repo.get_by_id(target_user_id)
        nickname = target_user.nickname if target_user else "未知玩家"
        yield event.plain_result(f"你当前正在代理用户: {nickname} ({target_user_id})")
        return

    # 解析目标用户ID（支持@和用户ID两种方式）
    target_user_id, error_msg = parse_target_user_id(event, args, 1)
    if error_msg:
        yield event.plain_result(
            f"用法: /代理上线 <目标用户ID> 或 /代理上线 @用户\n{error_msg}"
        )
        return

    target_user = plugin.user_repo.get_by_id(target_user_id)
    if not target_user:
        yield event.plain_result("❌ 找不到这位玩家。")
        return

    plugin.impersonation_map[admin_id] = target_user_id
    nickname = target_user.nickname
    yield event.plain_result(
        f"✅ 你已成功代理用户: {nickname} ({target_user_id})。\n现在你发送的所有游戏指令都将以这位玩家的身份执行。\n使用 /代理下线 结束代理。"
    )


async def impersonate_stop(plugin: "FishingPlugin", event: AstrMessageEvent):
    """管理员结束扮演用户。"""
    admin_id = event.get_sender_id()
    if admin_id in plugin.impersonation_map:
        del plugin.impersonation_map[admin_id]
        yield event.plain_result("✅ 你已成功结束代理。")
    else:
        yield event.plain_result("❌ 你当前没有在代理任何用户。")


async def reward_all_items(plugin: "FishingPlugin", event: AstrMessageEvent):
    """给所有注册用户发放道具"""
    args = event.message_str.split(" ")
    if len(args) < 4:
        yield event.plain_result(
            "❌ 请指定道具类型、道具编号和数量，例如：/全体发放道具 item 1 5"
        )
        return

    item_type = args[1]
    item_id_str = args[2]
    quantity_str = args[3]

    # 验证道具ID
    if not item_id_str.isdigit():
        yield event.plain_result("❌ 道具编号必须是数字，请检查后重试。")
        return
    item_id = int(item_id_str)

    # 验证数量
    if not quantity_str.isdigit() or int(quantity_str) <= 0:
        yield event.plain_result("❌ 数量必须是正整数，请检查后重试。")
        return
    quantity = int(quantity_str)

    # 验证道具类型
    valid_types = ["item", "bait", "rod", "accessory"]
    if item_type not in valid_types:
        yield event.plain_result(
            f"❌ 不支持的道具类型。支持的类型：{', '.join(valid_types)}"
        )
        return

    # 验证道具是否存在
    item_template = None
    if item_type == "item":
        item_template = plugin.item_template_repo.get_item_by_id(item_id)
    elif item_type == "bait":
        item_template = plugin.item_template_repo.get_bait_by_id(item_id)
    elif item_type == "rod":
        item_template = plugin.item_template_repo.get_rod_by_id(item_id)
    elif item_type == "accessory":
        item_template = plugin.item_template_repo.get_accessory_by_id(item_id)

    if not item_template:
        yield event.plain_result(f"❌ 道具不存在，请检查道具编号和类型。")
        return

    # 获取所有用户ID
    user_ids = plugin.user_repo.get_all_user_ids()
    if not user_ids:
        yield event.plain_result("❌ 当前没有注册用户。")
        return

    # 给所有用户发放道具
    success_count = 0
    failed_count = 0

    for user_id in user_ids:
        try:
            result = plugin.user_service.add_item_to_user_inventory(
                user_id, item_type, item_id, quantity
            )
            if result.get("success", False):
                success_count += 1
            else:
                failed_count += 1
        except Exception as e:
            failed_count += 1
            logger.error(f"给用户 {user_id} 发放道具失败: {e}")

    item_name = getattr(item_template, "name", f"编号：{item_id}")
    yield event.plain_result(
        f"✅ 全体发放道具完成！\n📦 道具：{item_name} x{quantity}\n✅ 成功：{success_count} 位用户\n❌ 失败：{failed_count} 位用户"
    )


async def replenish_fish_pools(plugin: "FishingPlugin", event: AstrMessageEvent):
    """补充鱼池 - 重置所有钓鱼区域的稀有鱼当前周期剩余数量"""
    try:
        # 获取所有钓鱼区域
        all_zones = plugin.inventory_repo.get_all_zones()
        
        if not all_zones:
            yield event.plain_result("❌ 没有找到任何钓鱼区域。")
            return
        
        # 重置所有有配额的区域的稀有鱼周期计数
        from ..core.utils import get_now
        now = get_now()
        reset_count = 0
        zone_details = []
        
        for zone in all_zones:
            quota = zone.rare_fish_quota_per_cycle if zone.rare_fish_quota_per_cycle is not None else zone.daily_rare_fish_quota
            if quota > 0:  # 只重置有配额的区域
                zone.rare_fish_caught_this_cycle = 0
                zone.rare_fish_caught_today = 0  # 同步旧字段
                zone.rare_fish_quota_last_reset_at = now
                plugin.inventory_repo.update_fishing_zone(zone)
                reset_count += 1
                zone_details.append(f"🎣 {zone.name}：每周期配额 {quota} 条")
        
        if reset_count == 0:
            yield event.plain_result("❌ 没有找到任何有稀有鱼配额的钓鱼区域。")
            return
        
        # 构建结果消息
        result_msg = f"✅ 鱼池补充完成！已重置 {reset_count} 个钓鱼区域的稀有鱼周期剩余数量。\n\n"
        result_msg += "📋 重置详情：\n"
        result_msg += "\n".join(zone_details)
        result_msg += f"\n\n🔄 所有区域的稀有鱼(4星及以上)剩余数量已重置为本周期满配额状态。"
        
        yield event.plain_result(result_msg)
        
        logger.info(f"管理员 {event.get_sender_id()} 执行了鱼池补充操作，重置了 {reset_count} 个钓鱼区域")
        
    except Exception as e:
        logger.error(f"补充鱼池时发生错误: {e}")
        yield event.plain_result(f"❌ 补充鱼池时发生错误：{str(e)}")
        return


async def grant_title(plugin: "FishingPlugin", event: AstrMessageEvent):
    """授予用户称号"""
    args = event.message_str.split(" ")
    
    # 解析目标用户ID（支持@和用户ID两种方式）
    target_user_id, error_msg = parse_target_user_id(event, args, 1)
    if error_msg:
        yield event.plain_result(error_msg)
        return
    
    # 检查称号名称参数
    if len(args) < 3:
        yield event.plain_result(
            "❌ 请指定称号名称，例如：/授予称号 @用户 钓鱼大师 或 /授予称号 123456789 钓鱼大师"
        )
        return
    
    title_name = " ".join(args[2:])  # 支持称号名称中包含空格
    
    result = plugin.user_service.grant_title_to_user_by_name(target_user_id, title_name)
    yield event.plain_result(result["message"])


async def revoke_title(plugin: "FishingPlugin", event: AstrMessageEvent):
    """移除用户称号"""
    args = event.message_str.split(" ")
    
    # 解析目标用户ID（支持@和用户ID两种方式）
    target_user_id, error_msg = parse_target_user_id(event, args, 1)
    if error_msg:
        yield event.plain_result(error_msg)
        return
    
    # 检查称号名称参数
    if len(args) < 3:
        yield event.plain_result(
            "❌ 请指定称号名称，例如：/移除称号 @用户 钓鱼大师 或 /移除称号 123456789 钓鱼大师"
        )
        return
    
    title_name = " ".join(args[2:])  # 支持称号名称中包含空格
    
    result = plugin.user_service.revoke_title_from_user_by_name(target_user_id, title_name)
    yield event.plain_result(result["message"])


async def create_title(plugin: "FishingPlugin", event: AstrMessageEvent):
    """创建自定义称号"""
    args = event.message_str.split(" ")
    
    if len(args) < 3:
        yield event.plain_result(
            "❌ 请指定称号名称和描述，例如：/创建称号 称号名称 描述 [显示格式]\n"
            "显示格式可选，默认为 {name}，可以使用 {name} 和 {username} 占位符"
        )
        return
    
    title_name = args[1]
    description = " ".join(args[2:-1]) if len(args) > 3 and args[-1].startswith("{") else " ".join(args[2:])
    display_format = args[-1] if len(args) > 3 and args[-1].startswith("{") else "{name}"
    
    # 如果描述为空，使用默认值
    if not description:
        description = f"自定义称号：{title_name}"
    
    result = plugin.user_service.create_custom_title(title_name, description, display_format)
    yield event.plain_result(result["message"])
