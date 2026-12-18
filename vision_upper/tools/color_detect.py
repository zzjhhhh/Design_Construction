"""颜色识别小工具：实时显示 XW500 的画面，中间方框取色并报颜色名。

这段是从你原来那份 `camera_color_detect()` 改的，**颜色判断逻辑一行没动**，
只把"拿画面的方式"换掉了：

    你的版本：cv2.VideoCapture(0, cv2.CAP_DSHOW)      ← 这台机器上所有摄像头都打不开
    这个版本：camera.FfmpegCamera(device="XW500")      ← 走 ffmpeg，实测能拿到 960×720@15

用法：
    uv run python tools\\color_detect.py                       # 用 XW500
    uv run python tools\\color_detect.py --device "ASUS FHD webcam"
    uv run python tools\\color_detect.py --source 测试.mp4      # 从文件读（不用相机）
    uv run python tools\\color_detect.py --headless --frames 20 # 不出窗口，只打印颜色
按键：q 退出，s 存一张到 capture\\color_xx.png
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from camera import CameraError, FfmpegCamera  # noqa: E402

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyhbd.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
]


# ----------------------------------------------------------------- 颜色判断（原样保留）
def get_color_name_hsv(hsv) -> str:
    h, s, v = hsv
    if v < 50:
        return "黑色"
    if s < 40 and v > 180:
        return "白色"
    if s < 40:
        return "灰色"
    if h < 10 or h >= 170:
        return "红色"
    if h < 22:
        return "橙色"
    if h < 33:
        return "黄色"
    if h < 85:
        return "绿色"
    if h < 100:
        return "青色"
    if h < 130:
        return "蓝色"
    return "紫色"


def load_font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def draw_chinese(frame: np.ndarray, text: str, font, pos=(40, 40)) -> np.ndarray:
    """OpenCV 画不了中文，绕一圈：BGR→RGB→PIL 写字→RGB→BGR。"""
    pil = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    ImageDraw.Draw(pil).text(pos, text, font=font, fill=(255, 255, 255))
    return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="XW500")
    ap.add_argument("--source", default="", help="给了就从文件读（自测用）")
    ap.add_argument("--size", default="960x720")
    ap.add_argument("--fps", type=int, default=15)
    ap.add_argument("--roi", type=int, default=50, help="中心方框半边长（像素）")
    ap.add_argument("--headless", action="store_true", help="不出窗口，只打印")
    ap.add_argument("--frames", type=int, default=0, help="headless 时最多处理几帧")
    ap.add_argument("--out", default="capture")
    args = ap.parse_args()

    w, h = (int(v) for v in args.size.lower().split("x"))

    cam = FfmpegCamera(device=args.device, width=w, height=h, fps=args.fps,
                       source=args.source)
    try:
        print(f"正在打开 {'文件 ' + args.source if args.source else args.device} …")
        cam.start()
    except CameraError as exc:
        print(f"打不开：{exc}")
        print("  排查顺序：1) 有没有别的程序占着相机  2) 拔插一次  3) 跑 tools\\cam_grab.py 看能不能出图")
        return 1

    print(f"已打开，{w}×{h}@{args.fps}。按键：q 退出，s 存图")
    font = load_font(40)
    outdir = Path(args.out)
    saved = 0
    last_seq = -1
    t_prev = time.time()
    fps_now = 0.0
    count = 0

    try:
        while True:
            seq, frame = cam.take()
            if frame is None:
                if cam.error:
                    print("相机中断：" + cam.error.strip().splitlines()[-1][:150])
                    break
                time.sleep(0.01)
                continue
            if seq == last_seq:
                time.sleep(0.005)
                continue
            last_seq = seq
            count += 1

            now = time.time()
            if now - t_prev > 0.5:
                fps_now = 1.0 / max(1e-6, (now - t_prev) / max(1, count))
                t_prev, count = now, 0

            # ---- 中心区域取色（你的逻辑）----
            fh, fw = frame.shape[:2]
            c = args.roi
            x1, y1 = fw // 2 - c, fh // 2 - c
            x2, y2 = fw // 2 + c, fh // 2 + c
            hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
            median_hsv = np.median(hsv[y1:y2, x1:x2].reshape(-1, 3), axis=0)
            color = get_color_name_hsv(median_hsv)

            if args.headless:
                if count % 5 == 0 or count == 1:
                    print(f"  颜色 {color}   HSV中位数 = "
                          f"H{median_hsv[0]:.0f} S{median_hsv[1]:.0f} V{median_hsv[2]:.0f}")
                if args.frames and count >= args.frames:
                    break
                continue

            cv2.rectangle(frame, (x1, y1), (x2, y2), (0, 255, 0), 2)
            frame = draw_chinese(frame, f"检测颜色：{color}", font)
            frame = draw_chinese(frame, f"{fps_now:4.1f} fps", load_font(22), (40, 96))
            cv2.imshow("Color Detection - XW500", frame)

            key = cv2.waitKey(1) & 0xFF
            if key == ord("q"):
                break
            if key == ord("s"):
                outdir.mkdir(parents=True, exist_ok=True)
                path = outdir / f"color_{saved:02d}.png"
                cv2.imwrite(str(path), frame)
                print(f"  存图：{path}")
                saved += 1
    finally:
        cam.stop()
        cv2.destroyAllWindows()

    print(f"结束，共处理 {cam.frames} 帧")
    return 0


if __name__ == "__main__":
    sys.exit(main())
