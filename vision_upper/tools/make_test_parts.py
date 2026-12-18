"""合成测试用的"工件"图：深色背景 + 旋转的彩色方块标签 + 黑色图标。

机械件还没到位，先用它验证识别逻辑是否正确（颜色 / 图标 / 角度）。
它同时被 tools\\check_vision.py 用来自动跑分。

用法：
    uv run python tools\\make_test_parts.py            # 存几张样张到 capture/test
"""
from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# 标签颜色（BGR）。现场偏暗，这里也压暗一点，贴近真实画面
LABEL_BGR = {"RED": (40, 30, 170), "BLUE": (170, 70, 30)}
ICONS = ("ICON1", "ICON2", "ICON3")


def draw_icon(img: np.ndarray, icon: str, center: tuple[int, int], size: int) -> None:
    """在 img 上画一个黑色图标（和模板同形状）。"""
    x, y = center
    r = size // 2
    thick = max(3, size // 12)
    if icon == "ICON1":                              # 三角形
        pts = np.array([[x, y - r], [x + r, y + r], [x - r, y + r]], np.int32)
        cv2.polylines(img, [pts], True, (0, 0, 0), thick, cv2.LINE_AA)
    elif icon == "ICON2":                            # 圆形
        cv2.circle(img, (x, y), r, (0, 0, 0), thick, cv2.LINE_AA)
    else:                                            # 十字
        k = int(r * 0.7)
        cv2.line(img, (x - k, y - k), (x + k, y + k), (0, 0, 0), thick, cv2.LINE_AA)
        cv2.line(img, (x + k, y - k), (x - k, y + k), (0, 0, 0), thick, cv2.LINE_AA)


def make_scene(color: str, icon: str, angle_deg: float,
               size: int = 640, label: int = 190, noise: float = 6.0) -> np.ndarray:
    """合成一张图：深灰背景上摆一个转过的彩色方块标签。"""
    img = np.full((size, size, 3), 30, np.uint8)
    # 背景加点纹理，别让阈值分割太"干净"（现实里总有反光和杂色）
    img = cv2.add(img, np.random.randint(0, 12, img.shape, np.uint8))

    canvas_size = label * 2
    patch = np.full((canvas_size, canvas_size, 3), 30, np.uint8)
    half = label // 2
    cv2.rectangle(patch, (canvas_size // 2 - half, canvas_size // 2 - half),
                  (canvas_size // 2 + half, canvas_size // 2 + half),
                  LABEL_BGR[color], -1)
    draw_icon(patch, icon, (canvas_size // 2, canvas_size // 2), int(label * 0.6))

    M = cv2.getRotationMatrix2D((canvas_size / 2, canvas_size / 2), angle_deg, 1.0)
    rotated = cv2.warpAffine(patch, M, (canvas_size, canvas_size),
                             flags=cv2.INTER_LINEAR,
                             borderMode=cv2.BORDER_CONSTANT,
                             borderValue=(30, 30, 30))

    # 贴到画面中间
    oy = (size - canvas_size) // 2
    ox = (size - canvas_size) // 2
    region = img[oy:oy + canvas_size, ox:ox + canvas_size]
    visible = rotated != 30                                # 只贴不透明部分
    region[visible] = rotated[visible]

    if noise > 0:
        # 注意：不要用 uint8 直接加正态噪声 —— 负数会回绕成 250 左右，整张图就成白噪声了。
        noisy = img.astype(np.int16) + np.random.normal(0, noise, img.shape).astype(np.int16)
        img = np.clip(noisy, 0, 255).astype(np.uint8)
    return cv2.GaussianBlur(img, (3, 3), 0)


def scene_from_template(tpl_path: Path, color: str, angle: float,
                        size: int = 640, label: int = 220) -> np.ndarray:
    """用**真实图标模板**合成一张图：彩色方块标签 + 黑色图标，转过 angle 度。

    这是现在的主力测试图生成器：图标取自 templates/，所以测的是"能不能认出真图标"。
    """
    tpl = cv2.imread(str(tpl_path), cv2.IMREAD_GRAYSCALE)
    side = int(label * 0.66)
    tpl = cv2.resize(tpl, (side, side), interpolation=cv2.INTER_AREA)
    icon = np.zeros((side, side, 3), np.uint8)
    icon[:] = LABEL_BGR[color]
    icon[tpl < 128] = (20, 20, 20)          # 深色像素当印刷

    canvas = label * 2
    patch = np.full((canvas, canvas, 3), 30, np.uint8)
    half = label // 2
    cv2.rectangle(patch, (canvas // 2 - half, canvas // 2 - half),
                  (canvas // 2 + half, canvas // 2 + half), LABEL_BGR[color], -1)
    oy = (canvas - side) // 2
    ox = (canvas - side) // 2
    patch[oy:oy + side, ox:ox + side] = icon

    M = cv2.getRotationMatrix2D((canvas / 2, canvas / 2), angle, 1.0)
    rot = cv2.warpAffine(patch, M, (canvas, canvas),
                         borderMode=cv2.BORDER_CONSTANT, borderValue=(30, 30, 30))

    img = np.full((size, size, 3), 30, np.uint8)
    o = (size - canvas) // 2
    region = img[o:o + canvas, o:o + canvas]
    vis = rot != 30
    region[vis] = rot[vis]
    noisy = img.astype(np.int16) + np.random.normal(0, 5, img.shape).astype(np.int16)
    return cv2.GaussianBlur(np.clip(noisy, 0, 255).astype(np.uint8), (3, 3), 0)


def main() -> int:
    """拿 templates/ 里的真图标，合成几张样张存到 capture/test（人工看一眼用）。"""
    out = Path("capture/test")
    out.mkdir(parents=True, exist_ok=True)
    tpls = sorted(Path("templates").glob("ICON*.png"))
    if not tpls:
        print("templates/ 里没有模板，先跑 tools\\cut_templates.py")
        return 1
    n = 0
    for p in tpls:
        for color, angle in (("RED", 0), ("RED", 23), ("BLUE", 90), ("BLUE", -35)):
            img = scene_from_template(p, color, angle)
            path = out / f"{p.stem}_{color}_{angle:+d}.png"
            cv2.imwrite(str(path), img)
            print(f"  {path}")
            n += 1
    print(f"\n共 {n} 张，在 {out.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
