import os
import platform
import time
from typing import Any, Dict, List, Optional

from PIL import Image, ImageDraw, ImageFont

from .player_cards import GAP, MARGIN, PlayerCardLayout, avatar_badge
from .styles import COLOR_TEXT_WHITE, load_font


BACKGROUND = "#15172D"
SURFACE = "#232742"
PANEL = "#2C3050"
INK = "#F4F5FF"
MUTED = "#C5CCE4"
GOLD = "#FFD580"
WIN = "#A4EDBE"
LOSS = "#FFC1BE"

SYMBOL_STYLE_MAP = {
    "🐟": ("小鱼", (100, 180, 255)),     # 浅蓝
    "🦀": ("螃蟹", (255, 130, 80)),      # 橙红
    "🐙": ("章鱼", (190, 130, 255)),     # 紫色
    "🦈": ("鲨鱼", (130, 160, 210)),     # 蓝灰
    "🐳": ("鲸鱼", (80, 170, 255)),      # 亮蓝
    "💎": ("宝石", (100, 240, 240)),     # 青色
    "🌟": ("海星", (255, 220, 80)),      # 金色
}

# ---------------------------------------------------------------------------
# Emoji 字体检测与缓存
# ---------------------------------------------------------------------------
_emoji_font_cache: Dict[int, Optional[ImageFont.FreeTypeFont]] = {}


def _detect_emoji_font_paths() -> List[str]:
    """根据操作系统返回候选 emoji 字体路径，系统彩色字体优先，内置字体兜底"""
    paths: List[str] = []
    # 内置字体作为最终兜底（单色但跨平台可用）
    bundled = os.path.join(os.path.dirname(__file__), "resource", "NotoEmoji.ttf")

    system = platform.system()
    if system == "Windows":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        paths.append(os.path.join(windir, "Fonts", "seguiemj.ttf"))       # Segoe UI Emoji (彩色)
    elif system == "Linux":
        paths.extend([
            "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
            "/usr/share/fonts/noto-emoji/NotoColorEmoji.ttf",
            "/usr/share/fonts/google-noto-emoji/NotoColorEmoji.ttf",
            "/usr/share/fonts/truetype/noto/NotoEmoji-Regular.ttf",
            "/usr/share/fonts/noto/NotoEmoji-Regular.ttf",
            "/usr/share/fonts/noto-emoji/NotoEmoji-Regular.ttf",
        ])
    elif system == "Darwin":
        paths.append("/System/Library/Fonts/Apple Color Emoji.ttc")

    # 内置字体始终作为最终兜底
    paths.append(bundled)
    return paths


def _test_emoji_render(font: ImageFont.FreeTypeFont) -> bool:
    """测试字体是否真的能渲染 emoji（非零尺寸且有像素输出）"""
    try:
        test_img = Image.new("RGBA", (120, 120), (0, 0, 0, 0))
        test_draw = ImageDraw.Draw(test_img)
        test_draw.text((10, 10), "🐟", font=font, fill=(255, 255, 255, 255))
        bbox = test_img.getbbox()
        if bbox and (bbox[2] - bbox[0]) > 8 and (bbox[3] - bbox[1]) > 8:
            return True
    except Exception:
        pass
    return False


def _get_emoji_font(size: int) -> Optional[ImageFont.FreeTypeFont]:
    """尝试加载 emoji 字体并缓存，若不可用返回 None"""
    if size in _emoji_font_cache:
        return _emoji_font_cache[size]

    for path in _detect_emoji_font_paths():
        if os.path.exists(path):
            try:
                font = ImageFont.truetype(path, size)
                if _test_emoji_render(font):
                    _emoji_font_cache[size] = font
                    return font
            except Exception:
                continue

    _emoji_font_cache[size] = None
    return None


def _layout(title, subtitle=None, *, avatar=None, nickname=None):
    layout = PlayerCardLayout(background=BACKGROUND, ink=INK, secondary=MUTED, accent=GOLD)
    layout.heading(title, nickname=nickname, subtitle=subtitle, avatar=avatar)
    return layout


