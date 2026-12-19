import os
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.core.message.components import At
from ..draw.utils import run_in_thread, async_save_image
from ..core.database.bait_supplies import BAIT_SHOP_NAME, BAIT_SUPPLY_CATEGORY
from ..core.utils import get_today
from ..utils import to_percentage, format_rarity_display, parse_amount
from .display_format import equipment_message, equipment_pages
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..main import FishingPlugin


async def user_backpack(plugin: "FishingPlugin", event: AstrMessageEvent):
    """查看用户背包"""
    user_id = plugin._get_effective_user_id(event)
    if user := plugin.user_repo.get_by_id(user_id):
        try:
            # 导入绘制函数
            from ..draw.backpack import draw_backpack_image, get_user_backpack_data

            # 获取用户背包数据（限制每个分类最多显示50个物品，在线程中获取避免卡死事件循环）
            backpack_data = await run_in_thread(
                get_user_backpack_data, plugin.inventory_service, user_id, max_items_per_category=50
            )

            # 设置用户昵称
            backpack_data["nickname"] = user.nickname or user_id
            
            # 如果物品总数超过200，先给出警告提示
            total_items = (backpack_data.get('total_rods', 0) + 
                          backpack_data.get('total_accessories', 0) + 
                          backpack_data.get('total_baits', 0) + 
                          backpack_data.get('total_items', 0))
            
            if total_items > 200:
                yield event.plain_result(
                    f"⚠️ 检测到你的背包有 {total_items} 个物品！\n"
                    "💡 物品过多可能导致图片生成较慢或失败，建议先清理背包。\n"
                    "📝 你也可以使用「鱼竿」「饰品」「鱼饵」「道具」命令分类查看。\n"
                    "⏳ 正在生成背包图片，请稍候..."
                )

            # 生成背包图像
            avatar_config = plugin.game_config.get("avatar_config", {})
            image = await draw_backpack_image(backpack_data, plugin.data_dir, avatar_config)
            # 异步保存图像到临时文件
            image_path = os.path.join(plugin.tmp_dir, "user_backpack.png")
            await async_save_image(image, image_path, compress_level=2)
            yield event.image_result(image_path)
            
            # 如果内容被截断或过滤，额外发送提示
            if backpack_data.get('is_truncated', False):
                filter_info = []
                if backpack_data.get('rods_filtered', False):
                    filter_info.append(f"鱼竿：仅显示5星以上 ({backpack_data['displayed_rods']}/{backpack_data['total_rods']})")
                if backpack_data.get('accessories_filtered', False):
                    filter_info.append(f"饰品：仅显示5星以上 ({backpack_data['displayed_accessories']}/{backpack_data['total_accessories']})")
                
                filter_text = "\n".join([f"• {info}" for info in filter_info]) if filter_info else ""
                
                yield event.plain_result(
                    f"💡 提示：由于物品过多，已自动过滤显示内容。\n"
                    f"{filter_text}\n\n"
                    "🧹 建议及时清理背包：\n"
                    "• /出售所有鱼竿 - 快速清理鱼竿\n"
                    "• /出售所有饰品 - 快速清理饰品\n"
                    "• /出售 [编号] - 出售指定装备\n\n"
                    "📝 使用分类命令查看完整列表：\n"
                    "• /鱼竿 - 查看所有鱼竿（自动过滤）\n"
                    "• /饰品 - 查看所有饰品（自动过滤）\n"
                    "• /鱼饵 - 查看所有鱼饵\n"
                    "• /道具 - 查看所有道具"
                )
        except Exception as e:
            # 记录错误日志
            from astrbot.api import logger

            logger.error(f"生成背包图片时发生错误: {e}", exc_info=True)

            # 返回错误信息
            yield event.plain_result(
                "❌ 生成背包图片时发生错误。\n\n"
                "💡 可能的原因：\n"
                "1. 背包物品过多导致处理超时\n"
                "2. 内存不足\n\n"
                "🔧 建议操作：\n"
                "• 使用「鱼竿」「饰品」「鱼饵」「道具」命令分类查看\n"
                "• 清理不需要的物品（出售低品质装备、使用道具等）\n"
                "• 如果问题持续存在，请联系管理员"
            )
    else:
        yield event.plain_result("❌ 你还没有注册，请先使用 /注册 命令注册。")


