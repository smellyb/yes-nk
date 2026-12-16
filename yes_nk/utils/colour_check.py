"""Does the capture show the game's own colours?

Windows HDR itself is undone by the capture, but RTX HDR, Auto HDR or a
driver colour filter can still change the pixels.  When anchor pictures of
fixed currency icons exist they are compared to a normal-colour reference;
when no anchors have been captured yet (graceful fallback), the check still
reports obvious flat / too-dark / too-bright captures so callers can warn
without blocking the run.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from yes_nk.utils import image_io

ANCHOR_DIR = Path(__file__).resolve().parents[2] / "assets" / "colour_check"
# name, label, 1920x1080 reference box of the icon (NIKKE top bar).
ANCHORS = (
    ("gem", "珠宝", (1031, 44, 31, 24)),
    ("credit", "信用点", (1163, 42, 30, 30)),
    ("dust", "核心粉尘", (1339, 40, 33, 34)),
)
# Pills could shift sideways with longer numbers; keep the vertical search tight.
SEARCH_PAD_X = 60
SEARCH_PAD_Y = 12
ANCHOR_MIN_MATCH = 0.7
QUARTILES = (25, 50, 75)
COLOUR_DISTANCE_MAX = 12.0

# Fallback picture health thresholds (0..255 grey).
HEALTH_FLAT_STD_MAX = 3.0
HEALTH_DARK_MEAN_MAX = 16.0
HEALTH_DARK_P95_MAX = 28.0
HEALTH_BRIGHT_MEAN_MIN = 242.0
HEALTH_BRIGHT_SHARE_MIN = 0.95


@dataclass(frozen=True)
class ColourCheck:
    distance: float | None  # median over the icons found; None = none found
    detail: str
    issue: str = ""  # when no anchors: "flat" / "dark" / "overexposed" / ""

    @property
    def distorted(self) -> bool:
        return self.distance is not None and self.distance > COLOUR_DISTANCE_MAX

    @property
    def degraded(self) -> bool:
        return bool(self.issue)


def _quartiles(pixels: np.ndarray) -> np.ndarray:
    return np.array([np.percentile(pixels[:, c], QUARTILES) for c in range(3)])


def _template_match_response(area, patch, mask):
    """Normalized template response map (same idea as BD2's image_utils)."""
    a = area.astype(np.float32)
    p = patch.astype(np.float32)
    if a.ndim == 3 and p.ndim == 2:
        p = np.repeat(p[..., None], a.shape[2], axis=2)
    if mask is not None:
        m = mask.astype(np.float32)
        if m.ndim == 2 and a.ndim == 3:
            m = np.repeat(m[..., None], a.shape[2], axis=2)
        try:
            return cv2.matchTemplate(a, p, cv2.TM_CCORR_NORMED, mask=m)
        except cv2.error:
            pass
    try:
        return cv2.matchTemplate(a, p, cv2.TM_CCOEFF_NORMED)
    except cv2.error:
        return np.zeros((1, 1), dtype=np.float32)


@lru_cache(maxsize=1)
def _anchors():
    loaded = []
    for name, label, box in ANCHORS:
        patch = image_io.read(ANCHOR_DIR / f"{name}.png")
        mask = image_io.read(ANCHOR_DIR / f"{name}_mask.png", cv2.IMREAD_GRAYSCALE)
        if patch is None or mask is None or mask.shape[:2] != patch.shape[:2]:
            continue
        try:
            loaded.append((label, box, patch, mask, _quartiles(patch[mask > 0])))
        except (IndexError, ValueError):
            continue
    return tuple(loaded)


def picture_health(frame) -> str:
    """Cheap capture sanity: "", "flat", "dark" or "overexposed"."""
    if not isinstance(frame, np.ndarray) or frame.size == 0 or frame.ndim < 2:
        return "flat"
    try:
        bgr = frame[..., :3] if frame.ndim == 3 else frame
        if bgr.ndim == 2:
            bgr = np.repeat(bgr[..., None], 3, axis=2)
        small = cv2.resize(bgr, (320, 180), interpolation=cv2.INTER_AREA)
        grey = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
        mean = float(grey.mean())
        std = float(grey.std())
        p95 = float(np.percentile(grey, 95))
        bright_share = float((grey >= 250).mean())
    except (cv2.error, TypeError, ValueError, IndexError):
        return ""
    if mean <= HEALTH_DARK_MEAN_MAX or p95 <= HEALTH_DARK_P95_MAX:
        return "dark"
    if mean >= HEALTH_BRIGHT_MEAN_MIN or bright_share >= HEALTH_BRIGHT_SHARE_MIN:
        return "overexposed"
    if std <= HEALTH_FLAT_STD_MAX:
        return "flat"
    return ""


_HEALTH_DETAIL = {
    "flat": "画面近乎纯色，可能游戏没有画出画面或窗口被遮挡",
    "dark": "画面过暗，可能游戏黑屏、窗口被遮挡或开着 HDR 滤镜",
    "overexposed": "画面过亮，可能开着 HDR/亮度滤镜",
}


def check_capture_colours(frame) -> ColourCheck:
    """Compare anchor icons with their normal colours; without anchors,
    fall back to a cheap flat / dark / overexposed check."""
    if frame is None or getattr(frame, "size", 0) == 0:
        return ColourCheck(None, "无画面")
    try:
        reference = cv2.resize(frame[:, :, :3], (1920, 1080), interpolation=cv2.INTER_AREA)
    except (cv2.error, TypeError, ValueError, IndexError):
        return ColourCheck(None, "无画面")
    anchors = _anchors()
    distances: list[float] = []
    parts: list[str] = []
    for label, (x, y, w, h), patch, mask, expected in anchors:
        left, top = max(0, x - SEARCH_PAD_X), max(0, y - SEARCH_PAD_Y)
        area = reference[top : y + h + SEARCH_PAD_Y, left : x + w + SEARCH_PAD_X]
        if area.shape[0] < h or area.shape[1] < w or area.shape[0] < patch.shape[0] or area.shape[1] < patch.shape[1]:
            continue
        scores = _template_match_response(area, patch, mask)
        _low, score, _low_at, (dx, dy) = cv2.minMaxLoc(scores)
        if score < ANCHOR_MIN_MATCH:
            parts.append(f"{label}未找到({score:.2f})")
            continue
        found = area[dy : dy + h, dx : dx + w]
        patch_mask = mask > 0
        if found.shape[:2] != patch_mask.shape:
            continue
        pixels = found[patch_mask]
        if pixels.size == 0:
            continue
        distance = float(np.abs(_quartiles(pixels) - expected).mean())
        distances.append(distance)
        parts.append(f"{label}{distance:.1f}")
    if distances:
        return ColourCheck(float(np.median(distances)), "；".join(parts))
    # Graceful fallback: anchors missing/unusable.
    issue = picture_health(frame)
    if issue:
        return ColourCheck(None, _HEALTH_DETAIL.get(issue, issue), issue)
    detail = "；".join(parts) if parts else "未放置颜色参照素材，画面亮度/色彩统计正常"
    return ColourCheck(None, detail, "")


# One distorted read is not enough.  The first frame at a new capture size
# never counts, and two distorted reads in a row are needed.
DISTORTED_READS_NEEDED = 2
RECHECK_SECONDS = 1.0
MAX_READS = 3

_capture_shape: tuple[int, ...] | None = None


def _new_capture_size(frame) -> bool:
    """True for the first frame of this process or of a new capture size."""
    global _capture_shape
    shape = None if frame is None else tuple(frame.shape[:2])
    changed = shape != _capture_shape
    _capture_shape = shape
    return changed


def forget_capture() -> None:
    """The capture restarted: its next frame is a first frame again."""
    global _capture_shape
    _capture_shape = None


def check_settled(frame, capture, sleep, wait: float = RECHECK_SECONDS) -> ColourCheck:
    """check_capture_colours that warns only on lasting distortion."""
    counted = 0
    check = ColourCheck(None, "无画面")
    for attempt in range(MAX_READS):
        if attempt:
            sleep(wait)
            frame = capture()
        first_frame = _new_capture_size(frame)
        check = check_capture_colours(frame)
        if not check.distorted:
            return check
        if not first_frame:
            counted += 1
        if counted >= DISTORTED_READS_NEEDED:
            return check
    return ColourCheck(None, f"{check.detail}（只偶尔偏色，不算）")


_last: ColourCheck | None = None


def remember(check: ColourCheck) -> None:
    global _last
    _last = check


def last_check() -> ColourCheck | None:
    """The latest check of this process (None before the first home screen)."""
    return _last


def distorted_colour_warning(check: ColourCheck) -> str:
    if check.distance is not None:
        return (
            f"画面颜色和游戏原本的颜色差很多（偏差 {check.distance:.0f}，正常 ≤ {COLOUR_DISTANCE_MAX:.0f}）："
            "可能开着 RTX HDR、自动 HDR、显卡的鲜艳度/滤镜或色彩调整。颜色相关的判断可能出错；建议关闭后再跑。"
        )
    if check.issue in _HEALTH_DETAIL:
        return f"{_HEALTH_DETAIL[check.issue]}。"
    return f"画面颜色可能异常：{check.detail}"


__all__ = [
    "ANCHORS",
    "ANCHOR_DIR",
    "COLOUR_DISTANCE_MAX",
    "ColourCheck",
    "HEALTH_BRIGHT_MEAN_MIN",
    "HEALTH_DARK_MEAN_MAX",
    "HEALTH_FLAT_STD_MAX",
    "check_capture_colours",
    "check_settled",
    "distorted_colour_warning",
    "forget_capture",
    "last_check",
    "picture_health",
    "remember",
]
