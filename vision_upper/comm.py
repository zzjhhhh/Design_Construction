"""上位机 ↔ STM8 串口通信层（协议 v1.4 的 Python 侧实现）。

职责很窄：把 proto.py 编好的字节真正写进串口，并负责可靠性——
握手、等应答、超时重发、心跳、断线判断、事件分发。

不负责：界面、视觉、业务判定。那些在 main.py 里。

    link = SerialLink("COM3")
    link.open()                       # 打开 + 等 DTR 复位 + HELLO 握手
    link.on_state = lambda s: print(s)
    link.send("ORDER", "RED", "ICON2")   # 自动等 ACK、超时自动重发
    f = link.events.get(timeout=1)       # 板子主动上报的事件

命令行调试台（相当于带自动校验的串口助手）：

    python comm.py --list
    python comm.py COM3
    python comm.py COM3 --send "START"
"""

from __future__ import annotations

import argparse
import queue
import sys
import threading
import time
from typing import Callable

import serial
from serial.tools import list_ports

import proto

DEFAULT_BAUD = 115200
BOOT_DELAY = 1.5      # Arduino/STM8 打开串口时 DTR 拉低会复位，头 1.5 s 的命令全丢
ACK_TIMEOUT = 0.5     # R2
RETRIES = 3           # R2
PING_INTERVAL = 1.0   # R7
OFFLINE_AFTER = 3.0   # R7
MAX_BUFFER = 512


class LinkError(Exception):
    """通信层异常基类。"""


class NotConnected(LinkError):
    """串口未打开，或已掉线。"""


class AckTimeout(LinkError):
    """重发用完仍无应答。"""

    def __init__(self, op: str, retries: int, timeout: float) -> None:
        super().__init__(f"{op}: {retries + 1} 次发送均无应答（每次等 {timeout * 1000:.0f} ms）")
        self.op = op


class NakError(LinkError):
    """从机明确拒绝。reason 见协议第 7 节故障码 / BUSY / CRC / UNKNOWN。"""

    def __init__(self, seq: int, reason: str) -> None:
        super().__init__(f"被拒绝: seq={seq:03d} reason={reason}")
        self.seq = seq
        self.reason = reason