async def pond(plugin: "FishingPlugin", event: AstrMessageEvent):
    """查看用户鱼塘内的鱼"""
    user_id = plugin._get_effective_user_id(event)
    if pond_fish := plugin.inventory_service.get_user_fish_pond(user_id):
        fishes = pond_fish["fishes"]
        # 把fishes按稀有度分组
        fished_by_rarity = {}
        for fish in fishes:
            rarity = fish.get("rarity", "未知")
            if rarity not in fished_by_rarity:
                fished_by_rarity[rarity] = []
            fished_by_rarity[rarity].append(fish)
        # 构造输出信息
        message = "【🐠 鱼塘】：\n"

        for rarity in sorted(fished_by_rarity.keys(), reverse=True):
            fish_list = fished_by_rarity[rarity]
            if fish_list:
                message += f"\n {format_rarity_display(rarity)}：\n"
                for fish in fish_list:
                    fish_id = int(fish.get("fish_id", 0) or 0)
                    quality_level = fish.get('quality_level', 0)
                    # 生成带品质标识的FID
                    if quality_level == 1:
                        fcode = f"F{fish_id}H" if fish_id else "F0H"  # H代表✨高品质
                    else:
                        fcode = f"F{fish_id}" if fish_id else "F0"   # 普通品质
                    # 显示品质信息
                    quality_display = ""
                    if quality_level == 1:
                        quality_display = " ✨高品质"
                    tag_display = f" [🏆{fish['event_tag']}]" if fish.get("event_tag") else ""
                    is_premium = str(fish.get("sell_currency") or "coins").strip().lower() == "premium"
                    price_str = f"💎{fish['actual_value']}高级货币 / 个" if is_premium else f"{fish['actual_value']}金币 / 个"
                    message += f"  - {fish['name']}{quality_display}{tag_display} x  {fish['quantity']} （{price_str}） 编号：{fcode}\n"
        message += f"\n🐟 总鱼数：{pond_fish['stats']['total_count']} 条\n"
        message += f"💰 总金币价值：{pond_fish['stats']['total_value']} 金币\n"
        if pond_fish['stats'].get('total_premium_value', 0) > 0:
            message += f"💎 总高级货币价值：{pond_fish['stats']['total_premium_value']} 高级货币\n"
        yield event.plain_result(message)
    else:
        yield event.plain_result("🐟 你的鱼塘是空的，快去钓鱼吧！")


async def peek_pond(plugin: "FishingPlugin", event: AstrMessageEvent):
    """偷看他人鱼塘内的鱼"""
    user_id = plugin._get_effective_user_id(event)
    message_obj = event.message_obj
    target_user_id = None

    # 首先尝试从@中获取用户ID
    if hasattr(message_obj, "message"):
        # 检查消息中是否有At对象
        for comp in message_obj.message:
            if isinstance(comp, At):
                # 排除机器人本身的id
                if comp.qq != message_obj.self_id:
                    target_user_id = str(comp.qq)
                    break

    # 如果没有@，尝试从消息文本中解析
    if target_user_id is None:
        message_text = event.message_str.strip()
        if len(message_text.split()) > 1:
            # 支持 "偷看鱼塘 用户ID" 格式
            parts = message_text.split()
            if len(parts) >= 2:
                target_user_id = parts[1].strip()

    if not target_user_id:
        yield event.plain_result(
            "❌ 请指定要查看的用户！\n用法：/偷看鱼塘 @用户 或 /偷看鱼塘 用户ID"
        )
        return

    # 检查目标用户是否存在
    target_user = plugin.user_repo.get_by_id(target_user_id)
    if not target_user:
        yield event.plain_result(f"❌ 用户 {target_user_id} 不存在！")
        return

    # 获取目标用户的鱼塘信息
    if pond_fish := plugin.inventory_service.get_user_fish_pond(target_user_id):
        fishes = pond_fish["fishes"]
        # 把fishes按稀有度分组
        fished_by_rarity = {}
        for fish in fishes:
            rarity = fish.get("rarity", "未知")
            if rarity not in fished_by_rarity:
                fished_by_rarity[rarity] = []
            fished_by_rarity[rarity].append(fish)

        # 构造输出信息
        message = f"【🔍 偷看 {target_user.nickname} 的鱼塘】：\n"

        for rarity in sorted(fished_by_rarity.keys(), reverse=True):
            fish_list = fished_by_rarity[rarity]
            if fish_list:
                message += f"\n {format_rarity_display(rarity)} 稀有度 {rarity}：\n"
                for fish in fish_list:
                    fish_id = int(fish.get("fish_id", 0) or 0)
                    quality_level = fish.get('quality_level', 0)
                    # 生成带品质标识的FID
                    if quality_level == 1:
                        fcode = f"F{fish_id}H" if fish_id else "F0H"  # H代表✨高品质
                    else:
                        fcode = f"F{fish_id}" if fish_id else "F0"   # 普通品质
                    # 显示品质信息
                    quality_display = ""
                    if quality_level == 1:
                        quality_display = " ✨高品质"
                    tag_display = f" [🏆{fish['event_tag']}]" if fish.get("event_tag") else ""
                    actual_value = fish.get('actual_value', fish.get('base_value', 0))
                    is_premium = str(fish.get("sell_currency") or "coins").strip().lower() == "premium"
                    price_str = f"💎{actual_value}高级货币 / 个" if is_premium else f"{actual_value}金币 / 个"
                    message += f"  - {fish['name']}{quality_display}{tag_display} x  {fish['quantity']} （{price_str}） 编号：{fcode}\n"
        message += f"\n🐟 总鱼数：{pond_fish['stats']['total_count']} 条\n"
        message += f"💰 总金币价值：{pond_fish['stats']['total_value']} 金币\n"
        if pond_fish['stats'].get('total_premium_value', 0) > 0:
            message += f"💎 总高级货币价值：{pond_fish['stats']['total_premium_value']} 高级货币\n"
        yield event.plain_result(message)
    else:
        yield event.plain_result(f"🐟 {target_user.nickname} 的鱼塘是空的！")


