import asyncio
import re
from datetime import date, timedelta

from astrbot.api import logger

try:
    from aiocqhttp.exceptions import ActionFailed as OneBotActionFailed
except ImportError:
    OneBotActionFailed = ()

from ..repositories.sqlite_birthday_repo import batch_status, birthday_date
from ..utils import as_game_time, get_now
from .account_lock import locked_accounts


DEFAULT_GREETING = "生日快乐！愿你新的一岁好运连连，开心常在，每次抛竿都有惊喜！"
DEFAULT_REWARDS = {"coins": 50000, "premium": 30}
MAX_COINS = 1_000_000_000
MAX_PREMIUM = 1_000_000
SEND_TIMEOUT = 8
SEND_LEASE = 30
AT_ALL_PROBE_TIMEOUT = 2
AT_ALL_UNVERIFIED = "权限或额度未确认"


def birthday_group_route(origin):
    platform, separator, session = origin.partition(":GroupMessage:")
    group_id = session.rsplit("_", 1)[-1]
    if separator and platform and re.fullmatch(r"[1-9][0-9]{0,18}", group_id):
        return platform, group_id
    return None


def _explicit_at_all_rejection(result):
    code = result.get("retcode")
    if result.get("status") != "failed" or type(code) is not int or code == 0 or "data" not in result or result["data"] is not None:
        return None
    details = [result.get(key) for key in ("message", "wording")]
    details = [re.sub(r"\s+", "", text).replace("＠", "@").casefold()
               for text in details if isinstance(text, str)]
    if any(re.search(r"超时|断开|timeout|timedout|disconnect", text) for text in details):
        return None
    if any(text in ("无权限@全体成员", "没有权限@全体成员") for text in details):
        return "协议端拒绝整条消息，全体提及无权限"
    if any(text in ("@全体成员剩余次数不足", "@全体成员次数已用完") for text in details):
        return "协议端拒绝整条消息，全体提及额度不足"
    return None


def _integer(value, label, minimum, maximum):
    if not re.fullmatch(r"[0-9]{1,19}", str(value)):
        raise ValueError(f"{label}须为整数")
    number = int(value)
    if not minimum <= number <= maximum:
        raise ValueError(f"{label}须在 {minimum:,} 至 {maximum:,} 之间")
    return number


def blessing_text(greeting, coins=0, premium=0):
    amounts = []
    if coins:
        amounts.append(f"{coins:,} 金币")
    if premium:
        amounts.append(f"{premium:,} 高级货币")
    if amounts:
        gift = "和 ".join(amounts)
        return f"，{greeting}\n\n🎁 为你送上生日礼物：{gift}，已自动发放到你的钓鱼账号。"
    return f"，{greeting}"


