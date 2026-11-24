"""限制 OpenVINO CPU OCR 编译核缓存大小（对齐 YES-BD2 src/compat/ocr_memory.py）。

onnxocr 在 CPU 插件上使用动态输入尺寸，默认最多保留 5000 份已编译内核导致内存暴涨。
将 CPU_RUNTIME_CACHE_CAPACITY 上限设为 100 可将长时运行内存稳定在合理水平。
"""

from __future__ import annotations

import logging
from typing import Any

try:
    from ok.util.logger import Logger

    logger = Logger.get_logger(__name__)
except Exception:  # pragma: no cover
    logger = logging.getLogger(__name__)

CPU_RUNTIME_CACHE_CAPACITY = 100
CACHE_CAPACITY_KEY = "CPU_RUNTIME_CACHE_CAPACITY"
_PATCH_MARKER = "_ok_nk_runtime_cache_capped"


def _is_cpu(device_name: object) -> bool:
    return isinstance(device_name, str) and device_name.upper().startswith("CPU")


def patch_core_compile_model(core_class: type) -> None:
    """为所有未显式指定缓存上限的 CPU 编译调用注入容量上限。"""
    if getattr(core_class, _PATCH_MARKER, False):
        return
    original_compile_model = core_class.compile_model

    def capped_compile_model(
        self: Any,
        model: Any,
        device_name: Any = None,
        config: Any = None,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        if _is_cpu(device_name) and (config is None or isinstance(config, dict)):
            config = dict(config or {})
            config.setdefault(CACHE_CAPACITY_KEY, CPU_RUNTIME_CACHE_CAPACITY)
        if device_name is None and config is None:
            return original_compile_model(self, model, *args, **kwargs)
        if config is None:
            return original_compile_model(self, model, device_name, *args, **kwargs)
        return original_compile_model(self, model, device_name, config, *args, **kwargs)

    core_class.compile_model = capped_compile_model  # type: ignore[method-assign]
    setattr(core_class, _PATCH_MARKER, True)


def install_ocr_memory_cap() -> bool:
    """安装 OpenVINO CPU 编译缓存上限补丁（未安装 openvino 时静默返回 False）。"""
    try:
        import openvino
    except Exception as exc:
        logger.info(f"openvino not available, OCR cache cap skipped: {exc}")
        return False
    patch_core_compile_model(openvino.Core)
    return True
