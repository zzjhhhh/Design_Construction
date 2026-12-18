"""配色方案效果图（画图用，不是界面代码）。

为什么要这个：光给一串色号看不出界面好不好看，必须按真实比例摆一遍。
这里用 Pillow 把主界面按 1100×680（和真窗口一样大）画出来，
布局、字号、控件尺寸都照着 ui_main.py 抄，只是配色换成候选方案。

    uv run python tools/theme_preview.py           # 只出对比图
    uv run python tools/theme_preview.py --full     # 外加每套方案的单张全尺寸

产出 docs/img/配色方案-{深色,浅色}.png（2×2 对比）、
启动按钮配色-{深色,浅色}.png（启动按钮四种改法）。
加 --full 还会写 theme-<方案>-<模式>.png，想看某张的细节就开那个。

色值不在这个文件里：统一从项目根的 theme.py 取，界面用的也是那一份。
"""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "img"

W, H = 1100, 680          # 和真窗口一致（逻辑像素）

# ------------------------------ 候选配色 ------------------------------
# 唯一来源是项目根的 theme.py（界面真正用的也是它），效果图和真界面才不会对不上。
# 要改色去 theme.py 改，别在这里加。
sys.path.insert(0, str(ROOT))
from theme import PALETTES  # noqa: E402

THEMES: dict[str, dict] = PALETTES

# ------------------------------ 字体 ------------------------------
F_YH = "C:/Windows/Fonts/msyh.ttc"
F_YHB = "C:/Windows/Fonts/msyhbd.ttc"
F_MONO = "C:/Windows/Fonts/consola.ttf"
F_SYM = "C:/Windows/Fonts/seguisym.ttf"

# 雅黑里没有这几个符号（⚠ ▶ ▾ ⋯ 之类），得借 Segoe UI Symbol 补上，
# 不然画出来是个空方框。真界面上 Tk 自己会回退，所以只有画图时才要管。
SYMBOLS = set("⚠✗✓✔▶▾◀●○◆⋯")


@lru_cache(maxsize=None)
def font(size: int, bold: bool = False, kind: str = "cjk") -> ImageFont.FreeTypeFont:
    path = {"mono": F_MONO, "sym": F_SYM,
            "cjk": F_YHB if bold else F_YH}[kind]
    return ImageFont.truetype(path, size)


def _kind(ch: str) -> str:
    if ch in SYMBOLS:
        return "sym"
    return "mono" if ch.isascii() else "cjk"


def _runs(s: str):
    """按"等宽英文 / 中文 / 符号"切段，产出 (文本, 字体种类)。"""
    run, cur = "", None
    for ch in s:
        k = _kind(ch)
        if k != cur and run:
            yield run, cur
            run = ""
        cur = k
        run += ch
    if run:
        yield run, cur


def mixed_width(d, s: str, size: int, bold: bool = False) -> float:
    return sum(d.textlength(run, font=font(size, bold, k)) for run, k in _runs(s))


def draw_mixed(d, xy, s: str, size: int, fill, bold: bool = False, center: bool = False):
    """画"中文 + 等宽英文 + 符号"混排的一行。

    Consolas 里没有汉字，Pillow 又不像 Tk 那样会自动回退，直接画就是一堆方块。
    所以切段各用各的字体接着排。
    """
    x, y = xy
    if center:
        x -= mixed_width(d, s, size, bold) / 2
    for run, k in _runs(s):
        f = font(size, bold, k)
        d.text((x, y), run, font=f, fill=fill, anchor="lm")
        x += d.textlength(run, font=f)


R8 = 8      # 统一圆角：8
PAD = 14    # 统一内边距


def darken(bg: str, k: float) -> str:
    """整体压暗一档，用来做"不那么跳"的实底。"""
    r, g, b = (int(int(bg[i:i + 2], 16) * k) for i in (1, 3, 5))
    return f"#{r:02x}{g:02x}{b:02x}"


def contrast_fg(bg: str) -> str:
    """底色上该用黑字还是白字：按相对亮度挑，免得深绿配深字看不见。"""
    r, g, b = (int(bg[i:i + 2], 16) / 255 for i in (1, 3, 5))
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return "#101210" if lum > 0.55 else "#ffffff"


def colors(key: str, mode: str, signal: str | None = None) -> dict:
    """取一套色值。signal（启动流程那个按钮）可以单独换，其余不动。"""
    c = dict(THEMES[key][mode])
    c.setdefault("signal", c["ok"])
    if signal:
        c["signal"] = signal
    return c


