"""对焦辅助：一边转镜头，一边看"清晰度"这个数往上涨。

原理：清晰度 = 灰度图拉普拉斯响应的方差。图越锐，边缘越多、越强，这个数越大。
完全没对焦时通常在 10 以下；对准了以后（960×720、正常场景）一般在 100~1000。
所以：**转对焦环，让这个数尽量大**，实在上不去再看光圈和镜头是不是装对。

用法：
    uv run python tools\\focus_check.py                 # 跑 45 秒
    uv run python tools\\focus_check.py --seconds 90
    uv run python tools\\focus_check.py --save          # 结束时把最清楚的一帧存成 capture/best_focus.png

结束时会把"最清楚的那一帧"存下来（默认 capture/best_focus.png），跑完告诉我，我直接看图。
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

FFMPEG_CANDIDATES = [
    r"E:\tools\mingw64\bin\ffmpeg.exe",
    r"C:\ffmpeg\bin\ffmpeg.exe",
]
SOI, EOI = b"\xff\xd8", b"\xff\xd9"


def find_ffmpeg() -> str:
    p = shutil.which("ffmpeg")
    if p:
        return p
    for c in FFMPEG_CANDIDATES:
        if Path(c).exists():
            return c
    raise SystemExit("找不到 ffmpeg。用 --ffmpeg 指定路径。")


def sharpness(gray: np.ndarray) -> float:
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def bar(value: float, full: float = 400.0, width: int = 30) -> str:
    n = int(max(0.0, min(1.0, value / full)) * width)
    return "█" * n + "·" * (width - n)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="XW500")
    ap.add_argument("--size", default="960x720")
    ap.add_argument("--fps", type=int, default=15)
    ap.add_argument("--seconds", type=float, default=45.0)
    ap.add_argument("--interval", type=float, default=0.5, help="多久打印一次")
    ap.add_argument("--out", default="capture/best_focus.png")
    ap.add_argument("--ffmpeg", default="")
    args = ap.parse_args()

    try:
        w, h = (int(v) for v in args.size.lower().split("x"))
    except ValueError:
        raise SystemExit("--size 要写成 960x720 这样")

    ffmpeg = find_ffmpeg() if not args.ffmpeg else args.ffmpeg
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error",
           "-f", "dshow", "-i", f"video={args.device}",
           "-vf", f"scale={w}:{h}", "-r", str(args.fps),
           "-f", "mjpeg", "-q:v", "3", "-"]

    print("对焦辅助：转镜头对焦环，让下面的数字尽可能大")
    print("  提示：先把光圈开到中间（比如 f/4~f/5.6），景深适中更容易找到焦点")
    print("  目标物：一张有字的纸 / 带纹理的零件，放在实际工作距离上")
    print(f"  跑 {args.seconds:.0f} 秒，Ctrl+C 可提前结束\n")

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    buf = bytearray()
    best_val = -1.0
    best_frame: np.ndarray | None = None
    last_print = 0.0
    t0 = time.monotonic()

    try:
        while time.monotonic() - t0 < args.seconds:
            chunk = proc.stdout.read(65536)          # type: ignore[union-attr]
            if not chunk:
                print("\nffmpeg 的输出断了，可能是相机被占用或者设备掉了")
                break
            buf += chunk
            while True:
                s = buf.find(SOI)
                if s < 0:
                    buf.clear()
                    break
                e = buf.find(EOI, s + 2)
                if e < 0:
                    del buf[:s]
                    break
                jpg = bytes(buf[s:e + 2])
                del buf[:e + 2]
                frame = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
                if frame is None:
                    continue

                if frame.mean() < 8:
                    print("  画面几乎全黑：光圈关太小，或者镜头盖没拿掉")

                now = time.monotonic()
                if now - last_print >= args.interval:
                    last_print = now
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                    hh, ww = gray.shape
                    center = gray[hh // 4:hh * 3 // 4, ww // 4:ww * 3 // 4]
                    val = sharpness(center)
                    if val > best_val:
                        best_val = val
                        best_frame = frame.copy()
                        mark = "  ← 目前最清楚"
                    else:
                        mark = ""
                    print(f"{now - t0:5.1f}s  清晰度 {val:7.1f}  {bar(val)}  "
                          f"亮度 {gray.mean():5.1f}{mark}")
    except KeyboardInterrupt:
        print("\n手动中断")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()

    print()
    if best_frame is not None:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out), best_frame)
        print(f"最清楚的一帧：清晰度 {best_val:.1f} → {out.resolve()}")
        if best_val < 20:
            print("还是太糊。按这个顺序查：")
            print("  1) 镜头装到位了吗？C 口要拧到底")
            print("  2) 工作距离对不对？定焦镜头一般 10cm~50cm，太近对不上焦，要加接圈")
            print("  3) 光圈是不是全开？先收到 f/4~f/5.6 再对")
            print("  4) 对焦环是不是已经转到头了？转一圈另找")
    else:
        print("一帧都没拿到")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
