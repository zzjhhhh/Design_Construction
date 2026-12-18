"""重拍文档里的界面截图（docs/img 下面那几张）。

改完界面就跑一遍，文档里的图和真界面就不会对不上。

    uv run python tools/doc_shots.py

拍五张：
    界面默认布局.png      深色、日志默认高度、带一帧识别结果
    日志拖到中间.png      日志拖到 320
    日志拉到最大.png      一键最大化
    日志配色-深色.png     日志区局部，红/黄/正常三种颜色
    日志配色-浅色.png     同上，切到浅色

视频区那帧是**伪造**的：画一块红色工件贴上 ICON2，再走真的
vision.analyze + draw_result —— 没接相机也能截出带识别叠加的图。
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import ImageGrab

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "img"
sys.path.insert(0, str(ROOT))

import vision  # noqa: E402
from ui_main import App  # noqa: E402

LOG_CROP = 0.74      # "日志配色"两张图从窗口高度的 74% 往下裁


def synth_frame() -> np.ndarray:
    """造一张假画面：深灰台面上放一块红色工件，工件上印着 ICON2。"""
    frame = np.full((720, 960, 3), 30, np.uint8)
    cv2.rectangle(frame, (70, 70), (890, 650), (52, 50, 48), -1)     # 台面
    cv2.rectangle(frame, (300, 190), (660, 550), (44, 44, 205), -1)  # 红色工件
    icon = cv2.imread(str(ROOT / "templates" / "ICON2.png"), cv2.IMREAD_GRAYSCALE)
    icon = cv2.resize(icon, (260, 260))
    frame[240:500, 350:610] = cv2.cvtColor(icon, cv2.COLOR_GRAY2BGR)
    return frame


def main() -> None:
    app = App()
    app.attributes("-topmost", True)
    app.lift()

    def shot(name: str, crop: bool = False) -> None:
        app.update_idletasks()
        x, y = app.winfo_rootx(), app.winfo_rooty()
        w, h = app.winfo_width(), app.winfo_height()
        img = ImageGrab.grab(bbox=(x, y, x + w, y + h))
        if crop:
            img = img.crop((0, int(h * LOG_CROP), w, h))
        img.save(OUT / f"{name}.png")
        print("写出", name, img.size)

    def feed_frame() -> None:
        frame = synth_frame()
        res = vision.analyze(frame, app._matcher)
        print("识别结果:", res.ok, res.color, res.icon,
              f"{res.angle:+.1f}°" if res.ok else res.reason)
        app._last_res = res
        app._show_frame(frame, res)
        if res.ok:
            app._update_detect_text(res)

    def demo_log() -> None:
        # 清掉启动时那几行，只留 5 行示例：刚好放得下，不会滚成半行
        app._clear_log()
        app._log("→ ORDER RED,ICON2")
        app._log("← ACK,007,ORDER")
        app._log("⚠ 相机还没回第一帧")
        app._log("✗ 超时：RESPONSE_TIMEOUT", "error")

    def s1() -> None:
        demo_log()
        feed_frame()

    def s2() -> None:
        shot("界面默认布局")
        shot("日志配色-深色", crop=True)

    def s3() -> None:
        app._set_log_h(320)
        app.update_idletasks()   # 先让布局生效，否则视频区还是老尺寸
        feed_frame()             # 视频区变矮了，重新画一帧，不然图还是老尺寸被裁一半

    def s4() -> None:
        shot("日志拖到中间")

    def s5() -> None:
        app._toggle_log_max()      # 一键拉到顶

    def s6() -> None:
        shot("日志拉到最大")
        app._toggle_log_max()      # 还原
        app._split_reset()         # 再回到 110，后面要按默认高度裁

    def s7() -> None:
        app._toggle_theme()        # 切浅色

    def s8() -> None:
        shot("日志配色-浅色", crop=True)
        app.destroy()

    steps = [s1, s2, s3, s4, s5, s6, s7, s8]

    def run(i: int = 0) -> None:
        if i < len(steps):
            steps[i]()
            app.after(350, lambda: run(i + 1))

    app.after(1200, run)
    app.mainloop()


if __name__ == "__main__":
    main()
