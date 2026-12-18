"""检查日志分隔条能连续拖到最大，并且和「最大化」按钮是同一个终态。

验证的事：
  1) 初始状态正常（110，内容区完整）
  2) 连续拖动：每拖一点日志就长一点，没有"卡住""跳变"的段落
  3) 拖到顶 = 最大化（内容区 0，按钮变「还原」）
  4) 往下拖能连续退回来
  5) 双击复位、按钮一键拉到顶再还原
  6) 拖动过程中右列不被压扁（按钮挤成一堆）
  7) 日志配色：错误红、提示黄、正常不上色，切主题跟着换

用法（会短暂弹出一个窗口，跑完自动关）：
    .venv\\Scripts\\python.exe tools\\check_splitter.py

注意这个脚本会跑十几次布局重排，所以**每步操作后都要等界面真的算完**再读数，
否则读到的是上一帧的高度，"日志 + 内容区 = 常数"这类断言就会偶发红。
"""
from __future__ import annotations

import sys
import time
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import customtkinter as ctk  # noqa: E402

from ui_main import LOG_DEFAULT_H, LOG_MIN_H, App  # noqa: E402

FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'  ok ' if ok else ' FAIL'}  {name}  {detail}")
    if not ok:
        FAIL.append(name)


def settle(app: App, need: int = 3, limit: int = 60) -> None:
    """等界面把这轮布局真正算完。

    只调 update() 不够：它可能赶在网格重排之前返回，读到的还是上一帧的高度。
    这里每次让出 15ms 再 update()，连续 need 次量到同一组高度才算稳。
    """
    same, prev = 0, None
    for _ in range(limit):
        app.update()
        cur = (app.content.winfo_height(), app.log_box.winfo_height())
        same = same + 1 if cur == prev else 0
        if same >= need:
            return
        prev = cur
        time.sleep(0.015)


def press(app: App, y: int) -> None:
    app._split_press(types.SimpleNamespace(y_root=y))


def drag(app: App, y: int) -> None:
    app._split_drag(types.SimpleNamespace(y_root=y))
    settle(app)


