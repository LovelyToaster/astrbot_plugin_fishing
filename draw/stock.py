"""绘制股票对话卡，使用仓库内置中文字体。"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


FONT = Path(__file__).with_name("resource") / "DouyinSansBold.otf"


def draw_stock_card(text, candles=()):
    # 图片用 K 线展示价格轨迹，块字符折线留在文字回退中。
    body = [line for line in text.splitlines() if not line.startswith("近 7 日 ")]
    chart_height = 172 if candles else 0
    image = Image.new("RGB", (720, 94 + len(body) * 42 + chart_height), "#10221f")
    canvas = ImageDraw.Draw(image)
    heading = ImageFont.truetype(str(FONT), 28)
    normal = ImageFont.truetype(str(FONT), 23)
    small = ImageFont.truetype(str(FONT), 17)
    canvas.rounded_rectangle((13, 13, 707, image.height - 13), 21,
                             fill="#172f29", outline="#31574c", width=2)
    title = body[0]
    while canvas.textlength(title, font=heading) > 645 and heading.size > 15:
        heading = ImageFont.truetype(str(FONT), heading.size - 1)
    canvas.text((37, 33), title, font=heading, fill="#f0faf4")
    for index, line in enumerate(body[1:]):
        y = 93 + index * 42
        if index % 2 == 0:
            canvas.rounded_rectangle((31, y-3, 688, y+33), 7, fill="#1e3b34")
        font = small if len(line) > 34 else normal
        while canvas.textlength(line, font=font) > 635 and font.size > 12:
            font = ImageFont.truetype(str(FONT), font.size - 1)
        color = "#a5e5bc" if line.startswith("/") else "#e1f0e8"
        canvas.text((42, y), line, font=font, fill=color)
    if candles:
        top = image.height - 198
        canvas.rounded_rectangle((32, top, 688, top+143), 10, fill="#142a25")
        minimum = min(row[2] for row in candles)
        maximum = max(row[1] for row in candles)

        def to_y(price):
            return top + 123 - 103 * (price-minimum) // max(1,maximum-minimum)

        for index, (open_, high, low, close) in enumerate(candles):
            x = 55 + (index * 610 // max(1,len(candles)-1)) if len(candles)>1 else 360
            color = "#79dba9" if close >= open_ else "#f0a096"
            canvas.line((x,to_y(high),x,to_y(low)),fill=color,width=2)
            start, end = sorted((to_y(open_),to_y(close)))
            canvas.rectangle((x-4,start,x+4,max(start+2,end)),fill=color)
    canvas.text((42, image.height-43), "游戏金币 · 股票行情", font=small, fill="#9cb7ad")
    return image
