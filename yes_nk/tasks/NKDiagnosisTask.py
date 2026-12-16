"""NIKKE 性能与识别延迟诊断任务（对齐 YES-BD2 tasks/BD2DiagnosisTask.py）。"""

from __future__ import annotations

from typing import Any

from yes_nk.compat.auto_hdr_registry import get_game_auto_hdr
from yes_nk.tasks.BaseNikkeTask import _StandaloneExecutorStub

try:
    from ok import DiagnosisTask as _OkDiagnosisTask

    _HAS_OK_DIAG = True
except Exception:  # pragma: no cover
    _HAS_OK_DIAG = False

    class _OkDiagnosisTask:  # type: ignore[no-redef]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            _ = (args, kwargs)
            self.name = "Diagnosis"
            self.description = "Performance Test"
            self.info: dict[str, Any] = {}

        def run(self) -> bool:
            return True


try:
    from qfluentwidgets import FluentIcon

    _BOOK_ICON = FluentIcon.BOOK_SHELF
except Exception:  # pragma: no cover
    _BOOK_ICON = None


class NKDiagnosisTask(_OkDiagnosisTask):
    """持续测量当前窗口的抓图延迟、OCR 耗时、FPS、CPU 与内存占用。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if _HAS_OK_DIAG and not args and "executor" not in kwargs and "app" not in kwargs:
            args = (_StandaloneExecutorStub(), None)
        super().__init__(*args, **kwargs)
        self.name = "NIKKE 性能诊断"
        self.description = "实时测试后台抓图帧率、OCR 耗时与资源占用。"
        self.group_name = "测试"
        if _BOOK_ICON is not None:
            self.group_icon = _BOOK_ICON


def collect_environment_diagnostics(game_exe_path: str = "") -> dict[str, Any]:
    """汇总当前环境 AutoHDR 注册表状态、HDR WGC 封装与 OCR 运行时优化状态（纯只读诊断）。"""
    hdr_registry_status = "unset"
    if str(game_exe_path or "").strip():
        try:
            hdr_registry_status = get_game_auto_hdr(game_exe_path)
        except Exception as exc:
            hdr_registry_status = f"error: {exc}"

    ort_capped = False
    try:
        import onnxruntime

        ort_capped = bool(getattr(onnxruntime.InferenceSession, "_yes_nk_ort_session_capped", False))
    except Exception:
        pass

    ov_capped = False
    try:
        import openvino

        ov_capped = bool(getattr(openvino.Core, "_ok_nk_runtime_cache_capped", False))
    except Exception:
        pass

    hdr_wgc_active = False
    try:
        from ok.device.capture_methods import update as capture_update
        from yes_nk.capture.hdr_wgc import HdrAwareWindowsGraphicsCapture

        hdr_wgc_active = (
            getattr(capture_update, "WindowsGraphicsCaptureMethod", None)
            is HdrAwareWindowsGraphicsCapture
        )
    except Exception:
        pass

    return {
        "auto_hdr_registry": hdr_registry_status,
        "hdr_wgc_active": hdr_wgc_active,
        "onnxruntime_threads_capped": ort_capped,
        "openvino_cache_capped": ov_capped,
    }
