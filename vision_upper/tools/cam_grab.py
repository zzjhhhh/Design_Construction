"""用 ffmpeg 抓几帧看清楚画面，顺便验证"能不能连续取流"。

背景：这台机器上 OpenCV 打不开任何摄像头（DSHOW 后端 BindToObject 失败），
但 ffmpeg 可以。所以采集层走 ffmpeg，把画面读进 Python，识别层照旧用 OpenCV。

两种取流方式，自动兜底：
  1) 管道（默认）：ffmpeg 输出 MJPEG 到 stdout，Python 按 SOI/EOI 切帧
     —— 每帧几十 KB，足够实时；程序里就用这条路
  2) 文件（兜底）：管道不通时，让 ffmpeg 直接写一串 jpg 再读回来
     —— 只用来确认"相机确实是好的"，顺便检查画质

用法：
    uv run python tools\\cam_grab.py
    uv run python tools\\cam_grab.py --frames 10 --size 1280x960
    uv run python tools\\cam_grab.py --info          # 列相机支持的格式
    uv run python tools\\cam_grab.py --input 测试.mp4  # 从文件读（不用相机，自测）
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import cv2
import numpy as np

FFMPEG_CANDIDATES = [
    r"E:\tools\mingw64\bin\ffmpeg.exe",
    r"C:\ffmpeg\bin\ffmpeg.exe",
]

SOI = b"\xff\xd8"
EOI = b"\xff\xd9"


def find_ffmpeg(explicit: str = "") -> str:
    if explicit:
        if not Path(explicit).exists():
            raise SystemExit(f"给的路径不存在：{explicit}")
        return explicit
    p = shutil.which("ffmpeg")
    if p:
        return p
    for c in FFMPEG_CANDIDATES:
        if Path(c).exists():
            return c
    raise SystemExit("找不到 ffmpeg。用 --ffmpeg 指定完整路径。")


def input_args(args: argparse.Namespace) -> list[str]:
    if args.input:
        return ["-i", args.input]
    return ["-f", "dshow", "-i", f"video={args.device}"]


def report(frames: list[np.ndarray], outdir: Path) -> None:
    if not frames:
        return
    means = [np.array([f[..., c].mean() for c in range(3)]) for f in frames]
    mean = np.mean(means, axis=0)
    spread = float(np.max(mean) - np.min(mean))
    h, w = frames[0].shape[:2]
    print(f"\n共 {len(frames)} 帧，{w}×{h}")
    print(f"通道均值 B/G/R = {mean[0]:.1f}/{mean[1]:.1f}/{mean[2]:.1f}  差 {spread:.1f}")
    if spread < 3:
        print("⚠ 三个通道几乎一样 —— 很可能是黑白相机，颜色识别会做不了")
    else:
        print("✓ 三通道有明显差别，是彩色相机")


def capture_pipe(ffmpeg: str, args: argparse.Namespace, w: int, h: int,
                 outdir: Path) -> list[np.ndarray]:
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", *input_args(args),
           "-vf", f"scale={w}:{h}", "-r", str(args.fps),
           "-f", "mjpeg", "-q:v", "3", "-"]
    print("管道方式：" + " ".join(cmd))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    err_lines: list[str] = []

    def drain() -> None:
        assert proc.stderr is not None
        for raw in proc.stderr:
            line = raw.decode("utf-8", "ignore").rstrip()
            if line:
                err_lines.append(line)
                print("  [ffmpeg] " + line)

    threading.Thread(target=drain, daemon=True).start()

    frames: list[np.ndarray] = []
    buf = bytearray()
    deadline = time.time() + args.timeout
    try:
        while len(frames) < args.frames:
            if time.time() > deadline:
                print(f"  等了 {args.timeout:.0f}s 没凑够帧，先停")
                break
            chunk = proc.stdout.read(65536)        # type: ignore[union-attr]
            if not chunk:
                print("  ffmpeg 的输出断开了")
                break
            buf += chunk
            while len(frames) < args.frames:
                start = buf.find(SOI)
                if start < 0:
                    buf.clear()
                    break
                end = buf.find(EOI, start + 2)
                if end < 0:
                    del buf[:start]
                    break
                jpg = bytes(buf[start:end + 2])
                del buf[:end + 2]
                frame = cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)
                if frame is None:
                    continue
                idx = len(frames)
                path = outdir / f"frame_{idx:02d}.png"
                cv2.imwrite(str(path), frame)
                print(f"  第 {idx} 帧 → {path}")
                frames.append(frame)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    return frames


def capture_files(ffmpeg: str, args: argparse.Namespace, w: int, h: int,
                  outdir: Path) -> list[np.ndarray]:
    """兜底：让 ffmpeg 自己写文件，再读回来。

    这里刻意用**最朴素的命令行**（不缩放、不定帧率、不玩管道），
    因为要验证的是"相机到底能不能打开"，参数越少越不会干扰判断。
    缩放放到读回来以后用 OpenCV 做。
    """
    pattern = outdir / "ff_%02d.png"
    for old in outdir.glob("ff_*.png"):
        old.unlink()
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", *input_args(args),
           "-frames:v", str(args.frames), "-y", str(pattern)]
    print("文件方式：" + " ".join(cmd))
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout + 30)
    tail = (r.stderr or "").strip().splitlines()[-6:]
    for line in tail:
        print("  [ffmpeg] " + line)
    print(f"  ffmpeg 返回码 {r.returncode}")

    frames: list[np.ndarray] = []
    for i, f in enumerate(sorted(outdir.glob("ff_*.png"))):
        img = cv2.imread(str(f), cv2.IMREAD_COLOR)
        if img is None:
            continue
        small = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA)
        path = outdir / f"frame_{i:02d}.png"
        cv2.imwrite(str(path), small)
        print(f"  第 {i} 帧 {img.shape[1]}×{img.shape[0]} → {path}")
        frames.append(small)
    return frames


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="XW500", help="DirectShow 设备名")
    ap.add_argument("--input", default="", help="给了就从文件读（不用相机）")
    ap.add_argument("--size", default="960x720")
    ap.add_argument("--fps", type=int, default=15)
    ap.add_argument("--frames", type=int, default=5)
    ap.add_argument("--out", default="capture")
    ap.add_argument("--ffmpeg", default="", help="ffmpeg 完整路径")
    ap.add_argument("--info", action="store_true", help="只列相机支持的格式")
    ap.add_argument("--timeout", type=float, default=12.0, help="等帧最多几秒")
    args = ap.parse_args()

    try:
        w, h = (int(v) for v in args.size.lower().split("x"))
    except ValueError:
        raise SystemExit("--size 要写成 960x720 这样")

    ffmpeg = find_ffmpeg(args.ffmpeg)
    try:
        ver = subprocess.run([ffmpeg, "-version"], capture_output=True, text=True,
                             timeout=10).stdout.splitlines()[0]
        print("ffmpeg：" + ver)
    except Exception:
        print("ffmpeg：" + ffmpeg)

    if args.info:
        r = subprocess.run([ffmpeg, "-hide_banner", "-f", "dshow",
                            "-list_options", "true", "-i", f"video={args.device}"],
                           capture_output=True, text=True, timeout=30)
        print(((r.stderr or "") + (r.stdout or ""))[:4000])
        return 0

    outdir = Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)

    frames = capture_pipe(ffmpeg, args, w, h, outdir)
    if not frames:
        print("\n管道没读出来，换文件方式再试一次（这一步能成功就说明相机是好的）")
        frames = capture_files(ffmpeg, args, w, h, outdir)

    if not frames:
        print("\n两种方式都没抓到帧。")
        print("  1) 先跑 --info 看相机列不列得出来")
        print("  2) 关掉相机 App / 微信 / OBS（UVC 相机同一时刻只能被一个程序占）")
        print("  3) 在管理员 PowerShell 里跑（普通窗口可能拿不到设备）")
        return 1

    report(frames, outdir)
    print(f"\n图都在 {outdir.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
