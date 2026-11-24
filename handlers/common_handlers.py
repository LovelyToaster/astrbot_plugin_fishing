import os
from astrbot.api.event import filter, AstrMessageEvent
from ..draw.help import draw_help_image
from ..draw.state import draw_state_image, get_user_state_data
from ..draw.checkin import draw_sign_in_image
from ..draw.utils import run_in_thread, async_save_image
from ..core.utils import get_now
from ..utils import safe_datetime_handler, parse_target_user_id, parse_amount
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..main import FishingPlugin


async def sync_qq_nickname(self: "FishingPlugin", event: AstrMessageEvent, sender_id: str):
    nickname = event.get_sender_name()
    if not isinstance(nickname, str):
        return
    nickname = nickname.strip()
    if nickname and nickname != sender_id:
        await run_in_thread(self.user_repo.sync_platform_nickname, sender_id, nickname)


async def register_user(self: "FishingPlugin", event: AstrMessageEvent):
    """注册用户命令"""
    user_id = self._get_effective_user_id(event)
    nickname = event.get_sender_name() if event.get_sender_name() is not None else user_id
    if result := self.user_service.register(user_id, nickname):
        yield event.plain_result(result["message"])
    else:
        yield event.plain_result("❌ 出错啦！请稍后再试。")

async def sign_in(self: "FishingPlugin", event: AstrMessageEvent):
    """签到"""
    user_id = self._get_effective_user_id(event)
    result = self.user_service.daily_sign_in(user_id)
    try:
        calendar_data = self.user_service.get_sign_in_calendar_data(user_id)
        if result["success"]:
            calendar_data["reward"] = result
        image = await run_in_thread(draw_sign_in_image, calendar_data, self.data_dir)
        image_path = os.path.join(self.tmp_dir, "sign_in.png")
        await async_save_image(image, image_path, compress_level=1)
        yield event.image_result(image_path)
    except Exception:
        yield event.plain_result(result.get("message", "出错了"))

async def makeup_sign_in(self: "FishingPlugin", event: AstrMessageEvent):
    """补签"""
    user_id = self._get_effective_user_id(event)
    result = self.user_service.makeup_sign_in(user_id)
    yield event.plain_result(result["message"])

async def state(self: "FishingPlugin", event: AstrMessageEvent):
    """查看用户状态"""
    user_id = self._get_effective_user_id(event)
    avatar_config = self.game_config.get("avatar_config", {})
    # 调用新的数据获取函数（在后台线程查询数据，避免阻塞事件循环）
    user_data = await run_in_thread(
        get_user_state_data,
        self.user_repo,
        self.inventory_repo,
        self.item_template_repo,
        self.log_repo,
        self.buff_repo,
        self.game_config,
        user_id,
        self.bank_service,
        notification_repo=self.notification_repo,
        hextech_service=self.hextech_service,
    )

    if not user_data:
        yield event.plain_result('❌ 还没有玩家资料，请先发送"注册"来开始游戏')
        return
    # 生成状态图像
    image = await draw_state_image(user_data, self.data_dir, avatar_config)
    # 保存图像到临时文件（后台线程压缩保存）
    image_path = os.path.join(self.tmp_dir, "user_status.png")
    await async_save_image(image, image_path, compress_level=1)
    yield event.image_result(image_path)

async def fishing_log(self: "FishingPlugin", event: AstrMessageEvent):
    """查看钓鱼记录"""
    user_id = self._get_effective_user_id(event)
    if result := self.fishing_service.get_user_fish_log(user_id):
        if result["success"]:
            records = result["records"]
            if not records:
                yield event.plain_result("❌ 你还没有钓鱼记录。")
                return
            message = "【📜 钓鱼记录】：\n"
            for record in records:
                message += (f" - {record['fish_name']} ({'★' * record['fish_rarity']})\n"
                            f" - ⚖️重量: {record['fish_weight']} 克 - 💰价值: {record['fish_value']} 金币\n"
                            f" - 🔧装备： {record['accessory']} & {record['rod']} | 🎣鱼饵: {record['bait']}\n"
                            f" - 钓鱼时间: {safe_datetime_handler(record['timestamp'])}\n")
            yield event.plain_result(message)
        else:
            yield event.plain_result(f"❌ 获取钓鱼记录失败：{result['message']}")
    else:
        yield event.plain_result("❌ 出错啦！请稍后再试。")

async def fishing_help(self: "FishingPlugin", event: AstrMessageEvent):
    """显示钓鱼插件帮助信息"""
    image = await run_in_thread(draw_help_image)
    output_path = os.path.join(self.tmp_dir, "fishing_help.png")
    await async_save_image(image, output_path, compress_level=1)
    yield event.image_result(output_path)
    if getattr(self, "stock_enabled", False):
        yield event.plain_result("股票市场：/股市 看行情，/股市 帮助 查看交易指令。")

async def transfer_coins(self: "FishingPlugin", event: AstrMessageEvent):
    """转账金币"""
    args = event.message_str.split(" ")
    
    # 解析目标用户ID（支持@和用户ID两种方式）
    target_user_id, error_msg = parse_target_user_id(event, args, 1)
    if error_msg:
        yield event.plain_result(error_msg)
        return
    
    # 检查转账金额参数
    if len(args) < 3:
        yield event.plain_result(
            "❌ 请指定转账金额，例如：/转账 @用户 1000 或 /转账 @用户 1万 或 /转账 @用户 一千"
        )
        return
    
    amount_str = args[2]
    
    # 使用通用解析器，支持中文与混写
    try:
        amount = parse_amount(amount_str)
    except Exception as e:
        yield event.plain_result(f"❌ 无法解析转账金额：{str(e)}。示例：/转账 @用户 1000 或 /转账 @用户 1万 或 /转账 @用户 一千")
        return
    
    from_user_id = self._get_effective_user_id(event)
    
    # 检查是否有逾期借款
    is_overdue, overdue_msg = self.loan_service.check_user_overdue_status(from_user_id)
    if is_overdue:
        yield event.plain_result(overdue_msg)
        return
    
    # 调用转账服务
    result = self.user_service.transfer_coins(from_user_id, target_user_id, amount)
    yield event.plain_result(result["message"])


async def update_nickname(self: "FishingPlugin", event: AstrMessageEvent):
    """更新用户昵称"""
    args = event.message_str.split(" ")
    
    # 检查是否提供了新昵称
    if len(args) < 2:
        yield event.plain_result(
            "❌ 请提供新昵称，例如：/更新昵称 新的昵称\n"
            "💡 昵称要求：\n"
            "  - 不能为空\n"
            "  - 长度不超过32个字符\n"
            "  - 支持中文、英文、数字和常用符号"
        )
        return
    
    # 提取新昵称（支持包含空格的昵称）
    new_nickname = " ".join(args[1:])
    
    user_id = self._get_effective_user_id(event)
    
    # 调用用户服务更新昵称
    result = self.user_service.update_nickname(user_id, new_nickname)
    yield event.plain_result(result["message"])
