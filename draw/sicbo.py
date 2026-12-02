import os
from typing import Any, Dict, List

from PIL import Image, ImageDraw

from .player_cards import ALERT, GAP, GOLD, INK, MARGIN, POSITIVE, SECONDARY, PlayerCardLayout
from .styles import load_font


DICE_TINT = "#F6EAD5"


def _card(title, subtitle=None):
    layout = PlayerCardLayout(accent=GOLD)
    layout.heading(title, subtitle=subtitle)
    return layout


def draw_sicbo_game_start(countdown_seconds: int, banker_nickname: str = None) -> Image.Image:
    layout = _card("骰宝开局", f"庄家 · {banker_nickname}" if banker_nickname else None)
    layout.row([("下注倒计时", 21, GOLD), (f"{countdown_seconds} 秒", 38, INK)], fill=DICE_TINT)
    layout.row([
        ("大小单双 1:1  ·  豹子 1:24", 24, INK),
        ("指定点数按出现次数计赔率。", 20, SECONDARY),
        ("发送 /骰宝赔率 查看各类下注的赔率。", 20, SECONDARY),
    ])
    return layout.finish()


def draw_sicbo_bet_confirmation(bet_type: str, amount: int, username: str) -> Image.Image:
    layout = _card("下注成功", username)
    layout.row([(bet_type, 24, GOLD), (f"{int(amount):,} 金币", 34, INK)], fill=DICE_TINT)
    return layout.finish()


def draw_sicbo_bet_merged(bet_type: str, current_amount: int, original_amount: int,
                          new_total: int, username: str) -> Image.Image:
    layout = _card("下注成功 · 已合并", username)
    layout.row([(bet_type, 24, GOLD), (f"合计 {int(new_total):,} 金币", 32, INK),
                (f"原下注 {int(original_amount):,}  ·  本次追加 {int(current_amount):,}", 22, SECONDARY)],
               fill=DICE_TINT)
    return layout.finish()


def _amount_row(layout, label, amount):
    layout.row([(label, 23, INK)], [(f"{int(amount):,} 金币", 23, INK)],
               align_right=(1,), padding=10)


def draw_sicbo_status(game_data: Dict[str, Any]) -> Image.Image:
    layout = _card("骰宝状态")
    time_left = game_data.get("remaining_time", 0)
    total = int(game_data.get("total_amount", 0))
    bets = game_data.get("total_bets", 0)
    layout.row(
        [("剩余时间", 20, GOLD), (f"{time_left} 秒", 30, INK)],
        [(f"总下注 {bets} 笔", 20, SECONDARY), (f"{total:,} 金币", 24, INK)],
        fill=DICE_TINT, align_right=(1,), padding=12,
    )
    active_bets = [(kind, info) for kind, info in (game_data.get("bets") or {}).items() if info.get("count", 0) > 0]
    if not active_bets:
        layout.row([("暂无下注", 22, SECONDARY)])
    for kind, info in active_bets:
        _amount_row(layout, f"{kind} · {info['count']} 笔", info.get("amount", 0))
    return layout.finish()


def draw_sicbo_result(dice1: int, dice2: int, dice3: int, results: List[Dict],
                      player_results: List[Dict]) -> Image.Image:
    layout = _card("骰宝开奖")
    dice = (dice1, dice2, dice3)
    total = sum(dice)
    if dice1 == dice2 == dice3:
        label = "豹子 · 大小单双全输"
    else:
        size = "大" if total >= 11 else "小"
        parity = "单" if total % 2 else "双"
        label = f"{size} · {parity}"
    layout.row([(f"总点数 {total}", 31, INK), (label, 24, GOLD)], fill=DICE_TINT, padding=12)
    dice_y = layout.y
    layout.y += 110

    groups = {
        "盈利": [row for row in player_results if row["profit"] > 0],
        "亏损": [row for row in player_results if row["profit"] < 0],
        "持平": [row for row in player_results if row["profit"] == 0],
    }
    if not player_results:
        layout.row([("本局无人下注", 22, SECONDARY)])
    for heading, players in groups.items():
        if not players:
            continue
        layout.section(f"{heading} · {len(players)} 人")
        for row in players[:8]:
            profit = int(row["profit"])
            color = POSITIVE if profit > 0 else ALERT if profit < 0 else SECONDARY
            layout.row([(row["username"], 23, INK)], [(f"{profit:+,} 金币", 24, color)],
                       align_right=(1,), padding=10)
        if len(players) > 8:
            layout.row([(f"另有 {len(players) - 8} 人", 20, SECONDARY)], padding=9)
    image = layout.finish()
    _draw_dice(image, dice_y, dice)
    return image