async def pond_capacity(plugin: "FishingPlugin", event: AstrMessageEvent):
    """查看用户鱼塘容量"""
    user_id = plugin._get_effective_user_id(event)
    pond_capacity = plugin.inventory_service.get_user_fish_pond_capacity(user_id)
    if pond_capacity["success"]:
        message = f"🐠 你的鱼塘容量为 {pond_capacity['current_fish_count']} / {pond_capacity['fish_pond_capacity']} 条鱼。"
        yield event.plain_result(message)
    else:
        yield event.plain_result("❌ 出错啦！请稍后再试。")


async def upgrade_pond(plugin: "FishingPlugin", event: AstrMessageEvent):
    """升级鱼塘容量"""
    user_id = plugin._get_effective_user_id(event)
    result = plugin.inventory_service.upgrade_fish_pond(user_id)
    if result["success"]:
        yield event.plain_result(
            f"🐠 鱼塘升级成功！新容量为 {result['new_capacity']} 条鱼。"
        )
    else:
        yield event.plain_result(f"❌ 升级失败：{result['message']}")


async def _equipment_inventory(plugin, event, is_rod):
    name = "鱼竿" if is_rod else "饰品"
    args = event.message_str.split()
    if len(args) > 2 or (len(args) == 2 and (not args[1].isdecimal() or int(args[1]) < 1)):
        yield event.plain_result(f"❌ 页码有误，请使用 /{name} [页码]。")
        return
    page = int(args[1]) if len(args) == 2 else 1
    user_id = plugin._get_effective_user_id(event)
    result = (plugin.inventory_service.get_user_rod_inventory(user_id) if is_rod
              else plugin.inventory_service.get_user_accessory_inventory(user_id))
    key = "rods" if is_rod else "accessories"
    if not result or not result.get("success", True):
        yield event.plain_result(f"❌ 获取{name}失败，请稍后再试。")
        return
    items = result.get(key, [])
    if not items:
        yield event.plain_result(f"{'🎣' if is_rod else '💍'} 你还没有{name}，快去商店购买或抽奖获得吧！")
        return
    message = equipment_message(items, is_rod, page)
    if message is None:
        total = len(equipment_pages(items, is_rod))
        yield event.plain_result(f"❌ 页码超出范围，共 {total} 页。请使用 /{name} [页码]。")
        return
    yield event.plain_result(message)


async def rod(plugin: "FishingPlugin", event: AstrMessageEvent):
    """分页查看用户鱼竿。"""
    async for response in _equipment_inventory(plugin, event, True):
        yield response


async def bait(plugin: "FishingPlugin", event: AstrMessageEvent):
    """查看当前鱼饵、库存和在售补给，或停用日常用饵。"""
    user_id = plugin._get_effective_user_id(event)
    args = event.message_str.split()[1:]
    if args == ["停用"]:
        result = plugin.inventory_service.use_bait(user_id, None)
        yield event.plain_result(result["message"])
        return
    if args:
        yield event.plain_result("用法：/鱼饵 或 /鱼饵 停用")
        return
    user = plugin.user_repo.get_by_id(user_id)
    if not user:
        yield event.plain_result("请先使用 /注册 命令注册。")
        return

    stock = plugin.inventory_service.get_user_bait_inventory(user_id)["baits"]
    current = plugin.item_template_repo.get_bait_by_id(user.current_bait_id) if user.current_bait_id else None
    equipped = plugin.inventory_repo.get_user_equipped_rod(user_id)
    rod = plugin.item_template_repo.get_rod_by_id(equipped.rod_id) if equipped else None
    rod_rarity = rod.rarity if rod else 0
    zone = plugin.inventory_repo.get_zone_by_id(user.fishing_zone_id)
    quota = zone.rare_fish_quota_per_cycle if zone.rare_fish_quota_per_cycle is not None else zone.daily_rare_fish_quota
    caught = zone.rare_fish_caught_this_cycle if zone.rare_fish_caught_this_cycle is not None else zone.rare_fish_caught_today
    lines = ["【🪱 鱼饵】", f"已选择：{current.name if current else '无'}"]
    if current:
        if current.manual_only:
            lines.append(f"这款饵仅限手钓：/钓鱼 B{current.bait_id}")
        if not any(b["bait_id"] == current.bait_id for b in stock):
            lines.append("常用饵库存为 0，补货后自动恢复；已启动的限时效果持续到期。")
        if current.required_rod_rarity > rod_rarity:
            lines.append(f"当前鱼竿不足 {current.required_rod_rarity} 星，常用饵暂不生效。")
        if current.requires_rare_quota and caught >= quota:
            lines.append("本区稀有配额已用完，活虾留待下个周期。")
    if user.current_bait_id is None:
        lines.append("自动用饵已关闭，先用 /使用 B编号 开启。")
    else:
        lines.append("顺序：已生效的限时饵 → 首选消耗饵 → 其他可用消耗饵（低星、低编号优先） → 拟饵。")
        lines.append("手钓点名的稀有饵保留，无饵可用时继续钓鱼。")
        lines.append("拟饵兜底优先用大师拟饵（需 3 星鱼竿），其次用亮片拟饵。")
    summary = plugin.user_repo.get_auto_bait_summary(user_id, get_today().isoformat())
    if summary["casts"]:
        lines.append(f"今日挂机 {summary['casts']} 竿 · 带饵 {summary['bait_casts']} 竿 · 耗饵 {summary['used']} 枚")
    for item in stock:
        mode = "可重复使用" if not item["is_consumable"] else "一次性"
        if item["is_consumable"] and item["duration_minutes"]:
            mode = f"持续 {item['duration_minutes']} 分钟"
        if item["manual_only"]:
            mode += " · 仅手钓点名"
        requirement = f" · 需 {item['required_rod_rarity']} 星竿" if item["required_rod_rarity"] else ""
        lines.append(f"B{item['bait_id']} {item['name']} ×{item['quantity']} · {mode}{requirement}")
        if item["effect_description"]:
            lines.append(f"  {item['effect_description']}")
    lines.extend(("", "常用 /使用 B编号 · 单竿 /钓鱼 B编号 · 停用 /鱼饵 停用"))

    shops = plugin.shop_service.get_shops().get("shops", [])
    shop = next((shop for shop in shops if shop["name"] == BAIT_SHOP_NAME), None)
    if shop:
        shop_id = shop["shop_id"]
        for product in plugin.shop_service.get_shop_details(shop_id).get("items", []):
            item, costs, rewards = product["item"], product["costs"], product["rewards"]
            if (item["category"] == BAIT_SUPPLY_CATEGORY and len(costs) == len(rewards) == 1
                    and costs[0]["cost_type"] == "coins" and rewards[0]["reward_type"] == "bait"):
                lines.append(f"{item['name']} ×{rewards[0]['reward_quantity']} · {costs[0]['cost_amount']:,} 金币"
                             f" · /商店购买 {shop_id} {item['item_id']}")
    yield event.plain_result("\n".join(lines))


