"""视觉识别的自动检查：用**真实图标模板**合成测试图，看颜色/图标/角度对不对。

现在的测试图是"真图标 + 彩色标签 + 随机旋转 + 噪声 + 模糊"，
比之前的几何图形更接近实际（真实图标是刻花徽章，三个都是圆形，很难分）。

用法：
    uv run python tools\\check_vision.py
    uv run python tools\\check_vision.py --cases 150     # 多跑一些随机角度
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import vision  # noqa: E402
from make_test_parts import scene_from_template  # noqa: E402

FAIL: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'  ok ' if ok else ' FAIL'}  {name}  {detail}")
    if not ok:
        FAIL.append(name)


def angle_diff(a: float, b: float) -> float:
    """两个角度的差，按 90° 取模。

    方形标签 90° 对称，所以 +45° 和 -45° 其实是同一个姿态；
    直接相减会把这种等价情况算成 90° 的大误差。
    """
    return abs(((a - b + 45.0) % 90.0) - 45.0)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=0, help="额外跑多少个随机角度")
    args = ap.parse_args()

    tpl_dir = Path("templates")
    tpl_files = sorted(tpl_dir.glob("ICON*.png"))
    if not tpl_files:
        print("templates/ 里没有模板。先用 tools\\cut_templates.py 从扫描图切出来，")
        print("或者手工放三张 128×128 的 PNG：ICON1.png / ICON2.png / ICON3.png")
        return 1

    matcher = vision.IconMatcher.from_dir(tpl_dir)
    print(f"模板：{matcher.names}")
    check("模板数量是 3", len(matcher.names) == 3, str(len(matcher.names)))

    # ---- 用例：每个图标 × 若干角度 × 两种颜色 ----
    angles = [-60, -45, -30, -15, 0, 15, 30, 45, 60, 90, 135, 180]
    cases: list[tuple[Path, str, float]] = []
    for p in tpl_files:
        for color in ("RED", "BLUE"):
            for a in angles:
                cases.append((p, color, a))
    if args.cases:
        rng = np.random.default_rng(0)
        for _ in range(args.cases):
            cases.append((Path(rng.choice([str(p) for p in tpl_files])),
                          str(rng.choice(["RED", "BLUE"])),
                          float(rng.uniform(-180, 180))))

    n = ok_c = ok_i = ok_a = 0
    worst = 0.0
    t_analyze = 0.0
    misses: list[str] = []
    for path, color, ang in cases:
        frame = scene_from_template(path, color, ang)
        t1 = time.perf_counter()
        r = vision.analyze(frame, matcher)
        t_analyze += time.perf_counter() - t1
        n += 1
        want_icon = path.stem.upper()
        ok_c += r.color == color
        hit = r.icon == want_icon
        ok_i += hit
        want = vision.fold_90(ang)
        diff = angle_diff(r.angle, want)
        worst = max(worst, diff)
        ok_a += diff < 6
        if not hit:
            misses.append(f"{want_icon}@{ang:+.0f}°→{r.icon or '无'}({int(r.icon_score)})")
    dt = t_analyze / n * 1000

    check("颜色全对", ok_c == n, f"{ok_c}/{n}")
    # 图标不强求 100%：ORB 对噪声敏感，150 例实测约 97%（认不出比认错安全，
    # 界面会把"差距小"标黄，可以要求连续几帧一致再下发）。这里卡 95% 防退化。
    rate = ok_i / n
    check("图标准确率 ≥ 95%", rate >= 0.95,
          f"{ok_i}/{n} = {rate*100:.1f}%" + ("" if not misses else f"，失败例：{misses[:3]}"))
    check("角度误差 < 6°", ok_a == n, f"{ok_a}/{n}，最大 {worst:.1f}°")
    check("单帧耗时 < 40ms", dt < 40, f"{dt:.1f} ms/帧")

    # ---- 反例 ----
    blank = np.full((640, 640, 3), 30, np.uint8)
    r = vision.analyze(blank, matcher)
    check("空白画面不乱报", not r.ok, r.reason)

    small = np.full((640, 640, 3), 30, np.uint8)
    cv2.circle(small, (320, 320), 6, (40, 30, 170), -1)
    r = vision.analyze(small, matcher)
    check("小噪点被面积门槛挡掉", not r.ok, r.reason)

    # ---- 没有模板时也要能干活 ----
    r = vision.analyze(scene_from_template(tpl_files[0], "BLUE", 20), None)
    check("没有模板时仍给颜色和角度", r.ok and r.color == "BLUE" and r.icon == "",
          f"{r.color} {r.angle:+.1f}")

    print(f"\n{'全部通过' if not FAIL else '有失败项: ' + ', '.join(FAIL)}")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