def main() -> int:
    app = App()
    settle(app)

    # 窗口刚建好时内容区高度可能还是半成品，等它稳定到"像样"的数值再开测
    for _ in range(80):
        if app._content_h() > 300:
            break
        time.sleep(0.02)
        settle(app)

    scale = ctk.ScalingTracker.get_window_scaling(app) or 1.0
    print(f"窗口 {app.winfo_width()}x{app.winfo_height()} 物理 / 缩放 {scale}")
    print(f"初始：日志 {app._log_h()} / 内容区 {app._content_h():.0f} / 上限 {app._log_max()}")

    check("初始日志高度", app._log_h() == LOG_DEFAULT_H, f"{app._log_h()}px")
    check("初始内容区完整", app._content_h() >= 400, f"{app._content_h():.0f}px")
    check("初始按钮是「最大化」", app.btn_log_max.cget("text") == "最大化")

    # ---- 1. 一路往上拖，每 20px 记一笔 ----
    press(app, 1200)
    pairs: list[tuple[int, int]] = []
    for dy in range(0, 401, 20):
        drag(app, 1200 - dy)
        pairs.append((app._log_h(), round(app._content_h())))

    mono = all(b[0] >= a[0] for a, b in zip(pairs, pairs[1:]))
    check("日志高度一路单调变大", mono, f"{pairs[0][0]} → {pairs[-1][0]}")
    sums = [log + content for log, content in pairs]
    check("日志 + 内容区 ≈ 常数（说明是连续让位，不是跳变）",
          max(sums) - min(sums) <= 3, f"{min(sums)}~{max(sums)}")
    moves = [b[0] - a[0] for a, b in zip(pairs, pairs[1:])]
    check("每一小段拖动的涨幅和拖动距离一致（约 20px）",
          all(18 <= m <= 22 for m in moves), f"涨幅 {min(moves)}~{max(moves)}px")
    check("拖动中右列没被压扁",
          app.right_box.winfo_height() >= app.right_box.winfo_reqheight() - 1,
          f"{app.right_box.winfo_height()} vs 需要 {app.right_box.winfo_reqheight()}")
    check("拖动中视频区跟着变矮（内容区每步都重摆）",
          app.video_box.winfo_height() < 300, f"{app.video_box.winfo_height()}px")
    app._split_release()
    settle(app)
    check("松手后视频区停在最终大小",
          60 <= app.video_box.winfo_height() <= 140, f"{app.video_box.winfo_height()}px")

    # ---- 2. 拖到顶 = 最大化 ----
    drag(app, 1200 - 500)
    check("拖到顶：日志 = 上限", app._log_h() == app._log_max(), f"{app._log_h()}px")
    check("拖到顶：内容区让到 0", app._content_h() < 2, f"{app._content_h():.0f}px")
    check("拖到顶：按钮变「还原」", app.btn_log_max.cget("text") == "还原")
    check("拖到顶：握把提示变了", "往下拖" in app._grip.cget("text"), app._grip.cget("text"))

    # ---- 3. 往下拖回来 ----
    press(app, 400)
    lows = []
    for dy in range(0, 601, 25):
        drag(app, 400 + dy)
        lows.append(app._log_h())
    check("往下拖日志一路变小", all(b <= a for a, b in zip(lows, lows[1:])),
          f"{lows[0]} → {lows[-1]}")
    check("拖到底停在上限值", app._log_h() == LOG_MIN_H, f"{app._log_h()}px")

    # ---- 4. 双击复位 ----
    app._split_reset()
    settle(app)
    check("双击回到默认高度", app._log_h() == LOG_DEFAULT_H, f"{app._log_h()}px")
    check("复位后按钮回到「最大化」", app.btn_log_max.cget("text") == "最大化")

    # ---- 5. 按钮 = 同一件事 ----
    app._toggle_log_max()
    settle(app)
    check("按钮拉到顶：日志 = 上限", app._log_h() == app._log_max(), f"{app._log_h()}px")
    app._toggle_log_max()
    settle(app)
    check("按钮还原：回到 110", app._log_h() == LOG_DEFAULT_H, f"{app._log_h()}px")
    check("按钮还原：内容区回来了", app._content_h() >= 400, f"{app._content_h():.0f}px")

    # ---- 6. 日志配色：错误红、提示黄、正常不上色 ----
    app._clear_log()
    app._log("← NAK,019,NOT_HOMED*3D")
    app._log("← EVT,003,HOME_DONE*3C")
    app._log("上一条指令还没回，等等")
    settle(app)

    box = app.log_box._textbox

    def lines_with(tag: str) -> list[str]:
        rng = box.tag_ranges(tag)
        return [box.get(rng[i], rng[i + 1]) for i in range(0, len(rng), 2)]

    err = lines_with("error")
    warn = lines_with("warn")
    check("被拒绝（NAK）的行标红", any("NAK" in s for s in err), err[0] if err else "无")
    check("正常事件行不上色", not any("HOME_DONE" in s for s in err + warn))
    check("提示行标黄", any("还没回" in s for s in warn))
    dark_color = box.tag_configure("error")["foreground"][-1]
    app._toggle_theme()
    settle(app)
    light_color = box.tag_configure("error")["foreground"][-1]
    check("切主题后红色跟着换", dark_color != light_color, f"{dark_color} → {light_color}")

    # ---- 7. 清空按钮真的能清（disabled 时 delete 是空操作，踩过） ----
    app._clear_log()
    settle(app)
    check("清空按钮真的清空了", box.get("1.0", "end-1c").strip() == "",
          repr(box.get("1.0", "end-1c"))[:40])

    app.destroy()
    print(f"\n{'全部通过' if not FAIL else '有失败项: ' + ', '.join(FAIL)}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
