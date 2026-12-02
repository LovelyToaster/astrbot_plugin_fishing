import asyncio
import os
import time
import json
from astrbot.api.event import filter, AstrMessageEvent
from astrbot.core.message.components import At
from astrbot.api import logger
from ..draw.rank import draw_fishing_ranking
from ..draw.utils import get_user_avatar, run_in_thread
from ..utils import parse_target_user_id

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..main import FishingPlugin


async def ranking(plugin: "FishingPlugin", event: AstrMessageEvent):
    """
    查看排行榜。
    支持按不同标准排序，例如：/排行榜 数量 或 /排行榜 重量 或 /排行榜 历史
    默认按金币排名。
    """
    args = event.message_str.split()
    ranking_type = "coins"

    if len(args) > 1:
        sort_key = args[1]
        if sort_key in ["数量", "钓获", "fish"]:
            ranking_type = "fish_count"
        elif sort_key in ["重量", "weight"]:
            ranking_type = "total_weight_caught"
        elif sort_key in ["历史", "最高", "max", "history", "历史最高"]:
            ranking_type = "max_coins"

    # 1. 从服务层获取基础排行榜数据（现在已包含 user_id 和 current_title_id）
    user_data = plugin.user_service.get_leaderboard_data(sort_by=ranking_type).get(
        "leaderboard", []
    )

    if not user_data:
        yield event.plain_result("❌ 当前没有排行榜数据。")
        return

    # 2. 遍历列表，为每个用户查询并填充装备和称号的【名称】
    for user_dict in user_data:
        user_id = user_dict.get("user_id")

        # 如果（因为某些意外）没有 user_id，则跳过查询，使用默认值
        if not user_id:
            user_dict["title"] = "无称号"
            user_dict["fishing_rod"] = "无鱼竿"
            user_dict["accessory"] = "无饰品"
            user_dict["total_weight_caught"] = user_dict.get("total_weight_caught", 0)
            continue

        # 获取鱼竿名称
        rod_name = "无鱼竿"
        rod_instance = plugin.inventory_repo.get_user_equipped_rod(user_id)
        if rod_instance:
            rod_template = plugin.item_template_repo.get_rod_by_id(rod_instance.rod_id)
            if rod_template:
                rod_name = rod_template.name
        user_dict["fishing_rod"] = rod_name

        # 获取饰品名称
        accessory_name = "无饰品"
        accessory_instance = plugin.inventory_repo.get_user_equipped_accessory(user_id)
        if accessory_instance:
            accessory_template = plugin.item_template_repo.get_accessory_by_id(
                accessory_instance.accessory_id
            )
            if accessory_template:
                accessory_name = accessory_template.name
        user_dict["accessory"] = accessory_name

        # 获取称号名称
        title_name = "无称号"
        if current_title_id := user_dict.get("current_title_id"):
            title_info = plugin.item_template_repo.get_title_by_id(current_title_id)
            if title_info:
                title_name = title_info.name
        user_dict["title"] = title_name

        # 确保重量字段存在，以防万一
        user_dict["total_weight_caught"] = user_dict.get("total_weight_caught", 0)

    # 3. 绘制并发送图片
    user_id_for_filename = plugin._get_effective_user_id(event)
    unique_id = getattr(
        event, "message_id", f"{user_id_for_filename}_{int(time.time())}"
    )
    # 安全化文件名，移除特殊字符
    from ..utils import sanitize_filename
    safe_unique_id = sanitize_filename(str(unique_id))
    output_path = os.path.join(plugin.tmp_dir, f"fishing_ranking_{safe_unique_id}.png")

    avatars = None
    if ranking_type == "max_coins":
        avatar_config = plugin.game_config.get("avatar_config")
        user_ids = list(dict.fromkeys(str(row["user_id"]) for row in user_data[:10] if row.get("user_id")))
        images = await asyncio.gather(*(get_user_avatar(uid, plugin.data_dir, 46, avatar_config) for uid in user_ids))
        avatars = dict(zip(user_ids, images))
    await run_in_thread(draw_fishing_ranking, user_data, output_path=output_path,
                        ranking_type=ranking_type, avatars=avatars)
    yield event.image_result(output_path)