def rr(d, box, r, fill=None, outline=None, width=1):
    d.rounded_rectangle(box, radius=r, fill=fill, outline=outline, width=width)


def button(d, c, box, label, style="secondary", f=None, size: int = 13):
    """三种按钮：primary(强调色实底) / signal(启动实底) / ghost(只有描边) / secondary(淡底)。"""
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    if style == "primary":
        rr(d, box, R8, fill=c["accent"])
        draw_mixed(d, (cx, cy), label, size, c["on_accent"], center=True)
    elif style == "signal":
        rr(d, box, R8, fill=c["signal"])
        draw_mixed(d, (cx, cy), label, size, contrast_fg(c["signal"]), center=True)
    elif style == "ghost":
        rr(d, box, R8, outline=c["border"], width=1)
        draw_mixed(d, (cx, cy), label, size, c["text"], center=True)
    elif style == "outline":
        # 强调色只做一圈边：既能看出这套方案的颜色，又不跟"启动流程"那个大绿块抢
        rr(d, box, R8, fill=c["surface"], outline=c["accent"], width=1)
        draw_mixed(d, (cx, cy), label, size, c["accent"], center=True)
    else:
        rr(d, box, R8, fill=c["surface2"])
        draw_mixed(d, (cx, cy), label, size, c["text"], center=True)


def section(d, c, box, title):
    """一个面板：只画一层淡色块，不带描边（套框套多了才显丑）。"""
    rr(d, box, 10, fill=c["surface"])
    d.text((box[0] + PAD + 2, box[1] + PAD), title, font=font(14, True), fill=c["text"])