def _net_color(net):
    return WIN if net > 0 else LOSS if net < 0 else MUTED


def _summary(layout, net, cost, payout):
    layout.row(
        [("净额", 20, MUTED), (f"{net:+,} 金币", 34, _net_color(net))],
        [(f"花费 {cost:,}", 22, INK), (f"派彩 {payout:,}", 22, INK)],
        fill=PANEL, padding=12, align_right=(1,),
    )


def _symbols(symbols):
    return " · ".join(SYMBOL_STYLE_MAP.get(symbol, (symbol, None))[0] for symbol in symbols)


def _extra(layout, balance, remaining, daily_limit, pool):
    layout.row(
        [(f"余额 {balance:,} 金币", 22, INK), (f"今日剩余 {remaining}/{daily_limit} 次", 20, MUTED)],
        [("累积奖池", 20, MUTED), (f"{pool:,} 金币", 22, GOLD)],
        fill=SURFACE, padding=12, align_right=(1,),
    )


def draw_slot_result(symbols: List[str], tier_name: str, cost: int, payout: int,
                     net: int, match_type: str, match_desc: str,
                     balance: int, remaining: int, daily_limit: int,
                     jackpot_pool: int, jackpot_win: int = 0,
                     is_lucky_hour: bool = False) -> Image.Image:
    layout = _layout("拉杆结算", tier_name)
    _summary(layout, net, cost, payout)
    reel_y = layout.y
    layout.y += 104
    label = "Jackpot 累积奖池" if match_type == "jackpot" else match_desc
    details = [(label, 24, GOLD if match_type in ("jackpot", "mini_jackpot") else INK)]
    if jackpot_win:
        details.append((f"奖池奖励 +{jackpot_win:,} 金币", 22, GOLD))
    if is_lucky_hour:
        details.append(("幸运时段 · 高级符号概率提升", 20, MUTED))
    layout.row(details, fill=SURFACE, padding=12)
    _extra(layout, balance, remaining, daily_limit, jackpot_pool)
    image = layout.finish()
    _draw_reels(image, reel_y, symbols)
    return image