async def steal_fish(plugin: "FishingPlugin", event: AstrMessageEvent):
    """偷鱼功能"""
    user_id = plugin._get_effective_user_id(event)
    message_obj = event.message_obj
    target_id = None
    if hasattr(message_obj, "message"):
        for comp in message_obj.message:
            if isinstance(comp, At):
                if comp.qq != message_obj.self_id:
                    target_id = str(comp.qq)
                    break

    if target_id is None:
        parts = event.message_str.strip().split()
        if len(parts) >= 2:
            target_id = parts[1].strip()

    if not target_id:
        yield event.plain_result(
            "❌ 请指定偷鱼的用户！\n用法：/偷鱼 @用户 或 /偷鱼 用户ID"
        )
        return
    if str(target_id) == str(user_id):
        yield event.plain_result("不能偷自己的鱼哦！")
        return

    result = plugin.game_mechanics_service.steal_fish(user_id, target_id)
    if result:
        try:
            plugin.notification_service.notify_social_result(
                action_type="steal",
                recipient_id=target_id,
                sender_id=user_id,
                sender_nickname=result.get("thief_nickname", user_id),
                result=result,
            )
        except Exception as e:
            logger.error(f"写入偷鱼通知失败: {e}")
        yield event.plain_result(result["message"])
    else:
        yield event.plain_result("❌ 出错啦！请稍后再试。")


async def electric_fish(plugin: "FishingPlugin", event: AstrMessageEvent):
    """电鱼功能"""
    # 检查电鱼功能是否启用
    electric_fish_config = plugin.game_config.get("electric_fish", {})
    if not electric_fish_config.get("enabled", True):
        yield event.plain_result("❌ 电鱼功能已被管理员禁用！")
        return
    
    user_id = plugin._get_effective_user_id(event)
    message_obj = event.message_obj
    target_id = None
    if hasattr(message_obj, "message"):
        for comp in message_obj.message:
            if isinstance(comp, At):
                # 排除机器人本身的id
                if comp.qq != message_obj.self_id:
                    target_id = str(comp.qq)
                    break

    if target_id is None:
        parts = event.message_str.strip().split()
        if len(parts) >= 2:
            target_id = parts[1].strip()

    if not target_id:
        yield event.plain_result("❌ 请指定电鱼的用户！\n用法：/电鱼 @用户 或 /电鱼 用户ID")
        return
    if str(target_id) == str(user_id):
        yield event.plain_result("不能电自己的鱼哦！")
        return

    result = plugin.game_mechanics_service.electric_fish(user_id, target_id)
    if result:
        try:
            plugin.notification_service.notify_social_result(
                action_type="electric_fish",
                recipient_id=target_id,
                sender_id=user_id,
                sender_nickname=result.get("thief_nickname", user_id),
                result=result,
            )
        except Exception as e:
            logger.error(f"写入电鱼通知失败: {e}")
        yield event.plain_result(result["message"])
    else:
        yield event.plain_result("❌ 出错啦！请稍后再试。")


