"""Fix-R2-3 回归测试：抓帧源头 C-contiguous BGR、OCR/OpenVINO/cv2 线程上限、exe TTL 缓存与 frame_recorder 锁外拷贝。

覆盖的四组性能热点修复：
1. ``yes_nk/capture/hdr_wgc.py``：8-bit 路径直接输出 C-contiguous 3 通道 BGR（cv2 BGRA2BGR），
   fp16 路径查表后输出 3 通道 BGR（省 Alpha），``HDR_CHECK_SECONDS`` 提升到 15s；
2. ``yes_nk/compat/ocr_memory.py``：OpenVINO CPU 编译注入 ``INFERENCE_NUM_THREADS``/``NUM_STREAMS``
   （支持 ``NK_OCR_THREADS`` 覆盖）与 ``cv2.setNumThreads`` 限流；
3. ``yes_nk/compat/windows_graphics.py``：``get_exe_by_hwnd`` 按 ``(hwnd, pid)`` 做 TTL 缓存，
   ``WGC_PULL_INTERVAL`` 放宽到 12ms；
4. ``yes_nk/utils/frame_recorder.py``：整帧拷贝移出 ``_lock``，连续 3 通道帧走 memcpy 快路径。

跑法（共享 Python）：
    & D:\\ANTIGRAVITY\\yes-bd2\\data\\apps\\yes-bd2\\python\\python.exe -m unittest tests.test_capture_thread_perf -v
"""

from __future__ import annotations

import ctypes
import json
import os
import statistics
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import cv2
import numpy as np

from yes_nk.compat.runtime_env import ensure_ok_runtime_on_path

ensure_ok_runtime_on_path()

from yes_nk.capture import hdr_wgc as hdr
from yes_nk.compat import ocr_memory, windows_graphics as wgc
from yes_nk.utils import frame_recorder


# ---------------------------------------------------------------------------
# 1. hdr_wgc：抓帧源头直接输出 C-contiguous 3 通道 BGR
# ---------------------------------------------------------------------------


