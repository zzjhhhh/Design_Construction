"""上位机 ↔ 单片机 通信协议 v1.0 —— 参考实现（编码/解码/校验）。

这份文件的唯一职责：让两边对同一串字节的理解完全一致。
上位机直接 import 使用；电控照着附录里的 C 版本对齐即可。

帧格式：类型,序号,操作[,参数...][*校验]\n
校验：从帧首字符逐字节异或，直到 '*' 之前，输出 2 位大写十六进制。
"""

from __future__ import annotations

import functools
from dataclasses import dataclass, field

MAX_FRAME = 64          # 含 '\n'
CHECKSUM_ENABLED = True # 关闭后解码接受无 '*' 的帧（调试模式）

TYPES = frozenset({"CMD", "ACK", "NAK", "EVT", "STS", "TXT"})
RESERVED = (",", "*", "\r", "\n")


class FrameError(ValueError):
    """帧不合法：超长、类型未知、字段非法、校验不符。"""


def checksum(payload: str) -> int:
    """异或校验，payload 不含 '*' 和行尾。"""
    return functools.reduce(lambda acc, ch: acc ^ ord(ch), payload, 0)


def _guard_field(text: str) -> None:
    if any(ch in text for ch in RESERVED):
        raise FrameError(f"字段不能包含 {RESERVED}: {text!r}")


def encode(kind: str, seq: int, op: str, *args: object) -> bytes:
    """组装一帧，返回含行尾的字节串。"""
    if kind not in TYPES:
        raise FrameError(f"未知类型: {kind}")
    if not 0 <= seq <= 999:
        raise FrameError(f"序号越界(0-999): {seq}")

    # ACK 帧不带操作与参数：ACK,017
    parts = [kind, f"{seq:03d}"] if kind == "ACK" else [kind, f"{seq:03d}", op, *(str(a) for a in args)]
    for p in parts:
        _guard_field(p)

    payload = ",".join(parts)
    frame = f"{payload}*{checksum(payload):02X}\n" if CHECKSUM_ENABLED else f"{payload}\n"
    if len(frame.encode()) > MAX_FRAME:
        raise FrameError(f"帧超长({len(frame)}>{MAX_FRAME}): {frame!r}")
    return frame.encode("ascii")


def encode_raw(line: str) -> bytes:
    """原样送出（不含校验），仅调试用。"""
    return (line + "\n").encode("ascii")


@dataclass
class Frame:
    kind: str
    seq: int
    op: str
    args: list[str] = field(default_factory=list)

    @property
    def is_reply(self) -> bool:
        return self.kind in ("ACK", "NAK")

    def __str__(self) -> str:
        parts = [self.kind, f"{self.seq:03d}"]
        if self.op:
            parts.append(self.op)
        parts.extend(self.args)
        return ",".join(parts)


def decode(line: str | bytes) -> Frame:
    """解析一行（可带行尾，也可不带）。不合法就抛 FrameError。"""
    if isinstance(line, bytes):
        try:
            line = line.decode("ascii")
        except UnicodeDecodeError as exc:
            raise FrameError(f"非 ASCII 帧: {exc}") from exc

    line = line.rstrip("\r\n")
    if not line:
        raise FrameError("空帧")
    if len(line.encode()) + 1 > MAX_FRAME:
        raise FrameError(f"帧超长: {len(line) + 1} > {MAX_FRAME}")

    payload, star, tail = line.partition("*")
    if star:
        if len(tail) != 2:
            raise FrameError(f"校验位格式错误: {tail!r}")
        try:
            want = int(tail, 16)
        except ValueError as exc:
            raise FrameError(f"校验位非十六进制: {tail!r}") from exc
        got = checksum(payload)
        if got != want:
            raise FrameError(f"校验不符: 期望 {want:02X} 实得 {got:02X}")
    elif CHECKSUM_ENABLED:
        raise FrameError("缺少校验位")

    parts = payload.split(",")
    if len(parts) < 2:
        raise FrameError(f"字段不足: {payload!r}")
    kind, seq_s, *rest = parts
    if kind not in TYPES:
        raise FrameError(f"未知类型: {kind!r}")
    if not seq_s.isdigit() or len(seq_s) != 3:
        raise FrameError(f"序号格式错误: {seq_s!r}")
    if kind == "ACK":
        if rest:
            raise FrameError(f"ACK 不应带参数: {payload!r}")
        return Frame(kind=kind, seq=int(seq_s), op="")
    if not rest:
        raise FrameError(f"缺少操作字段: {payload!r}")
    return Frame(kind=kind, seq=int(seq_s), op=rest[0], args=rest[1:])


class SeqCounter:
    """0-999 循环序号。"""

    def __init__(self, start: int = 0) -> None:
        self._n = start % 1000

    def next(self) -> int:
        n = self._n
        self._n = (self._n + 1) % 1000
        return n


# ---- 便捷构造 -------------------------------------------------------------

def cmd(seq: int, op: str, *args: object) -> bytes:
    return encode("CMD", seq, op, *args)


def ack(seq: int) -> bytes:
    return encode("ACK", seq, "")


def nak(seq: int, reason: str) -> bytes:
    return encode("NAK", seq, reason)


def evt(seq: int, op: str, *args: object) -> bytes:
    return encode("EVT", seq, op, *args)


if __name__ == "__main__":
    # 自测：协议文档 3.1 节的测试向量必须逐字节对上
    VECTORS = [
        "CMD,017,ORDER,RED,ICON2*58",
        "CMD,018,MOV,1200,300*17",
        "CMD,019,CYL,FLIP,1*06",
        "CMD,020,STATUS?*53",
        "CMD,021,START*39",
        "CMD,022,HOME*75",
        "ACK,017*53",
        "NAK,022,BUSY*69",
        "NAK,019,NOT_HOMED*3D",
        "EVT,002,READY*3E",
        "EVT,003,MOV_DONE,1200*50",
        "EVT,004,CYL_DONE,FLIP,1*58",
        "EVT,005,SENSOR,FLIP_LEVEL,1*4F",
        "EVT,006,HOME_DONE*21",
        "EVT,007,FAULT,TIMEOUT*4D",
        "STS,000,IDLE,0,1,0*7D",
        # v1.1 新增：转盘换格与翻转水平位联锁
        "CMD,018,CYL,ROT,1*5D",
        "EVT,012,SENSOR,FLIP_LEVEL,1*49",
        "EVT,014,CYCLE_DONE*7D",
        # TRAY_BLACK 翻案后新增：转盘颜色光电
        "EVT,010,SENSOR,TRAY_BLACK,1*57",
        # 位置 2 模拟涂油：10 s 等待型工序
        "EVT,012,WAIT,10000*62",
    ]
    bad = 0
    for v in VECTORS:
        f = decode(v)
        rebuilt = str(f) + f"*{checksum(str(f)):02X}"
        ok = rebuilt == v
        bad += not ok
        print(("ok  " if ok else "FAIL") + f"  {v:<40} -> {f.kind}/{f.seq}/{f.op}/{f.args}")

    assert cmd(17, "ORDER", "RED", "ICON2") == b"CMD,017,ORDER,RED,ICON2*58\n"
    assert nak(22, "BUSY") == b"NAK,022,BUSY*69\n"
    assert encode("CMD", 21, "START") == b"CMD,021,START*39\n"
    print(f"\n{len(VECTORS) - bad}/{len(VECTORS)} 向量通过，构造器断言通过")