async def items(plugin: "FishingPlugin", event: AstrMessageEvent):
    """查看用户道具信息（文本版）"""
    user_id = plugin._get_effective_user_id(event)
    item_info = plugin.inventory_service.get_user_item_inventory(user_id)
    if item_info and item_info.get("items"):
        message = "【📦 道具】：\n"
        for it in item_info["items"]:
            item_id = int(it.get("item_id", 0) or 0)
            dcode = f"D{item_id}" if item_id else "D0"
            consumable_text = "消耗品" if it.get("is_consumable") else "非消耗"
            message += f" - {it['name']} x {it['quantity']} (稀有度: {format_rarity_display(it['rarity'])}，{consumable_text}) 编号：{dcode}\n"
            if it.get("effect_description"):
                message += f"   - 效果: {it['effect_description']}\n"
            message += "\n"
        yield event.plain_result(message)
    else:
        yield event.plain_result("📦 你还没有道具。")


async def use_item(plugin: "FishingPlugin", event: AstrMessageEvent):
    """使用一个或多个道具"""
    user_id = plugin._get_effective_user_id(event)
    args = event.message_str.split(" ")
    if len(args) < 2:
        yield event.plain_result("❌ 请指定要使用的道具 ID，例如：/使用道具 1\n💡 支持中文数字，如：/使用道具 1 五")
        return

    item_id_str = args[1]
    if not item_id_str.isdigit():
        yield event.plain_result("❌ 道具 ID 必须是数字。")
        return

    item_id = int(item_id_str)

    quantity = 1
    if len(args) > 2:
        try:
            quantity = parse_amount(args[2])
            if quantity <= 0:
                yield event.plain_result("❌ 数量必须是正整数。")
                return
        except Exception as e:
            yield event.plain_result(f"❌ 无法解析数量：{str(e)}。示例：1 或 五 或 一千")
            return

    result = plugin.inventory_service.use_item(user_id, item_id, quantity)

    if result and result.get("success"):
        yield event.plain_result(f"✅ {result['message']}")
    else:
        error_message = result.get("message", "未知错误") if result else "未知错误"
        yield event.plain_result(f"❌ 使用道具失败：{error_message}")


async def open_all_money_bags(plugin: "FishingPlugin", event: AstrMessageEvent):
    """开启全部钱袋：/开启全部钱袋"""
    user_id = plugin._get_effective_user_id(event)

    result = plugin.inventory_service.open_all_money_bags(user_id)

    if result and result.get("success"):
        yield event.plain_result(f"✅ {result['message']}")
    else:
        error_message = result.get("message", "未知错误") if result else "未知错误"
        yield event.plain_result(f"❌ 开启钱袋失败：{error_message}")


async def accessories(plugin: "FishingPlugin", event: AstrMessageEvent):
    """分页查看用户饰品。"""
    async for response in _equipment_inventory(plugin, event, False):
        yield response


