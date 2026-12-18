"""配色与尺寸：界面里只写语义名，不写死色号。

为什么单独一个模块：
    1. 换方案只改 SCHEME 一行；切明暗只改 mode，控件代码一个字不用动。
    2. tools/theme_preview.py 画效果图也从这里取色 —— 图和真界面不会对不上。

用法：
    from theme import T, PAD, GAP
    ctk.CTkFrame(..., fg_color=T["surface"])      # T 里是 (浅色, 深色) 二元组
CTk 会按当前明暗模式自己挑一个，所以切主题时大部分控件不用手动重刷。
只有 Tk 原生那几处（日志 tag、视频底色、状态灯）要手动改，见 ui_main 的 _toggle_theme。
"""

from __future__ import annotations

# 当前方案。可选 A / B / C / D，见下方 PALETTES。
SCHEME = "A"

# ------------------------------ 尺寸（统一，别再各处随手写） ------------------------------
PAD = 14          # 面板内边距
GAP = 12          # 面板之间、控件之间的间距
RADIUS = 8        # 统一圆角
CARD_RADIUS = 10  # 面板圆角
BTN_H = 28        # 常规按钮高度（点动那八颗）
BTN_H_BIG = 34    # 「启动流程」

FONT = "Microsoft YaHei"
FONT_MONO = "Consolas"