def _draw_reels(image, y, symbols):
    draw = ImageDraw.Draw(image)
    count = max(1, len(symbols))
    width = (image.width - 2 * MARGIN - GAP * (count - 1)) // count
    label_font = load_font(20)
    emoji_font = _get_emoji_font(36)
    for index, symbol in enumerate(symbols):
        x = MARGIN + index * (width + GAP)
        draw.rounded_rectangle((x, y, x + width - 1, y + 91), radius=14, fill=PANEL)
        name, color = SYMBOL_STYLE_MAP.get(symbol, (symbol, COLOR_TEXT_WHITE))
        if emoji_font:
            draw.text((x + width // 2, y + 30), symbol, anchor="mm", font=emoji_font,
                      fill=color, embedded_color=True)
        draw.text((x + width // 2, y + 69 if emoji_font else y + 45),
                  name, font=label_font, fill=color, anchor="mm")


def _result_row(layout, label, result, *, compact=False):
    net = result.get("net", 0)
    symbols = _symbols(result.get("symbols", []))
    identity = [(f"{label}  ·  {symbols}", 19, INK)] if compact else [(label, 19, MUTED), (symbols, 23, INK)]
    figures = [(f"{net:+,} 金币", 23, _net_color(net))]
    if description := result.get("match_desc"):
        if compact:
            figures = [(f"{description}  ·  {net:+,} 金币", 19, _net_color(net))]
        else:
            figures.append((description, 19, MUTED))
    layout.row(identity, figures, align_right=(1,), fill=SURFACE, padding=7 if compact else 10)


def draw_slot_multi_result(results: List[Dict[str, Any]], tier_name: str,
                           total_cost: int, total_payout: int, total_net: int,
                           balance: int, remaining: int, daily_limit: int,
                           jackpot_pool: int) -> Image.Image:
    layout = _layout(f"连转结算 ×{len(results)}", tier_name)
    _summary(layout, total_net, total_cost, total_payout)
    _extra(layout, balance, remaining, daily_limit, jackpot_pool)
    for index, record in enumerate(results, 1):
        _result_row(layout, f"第 {index} 次", record["result"])
    return layout.finish()


def draw_slot_jackpot_info(jackpot_pool: int, lucky_hour_info: str,
                           is_lucky_hour: bool, tiers: Dict[str, Dict]) -> Image.Image:
    layout = _layout("拉杆机累积奖池")
    status = "幸运时段进行中" if is_lucky_hour else "今日幸运时段"
    layout.row([(f"{jackpot_pool:,} 金币", 37, GOLD), (f"{status}  {lucky_hour_info}", 22, INK)],
               fill=PANEL)
    layout.section("档位与中奖概率")
    for key, tier in tiers.items():
        layout.row(
            [(tier.get("name", key), 24, INK), (f"{tier['cost']:,} 金币 / 次", 20, MUTED)],
            [(f"Jackpot  {tier.get('jackpot_chance', '0%')}", 20, GOLD),
             (f"Mini JP  {tier.get('mini_chance', '0%')}", 20, MUTED)],
            align_right=(1,), fill=SURFACE, padding=12,
        )
    return layout.finish()


def draw_slot_history(records: List[Dict], username: str, avatar=None) -> Image.Image:
    layout = _layout("拉杆记录", avatar=avatar_badge(username, avatar), nickname=username)
    if not records:
        layout.row([("暂无拉杆记录", 22, MUTED)], fill=SURFACE)
    for record in reversed(records or []):
        label = f"{record.get('time', '')}  ·  {record.get('tier', '')}".strip(" ·")
        _result_row(layout, label, record, compact=True)
    return layout.finish()


def draw_slot_help(daily_limit: int, tiers_info: Dict,
                   max_multi_spin: int = 10) -> Image.Image:
    layout = _layout("拉杆机帮助")
    layout.row([
        ("三个转轮随机停下，三同和两同按赔率派彩。", 21, INK),
        (f"每天最多 {daily_limit} 次 · 连转最多 {max_multi_spin} 次", 21, MUTED),
        ("每日随机两小时为幸运时段，高级符号概率提升。", 20, MUTED),
    ], fill=PANEL)
    layout.section("符号赔率")
    for name, triple, double in (
        ("海星", 250, 5), ("宝石", 120, 3), ("鲸鱼", 60, 2), ("鲨鱼", 30, 1),
        ("章鱼", 15, 1), ("螃蟹", 8, 1), ("小鱼", 5, 1),
    ):
        layout.row([(name, 22, INK)], [(f"三同 ×{triple}  ·  两同 ×{double}", 21, GOLD)],
                   fill=SURFACE, align_right=(1,), padding=8)
    layout.section("档位")
    for key, tier in (tiers_info or {
        "铜桌": {"cost": 10000}, "银桌": {"cost": 100000},
        "金桌": {"cost": 1000000}, "至尊桌": {"cost": 5000000},
    }).items():
        layout.row([(tier.get("name", key), 22, INK)], [(f"{tier['cost']:,} 金币 / 次", 21, MUTED)],
                   fill=SURFACE, align_right=(1,), padding=8)
    layout.row([("金桌、至尊桌可触发 Jackpot 累积奖池。", 20, GOLD)], fill=PANEL)
    layout.section("指令")
    layout.row([(line, 20, INK) for line in (
        "/拉杆 [档位] · 默认铜桌", "/连转 [档位] [次数]", "/奖池 · /拉杆记录 · /拉杆帮助",
    )], fill=SURFACE)
    return layout.finish()


def save_image_to_temp(image: Image.Image, prefix: str, data_dir: str) -> str:
    """保存图片到临时目录"""
    tmp_dir = os.path.join(data_dir, "tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    filename = f"{prefix}_{int(time.time() * 1000)}.png"
    filepath = os.path.join(tmp_dir, filename)
    image.save(filepath, "PNG", compress_level=2)
    return filepath