async def refine_help(plugin: "FishingPlugin", event: AstrMessageEvent):
    """精炼系统帮助（当前版本）"""
    help_message = """🔨 精炼指南

═══════════════════════════════════
📖 核心规则
═══════════════════════════════════

• 可精炼鱼竿和饰品，需要同款装备作为材料
• 等级范围：1级 → 10级（目前的满级）
• 消耗条件：同款装备 + 金币
• 每次只升1级：精N → 精N+1
• 材料选择：优先使用"未装备、精炼等级最低"的同款装备；永不使用正在装备的作为材料

成功：
• 目标等级+1，消耗1件材料与对应金币

失败（三种）：
• 普通失败：装备本体不变，但会消耗1件材料与对应金币
• 降级失败：装备等级-1，消耗1件材料与对应金币（10%概率）
• 毁坏失败（高等级概率触发）：消耗1件材料与对应金币，并摧毁本体装备

═══════════════════════════════════
✨ 稀有度与费用/成功率
═══════════════════════════════════

🎲 成功率（关键档位）：
• 1-4星：前期成功率高，后期逐步下降（更易满精）
• 5星：6→10级约为 50%、40%、35%、30%、25%
• 6星：6→10级约为 45%、35%、30%、25%、20%
• 7星及以上：挑战性高，6→10级约为 60%、50%、40%、30%、20%

提示：成功率按"目标新等级"计算（例如精2→精3，用精3的成功率）。

═══════════════════════════════════
⚡ 属性成长与加成
═══════════════════════════════════

• 1-3星：≈+15%/级
• 4星：≈+12%/级
• 5星：≈+8%/级
• 6星：≈+5%/级
• 7星+：≈+3%/级

═══════════════════════════════════
💰 精炼收益（系统回收价）
═══════════════════════════════════

• 售价 = 基础价(按稀有度) × 精炼等级乘数
• 基础价（示例）：1★=100，2★=500，3★=2000，4★=5000，5★=10000
• 精炼乘数（示例）：1→10级：1.0, 1.6, 3.0, 6.0, 12.0, 25.0, 55.0, 125.0, 280.0, 660.0
• 装备回收价随精炼等级提高
• 出售所有会逐件按该规则计价，跳过正在装备的物品
• 玩家市场价格由卖家自定，不受该公式限制

═══════════════════════════════════
🏆 耐久度（仅鱼竿）
═══════════════════════════════════

• 每次钓鱼：鱼竿耐久 -1，降至0自动卸下
• 精炼成功：耐久恢复至当前最大值
• 每升1级：最大耐久度 ×1.5（累计）
• 神器奖励：5星及以上鱼竿精炼到10级 → 获得"无限耐久"（∞）
• 饰品无耐久度，不受上述规则影响

═══════════════════════════════════
📉 失败类型与概率
═══════════════════════════════════

🎲 降级概率（固定）：
• 所有等级：10%概率降级

💥 毁坏概率（5级及以上）：
• 1-2星：30%概率毁坏
• 3-4星：35%概率毁坏
• 5-6星：40%概率毁坏
• 7星+：50%概率毁坏

💔 普通失败：剩余概率（装备保持不变）

═══════════════════════════════════
📝 命令用法
═══════════════════════════════════

• /精炼鱼竿 [鱼竿编号]
• /精炼饰品 [饰品编号]
• 需要至少两件同款装备（一件精炼，一件作材料）
• 查看装备编号：/背包、/鱼竿、/饰品

"""

    yield event.plain_result(help_message)


async def use_equipment(plugin: "FishingPlugin", event: AstrMessageEvent, equipment_type: str = None):
    """统一使用命令 - 根据短码前缀自动判断类型"""
    user_id = plugin._get_effective_user_id(event)
    args = event.message_str.split(" ")
    if len(args) < 2:
        yield event.plain_result(
            "❌ 请指定要使用的物品编号，例如：/使用 R1A2B（鱼竿）、/使用 A3C4D（饰品）、/使用 D1（道具）、/使用 B2（鱼饵）\n💡 道具支持数量：/使用 D1 10（使用10个道具）"
        )
        return

    token = args[1].strip().upper()

    # 检查是否为数字ID（旧格式）
    if token.isdigit():
        yield event.plain_result(
            "❌ 请填写背包中显示的物品编号。\n\n📝 编号说明：\n• R开头：鱼竿（如 R2N9C）\n• A开头：饰品（如 A7K3Q）\n• D开头：道具（如 D1）\n• B开头：鱼饵（如 B2）\n\n💡 提示：使用 /背包 查看你的物品编号"
        )
        return

    # 根据前缀自动判断物品类型
    if token.startswith("R"):
        target_type = "rod"
        type_name = "鱼竿"
    elif token.startswith("A"):
        target_type = "accessory"
        type_name = "饰品"
    elif token.startswith("D"):
        target_type = "item"
        type_name = "道具"
    elif token.startswith("B"):
        target_type = "bait"
        type_name = "鱼饵"
    else:
        # 如果没有前缀，使用传入的类型参数
        if equipment_type:
            target_type = equipment_type
            type_name = "鱼竿" if equipment_type == "rod" else "饰品"
        else:
            yield event.plain_result(
                "❌ 请使用正确的物品编号：R开头为鱼竿，A开头为饰品，D开头为道具，B开头为鱼饵"
            )
            return

    # 处理不同类型的物品
    if target_type in ["rod", "accessory"]:
        # 装备类物品
        equipment_info = (
            plugin.inventory_service.get_user_rod_inventory(user_id)
            if target_type == "rod"
            else plugin.inventory_service.get_user_accessory_inventory(user_id)
        )

        if not equipment_info or not equipment_info.get(
            "rods" if target_type == "rod" else "accessories"
        ):
            yield event.plain_result(f"❌ 你还没有{type_name}，请先购买或抽奖获得。")
            return

        # 解析实例ID
        if target_type == "rod":
            instance_id = plugin.inventory_service.resolve_rod_instance_id(user_id, token)
        else:
            instance_id = plugin.inventory_service.resolve_accessory_instance_id(
                user_id, token
            )

        if instance_id is None:
            yield event.plain_result(f"❌ {type_name}编号没填对，请查看背包中的编号。")
            return

        # 装备物品
        if result := plugin.inventory_service.equip_item(
            user_id, int(instance_id), target_type
        ):
            if result["success"]:
                yield event.plain_result(result["message"])
            else:
                yield event.plain_result(f"❌ 使用{type_name}失败：{result['message']}")
        else:
            yield event.plain_result("❌ 出错啦！请稍后再试。")

    elif target_type == "item":
        # 道具类物品（简单数字ID）
        try:
            item_id = int(token[1:])
        except Exception:
            yield event.plain_result("❌ 道具编号没填对，请核对后再试。")
            return

        # 处理数量参数
        quantity = 1
        if len(args) > 2 and args[2].isdigit():
            quantity = int(args[2])
            if quantity <= 0:
                yield event.plain_result("❌ 数量必须是正整数。")
                return

        # 使用道具
        if result := plugin.inventory_service.use_item(user_id, int(item_id), quantity):
            if result["success"]:
                yield event.plain_result(result["message"])
            else:
                yield event.plain_result(f"❌ 使用道具失败：{result['message']}")
        else:
            yield event.plain_result("❌ 出错啦！请稍后再试。")

    elif target_type == "bait":
        # 鱼饵类物品（简单数字ID）
        try:
            bait_id = int(token[1:])
        except Exception:
            yield event.plain_result("❌ 鱼饵编号没填对，请核对后再试。")
            return

        # 使用鱼饵
        if result := plugin.inventory_service.use_bait(user_id, int(bait_id)):
            if result["success"]:
                yield event.plain_result(result["message"])
            else:
                yield event.plain_result(f"❌ 使用鱼饵失败：{result['message']}")
        else:
            yield event.plain_result("❌ 出错啦！请稍后再试。")


