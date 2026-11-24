"""画面整体变化判定（对齐 YES-BD2 src/utils/screen_unchanged.py）。

用于检测一系列点击或返回动作后，画面是否确实发生变化，避免在无效页面重复死循环。
"""

from __future__ import annotations

from typing import Any

import numpy as np

FRAME_CHANGE_MIN_DIFF = 8.0


def small_screen(frame: Any) -> np.ndarray | None:
    """截取 1/8 灰度缩略图；无有效画面时返回 None。"""
    if frame is None or getattr(frame, "size", 0) == 0 or getattr(frame, "ndim", 0) < 2:
        return None
    if frame.ndim == 2:
        return frame[::8, ::8].astype(np.float32)
    return frame[::8, ::8, :3].mean(axis=2).astype(np.float32)


def screen_changed(before: Any, after: Any) -> bool:
    """比较前后缩略图是否已切换到新画面（缺失画面默认按已变化处理，避免误早退）。"""
    if before is None or after is None or before.shape != after.shape:
        return True
    return float(np.abs(before - after).mean()) >= FRAME_CHANGE_MIN_DIFF
