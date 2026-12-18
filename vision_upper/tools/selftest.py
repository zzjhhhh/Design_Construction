"""comm.py 自测：起一个假从机，把握手、重发、故障码、事件流全跑一遍。

    .venv\\Scripts\\python.exe tools\\selftest.py

不需要任何硬件。
"""

from __future__ import annotations

import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import comm  # noqa: E402
import proto  # noqa: E402
from fake_board import FakeBoard  # noqa: E402

PORT = 5599
ok_count = 0
fail_count = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global ok_count, fail_count
    if cond:
        ok_count += 1
        print(f"  ok   {name}")
    else:
        fail_count += 1
        print(f"  FAIL {name}  {detail}")


def start_board() -> socket.socket:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", PORT))
    srv.listen(1)

    def serve() -> None:
        conn, _ = srv.accept()
        FakeBoard(conn).start()

    threading.Thread(target=serve, daemon=True).start()
    return srv


def start_silent(port: int) -> socket.socket:
    """只接受连接、从不回话的对端，用来测重发超时。"""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(1)

    def serve() -> None:
        conn, _ = srv.accept()
        while conn.recv(256):
            pass

    threading.Thread(target=serve, daemon=True).start()
    return srv


def drain(link: comm.SerialLink, seconds: float) -> list[proto.Frame]:
    """收 seconds 秒内到达的所有事件。"""
    got: list[proto.Frame] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            got.append(link.events.get(timeout=0.02))
        except Exception:
            continue
    return got


def main() -> int:
    srv = start_board()
    link = comm.SerialLink(f"socket://127.0.0.1:{PORT}", boot_delay=0.2,
                           ping_interval=30.0)   # 测试期间别让心跳抢锁
    print("\n[1] 握手")
    link.open()
    check("open() 成功", True)
    check("状态 online", link.state == "online", link.state)
    ready = drain(link, 0.2)
    check("收到 READY", any(f.kind == "EVT" and f.op == "READY" for f in ready),
          str([str(f) for f in ready]))

    print("\n[2] 未回零时拒绝动作（R5）")
    try:
        link.send("START")
        check("START 应被拒", False, "居然成功了")
    except comm.NakError as exc:
        check("回 E07", exc.reason == "E07", exc.reason)

    print("\n[3] 回零 + 状态查询")
    link.send("HOME")
    drain(link, 0.5)
    st = link.status()
    check("STS 帧", st.kind == "STS", st.kind)
    check("homed=1", st.args[1] == "1", str(st.args))   # args = [pos, homed, fault]

    print("\n[4] 完整流程的事件流")
    link.send("ORDER", "RED", "ICON2")
    link.send("START")
    events = drain(link, 1.2)
    ops = [f.op for f in events if f.kind == "EVT"]
    for want in ("CYL_DONE", "SENSOR", "MOV_DONE", "WAIT", "CYCLE_DONE"):
        check(f"收到 {want}", want in ops, str(ops))
    black = [f for f in events if f.op == "SENSOR" and f.args[:1] == ["TRAY_BLACK"]]
    check("TRAY_BLACK=1", bool(black) and black[0].args[1] == "1", str(black))
    wait = [f for f in events if f.op == "WAIT"]
    check("WAIT=10000", bool(wait) and wait[0].args[0] == "10000", str(wait))

    print("\n[5] 坏帧不进事件队列")
    link._write(b"CMD,999,PING*00\n")     # 故意错的校验
    junk = drain(link, 0.3)
    check("坏帧被丢弃", not any(f.seq == 999 for f in junk), str([str(f) for f in junk]))

    print("\n[6] 未知指令回 NAK，不是超时")
    try:
        link.send("ZZZ")
        check("ZZZ 应被拒", False)
    except comm.NakError as exc:
        check("回 E06", exc.reason == "E06", exc.reason)

    print("\n[7] 对端不答时，按 500 ms × 3 次放弃（R2）")
    silent = start_silent(PORT + 1)
    dead = comm.SerialLink(f"socket://127.0.0.1:{PORT + 1}", boot_delay=0.05,
                           ping_interval=30.0, ack_timeout=0.15, retries=2,
                           hello_retries=2, hello_timeout=0.15)
    t0 = time.monotonic()
    try:
        dead.open()                 # 握手就会失败
        check("应超时", False, "居然握手成功")
    except comm.AckTimeout as exc:
        elapsed = time.monotonic() - t0
        check("抛 AckTimeout", True)
        check("等够了 3 次", elapsed >= 0.45, f"{elapsed:.2f}s")
        check("错误信息含 HELLO", "HELLO" in str(exc), str(exc))
    finally:
        dead.close()
        silent.close()

    link.close()
    srv.close()
    print(f"\n{ok_count} 通过 / {fail_count} 失败")
    return 1 if fail_count else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    raise SystemExit(main())
