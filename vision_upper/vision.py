"""视觉识别：颜色 + 图标 + 角度。

任务（任务书第 6 页）：相机俯视托盘上的工件，认出**颜色（红/蓝）**、**图标（1/2/3）**，
以及工件**转过多少度**，把这三个结果交给上位机做判定和下发。

整体思路（四步）：

    1. 找颜色      HSV 阈值分割 → 红/蓝两套阈值 → 取面积最大的那块
    2. 摆正        minAreaRect 得到最小外接矩形 → 透视变换扭成 256×256 的正方形
    3. 认图标      ORB 特征点 + 暴力匹配（比值检验），三张模板里挑最像的
    4. 算角度      外接矩形的角度（取负、折进 ±45°）

第 3 步为什么用 ORB：真实图标是三个**刻花的圆形徽章**，彼此都是圆、里面全是细文字。
先试过"二值化后比形状重合度"和"灰度相关系数"，实测都分不开（12/36、14/36），
换成 ORB 之后 36/36（详见 docs/视觉识别设计与实现.md）。

注意：HSV 阈值和图标模板都是**按现在这套图**定的，现场光照/工件变了要重新标定，
标定步骤见同一份文档的第 6 节。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

# 摆正后的正方形边长。256 而不是 128：图标上的刻花很细，128 会糊掉，
# 而 ORB 提不到特征点就认不出图标（实测 128 时一张图只有 10 个点）。
PATCH = 256

# 模板的最大边长：太大没必要，读进来会统一缩到这个范围
TPL_MAX = 400

# 归一化后图标的边长：模板和查询图都缩到这个尺寸再提特征，尺度就统一了
ICON_SIZE = 256

# HSV 阈值（OpenCV 的 H 是 0~179）。红色跨 0°，所以要两段拼起来。
COLOR_RANGES: dict[str, list[tuple[tuple[int, int, int], tuple[int, int, int]]]] = {
    "RED": [((0, 70, 40), (10, 255, 255)),
            ((170, 70, 40), (179, 255, 255))],
    "BLUE": [((100, 80, 40), (130, 255, 255))],
}

# 面积小于"画面 × 这个比例"的色块当噪声
MIN_AREA_FRAC = 0.002


@dataclass
class Part:
    """找到的一块颜色区域。"""
    color: str
    mask: np.ndarray
    contour: np.ndarray
    rect: tuple[tuple[float, float], tuple[float, float], float]
    area: float


@dataclass
class VisionResult:
    """一次识别的结果。界面直接拿这个对象显示/下发。"""
    ok: bool = False
    color: str = ""            # "RED" / "BLUE"
    icon: str = ""             # "ICON1" / "ICON2" / "ICON3"
    angle: float = 0.0         # 工件相对水平方向的旋转角（逆时针为正），-45~45
    center: tuple[int, int] = (0, 0)
    area: float = 0.0
    color_score: float = 0.0   # 颜色区域的"干净程度"，0~1
    icon_score: float = 0.0    # 图标匹配上的特征点数量
    icon_margin: float = 0.0   # 第一名比第二名多几个点（信心指标）
    reason: str = ""           # 不 ok / 不确定时说明原因
    patch: np.ndarray | None = field(default=None, repr=False)  # 摆正后的图，调试用


# --------------------------------------------------------------------- 找颜色
def color_mask(hsv: np.ndarray, color: str) -> np.ndarray:
    """按颜色做阈值分割。红色是两段阈值求并集。"""
    mask = np.zeros(hsv.shape[:2], np.uint8)
    for lo, hi in COLOR_RANGES[color]:
        mask |= cv2.inRange(hsv, np.array(lo, np.uint8), np.array(hi, np.uint8))
    # 开运算去掉噪点，闭运算补上图标挖出来的洞
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    return mask


def find_parts(frame: np.ndarray, min_area_frac: float = MIN_AREA_FRAC) -> list[Part]:
    """找出画面里所有红/蓝色块，按面积从大到小排。"""
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    h, w = frame.shape[:2]
    min_area = h * w * min_area_frac

    parts: list[Part] = []
    for color in COLOR_RANGES:
        mask = color_mask(hsv, color)
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in contours:
            area = cv2.contourArea(c)
            if area < min_area:
                continue
            rect = cv2.minAreaRect(c)
            parts.append(Part(color=color, mask=mask, contour=c, rect=rect, area=area))
    parts.sort(key=lambda p: p.area, reverse=True)
    return parts


# --------------------------------------------------------------------- 摆正
def _order_box(box: np.ndarray) -> np.ndarray:
    """把外接矩形的四个点排成固定顺序，方便做透视变换。

    先按角度排序，再取最左上的点当起点，这样得到的顺序是
    "左上 → 右上 → 右下 → 左下"（允许整体旋转 90° 的倍数）。
    """
    pts = box.reshape(4, 2)
    center = pts.mean(axis=0)
    angles = np.arctan2(pts[:, 1] - center[1], pts[:, 0] - center[0])
    pts = pts[np.argsort(angles)]                 # 逆时针排一圈
    start = int(np.argmin(pts.sum(axis=1)))       # 左上角
    pts = np.roll(pts, -start, axis=0)
    return pts.astype(np.float32)


def rectify(frame: np.ndarray, rect, size: int = PATCH) -> np.ndarray:
    """把最小外接矩形扭成 size×size 的正方形，同时去掉旋转和尺度。"""
    box = cv2.boxPoints(rect)
    src = _order_box(box)
    dst = np.float32([[0, 0], [size, 0], [size, size], [0, size]])
    M = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(frame, M, (size, size))


def normalize_patch(patch: np.ndarray) -> np.ndarray:
    """转灰度 + 轻度模糊，压掉颜色差异（不做直方图均衡，会把噪声放大）。"""
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    return cv2.GaussianBlur(gray, (3, 3), 0)


# --------------------------------------------------------------------- 认图标
def icon_roi(gray: np.ndarray) -> np.ndarray:
    """裁出"图标那块"：比底色暗一大截的像素的外接框（带一点外扩）。

    为什么要裁：标签上的图标只占标签的一部分，相机远近不同它的大小差别很大。
    统一裁到图标本身再缩到固定尺寸，模板和查询图的尺度就一致了，
    ORB 只需要在一个尺度上比（不然要试好几个倍数，还容易卡在门槛下）。

    用中位数定阈值而不是 Otsu：摆正后的图四角可能带进背景（背景比标签还暗），
    Otsu 会把背景也算成前景，外接框就撑成整张图。
    """
    g = cv2.GaussianBlur(gray, (5, 5), 0)
    base = float(np.median(g))
    mask = (g < max(8.0, base * 0.6)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    ys, xs = np.nonzero(mask)
    if len(xs) < 50:
        return gray                         # 找不到像样的前景，就用整张
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    w, h = x1 - x0, y1 - y0
    if w < gray.shape[1] * 0.2 or h < gray.shape[0] * 0.2:
        return gray                         # 框太小，可能是噪声
    pad = int(0.04 * max(w, h))
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1 = min(gray.shape[1], x1 + pad)
    y1 = min(gray.shape[0], y1 + pad)
    return gray[y0:y1, x0:x1]


class IconMatcher:
    """用 ORB 特征点认图标。

    为什么不用形状重合度（Dice）或灰度相关系数：那两种先要把图标二值化/对齐，
    对付"三角形/圆形"这种几何图还行，**真实图标是刻花的圆形徽章**，三个都是圆、
    里面全是细文字，二值化之后彼此长得一样。实测（3 图标 × 6 角度 × 2 颜色 = 36 例）：

        形状 Dice     12/36
        灰度相关      14/36
        ORB 特征点    36/36

    ORB 抓的是"局部纹理"，正好适合这种细节丰富的徽章；而且它本身带旋转不变性，
    不用再试四个 90° 朝向。
    """

    MIN_GOOD = 3         # 好匹配点少于这个数就认为没认出来（正确时一般 8~15 个，错的 ≤1）
    RATIO = 0.75         # Lowe 比值检验：最近/次近 < 0.75 才算好匹配

    def __init__(self, templates: dict[str, np.ndarray] | None = None) -> None:
        self._orb = cv2.ORB_create(nfeatures=800)
        self._bf = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
        # 每张模板存 4 个朝向：方形标签摆正之后，图标可能相对模板转了 0/90/180/270
        # （方形的对称性），ORB 的旋转不变性在这种"只有几十个特征点"的情况下不完全靠得住，
        # 干脆四个朝向都建描述符，匹配时取最好的那个。
        self._tpl: dict[str, list[tuple]] = {}
        for name, img in (templates or {}).items():
            variants: list[tuple] = []
            for k in range(4):
                kp, des = self._orb.detectAndCompute(self._prep(np.rot90(img, k)), None)
                if des is not None and len(kp) >= 10:
                    variants.append((kp, des))
            if variants:
                self._tpl[name] = variants

    @classmethod
    def from_dir(cls, dir_path: str | Path = "templates") -> "IconMatcher":
        return cls(load_templates(dir_path))

    @property
    def empty(self) -> bool:
        return not self._tpl

    @property
    def names(self) -> list[str]:
        return sorted(self._tpl)

    @staticmethod
    def _prep(gray: np.ndarray) -> np.ndarray:
        """裁到图标本身 → 统一缩到 ICON_SIZE → 轻度模糊。

        "统一尺寸"这一步是关键：模板的图标和照片里的图标大小差好几倍，
        不归一化的话 ORB 得在好几个尺度上试，而且经常卡在门槛下面。
        归一化之后单尺度就够了。
        """
        crop = icon_roi(gray)
        crop = cv2.resize(crop, (ICON_SIZE, ICON_SIZE), interpolation=cv2.INTER_CUBIC)
        return cv2.GaussianBlur(crop, (3, 3), 0)

    def match(self, patch_gray: np.ndarray) -> tuple[str, float, float]:
        """返回 (图标名, 好匹配点数, 与第二名的差距)。认不出来时名字是空串。"""
        if not self._tpl:
            return "", 0.0, 0.0
        kp, des = self._orb.detectAndCompute(self._prep(patch_gray), None)
        if des is None or len(kp) < 5:
            return "", 0.0, 0.0

        counts: dict[str, int] = {}
        for name, variants in self._tpl.items():
            best = 0
            for _vk, td in variants:
                pairs = self._bf.knnMatch(des, td, k=2)
                n = sum(1 for p in pairs
                        if len(p) == 2 and p[0].distance < self.RATIO * p[1].distance)
                best = max(best, n)
            counts[name] = best

        ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
        best_name, best_n = ranked[0]
        second = ranked[1][1] if len(ranked) > 1 else 0
        if best_n < self.MIN_GOOD:
            return "", float(best_n), float(best_n - second)
        return best_name, float(best_n), float(best_n - second)


def load_templates(dir_path: str | Path = "templates") -> dict[str, np.ndarray]:
    """读模板：templates/ICON1.png … 保持原尺寸（最多缩到 TPL_MAX），转灰度。

    **不要强行缩到 256**：模板缩小会把刻花的细节抹掉，ORB 就提不到特征点了
    （实测缩到 128 时，一张图只剩 10 个关键点，直接认不出）。
    """
    out: dict[str, np.ndarray] = {}
    d = Path(dir_path)
    if not d.is_dir():
        return out
    for p in sorted(d.glob("*.png")):
        img = cv2.imread(str(p), cv2.IMREAD_GRAYSCALE)
        if img is None:
            continue
        h, w = img.shape[:2]
        if max(h, w) > TPL_MAX:
            k = TPL_MAX / max(h, w)
            img = cv2.resize(img, (max(1, int(w * k)), max(1, int(h * k))),
                             interpolation=cv2.INTER_AREA)
        out[p.stem.upper()] = img
    return out


# --------------------------------------------------------------------- 角度
def normalize_angle(deg: float) -> float:
    """把角度收进 (-180, 180]。"""
    deg = float(deg) % 360.0
    if deg > 180.0:
        deg -= 360.0
    return deg


def fold_90(deg: float) -> float:
    """把角度折进 (-45, 45]。

    方形标签有 90° 的旋转对称性：转 0°、90°、180°、270° 看起来是同一个正方形。
    所以"这个工件转了多少度"严格说只能确定到 90° 以内 —— 再往上就是四个朝向里
    哪个的问题，那是图标的事，不该混进角度里。对外就报旋转角，范围 (-45, 45]。
    """
    return (float(deg) + 45.0) % 90.0 - 45.0


def rect_angle(rect) -> float:
    """最小外接矩形的角度，统一到 (-90, 90]。

    OpenCV 不同版本给的角度范围不一样（有的 0~90，有的 -90~0），
    这里不管它原本是什么，先归一化再用。
    """
    return normalize_angle(rect[2] + 90.0) - 90.0


# --------------------------------------------------------------------- 主流程
def analyze(frame: np.ndarray, matcher: "IconMatcher | dict | None",
            min_area_frac: float = MIN_AREA_FRAC) -> VisionResult:
    """一张图 → 一个结论。界面隔几帧调一次就行。

    matcher 可以是 IconMatcher（推荐，描述符只算一次），
    也可以直接传 {名字: 灰度模板} 的字典（内部会临时建一个，适合一次性调用）。
    """
    res = VisionResult()
    if frame is None or frame.size == 0:
        res.reason = "空图"
        return res

    parts = find_parts(frame, min_area_frac)
    if not parts:
        res.reason = "没找到红/蓝目标"
        return res

    part = parts[0]                     # 面积最大的那块当工件
    res.color = part.color
    res.center = (int(part.rect[0][0]), int(part.rect[0][1]))
    res.area = part.area

    # 这块颜色干不干净：轮廓面积 / 外接矩形面积（正方形标签应该接近 1）
    rect_area = part.rect[1][0] * part.rect[1][1]
    res.color_score = float(part.area / rect_area) if rect_area > 0 else 0.0

    patch = rectify(frame, part.rect)
    res.patch = patch

    if isinstance(matcher, dict):
        matcher = IconMatcher(matcher) if matcher else None

    if matcher is not None and not matcher.empty:
        icon, score, margin = matcher.match(normalize_patch(patch))
        res.icon, res.icon_score, res.icon_margin = icon, score, margin
        if not icon:
            res.reason = f"图标认不出（最高只有 {int(score)} 个匹配点）"
        elif margin < 3:
            res.reason = f"图标不好分（只比第二名多 {int(margin)} 个点）"
    else:
        res.reason = "没有模板，只能给颜色和角度"

    # 角度：minAreaRect 给的角度和"工件转了多少"是反的（它描述的是外接框），
    # 取负号才是我们想要的"工件相对水平的旋转角"。范围受方形标签的 90° 对称性限制。
    res.angle = fold_90(-rect_angle(part.rect))

    res.ok = True
    return res


# --------------------------------------------------------------------- 画出来
def draw_result(frame: np.ndarray, res: VisionResult) -> np.ndarray:
    """在画面上画出结果，调试和演示都用它。"""
    out = frame.copy()
    if not res.ok:
        cv2.putText(out, res.reason or "no result", (20, 40),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 255), 2)
        return out

    cx, cy = res.center
    color = (0, 0, 255) if res.color == "RED" else (255, 0, 0)
    cv2.drawMarker(out, (cx, cy), color, cv2.MARKER_CROSS, 24, 2)

    # 角度用一条从中心出发的线表示，线的方向就是工件的"上方"
    rad = np.deg2rad(res.angle - 90)
    L = 90
    cv2.line(out, (cx, cy), (int(cx + L * np.cos(rad)), int(cy + L * np.sin(rad))),
             color, 3)

    text = f"{res.color} {res.icon or '?'} {res.angle:+.1f}deg"
    cv2.putText(out, text, (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 0.9, color, 2)
    if res.icon and res.icon_margin < 3:
        cv2.putText(out, f"icon unsure: +{int(res.icon_margin)} matches", (20, 76),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 200, 255), 2)
    return out


def to_dict(res: VisionResult) -> dict:
    """给界面/日志用的字典（角度保留一位小数）。"""
    return {
        "ok": res.ok,
        "color": res.color,
        "icon": res.icon,
        "angle": round(res.angle, 1),
        "center": list(res.center),
        "color_score": round(res.color_score, 3),
        "icon_score": round(res.icon_score, 1),
        "icon_margin": round(res.icon_margin, 1),
        "reason": res.reason,
    }