class BirthdayService:
    def __init__(self, repository, clock=get_now, *, probe_at_all=None):
        self.repository = repository
        self.clock = clock
        self.probe_at_all = probe_at_all

    def _now(self):
        return as_game_time(self.clock(), naive=True)

    @staticmethod
    def _player_id(form):
        user_id = str(form.get("user_id", "")).strip()
        if not user_id or len(user_id) > 128:
            raise ValueError("请选择钓鱼玩家账号")
        return user_id

    def _profile_fields(self, form):
        user_id = self._player_id(form)
        month = _integer(form.get("month"), "月份", 1, 12)
        day = _integer(form.get("day"), "日期", 1, 31)
        try:
            date(2000, month, day)
        except ValueError as exc:
            raise ValueError("生日月日无效") from exc
        greeting = str(form.get("greeting", "")).strip() or DEFAULT_GREETING
        if len(greeting) > 500:
            raise ValueError("祝福语最多 500 字")
        return user_id, month, day, greeting

    def save_profile(self, form):
        fields = self._profile_fields(form)
        self.repository.save_profile(
            *fields, form.get("enabled") == "1", form.get("editing") == "1",
        )

    def toggle(self, form):
        user_id = self._player_id(form)
        if form.get("enabled") not in ("0", "1"):
            raise ValueError("请选择启用或停用")
        self.repository.set_enabled(user_id, form["enabled"] == "1")

    def configure_rewards(self, config):
        settings = config.get("birthday_rewards")
        if not isinstance(settings, dict) or not settings:
            return
        try:
            rewards = {
                "coins": _integer(settings.get("coins", DEFAULT_REWARDS["coins"]), "金币", 0, MAX_COINS),
                "premium": _integer(settings.get("premium", DEFAULT_REWARDS["premium"]), "高级货币", 0, MAX_PREMIUM),
            }
            if not any(rewards.values()):
                raise ValueError("至少设置一项生日奖励")
        except ValueError as exc:
            logger.warning(f"生日奖励配置无效，沿用已有金额：{exc}")
            return
        stored = self.repository.get_settings()
        if not settings.get("legacy_imported"):
            if rewards == DEFAULT_REWARDS:
                rewards = stored
            if callable(save_config := getattr(config, "save_config", None)):
                config["birthday_rewards"] = {**settings, **rewards, "legacy_imported": True}
                try:
                    save_config()
                except OSError as exc:
                    config["birthday_rewards"] = settings
                    logger.warning(f"生日奖励配置导入标记保存失败：{type(exc).__name__}")
        if rewards != stored:
            self.repository.set_rewards(**rewards)

    def resolve(self, form):
        batch_id = _integer(form.get("batch_id"), "发送批次编号", 1, 2**63 - 1)
        attempt = _integer(form.get("attempt"), "发送尝试次数", 1, 2**63 - 1)
        if form.get("resolution") not in ("confirm", "retry"):
            raise ValueError("请选择确认已送达或重新发送")
        self.repository.resolve_send(
            batch_id, attempt, form["resolution"] == "retry", self._now().isoformat(),
        )

    def preview(self, form):
        user_id, _, _, greeting = self._profile_fields(form)
        reward = self.repository.get_settings()
        return f"🎂 @{user_id}{blessing_text(greeting, **reward)}"

    def dashboard(self, keyword, history_year, history_page):
        now = self._now()
        profiles = self.repository.list_profiles()
        for profile in profiles:
            birthday = birthday_date(profile, now.year)
            if birthday < now.date():
                birthday = birthday_date(profile, now.year + 1)
            profile["next_birthday"] = birthday.isoformat() if profile["enabled"] else ""
        now_text = now.isoformat()
        history, has_more = self.repository.history(history_year, history_page, 30)
        for row in history:
            row["status"] = batch_status(row, now_text)
            row["within_window"] = bool(row["from_game_command"]) and now_text < row["expires_at"]
        return {
            "profiles": profiles,
            "players": self.repository.search_players(keyword),
            "history": history,
            "history_more": has_more,
        }

    def _claim(self, batch_id):
        with locked_accounts(*self.repository.batch_players(batch_id)):
            now = self._now()
            return self.repository.settle_and_claim(
                batch_id, now.isoformat(), (now + timedelta(seconds=SEND_LEASE)).isoformat(),
            )

    async def stage_game_command(self, run_sync, sender_id, origin):
        if birthday_group_route(origin) is None:
            return None
        return await run_sync(self.repository.stage_game_command, sender_id, origin, self._now())

    async def deliver_batch(self, run_sync, send, batch_id):
        batch = await run_sync(self._claim, batch_id)
        if batch is not None:
            await self._send_batch(run_sync, send, batch)

    async def retry_ready(self, run_sync, send, is_stopping):
        if is_stopping():
            return
        for batch_id in await run_sync(self.repository.ready_ids, self._now().isoformat()):
            if is_stopping():
                return
            await self.deliver_batch(run_sync, send, batch_id)

    async def _prepare_mentions(self, run_sync, batch):
        if not batch["at_all_requested"] or batch["at_all_used"] == 0:
            return True
        at_all, note = True, AT_ALL_UNVERIFIED
        if self.probe_at_all is not None:
            try:
                at_all, note = await asyncio.wait_for(
                    self.probe_at_all(batch["origin"]), AT_ALL_PROBE_TIMEOUT,
                )
            except Exception:
                logger.debug("生日全体提及权限查询未确认", exc_info=True)
        locked = await run_sync(
            self.repository.set_send_mentions, batch["id"], batch["attempts"],
            at_all, note, self._now().isoformat(),
        )
        if locked:
            batch["at_all_used"] = at_all
        return locked

    async def _send_batch(self, run_sync, send, batch):
        status = "unknown"
        error = ""
        retry_delay = 0
        downgrade_reason = None
        if self._now().isoformat() < batch["expires_at"] and not await self._prepare_mentions(run_sync, batch):
            return
        try:
            if self._now().isoformat() >= batch["expires_at"]:
                status = "expired"
                error = "已超过当天发送窗口"
            else:
                result = await asyncio.wait_for(send(batch), SEND_TIMEOUT)
                if result is True:
                    status = "submitted"
                elif result is False:
                    status = "ready"
                    error = "AstrBot 未找到匹配的消息平台，等待重试"
                    retry_delay = min(300, 20 * 2 ** min(batch["attempts"] - 1, 4))
                else:
                    error = "消息平台未返回明确的发送结果"
        except asyncio.TimeoutError:
            error = "发送等待超时，请核对群聊天记录"
        except OneBotActionFailed as exc:
            reply = exc.result
            code = reply.get("retcode")
            if batch["at_all_used"]:
                downgrade_reason = _explicit_at_all_rejection(reply)
            if downgrade_reason:
                status = "ready"
                error = "等待以单人提及重发"
            elif batch["at_all_requested"]:
                error = "OneBot 群发失败，未确认实际送达，请核对群聊天记录"
            else:
                status = "failed"
                error = f"OneBot 群发被拒绝（返回码 {code}）" if isinstance(code, int) else "OneBot 群发被拒绝"
        except Exception as exc:
            error = f"消息适配器返回异常（{type(exc).__name__}），请核对群聊天记录"
            logger.warning(f"生日祝福发送异常，批次 {batch['id']}（{type(exc).__name__}）")
        next_attempt = (self._now() + timedelta(seconds=retry_delay)).isoformat()
        await run_sync(
            self.repository.finish_send, batch["id"], batch["attempts"], status, error, next_attempt,
            downgrade_reason,
        )