async def use_bait(plugin: "FishingPlugin", event: AstrMessageEvent):
    """使用鱼饵"""
    user_id = plugin._get_effective_user_id(event)
    bait_info = plugin.inventory_service.get_user_bait_inventory(user_id)
    if not bait_info or not bait_info["baits"]:
        yield event.plain_result("❌ 你还没有鱼饵，请先购买或抽奖获得。")
        return
    args = event.message_str.split(" ")
    if len(args) < 2:
        yield event.plain_result("❌ 请指定要使用的鱼饵 ID，例如：/使用鱼饵 13")
        return
    bait_instance_id = args[1]
    if not bait_instance_id.isdigit():
        yield event.plain_result("❌ 鱼饵 ID 必须是数字，请检查后重试。")
        return
    if result := plugin.inventory_service.use_bait(user_id, int(bait_instance_id)):
        if result["success"]:
            yield event.plain_result(result["message"])
        else:
            yield event.plain_result(f"❌ 使用鱼饵失败：{result['message']}")
    else:
        yield event.plain_result("❌ 出错啦！请稍后再试。")


async def refine_equipment(plugin: "FishingPlugin", event: AstrMessageEvent, equipment_type: str = None):
    """统一精炼装备命令 - 根据短码前缀自动判断类型"""
    user_id = plugin._get_effective_user_id(event)
    args = event.message_str.split(" ")
    if len(args) < 2:
        # 如果没有参数，返回精炼帮助
        async for r in refine_help(plugin, event):
            yield r
        return

    token = args[1].strip().upper()

    # 检查是否为数字ID（旧格式）
    if token.isdigit():
        yield event.plain_result(
            "❌ 请填写背包中显示的物品编号。\n\n📝 编号说明：\n• R开头：鱼竿（如 R2N9C）\n• A开头：饰品（如 A7K3Q）\n\n💡 提示：使用 /背包 查看你的物品编号"
        )
        return

    # 根据前缀自动判断装备类型
    if token.startswith("R"):
        target_type = "rod"
        type_name = "鱼竿"
    elif token.startswith("A"):
        target_type = "accessory"
        type_name = "饰品"
    else:
        # 如果没有前缀，使用传入的类型参数
        if equipment_type:
            target_type = equipment_type
            type_name = "鱼竿" if equipment_type == "rod" else "饰品"
        else:
            yield event.plain_result("❌ 请使用正确的装备编号：R开头为鱼竿，A开头为饰品")
            return

    # 解析实例ID
    if target_type == "rod":
        instance_id = plugin.inventory_service.resolve_rod_instance_id(user_id, token)
    else:
        instance_id = plugin.inventory_service.resolve_accessory_instance_id(
            user_id, token
        )

    if instance_id is None:
        yield event.plain_result(f"❌ {type_name}编号没填对，请查看背包中的编号。")
        return

    # 精炼物品
    if result := plugin.inventory_service.refine(user_id, int(instance_id), target_type):
        if result["success"]:
            yield event.plain_result(result["message"])
        else:
            yield event.plain_result(f"❌ 精炼失败：{result['message']}")
    else:
        yield event.plain_result("❌ 出错啦！请稍后再试。")


