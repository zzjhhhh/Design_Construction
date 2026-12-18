"""上位机主界面（CustomTkinter）。

布局照任务书图 7 的意思：
    顶部  串口选择 + 连接状态 + 主题切换
    左上  实时画面（相机预览 + 识别结果叠加）
    右上  订单（颜色 / 图标）+ 点动按钮组
    底部  事件日志（可拖动放大、错误标红）

线程模型（重要）：
    串口链路和相机采集都在各自线程里跑，**绝不直接碰任何控件**。
    子线程只往队列 / "最新一帧"里放东西，UI 用 after() 定时取出来更新界面。
    Tk 不是线程安全的，从别的线程改控件会随机崩。
"""

from __future__ import annotations

import queue
import threading
import time
import warnings
from datetime import datetime
from pathlib import Path

import customtkinter as ctk
import tkinter as tk
from tkinter import StringVar
from serial.tools import list_ports

import cv2
from PIL import Image, ImageTk

import proto
import theme
import vision
from camera import CameraError, FfmpegCamera
from comm import LinkError, SerialLink
from theme import BTN_H, BTN_H_BIG, CARD_RADIUS, FONT, FONT_MONO, GAP, PAD, RADIUS, T

BAUD = 9600

CAM_DEVICE = "XW500"      # DirectShow 里的设备名（ffmpeg -list_devices 能看到）
CAM_W, CAM_H, CAM_FPS = 960, 720, 15   # 采集就用这个尺寸，够识别也够预览

# 视频区故意用 PIL 的 PhotoImage 而不是 CTkImage（CTkImage 每帧换一张会被回收，
# 界面直接空白，踩过一次）。代价是 CTk 会警告"不是 CTkImage，HiDPI 不缩放"——
# 我们自己按物理像素缩好了，这条警告没用，屏蔽掉。
warnings.filterwarnings("ignore", message=r".*Given image is not CTkImage.*")

# ------------------------------ 外观配置 ------------------------------
APPEARANCE = "dark"       # 启动时的明暗模式
COLOR_THEME = "blue"      # CTk 自带主题只用来打底，真正显示的颜色都在 theme.py

# 日志文字颜色。Tk 的 tag 不吃 (浅色, 深色) 二元组，只能按当前模式挑一个色，
# 所以切主题时要重新 tag_configure 一遍（见 _apply_log_tags）。
LOG_COLORS = {"error": theme.LOG_ERROR, "warn": theme.LOG_WARN}

# 兜底判级：调用处没显式传 level 时，按文字里的字眼决定颜色。
# 先判错误再判警告，所以"⚠ 故障"这种两边都像的会落到红色。
ERROR_HINTS = ("NAK", "FAULT", "✗", "故障", "失败", "超时", "TIMEOUT",
               "通讯中断", "NOT_HOMED", "BAD_ARG")
WARN_HINTS = ("⚠", "还没回", "没发出去", "没有找到", "没有可用", "未连接")

LOG_DEFAULT_H = 110     # 日志区默认高度（逻辑像素），双击分隔条恢复到这个值
LOG_MIN_H = 60          # 日志区最小高度：再小连两行日志都看不见

# 握把上的提示文字：平时告诉人这里能拖，拉到顶时告诉人往下拖能还原
SPLIT_HINT_NORMAL = "⋯⋯⋯    往上拖放大日志 · 双击复位"
SPLIT_HINT_MAX = "▾    已拉到最大 · 往下拖还原"