class FrameConversionTests(unittest.TestCase):
    def test_bgra_view_to_bgr_contiguous_matches_and_layout(self):
        rng = np.random.default_rng(1234)
        cases = [(1, 1, 3), (3, 5, 8), (13, 7, 40), (31, 17, 128), (64, 48, 5), (1920, 1080, 128)]
        for width, height, pad in cases:
            buf = rng.integers(0, 256, size=(height, width + pad, 4), dtype=np.uint8)
            view4 = buf[:, : width]
            if pad and height > 1:
                self.assertFalse(view4.flags["C_CONTIGUOUS"])
            out = hdr.bgra_to_bgr_contiguous(view4)
            self.assertEqual(out.shape, (height, width, 3))
            self.assertEqual(out.dtype, np.uint8)
            self.assertTrue(out.flags["C_CONTIGUOUS"])
            self.assertFalse(np.shares_memory(out, buf))
            np.testing.assert_array_equal(out, buf[:, :width, :3])
            # ok 的 BaseCaptureMethod.get_frame 只对 4 通道帧切 [:,:,:3]；3 通道原样返回。
            sub = out[:, :, :3]
            self.assertTrue(sub.flags["C_CONTIGUOUS"])
            self.assertTrue(np.shares_memory(sub, out))
            # 整行切片仍是零拷贝 C-contiguous；ok crop_image 的 2D 裁剪视图行内像素连续
            # （strides=(full_w*3, 3, 1)），下游 frame_recorder 有对应的逐行 memcpy 快路径。
            rows_only = out[max(0, height // 4) : max(1, (height * 3) // 4)]
            self.assertTrue(rows_only.flags["C_CONTIGUOUS"])
            self.assertTrue(np.shares_memory(rows_only, out))
            y0, y1 = max(0, height // 4), max(1, (height * 3) // 4)
            x0, x1 = max(0, width // 4), max(1, (width * 3) // 4)
            cropped = out[y0:y1, x0:x1]
            self.assertEqual(cropped.strides[1:], (3, 1))
            self.assertEqual(cropped.shape, (y1 - y0, x1 - x0, 3))

    def test_bgra_to_bgr_contiguous_numpy_fallback_without_cv2(self):
        rng = np.random.default_rng(7)
        buf = rng.integers(0, 256, size=(9, 20, 4), dtype=np.uint8)
        view4 = buf[:, :13]
        expected = buf[:, :13, :3].copy()
        with mock.patch.object(hdr, "cv2", None):
            out = hdr.bgra_to_bgr_contiguous(view4)
        self.assertEqual(out.shape, (9, 13, 3))
        self.assertTrue(out.flags["C_CONTIGUOUS"])
        np.testing.assert_array_equal(out, expected)

    def test_contiguous_3ch_fast_path_beats_strided_view_copy(self):
        """1080p：C-contiguous 3 通道拷贝（~1.5ms）应显著快于旧 strided 4→3 视图拷贝（~11ms）。"""
        rng = np.random.default_rng(3)
        width, height, pad = 1920, 1080, 128
        buf = rng.integers(0, 256, size=(height, width + pad, 4), dtype=np.uint8)
        view4 = buf[:, :width]
        bgr = hdr.bgra_to_bgr_contiguous(view4)  # 新抓帧路径产物：连续 3 通道
        self.assertTrue(bgr.flags["C_CONTIGUOUS"])

        def bench(fn, n=5):
            samples = []
            for _ in range(n):
                t0 = time.perf_counter()
                fn()
                samples.append((time.perf_counter() - t0) * 1000)
            return statistics.median(samples)

        new_ms = bench(lambda: frame_recorder._frame_to_bgr_contiguous(bgr))
        old_view = view4[:, :, :3]  # 旧抓帧路径：4 通道帧被 ok 切出来的 strided 3 通道视图
        self.assertFalse(old_view.flags["C_CONTIGUOUS"])
        old_ms = bench(lambda: np.array(old_view, copy=True, order="C"))
        print(
            f"\n[perf] 1080p frame copy: contiguous-3ch={new_ms:.2f}ms "
            f"vs legacy strided 4->3 view={old_ms:.2f}ms"
        )
        self.assertLess(new_ms, old_ms * 0.6)
        self.assertLess(new_ms, 15.0)

    def test_float16_helpers_keep_legacy_bgra_and_add_bgr(self):
        rng = np.random.default_rng(44)
        raw = rng.integers(0, 65536, size=(5, 7, 4), dtype=np.uint16)
        lut = hdr.srgb_lut_for_float16(1.0)
        # 旧函数必须原样保留 4 通道 BGRA + alpha=255（test_engine_compat 直接断言）
        bgra = hdr.float16_rgba_to_bgra(raw, lut)
        self.assertEqual(bgra.shape, (5, 7, 4))
        self.assertEqual(bgra.dtype, np.uint8)
        np.testing.assert_array_equal(bgra[:, :, 3], 255)
        # 新函数输出 3 通道 C-contiguous BGR，取值与旧函数前 3 通道一致
        bgr = hdr.float16_rgba_to_bgr(raw, lut)
        self.assertEqual(bgr.shape, (5, 7, 3))
        self.assertEqual(bgr.dtype, np.uint8)
        self.assertTrue(bgr.flags["C_CONTIGUOUS"])
        np.testing.assert_array_equal(bgr, bgra[:, :, :3])
        with mock.patch.object(hdr, "cv2", None):
            bgr_np = hdr.float16_rgba_to_bgr(raw, lut)
        self.assertTrue(bgr_np.flags["C_CONTIGUOUS"])
        np.testing.assert_array_equal(bgr_np, bgr)


class ConvertDxFrameTests(unittest.TestCase):
    """用 mock D3D 纹理驱动 ``HdrAwareWindowsGraphicsCapture.convert_dx_frame`` 的两条读回路径。"""

    W, H = 37, 21

    def _make_capture(self, width: int, height: int, fmt: int):
        class Desc(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint) for name in ("Format", "Width", "Height")]

        desc = Desc(fmt, width, height)
        tex, surface = mock.Mock(), mock.Mock()
        tex.GetDesc.return_value = desc
        surface.astype.return_value.GetInterface.return_value.astype.return_value = tex
        size = NS(Width=width, Height=height)
        cap = object.__new__(hdr.HdrAwareWindowsGraphicsCapture)
        cap.dxdevice, cap.immediatedc, cap.d3d11 = mock.Mock(), mock.Mock(), mock.Mock()
        cap.IDirect3DDxgiInterfaceAccess = object()
        cap.last_size, cap.cputex, cap._cputex_key = size, None, None
        cap._stale_surface_frames = 0
        cap._ok_nk_pending_reset = None
        cap._hdr_lut = None
        frame = NS(ContentSize=size, Surface=surface)
        return cap, desc, frame, tex

    def test_convert_dx_frame_8bit_returns_contiguous_3ch_bgr(self):
        width, height = self.W, self.H
        pad_cols = 16
        rowpitch = (width + pad_cols) * 4
        cap, desc, frame, tex = self._make_capture(width, height, 87)  # B8G8R8A8_UNORM
        rng = np.random.default_rng(42)
        mapped = rng.integers(0, 256, size=(height, rowpitch // 4, 4), dtype=np.uint8)
        cap.immediatedc.Map.return_value = NS(pData=4096, RowPitch=rowpitch)
        with mock.patch.object(hdr.np.ctypeslib, "as_array", side_effect=lambda *a, **k: mapped) as as_array:
            out = cap.convert_dx_frame(frame)
        as_array.assert_called_once()
        self.assertIsNotNone(out)
        self.assertEqual(out.shape, (height, width, 3))
        self.assertEqual(out.dtype, np.uint8)
        self.assertTrue(out.flags["C_CONTIGUOUS"])
        self.assertFalse(np.shares_memory(out, mapped))
        np.testing.assert_array_equal(out, mapped[:, :width, :3])
        # ok BaseCaptureMethod.get_frame 对 3 通道帧原样返回；crop_image 视图布局见 FrameConversionTests
        slice3 = out[:, :, :3]
        self.assertTrue(slice3.flags["C_CONTIGUOUS"])
        self.assertTrue(np.shares_memory(slice3, out))
        rows_only = out[2 : height - 1]
        self.assertTrue(rows_only.flags["C_CONTIGUOUS"])
        cropped = out[2 : height - 1, 3 : width - 2]
        self.assertEqual(cropped.shape, (height - 3, width - 5, 3))
        self.assertEqual(cropped.strides[1:], (3, 1))
        cap.immediatedc.Unmap.assert_called_once()
        tex.Release.assert_called_once()

    def test_convert_dx_frame_fp16_returns_contiguous_3ch_bgr(self):
        width, height = self.W, self.H
        pad_px = 2
        rowpitch = (width + pad_px) * 8
        cap, desc, frame, tex = self._make_capture(width, height, hdr.DXGI_FORMAT_R16G16B16A16_FLOAT)
        rng = np.random.default_rng(43)
        raw_bits = rng.integers(0, 65536, size=(height, rowpitch // 8, 4), dtype=np.uint16)
        cap.immediatedc.Map.return_value = NS(pData=4096, RowPitch=rowpitch)
        lut = hdr.srgb_lut_for_float16(1.0)
        cap._hdr_lut = lut
        with mock.patch.object(hdr.np.ctypeslib, "as_array", side_effect=lambda *a, **k: raw_bits):
            out = cap.convert_dx_frame(frame)
        expected_rgb = lut[raw_bits[:, :width, :3]]
        expected = np.ascontiguousarray(expected_rgb[:, :, ::-1])
        self.assertIsNotNone(out)
        self.assertEqual(out.shape, (height, width, 3))
        self.assertEqual(out.dtype, np.uint8)
        self.assertTrue(out.flags["C_CONTIGUOUS"])
        np.testing.assert_array_equal(out, expected)
        cap.immediatedc.Unmap.assert_called_once()
        tex.Release.assert_called_once()


class TuningConstantsTests(unittest.TestCase):
    def test_poll_and_hdr_check_intervals(self):
        self.assertEqual(hdr.HDR_CHECK_SECONDS, 15.0)
        self.assertEqual(wgc.WGC_PULL_INTERVAL, 0.012)
        self.assertGreater(wgc.WGC_PULL_INTERVAL, 0.004)


# ---------------------------------------------------------------------------
# 2. ocr_memory：OpenVINO 线程上限 + cv2 线程限流
# ---------------------------------------------------------------------------


class _RecordingCore:
    def compile_model(self, model, device_name=None, config=None, *, weights=None):
        return {
            "model": model,
            "device": device_name,
            "config": dict(config) if isinstance(config, dict) else config,
            "weights": weights,
        }


class ThreadCapTests(unittest.TestCase):
    def test_default_thread_cap_formula(self):
        self.assertEqual(ocr_memory.default_thread_cap(12), 4)
        self.assertEqual(ocr_memory.default_thread_cap(8), 4)
        self.assertEqual(ocr_memory.default_thread_cap(6), 3)
        self.assertEqual(ocr_memory.default_thread_cap(4), 2)
        self.assertEqual(ocr_memory.default_thread_cap(2), 2)
        self.assertEqual(ocr_memory.default_thread_cap(1), 2)
        self.assertEqual(ocr_memory.default_thread_cap(32), 4)
        self.assertEqual(ocr_memory.DEFAULT_THREAD_CAP, 4)
        self.assertEqual(ocr_memory.NUM_STREAMS, 1)

    def test_env_overrides_and_invalid_values_fallback(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(ocr_memory.THREAD_CAP_ENV, None)
            os.environ.pop(ocr_memory.CV2_THREADS_ENV, None)
            expected = ocr_memory.default_thread_cap()
            self.assertEqual(ocr_memory.ocr_thread_cap(), expected)
            self.assertEqual(ocr_memory.cv2_thread_cap(), expected)
        with mock.patch.dict(os.environ, {ocr_memory.THREAD_CAP_ENV: "3", ocr_memory.CV2_THREADS_ENV: "2"}):
            self.assertEqual(ocr_memory.ocr_thread_cap(), 3)
            self.assertEqual(ocr_memory.cv2_thread_cap(), 2)
        for bad in ("", "abc", "0", "-4", "2.5"):
            with mock.patch.dict(os.environ, {ocr_memory.THREAD_CAP_ENV: bad, ocr_memory.CV2_THREADS_ENV: bad}):
                self.assertEqual(ocr_memory.ocr_thread_cap(), ocr_memory.default_thread_cap())
                self.assertEqual(ocr_memory.cv2_thread_cap(), ocr_memory.default_thread_cap())

    def test_patch_core_thread_cap_injects_defaults_and_respects_explicit(self):
        ocr_memory.patch_core_thread_cap(_RecordingCore)
        wrapped = _RecordingCore.compile_model
        ocr_memory.patch_core_thread_cap(_RecordingCore)  # 幂等：不叠加第二层包装
        self.assertIs(_RecordingCore.compile_model, wrapped)
        self.assertTrue(getattr(_RecordingCore, ocr_memory._THREAD_PATCH_MARKER, False))

        core = _RecordingCore()
        cap = ocr_memory.ocr_thread_cap()
        # 1) 默认（config=None）CPU 编译：注入线程上限与单流
        out = core.compile_model(model="m", device_name="CPU")
        self.assertEqual(out["config"][ocr_memory.INFERENCE_NUM_THREADS_KEY], cap)
        self.assertEqual(out["config"][ocr_memory.NUM_STREAMS_KEY], 1)
        # 2) 位置参数 + 调用方已有其它 config 项：只补缺、不改别的键
        out = core.compile_model("m", "CPU", {"PERFORMANCE_HINT": "LATENCY"})
        self.assertEqual(out["config"]["PERFORMANCE_HINT"], "LATENCY")
        self.assertEqual(out["config"][ocr_memory.INFERENCE_NUM_THREADS_KEY], cap)
        self.assertEqual(out["config"][ocr_memory.NUM_STREAMS_KEY], 1)
        # 3) 调用方显式给出的线程数/流数必须保留（setdefault）
        out = core.compile_model("m", "CPU", {"INFERENCE_NUM_THREADS": 2, "NUM_STREAMS": 2})
        self.assertEqual(out["config"]["INFERENCE_NUM_THREADS"], 2)
        self.assertEqual(out["config"]["NUM_STREAMS"], 2)
        # 4) 非 CPU 设备不注入
        out = core.compile_model("m", "GPU.0")
        self.assertIsNone(out["config"])
        # 5) 关键字形式 + weights 透传
        out = core.compile_model(model="m", device_name="CPU", weights="w")
        self.assertEqual(out["weights"], "w")
        self.assertEqual(out["config"][ocr_memory.INFERENCE_NUM_THREADS_KEY], cap)

    def test_patch_core_thread_cap_explicit_threads_and_cache_patch_stack(self):
        ocr_memory.patch_core_compile_model(_RecordingCore)
        ocr_memory.patch_core_thread_cap(_RecordingCore)
        out = _RecordingCore().compile_model(model="m", device_name="CPU")
        self.assertEqual(out["config"][ocr_memory.CACHE_CAPACITY_KEY], ocr_memory.CPU_RUNTIME_CACHE_CAPACITY)
        self.assertEqual(out["config"][ocr_memory.INFERENCE_NUM_THREADS_KEY], ocr_memory.ocr_thread_cap())
        self.assertEqual(out["config"][ocr_memory.NUM_STREAMS_KEY], 1)

        class FixedCore:
            def compile_model(self, model, device_name=None, config=None, *, weights=None):
                return dict(config or {})

        ocr_memory.patch_core_thread_cap(FixedCore, threads=3)
        self.assertEqual(FixedCore().compile_model("m", "CPU"), {
            ocr_memory.INFERENCE_NUM_THREADS_KEY: 3,
            ocr_memory.NUM_STREAMS_KEY: 1,
        })
        self.assertEqual(FixedCore().compile_model("m", "CPU", {"INFERENCE_NUM_THREADS": 6}),
                         {"INFERENCE_NUM_THREADS": 6, ocr_memory.NUM_STREAMS_KEY: 1})

    def test_install_caps_take_effect_on_real_openvino_and_cv2(self):
        try:
            import openvino as ov
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"openvino unavailable: {exc}")

        original_threads = cv2.getNumThreads()
        self.addCleanup(cv2.setNumThreads, original_threads)
        before_cv2 = cv2.getNumThreads()

        self.assertTrue(ocr_memory.install_ocr_memory_cap())
        self.assertTrue(ocr_memory.install_openvino_thread_cap())
        self.assertTrue(ocr_memory.install_onnxruntime_thread_cap())

        # cv2 线程上限生效（本机默认 12 → 4）
        self.assertEqual(cv2.getNumThreads(), ocr_memory.cv2_thread_cap())
        self.assertLessEqual(cv2.getNumThreads(), ocr_memory.DEFAULT_THREAD_CAP)
        # 幂等重装：结果不变
        self.assertTrue(ocr_memory.install_ocr_memory_cap())
        self.assertTrue(ocr_memory.install_onnxruntime_thread_cap())
        self.assertEqual(cv2.getNumThreads(), ocr_memory.cv2_thread_cap())

        # 真实 OpenVINO 编译：不经 config 参数的默认调用路径必须带上线程上限
        from openvino import opset13 as ops

        p = ops.parameter([1, 3], np.float32)
        c = ops.constant(np.ones((3, 3), np.float32))
        model = ov.Model([ops.matmul(p, c, False, False)], [p])
        core = ov.Core()
        compiled = core.compile_model(model=model, device_name="CPU")
        got_threads = int(compiled.get_property(ocr_memory.INFERENCE_NUM_THREADS_KEY))
        got_streams = int(compiled.get_property(ocr_memory.NUM_STREAMS_KEY))
        print(
            f"\n[perf] cv2 threads {before_cv2} -> {cv2.getNumThreads()}; "
            f"OpenVINO CPU compiled INFERENCE_NUM_THREADS={got_threads} NUM_STREAMS={got_streams} "
            f"(cap={ocr_memory.ocr_thread_cap()})"
        )
        self.assertEqual(got_threads, ocr_memory.ocr_thread_cap())
        self.assertEqual(got_streams, 1)

        # 显式 config 必须被尊重
        explicit = core.compile_model(model=model, device_name="CPU", config={"INFERENCE_NUM_THREADS": 2})
        self.assertEqual(int(explicit.get_property("INFERENCE_NUM_THREADS")), 2)
        explicit_streams = core.compile_model(
            model=model, device_name="CPU", config={"INFERENCE_NUM_THREADS": 2, "NUM_STREAMS": 2}
        )
        # （OpenVINO 自身会把奇数线程数按流均分取整，例如 3 线程 2 流会报 2，这里用偶数验证透传）
        self.assertEqual(int(explicit_streams.get_property("INFERENCE_NUM_THREADS")), 2)
        self.assertEqual(int(explicit_streams.get_property("NUM_STREAMS")), 2)

    def test_cap_cv2_threads_honours_explicit_limit(self):
        original_threads = cv2.getNumThreads()
        had_marker = getattr(cv2, ocr_memory._CV2_PATCH_MARKER, False)
        self.addCleanup(cv2.setNumThreads, original_threads)
        self.addCleanup(self._restore_cv2_marker, had_marker)
        try:
            with mock.patch.object(ocr_memory, "cv2_thread_cap", return_value=3):
                got = ocr_memory.cap_cv2_threads(force=True)
            self.assertEqual(got, 3)
            self.assertEqual(cv2.getNumThreads(), 3)
            # 非 force 且已打标：直接返回当前值，不再改设置
            with mock.patch.object(ocr_memory, "cv2_thread_cap", return_value=4):
                self.assertEqual(ocr_memory.cap_cv2_threads(), 3)
            self.assertEqual(ocr_memory.cap_cv2_threads(limit=2, force=True), 2)
        finally:
            cv2.setNumThreads(original_threads)

    @staticmethod
    def _restore_cv2_marker(had_marker: bool) -> None:
        if not had_marker:
            try:
                delattr(cv2, ocr_memory._CV2_PATCH_MARKER)
            except AttributeError:
                pass


# ---------------------------------------------------------------------------
# 3. windows_graphics：get_exe_by_hwnd 的 (hwnd, pid) TTL 缓存
# ---------------------------------------------------------------------------


class ExeCacheTests(unittest.TestCase):
    def test_cache_hits_within_ttl_and_refreshes_after_expiry(self):
        calls: list[int] = []
        now = [1000.0]

        def original(hwnd):
            calls.append(hwnd)
            return (f"proc{hwnd}.exe", f"C:/{hwnd}.exe", [f"--id={hwnd}"])

        pids = {101: 4001, 202: 4002}
        cached = wgc.make_cached_get_exe_by_hwnd(
            original,
            ttl=3.0,
            clock=lambda: now[0],
            pid_of_hwnd=lambda hwnd: pids.get(hwnd, 0),
        )
        self.assertTrue(getattr(cached, wgc._EXE_CACHE_MARKER, False))
        first = cached(101)
        self.assertEqual(first, ("proc101.exe", "C:/101.exe", ["--id=101"]))
        for _ in range(19):
            self.assertEqual(cached(101), first)
        self.assertEqual(calls, [101])  # TTL 内只真正查询一次 psutil

        now[0] += 2.999
        self.assertEqual(cached(101), first)
        self.assertEqual(calls, [101])

        now[0] += 0.002  # 超过 3.0s TTL -> 重新查询
        self.assertEqual(cached(101), first)
        self.assertEqual(calls, [101, 101])

        # 不同 hwnd 各占一个 key
        self.assertEqual(cached(202)[0], "proc202.exe")
        self.assertEqual(calls, [101, 101, 202])

    def test_pid_change_or_invalid_pid_bypasses_cache(self):
        calls: list[tuple[int, int]] = []
        pids = {7: 100}

        def original(hwnd):
            calls.append((hwnd, pids[hwnd]))
            return (f"p{pids[hwnd]}", "x", [])

        cached = wgc.make_cached_get_exe_by_hwnd(
            original, ttl=3.0, clock=lambda: 0.0, pid_of_hwnd=lambda h: pids.get(h, 0)
        )
        self.assertEqual(cached(7)[0], "p100")
        self.assertEqual(cached(7)[0], "p100")
        self.assertEqual(calls, [(7, 100)])
        # hwnd 被新进程复用：pid 变化 -> 新 key，重新查询
        pids[7] = 200
        self.assertEqual(cached(7)[0], "p200")
        self.assertEqual(calls, [(7, 100), (7, 200)])
        # pid 取不到（窗口已销毁）：直接返回空三元组，不调原函数也不入缓存
        self.assertEqual(cached(999), ("", "", ""))
        self.assertEqual(cached(999), ("", "", ""))
        self.assertEqual(calls, [(7, 100), (7, 200)])

    def test_install_on_module_wraps_once_and_skips_missing(self):
        calls: list[int] = []

        def original(hwnd):
            calls.append(hwnd)
            return ("demo.exe", "C:/demo.exe", [])

        module = types.SimpleNamespace(get_exe_by_hwnd=original)
        self.assertTrue(
            wgc.install_exe_cache_on_module(module, ttl=2.0, clock=lambda: 5.0, pid_of_hwnd=lambda h: 55)
        )
        wrapped = module.get_exe_by_hwnd
        self.assertIsNot(wrapped, original)
        self.assertTrue(getattr(wrapped, wgc._EXE_CACHE_MARKER, False))
        self.assertTrue(wgc.install_exe_cache_on_module(module))  # 幂等：不再套第二层
        self.assertIs(module.get_exe_by_hwnd, wrapped)
        module.get_exe_by_hwnd(1)
        module.get_exe_by_hwnd(1)
        self.assertEqual(calls, [1])
        self.assertFalse(wgc.install_exe_cache_on_module(types.SimpleNamespace()))

    def test_install_get_exe_by_hwnd_cache_on_ok_window_is_idempotent(self):
        try:
            from ok.util import window as ok_window
        except Exception as exc:  # pragma: no cover
            self.skipTest(f"ok.util.window unavailable: {exc}")

        self.assertTrue(wgc.install_get_exe_by_hwnd_cache())
        cached = ok_window.get_exe_by_hwnd
        self.assertTrue(getattr(cached, wgc._EXE_CACHE_MARKER, False))
        self.assertTrue(wgc.install_get_exe_by_hwnd_cache())
        self.assertIs(ok_window.get_exe_by_hwnd, cached)

        # 已加载 ok 模块里若还直接绑着原函数，也应被替换为同一个缓存版
        def fake_original(hwnd):
            return ("fake.exe", "C:/fake.exe", [])

        fake_mod = types.ModuleType("ok._nk_exe_cache_test_mod")
        fake_mod.get_exe_by_hwnd = fake_original
        with mock.patch.object(ok_window, "get_exe_by_hwnd", fake_original), mock.patch.dict(
            sys.modules, {fake_mod.__name__: fake_mod}
        ):
            self.assertTrue(wgc.install_get_exe_by_hwnd_cache())
            self.assertIsNot(ok_window.get_exe_by_hwnd, fake_original)
            self.assertIs(ok_window.get_exe_by_hwnd, fake_mod.get_exe_by_hwnd)
            self.assertTrue(getattr(fake_mod.get_exe_by_hwnd, wgc._EXE_CACHE_MARKER, False))


# ---------------------------------------------------------------------------
# 4. frame_recorder：整帧拷贝移出 _lock + 连续 3 通道快路径
# ---------------------------------------------------------------------------


class FrameRecorderLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        frame_recorder.stop_recording(timeout=5.0)

    def tearDown(self) -> None:
        frame_recorder.stop_recording(timeout=5.0)
        self._tmp.cleanup()

    def test_frame_to_bgr_contiguous_variants(self):
        rng = np.random.default_rng(11)
        height, width = 240, 320
        contig3 = rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)
        out = frame_recorder._frame_to_bgr_contiguous(contig3)
        self.assertTrue(out.flags["C_CONTIGUOUS"])
        self.assertFalse(np.shares_memory(out, contig3))
        np.testing.assert_array_equal(out, contig3)

        contig4 = rng.integers(0, 256, size=(height, width, 4), dtype=np.uint8)
        out4 = frame_recorder._frame_to_bgr_contiguous(contig4)
        self.assertTrue(out4.flags["C_CONTIGUOUS"])
        np.testing.assert_array_equal(out4, contig4[:, :, :3])

        padded = rng.integers(0, 256, size=(height, width + 37, 4), dtype=np.uint8)[:, :width]
        self.assertFalse(padded.flags["C_CONTIGUOUS"])
        out_p = frame_recorder._frame_to_bgr_contiguous(padded)
        self.assertTrue(out_p.flags["C_CONTIGUOUS"])
        np.testing.assert_array_equal(out_p, padded[:, :, :3])

        strided3 = padded[:, :, :3]
        self.assertFalse(strided3.flags["C_CONTIGUOUS"])
        out_s = frame_recorder._frame_to_bgr_contiguous(strided3)
        self.assertTrue(out_s.flags["C_CONTIGUOUS"])
        np.testing.assert_array_equal(out_s, strided3)

        # ok crop_image 的产物：3 通道、行内像素连续、仅行间有间隙（strides=(full_w*3, 3, 1)）
        full = rng.integers(0, 256, size=(120, 200, 3), dtype=np.uint8)
        row_cropped = full[7:113, 5:195]
        self.assertFalse(row_cropped.flags["C_CONTIGUOUS"])
        self.assertEqual(row_cropped.strides[1:], (3, 1))
        out_r = frame_recorder._frame_to_bgr_contiguous(row_cropped)
        self.assertTrue(out_r.flags["C_CONTIGUOUS"])
        self.assertFalse(np.shares_memory(out_r, full))
        np.testing.assert_array_equal(out_r, row_cropped)

    def test_lock_is_not_held_during_frame_copy(self):
        session = frame_recorder.start_recording(self.tmp / "lockfree")
        frame = np.full((1080, 1920, 3), 60, dtype=np.uint8)
        seen: dict[str, bool] = {}
        orig = frame_recorder._frame_to_bgr_contiguous
        slow = 0.08

        def slow_copy(f):
            # 拷贝正在进行时，_lock 不应被持有（同线程应能立即拿到）
            got_lock = frame_recorder._lock.acquire(blocking=False)
            if got_lock:
                frame_recorder._lock.release()
            seen["lock_free_during_copy"] = got_lock
            seen["input_contiguous"] = bool(f.flags["C_CONTIGUOUS"])
            time.sleep(slow)
            return orig(f)

        polls_ms: list[float] = []
        stop = threading.Event()

        def poller():
            while not stop.is_set():
                t0 = time.perf_counter()
                frame_recorder.session_stats()
                frame_recorder.folder()
                polls_ms.append((time.perf_counter() - t0) * 1000)
                time.sleep(0.002)

        poller_thread = threading.Thread(target=poller, daemon=True)
        with mock.patch.object(frame_recorder, "_frame_to_bgr_contiguous", side_effect=slow_copy):
            poller_thread.start()
            time.sleep(0.01)
            t0 = time.perf_counter()
            name = frame_recorder.frame_name(frame)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            stop.set()
            poller_thread.join(timeout=2.0)

        self.assertEqual(name, "00001_1280x720.jpg")
        self.assertTrue(seen["lock_free_during_copy"])
        self.assertTrue(seen["input_contiguous"])
        self.assertGreaterEqual(elapsed_ms, slow * 1000 * 0.9)
        self.assertTrue(polls_ms)
        max_poll_ms = max(polls_ms)
        # 旧实现把整段拷贝放在 _lock 内，并发 session_stats()/folder() 会陪等 ~80ms
        self.assertLess(max_poll_ms, slow * 1000 * 0.5)
        self.assertTrue(frame_recorder.flush(5.0))
        self.assertTrue((session / name).is_file())
        print(
            f"\n[perf] during {slow * 1000:.0f}ms frame copy: frame_name={elapsed_ms:.1f}ms, "
            f"concurrent stats/folder max={max_poll_ms:.3f}ms (n={len(polls_ms)})"
        )

    def test_record_frame_lock_hold_is_short(self):
        class TimedLock:
            def __init__(self, inner):
                self._inner = inner
                self.holds_s: list[float] = []
                self._t0 = 0.0

            def __enter__(self):
                self._t0 = time.perf_counter()
                return self._inner.__enter__()

            def __exit__(self, *exc):
                self.holds_s.append(time.perf_counter() - self._t0)
                return self._inner.__exit__(*exc)

            def acquire(self, *args, **kwargs):
                return self._inner.acquire(*args, **kwargs)

            def release(self):
                return self._inner.release()

        frame_recorder.start_recording(self.tmp / "lockhold")
        timed = TimedLock(threading.Lock())
        base_now = time.monotonic()
        results = []
        with mock.patch.object(frame_recorder, "_lock", timed):
            for i in range(3):
                frame = np.full((1080, 1920, 3), 40 + i * 12, dtype=np.uint8)
                # 直接给 _record_frame 传递增的 now，模拟每次都在 0.5s 节流窗口之外
                results.append(frame_recorder._record_frame("frame", frame, now=base_now + i * 1.0))
        self.assertEqual(
            results,
            [
                ("00001_1280x720.jpg", None),
                ("00002_1280x720.jpg", None),
                ("00003_1280x720.jpg", None),
            ],
        )
        self.assertTrue(timed.holds_s)
        max_hold_ms = max(timed.holds_s) * 1000
        total_ms = sum(timed.holds_s) * 1000
        self.assertTrue(frame_recorder.flush(5.0))
        # 包含了 3 次 1080p 整帧拷贝；锁内只应做去重/节流与帧号预占（目标 <0.5ms，阈值放宽防抖动）
        self.assertLess(max_hold_ms, 5.0)
        self.assertLess(total_ms, 10.0)
        print(
            f"\n[perf] _record_frame lock hold over 3x1080p stores: "
            f"n={len(timed.holds_s)} max={max_hold_ms:.3f}ms total={total_ms:.3f}ms"
        )

    def test_contiguous_1080p_note_cost_and_downstream_files(self):
        session = frame_recorder.start_recording(self.tmp / "fast1080p")
        times_ms: list[float] = []
        with (
            mock.patch.object(frame_recorder, "MIN_FRAME_INTERVAL", 0.0),
            mock.patch.object(frame_recorder, "KEY_ACTION_MIN_INTERVAL", 0.0),
        ):
            for i in range(4):
                frame = np.full((1080, 1920, 3), 30 + i * 20, dtype=np.uint8)
                t0 = time.perf_counter()
                frame_recorder.note("find_one", frame, task="连续帧", feature=f"f{i}", matched=True, score=0.9)
                times_ms.append((time.perf_counter() - t0) * 1000)
        avg_ms = statistics.mean(times_ms)
        stats = frame_recorder.session_stats()
        self.assertEqual(stats["frames"], 4)
        self.assertEqual(stats["reads"], 4)
        self.assertEqual(stats["dropped"], 0)
        print(
            f"\n[perf] note() on contiguous 1080p frame: avg={avg_ms:.3f}ms "
            f"max={max(times_ms):.3f}ms samples={[round(t, 2) for t in times_ms]}"
        )
        # 旧路径仅 strided 4→3 整帧拷贝就 ~11-13ms（还没算缩略图/入队/写行）
        self.assertLess(avg_ms, 12.0)
        self.assertLess(max(times_ms), 30.0)
        self.assertEqual(frame_recorder.stop_recording(), session)
        rows = [
            json.loads(line)
            for line in (session / "reads.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual(len(rows), 4)
        files = {p.name for p in session.glob("*.jpg")}
        self.assertEqual(len(files), 4)
        for row in rows:
            self.assertIn(row["frame"], files)
            img = cv2.imread(str(session / row["frame"]))
            self.assertIsNotNone(img)
            self.assertEqual((img.shape[1], img.shape[0]), (1280, 720))


if __name__ == "__main__":
    unittest.main()