class SerialLink:
    """一条到 STM8 的可靠串口链路。线程安全。"""

    def __init__(
        self,
        port: str,
        baud: int = DEFAULT_BAUD,
        checksum: bool = True,
        ack_timeout: float = ACK_TIMEOUT,
        retries: int = RETRIES,
        boot_delay: float = BOOT_DELAY,
        ping_interval: float = PING_INTERVAL,
        offline_after: float = OFFLINE_AFTER,
        hello_retries: int = 5,
        hello_timeout: float = 2.0,
    ) -> None:
        self.port = port
        self.baud = baud
        self.ack_timeout = ack_timeout
        self.retries = retries
        self.boot_delay = boot_delay
        self.ping_interval = ping_interval
        self.offline_after = offline_after
        self.hello_retries = hello_retries
        self.hello_timeout = hello_timeout

        proto.CHECKSUM_ENABLED = checksum
        self._checksum = checksum

        self._ser: serial.Serial | None = None
        self._is_open = False

        self._seq = proto.SeqCounter()
        self._cmd_lock = threading.Lock()      # 同一时刻只允许一条命令在途（R4 的客户端对应）
        self._pending: tuple[int, threading.Event, dict] | None = None

        self._last_rx = 0.0
        self._last_evt_seq: int | None = None
        self._beat_seq: int | None = None      # 最近一次心跳 PING 的序号，用来过滤它的 ACK
        self._state = "closed"

        self.events: queue.Queue[proto.Frame] = queue.Queue()
        self.on_state: Callable[[str], None] | None = None
        self.on_frame: Callable[[proto.Frame], None] | None = None
        self.raw_trace = False      # True 时连 ACK/NAK 也交给 on_frame（调试台用）

        self._stop = threading.Event()
        self._reader: threading.Thread | None = None
        self._beat: threading.Thread | None = None

    # ---- 生命周期 ---------------------------------------------------------

    def open(self) -> None:
        """打开串口并完成握手。失败抛 LinkError。"""
        if self._is_open:
            return
        try:
            # serial_for_url 既认 "COM3"，也认 "loop://" / "socket://host:port"（自测用）
            self._ser = serial.serial_for_url(self.port, self.baud, timeout=0.05)
        except (serial.SerialException, ValueError) as exc:
            raise NotConnected(f"打不开 {self.port}: {exc}") from exc

        self._is_open = True
        self._stop.clear()
        self._last_rx = time.monotonic()
        self._reader = threading.Thread(target=self._reader_loop, name="serial-rx", daemon=True)
        self._beat = threading.Thread(target=self._beat_loop, name="serial-beat", daemon=True)
        self._reader.start()

        # R: 等 DTR 复位结束，再握手。心跳要等握手之后才开，否则会抢在 HELLO 前面发 PING
        time.sleep(self.boot_delay)
        try:
            self.send("HELLO", retries=self.hello_retries, timeout=self.hello_timeout)
        except LinkError:
            self.close()
            raise
        self._set_state("online")
        self._beat.start()

    def close(self) -> None:
        if not self._is_open:
            return
        self._is_open = False
        self._stop.set()
        for th in (self._reader, self._beat):
            # 握手失败时 _beat 还没启动，join 未启动的线程会抛 RuntimeError
            if th is not None and th.ident is not None:
                th.join(timeout=1.0)
        if self._ser is not None:
            try:
                self._ser.close()
            except serial.SerialException:
                pass
            self._ser = None
        self._set_state("closed")

    def __enter__(self) -> "SerialLink":
        self.open()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    @property
    def state(self) -> str:
        return self._state

    # ---- 发送 -------------------------------------------------------------

    def send(self, op: str, *args: object, retries: int | None = None,
             timeout: float | None = None) -> proto.Frame:
        """发一条 CMD 并等应答。超时按同一序号重发（R3 的对偶）。"""
        if not self._is_open or self._ser is None:
            raise NotConnected("串口未打开")

        tries = self.retries if retries is None else retries
        wait_s = self.ack_timeout if timeout is None else timeout

        with self._cmd_lock:
            seq = self._seq.next()
            frame = proto.cmd(seq, op, *args)
            done = threading.Event()
            box: dict = {}
            self._pending = (seq, done, box)
            try:
                for _ in range(tries + 1):
                    self._write(frame)
                    if done.wait(wait_s):
                        reply: proto.Frame = box["frame"]
                        if reply.kind == "NAK":
                            raise NakError(reply.seq, reply.op)
                        return reply
                raise AckTimeout(op, tries, wait_s)
            finally:
                self._pending = None

    def status(self) -> proto.Frame:
        """查状态，返回 STS 帧（其字段在 args 里）。"""
        self.send("STATUS?")
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            try:
                f = self.events.get(timeout=0.05)
            except queue.Empty:
                continue
            if f.kind == "STS":
                return f
            self.events.put(f)          # 不是我们要的，放回去
            time.sleep(0.01)
        raise LinkError("等 STS 超时")

    def _write(self, data: bytes) -> None:
        if self._ser is None:
            raise NotConnected("串口未打开")
        try:
            self._ser.write(data)
            self._ser.flush()
        except serial.SerialException as exc:
            self._set_state("offline")
            raise NotConnected(f"写串口失败: {exc}") from exc

    # ---- 接收 -------------------------------------------------------------

    def _reader_loop(self) -> None:
        buf = bytearray()
        while not self._stop.is_set():
            if self._ser is None:
                break
            try:
                chunk = self._ser.read(256)
            except (serial.SerialException, OSError):
                self._set_state("offline")
                break
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > MAX_BUFFER:            # 一整段没有换行，说明对端在乱发
                buf.clear()

            while True:
                idx = buf.find(b"\n")
                if idx < 0:
                    break
                raw = bytes(buf[:idx])
                del buf[: idx + 1]
                self._on_line(raw)

    def _on_line(self, raw: bytes) -> None:
        if not raw.strip():
            return
        try:
            frame = proto.decode(raw)
        except proto.FrameError as exc:
            # 坏帧不回话，让对端自己超时（协议 R8 的对偶）
            print(f"[warn] 坏帧 {raw!r}: {exc}", file=sys.stderr)
            return

        self._last_rx = time.monotonic()
        if self._state != "online":
            self._set_state("online")

        is_reply = frame.kind in ("ACK", "NAK")
        is_beat = False
        if is_reply:
            pend = self._pending
            if pend is not None and frame.seq == pend[0]:
                pend[2]["frame"] = frame
                pend[1].set()
            # 序号对不上 = 上一次重发的迟到应答，丢弃
            is_beat = (frame.seq == self._beat_seq)
        else:
            if frame.kind == "EVT":
                self._track_event_seq(frame.seq)
            self.events.put(frame)

        # ACK/NAK 默认不进回调（那是 send() 的内部事务）。
        # 调试台要看它们，但心跳的应答除外——每秒一条会把屏刷没。
        if self.on_frame is not None and not is_beat:
            if self.raw_trace or not is_reply:
                try:
                    self.on_frame(frame)
                except Exception as exc:            # 回调里的异常不能拖垮接收线程
                    print(f"[warn] on_frame 抛异常: {exc}", file=sys.stderr)

    def _track_event_seq(self, seq: int) -> None:
        """R6：事件按序号检测丢帧。"""
        if self._last_evt_seq is not None:
            expect = (self._last_evt_seq + 1) % 1000
            if seq != expect:
                print(f"[warn] 事件丢帧: 期望 {expect:03d} 实收 {seq:03d}", file=sys.stderr)
        self._last_evt_seq = seq

    # ---- 心跳 -------------------------------------------------------------

    def _beat_loop(self) -> None:
        while not self._stop.wait(self.ping_interval):
            if time.monotonic() - self._last_rx > self.offline_after:
                if self._state != "offline":
                    self._set_state("offline")
            if not self._is_open:
                continue
            # 有命令在途时让路，别抢同一个串口
            if not self._cmd_lock.acquire(blocking=False):
                continue
            try:
                seq = self._seq.next()
                self._beat_seq = seq
                self._write(proto.cmd(seq, "PING"))
            except LinkError:
                pass
            finally:
                self._cmd_lock.release()

    def _set_state(self, state: str) -> None:
        if state == self._state:
            return
        self._state = state
        if self.on_state is not None:
            try:
                self.on_state(state)
            except Exception as exc:
                print(f"[warn] on_state 抛异常: {exc}", file=sys.stderr)