class App(ctk.CTk):
    def __init__(self, camera_source: str = "") -> None:
        super().__init__()

        ctk.set_appearance_mode(APPEARANCE)
        ctk.set_default_color_theme(COLOR_THEME)

        self.title("全自动智能装配平台 · 上位机")
        self.geometry("1100x680")
        self.minsize(1000, 660)   # 660 是实测下限：再矮按钮就装不下文字
        self.configure(fg_color=T["bg"])   # 窗口底色不用 CTk 默认的灰，用方案里的 bg

        self.link: SerialLink | None = None
        self._q: queue.Queue[tuple[str, object]] = queue.Queue()
        self._busy = False                 # 防止连点两个动作指令
        self._after_id: str | None = None  # 轮询定时器 id，关窗口时要取消
        self._mode = APPEARANCE            # 当前明暗模式，主题按钮会改它
        self._saved_log_h = LOG_DEFAULT_H  # 拉到顶之前的高度，还原时用
        self._drag_y = 0
        self._drag_h = LOG_DEFAULT_H
        self._drag_max = LOG_DEFAULT_H   # 按下时锁定的上限，见 _split_press
        # 日志区高度是"我们自己记着的"，不是问控件要的：拖动时改的是卡片的外框，
        # 文本框由 grid 自己撑满（改文本框高度会触发 CTk 一整轮重画，很慢）
        self._log_h_px = LOG_DEFAULT_H
        self._log_chrome = None          # 卡片里除文本框以外的高度，第一次摆时量
        self._bottom_block_h = 0         # 底部（分隔条 + 日志卡）占掉的物理高度
        self._dragging = False           # 拖动日志期间：跳过视频刷新
        self._pending_h = None           # 合并触发用的"最新目标高度"
        self._drag_job = None            # 排队中的那次落地
        self._drag_last = 0.0            # 上次落地的时间戳

        self.cam: FfmpegCamera | None = None   # 相机采集对象（拿到帧的唯一来源）
        self._cam_source = camera_source       # 非空 = 从视频文件读（自测用）
        self._video_job: str | None = None     # 预览刷新定时器
        self._last_seq = -1                    # 上一帧的序号，没变就不重画
        self._photo: object | None = None      # 当前显示的 PIL PhotoImage，必须留引用

        # 视觉识别：模板只读一次（ORB 描述符也一起建好），没有模板也能跑（只出颜色和角度）
        self._matcher = vision.IconMatcher.from_dir()
        self._last_res: vision.VisionResult | None = None
        self._frame_i = 0                      # 帧计数，用来隔帧识别
        self._last_log_key: tuple | None = None  # 上次写进日志的识别结果

        self._build_ui()
        self._refresh_ports()
        self.bind("<Configure>", self._on_resize)
        # 内容区自己的大小变化也要重新摆（窗口没动但内容区变了，比如拖动分隔条）
        self.content.bind("<Configure>", self._on_content_resize)
        self._after_id = self.after(50, self._poll_queue)   # UI 唯一的刷新入口
        self.after(200, self._sync_split_hint)              # 布局稳定后再定握把文字

    # ------------------------------------------------------------------ 布局
    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=3)
        self.grid_columnconfigure(1, weight=2)
        self.grid_rowconfigure(1, weight=1)

        self._build_topbar()

        # 内容区（视频 + 订单 + 点动）装在一个「不跟着子控件长」的容器里。
        # 关掉 propagate 是关键：窗口变矮时子控件在容器边界处**被裁掉**，而不是被压扁。
        self.content = ctk.CTkFrame(self, fg_color="transparent")
        self.content.grid(row=1, column=0, columnspan=2, sticky="nsew")
        self.content.grid_propagate(False)

        # 内容区里的两块都用 place 摆（视频 60% / 右列 40%），原因见 _layout_content
        self._build_video()      # 左：实时画面
        self._build_right()      # 右：订单 + 点动
        self._build_splitter()   # 拖动条 + 日志卡：place 在窗口底部，**不进 grid**
        self._build_log()
        self.after_idle(self._relayout_all)   # 布局算完才知道该摆多大

    def _build_splitter(self) -> None:
        """日志区的上边界：连续可拖，一直拖到日志占满窗口；双击复位。

        它和日志卡都不进 grid，位置由 `_layout_bottom()` 用 place 摆。
        原因见那个方法：改 grid 行高会让 Tk 重排整个窗口，拖起来卡。
        """
        self._splitter = ctk.CTkFrame(self, height=12, corner_radius=6,
                                      fg_color=T["surface2"])
        try:
            self._splitter.configure(cursor="sb_v_double_arrow")
        except Exception:
            pass                       # 某些平台不支持，不影响功能

        # 握把上的字是操作提示：平时告诉人这里能拖，最大化后告诉人往下拖能还原
        self._grip = ctk.CTkLabel(self._splitter, text=SPLIT_HINT_NORMAL, height=10,
                                  font=(FONT_MONO, 10), text_color=T["dim"],
                                  cursor="sb_v_double_arrow")
        self._grip.grid(row=0, column=0)
        self._splitter.grid_columnconfigure(0, weight=1)

        # 握把是独立的 Label，压在分隔条中间——Tk 的事件不会从子控件冒泡到父控件，
        # 只绑父控件的话，正好点在握把上就完全没反应（很像"拖不动"）。
        # 所以两个都要绑。
        for w in (self._splitter, self._grip):
            w.bind("<Button-1>", self._split_press)
            w.bind("<B1-Motion>", self._split_drag)
            w.bind("<ButtonRelease-1>", self._split_release)
            w.bind("<Double-Button-1>", self._split_reset)

    def _split_press(self, event: object) -> None:
        self._drag_y = event.y_root                     # type: ignore[attr-defined]
        self._drag_h = self._log_h()
        self._dragging = True
        # 上限在按下这一刻定下来：一次手势里窗口不会变大小，
        # 而拖动过程中每一步都重算的话，某一步量到的高度不对就会把上限压小，
        # 日志从此卡在半路再也拖不上去（自检里偶发过）
        self._drag_max = self._log_max()

    def _split_drag(self, event: object) -> None:
        # 往上拖 → y_root 变小 → dy 为正 → 日志变高
        dy = self._drag_y - event.y_root                # type: ignore[attr-defined]
        limit = max(LOG_MIN_H, self._drag_max)
        self._pending_h = int(round(max(LOG_MIN_H, min(limit, self._drag_h + dy))))

        # 合并触发：鼠标一秒能报 60~120 次位置，而挪一次要 ~20ms。
        # 真按次做的话事件会越堆越多，手感是"滞后 + 卡"。
        # 所以最快每 16ms 落地一次，中间来的只记最新值。
        if self._drag_job is not None:
            return
        wait = 0.016 - (time.perf_counter() - self._drag_last)
        if wait <= 0:
            self._apply_drag_h()
        else:
            self._drag_job = self.after(max(1, int(wait * 1000)), self._apply_drag_h)

    def _apply_drag_h(self) -> None:
        """把记下来的目标高度真正落到界面上（只挪底部两块，不碰内容区）。"""
        self._drag_job = None
        self._drag_last = time.perf_counter()
        h = self._pending_h
        if h is None or h == self._log_h_px:
            return
        self._log_h_px = h
        # 只动"分隔条 + 日志卡"这两块，加上内容区重新摆一次。
        # 关键是不碰 grid：以前改 grid 行高，Tk 会把**整个窗口**重排一遍，
        # 一步 55ms，拖动时鼠标事件越堆越多 —— 那就是"卡顿 + 闪屏"的来源。
        # 现在一步 ~22ms，实测 45fps 上下，跟手。
        self._layout_bottom()
        self._layout_content()
        # 提示文字只是改字符串，不碰布局，可以每步跟着变（拖到顶时立刻显示"往下拖还原"）
        self._sync_split_hint()

    def _split_release(self, event: object | None = None) -> None:
        if self._drag_job is not None:
            try:
                self.after_cancel(self._drag_job)
            except Exception:
                pass
            self._drag_job = None
        self._apply_drag_h()        # 把最后一次位置补上
        self._dragging = False
        self._layout_content()      # 松手后再把内容区摆到最终大小
        self._sync_split_hint()

    def _split_reset(self, event: object | None = None) -> None:
        # 直接给默认高度，不夹 _log_max()：万一内容区某一瞬间被量成 0，
        # 夹一下就会把日志永久卡在最小值上（自检里偶发过一次）
        self._set_log_h(LOG_DEFAULT_H)

    # ------------------------------------------------------------------ 日志高度
    def _scale(self) -> float:
        """当前窗口缩放（150% 就是 1.5）。"""
        try:
            return ctk.ScalingTracker.get_window_scaling(self) or 1.0
        except Exception:
            return 1.0

    def _log_h(self) -> int:
        """日志文本框的目标高度（逻辑像素）。

        不再问 `log_box.cget("height")` —— 拖动时我们根本不改文本框的 height，
        而是改它外面那张卡片的 place 高度，让文本框自己撑满。
        """
        return int(self._log_h_px)

    def _content_h(self) -> float:
        """内容区里**看得见**的高度（逻辑像素）。日志盖上来多少，它就少多少。"""
        if not self.content.winfo_ismapped():
            return 0.0
        visible = self.content.winfo_height() - self._bottom_block_h
        return max(0.0, visible / self._scale())

    def _log_max(self) -> int:
        """日志能拖到的最大高度 = 当前日志高度 + 内容区还能让出的全部高度。

        内容区没有"最低高度"，可以一路让到 0 —— 那一刻日志正好占满窗口，
        和「最大化」按钮的终态完全一样。所以这两个操作只是同一件事的两种手势。

        注意单位：winfo_height() 是**物理**像素（150% 缩放要除 1.5），
        日志高度是**逻辑**像素，混着用会算出 1.5 倍的上限。
        """
        return max(LOG_MIN_H, int(round(self._log_h() + self._content_h())))

    def _set_log_h(self, h: int) -> None:
        h = max(LOG_MIN_H, h)
        if h != self._log_h_px:
            self._log_h_px = h
            self._layout_bottom()
        self._layout_content()
        self._sync_split_hint()

    def _layout_bottom(self) -> None:
        """把分隔条和日志卡片摆到窗口底部。

        这两块**不进 grid**，就是拖动能变快的关键：
            改 grid 行高的代价 = Tk 把整个窗口重新排一遍，实测一步 55 ms，
            拖动时鼠标每秒 60 次事件，队列直接堆住 —— 表现出来就是"卡顿 + 闪屏"。
            用 place 只动这两块，一步 15 ms 左右，跟手。
        代价是内容区不再被"挤矮"，而是被日志卡**盖住**。看上去是一样的，
        差别是拖动过程中视频不跟着缩放（松手才缩放），反而更稳。
        """
        W, H = self.winfo_width(), self.winfo_height()
        if W < 40 or H < 40:
            return

        if self._log_chrome is None:
            # 卡片里除文本框以外的那点高度（标题栏 + 上下内边距），第一次量一次就够
            self.update_idletasks()
            self._log_chrome = max(0.0, (self.log_card.winfo_reqheight()
                                         - self.log_box.winfo_reqheight()) / self._scale())

        s = self._scale()
        gap = int(GAP * s)
        split_h = int(12 * s)
        card_h = int(round((self._log_h_px + self._log_chrome) * s))
        card_y = H - gap - card_h
        split_y = card_y - gap // 2 - split_h

        tk.Frame.place(self._splitter, x=gap, y=split_y,
                       width=W - 2 * gap, height=split_h)
        tk.Frame.place(self.log_card, x=gap, y=card_y,
                       width=W - 2 * gap, height=card_h)
        self._bottom_block_h = H - split_y

    def _relayout_all(self) -> None:
        """重摆整个界面：底部两块 + 内容区两块。窗口尺寸变了就走这里。"""
        self._layout_bottom()
        self._layout_content()
        self._sync_split_hint()

    def _layout_content(self) -> None:
        """摆好内容区的两块：左边视频（60%），右边订单+点动（40%）。

        两块都用 place，不用 grid —— 原因：grid 会把控件**压矮**，里面的按钮行
        跟着缩，挤成一堆。place 给的是固定高度，超出部分被边界整齐切掉。
        高度按"看得见的部分"算：日志卡盖住多少，这里就少多少。
        """
        cw = self.content.winfo_width()
        ch = self.content.winfo_height() - self._bottom_block_h
        if cw < 40 or ch < 2:
            return

        # 边距和间距都用 GAP，左右两边一样宽 —— 之前是手写 10/4/14，看着会偏
        # （单位是**物理**像素：这里走 tk.Frame.place，不走 CTk 的缩放封装）
        left = GAP
        vw = int((cw - 2 * left - GAP) * 0.6)
        rw = cw - 2 * left - GAP - vw
        hmax = max(80, ch - 2 * left)

        # 左：视频区，占 60%，高度跟着内容区走（它会跟着一起变矮）
        tk.Frame.place(self.video_box, x=left, y=left, width=vw, height=hmax)

        # 右：订单 + 点动，高度至少保住它自己的请求高度，多了才拉伸
        need = self.right_box.winfo_reqheight()
        tk.Frame.place(self.right_box, x=left + vw + GAP, y=left, width=rw,
                       height=max(need, hmax))

    def _sync_split_hint(self) -> None:
        """按"有没有拉到顶"更新握把提示和按钮文字。

        不能只看内容区高度：窗口刚建好、或切主题那一瞬间，内容区的高度会临时变成 0，
        那样会被误判成"已拉到最大"。真拉到顶时日志高度一定**变大**了，
        所以再加一条：日志高度得比默认值高。
        """
        at_max = self._content_h() < 2 and self._log_h() > self._saved_log_h
        grip = SPLIT_HINT_MAX if at_max else SPLIT_HINT_NORMAL
        btn = "还原" if at_max else "最大化"
        if self._grip.cget("text") != grip:
            self._grip.configure(text=grip)
        if self.btn_log_max.cget("text") != btn:
            self.btn_log_max.configure(text=btn)

    def _on_content_resize(self, event: object | None = None) -> None:
        """内容区大小一变就重新摆两块面板。

        少了这一步会出事：窗口刚显示时内容区还没算出真实高度，
        这时摆一遍会按"最小高度"摆，之后若不重摆，视频区就一直只有 80px 高。
        """
        size = (self.content.winfo_width(), self.content.winfo_height())
        if size != getattr(self, "_last_content_size", None):
            self._last_content_size = size
            self._layout_content()

    def _on_resize(self, event: object) -> None:
        if getattr(event, "widget", None) is not self:
            return
        # 窗口变矮时日志可能顶到顶栏，兜一下
        limit = self._log_max()
        if self._log_h_px > limit:
            self._log_h_px = max(LOG_MIN_H, limit)
        self._relayout_all()

    def _toggle_log_max(self) -> None:
        """日志标题栏那个按钮：一键拉到顶 / 回到上次的高度。

        和拖动是同一个机制，只是它把"拉到顶"做成一键。
        """
        if self._content_h() < 2:                  # 已经在顶上 → 还原
            # 上限兜一下：内容区被量成 0 时 _log_max() 会退化，别把日志缩回去
            self._set_log_h(min(self._saved_log_h, max(LOG_DEFAULT_H, self._log_max())))
        else:
            self._saved_log_h = self._log_h()
            self._set_log_h(self._log_max())

    # ------------------------------------------------------------------ 顶栏
    def _build_topbar(self) -> None:
        bar = ctk.CTkFrame(self, height=54, corner_radius=0, fg_color=T["surface"])
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        bar.grid_columnconfigure(5, weight=1)      # 第 5 列是弹性空白

        ctk.CTkLabel(bar, text="全自动智能装配平台", font=(FONT, 15, "bold"),
                     text_color=T["text"]).grid(row=0, column=0, padx=(20, 8), pady=12)
        ctk.CTkLabel(bar, text="上位机", font=(FONT, 11),
                     text_color=T["dim"]).grid(row=0, column=1, padx=(0, 24))

        self.port_var = StringVar(value="")
        self.port_menu = ctk.CTkOptionMenu(
            bar, variable=self.port_var, values=["—"], width=150, height=30,
            corner_radius=RADIUS, font=(FONT, 12),
            fg_color=T["surface2"], button_color=T["surface2"],
            button_hover_color=T["border"], text_color=T["text"],
            dropdown_fg_color=T["surface"], dropdown_text_color=T["text"],
            dropdown_hover_color=T["surface2"])
        self.port_menu.grid(row=0, column=2, padx=(0, 8))

        # 按钮分四级：实底（连接）/ 描边（刷新、主题）/ 淡底（点动、清空）/ 反白（启动流程）
        ctk.CTkButton(bar, text="刷新", width=60, height=30, corner_radius=RADIUS,
                      fg_color="transparent", border_width=1, border_color=T["border"],
                      text_color=T["text"], hover_color=T["surface2"], font=(FONT, 12),
                      command=self._refresh_ports).grid(row=0, column=3, padx=4)

        self.btn_connect = ctk.CTkButton(
            bar, text="连接", width=76, height=30, corner_radius=RADIUS,
            fg_color=T["accent"], hover_color=T["accent_hover"],
            text_color=T["on_accent"], font=(FONT, 12),
            command=self._toggle_connect)
        self.btn_connect.grid(row=0, column=4, padx=4)

        # 状态做成一整颗胶囊：只有一个 ● 太难看出是"断了"还是"没连"
        pill = ctk.CTkFrame(bar, corner_radius=14, fg_color=T["surface2"])
        pill.grid(row=0, column=6, sticky="e", padx=(0, 10))
        self.lamp = ctk.CTkLabel(pill, text="●", width=14, font=(FONT_MONO, 12),
                                 text_color=T["dim"])
        self.lamp.grid(row=0, column=0, padx=(10, 0), pady=5)
        self.state_text = ctk.CTkLabel(pill, text="未连接", width=64, anchor="w",
                                       font=(FONT, 12), text_color=T["dim"])
        self.state_text.grid(row=0, column=1, padx=(2, 12), pady=5)

        # 答题/投屏时现场切明暗：投影仪上深色容易发灰，点一下就能换浅色
        self.btn_theme = ctk.CTkButton(
            bar, text=self._theme_label(), width=100, height=30, corner_radius=RADIUS,
            fg_color="transparent", border_width=1, border_color=T["border"],
            text_color=T["text"], hover_color=T["surface2"], font=(FONT, 12),
            command=self._toggle_theme)
        self.btn_theme.grid(row=0, column=7, padx=(0, 20))

        # 底边压一条 1px 细线：比整块加深或用圆角框干净
        ctk.CTkFrame(bar, height=1, corner_radius=0, fg_color=T["border"]).place(
            relx=0, rely=1.0, relwidth=1, anchor="sw")

    # ------------------------------------------------------------------ 视频区
    def _build_video(self) -> None:
        # 只有一层淡色面板，不再套"外框 + 内框 + 描边"
        box = ctk.CTkFrame(self.content, corner_radius=CARD_RADIUS, fg_color=T["surface"])
        self.video_box = box
        box.grid_rowconfigure(1, weight=1)
        box.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(box, text="实时画面", anchor="w", font=(FONT, 14, "bold"),
                     text_color=T["text"]).grid(
            row=0, column=0, sticky="w", padx=(PAD, 6), pady=(10, 6))

        # 识别结果放标题栏右侧，不额外占纵向空间（窗口高度本来就紧）
        self.detect_text = ctk.CTkLabel(box, text="识别：—", anchor="e",
                                        font=(FONT, 12), text_color=T["accent"])
        self.detect_text.grid(row=0, column=1, sticky="e", padx=(6, 10), pady=(10, 6))

        self.btn_cam = ctk.CTkButton(
            box, text="打开相机", width=88, height=26, corner_radius=RADIUS,
            fg_color="transparent", border_width=1, border_color=T["border"],
            text_color=T["text"], hover_color=T["surface2"], font=(FONT, 12),
            command=self._toggle_camera)
        self.btn_cam.grid(row=0, column=2, sticky="e", padx=(0, PAD), pady=(10, 6))

        self.video = ctk.CTkLabel(
            box,
            text="（相机未接入）\n\n识别结果将显示在这里",
            fg_color=T["video"],
            corner_radius=RADIUS,
            text_color=T["dim"],
            font=(FONT, 14),
        )
        self.video.grid(row=1, column=0, columnspan=3, sticky="nsew",
                        padx=PAD, pady=(0, PAD))

    # ------------------------------------------------------------------ 相机
    def _toggle_camera(self) -> None:
        if self.cam is not None:
            self._close_camera()
            return

        self.btn_cam.configure(state="disabled", text="启动中…")
        self._set_video_text(f"正在打开相机 {CAM_DEVICE}…\n\n（首次启动 ffmpeg 要 1 秒左右）")

        def work() -> None:
            try:
                cam = FfmpegCamera(device=CAM_DEVICE, width=CAM_W, height=CAM_H,
                                   fps=CAM_FPS, source=self._cam_source)
                cam.start()
                self._q.put(("cam_ready", cam))
            except (CameraError, OSError) as exc:
                self._q.put(("cam_failed", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def _on_cam_ready(self, cam: FfmpegCamera) -> None:
        self.cam = cam
        self._last_seq = -1
        self._frame_i = 0
        self._last_res = None
        self.btn_cam.configure(state="normal", text="关闭相机")
        src = "视频文件" if self._cam_source else f"相机 {CAM_DEVICE}"
        self._log(f"相机已打开（{src}，{CAM_W}×{CAM_H}@{CAM_FPS}）")
        self._video_loop()

    def _on_cam_failed(self, msg: str) -> None:
        self.cam = None
        self.btn_cam.configure(state="normal", text="打开相机")
        self._set_video_text("相机打不开\n\n" + msg[:120])
        self._log(f"相机打不开：{msg}", "error")

    def _close_camera(self) -> None:
        if self._video_job is not None:
            try:
                self.after_cancel(self._video_job)
            except Exception:
                pass
            self._video_job = None
        cam, self.cam = self.cam, None
        if cam is not None:
            frames = cam.frames
            cam.stop()
            self._log(f"相机已关闭（这次共拿到 {frames} 帧）")
        self._clear_video_image()
        self.video.configure(text="（相机未接入）\n\n识别结果将显示在这里")
        self.detect_text.configure(text="识别：—")
        if hasattr(self, "btn_cam"):
            self.btn_cam.configure(state="normal", text="打开相机")

    def _video_loop(self) -> None:
        """每隔 ~66ms 取一次最新帧画到界面上（≈15fps，够看）。

        这里只做三件事：取帧 → 识别 → 画。识别在隔帧做（7.5 次/秒），
        单帧 5ms 左右，完全不影响界面。
        """
        self._video_job = None
        cam = self.cam
        if cam is None:
            return

        seq, frame = cam.take()
        if frame is not None and seq != self._last_seq:
            self._last_seq = seq
            # 拖动日志时这一帧不画：视频区正在被日志卡盖住，画了也看不见，
            # 还要跟布局抢那十几毫秒。松手后自然接上。
            if self._dragging:
                pass
            else:
                self._frame_i += 1
                res = self._last_res
                if self._frame_i % 2 == 1:
                    res = vision.analyze(frame, self._matcher)
                    self._last_res = res
                    self._update_detect_text(res)
                self._show_frame(frame, res)

        if cam.error:                      # 中途断了（拔线、被别的程序抢走）
            self._log(f"相机中断：{cam.error.strip().splitlines()[-1][:120]}", "error")
            self._close_camera()
            return

        try:
            self._video_job = self.after(66, self._video_loop)
        except Exception:
            self._video_job = None

    def _update_detect_text(self, res: "vision.VisionResult") -> None:
        """把识别结果显示在标题栏，并在结果变化时记一条日志。"""
        if not res.ok:
            self.detect_text.configure(text="识别：—")
            return
        color_cn = {"RED": "红", "BLUE": "蓝"}.get(res.color, res.color)
        icon_cn = res.icon.replace("ICON", "图标") if res.icon else "图标?"
        self.detect_text.configure(text=f"识别：{color_cn} {icon_cn} {res.angle:+.1f}°")

        # 只在结果真的变了才写日志，否则每秒一条会刷屏
        key = (res.color, res.icon, round(res.angle / 3))
        if key != self._last_log_key:
            self._last_log_key = key
            self._log(f"识别：{res.color} {res.icon} {res.angle:+.1f}°　"
                      f"（颜色得分 {res.color_score:.2f} · 图标匹配点 {int(res.icon_score)}"
                      f"，比第二名多 {int(res.icon_margin)}）")

    def _show_frame(self, frame: "cv2.Mat",
                    res: "vision.VisionResult | None" = None) -> None:
        """把一帧 BGR 画到视频区。按控件当前大小等比缩放，不拉伸变形。

        注意单位：这里直接按**物理像素**缩放，因为下面用的是 PIL 的 PhotoImage（1:1 出图）。
        如果按逻辑像素缩，150% 缩放的屏幕上图会显得只有三分之二大。
        """
        avail_w = max(160, self.video.winfo_width() - 16)
        avail_h = max(120, self.video.winfo_height() - 16)

        if res is not None and res.ok:
            frame = vision.draw_result(frame, res)     # 叠上十字、角度线、文字

        fh, fw = frame.shape[:2]
        k = min(avail_w / fw, avail_h / fh)
        size = (max(1, int(fw * k)), max(1, int(fh * k)))

        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        img = Image.fromarray(rgb).resize(size, Image.BILINEAR)
        # 用 PIL 的 PhotoImage 而不是 CTkImage：每帧换一张，必须自己留住引用，
        # 否则 Tk 图会被回收掉，界面上就成空白（报 pyimageN doesn't exist）
        self._photo = ImageTk.PhotoImage(img)
        self.video.configure(image=self._photo, text="")
        # CTkLabel 挂上图以后，内部的 tk.Label 会缩成图片本身大小，然后被摆在偏右的位置。
        # 这里把它重新摆回正中，画面才是居中的（不然看着像贴在右边）。
        try:
            self.video._label.place(relx=0.5, rely=0.5, anchor="center")
        except Exception:
            pass

    def _clear_video_image(self) -> None:
        """把视频区恢复成文字占位。

        坑：CTkLabel 只给 image=None 是不够的 —— 它内部的 tk.Label 还挂着那张图，
        图被回收后再改文字就会报 "pyimageN doesn't exist"。所以要手动清底层 label。
        """
        self.video.configure(image=None)
        try:
            self.video._label.configure(image="")
        except Exception:
            pass
        self._photo = None

    # ------------------------------------------------------------------ 右列
    def _build_right(self) -> None:
        right = ctk.CTkFrame(self.content, fg_color="transparent")
        self.right_box = right
        right.grid_columnconfigure(0, weight=1)   # 位置由 _layout_content() 摆

        # ---------------- 订单 ----------------
        order = ctk.CTkFrame(right, corner_radius=CARD_RADIUS, fg_color=T["surface"])
        order.grid(row=0, column=0, sticky="ew", pady=(0, GAP))
        order.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(order, text="订单", anchor="w", font=(FONT, 14, "bold"),
                     text_color=T["text"]).grid(
            row=0, column=0, columnspan=3, sticky="w", padx=(PAD, 0), pady=(8, 6))

        # 颜色：两段式开关。单选钮那个小圆点是上世纪的控件，这里不需要
        ctk.CTkLabel(order, text="颜色", anchor="w", width=34, font=(FONT, 12),
                     text_color=T["dim"]).grid(
            row=1, column=0, sticky="w", padx=(PAD, 8), pady=3)

        seg = ctk.CTkFrame(order, corner_radius=RADIUS, fg_color=T["surface2"])
        seg.grid(row=1, column=1, columnspan=2, sticky="w", pady=3)
        self._color_btns: dict[str, ctk.CTkButton] = {}
        self.color_var = StringVar(value="RED")
        for i, (label, val) in enumerate((("红", "RED"), ("蓝", "BLUE"))):
            btn = ctk.CTkButton(seg, text=label, width=52, height=26,
                                corner_radius=RADIUS - 2, font=(FONT, 12),
                                command=lambda v=val: self._pick_color(v))
            btn.grid(row=0, column=i, padx=3, pady=3)
            self._color_btns[val] = btn

        # 图标：直接显示模板缩略图。"1 2 3" 三个字谁也认不出对应哪个刻花
        ctk.CTkLabel(order, text="图标", anchor="w", width=34, font=(FONT, 12),
                     text_color=T["dim"]).grid(
            row=2, column=0, sticky="w", padx=(PAD, 8), pady=(4, 2))

        cards = ctk.CTkFrame(order, fg_color="transparent")
        cards.grid(row=2, column=1, columnspan=2, sticky="w", pady=(4, 2))
        self._icon_btns: dict[str, ctk.CTkButton] = {}
        self._thumbs: list[ctk.CTkImage] = []      # 留住引用，不然图会被回收
        self.icon_var = StringVar(value="ICON1")
        for i in range(3):
            name = f"ICON{i + 1}"
            thumb = self._load_thumb(name)
            btn = ctk.CTkButton(
                cards, text="" if thumb else str(i + 1), image=thumb,
                width=46, height=46, corner_radius=RADIUS, font=(FONT, 13),
                fg_color=T["surface2"], hover_color=T["border"], border_width=1,
                border_color=T["border"], command=lambda n=name: self._pick_icon(n))
            btn.grid(row=0, column=i, padx=(0, 8))
            self._icon_btns[name] = btn

        ctk.CTkButton(order, text="下发订单", height=32, corner_radius=RADIUS,
                      font=(FONT, 13), fg_color=T["accent"],
                      hover_color=T["accent_hover"], text_color=T["on_accent"],
                      command=self._send_order).grid(
            row=3, column=0, columnspan=3, sticky="ew", padx=PAD, pady=(8, 10))

        self._pick_color(self.color_var.get())
        self._pick_icon(self.icon_var.get())

        # ---------------- 点动 ----------------
        jog = ctk.CTkFrame(right, corner_radius=CARD_RADIUS, fg_color=T["surface"])
        jog.grid(row=1, column=0, sticky="nsew")
        jog.grid_columnconfigure((0, 1), weight=1)
        # 四个按钮行平分高度：加 uniform 保证四行高度**完全相等**，
        # 不然小数像素分配会让最后一行差 1~2 px，肉眼能看出来
        for r in range(1, 5):
            jog.grid_rowconfigure(r, weight=1, uniform="btnrow")
        right.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(jog, text="手动点动", anchor="w", font=(FONT, 14, "bold"),
                     text_color=T["text"]).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=(PAD, 0), pady=(8, 6))

        btns = [
            ("回零", lambda: self._send("HOME")),
            ("复位", lambda: self._send("RESET")),
            ("滑台 → 位置2", lambda: self._send("MOV", 1200, 400)),
            ("滑台 → 位置3", lambda: self._send("MOV", 1500, 400)),
            ("翻转气缸", lambda: self._send("CYL", "FLIP", 1)),
            ("冲压气缸", lambda: self._send("CYL", "PUNCH", 1)),
            ("旋转气缸", lambda: self._send("CYL", "ROT", 1)),
            ("全部复位", lambda: self._send("CYL", "FLIP", 0)),
        ]
        for i, (text, cmd) in enumerate(btns):
            # sticky 只给 "ew"：高度由 height 固定，不跟着行拉伸，
            # 这样八个按钮高度必然一致（拉伸的话最后一行会差 1~2 px）
            ctk.CTkButton(jog, text=text, height=BTN_H, corner_radius=RADIUS,
                          font=(FONT, 12), fg_color=T["surface2"],
                          hover_color=T["border"], text_color=T["text"],
                          command=cmd).grid(
                row=1 + i // 2, column=i % 2, sticky="ew", padx=6, pady=2)

        # 启动流程：反白实底。整屏最重的一个按钮，靠对比抢眼，不靠颜色
        ctk.CTkButton(jog, text="▶  启动流程", height=BTN_H_BIG,
                      corner_radius=RADIUS, font=(FONT, 14, "bold"),
                      fg_color=T["signal"], hover_color=T["signal_hover"],
                      text_color=T["on_signal"],
                      command=lambda: self._send("START")).grid(
            row=5, column=0, columnspan=2, sticky="ew", padx=PAD, pady=(8, 10))

    def _load_thumb(self, name: str) -> "ctk.CTkImage | None":
        """把模板图标做成 32px 的缩略图。没有模板就返回 None（按钮退回显示数字）。

        模板是"白底 + 深色刻花"，白底贴在深色面板上会变成一块块白方块，
        所以要把白底抠成透明、线条换成当前明暗下看得清的颜色：
        浅色模式用深墨，深色模式用浅墨。两个版本一起交给 CTkImage。
        """
        path = Path(__file__).parent / "templates" / f"{name}.png"
        if not path.exists():
            return None
        try:
            src = Image.open(path).convert("L")
        except Exception:
            return None

        alpha = Image.eval(src, lambda v: 255 - v)   # 越白越透明，线越黑越实

        def inked(rgb: tuple[int, int, int]) -> Image.Image:
            layer = Image.new("RGBA", src.size, rgb + (255,))
            layer.putalpha(alpha)
            return layer

        thumb = ctk.CTkImage(light_image=inked((20, 26, 32)),      # 浅色底上用深墨
                             dark_image=inked((205, 214, 224)),    # 深色底上用浅墨
                             size=(32, 32))
        self._thumbs.append(thumb)
        return thumb

    def _pick_color(self, val: str) -> None:
        """选颜色：选中的那个实底强调色，没选的是透明的。"""
        self.color_var.set(val)
        for key, btn in self._color_btns.items():
            on = key == val
            btn.configure(
                fg_color=T["accent"] if on else "transparent",
                hover_color=T["accent_hover"] if on else T["border"],
                text_color=T["on_accent"] if on else T["dim"])

    def _pick_icon(self, name: str) -> None:
        """选图标：选中的那张加一圈强调色描边。"""
        self.icon_var.set(name)
        for key, btn in self._icon_btns.items():
            on = key == name
            btn.configure(border_width=2 if on else 1,
                          border_color=T["accent"] if on else T["border"])

    # ------------------------------------------------------------------ 日志区
    def _build_log(self) -> None:
        # 这张卡片不进 grid，位置由 _layout_bottom() 用 place 摆
        box = ctk.CTkFrame(self, corner_radius=CARD_RADIUS, fg_color=T["surface"])
        self.log_card = box
        box.grid_columnconfigure(0, weight=1)

        head = ctk.CTkFrame(box, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=PAD, pady=(10, 6))
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text="事件日志", anchor="w", font=(FONT, 13, "bold"),
                     text_color=T["text"]).grid(row=0, column=0, sticky="w")

        self.btn_log_max = ctk.CTkButton(
            head, text="最大化", width=72, height=26, corner_radius=RADIUS,
            fg_color="transparent", border_width=1, border_color=T["border"],
            text_color=T["text"], hover_color=T["surface2"], font=(FONT, 12),
            command=self._toggle_log_max)
        self.btn_log_max.grid(row=0, column=1, padx=(0, 8))

        ctk.CTkButton(head, text="清空", width=60, height=26, corner_radius=RADIUS,
                      fg_color=T["surface2"], hover_color=T["border"],
                      text_color=T["text"], font=(FONT, 12),
                      command=self._clear_log).grid(row=0, column=2)

        self.log_box = ctk.CTkTextbox(
            box, height=LOG_DEFAULT_H, font=(FONT_MONO, 12), corner_radius=RADIUS,
            fg_color=T["surface2"], text_color=T["dim"], border_width=0,
            scrollbar_button_color=T["border"],
            scrollbar_button_hover_color=T["dim"])
        self.log_box.grid(row=1, column=0, sticky="nsew", padx=PAD, pady=(0, PAD))
        box.grid_rowconfigure(1, weight=1)   # 最大化时让日志纵向填满
        self._apply_log_tags()               # 先配好"错误/警告"两种颜色
        self.log_box.configure(state="disabled")

    def _clear_log(self) -> None:
        """清空日志。

        坑：文本框平时是 disabled（防止手滑改内容），而 Tk 在 disabled 状态下
        delete 是**空操作** —— 直接绑 delete 到按钮上，点了没有任何反应。
        必须先放开、删掉、再关回去。（这个是拍截图时发现的）
        """
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _log(self, text: str, level: str = "") -> None:
        """往日志里加一行。level 不传就按文字自己判（错误红、警告黄）。

        注意：这里直接操作 `log_box._textbox`（底下的 tk.Text），
        因为 CTk 那层包装没有完整暴露 tag 接口，而给某一行上色必须用 tag。
        """
        level = level or self._log_level(text)
        stamp = datetime.now().strftime("%H:%M:%S.%f")[:-3]
        box = self.log_box._textbox
        box.configure(state="normal")
        # 用 end-1c 而不是 end：Text 末尾那个换行让 "end" 已经落到下一行了，
        # 拿它当起点会给出一段零长度的 tag，颜色就上不去（踩过）。
        start = box.index("end-1c")
        box.insert("end", f"{stamp}  {text}\n")
        if level != "info":
            box.tag_add(level, start, f"{start} lineend")
        box.see("end")
        box.configure(state="disabled")

    @staticmethod
    def _log_level(text: str) -> str:
        if any(k in text for k in ERROR_HINTS):
            return "error"
        if any(k in text for k in WARN_HINTS):
            return "warn"
        return "info"

    def _apply_log_tags(self) -> None:
        """给日志配颜色。

        Tk 的 tag 不吃 (浅色, 深色) 二元组，只能按当前模式挑一个色，
        所以切主题时要再调一次 —— 好在已经打了 tag 的旧行会跟着一起变色。
        """
        box = self.log_box._textbox
        for level, colors in LOG_COLORS.items():
            box.tag_configure(level, foreground=colors[self._mode])

    # ------------------------------------------------------------------ 主题
    def _theme_label(self) -> str:
        return f"主题：{'深色' if self._mode == 'dark' else '浅色'}"

    def _toggle_theme(self) -> None:
        """现场切换明暗。

        theme.py 里的色值都是 (浅色, 深色) 二元组，CTk 会自己挑，所以
        大多数控件不用管；只有走 Tk 原生接口的那几处要手动重刷 —— 日志的 tag。
        """
        self._mode = "light" if self._mode == "dark" else "dark"
        ctk.set_appearance_mode(self._mode)
        self.btn_theme.configure(text=self._theme_label())
        self._apply_log_tags()          # 日志的红/黄也要跟着换一套色

    # ------------------------------------------------------------------ 串口
    def _refresh_ports(self) -> None:
        ports = [p.device for p in list_ports.comports()]
        self.port_menu.configure(values=ports or ["—"])
        if ports:
            self.port_var.set(ports[0])
            self._log(f"发现串口: {', '.join(ports)}")
        else:
            self.port_var.set("—")
            self._log("没有找到串口")

    def _toggle_connect(self) -> None:
        if self.link is not None:
            self._disconnect()
            return
        port = self.port_var.get()
        if not port or port == "—":
            self._log("没有可用的串口", "warn")
            return

        self.btn_connect.configure(state="disabled", text="连接中…")
        threading.Thread(target=self._connect_worker, args=(port,), daemon=True).start()

    def _connect_worker(self, port: str) -> None:
        """子线程：打开串口 + 握手。全程不碰控件。"""
        try:
            link = SerialLink(port, BAUD)
            link.on_state = lambda s: self._q.put(("state", s))
            link.on_frame = lambda f: self._q.put(("frame", f))
            link.open()
        except (LinkError, OSError) as exc:
            self._q.put(("log", f"连接失败: {exc}"))
            self._q.put(("connect_failed", None))
            return
        self._q.put(("connected", (port, link)))

    def _disconnect(self) -> None:
        link, self.link = self.link, None
        if link is not None:
            try:
                link.close()
            except Exception:
                pass
        self.btn_connect.configure(state="normal", text="连接")
        self._set_state("idle")
        self._log("已断开")

    # ------------------------------------------------------------------ 发送
    def _send_order(self) -> None:
        self._send("ORDER", self.color_var.get(), self.icon_var.get())

    def _send(self, op: str, *args: object) -> None:
        if self.link is None or self.link.state != "online":
            self._log("未连接，指令没发出去", "warn")
            return
        if self._busy:
            self._log("上一条指令还没回，等等", "warn")
            return

        self._busy = True
        self._log(f"→ {op}" + (f" {','.join(str(a) for a in args)}" if args else ""))

        def work() -> None:
            try:
                self.link.send(op, *args)          # 最多等 3 次 × 500ms
            except LinkError as exc:
                self._q.put(("log", f"✗ {exc}"))
            finally:
                self._q.put(("done", None))

        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ 刷新
    def _poll_queue(self) -> None:
        try:
            while True:
                kind, payload = self._q.get_nowait()
                if kind == "frame":
                    self._on_frame(payload)      # type: ignore[arg-type]
                elif kind == "state":
                    self._set_state(str(payload))
                elif kind == "log":
                    self._log(str(payload))
                elif kind == "done":
                    self._busy = False
                elif kind == "cam_ready":
                    self._on_cam_ready(payload)     # type: ignore[arg-type]
                elif kind == "cam_failed":
                    self._on_cam_failed(str(payload))
                elif kind == "connected":
                    port, link = payload            # type: ignore[misc]
                    self.link = link
                    self.btn_connect.configure(state="normal", text="断开")
                    self._set_state("online")
                    self._log(f"已连接 {port}")
                elif kind == "connect_failed":
                    self.btn_connect.configure(state="normal", text="连接")
                    self._set_state("offline")
        except queue.Empty:
            pass
        finally:
            if self.winfo_exists():
                self._after_id = self.after(50, self._poll_queue)

    def _on_frame(self, f: proto.Frame) -> None:
        """收到板子的上报。事件都从队列来，这里已经是 UI 线程了。"""
        # 拒绝应答（NAK）和故障上报都算"要看一眼"的行，标红
        bad = f.kind == "NAK" or f.op == "FAULT"
        self._log(f"← {str(f)}", "error" if bad else "")

        if f.kind == "EVT":
            if f.op == "CYCLE_DONE":
                self._set_video_text("流程完成 ✓")
            elif f.op == "FAULT":
                self._log(f"⚠ 故障: {' '.join(f.args)}", "error")
        elif f.kind == "STS":
            homed = f.args[1] if len(f.args) > 1 else "0"
            self._log(f"   状态: {f.op}  位置={f.args[0]}  "
                      f"{'已回零' if homed == '1' else '未回零'}")

    def _set_state(self, state: str) -> None:
        colors = {"online": T["ok"], "offline": T["bad"], "idle": T["dim"]}
        texts = {"online": "已连接", "offline": "通讯中断", "idle": "未连接"}
        self.lamp.configure(text_color=colors.get(state, T["dim"]))
        # 连上了就把胶囊里的字提亮，一眼能看出状态变了
        self.state_text.configure(text=texts.get(state, state),
                                  text_color=T["text"] if state == "online" else T["dim"])

    def _set_video_text(self, text: str) -> None:
        self._clear_video_image()      # 先清图，不然改文字会撞上已回收的 Tk 图
        self.video.configure(text=text)

    # ------------------------------------------------------------------ 关闭
    def destroy(self) -> None:
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        if self.cam is not None:              # 相机线程也要收掉，不然 ffmpeg 会残留
            try:
                self.cam.stop()
            except Exception:
                pass
            self.cam = None
        if self.link is not None:
            try:
                self.link.close()
            except Exception:
                pass
        super().destroy()
