import json
import re

try:
    from aiocqhttp.exceptions import ActionFailed as OneBotActionFailed
except ImportError:
    OneBotActionFailed = ()


AT_ALL_PROBE_TIMEOUT = 2
AT_ALL_UNVERIFIED = "权限或额度未确认"


async def probe_group_at_all(platform, group_id):
    if platform is None or platform.meta().name != "aiocqhttp":
        return True, AT_ALL_UNVERIFIED
    result = await platform.bot.call_action("get_group_at_all_remain", group_id=int(group_id))
    if not isinstance(result, dict):
        return True, AT_ALL_UNVERIFIED
    if result.get("can_at_all") is False:
        return False, "协议端报告全体提及不可用"
    counts = [result.get(key) for key in (
        "remain_at_all_count_for_group", "remain_at_all_count_for_uin",
    )]
    if result.get("can_at_all") is not True or any(type(count) is not int or count < 0 for count in counts):
        return True, AT_ALL_UNVERIFIED
    if 0 not in counts:
        return True, ""
    version = await platform.bot.call_action("get_version_info")
    if isinstance(version, dict) and str(version.get("app_name", "")).lower() in ("go-cqhttp", "napcat.onebot"):
        return False, "协议端报告全体提及额度已用完"
    return True, AT_ALL_UNVERIFIED


def explicit_at_all_rejection(result):
    if not isinstance(result, dict):
        return None
    code = result.get("retcode")
    if result.get("status") != "failed" or type(code) is not int or code == 0 or "data" not in result or result["data"] is not None:
        return None
    messages = [result.get(key) for key in ("message", "wording")]
    messages = [text for text in messages if isinstance(text, str)]
    details = [re.sub(r"\s+", "", text).replace("＠", "@").casefold() for text in messages]
    if any(re.search(r"超时|断开|timeout|timedout|disconnect", text) for text in details):
        return None
    if any(text in ("无权限@全体成员", "没有权限@全体成员") for text in details):
        return "协议端拒绝整条消息，全体提及无权限"
    if any(text in ("@全体成员剩余次数不足", "@全体成员次数已用完") for text in details):
        return "协议端拒绝整条消息，全体提及额度不足"
    if code == 1200:
        for message in messages:
            prefix = ("EventChecker Failed: NTEvent serviceAndMethod:NodeIKernelMsgService/sendMsg "
                      "ListenerName:NodeIKernelMsgListener/onMsgInfoListUpdate EventRet:")
            if not message.startswith(prefix):
                continue
            try:
                event, _ = json.JSONDecoder().raw_decode(message[len(prefix):].lstrip())
            except ValueError:
                continue
            if (isinstance(event, dict) and event.get("result") == 121
                    and event.get("errMsg") in ("你暂无@全体成员权限", "你暂无@全体成员权限\0")):
                return "协议端拒绝整条消息，全体提及无权限"
    return None