async def dispel_protection(plugin: "FishingPlugin", event: AstrMessageEvent):
    """使用驱灵香驱散目标的海灵守护"""
    user_id = plugin._get_effective_user_id(event)
    args = event.message_str.split()
    target_id, error_msg = parse_target_user_id(event, args, 1)

    if error_msg:
        yield event.plain_result(error_msg)
        return
    if not target_id:
        yield event.plain_result("请在消息中@要驱散守护的用户")
        return
    if str(target_id) == str(user_id):
        yield event.plain_result("不能对自己使用驱灵香哦！")
        return

    # 查找驱灵香道具
    all_items = plugin.item_template_repo.get_all_items()
    dispel_item = None
    for item in all_items:
        if item.effect_type == "STEAL_PROTECTION_REMOVAL":
            dispel_item = item
            break
    
    if not dispel_item:
        yield event.plain_result("❌ 暂时无法使用驱灵香，请联系管理员检查道具设置。")
        return
    
    # 检查用户是否持有驱灵香
    item_inventory = plugin.inventory_repo.get_user_item_inventory(user_id)
    if item_inventory.get(dispel_item.item_id, 0) < 1:
        yield event.plain_result(f"❌ 你没有【{dispel_item.name}】道具！")
        return
    
    # 尝试驱散
    result = plugin.game_mechanics_service.dispel_steal_protection(target_id)
    
    if result.get("success"):
        # 成功驱散，消耗道具
        plugin.inventory_repo.decrease_item_quantity(user_id, dispel_item.item_id, 1)
        try:
            actor = plugin.user_repo.get_by_id(user_id)
            plugin.notification_service.notify_defense_result(
                recipient_id=target_id,
                sender_id=user_id,
                sender_nickname=(actor.nickname if actor else user_id),
                result=result,
            )
        except Exception as e:
            logger.error(f"写入驱灵香通知失败: {e}")
        yield event.plain_result(f"✅ 使用了【{dispel_item.name}】！{result['message']}")
    else:
        yield event.plain_result(result["message"])


async def view_titles(plugin: "FishingPlugin", event: AstrMessageEvent):
    """查看用户称号"""
    user_id = plugin._get_effective_user_id(event)
    titles = plugin.user_service.get_user_titles(user_id).get("titles", [])
    if titles:
        message = "【🏅 你的称号】\n"
        for title in titles:
            status = " (当前装备)" if title["is_current"] else ""
            message += f"- {title['name']} (编号：{title['title_id']}){status}\n- 描述: {title['description']}\n\n"
        yield event.plain_result(message)
    else:
        yield event.plain_result("❌ 你还没有任何称号，快去完成成就或参与活动获取吧！")


async def use_title(plugin: "FishingPlugin", event: AstrMessageEvent):
    """使用称号"""
    user_id = plugin._get_effective_user_id(event)
    args = event.message_str.split(" ")
    if len(args) < 2:
        yield event.plain_result("❌ 请指定要使用的称号 ID，例如：/使用称号 1")
        return
    title_id_str = args[1]
    if not title_id_str.isdigit():
        yield event.plain_result("❌ 称号 ID 必须是数字，请检查后重试。")
        return
    result = plugin.user_service.use_title(user_id, int(title_id_str))
    yield event.plain_result(result["message"])


