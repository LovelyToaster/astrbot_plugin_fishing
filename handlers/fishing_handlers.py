from astrbot.api.event import filter, AstrMessageEvent
from astrbot.api import logger
from ..core.utils import get_now
from ..utils import safe_datetime_handler, to_percentage, safe_get_file_path
from ..draw.pokedex import draw_pokedex
from astrbot.api.message_components import Image as AstrImage
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..main import FishingPlugin


def _normalize_now_for(lst_time):
    """根据 lst_time 的时区信息，规范化当前时间的 tzinfo。"""
    now = get_now()
    if lst_time and lst_time.tzinfo is None and now.tzinfo is not None:
        return now.replace(tzinfo=None)
    if lst_time and lst_time.tzinfo is not None and now.tzinfo is None:
        return now.replace(tzinfo=lst_time.tzinfo)
    return now


def _compute_cooldown_seconds(base_seconds, equipped_accessory):
    """根据是否装备海洋之心动态计算冷却时间。"""
    if equipped_accessory and equipped_accessory.get("name") == "海洋之心":
        return base_seconds / 2
    return base_seconds


def _build_fish_message(result, fishing_cost):
    bait = result.get("bait")
    bait_line = ""
    if bait:
        bait_line = f"\n🪱 {bait['name']}"
        if bait["reusable"]:
            bait_line += " · 可重复使用"
        else:
            bait_line += f" · {'消耗 1 枚' if bait['consumed'] else '本竿未消耗'} · 库存 {bait['remaining']}"
        if bait.get("extra_value", 0) > 0:
            bait_line += f" · 鱼货估值 +{bait['extra_value']} 金币"
    if result["success"]:
        fish = result['fish']
        # 构建品质显示
        quality_display = ""
        if fish.get('quality_level') == 1:
            quality_display = " ✨高品质"
        event_tag_display = f" [🏆{fish['event_tag']}]" if fish.get("event_tag") else ""
        
        catches = fish.get('catches', 1)
        count_display = f" x{catches}" if catches > 1 else ""
        is_premium = str(fish.get("sell_currency") or "coins").strip().lower() == "premium"
        if is_premium:
            value_label = "💎总价值" if catches > 1 else "💎价值"
            currency_unit = "高级货币"
        else:
            value_label = "💰总价值" if catches > 1 else "💰价值"
            currency_unit = "金币"

        message = (
            f"🎣 恭喜你钓到了：{fish['name']}{count_display}{quality_display}{event_tag_display}\n"
            f"✨稀有度：{'★' * fish['rarity']} \n"
            f"⚖️重量：{fish['weight']} 克\n"
            f"{value_label}：{fish['value']} {currency_unit}\n"
            f"💸消耗：{result.get('cast_paid', fishing_cost)} 金币/次"
        )
        if result.get("hextech_premium_message"):
            message += f"\n{result['hextech_premium_message']}"
        elif result.get("hextech_premium_reward"):
            message += "\n💎 海克斯惊喜：获得1点高级货币！"
        if "equipment_broken_messages" in result:
            for broken_msg in result["equipment_broken_messages"]:
                message += f"\n{broken_msg}"
        return message.rstrip() + bait_line

    fail_msg = result.get('message', '')
    premium_text = result.get("hextech_premium_message") or (
        "💎 海克斯惊喜：获得1点高级货币！" if result.get("hextech_premium_reward") else ""
    )
    if premium_text and premium_text not in fail_msg:
        fail_msg = f"{fail_msg}\n{premium_text}"
    if result.get("cast_paid") is not None:
        fail_msg += f"\n💸消耗：{result['cast_paid']} 金币/次"
    return fail_msg + bait_line


