"""限制 OpenVINO CPU OCR 编译核缓存大小与 OCR/OpenCV 线程上限（对齐 YES-BD2 src/compat/ocr_memory.py）。

1. onnxocr 在 CPU 插件上使用动态输入尺寸，默认最多保留 5000 份已编译内核导致内存暴涨。
   将 CPU_RUNTIME_CACHE_CAPACITY 上限设为 100 可将长时运行内存稳定在合理水平。
2. OpenVINO CPU 编译未指定线程时默认拉满全部逻辑核（本机 6C/12T：INFERENCE_NUM_THREADS=0
   → 12 线程），与游戏/DWM/RDP/Qt/抓帧线程严重争抢。这里为 CPU 编译注入
   INFERENCE_NUM_THREADS=min(4, max(2, cpu_count // 2)) 与 NUM_STREAMS=1。
3. OpenCV（cv2.matchTemplate 等）默认 getNumThreads()=12，同样用 cv2.setNumThreads 限流。
   环境变量 NK_OCR_THREADS / NK_CV2_THREADS 可分别覆盖两处上限。
"""

from __future__ import annotations

import logging
import os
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

# OpenVINO / OpenCV 线程上限（环境变量可覆盖）
THREAD_CAP_ENV = "NK_OCR_THREADS"
CV2_THREADS_ENV = "NK_CV2_THREADS"
INFERENCE_NUM_THREADS_KEY = "INFERENCE_NUM_THREADS"
NUM_STREAMS_KEY = "NUM_STREAMS"
NUM_STREAMS = 1
DEFAULT_THREAD_CAP = 4
_THREAD_PATCH_MARKER = "_yes_nk_ov_thread_capped"
_CV2_PATCH_MARKER = "_yes_nk_cv2_threads_capped"


def default_thread_cap(cpu_count: int | None = None) -> int:
    """``min(4, max(2, cpu_count // 2))``：12 线程 -> 4，8 线程 -> 4，4 线程 -> 2。"""
    count = int(cpu_count if cpu_count is not None else (os.cpu_count() or 4))
    return min(DEFAULT_THREAD_CAP, max(2, count // 2))


def _env_positive_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return int(default)


def ocr_thread_cap() -> int:
    """OpenVINO CPU 推理线程上限（``NK_OCR_THREADS`` 可覆盖）。"""
    return _env_positive_int(THREAD_CAP_ENV, default_thread_cap())


def cv2_thread_cap() -> int:
    """OpenCV 并行线程上限（``NK_CV2_THREADS`` 可覆盖，缺省同 OCR 上限）。"""
    return _env_positive_int(CV2_THREADS_ENV, default_thread_cap())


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


def patch_core_thread_cap(
    core_class: type,
    threads: int | None = None,
    num_streams: int = NUM_STREAMS,
) -> None:
    """为未显式指定线程数的 CPU 编译调用注入 INFERENCE_NUM_THREADS / NUM_STREAMS（幂等）。

    仅当 ``device_name`` 以 ``CPU`` 开头（或 config 为 dict/None）时注入；调用方已显式给出的
    ``INFERENCE_NUM_THREADS`` / ``NUM_STREAMS`` 一律保留（``setdefault``）。
    """
    if getattr(core_class, _THREAD_PATCH_MARKER, False):
        return
    original_compile_model = core_class.compile_model
    fixed_threads = threads

    def capped_thread_compile_model(
        self: Any,
        model: Any,
        device_name: Any = None,
        config: Any = None,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        if _is_cpu(device_name) and (config is None or isinstance(config, dict)):
            config = dict(config or {})
            config.setdefault(INFERENCE_NUM_THREADS_KEY, fixed_threads if fixed_threads is not None else ocr_thread_cap())
            config.setdefault(NUM_STREAMS_KEY, num_streams)
        if device_name is None and config is None:
            return original_compile_model(self, model, *args, **kwargs)
        if config is None:
            return original_compile_model(self, model, device_name, *args, **kwargs)
        return original_compile_model(self, model, device_name, config, *args, **kwargs)

    core_class.compile_model = capped_thread_compile_model  # type: ignore[method-assign]
    setattr(core_class, _THREAD_PATCH_MARKER, True)


def _openvino_core_classes() -> list[type]:
    """返回已安装 OpenVINO 的 Core 类（``openvino.Core`` 及旧版 ``openvino.runtime.Core``，去重）。"""
    classes: list[type] = []
    try:
        import openvino

        core_class = getattr(openvino, "Core", None)
        if isinstance(core_class, type) and core_class not in classes:
            classes.append(core_class)
    except Exception:
        pass
    try:
        import openvino.runtime as ov_runtime  # type: ignore[import-not-found]

        core_class = getattr(ov_runtime, "Core", None)
        if isinstance(core_class, type) and core_class not in classes:
            classes.append(core_class)
    except Exception:
        pass
    return classes


def install_ocr_memory_cap() -> bool:
    """安装 OpenVINO CPU 编译缓存上限 + 线程上限补丁（未安装 openvino 时静默返回 False）。"""
    try:
        import openvino  # noqa: F401
    except Exception as exc:
        logger.info(f"openvino not available, OCR cache cap skipped: {exc}")
        return False
    classes = _openvino_core_classes()
    if not classes:
        return False
    for core_class in classes:
        patch_core_compile_model(core_class)
        patch_core_thread_cap(core_class)
    return True


def install_openvino_thread_cap() -> bool:
    """仅为 OpenVINO CPU 编译安装线程上限补丁（未安装 openvino 时静默返回 False）。"""
    classes = _openvino_core_classes()
    if not classes:
        return False
    for core_class in classes:
        patch_core_thread_cap(core_class)
    return True


def cap_cv2_threads(limit: int | None = None, force: bool = False) -> int | None:
    """把 OpenCV 内部并行线程数限制到 ``limit``（缺省 ``cv2_thread_cap()``），返回生效线程数。

    幂等：已打标且 ``force=False`` 时直接返回当前值；无 cv2 时返回 None。
    """
    try:
        import cv2
    except Exception:
        return None
    if getattr(cv2, _CV2_PATCH_MARKER, False) and not force:
        try:
            return int(cv2.getNumThreads())
        except Exception:
            return None
    target = max(1, int(limit) if limit is not None else cv2_thread_cap())
    try:
        cv2.setNumThreads(target)
    except Exception as exc:
        logger.info(f"cv2.setNumThreads cap skipped: {exc}")
        return None
    setattr(cv2, _CV2_PATCH_MARKER, True)
    try:
        current = int(cv2.getNumThreads())
    except Exception:
        current = target
    if current != target:
        logger.info(f"cv2 threads cap requested {target} but got {current}")
    return current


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
    """为 onnxruntime、OpenVINO、OpenCV 及 TaskExecutor._create_ocr_lib 安装线程与自旋上限补丁。"""
    applied = False
    try:
        import onnxruntime

        applied = patch_onnxruntime_inference_session(onnxruntime) or applied
    except Exception:
        pass

    # 本机未安装 onnxruntime（OCR 走 onnxocr + OpenVINO），真正生效的线程上限在这里：
    applied = install_openvino_thread_cap() or applied
    applied = (cap_cv2_threads() is not None) or applied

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
            try:
                install_openvino_thread_cap()
            except Exception:
                pass
            return original_create_ocr_lib(self, name)

        setattr(capped_create_ocr_lib, _EXECUTOR_PATCH_MARKER, True)
        TaskExecutor._create_ocr_lib = capped_create_ocr_lib  # type: ignore[method-assign]
        applied = True

    return applied