# ---- 命令行调试台 ---------------------------------------------------------

KINDS = ("CMD", "ACK", "NAK", "EVT", "STS", "TXT")


def _raw_probe(port: str, baud: int, text: str | None, seconds: float = 1.5) -> int:
    """不握手、不解协议，只发一串字节然后看回什么。

    第一天接线用这个：板子里哪怕跑着别人的程序，只要有回音就说明
    线通、驱动对、串口号选对了。没回音才是硬件或驱动问题。
    """
    try:
        ser = serial.serial_for_url(port, baud, timeout=0.05)
    except (serial.SerialException, ValueError) as exc:
        print(f"打不开 {port}: {exc}", file=sys.stderr)
        return 1

    try:
        if text:
            payload = text.encode()
            if not payload.endswith(b"\n"):
                payload += b"\n"
            ser.write(payload)
            ser.flush()
            print(f"→  {payload!r}")
        else:
            print(f"只监听，不发数据。现在给板子按一下复位（或重新上电），{seconds:g} 秒内收到的都会打出来")
        buf = bytearray()
        t0 = time.monotonic()
        while time.monotonic() - t0 < seconds:
            chunk = ser.read(256)
            if chunk:
                buf.extend(chunk)
    finally:
        ser.close()

    if not buf:
        print(f"←  {seconds:.1f} 秒内没有收到任何字节")
        return 1
    print(f"←  收到 {len(buf)} 字节")
    print(f"   hex  : {bytes(buf).hex(' ')}")
    print(f"   ascii: {bytes(buf)!r}")
    return 0