def _draw_dice(image, y, dice):
    draw = ImageDraw.Draw(image)
    width = (image.width - 2 * MARGIN - 2 * GAP) // 3
    patterns = {
        1: ((0, 0),), 2: ((-1, -1), (1, 1)),
        3: ((-1, -1), (0, 0), (1, 1)), 4: ((-1, -1), (-1, 1), (1, -1), (1, 1)),
        5: ((-1, -1), (-1, 1), (0, 0), (1, -1), (1, 1)),
        6: ((-1, -1), (-1, 0), (-1, 1), (1, -1), (1, 0), (1, 1)),
    }
    for index, die in enumerate(dice):
        x = MARGIN + index * (width + GAP)
        draw.rounded_rectangle((x, y, x + width - 1, y + 96), radius=14, fill=DICE_TINT)
        left = x + (width - 58) // 2
        draw.rounded_rectangle((left, y + 8, left + 58, y + 66), radius=11, fill="white")
        for dx, dy in patterns.get(die, ()):
            cx, cy = left + 29 + dx * 16, y + 37 + dy * 16
            draw.ellipse((cx - 4, cy - 4, cx + 4, cy + 4), fill=INK)
        draw.text((x + width // 2, y + 81), str(die), anchor="mm", font=load_font(20), fill=GOLD)


def draw_sicbo_user_bets(user_bets: List[Dict], username: str) -> Image.Image:
    layout = _card("我的下注", username)
    total = sum(bet.get("amount", 0) for bet in user_bets)
    layout.row([(f"共 {len(user_bets)} 笔", 21, GOLD), (f"{int(total):,} 金币", 32, INK)], fill=DICE_TINT)
    if not user_bets:
        layout.row([("你还没有下注", 22, SECONDARY)])
    for bet in user_bets:
        _amount_row(layout, bet.get("bet_type", "未知"), bet.get("amount", 0))
    return layout.finish()


def draw_sicbo_countdown_setting(seconds: int, admin_name: str) -> Image.Image:
    layout = _card("骰宝倒计时已更新", f"管理员 · {admin_name}")
    layout.row([("新倒计时", 21, GOLD), (f"{seconds} 秒", 34, INK)], fill=DICE_TINT)
    return layout.finish()


def save_image_to_temp(image: Image.Image, filename: str, data_dir: str) -> str:
    """将图片保存到临时目录并返回路径"""
    temp_dir = os.path.join(data_dir, "temp_images")
    os.makedirs(temp_dir, exist_ok=True)
    
    # 使用时间戳确保文件名唯一
    import time
    timestamp = int(time.time() * 1000)
    image_path = os.path.join(temp_dir, f"{filename}_{timestamp}.png")
    
    image.save(image_path, "PNG", compress_level=2)
    return image_path


def draw_sicbo_help(countdown_seconds: int) -> Image.Image:
    layout = _card("骰宝帮助")
    for heading, lines in (
        ("游戏流程", (
            "发送 /开庄 开启游戏。",
            f"在 {countdown_seconds} 秒内下注，倒计时结束后自动开奖。",
        )),
        ("下注指令", (
            "大小单双 · /鸭大 金额、/鸭小 金额、/鸭单 金额、/鸭双 金额",
            "豹子 · /鸭豹子 金额",
            "指定点数 · /鸭一点 金额 至 /鸭六点 金额",
            "总点数 · /鸭4点 金额 至 /鸭17点 金额",
        )),
        ("查看或设置", (
            "/骰宝状态 · /我的下注 · /骰宝赔率",
            "/骰宝倒计时 [秒数] · 管理员设置",
        )),
    ):
        layout.section(heading)
        layout.row([(line, 21, INK) for line in lines], padding=12)
    layout.row([("出现豹子时，大小单双全输。", 22, ALERT),
                ("金额支持中文数字，例如 10万。", 20, SECONDARY)], fill=DICE_TINT)
    return layout.finish()


def draw_sicbo_odds() -> Image.Image:
    layout = _card("骰宝赔率")
    for heading, lines in (
        ("大小单双 · 1:1", ("大 11–17 点  ·  小 4–10 点", "单为奇数，双为偶数。")),
        ("豹子 · 1:24", ("三枚骰子点数相同。",)),
        ("指定点数", ("命中 1 枚为 1:1 · 2 枚为 1:2 · 3 枚为 1:3",)),
    ):
        layout.section(heading)
        layout.row([(line, 22, INK) for line in lines], padding=12)
    layout.section("总点数赔率")
    for value, odds in enumerate((50, 18, 14, 12, 8, 6, 6), 4):
        layout.row(
            [(f"{value} 点  ·  1:{odds}", 22, INK)],
            [(f"{21 - value} 点  ·  1:{odds}", 22, INK)],
            align_right=(1,), padding=8,
        )
    layout.row([("出现豹子时，大小单双全输。", 22, ALERT),
                ("表内为净赔率，本金另计。", 20, SECONDARY)], fill=DICE_TINT)
    return layout.finish()