class FishingHandlers:
    def __init__(self, plugin: "FishingPlugin"):
        self.plugin = plugin
        self.user_service = plugin.user_service
        self.fishing_service = plugin.fishing_service
        self.inventory_service = plugin.inventory_service
        self.gacha_service = plugin.gacha_service
        self.market_service = plugin.market_service
        self.shop_service = plugin.shop_service
        self.item_template_repo = plugin.item_template_repo
        self.achievement_service = plugin.achievement_service
        self.aquarium_service = plugin.aquarium_service
        self.festival_event_service = getattr(plugin, "festival_event_service", None)

    def _get_fishing_cost(self, user):
        zone = self.plugin.inventory_repo.get_zone_by_id(user.fishing_zone_id)
        return zone.fishing_cost if zone else 10

    async def fish(self, event: AstrMessageEvent):
        """钓鱼"""
        args = event.message_str.split()[1:]
        bait_id = None
        if args:
            token = args[0].upper()
            if (len(args) != 1 or not token.startswith("B")
                    or not 2 <= len(token) <= 10 or not token[1:].isascii() or not token[1:].isdigit()):
                yield event.plain_result("用法：/钓鱼 或 /钓鱼 B编号（仅本竿使用）")
                return
            bait_id = int(token[1:])
        user_id = self.plugin._get_effective_user_id(event)
        user = self.plugin.user_repo.get_by_id(user_id)
        if not user:
            yield event.plain_result("❌ 你还没有注册，请先使用 /注册 命令注册。")
            return
        # 检查用户钓鱼CD
        lst_time = user.last_fishing_time
        info = self.user_service.get_user_current_accessory(user_id)
        if info["success"] is False:
            yield event.plain_result(f"❌ 获取用户饰品信息失败：{info['message']}")
            return
        equipped_accessory = info.get("accessory")
        base_cooldown = self.plugin.game_config["fishing"]["cooldown_seconds"]
        cooldown_seconds = _compute_cooldown_seconds(base_cooldown, equipped_accessory)
        # 修复时区问题
        now = _normalize_now_for(lst_time)
        if lst_time and (now - lst_time).total_seconds() < cooldown_seconds:
            wait_time = cooldown_seconds - (now - lst_time).total_seconds()
            yield event.plain_result(f"⏳ 你还需要等待 {int(wait_time)} 秒才能再次钓鱼。")
            return
        fishing_cost = self._get_fishing_cost(user)
        result = self.fishing_service.go_fish(user_id, bait_id=bait_id, cooldown_seconds=cooldown_seconds)
        if not result:
            yield event.plain_result("❌ 出错啦！请稍后再试。")
            return
        yield event.plain_result(_build_fish_message(result, fishing_cost))

    async def auto_fish(self, event: AstrMessageEvent):
        """自动钓鱼"""
        user_id = self.plugin._get_effective_user_id(event)
        result = self.fishing_service.toggle_auto_fishing(user_id)
        yield event.plain_result(result["message"])

    async def fishing_area(self, event: AstrMessageEvent):
        """查看当前钓鱼区域"""
        user_id = self.plugin._get_effective_user_id(event)
        args = event.message_str.split(" ")
        if len(args) < 2:
            result = self.fishing_service.get_user_fishing_zones(user_id)
            if not result:
                yield event.plain_result("❌ 出错啦！请稍后再试。")
                return
            if not result.get("success"):
                yield event.plain_result(f"❌ 查看钓鱼区域失败：{result['message']}")
                return
            zones = result.get("zones", [])
            message = "【🌊 钓鱼区域】\n"
            for zone in zones:
                status_icons = []
                if zone["whether_in_use"]:
                    status_icons.append("✅")
                if not zone["is_active"]:
                    status_icons.append("🚫")
                if zone.get("festival_locked"):
                    status_icons.append("🔒")
                if zone.get("requires_pass"):
                    status_icons.append("🔑")
                status_text = " ".join(status_icons) if status_icons else ""
                message += (
                    f"区域名称: {zone['name']} (编号：{zone['zone_id']}) {status_text}\n"
                )
                message += f"描述: {zone['description']}\n"
                message += f"💰 钓鱼消耗: {zone.get('fishing_cost', 10)} 金币/次\n"
                if zone.get("festival_locked") and zone.get("festival_lock_reason"):
                    message += f"🏆 节日状态: {zone['festival_lock_reason']}\n"
                elif zone.get("festival_event_name"):
                    message += f"🏆 节日专属活动: {zone['festival_event_name']} (进行中)\n"
                if zone.get("requires_pass"):
                    required_item_name = zone.get("required_item_name", "通行证")
                    message += f"🔑 每日消耗1张 {required_item_name}\n"
                if zone.get("available_from") or zone.get("available_until"):
                    message += "⏰ 开放时间: "
                    if zone.get("available_from") and zone.get("available_until"):
                        from_time = zone["available_from"].strftime("%Y-%m-%d %H:%M")
                        until_time = zone["available_until"].strftime("%Y-%m-%d %H:%M")
                        message += f"{from_time} 至 {until_time}\n"
                    elif zone.get("available_from"):
                        from_time = zone["available_from"].strftime("%Y-%m-%d %H:%M")
                        message += f"{from_time} 开始\n"
                    elif zone.get("available_until"):
                        until_time = zone["available_until"].strftime("%Y-%m-%d %H:%M")
                        message += f"至 {until_time} 结束\n"
                quota = zone.get("rare_fish_quota_per_cycle")
                if quota is None:
                    quota = zone.get("daily_rare_fish_quota", 0)
                caught = zone.get("rare_fish_caught_this_cycle")
                if caught is None:
                    caught = zone.get("rare_fish_caught_today", 0)
                remaining_rare = max(0, quota - caught)
                if quota > 0:
                    message += f"本周期剩余稀有鱼类数量: {remaining_rare}/{quota}\n"
                message += "\n"
            message += "使用「/钓鱼区域编号」命令切换钓鱼区域。\n"
            yield event.plain_result(message)
            return
        zone_id = args[1]
        if not zone_id.isdigit():
            yield event.plain_result("❌ 钓鱼区域编号 必须是数字，请检查后重试。")
            return
        zone_id = int(zone_id)

        # 动态获取所有有效的区域ID
        all_zones = self.plugin.fishing_zone_service.get_all_zones()
        valid_zone_ids = [zone["id"] for zone in all_zones]

        if zone_id not in valid_zone_ids:
            yield event.plain_result(
                f"❌ 钓鱼区域编号没填对。可选编号： {', '.join(map(str, valid_zone_ids))}"
            )
            yield event.plain_result("💡 请使用「/钓鱼区域 <编号>」命令指定区域ID")
            return

        # 切换用户的钓鱼区域
        result = self.fishing_service.set_user_fishing_zone(user_id, zone_id)
        yield event.plain_result(result["message"] if result else "❌ 出错啦！请稍后再试。")

    async def fish_pokedex(self, event: AstrMessageEvent):
        """查看鱼类图鉴（支持 /图鉴 [页码] 或 /图鉴 [节日标签] [页码]）"""
        user_id = self.plugin._get_effective_user_id(event)
        args = event.message_str.split()
        page = 1
        event_tag = None
        if len(args) == 2:
            if args[1].isdigit():
                page = int(args[1])
            else:
                event_tag = args[1].strip()
        elif len(args) >= 3:
            event_tag = args[1].strip()
            if args[2].isdigit():
                page = int(args[2])

        pokedex_data = self.fishing_service.get_user_pokedex(user_id, event_tag=event_tag)
        if not pokedex_data or not pokedex_data.get("success"):
            yield event.plain_result(
                f"❌ 查看图鉴失败: {pokedex_data.get('message', '未知错误')}"
            )
            return

        pokedex_list = pokedex_data.get("pokedex", [])
        if not pokedex_list:
            if event_tag:
                yield event.plain_result(f"❌ 你还没有捕捉到【{event_tag}】主题的鱼类，快去参与活动钓鱼吧！")
            else:
                yield event.plain_result("❌ 你还没有捕捉到任何鱼类，快去钓鱼吧！")
            return

        user_info = self.plugin.user_repo.get_by_id(user_id)

        # 绘制图片
        tag_suffix = f"_{event_tag}" if event_tag else ""
        output_path = safe_get_file_path(self.plugin, f"pokedex_{user_id}{tag_suffix}_page_{page}.png")

        try:
            await draw_pokedex(
                pokedex_data,
                {"nickname": user_info.nickname, "user_id": user_id},
                output_path,
                page=page,
                data_dir=self.plugin.data_dir,
            )
            yield event.image_result(output_path)
        except Exception as e:
            logger.error(f"绘制图鉴图片失败: {e}", exc_info=e)
            yield event.plain_result("❌ 绘制图鉴时发生错误，请稍后再试或联系管理员。")

    async def festival_events_info(self, event: AstrMessageEvent):
        """查看当前节日活动及专属鱼类与成就"""
        festival_service = getattr(self.plugin, "festival_event_service", None)
        if not festival_service:
            yield event.plain_result("❌ 节日活动系统暂未初始化。")
            return

        active_events = festival_service.get_active_events()
        all_events = festival_service.get_all_events()
        if not active_events and not all_events:
            yield event.plain_result("🏆 当前暂无开启或预告中的节日活动。")
            return

        lines = ["【🎉 节日专属活动中心】"]
        if active_events:
            lines.append(f"\n🔥 当前进行中活动（共 {len(active_events)} 个）：")
            for ev in active_events:
                banner = ev.banner_text or f"🎉 活动【{ev.name}】正在进行。"
                lines.append(f"\n▸ {ev.name}（标识：{ev.event_key}）")
                lines.append(f"  📣 {banner}")
                if ev.description:
                    lines.append(f"  📝 {ev.description}")
                if ev.start_time or ev.end_time:
                    st = ev.start_time.strftime("%Y-%m-%d %H:%M") if ev.start_time else "即日起"
                    et = ev.end_time.strftime("%Y-%m-%d %H:%M") if ev.end_time else "长期有效"
                    lines.append(f"  ⏰ 活动时间：{st} ~ {et}")
                if ev.event_zone_id:
                    zone = self.plugin.inventory_repo.get_zone_by_id(ev.event_zone_id)
                    zname = zone.name if zone else f"区域#{ev.event_zone_id}"
                    lines.append(f"  🗺️ 专属限时海域：{zname}（发送 /钓鱼区域 {ev.event_zone_id} 进入）")
                event_fish_ids = festival_service.get_event_fish_ids(ev.event_id)
                if event_fish_ids:
                    fish_names = []
                    for fid in sorted(event_fish_ids):
                        f_obj = self.item_template_repo.get_fish_by_id(fid)
                        if f_obj:
                            unit_tag = "💎高级货币" if getattr(f_obj, "sell_currency", "coins") == "premium" else "💰金币"
                            fish_names.append(f"{f_obj.name}({'★' * f_obj.rarity}·{unit_tag})")
                    if fish_names:
                        zone_scope = (
                            "全部海域"
                            if not ev.global_drop_zones
                            else f"指定海域 {','.join(map(str, ev.global_drop_zones))}"
                        )
                        lines.append(f"  🐟 活动鱼加入鱼池（{zone_scope}）：" + "、".join(fish_names))
                        lines.append("  ℹ️ 能否钓到取决于海域星级概率和稀有鱼配额。")
                boosts = []
                if ev.rarity_boost > 0:
                    boosts.append(f"稀有率 +{ev.rarity_boost * 100:.0f}%")
                if ev.coins_multiplier != 1.0:
                    boosts.append(f"金币鱼价值 ×{ev.coins_multiplier:g}")
                if boosts:
                    lines.append("  ✨ 节日增益：" + "｜".join(boosts))
                ev_achs = festival_service.get_event_achievements(ev.event_id, include_disabled=False)
                if ev_achs:
                    ach_previews = [f"「{a.name}」(#{a.achievement_id})" for a in ev_achs[:5]]
                    more_txt = f" 等{len(ev_achs)}项" if len(ev_achs) > 5 else ""
                    lines.append("  🏆 活动成就：" + "、".join(ach_previews) + more_txt + "（使用 /成就 节日 查看）")
        else:
            lines.append("\n⏳ 当前没有正在进行的节日活动。")

        inactive_events = [e for e in all_events if not e.is_currently_active()]
        if inactive_events:
            lines.append("\n📅 其他已配置活动：")
            for ev in inactive_events[:5]:
                st = ev.start_time.strftime("%Y-%m-%d %H:%M") if ev.start_time else "待定"
                et = ev.end_time.strftime("%Y-%m-%d %H:%M") if ev.end_time else "待定"
                lines.append(f"  • {ev.name}（开放时间：{st} ~ {et}）")

        lines.append("\n💡 提示：使用「/图鉴 <节日标签>」可筛选节日专属图鉴，「/成就 节日」可查看节日成就进度。")
        yield event.plain_result("\n".join(lines))