# ------------------------------ 四套方案 ------------------------------
# 每套都有明暗两版。语义名：
#   bg        窗口底            surface   面板            surface2  淡底（按钮/输入框）
#   border    描边              text      正文            dim       次要文字
#   accent    强调（主按钮/选中） accent_hover / on_accent
#   signal    启动流程按钮       signal_hover / on_signal   ← 单独一项，可以每套各定各的
#   ok/warn/bad  成功/警告/错误  video     视频区底色
PALETTES: dict[str, dict] = {
    "A": {
        "name": "石墨 · 天蓝",
        "note": "中性冷灰，只用一个蓝当强调色。最稳，像商用仪器。",
        "dark": {
            "bg": "#15181c", "surface": "#1c2026", "surface2": "#242a31",
            "border": "#2f3742", "text": "#e7ebf0", "dim": "#97a2af",
            "accent": "#2f9bff", "accent_hover": "#1f7fe0", "on_accent": "#ffffff",
            # 启动流程：反白（正文色当底）。四套里都成立，也不会和强调色抢。
            "signal": "#e7ebf0", "signal_hover": "#ffffff", "on_signal": "#141a20",
            "ok": "#33c47a", "warn": "#e5a13a", "bad": "#ff6b6b",
            "video": "#0e1114",
        },
        "light": {
            "bg": "#f1f3f6", "surface": "#ffffff", "surface2": "#e9edf2",
            "border": "#d6dce4", "text": "#141a20", "dim": "#5a6672",
            "accent": "#1f76d2", "accent_hover": "#1966b8", "on_accent": "#ffffff",
            "signal": "#1f2320", "signal_hover": "#000000", "on_signal": "#ffffff",
            "ok": "#12805a", "warn": "#9a5b00", "bad": "#c0392b",
            "video": "#e3e7ec",
        },
    },
    "B": {
        "name": "深青 · 松石",
        "note": "墨绿底 + 青绿强调。机械感强，答辩时不容易和别人撞。",
        "dark": {
            "bg": "#0f1618", "surface": "#162123", "surface2": "#1e2c2f",
            "border": "#2c3d40", "text": "#e3ecec", "dim": "#8ba1a2",
            "accent": "#2dd4bf", "accent_hover": "#14b8a6", "on_accent": "#062522",
            # 启动流程：绿压暗一档，和青绿强调分得开（原色会撞）
            "signal": "#2e894f", "signal_hover": "#359e5b", "on_signal": "#ffffff",
            "ok": "#4ade80", "warn": "#e3b341", "bad": "#f87171",
            "video": "#0a1011",
        },
        "light": {
            "bg": "#f0f5f4", "surface": "#ffffff", "surface2": "#e5eeec",
            "border": "#cfddd9", "text": "#10201d", "dim": "#4f6663",
            "accent": "#0d9488", "accent_hover": "#0f766e", "on_accent": "#ffffff",
            "signal": "#0d4f26", "signal_hover": "#0f5b2c", "on_signal": "#ffffff",
            "ok": "#15803d", "warn": "#8a6100", "bad": "#b3382a",
            "video": "#dfe9e7",
        },
    },
    "C": {
        "name": "暖灰 · 铜橙",
        "note": "暖中性底 + 铜色。老式台式仪器的味道，看着不那么\"软件\"。",
        "dark": {
            "bg": "#191614", "surface": "#221e1a", "surface2": "#2b2621",
            "border": "#3a332b", "text": "#efe8df", "dim": "#a89c8c",
            "accent": "#d98a3d", "accent_hover": "#c1762f", "on_accent": "#241505",
            # 铜橙配亮绿像圣诞树，压暗一档好很多
            "signal": "#36704c", "signal_hover": "#3e8158", "on_signal": "#ffffff",
            "ok": "#57b47a", "warn": "#d8b24a", "bad": "#e2604f",
            "video": "#120f0c",
        },
        "light": {
            "bg": "#f6f3ee", "surface": "#fffdfa", "surface2": "#efe9e0",
            "border": "#ded5c8", "text": "#201a14", "dim": "#6b5f52",
            "accent": "#b4621f", "accent_hover": "#9c5318", "on_accent": "#ffffff",
            "signal": "#1d4c31", "signal_hover": "#215838", "on_signal": "#ffffff",
            "ok": "#2f7a4f", "warn": "#8a5a00", "bad": "#b3382a",
            "video": "#e8e2d8",
        },
    },
    "D": {
        "name": "纸白 · 单色信号",
        "note": "黑白灰为主，只留一个绿给\"启动\"。最干净，投影最清楚。",
        "dark": {
            "bg": "#111312", "surface": "#1a1d1b", "surface2": "#232724",
            "border": "#333835", "text": "#e9ece8", "dim": "#98a095",
            "accent": "#e9ece8", "accent_hover": "#c9cec6", "on_accent": "#141715",
            # 这套整屏只有这一个彩色，绿是它的招牌，别压暗
            "signal": "#46b06a", "signal_hover": "#52c578", "on_signal": "#101210",
            "ok": "#46b06a", "warn": "#cfa03c", "bad": "#ff6f61",
            "video": "#0b0d0c",
        },
        "light": {
            "bg": "#f4f5f3", "surface": "#ffffff", "surface2": "#eceee9",
            "border": "#d8dcd4", "text": "#171a16", "dim": "#5f665c",
            "accent": "#1f2320", "accent_hover": "#000000", "on_accent": "#ffffff",
            "signal": "#2f8f4e", "signal_hover": "#37a45a", "on_signal": "#ffffff",
            "ok": "#2f8f4e", "warn": "#a06a00", "bad": "#c0392b",
            "video": "#e9ebe6",
        },
    },
}

MODES = ("light", "dark")


def tokens(scheme: str = SCHEME) -> dict[str, tuple[str, str]]:
    """把某个方案摊成 {名字: (浅色, 深色)}，正好是 CTk 要的格式。"""
    p = PALETTES[scheme]
    keys = p["light"].keys()
    return {k: (p["light"][k], p["dark"][k]) for k in keys}


# 界面里直接 from theme import T
T = tokens()

# Tk 原生控件（日志 tag、状态灯）不吃二元组，只能按当前模式取一个值
LOG_ERROR = {"light": PALETTES[SCHEME]["light"]["bad"],
             "dark": PALETTES[SCHEME]["dark"]["bad"]}
LOG_WARN = {"light": PALETTES[SCHEME]["light"]["warn"],
            "dark": PALETTES[SCHEME]["dark"]["warn"]}