async def sell_equipment(plugin: "FishingPlugin", event: AstrMessageEvent, equipment_type: str = None):
    """统一出售物品命令 - 根据短码前缀自动判断类型"""
    user_id = plugin._get_effective_user_id(event)
    args = event.message_str.split(" ")
    if len(args) < 2:
        yield event.plain_result(
            "❌ 请指定要出售的物品编号，例如：/出售 R1A2B（鱼竿）、/出售 A3C4D（饰品）、/出售 D1（道具）\n💡 道具支持数量：/出售 D1 10（出售10个道具）或 /出售 D1 一千（支持中文数字）"
        )
        return

    token = args[1].strip().upper()

    # 检查是否为数字ID（旧格式）
    if token.isdigit():
        yield event.plain_result(
            "❌ 请填写背包中显示的物品编号。\n\n📝 编号说明：\n• R开头：鱼竿（如 R2N9C）\n• A开头：饰品（如 A7K3Q）\n• D开头：道具（如 D1）\n\n💡 提示：使用 /背包 查看你的物品编号"
        )
        return

    # 根据前缀自动判断物品类型
    if token.startswith("R"):
        target_type = "rod"
        type_name = "鱼竿"
    elif token.startswith("A"):
        target_type = "accessory"
        type_name = "饰品"
    elif token.startswith("D"):
        target_type = "item"
        type_name = "道具"
    else:
        # 如果没有前缀，使用传入的类型参数
        if equipment_type:
            target_type = equipment_type
            type_name = "鱼竿" if equipment_type == "rod" else "饰品"
        else:
            yield event.plain_result(
                "❌ 请使用正确的物品编号：R开头为鱼竿，A开头为饰品，D开头为道具"
            )
            return

    # 处理道具的特殊情况（需要解析数量参数）
    if target_type == "item":
        # 解析道具ID
        try:
            item_id = int(token[1:])
        except ValueError:
            yield event.plain_result("❌ 道具编号没填对，请核对后再试。")
            return

        # 解析数量参数
        quantity = 1
        if len(args) >= 3:
            try:
                quantity = parse_amount(args[2])
                if quantity <= 0:
                    yield event.plain_result("❌ 数量必须是正整数")
                    return
            except Exception as e:
                yield event.plain_result(f"❌ 无法解析数量：{str(e)}。示例：1 或 五 或 一千")
                return

        # 出售道具
        if result := plugin.inventory_service.sell_item(user_id, item_id, quantity):
            if result["success"]:
                yield event.plain_result(result["message"])
            else:
                yield event.plain_result(f"❌ 出售失败：{result['message']}")
        else:
            yield event.plain_result("❌ 出错啦！请稍后再试。")
        return

    # 处理装备（鱼竿和饰品）
    # 解析实例ID
    if target_type == "rod":
        instance_id = plugin.inventory_service.resolve_rod_instance_id(user_id, token)
    else:
        instance_id = plugin.inventory_service.resolve_accessory_instance_id(
            user_id, token
        )

    if instance_id is None:
        yield event.plain_result(f"❌ {type_name}编号没填对，请查看背包中的编号。")
        return

    # 出售物品
    if result := plugin.inventory_service.sell_equipment(
        user_id, int(instance_id), target_type
    ):
        if result["success"]:
            yield event.plain_result(result["message"])
        else:
            yield event.plain_result(f"❌ 出售失败：{result['message']}")
    else:
        yield event.plain_result("❌ 出错啦！请稍后再试。")


async def lock_equipment(plugin: "FishingPlugin", event: AstrMessageEvent, equipment_type: str = None):
    """统一锁定装备命令 - 根据短码前缀自动判断类型"""
    user_id = plugin._get_effective_user_id(event)
    args = event.message_str.split(" ")
    if len(args) < 2:
        yield event.plain_result(
            "❌ 请指定要锁定的装备编号，例如：/锁定 R1A2B 或 /锁定 A3C4D"
        )
        return

    token = args[1].strip().upper()

    # 检查是否为数字ID（旧格式）
    if token.isdigit():
        yield event.plain_result(
            "❌ 请填写背包中显示的物品编号。\n\n📝 编号说明：\n• R开头：鱼竿（如 R2N9C）\n• A开头：饰品（如 A7K3Q）\n\n💡 提示：使用 /背包 查看你的物品编号"
        )
        return

    # 根据前缀自动判断装备类型
    if token.startswith("R"):
        target_type = "rod"
        type_name = "鱼竿"
    elif token.startswith("A"):
        target_type = "accessory"
        type_name = "饰品"
    else:
        # 如果没有前缀，使用传入的类型参数
        if equipment_type:
            target_type = equipment_type
            type_name = "鱼竿" if equipment_type == "rod" else "饰品"
        else:
            yield event.plain_result("❌ 请使用正确的装备编号：R开头为鱼竿，A开头为饰品")
            return

    # 解析实例ID
    if target_type == "rod":
        instance_id = plugin.inventory_service.resolve_rod_instance_id(user_id, token)
    else:
        instance_id = plugin.inventory_service.resolve_accessory_instance_id(
            user_id, token
        )

    if instance_id is None:
        yield event.plain_result(f"❌ {type_name}编号没填对，请查看背包中的编号。")
        return

    # 锁定物品
    if target_type == "rod":
        result = plugin.inventory_service.lock_rod(user_id, int(instance_id))
    else:
        result = plugin.inventory_service.lock_accessory(user_id, int(instance_id))

    if result["success"]:
        yield event.plain_result(result["message"])
    else:
        yield event.plain_result(f"❌ 锁定失败：{result['message']}")


