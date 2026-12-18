"""开发用假从机：在 TCP 上模拟一块 STM8，用来在没有硬件时验证 comm.py。

    python tools/fake_board.py                     # 监听 127.0.0.1:5555
    python comm.py socket://127.0.0.1:5555         # 上位机连上去

行为尽量贴协议：上电报 READY、未回零拒绝动作（E07）、忙时回 BUSY、
动作按时间先后吐 EVT、坏帧回 CRC。只用于自测，真机回来就别用了。
"""

from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path
from typing import Callable

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import proto  # noqa: E402

HOST, PORT = "127.0.0.1", 5555
ACTIONS = {"MOV", "JOG", "CYL", "START"}


class FakeBoard(threading.Thread):
    def __init__(self, conn: socket.socket) -> None:
        super().__init__(daemon=True)
        self.conn = conn
        self.evt_seq = proto.SeqCounter()
        self.sts_seq = proto.SeqCounter()   # STS 是应答，不占事件序号，否则上位机会报丢帧
        self.homed = False
        self.busy = False
        self.pos = 0
        self.fault = 0
        self.order: tuple[str, str] | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()

    # ---- 底层发送 ----

    def _send(self, data: bytes) -> None:
        with self._lock:
            try:
                self.conn.sendall(data)
            except OSError:
                self._stop.set()

    def ack(self, seq: int) -> None:
        self._send(proto.ack(seq))

    def nak(self, seq: int, reason: str) -> None:
        self._send(proto.nak(seq, reason))

    def evt(self, op: str, *args: object) -> None:
        self._send(proto.evt(self.evt_seq.next(), op, *args))

    def sts(self, state: str, pos: int, homed: bool, fault: int) -> None:
        """STS 是独立帧类型，不是 EVT 的一种；序号也独立。"""
        self._send(proto.encode("STS", self.sts_seq.next(), state,
                                str(pos), "1" if homed else "0", str(fault)))

    def later(self, delay: float, fn: Callable[[], None]) -> None:
        def run() -> None:
            if not self._stop.wait(delay):
                fn()
        threading.Thread(target=run, daemon=True).start()

    # ---- 主循环 ----

    def run(self) -> None:
        buf = b""
        self.evt("READY")
        try:
            while not self._stop.is_set():
                chunk = self.conn.recv(256)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line:
                        self.handle(line)
        except OSError:
            pass
        finally:
            try:
                self.conn.close()
            except OSError:
                pass

    def handle(self, raw: bytes) -> None:
        try:
            f = proto.decode(raw)
        except proto.FrameError:
            self.nak(0, "CRC")
            return
        if f.kind != "CMD":
            return

        # 先判定该不该拒绝，ACK/NAK 只回一个
        if f.op in ACTIONS and not self.homed:
            self.nak(f.seq, "E07")
            return
        if f.op in ACTIONS and self.busy and f.op != "HOME":
            self.nak(f.seq, "BUSY")
            return

        handler = getattr(self, f"op_{f.op.replace('?', '_q').replace('!', '_e')}", None)
        if handler is None:
            self.nak(f.seq, "E06")
            return

        self.ack(f.seq)
        handler(f.args)

    # ---- 各条指令 ----

    def op_HELLO(self, args: list[str]) -> None:
        self.evt("READY")

    def op_PING(self, args: list[str]) -> None:
        pass

    def op_STATUS_q(self, args: list[str]) -> None:
        state = "RUN" if self.busy else "IDLE"
        self.sts(state, self.pos, self.homed, self.fault)

    def op_HOME(self, args: list[str]) -> None:
        self.busy = True

        def done() -> None:
            self.pos, self.homed, self.busy = 0, True, False
            self.evt("HOME_DONE")
        self.later(0.3, done)

    def op_MOV(self, args: list[str]) -> None:
        target = int(args[0]) if args else 0
        self.busy = True

        def done() -> None:
            self.pos, self.busy = target, False
            self.evt("MOV_DONE", str(target))
        self.later(0.2, done)

    def op_JOG(self, args: list[str]) -> None:
        step = int(args[1]) if len(args) > 1 else 0
        if args and args[0] == "-":
            step = -step
        self.busy = True

        def done() -> None:
            self.pos, self.busy = self.pos + step, False
            self.evt("MOV_DONE", str(self.pos))
        self.later(0.15, done)

    def op_CYL(self, args: list[str]) -> None:
        name = args[0] if args else "?"
        pos = args[1] if len(args) > 1 else "?"
        self.busy = True

        def done() -> None:
            self.busy = False
            self.evt("CYL_DONE", name, pos)
            if name == "ROT" and pos == "1":
                self.evt("SENSOR", "TRAY_BLACK", "1")
            if name == "FLIP" and pos == "1":
                self.evt("SENSOR", "FLIP_LEVEL", "1")
        self.later(0.1, done)

    def op_ORDER(self, args: list[str]) -> None:
        self.order = (args[0] if args else "ANY", args[1] if len(args) > 1 else "ANY")

    def op_START(self, args: list[str]) -> None:
        self.busy = True
        steps: list[tuple[float, Callable[[], None]]] = [
            (0.05, lambda: self.evt("CYL_DONE", "ROT", "1")),
            (0.10, lambda: self.evt("SENSOR", "TRAY_BLACK", "1")),
            (0.20, lambda: self.evt("MOV_DONE", "1200")),
            (0.30, lambda: self.evt("WAIT", "10000")),
            (0.45, lambda: self.evt("CYL_DONE", "FLIP", "1")),
            (0.50, lambda: self.evt("SENSOR", "FLIP_LEVEL", "1")),
            (0.65, lambda: self.evt("CYL_DONE", "PUNCH", "1")),
            (0.80, lambda: (self.evt("CYCLE_DONE"), setattr(self, "busy", False))),
        ]
        for delay, fn in steps:
            self.later(delay, fn)


def main() -> int:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((HOST, PORT))
    srv.listen(1)
    print(f"假从机监听 {HOST}:{PORT}（Ctrl+C 退出）")
    try:
        while True:
            conn, addr = srv.accept()
            print(f"连接来自 {addr[0]}:{addr[1]}")
            FakeBoard(conn).start()
    except KeyboardInterrupt:
        print("\n退出")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
