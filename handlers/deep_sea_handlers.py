from astrbot.api.event import AstrMessageEvent
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..main import FishingPlugin


ZONE_ALIASES = {
    "浅海": "浅海区",
    "浅海区": "浅海区",
    "深海": "深海区",
    "深海区": "深海区",
    "深渊": "深渊区",
    "深渊区": "深渊区",
}

DEEP_SEA_COMMANDS = {
    "深海": {"深海", "深海探险"},
    "explore": {"探索"},
}

DIRECTIONS = {"左游", "右游", "下潜", "上浮"}


def _command_args(event: AstrMessageEvent, command_names):
    """Return command arguments while tolerating a leading slash and extra spaces."""
    parts = (getattr(event, "message_str", "") or "").strip().split()
    if not parts:
        return []

    command = parts[0].lstrip("/")
    if command in command_names:
        return parts[1:]
    # Some AstrBot versions expose only the trailing command arguments here.
    return parts


def _message(result):
    if isinstance(result, dict):
        return result.get("message", "深海探险操作已完成。")
    return str(result)


def _usage(command: str, detail: str):
    return f"用法：/{command}{detail}"


async def deep_sea_start(self: "FishingPlugin", event: AstrMessageEvent):
    """Show the lobby or begin a run in a recognized sea zone."""
    user_id = self._get_effective_user_id(event)
    args = _command_args(event, DEEP_SEA_COMMANDS["深海"])

    if not args:
        yield event.plain_result(_message(self.deep_sea_service.get_lobby(user_id)))
        return

    if len(args) != 1 or args[0] not in ZONE_ALIASES:
        yield event.plain_result(
            _usage("深海", " [浅海/深海/深渊]\n可用海域别名：浅海区、深海区、深渊区。")
        )
        return

    result = self.deep_sea_service.start_adventure(user_id, ZONE_ALIASES[args[0]])
    yield event.plain_result(_message(result))


async def deep_sea_explore(self: "FishingPlugin", event: AstrMessageEvent):
    """Transition entry for completing sessions created by the previous rules."""
    user_id = self._get_effective_user_id(event)
    args = _command_args(event, DEEP_SEA_COMMANDS["explore"])

    if not args:
        result = self.deep_sea_service.explore(user_id)
    elif len(args) == 1 and args[0] in {"冒险", "冒险模式"}:
        result = self.deep_sea_service.explore(user_id, mode="adventure")
    elif len(args) == 1 and args[0] in {"稳妥", "稳妥模式"}:
        result = self.deep_sea_service.explore(user_id)
    elif len(args) == 1 and args[0] in {"1", "2"}:
        result = self.deep_sea_service.choose(user_id, args[0])
    else:
        yield event.plain_result(_usage("探索", " [冒险|稳妥|1|2]（仅处理旧版进行中的探险）"))
        return

    yield event.plain_result(_message(result))


async def deep_sea_retreat(self: "FishingPlugin", event: AstrMessageEvent):
    """Turn back and settle the current run."""
    user_id = self._get_effective_user_id(event)
    args = _command_args(event, {"回头"})
    if args:
        yield event.plain_result(_usage("回头", "（直接发送这条指令即可）"))
        return
    yield event.plain_result(_message(self.deep_sea_service.retreat(user_id)))


async def deep_sea_move(self: "FishingPlugin", event: AstrMessageEvent, direction: str):
    """Move one tile in a valid direction; extra arguments never consume a move."""
    user_id = self._get_effective_user_id(event)
    args = _command_args(event, {direction})
    if direction not in DIRECTIONS or args:
        yield event.plain_result(_usage(direction, "（直接发送这条指令即可）"))
        return
    yield event.plain_result(_message(self.deep_sea_service.move(user_id, direction)))


async def deep_sea_move_left(self: "FishingPlugin", event: AstrMessageEvent):
    """Move one tile to the left."""
    async for result in deep_sea_move(self, event, "左游"):
        yield result


async def deep_sea_move_right(self: "FishingPlugin", event: AstrMessageEvent):
    """Move one tile to the right."""
    async for result in deep_sea_move(self, event, "右游"):
        yield result


async def deep_sea_move_down(self: "FishingPlugin", event: AstrMessageEvent):
    """Move one tile down."""
    async for result in deep_sea_move(self, event, "下潜"):
        yield result


async def deep_sea_move_up(self: "FishingPlugin", event: AstrMessageEvent):
    """Move one tile up."""
    async for result in deep_sea_move(self, event, "上浮"):
        yield result


async def deep_sea_status(self: "FishingPlugin", event: AstrMessageEvent):
    """Show the current run without consuming an action."""
    user_id = self._get_effective_user_id(event)
    args = _command_args(event, {"深海状态", "探险状态"})
    if args:
        yield event.plain_result(_usage("深海状态", "（直接发送这条指令即可）"))
        return
    yield event.plain_result(_message(self.deep_sea_service.get_status(user_id)))