def render(key: str, mode: str, signal: str | None = None) -> Image.Image:
    t = THEMES[key]
    c = colors(key, mode, signal)
    img = Image.new("RGB", (W, H), c["bg"])
    d = ImageDraw.Draw(img)

    # ------------------------------------------------ 顶栏
    d.rectangle((0, 0, W, 54), fill=c["surface"])
    d.line((0, 54, W, 54), fill=c["border"])
    d.text((20, 27), "全自动智能装配平台", font=font(15, True), fill=c["text"], anchor="lm")
    d.text((186, 28), "上位机", font=font(12), fill=c["dim"], anchor="lm")

    rr(d, (300, 15, 420, 39), R8, fill=c["surface2"])
    draw_mixed(d, (312, 27), "COM3  ▾", 13, c["text"])
    button(d, c, (430, 15, 486, 39), "刷新", "ghost")
    button(d, c, (496, 15, 570, 39), "连接", "primary")

    # 状态：圆点 + 文字做成一整颗胶囊，比裸一个 ● 好认
    rr(d, (880, 15, 964, 39), 12, fill=c["surface2"])
    d.ellipse((891, 22, 901, 32), fill=c["bad"])
    d.text((910, 27), "未连接", font=font(12), fill=c["dim"], anchor="lm")
    button(d, c, (976, 15, 1080, 39),
           "主题：" + ("深色" if mode == "dark" else "浅色"), "ghost")

    # ------------------------------------------------ 左：实时画面
    vbox = (12, 64, 656, 494)
    rr(d, vbox, 10, fill=c["surface"])
    d.text((vbox[0] + PAD, 82), "实时画面", font=font(14, True), fill=c["text"], anchor="lm")
    d.text((430, 82), "识别：红 图标 2  +12.3°", font=font(12), fill=c["accent"], anchor="rm")
    button(d, c, (556, 70, 644, 94), "打开相机", "ghost")

    # 视频区：画一块真画面（深底 + 工件 + 十字 + 角度线），和 draw_result 一个意思
    vid = (24, 104, 644, 482)
    rr(d, vid, R8, fill=c["video"])
    cx, cy, half = (vid[0] + vid[2]) // 2, (vid[1] + vid[3]) // 2, 78
    icon = Image.open(ROOT / "templates" / "ICON2.png").convert("RGBA").resize((half * 2, half * 2))
    # 垫一层浅色"工件"底，图标才看得见
    rr(d, (cx - half - 10, cy - half - 10, cx + half + 10, cy + half + 10), 6,
       fill="#c8b49a")
    img.paste(icon, (cx - half, cy - half), icon)
    d.line((cx - 130, cy, cx + 130, cy), fill="#ff5d5d", width=1)
    d.line((cx, cy - 130, cx, cy + 130), fill="#ff5d5d", width=1)
    import math
    a = math.radians(12.3)
    d.line((cx, cy, cx + 110 * math.cos(-a), cy + 110 * math.sin(-a)),
           fill="#5ce08a", width=2)
    d.text((cx + 14, cy - 16), "+12.3°", font=font(12, kind="mono"), fill="#5ce08a")

    # ------------------------------------------------ 右：订单
    obox = (668, 64, 1088, 258)
    section(d, c, obox, "订单")

    d.text((obox[0] + PAD, 126), "颜色", font=font(12), fill=c["dim"], anchor="lm")
    # 单选改成两段式（CTk 里用两个按钮做，选中那个实底）
    rr(d, (740, 112, 856, 140), R8, fill=c["surface2"])
    rr(d, (740, 112, 798, 140), R8, fill=c["accent"])
    d.text((769, 126), "红", font=font(13), fill=c["on_accent"], anchor="mm")
    d.text((827, 126), "蓝", font=font(13), fill=c["dim"], anchor="mm")

    d.text((obox[0] + PAD, 172), "图标", font=font(12), fill=c["dim"], anchor="lm")
    # 图标直接显示模板缩略图，选中那张加一圈强调色 —— 比"1 2 3"三个字好太多
    for i in range(3):
        x0 = 740 + i * 56
        sel = (i == 1)
        rr(d, (x0, 150, x0 + 48, 198), R8,
           fill=c["surface2"],
           outline=c["accent"] if sel else c["border"], width=2 if sel else 1)
        ic = Image.open(ROOT / "templates" / f"ICON{i + 1}.png").convert("RGBA").resize((32, 32))
        img.paste(ic, (x0 + 8, 158), ic)

    button(d, c, (680, 214, 1076, 246), "下发订单", "primary")

    # ------------------------------------------------ 右：点动
    jbox = (668, 266, 1088, 494)
    section(d, c, jbox, "手动点动")
    labels = ["回零", "复位", "滑台 → 2", "滑台 → 3",
              "翻转气缸", "冲压气缸", "旋转气缸", "全部复位"]
    for i, lb in enumerate(labels):
        col, row = i % 2, i // 2
        x0 = 680 + col * 200
        y0 = 298 + row * 37
        button(d, c, (x0, y0, x0 + 192, y0 + 30), lb, "secondary")
    button(d, c, (680, 450, 1076, 484), "▶  启动流程", "signal")

    # ------------------------------------------------ 分隔条
    d.rectangle((12, 500, 1088, 510), fill=c["surface2"])
    draw_mixed(d, (550, 505), "⋯⋯⋯   往上拖放大日志 · 双击复位",
               10, c["dim"], center=True)

    # ------------------------------------------------ 日志
    lbox = (12, 516, 1088, 672)
    rr(d, lbox, 10, fill=c["surface"])
    d.text((lbox[0] + PAD, 532), "事件日志", font=font(13, True), fill=c["text"], anchor="lm")
    button(d, c, (930, 522, 1006, 544), "最大化", "ghost")
    button(d, c, (1016, 522, 1076, 544), "清空", "secondary")
    d.line((lbox[0] + PAD, 554, lbox[2] - PAD, 554), fill=c["border"])

    lines = [
        ("20:04:27.123", "串口已连接 COM3（9600 8N1）", c["text"]),
        ("20:04:28.402", "识别：RED ICON2 +12.3°（颜色得分 0.94 · 图标匹配点 11）", c["dim"]),
        ("20:04:29.870", "指令已发出 ORDER → 已确认", c["ok"]),
        ("20:04:30.117", "⚠ 相机还没回", c["warn"]),
        ("20:04:31.005", "✗ 超时：RESPONSE_TIMEOUT", c["bad"]),
    ]
    for i, (ts, s, col) in enumerate(lines):
        y = 570 + i * 20
        d.text((lbox[0] + PAD, y), ts, font=font(12, kind="mono"), fill=c["dim"], anchor="lm")
        draw_mixed(d, (lbox[0] + PAD + 92, y), s, 12, col)

    return img


