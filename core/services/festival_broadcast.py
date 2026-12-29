import asyncio
import re

from astrbot.api import logger

from ..utils import get_naive_now
from .group_at_all import (
    AT_ALL_PROBE_TIMEOUT, AT_ALL_UNVERIFIED, OneBotActionFailed,
    explicit_at_all_rejection, probe_group_at_all,
)


SEND_TIMEOUT = 8


def parse_broadcast_groups(values):
    if not isinstance(values, list):
        return ()
    groups = {}
    for value in values:
        group_id = str(value).strip()
        if re.fullmatch(r"[1-9][0-9]{0,18}", group_id):
            groups[group_id] = None
        elif group_id:
            logger.warning("活动广播设置包含无效群号，请检查 AstrBot 插件配置")
    return tuple(groups)


def festival_announcement(event):
    status = "已开启" if event.is_active(get_naive_now()) else "已发布"
    lines = [f"🎣 钓鱼活动「{event.name}」{status}"]
    if event.start_time and event.end_time:
        lines.append(f"时间｜{event.start_time:%Y-%m-%d %H:%M} 至 {event.end_time:%Y-%m-%d %H:%M}（北京时间）")
    elif event.start_time:
        lines.append(f"开始｜{event.start_time:%Y-%m-%d %H:%M}（北京时间）")
    elif event.end_time:
        lines.append(f"结束｜{event.end_time:%Y-%m-%d %H:%M}（北京时间）")
    summary = event.banner_text.strip() or event.description.strip()
    if summary:
        lines.append(f"活动内容｜{summary}")
    return "\n".join(lines)


async def send_festival_broadcast(event, platform_id, group_ids, platform, send):
    if platform is None or platform.meta().name != "aiocqhttp":
        logger.warning(f"活动 {event.event_id} 广播未发送，QQ OneBot 实例 {platform_id} 不可用")
        return

    announcement = festival_announcement(event)
    for group_id in group_ids:
        origin = f"{platform_id}:GroupMessage:{group_id}"
        label = f"活动 {event.event_id} 广播，群 {group_id}"
        try:
            at_all, note = await asyncio.wait_for(probe_group_at_all(platform, group_id), AT_ALL_PROBE_TIMEOUT)
        except Exception:
            at_all, note = True, AT_ALL_UNVERIFIED

        try:
            try:
                sent = await asyncio.wait_for(send(origin, announcement, at_all), SEND_TIMEOUT)
            except OneBotActionFailed as exc:
                rejection = explicit_at_all_rejection(exc.result) if at_all else None
                if not rejection:
                    raise
                at_all, note = False, rejection
                sent = await asyncio.wait_for(send(origin, announcement, at_all), SEND_TIMEOUT)

            mode = "全体提及" if at_all else "普通公告"
            detail = f"（{note}）" if note else ""
            if sent is True:
                logger.info(f"{label}：已向适配器提交{mode}{detail}")
            elif sent is False:
                logger.warning(f"{label}：适配器未接受{mode}{detail}")
            else:
                logger.warning(f"{label}：{mode}投递结果待核验{detail}")
        except Exception as exc:
            logger.warning(f"{label}：投递结果待核验（{type(exc).__name__}）")
