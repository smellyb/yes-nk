"""小字区域 OCR 预放大与窄带尺寸量化工具（纯 Python + 可选 Box，适配 1080p/900p 低分辨率缩放）。"""

from __future__ import annotations

import math
from typing import Any

REF_WIDTH = 2560
REF_HEIGHT = 1440
TILE_LIMIT = 960
UPSCALE_MAX = 2.0
BAND_HEIGHT_STEP = 32


class ScaledBox:
    """无 ok.feature.Box 依赖时的轻量返回框对象。"""

    def __init__(self, x: int, y: int, width: int, height: int, confidence: float = 1.0, name: str = "") -> None:
        self.x = int(x)
        self.y = int(y)
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.confidence = float(confidence)
        self.name = str(name)


def _new_box(x: int, y: int, width: int, height: int, confidence: float, name: str) -> Any:
    try:
        from ok.feature.Box import Box

        return Box(x, y, max(1, width), max(1, height), confidence=confidence, name=name)
    except Exception:
        return ScaledBox(x, y, width, height, confidence=confidence, name=name)


def screen_scale(
    width: int,
    height: int,
    ref_w: int = REF_WIDTH,
    ref_h: int = REF_HEIGHT,
) -> float:
    """计算当前画面相对 2560x1440 基准分辨率的等比缩放系数；无效尺寸返回 0.0。"""
    w, h = int(width or 0), int(height or 0)
    if w <= 0 or h <= 0 or ref_w <= 0 or ref_h <= 0:
        return 0.0
    return min(float(w) / float(ref_w), float(h) / float(ref_h))


def compute_ocr_upscale(
    box_w: int,
    box_h: int,
    frame_w: int,
    frame_h: int,
) -> float:
    """计算喂给 OCR 检测器前的小字裁剪区预放大倍数（1440p 及以上不放大，低分辨率最高补到 2.0 倍）。"""
    scale = screen_scale(frame_w, frame_h)
    if scale <= 0.0 or scale >= 1.0:
        return 1.0
    longest = max(int(box_w or 0), int(box_h or 0), 1)
    return min(UPSCALE_MAX, max(1.0, float(TILE_LIMIT) / float(longest)))


def quantize_band_height(height: int, step: int = BAND_HEIGHT_STEP) -> int:
    """按固定像素档位向上取整裁剪高度，将动态尺寸收敛到有限集合以减少 OpenVINO CPU 内核重编译。"""
    h = max(1, int(height or 1))
    q = max(1, int(step or 1))
    return int(math.ceil(h / q) * q)


def map_crop_box_to_frame(
    item: Any,
    offset_x: int,
    offset_y: int,
    scale: float,
) -> Any:
    """将放大裁剪图上的 OCR 结果框按 `scale` 缩小并加回 `(offset_x, offset_y)` 还原为整图坐标。"""
    factor = float(scale) if scale and float(scale) > 0.0 else 1.0
    ix = float(getattr(item, "x", 0.0)) / factor + float(offset_x)
    iy = float(getattr(item, "y", 0.0)) / factor + float(offset_y)
    iw = max(1.0, float(getattr(item, "width", 1.0)) / factor)
    ih = max(1.0, float(getattr(item, "height", 1.0)) / factor)
    conf = float(getattr(item, "confidence", 1.0) or 1.0)
    name = str(getattr(item, "name", "") or "")
    return _new_box(
        int(round(ix)),
        int(round(iy)),
        max(1, int(round(iw))),
        max(1, int(round(ih))),
        confidence=conf,
        name=name,
    )