def sheet(mode: str, dst: Path) -> None:
    """2×2 对比图：四套方案同屏，标题写方案名。"""
    pad, head = 26, 54
    pw, ph = W, H
    sw = pad * 2 + pw * 2 + pad
    sh = pad * 2 + (ph + head) * 2 + pad
    bgc = "#0b0d0e" if mode == "dark" else "#dde1e5"
    fgc = "#cfd6dd" if mode == "dark" else "#1b2228"
    out = Image.new("RGB", (sw, sh), bgc)
    d = ImageDraw.Draw(out)

    d.text((pad, 26), f"上位机界面 · 四套配色方案（{'深色' if mode == 'dark' else '浅色'}）",
           font=font(22, True), fill=fgc, anchor="lm")

    for n, key in enumerate(("A", "B", "C", "D")):
        x = pad + (n % 2) * (pw + pad)
        y = pad + head + (n // 2) * (ph + head + 10)
        t = THEMES[key]
        d.text((x, y - 30), f"方案 {key} · {t['name']}",
               font=font(18, True), fill=fgc, anchor="lm")
        out.paste(render(key, mode), (x, y))
        d.rectangle((x, y, x + pw - 1, y + ph - 1), outline=fgc)

    dst.parent.mkdir(parents=True, exist_ok=True)
    out.save(dst)
    print(f"写出 {dst.relative_to(ROOT)}  {out.size[0]}×{out.size[1]}")


def signal_strip(mode: str, dst: Path) -> None:
    """只比"启动流程"那个按钮：四套方案 × 四种改法，边上放个下发订做参照。

    单独画这一张，是因为这个按钮是整屏唯一的大色块，换一个颜色整套的气质就变了。
    """
    # 每种改法：名字 + 从色值里算出该用哪个颜色
    variants = [
        ("绿（现在这样）", lambda c: c["ok"]),
        ("绿压暗一档", lambda c: darken(c["ok"], 0.62)),
        ("跟强调色一致", lambda c: c["accent"]),
        ("反白高对比", lambda c: c["text"]),
        ("琥珀/橙", lambda c: c["warn"]),
    ]
    cw, chh, gap, pad, head = 254, 118, 16, 24, 96
    sw = pad * 2 + cw * len(variants) + gap * (len(variants) - 1)
    sh = pad * 2 + head + 4 * (chh + 46)
    bgc = "#0b0d0e" if mode == "dark" else "#dde1e5"
    fgc = "#cfd6dd" if mode == "dark" else "#1b2228"
    out = Image.new("RGB", (sw, sh), bgc)
    d = ImageDraw.Draw(out)

    d.text((pad, 30), f"「启动流程」按钮配色（{'深色' if mode == 'dark' else '浅色'}）",
           font=font(20, True), fill=fgc, anchor="lm")
    for i, (name, _) in enumerate(variants):
        d.text((pad + i * (cw + gap) + cw / 2, 74), name,
               font=font(14, True), fill=fgc, anchor="mm")

    for r, key in enumerate(("A", "B", "C", "D")):
        y = pad + head + r * (chh + 46)
        d.text((pad, y - 18), f"方案 {key} · {THEMES[key]['name']}",
               font=font(15, True), fill=fgc, anchor="lm")
        for i, (_, pick) in enumerate(variants):
            x = pad + i * (cw + gap)
            c = colors(key, mode, pick(colors(key, mode)))
            rr(d, (x, y, x + cw, y + chh), 10, fill=c["surface"])
            # 上面放"下发订单"当参照，看的其实是两个大按钮挨在一起顺不顺眼
            button(d, c, (x + 14, y + 14, x + cw - 14, y + 44), "下发订单", "primary", size=12)
            button(d, c, (x + 14, y + 54, x + cw - 14, y + 92), "▶  启动流程", "signal", size=13)

    dst.parent.mkdir(parents=True, exist_ok=True)
    out.save(dst)
    print(f"写出 {dst.relative_to(ROOT)}  {out.size[0]}×{out.size[1]}")


def main(argv: list[str]) -> int:
    # 默认只出对比图（docs 里用的就是这几张）。想看单张全尺寸加 --full。
    if "--full" in argv:
        for key in THEMES:
            for mode in ("dark", "light"):
                p = OUT / f"theme-{key}-{mode}.png"
                p.parent.mkdir(parents=True, exist_ok=True)
                render(key, mode).save(p)
                print(f"写出 {p.relative_to(ROOT)}")
    sheet("dark", OUT / "配色方案-深色.png")
    sheet("light", OUT / "配色方案-浅色.png")
    signal_strip("dark", OUT / "启动按钮配色-深色.png")
    signal_strip("light", OUT / "启动按钮配色-浅色.png")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