async def view_achievements(plugin: "FishingPlugin", event: AstrMessageEvent):
    """查看用户成就"""
    from uuid import uuid4
    from ..draw.achievement import (
        achievement_sort_key, draw_achievement_overview, draw_achievement_page, draw_achievement_detail,
        format_achievement_number, format_achievement_description,
    )
    from ..utils import safe_datetime_handler

    async def render_or_text(draw_fn, fallback, *args):
        path = os.path.join(plugin.tmp_dir, "achievement_{}.png".format(uuid4().hex))
        try:
            await run_in_thread(draw_fn, *args, output_path=path)
            return event.image_result(path)
        except Exception as exc:
            logger.warning(f"成就图片生成失败，改为文字展示: {exc}")
            return event.plain_result(fallback)

    user_id = plugin._get_effective_user_id(event)
    result = plugin.achievement_service.get_user_achievements(user_id)
    if not result.get("success"):
        yield event.plain_result(result.get("message", "无法查看成就"))
        return
    achievements = result["achievements"]
    parts = event.message_str.strip().split()[1:]
    categories = ("钓鱼", "收藏", "装备", "深海", "日常", "经济", "趣味", "节日")
    if not parts:
        done = sum(bool(item["completed_at"]) for item in achievements)
        lines = [f"【🏆 成就】已完成 {done}/{len(achievements)}"]
        for category in categories:
            items = [item for item in achievements if item["category"] == category]
            lines.append(f"{category}：{sum(bool(item['completed_at']) for item in items)}/{len(items)}")
        pending = [item for item in achievements if not item["completed_at"] and not item.get("hidden")
                   and item["progress"] is not None
                   and item["id"] != 39 and item["target"]]
        pending.sort(key=lambda item: min(1, item["progress"] / item["target"]), reverse=True)
        if pending:
            lines.append("接近完成：")
            for item in pending[:3]:
                pct = min(100, max(0, item["progress"] / item["target"] * 100))
                lines.append(f"• {item['name']}（{pct:.0f}%）")
        lines.append("使用 /成就 分类 [页码] 或 /成就 详情 编号")
        yield await render_or_text(draw_achievement_overview, "\n".join(lines), achievements)
        return
    if parts[0] == "详情":
        item = next((item for item in achievements if len(parts) > 1 and str(item["id"]) == parts[1]), None)
        if not item:
            yield event.plain_result("未找到该成就，请使用 /成就 详情 编号")
            return
        achievements = [item]
        heading = "【🏆 成就详情】"
    elif parts[0] in categories:
        items = sorted((item for item in achievements if item["category"] == parts[0]),
                       key=achievement_sort_key)
        page = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
        total_pages = max(1, (len(items) + 7) // 8)
        if page < 1 or page > total_pages:
            yield event.plain_result(f"页码范围为 1～{total_pages}")
            return
        achievements = items[(page - 1) * 8:page * 8]
        heading = f"【🏆 {parts[0]}】第 {page}/{total_pages} 页"
    else:
        yield event.plain_result("分类：" + "、".join(categories) + "；或使用 /成就 详情 编号")
        return
    lines = [heading]
    for ach in achievements:
        if ach.get("hidden"):
            lines.append(f"隐藏成就（编号 {ach['id']}）")
            continue
        lines.append(f"{ach['name']}（编号 {ach['id']}）")
        reward_parts = []
        if ach.get("premium_reward", 0) > 0:
            reward_parts.append(f"{ach['premium_reward']} 高级货币")
        rew = ach.get("reward")
        if isinstance(rew, (tuple, list)) and len(rew) >= 2 and rew[0] == "coins" and int(rew[1] or 0) > 0:
            coins_amt = int(rew[1]) * int(rew[2] if len(rew) >= 3 else 1)
            reward_parts.append(f"{coins_amt} 金币")
        if ach.get("reward_title"):
            reward_parts.append(f"称号「{ach['reward_title']}」")
        reward_str = " + ".join(reward_parts) if reward_parts else "0 高级货币"
        lines.append(f"  {format_achievement_description(ach['description'])}｜奖励 {reward_str}")
        if ach.get("completed_at"):
            lines.append(f"  已完成：{safe_datetime_handler(ach['completed_at'])}")
        else:
            progress, target = ach.get("progress"), ach.get("target")
            if progress is None:
                lines.append("  进度：暂无记录")
            else:
                if ach["id"] == 30:
                    progress, target = progress / 1000, target / 1000
                if isinstance(target, bool):
                    target = int(target)
                if ach["id"] != 39:
                    progress = min(progress, target)
                lines.append("  进度：{}/{}".format(
                    format_achievement_number(progress), format_achievement_number(target)))
    fallback = "\n".join(lines)
    if parts[0] == "详情":
        yield await render_or_text(draw_achievement_detail, fallback, achievements[0])
    else:
        yield await render_or_text(draw_achievement_page, fallback, achievements,
                                   parts[0] + "成就", "{} / {}".format(page, total_pages))


async def tax_record(plugin: "FishingPlugin", event: AstrMessageEvent):
    """查看税收记录"""
    from ..utils import safe_datetime_handler

    user_id = plugin._get_effective_user_id(event)
    result = plugin.user_service.get_tax_record(user_id)
    if result and result["success"]:
        records = result.get("records", [])
        if not records:
            yield event.plain_result("📜 你还没有税收记录。")
            return
        message = "【📜 税收记录】\n\n"
        for record in records:
            message += f"⏱️ 时间: {safe_datetime_handler(record['timestamp'])}\n"
            message += f"💰 金额: {record['amount']} 金币\n"
            message += f"📊 描述: {record['tax_type']}\n\n"
        yield event.plain_result(message)
    else:
        yield event.plain_result(f"❌ 查看税收记录失败：{result.get('message', '未知错误')}")


async def view_notifications(plugin: "FishingPlugin", event: AstrMessageEvent):
    """查看通知消息"""
    user_id = plugin._get_effective_user_id(event)
    args = event.message_str.strip().split()
    subcmd = args[1] if len(args) > 1 else None

    include_read = subcmd == "全部"
    if include_read:
        notifications = plugin.notification_repo.get_all_notifications(user_id, limit=20)
    else:
        notifications = plugin.notification_repo.get_unread_notifications(user_id, limit=10)

    if not notifications:
        yield event.plain_result("📩 暂无通知消息。")
        return

    unread_count = plugin.notification_repo.get_unread_count(user_id)
    header = f"📩 通知 ({unread_count}条未读)" if unread_count > 0 else "📩 通知"
    lines = [header]

    type_labels = {
        "steal": "🕵️",
        "electric_fish": "⚡",
        "protection_dispelled": "💥",
        "protection_damaged": "🛡️",
        "protection_broken": "💥",
        "protection_restored": "🔰",
        "achievement": "🏆",
    }

    for i, noti in enumerate(notifications, 1):
        prefix = type_labels.get(noti["type"], "📨")
        sender = noti["sender_nickname"] or "未知玩家"
        details = noti["details"]
        created = noti["created_at"]

        if noti["type"] == "steal":
            quality = "✨高品质" if details.get("quality_level") == 1 else "常规品质"
            rarity_stars = "★" * details.get("rarity", 0)
            count = int(details.get("_aggregation_count", 1) or 1)
            fish_count = int(details.get("stolen_count", count) or count)
            if count > 1:
                desc = (
                    f"从你的鱼塘连续偷取了 {count} 次，共 {fish_count} 条鱼，"
                    f"累计价值 {details.get('value', 0)} 金币"
                )
            else:
                desc = f"从你的鱼塘偷走了一条{rarity_stars}【{details.get('stolen_fish_name', '未知')}】（{quality}），价值 {details.get('value', 0)} 金币"
        elif noti["type"] == "electric_fish":
            summary = "、".join(details.get("stolen_summary", []))
            count = int(details.get("_aggregation_count", 1) or 1)
            desc = (
                f"对你的鱼塘使用了电鱼"
                f"{'共 ' + str(count) + ' 次，' if count > 1 else '：'}捕获 {details.get('stolen_count', 0)} 条鱼"
                f"（占 {details.get('steal_percentage', 0):.1f}%），总价值 {details.get('total_value', 0)} 金币\n"
                f"   捕获：{summary}"
            )
        elif noti["type"] == "stock_order":
            desc = details.get("message", "股票结算已处理。")
        elif noti["type"] == "achievement":
            names = "、".join(item.get("name", "未知成就") for item in details.get("items", []))
            desc = f"完成「{names}」，获得 {details.get('amount', 0)} 高级货币"
        elif noti["type"] == "protection_dispelled":
            desc = (
                f"{sender} 使用驱灵香击破了你的守护海灵，"
                f"护盾层数 {details.get('old_layers', 0)} → 0"
            )
        elif noti["type"] == "protection_damaged":
            desc = (
                f"{sender} 的操作削弱了你的守护海灵，"
                f"护盾层数 {details.get('old_layers', 0)} → {details.get('new_layers', 0)}"
            )
        elif noti["type"] == "protection_broken":
            desc = f"{sender} 的操作击破了你的守护海灵护盾！"
        elif noti["type"] == "protection_restored":
            desc = (
                f"你的守护海灵已恢复，护盾恢复至 {details.get('new_layers', details.get('layers_restored', 0))} 层"
            )
        else:
            desc = str(details)

        lines.append(f"#{i} {prefix}【{sender}】{desc}")
        lines.append(f"   时间: {created}")

    if unread_count > 0:
        plugin.notification_repo.mark_all_as_read(user_id)

    if not include_read:
        lines.append("💡 使用「/消息 全部」获取全部消息")

    yield event.plain_result("\n".join(lines))
