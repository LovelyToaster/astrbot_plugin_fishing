import asyncio
from typing import Any, Dict, List

from astrbot.api import logger
from PIL import Image

from .player_cards import ACCENT, ALERT, INK, POSITIVE, SECONDARY, TINT, PlayerCardLayout, avatar_badge
from .rank import format_large_number
from .utils import get_user_avatar, run_in_thread


def format_number(number):
    """格式化数字，超过1万显示带单位的短格式"""
    if isinstance(number, str):
        # 已是格式化后的字符串（如成功率），直接返回
        return number
    if abs(number) < 10000:
        return str(number)
    return ("-" if number < 0 else "") + format_large_number(abs(number))


def draw_user_statistics_image(data: Dict[str, Any], output_path: str) -> None:
    titles = {"today": "今日统计", "week": "本周统计", "month": "本月统计"}
    layout = PlayerCardLayout()
    layout.heading(titles.get(data.get("period", "today"), "个人统计"), data.get("nickname") or "未知玩家")
    layout.row(
        [("总次数", 21, ACCENT), (f"{data.get('total_actions', 0):,} 次", 32, INK)],
        [("成功率", 21, ACCENT), (f"{data.get('success_rate', 0):.1f}%", 32, INK)],
        fill=TINT, padding=12,
    )
    layout.section("各项行动")
    for label, key, fish_key in (
        ("偷鱼", "steal_count", "steal_fish_cnt"),
        ("电鱼", "electric_fish_count", "electric_fish_cnt"),
        ("卖鱼", "sell_fish_count", "sell_fish_cnt"),
    ):
        layout.row(
            [(label, 24, INK)],
            [(f"{data.get(key, 0):,} 次  ·  {data.get(fish_key, 0):,} 条", 22, INK)],
            align_right=(1,), padding=10,
        )
    layout.row(
        [(f"成功 {data.get('success_count', 0):,} 次", 21, ACCENT),
         (f"失败 {data.get('fail_count', 0):,} 次", 21, ALERT)],
        [(f"鱼数合计 {data.get('fish_count', 0):,} 条", 21, INK)], align_right=(1,), padding=10,
    )
    layout.finish("统计自功能上线后开始累计").save(output_path, compress_level=2)


def draw_statistics_ranking_image(data: List[Dict[str, Any]], output_path: str, period_label: str) -> None:
    layout = PlayerCardLayout()
    layout.heading("行动统计排行榜", subtitle=f"{period_label}  ·  前 5 名")
    if not data:
        layout.row([("暂无排行记录", 24, SECONDARY)])
    for index, user in enumerate((data or [])[:5], 1):
        name = user.get("nickname") or "未知玩家"
        summary = [
            (f"第 {index} 名", 20, ACCENT),
            (name, 25, INK),
            (f"成功 {user.get('success_count', 0):,} · 失败 {user.get('fail_count', 0):,}", 20, SECONDARY),
        ]
        figures = [
            (f"{user.get('total_actions', 0):,} 次", 28, INK),
            (f"偷鱼 {user.get('steal_count', 0):,} · 电鱼 {user.get('electric_fish_count', 0):,}", 20, SECONDARY),
            (f"卖鱼 {user.get('sell_fish_count', 0):,} · 成功率 {user.get('success_rate', 0):.1f}%", 20, SECONDARY),
        ]
        layout.row(summary, figures, align_right=(1,), padding=12)
    layout.finish().save(output_path, compress_level=2)


async def draw_period_report_image_async(
    data: Dict[str, Any],
    output_path: str,
    data_dir: str = None,
    avatar_config: dict = None,
) -> None:
    """参考其他用户图片的绘制流程，异步获取头像后在线程中绘制报表。"""
    avatars = {}
    user_ids = []
    for key in ("coins_net", "coins_earned", "coins_spent", "fishing", "steal", "electric_fish"):
        row = data.get(key) or {}
        user_id = str(row.get("user_id") or "").strip()
        if user_id and user_id not in user_ids:
            user_ids.append(user_id)

    async def fetch_avatar(user_id):
        try:
            return user_id, await get_user_avatar(
                user_id, data_dir, avatar_size=46, avatar_config=avatar_config
            )
        except Exception as e:
            logger.warning(f"获取统计报表用户头像失败: {e}, user_id={user_id}")
            return user_id, None

    if data_dir and user_ids:
        avatar_results = await asyncio.gather(
            *(fetch_avatar(user_id) for user_id in user_ids)
        )
        avatars = {
            user_id: avatar
            for user_id, avatar in avatar_results
            if avatar is not None
        }

    await run_in_thread(draw_period_report_image, data, output_path, avatars)


def draw_period_report_image(
    data: Dict[str, Any], output_path: str, avatars: Dict[str, Image.Image] = None
) -> None:
    period = data.get("period_label", "统计")
    start, end = data.get("start_time"), data.get("end_time")
    time_range = f"{start:%Y-%m-%d %H:%M} 至 {end:%m-%d %H:%M}" if start and end else None
    layout = PlayerCardLayout(width=800)
    layout.heading(f"{period}钓鱼世界报表", subtitle=time_range)
    avatars = avatars or {}

    coin = data.get("coins_net")
    if coin is None and (old := data.get("coins_earned")):
        amount = old.get("amount") or 0
        coin = {**old, "earned": amount, "spent": 0, "amount": amount}

    for key, title, record in (
        ("coins_net", "金币净收益", coin),
        ("fishing", "钓鱼数量", data.get("fishing")),
        ("steal", "偷鱼数量", data.get("steal")),
        ("electric_fish", "电鱼数量", data.get("electric_fish")),
    ):
        layout.section(title)
        if not record:
            layout.row([("暂无上榜记录", 22, SECONDARY)], icon=avatar_badge(None), padding=12)
            continue
        name = str(record.get("nickname") or record.get("user_id") or "未知玩家")
        user_id = str(record.get("user_id") or "").strip()
        if key == "coins_net":
            net = int(record.get("amount") or 0)
            earned = int(record.get("earned") or 0)
            spent = int(record.get("spent") or 0)
            net_color = POSITIVE if net > 0 else ALERT if net < 0 else SECONDARY
            figures = [
                (f"{net:+,} 金币", 29, net_color),
                (f"获得 {earned:,} · 花费 {spent:,}", 21, SECONDARY),
            ]
        else:
            count = int(record.get("count") or 0)
            value = int(record.get("value") or 0)
            figures = [(f"{count:,} 条", 29, ACCENT), (f"鱼获估值 {value:,} 金币", 21, SECONDARY)]
        layout.row([(name, 25, INK)], figures, icon=avatar_badge(name, avatars.get(user_id)),
                   fill=TINT, align_right=(1,), padding=12)
    layout.finish().save(output_path, compress_level=2)
