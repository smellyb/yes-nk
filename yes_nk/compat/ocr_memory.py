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

ONNX_INTRA_OP_THREADS = 4
ONNX_INTER_OP_THREADS = 1
ONNX_ALLOW_SPINNING = "0"
_ORT_PATCH_MARKER = "_yes_nk_ort_session_capped"
_EXECUTOR_PATCH_MARKER = "_yes_nk_create_ocr_patched"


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


def patch_onnxruntime_inference_session(ort_module: Any) -> bool:
    """包装 onnxruntime.InferenceSession，注入 4 线程上限与禁用自旋等待（降低 CPU 占满）。"""
    original_cls = getattr(ort_module, "InferenceSession", None)
    if original_cls is None:
        return False
    if getattr(original_cls, _ORT_PATCH_MARKER, False):
        return True

    class CappedInferenceSession:
        _yes_nk_ort_session_capped = True

        def __init__(
            self,
            path_or_bytes: Any,
            sess_options: Any = None,
            providers: Any = None,
            *args: Any,
            **kwargs: Any,
        ) -> None:
            options = sess_options
            if options is None:
                options_factory = getattr(ort_module, "SessionOptions", None)
                if callable(options_factory):
                    options = options_factory()
            if options is not None:
                try:
                    if not getattr(options, "intra_op_num_threads", 0):
                        options.intra_op_num_threads = ONNX_INTRA_OP_THREADS
                    if not getattr(options, "inter_op_num_threads", 0):
                        options.inter_op_num_threads = ONNX_INTER_OP_THREADS
                    has_cfg = getattr(options, "has_session_config_entry", None)
                    add_cfg = getattr(options, "add_session_config_entry", None)
                    if callable(add_cfg) and not (
                        callable(has_cfg) and has_cfg("session.intra_op.allow_spinning")
                    ):
                        add_cfg("session.intra_op.allow_spinning", ONNX_ALLOW_SPINNING)
                except Exception as exc:
                    logger.info(f"onnxruntime SessionOptions cap skipped: {exc}")
            call_kwargs = dict(kwargs)
            if providers is not None:
                call_kwargs["providers"] = providers
            if options is not None:
                call_kwargs["sess_options"] = options
            self._session = original_cls(path_or_bytes, *args, **call_kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._session, name)

    setattr(CappedInferenceSession, _ORT_PATCH_MARKER, True)
    ort_module.InferenceSession = CappedInferenceSession
    return True


def install_onnxruntime_thread_cap() -> bool:
    """为 onnxruntime 及 TaskExecutor._create_ocr_lib 安装线程与自旋上限补丁。"""
    applied = False
    try:
        import onnxruntime

        applied = patch_onnxruntime_inference_session(onnxruntime) or applied
    except Exception:
        pass

    try:
        from ok.task.TaskExecutor import TaskExecutor
    except Exception:
        return applied

    if not getattr(TaskExecutor._create_ocr_lib, _EXECUTOR_PATCH_MARKER, False):
        original_create_ocr_lib = TaskExecutor._create_ocr_lib

        def capped_create_ocr_lib(self: Any, name: Any) -> Any:
            try:
                import onnxruntime

                patch_onnxruntime_inference_session(onnxruntime)
            except Exception:
                pass
            return original_create_ocr_lib(self, name)

        setattr(capped_create_ocr_lib, _EXECUTOR_PATCH_MARKER, True)
        TaskExecutor._create_ocr_lib = capped_create_ocr_lib  # type: ignore[method-assign]
        applied = True

    return applied
