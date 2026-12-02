import re

from PIL import ImageDraw

from .player_cards import MARGIN, PlayerCardLayout
from .styles import load_font


BACKGROUND = "#101F21"
SURFACE = "#172C30"
INK = "#F0FAF4"
MUTED = "#AECAC8"
UP = "#8EE7BE"
DOWN = "#FFC0B3"
GRID = "#365354"
QUOTE = re.compile(r"([A-Z0-9]+) {2,}(.+?) {2,}([0-9,]+) {2,}([+-][0-9.]+%)")


def draw_stock_card(text, candles=None):
    # 文本回退保留块字符走势，图片使用小时 K 线。
    body = [line for line in text.splitlines() if line and not line.startswith("近 7 日 ")]
    heading, *details = body or ["股票行情"]
    quotes = [match for line in details if (match := QUOTE.fullmatch(line))]
    layout = PlayerCardLayout(width=680, background=BACKGROUND, ink=INK, secondary=MUTED, accent=UP)
    quote_heading = heading.startswith("股市 ·")
    title = "股票行情" if quote_heading else heading
    single_quote = len(quotes) == 1 and candles is not None
    if single_quote:
        title = f"{quotes[0][2]} · {quotes[0][1]}"
    details.sort(key=lambda line: line.startswith("下次更新 "))
    layout.heading(title, subtitle=heading[len("股市 · "):] if quote_heading else None)

    for line in details:
        if match := QUOTE.fullmatch(line):
            symbol, name, price, change = match.groups()
            direction = float(change[:-1])
            color = UP if direction > 0 else DOWN if direction < 0 else MUTED
            change_text = f"今日 {change}"
            labels = [] if single_quote else [(f"{symbol} · {name}", 22, INK)]
            layout.row([*labels, (change_text, 22, color)],
                       [(f"{price} 金币", 24, INK)], fill=SURFACE, align_right=(1,), padding=11)
        elif line.startswith("开盘 ") and candles is not None:
            layout.row([(line, 21, MUTED)], fill=SURFACE, padding=11)
        else:
            color = UP if line.startswith("/") else INK if line.startswith("FSX ") else MUTED
            layout.row([(line, 25 if line.startswith("FSX ") else 21, color)], fill=SURFACE, padding=11)
    if candles:
        layout.section(f"近 {len(candles)} 根小时 K 线")
        chart_y = layout.y
        layout.y += 208
    elif candles is not None:
        layout.row([("暂无小时行情", 22, MUTED)], fill=SURFACE, padding=11)
    image = layout.finish("计价单位为游戏金币" if quote_heading else None)
    if candles:
        _draw_chart(image, chart_y, candles)
    return image


def _draw_chart(image, y, candles):
    draw = ImageDraw.Draw(image)
    label_font = load_font(17)
    draw.rounded_rectangle((MARGIN, y, image.width - MARGIN, y + 195), 14, fill=SURFACE)
    minimum = min(row[2] for row in candles)
    maximum = max(row[1] for row in candles)
    decimals = (maximum, (minimum + maximum) // 2, minimum) if minimum != maximum else (minimum,)
    end = image.width - MARGIN - 16
    label_width = max(draw.textlength(f"{price:,}", font=label_font) for price in decimals)
    start = min(MARGIN + 27 + int(label_width), end - 60)
    top, bottom = y + 18, y + 143

    def ordinate(price):
        if maximum == minimum:
            return (top + bottom) // 2
        return bottom - (bottom - top) * (price - minimum) // (maximum - minimum)

    for price in dict.fromkeys(decimals):
        price_y = ordinate(price)
        draw.text((start - 10, price_y), f"{price:,}", anchor="rm", font=label_font, fill=MUTED)
        draw.line((start, price_y, end, price_y), fill=GRID, width=1)
    half_width = min(5, max(1, (end - start - 20) // max(3, len(candles) * 3)))
    for index, (opening, high, low, close) in enumerate(candles):
        x = (start + end) // 2 if len(candles) == 1 else start + 8 + (end - start - 16) * index // (len(candles) - 1)
        color = UP if close > opening else DOWN if close < opening else MUTED
        draw.line((x, ordinate(high), x, ordinate(low)), fill=color, width=2)
        first, last = sorted((ordinate(opening), ordinate(close)))
        if close == opening:
            draw.line((x - half_width, first, x + half_width, first), fill=color, width=2)
        else:
            draw.rectangle((x - half_width, first, x + half_width, max(first + 3, last)),
                           outline=color, fill=SURFACE if close > opening else color, width=2)
    draw.text((MARGIN + 16, y + 163), "从旧到新  ·  空心上涨  ·  实心下跌  ·  横线持平",
              font=label_font, fill=MUTED)
