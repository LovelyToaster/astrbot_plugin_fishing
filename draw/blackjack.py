import os
from typing import List

from PIL import Image, ImageDraw

from .player_cards import GAP, MARGIN, PlayerCardLayout
from .styles import load_font


BACKGROUND = "#102725"
SURFACE = "#193832"
HIGHLIGHT = "#25483E"
INK = "#F3FAF6"
MUTED = "#B9D7CA"
GOLD = "#FFE098"
WIN = "#9DE7BE"
LOSS = "#FFC2B6"

CARD_WIDTH = 52
CARD_HEIGHT = 70
CARD_GAP = 8
STATUS = {
    "waiting": "等待", "playing": "进行中", "stood": "已停牌",
    "busted": "爆牌", "blackjack": "黑杰克", "doubled": "已加倍",
}
SUITS = {"♥": "红桃", "♦": "方块", "♣": "梅花", "♠": "黑桃"}


def _table(title):
    layout = PlayerCardLayout(background=BACKGROUND, ink=INK, secondary=MUTED, accent=GOLD)
    layout.heading(title)
    return layout


def _banker_label(nickname):
    return f"庄家 · {nickname}" if nickname else "庄家"


def _cards(layout, hand, hidden_second=False):
    if not hand:
        return
    width = layout.width - 2 * MARGIN
    per_row = (width - 24 + CARD_GAP) // (CARD_WIDTH + CARD_GAP)
    rows = (len(hand) + per_row - 1) // per_row
    height = rows * (CARD_HEIGHT + CARD_GAP) + 16
    strip = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(strip)
    draw.rounded_rectangle((0, 0, width - 1, height - 1), radius=14, fill=SURFACE)
    for index, card in enumerate(hand):
        row, col = divmod(index, per_row)
        x = 12 + col * (CARD_WIDTH + CARD_GAP)
        y = 11 + row * (CARD_HEIGHT + CARD_GAP)
        box = (x, y, x + CARD_WIDTH - 1, y + CARD_HEIGHT - 1)
        if hidden_second and index == 1:
            draw.rounded_rectangle(box, radius=8, fill="#315A74", outline="#83ACBC")
            draw.text((x + CARD_WIDTH // 2, y + CARD_HEIGHT // 2), "暗牌", anchor="mm",
                      font=load_font(17), fill=INK)
            continue
        draw.rounded_rectangle(box, radius=8, fill="#FFFFFF")
        suit = str(card["suit"]).replace("️", "")
        color = "#9E233D" if suit in ("♥", "♦") else "#183343"
        draw.text((x + CARD_WIDTH // 2, y + 23), str(card["rank"]), anchor="mm",
                  font=load_font(26), fill=color)
        suit_label = f"{suit} {SUITS[suit]}" if suit in SUITS else suit
        draw.text((x + CARD_WIDTH // 2, y + 50), suit_label, anchor="mm", font=load_font(14), fill=color)
    layout.images.append((strip, (MARGIN, layout.y)))
    layout.y += height + GAP


def _hand_line(label, value, bet, status):
    parts = [label, f"{value} 点", f"下注 {bet:,}"]
    if status in STATUS:
        parts.append(STATUS[status])
    return "  ·  ".join(parts)


def draw_blackjack_game(dealer_cards: List[dict], players: List[dict],
                        hide_dealer_second: bool = True, banker_nickname: str = None,
                        current_player: str = None, action_hint: str = None) -> Image.Image:
    layout = _table("21 点牌局")
    if current_player:
        lines = [(f"轮到 {current_player} 操作", 26, GOLD)]
        if action_hint:
            lines.append((action_hint, 20, INK))
        layout.row(lines, fill=HIGHLIGHT, padding=12)
    layout.section(_banker_label(banker_nickname))
    if dealer_cards:
        _cards(layout, dealer_cards, hide_dealer_second)
    else:
        layout.row([("等待发牌", 22, MUTED)], fill=SURFACE)
    for player in players:
        flags = [text for key, text in (("is_doubled", "加倍"), ("has_insurance", "已买保险")) if player.get(key)]
        name = player.get("nickname") or "未知玩家"
        layout.section("  ·  ".join([name, *flags]))
        main_line = _hand_line("主手", player.get("value", 0), player.get("bet", 0), player.get("status"))
        layout.row([(main_line, 21, INK)], fill=SURFACE, padding=9)
        _cards(layout, player.get("cards") or [])
        if split := player.get("split_cards"):
            split_line = _hand_line("分牌手", player.get("split_value", 0),
                                    player.get("split_bet", 0), player.get("split_status"))
            layout.row([(split_line, 21, INK)], fill=SURFACE, padding=9)
            _cards(layout, split)
    return layout.finish()


def _profit_color(value):
    return WIN if value > 0 else LOSS if value < 0 else MUTED


def draw_blackjack_result(dealer_cards: List[dict], dealer_value: int,
                          results: List[dict], banker_nickname: str = None,
                          banker_profit: int = None) -> Image.Image:
    layout = _table("21 点结算")
    detail = f"{dealer_value} 点" + (" · 爆牌" if dealer_value > 21 else "")
    figures = [(detail, 26, LOSS if dealer_value > 21 else GOLD)]
    if banker_profit is not None:
        figures.append((f"庄家净额 {banker_profit:+,} 金币", 21, _profit_color(banker_profit)))
    layout.row([(_banker_label(banker_nickname), 23, INK)], figures,
               fill=HIGHLIGHT, align_right=(1,), padding=12)
    _cards(layout, dealer_cards)
    layout.section("玩家结算")
    if not results:
        layout.row([("暂无玩家结算", 22, MUTED)], fill=SURFACE)
    for result in results:
        name = result.get("nickname") or "未知玩家"
        profit = result.get("profit", 0)
        tags = [text for key, text in (("is_doubled", "加倍"), ("is_split_hand", "分牌手")) if result.get(key)]
        identity = [(name, 24, INK)]
        description = _notification_text(result.get("result_text", ""))
        if tags or description:
            identity.append((" · ".join([*tags, *([description] if description else [])]), 20, MUTED))
        layout.row(identity, [(f"{profit:+,} 金币", 24, _profit_color(profit))],
                   fill=SURFACE, align_right=(1,), padding=12)
    return layout.finish()


def _notification_text(text):
    return text.lstrip("🃏📊✅❌🎉🏦💰👤📋⏩💡⏰👥🛡️💥️ ")


def draw_blackjack_notification(message: str) -> Image.Image:
    lines = [line.strip() for line in message.splitlines() if line.strip()]
    if not lines:
        return _table("21 点通知").finish()
    title, *body = lines
    layout = _table(_notification_text(title) or "21 点通知")
    if body:
        layout.row([(_notification_text(line), 23, LOSS if line.startswith("❌") else INK) for line in body],
                   fill=SURFACE, padding=12)
    return layout.finish()


def save_image_to_temp(image: Image.Image, prefix: str, data_dir: str) -> str:
    """保存图片到临时目录"""
    import time
    tmp_dir = os.path.join(data_dir, "tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    filename = f"{prefix}_{int(time.time() * 1000)}.png"
    filepath = os.path.join(tmp_dir, filename)
    image.save(filepath, "PNG", compress_level=2)
    return filepath