async def unlock_equipment(plugin: "FishingPlugin", event: AstrMessageEvent, equipment_type: str = None):
    """统一解锁装备命令 - 根据短码前缀自动判断类型"""
    user_id = plugin._get_effective_user_id(event)
    args = event.message_str.split(" ")
    if len(args) < 2:
        yield event.plain_result(
            "❌ 请指定要解锁的装备编号，例如：/解锁 R1A2B 或 /解锁 A3C4D"
        )
        return

    token = args[1].strip().upper()

    # 检查是否为数字ID（旧格式）
    if token.isdigit():
        yield event.plain_result(
            "❌ 请填写背包中显示的物品编号。\n\n📝 编号说明：\n• R开头：鱼竿（如 R2N9C）\n• A开头：饰品（如 A7K3Q）\n\n💡 提示：使用 /背包 查看你的物品编号"
        )
        return

    # 根据前缀自动判断装备类型
    if token.startswith("R"):
        target_type = "rod"
        type_name = "鱼竿"
    elif token.startswith("A"):
        target_type = "accessory"
        type_name = "饰品"
    else:
        # 如果没有前缀，使用传入的类型参数
        if equipment_type:
            target_type = equipment_type
            type_name = "鱼竿" if equipment_type == "rod" else "饰品"
        else:
            yield event.plain_result("❌ 请使用正确的装备编号：R开头为鱼竿，A开头为饰品")
            return

    # 解析实例ID
    if target_type == "rod":
        instance_id = plugin.inventory_service.resolve_rod_instance_id(user_id, token)
    else:
        instance_id = plugin.inventory_service.resolve_accessory_instance_id(
            user_id, token
        )

    if instance_id is None:
        yield event.plain_result(f"❌ {type_name}编号没填对，请查看背包中的编号。")
        return

    # 解锁物品
    if target_type == "rod":
        result = plugin.inventory_service.unlock_rod(user_id, int(instance_id))
    else:
        result = plugin.inventory_service.unlock_accessory(user_id, int(instance_id))

    if result["success"]:
        yield event.plain_result(result["message"])
    else:
        yield event.plain_result(f"❌ 解锁失败：{result['message']}")


async def coins(plugin: "FishingPlugin", event: AstrMessageEvent):
    """查看用户金币信息"""
    user_id = plugin._get_effective_user_id(event)
    if user := plugin.user_repo.get_by_id(user_id):
        msg = f"💰 你的金币余额：{user.coins:,} 金币"
        
        # 检查是否有欠款
        total_debt = plugin.loan_service.get_total_debt(user_id)
        if total_debt > 0:
            msg += f"\n💳 总欠款：{total_debt:,} 金币"
            net_worth = user.coins - total_debt
            msg += f"\n📊 净资产：{net_worth:,} 金币"
        
        yield event.plain_result(msg)
    else:
        yield event.plain_result("❌ 你还没有注册，请先使用 /注册 命令注册。")


async def premium(plugin: "FishingPlugin", event: AstrMessageEvent):
    """查看用户高级货币信息"""
    user_id = plugin._get_effective_user_id(event)
    if user := plugin.user_repo.get_by_id(user_id):
        yield event.plain_result(f"💎 你的高级货币余额：{user.premium_currency}")
    else:
        yield event.plain_result("❌ 你还没有注册，请先使用 /注册 命令注册。")

async def repair_rod(plugin: "FishingPlugin", event: AstrMessageEvent):
    """修复鱼竿耐久度"""
    user_id = plugin._get_effective_user_id(event)
    args = event.message_str.split(" ")

    # 检查参数
    if len(args) < 2:
        # 显示帮助信息
        help_message = """🔧 鱼竿修复系统

══════════════════════════════════
📖 修复规则
══════════════════════════════════

• 修复费用：每恢复1点耐久度需要 1.5 金币
• 修复目标：将鱼竿耐久度恢复到当前最大值
• 精炼影响：精炼等级越高，最大耐久度越高

══════════════════════════════════
📝 命令用法
══════════════════════════════════

• /修复 [鱼竿编号]
• 示例：/修复 R1A2B

💡 提示：
• 使用 /鱼竿 查看你的鱼竿列表和编号
• 精炼成功会自动恢复耐久度
• 5星及以上鱼竿精炼到10级可获得无限耐久
"""
        yield event.plain_result(help_message)
        return

    token = args[1].strip().upper()

    # 检查是否为数字ID（旧格式）
    if token.isdigit():
        yield event.plain_result(
            "❌ 请填写鱼竿列表中显示的编号。\n\n📝 编号说明：\n• R开头：鱼竿（如 R2N9C）\n\n💡 提示：使用 /鱼竿 查看你的鱼竿编号"
        )
        return

    # 检查是否为鱼竿
    if not token.startswith("R"):
        yield event.plain_result("❌ 只能修复鱼竿，请使用R开头的鱼竿编号")
        return

    # 解析鱼竿实例ID
    instance_id = plugin.inventory_service.resolve_rod_instance_id(user_id, token)

    if instance_id is None:
        yield event.plain_result("❌ 鱼竿编号没填对，请核对后再试。")
        return

    # 修复鱼竿
    result = plugin.inventory_service.repair_rod(user_id, int(instance_id))

    if result["success"]:
        yield event.plain_result(result["message"])
    else:
        yield event.plain_result(f"❌ 修复失败：{result['message']}")
