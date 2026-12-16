"""支持中文路径与非 ASCII 用户目录的图像读写工具（对齐 YES-BD2 utils/image_io.py）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np


def read(path: str | Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    """读取图像文件（支持含中文的桌面/用户名路径）。"""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return None
    if not data.size:
        return None
    return cv2.imdecode(data, flags)


def write(path: str | Path, image: np.ndarray, params: Any = ()) -> bool:
    """写入图像文件（按扩展名编码，支持含中文路径）。"""
    target = Path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        ext = target.suffix or ".png"
        ok, encoded = cv2.imencode(ext, image, list(params))
        if not ok:
            return False
        encoded.tofile(str(target))
    except (OSError, cv2.error, TypeError, ValueError):
        return False
    return True
