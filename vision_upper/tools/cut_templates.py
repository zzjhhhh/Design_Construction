"""把一张"图标总表"切成一格一格的模板文件。

他用一张扫描/截图把三个图标放在一排发过来，这个脚本负责：
   1. 按列数均分
   2. 每一格自动裁掉白边（找内容的包围盒）
   3. 补成正方形、缩放到 128×128
   4. 存成 templates/ICON1.png、ICON2.png ……

用法：
    uv run python tools/cut_templates.py --src icons_sheet.png --cols 3
    uv run python tools/cut_templates.py --src icons_sheet.png --cols 3 --top 0.75
      --top 表示每格只用上面多少比例（总表下面有"图标1/图标2"这种说明文字时要切掉）
"""
from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np

SIZE = 128
PAD = 6          # 外圈留白，和摆正后的标签边缘分开一点


def clean_lines(img: np.ndarray) -> np.ndarray:
    """把表格线抹白。

    总表是截图，格子之间有细长的直线。它们又长又直，用形态学开运算专门提出来再抹掉，
    比"往里缩一圈"可靠（缩少了留线，缩多了切图标）。
    """
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h, w = bw.shape
    horiz = cv2.morphologyEx(bw, cv2.MORPH_OPEN,
                             cv2.getStructuringElement(cv2.MORPH_RECT, (max(30, w // 4), 1)))
    vert = cv2.morphologyEx(bw, cv2.MORPH_OPEN,
                            cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(30, h // 4))))
    lines = cv2.dilate(horiz | vert, np.ones((3, 3), np.uint8))
    out = img.copy()
    out[lines > 0] = (255, 255, 255)
    return out


def trim(img: np.ndarray) -> np.ndarray:
    """裁掉四周的白边：把"比背景暗"的像素当内容。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    # 用大津阈值分前后景，反相后找非零包围盒
    _, mask = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return img
    x0, x1 = xs.min(), xs.max() + 1
    y0, y1 = ys.min(), ys.max() + 1
    return img[y0:y1, x0:x1]


def square(img: np.ndarray, size: int = SIZE, pad: int = PAD) -> np.ndarray:
    """等比缩放并居中到 size×size 的白底方图。"""
    h, w = img.shape[:2]
    inner = size - pad * 2
    k = inner / max(h, w)
    resized = cv2.resize(img, (max(1, int(round(w * k))), max(1, int(round(h * k)))),
                         interpolation=cv2.INTER_AREA)
    out = np.full((size, size, 3), 255, np.uint8)
    oy = (size - resized.shape[0]) // 2
    ox = (size - resized.shape[1]) // 2
    out[oy:oy + resized.shape[0], ox:ox + resized.shape[1]] = resized
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default="icons_sheet.png")
    ap.add_argument("--cols", type=int, default=3)
    ap.add_argument("--top", type=float, default=0.72, help="每格只用上面多少比例")
    ap.add_argument("--inset", type=float, default=0.03,
                    help="每格先往里缩多少比例，用来去掉表格边框线")
    ap.add_argument("--out", default="templates")
    ap.add_argument("--preview", default="capture/templates_preview.png")
    args = ap.parse_args()

    sheet = cv2.imread(args.src)
    if sheet is None:
        raise SystemExit(f"读不到 {args.src}")
    h, w = sheet.shape[:2]
    print(f"总表 {w}×{h}，切成 {args.cols} 格")

    outdir = Path(args.out)
    outdir.mkdir(exist_ok=True)
    preview: list[np.ndarray] = []

    for i in range(args.cols):
        x0 = int(w * i / args.cols)
        x1 = int(w * (i + 1) / args.cols)
        y1 = int(h * args.top)
        # 先往里缩一圈：总表是带表格线的截图，不缩的话线会被当成"内容"，
        # 裁出来的包围盒就是整格，图标反而缩没了
        ix = int((x1 - x0) * args.inset)
        iy = int(y1 * args.inset)
        cell = sheet[iy:y1 - iy, x0 + ix:x1 - ix]
        cell = trim(clean_lines(cell))
        icon = square(cell)
        name = f"ICON{i + 1}.png"
        cv2.imwrite(str(outdir / name), icon)
        preview.append(icon)
        print(f"  {name} ← x[{x0}:{x1}] 裁完 {cell.shape[1]}×{cell.shape[0]}")

    if preview:
        Path(args.preview).parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(args.preview, np.hstack(preview))
        print(f"预览：{args.preview}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