def _build(line: str) -> bytes:
    """允许两种写法：完整帧 `CMD,010,START`，或裸命令 `START` / `MOV,1200,400`。

    粘进来的整帧如果带 `*XX` 校验位，会先剥掉再重算，免得重复编码。
    """
    line = line.strip().rstrip("\r\n")
    if not line:
        raise ValueError("空命令")
    if "*" in line:
        line = line.split("*", 1)[0]

    parts = [p.strip() for p in line.split(",") if p.strip()]
    if not parts:
        raise ValueError("空命令")
    if parts[0].upper() in KINDS:
        if len(parts) < 3:
            raise ValueError("完整帧至少要有 类型,序号,操作")
        kind, seq_s = parts[0].upper(), parts[1]
        if not (seq_s.isdigit() and len(seq_s) == 3):
            raise ValueError(f"序号要 3 位数字: {seq_s}")
        return proto.encode(kind, int(seq_s), parts[2], *parts[3:])
    # 裸命令：自动配序号
    seq = _CLI_SEQ.next()
    return proto.cmd(seq, parts[0].upper(), *parts[1:])


_CLI_SEQ = proto.SeqCounter()


def _print_frame(f: proto.Frame, tm: float) -> None:
    stamp = time.strftime("%H:%M:%S", time.localtime(tm))
    ms = int((tm % 1) * 1000)
    body = str(f)
    tail = f"*{proto.checksum(body):02X}"
    print(f"{stamp}.{ms:03d}  ←  {body}{tail}")


def _cli(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="上位机串口调试台（协议 v1.4）")
    ap.add_argument("port", nargs="?", help="串口号，如 COM3")
    ap.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    ap.add_argument("--list", action="store_true", help="列出可用串口")
    ap.add_argument("--send", help="发一条就退出，如 START 或 MOV,1200,400")
    ap.add_argument("--raw", nargs="?", const="", metavar="TEXT",
                    help="不握手、不解协议，发 TEXT 后打印收到的原始字节；"
                         "只写 --raw 不带值就是纯监听（接线排查用）")
    ap.add_argument("--seconds", type=float, default=1.5,
                    help="--raw 的监听时长，默认 1.5 秒")
    ap.add_argument("--no-checksum", action="store_true", help="不带校验位（调试用）")
    ap.add_argument("--no-boot-delay", action="store_true", help="跳过 1.5 s 复位等待")
    args = ap.parse_args(argv)

    if args.list or not args.port:
        ports = list(list_ports.comports())
        if not ports:
            print("没有找到串口")
        for p in ports:
            print(f"{p.device:10} {p.description}")
        return 0 if args.list else 2

    if args.raw is not None:
        return _raw_probe(args.port, args.baud, args.raw or None, args.seconds)

    link = SerialLink(args.port, args.baud, checksum=not args.no_checksum,
                      boot_delay=0.1 if args.no_boot_delay else BOOT_DELAY)
    link.raw_trace = True
    link.on_frame = lambda f: _print_frame(f, time.time())
    link.on_state = lambda s: print(f"        == 链路状态: {s} ==")

    try:
        link.open()
    except LinkError as exc:
        print(f"打开失败: {exc}", file=sys.stderr)
        return 1

    try:
        if args.send:
            print(f"{time.strftime('%H:%M:%S')}  →  {_build(args.send).decode().strip()}")
            try:
                link._write(_build(args.send))
            except LinkError as exc:
                print(f"发送失败: {exc}", file=sys.stderr)
                return 1
            time.sleep(1.0)          # 留点时间把回包收全
            return 0

        print(f"已连接 {args.port} @ {args.baud}。输入命令（空行退出），如 START / MOV,1200,400 / STATUS?")
        for line in sys.stdin:
            line = line.strip()
            if not line:
                break
            try:
                data = _build(line)
            except (ValueError, proto.FrameError) as exc:
                print(f"命令格式错误: {exc}", file=sys.stderr)
                continue
            print(f"{time.strftime('%H:%M:%S')}  →  {data.decode().strip()}")
            try:
                link._write(data)
            except LinkError as exc:
                print(f"发送失败: {exc}", file=sys.stderr)
    except KeyboardInterrupt:
        pass
    finally:
        link.close()
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(_cli())
