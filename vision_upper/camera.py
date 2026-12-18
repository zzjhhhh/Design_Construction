"""相机采集层：用 ffmpeg 把相机画面读成 numpy 帧。

为什么不用 cv2.VideoCapture：这台机器上 OpenCV 打不开任何摄像头
（DSHOW 后端 BindToObject 失败，连笔记本自带摄像头都不行），而 ffmpeg 可以。
所以采集走 ffmpeg，把 MJPEG 从管道读进来，自己解成帧；后面的识别照旧用 OpenCV。

线程模型（和串口那条一致）：
    **采集在自己的线程里跑，只往 self._frame 放"最新一帧"，绝不碰任何界面控件。**
    界面用 after() 定时来取，取到的永远是最新帧——中间漏掉的帧直接丢，
    实时预览就该这样，宁可丢帧也不要排队。

用法：
    cam = FfmpegCamera("XW500")
    cam.start()            # 起 ffmpeg + 采集线程，等第一帧
    while ...:
        frame = cam.read() # BGR 的 numpy 数组，没有新帧就返回 None
    cam.stop()
"""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path

import cv2
import numpy as np

FFMPEG_CANDIDATES = [
    r"E:\tools\mingw64\bin\ffmpeg.exe",
    r"C:\ffmpeg\bin\ffmpeg.exe",
]

SOI, EOI = b"\xff\xd8", b"\xff\xd9"      # JPEG 帧头帧尾


class CameraError(RuntimeError):
    """相机打不开 / 中途断了。"""


def find_ffmpeg() -> str:
    p = shutil.which("ffmpeg")
    if p:
        return p
    for c in FFMPEG_CANDIDATES:
        if Path(c).exists():
            return c
    raise CameraError("找不到 ffmpeg，请装一个或把路径加到 PATH")


class FfmpegCamera:
    """一路 UVC 相机（或一个视频文件），持续输出最新一帧。"""

    def __init__(self, device: str = "XW500", width: int = 960, height: int = 720,
                 fps: int = 15, source: str = "", ffmpeg: str = "") -> None:
        self.device = device
        self.width = width
        self.height = height
        self.fps = fps
        self.source = source                  # 非空 = 从文件读（自测用，不碰相机）
        self.ffmpeg = ffmpeg or find_ffmpeg()

        self._proc: subprocess.Popen[bytes] | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._frame: np.ndarray | None = None
        self._seq = 0
        self._error = ""

        self.frames = 0                       # 累计收到多少帧
        self.started_at = 0.0

    # ------------------------------------------------------------------ 生命周期
    def start(self, timeout: float = 8.0) -> None:
        """起 ffmpeg 和采集线程，等第一帧到手（或超时报错）。"""
        if self._thread is not None:
            return

        cmd = [self.ffmpeg, "-hide_banner", "-loglevel", "error"]
        if self.source:
            # 从文件读是自测用的：加 -re 让它按真实速度播，像真相机一样出帧
            cmd += ["-re", "-i", self.source]
        else:
            # 注意：这里**不加** -rtbufsize。加过 256M，在这台机器上会导致
            # 摄像头打不开（BindToObject 失败）；960×720@15 的 MJPEG 本来就不需要大缓冲。
            cmd += ["-f", "dshow", "-i", f"video={self.device}"]
        cmd += ["-vf", f"scale={self.width}:{self.height}", "-r", str(self.fps),
                "-f", "mjpeg", "-q:v", "3", "-"]

        self._stop.clear()
        try:
            self._proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE)
        except OSError as exc:
            raise CameraError(f"起不来 ffmpeg：{exc}") from exc

        self.started_at = time.time()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

        deadline = time.time() + timeout
        while time.time() < deadline:
            if self._error:
                self.stop()
                raise CameraError(self._error)
            if self._seq > 0:
                return
            time.sleep(0.02)

        self.stop()
        raise CameraError(f"等了 {timeout:.0f} 秒还没拿到画面（相机被占用？）")

    def stop(self) -> None:
        self._stop.set()
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        with self._lock:
            self._frame = None

    @property
    def running(self) -> bool:
        return self._thread is not None

    @property
    def error(self) -> str:
        return self._error

    # ------------------------------------------------------------------ 取帧
    def read(self) -> np.ndarray | None:
        """最新一帧（BGR）。还没新帧就返回 None —— 不阻塞界面。"""
        with self._lock:
            return self._frame

    def take(self) -> tuple[int, np.ndarray | None]:
        """(帧序号, 帧)。序号没变说明没有新画面，界面可以跳过刷新。"""
        with self._lock:
            return self._seq, self._frame

    def snapshot(self, path: str | Path) -> bool:
        """把当前帧存成图片（留证据/调试用）。"""
        frame = self.read()
        if frame is None:
            return False
        return bool(cv2.imwrite(str(path), frame))

    # ------------------------------------------------------------------ 采集线程
    def _run(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        buf = bytearray()
        try:
            while not self._stop.is_set():
                chunk = self._proc.stdout.read(65536)
                if not chunk:
                    if not self._stop.is_set():
                        self._error = self._stderr_tail() or "相机输出中断"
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
                    frame = cv2.imdecode(np.frombuffer(jpg, np.uint8),
                                         cv2.IMREAD_COLOR)
                    if frame is None:
                        continue
                    with self._lock:
                        self._frame = frame
                        self._seq += 1
                        self.frames += 1
        except Exception as exc:                       # noqa: BLE001
            self._error = f"采集线程出错：{exc}"

    def _stderr_tail(self, limit: int = 5) -> str:
        if self._proc is None or self._proc.stderr is None:
            return ""
        try:
            text = self._proc.stderr.read().decode("utf-8", "ignore")
        except Exception:
            return ""
        lines = [ln for ln in text.strip().splitlines() if ln.strip()]
        return "\n".join(lines[-limit:])
