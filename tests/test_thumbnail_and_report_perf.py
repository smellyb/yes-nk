"""Fix-R2-5 回归测试：抓帧源 3 通道连续输出、缩略图/取证帧快路径、报表快照隔离与 GUI 重绘降耗。

覆盖：
* ``bitblt_gdi._copy_pixels`` 返回 C 连续 3 通道 BGR（不再让 ok ``get_frame`` 切成 strided 视图）；
* ``frozen_screen.thumbnail`` 大图快路径的形状/确定性/小图与纯色帧逐像素兼容、``FrozenWatch`` 检测不退化；
* ``problem_report.note_frame`` 对 strided / 4 通道 / 连续 3 通道输入的缩小结果与节流；
* ``run_report`` 快照拷贝的隔离性（active/begin/mark/finish/latest/stopped_row）；
* ``player_call_card.CallCard.set_call`` 不再重复 ``setStyleSheet``；
* ``live_screenshot`` 在 worker 线程按预览框尺寸预缩放、GUI 线程不重复 Smooth 重采样。
"""

from __future__ import annotations

import copy
import ctypes
import os
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2

from yes_nk.compat import bitblt_gdi
from yes_nk.tasks import problem_report, run_report
from yes_nk.utils import frozen_screen


# --------------------------------------------------------------------------- helpers


def _bgra_view(height: int, width: int, seed: int = 3):
    rng = np.random.default_rng(seed)
    bgr = rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)
    bgra = np.dstack([bgr, np.full((height, width), 255, np.uint8)])
    view = bgra[..., :3]
    assert not view.flags["C_CONTIGUOUS"]
    assert view.base is bgra
    return bgr, bgra, view


def _ui_frame(height: int = 1080, width: int = 1920, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    frame = np.empty((height, width, 3), np.uint8)
    frame[:, :, 0] = np.linspace(20, 90, width, dtype=np.uint8)[None, :]
    frame[:, :, 1] = np.linspace(30, 70, height, dtype=np.uint8)[:, None]
    frame[:, :, 2] = 60
    frame[80:260, 60:900] = (40, 50, 140)
    frame[300:1020, 120:1800] = (55, 60, 75)
    for i in range(18):
        y = 320 + i * 38
        frame[y : y + 22, 160:1500] = (120 + (i * 7) % 80, 110, 90)
    for _ in range(32):
        x = int(rng.integers(130, 1750))
        y = int(rng.integers(310, 1000))
        frame[y : y + 30, x : x + 30] = rng.integers(0, 256, size=3, dtype=np.uint8)
    return frame


def _as_strided_view(frame3: np.ndarray) -> np.ndarray:
    """模拟 ok BaseCaptureMethod.get_frame() 对 4 通道帧切片出的 strided 3 通道视图。"""
    bgra = np.dstack([frame3, np.full(frame3.shape[:2], 255, np.uint8)])
    view = bgra[..., :3]
    assert not view.flags["C_CONTIGUOUS"]
    return view


def _baseline_thumbnail(frame: np.ndarray) -> np.ndarray:
    """Fix-R2-5 之前的原始实现，作为兼容性对照。"""
    image = (
        frame
        if frame.ndim == 2
        else cv2.cvtColor(np.ascontiguousarray(frame[..., :3]), cv2.COLOR_BGR2GRAY)
    )
    return cv2.resize(image, frozen_screen.THUMB_SIZE, interpolation=cv2.INTER_AREA)


class _FakeGdi:
    """最小 GDI 替身：GetDIBits 把预设的 BGRA 图案写入调用方缓冲区。"""

    def __init__(self, pattern: np.ndarray) -> None:
        self.pattern = np.ascontiguousarray(pattern)
        self.calls: list[tuple] = []

    def DeleteDC(self, handle):
        return 1

    def DeleteObject(self, handle):
        return 1

    def ReleaseDC(self, hwnd, dc):
        return 1

    def CreateCompatibleDC(self, source_dc):
        return 101

    def CreateCompatibleBitmap(self, source_dc, width, height):
        self.calls.append(("CreateCompatibleBitmap", width, height))
        return 202

    def SelectObject(self, dc, obj):
        return 303

    def BitBlt(self, *args):
        self.calls.append(("BitBlt", args))
        return 1

    def GetDIBits(self, dc, bitmap, start, lines, pointer, info, usage):
        self.calls.append(("GetDIBits", start, lines))
        ctypes.memmove(pointer, self.pattern.ctypes.data, self.pattern.nbytes)
        return int(self.pattern.shape[0])


# --------------------------------------------------------------------------- bitblt_gdi


class BitBltGdiOutputTests(unittest.TestCase):
    def _run_copy(self, pattern: np.ndarray) -> np.ndarray:
        fake = _FakeGdi(pattern)
        context = types.SimpleNamespace(
            last_hwnd=0,
            compatible_dc=0,
            bitmap=0,
            window_dc=None,
            last_width=0,
            last_height=0,
        )
        with mock.patch.object(bitblt_gdi, "_api", return_value=fake):
            out = bitblt_gdi._copy_pixels(context, 55, pattern.shape[1], pattern.shape[0], 0, 0)
        self.assertTrue(any(call[0] == "GetDIBits" for call in fake.calls))
        self.assertTrue(any(call[0] == "BitBlt" for call in fake.calls))
        return out

    def test_copy_pixels_returns_contiguous_three_channel_bgr(self) -> None:
        pattern = np.random.default_rng(5).integers(0, 256, size=(7, 9, 4), dtype=np.uint8)
        pattern[..., 3] = 0  # GDI 写出的 alpha 字节恒为 0，不应影响结果
        out = self._run_copy(pattern)
        self.assertEqual(out.shape, (7, 9, 3))
        self.assertEqual(out.dtype, np.uint8)
        self.assertTrue(out.flags["C_CONTIGUOUS"])
        self.assertTrue(np.array_equal(out, np.ascontiguousarray(pattern[..., :3])))
        self.assertFalse(np.shares_memory(out, pattern))

    def test_copy_pixels_numpy_fallback_without_cv2(self) -> None:
        pattern = np.random.default_rng(6).integers(0, 256, size=(5, 11, 4), dtype=np.uint8)
        with mock.patch.object(bitblt_gdi, "cv2", None):
            out = self._run_copy(pattern)
        self.assertEqual(out.shape, (5, 11, 3))
        self.assertTrue(out.flags["C_CONTIGUOUS"])
        self.assertTrue(np.array_equal(out, np.ascontiguousarray(pattern[..., :3])))


# --------------------------------------------------------------------------- frozen_screen


class FrozenScreenThumbnailTests(unittest.TestCase):
    def test_large_strided_frame_shape_dtype_and_determinism(self) -> None:
        _, _, view = _bgra_view(1080, 1920)
        first = frozen_screen.thumbnail(view)
        second = frozen_screen.thumbnail(view)
        assert first is not None and second is not None
        self.assertEqual(first.shape, (108, 192))
        self.assertEqual(first.dtype, np.uint8)
        self.assertTrue(first.flags["C_CONTIGUOUS"])
        self.assertTrue(np.array_equal(first, second))

    def test_large_contiguous_4ch_and_3ch_frames(self) -> None:
        bgr, bgra, _ = _bgra_view(1080, 1920, seed=9)
        for frame in (bgra, bgr):
            out = frozen_screen.thumbnail(frame)
            assert out is not None
            self.assertEqual(out.shape, (108, 192))
            self.assertEqual(out.dtype, np.uint8)

    def test_small_frame_matches_legacy_exactly(self) -> None:
        rng = np.random.default_rng(11)
        bgra = rng.integers(0, 256, size=(200, 320, 4), dtype=np.uint8)
        view = bgra[..., :3]
        got = frozen_screen.thumbnail(view)
        assert got is not None
        self.assertTrue(np.array_equal(got, _baseline_thumbnail(view)))

    def test_large_solid_frames_match_legacy_exactly(self) -> None:
        for color in ((0, 0, 0), (255, 255, 255), (37, 129, 201), (120, 120, 120)):
            solid = np.zeros((1080, 1920, 3), np.uint8)
            solid[:] = color
            view = _as_strided_view(solid)
            got = frozen_screen.thumbnail(view)
            assert got is not None
            self.assertTrue(np.array_equal(got, _baseline_thumbnail(view)))

    def test_large_ui_frame_close_to_legacy_and_changed_parity(self) -> None:
        base = _ui_frame(seed=1)
        base_view = _as_strided_view(base)
        legacy = _baseline_thumbnail(base_view)
        fast = frozen_screen.thumbnail(base_view)
        assert fast is not None
        diff = np.abs(legacy.astype(np.int16) - fast.astype(np.int16))
        self.assertLess(float(diff.mean()), 4.0, "大图快路径缩略图与旧实现平均偏差应很小")

        def variant(patch=None, shift: int = 0, seed: int = 1) -> np.ndarray:
            frame = _ui_frame(seed=seed)
            if patch is not None:
                y, x, h, w, value = patch
                frame[y : y + h, x : x + w] = value
            if shift:
                frame = np.roll(frame, shift, axis=1)
            return _as_strided_view(frame)

        cases = [
            ("identical", variant(), False),
            ("small 10x10 patch", variant((500, 700, 10, 10, (250, 250, 250))), False),
            ("button 60x30 patch", variant((480, 700, 30, 60, (250, 250, 250))), True),
            ("progress 4x200 bar", variant((980, 300, 4, 200, (250, 250, 250))), True),
            ("shift 1px", variant(shift=1), True),
            ("large scene change", variant(seed=2), True),
        ]
        for name, frame_view, expected in cases:
            other_legacy = _baseline_thumbnail(frame_view)
            other_fast = frozen_screen.thumbnail(frame_view)
            assert other_fast is not None
            self.assertEqual(
                frozen_screen.changed(legacy, other_legacy), expected, f"{name}: 旧实现基线假设"
            )
            self.assertEqual(
                frozen_screen.changed(fast, other_fast), expected, f"{name}: 快路径 changed() 退化"
            )

    def test_frozen_watch_still_detects_frozen_and_moving_screen(self) -> None:
        rng = np.random.default_rng(123)
        # 使用高对比随机纹理帧（既不是黑屏加载也不是纯色 splash，避免触发加载宽限）
        base_view = _as_strided_view(rng.integers(0, 256, size=(1080, 1920, 3), dtype=np.uint8))
        moving_view = _as_strided_view(rng.integers(0, 256, size=(1080, 1920, 3), dtype=np.uint8))
        watch = frozen_screen.FrozenWatch(seconds=10.0)
        watch.look(base_view, now=100.0)
        watch.look(moving_view, now=104.0)  # 画面变化，重置计时（间隔 < FROZEN_GAP_SECONDS）
        watch.look(moving_view, now=108.0)
        watch.look(moving_view, now=112.0)  # 仅静止 8 秒，不应触发
        with self.assertRaises(frozen_screen.FrozenScreen):
            watch.look(moving_view, now=114.0)  # 静止满 10 秒 → 触发

    def test_invalid_inputs_return_none(self) -> None:
        self.assertIsNone(frozen_screen.thumbnail(None))
        self.assertIsNone(frozen_screen.thumbnail(np.zeros((0, 0, 3), np.uint8)))
        self.assertIsNone(frozen_screen.thumbnail(np.zeros(10, np.uint8)))


# --------------------------------------------------------------------------- problem_report.note_frame


class ProblemReportNoteFrameTests(unittest.TestCase):
    def _note(self, frame, now: float = 1000.0):
        before: list = []
        with (
            mock.patch.object(problem_report, "_current", {"thread": threading.get_ident()}),
            mock.patch.object(problem_report, "_before", before),
        ):
            problem_report.note_frame(frame, now=now)
        return before

    def test_strided_view_with_bgra_parent_matches_legacy_exactly(self) -> None:
        _, _, view = _bgra_view(1080, 1920)
        entries = self._note(view)
        self.assertEqual(len(entries), 1)
        out = entries[0][1]
        legacy = cv2.resize(view, (problem_report.BEFORE_WIDTH, 540), interpolation=cv2.INTER_AREA)
        self.assertEqual(out.shape, (540, 960, 3))
        self.assertEqual(out.dtype, np.uint8)
        self.assertTrue(out.flags["C_CONTIGUOUS"])
        self.assertTrue(np.array_equal(out, legacy), "父数组快路径应与原实现逐像素一致")

    def test_contiguous_frames_match_legacy_exactly(self) -> None:
        bgr, bgra, _ = _bgra_view(1080, 1920, seed=21)
        out3 = self._note(bgr)[0][1]
        legacy3 = cv2.resize(bgr, (960, 540), interpolation=cv2.INTER_AREA)
        self.assertTrue(np.array_equal(out3, legacy3))
        self.assertTrue(out3.flags["C_CONTIGUOUS"])

        out4 = self._note(bgra)[0][1]
        legacy4 = cv2.cvtColor(
            cv2.resize(bgra, (960, 540), interpolation=cv2.INTER_AREA), cv2.COLOR_BGRA2BGR
        )
        self.assertTrue(np.array_equal(out4, legacy4))

    def test_strided_view_without_bgra_parent_still_outputs_bgr(self) -> None:
        smooth = np.zeros((1080, 1920, 3), np.uint8)
        smooth[:, :, 0] = np.linspace(0, 255, 1920, dtype=np.uint8)[None, :]
        smooth[:, :, 1] = np.linspace(0, 255, 1080, dtype=np.uint8)[:, None]
        smooth[:, :, 2] = 90
        strided = np.asfortranarray(smooth)
        self.assertFalse(strided.flags["C_CONTIGUOUS"])
        self.assertIsNone(strided.base)
        out = self._note(strided)[0][1]
        legacy = cv2.resize(strided, (960, 540), interpolation=cv2.INTER_AREA)
        self.assertEqual(out.shape, (540, 960, 3))
        self.assertTrue(out.flags["C_CONTIGUOUS"])
        self.assertLess(float(np.abs(out.astype(np.int16) - legacy.astype(np.int16)).mean()), 6.0)

    def test_small_frame_copied_without_resize(self) -> None:
        small = np.random.default_rng(4).integers(0, 256, size=(360, 640, 3), dtype=np.uint8)
        out = self._note(small)[0][1]
        self.assertEqual(out.shape, (360, 640, 3))
        self.assertTrue(np.array_equal(out, small))
        self.assertFalse(np.shares_memory(out, small))

    def test_throttle_gap_skips_second_frame(self) -> None:
        small = np.zeros((360, 640, 3), np.uint8)
        before: list = []
        with (
            mock.patch.object(problem_report, "_current", {"thread": threading.get_ident()}),
            mock.patch.object(problem_report, "_before", before),
        ):
            problem_report.note_frame(small, now=100.0)
            problem_report.note_frame(small, now=101.0)
            self.assertEqual(len(before), 1)
            problem_report.note_frame(small, now=100.0 + problem_report.BEFORE_GAP + 0.1)
            self.assertEqual(len(before), 2)


# --------------------------------------------------------------------------- run_report snapshots


class RunReportSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        run_report.set_storage_dir(Path(self.tmp.name))
        run_report.begin("单测任务", "all", [("k%d" % i, "任务%d" % i) for i in range(22)])
        run_report.row_started("k0")
        run_report.add_note("k0", "进度 1/2")
        run_report.add_trade({"gold": 100, "items": [1, 2, 3], "sub": {"names": ["a", "b"]}})
        run_report.set_notice("说明")
        with run_report._lock:
            run_report._active["images"]["mail"] = ["top0.png", "top1.png"]
            run_report._active["rows"][0]["images"]["mail"] = ["r0.png", "r1.png"]

    def tearDown(self) -> None:
        run_report.set_storage_dir(None)
        self.tmp.cleanup()

    def test_active_snapshot_equals_deepcopy_structure(self) -> None:
        self.assertEqual(run_report.active(), copy.deepcopy(run_report._active))
        snap = run_report.active()
        assert snap is not None
        self.assertIsNot(snap["rows"], run_report._active["rows"])
        self.assertIsNot(snap["rows"][0], run_report._active["rows"][0])
        self.assertIsNot(snap["rows"][0]["images"], run_report._active["rows"][0]["images"])
        self.assertIsNot(snap["images"], run_report._active["images"])
        self.assertEqual(len(snap["rows"]), 22)

    def test_mutating_active_result_does_not_touch_internal_state(self) -> None:
        snap = run_report.active()
        assert snap is not None
        snap["notice"] = "被外部篡改"
        snap["rows"].append({"key": "evil"})
        snap["rows"][0]["note"] = "被外部篡改"
        snap["rows"][0]["images"]["mail"].append("evil.png")
        snap["rows"][0]["images"]["extra"] = ["evil2.png"]
        snap["rows"][0]["trade"]["items"].append(99)
        snap["rows"][0]["trade"]["sub"]["names"].append("evil")
        snap["images"]["mail"].clear()
        snap["images"]["new_kind"] = ["x.png"]
        snap["fps_tools"].append("evil-tool")

        fresh = run_report.active()
        assert fresh is not None
        row0 = fresh["rows"][0]
        self.assertEqual(fresh["notice"], "说明")
        self.assertEqual(len(fresh["rows"]), 22)
        self.assertEqual(row0["note"], "进度 1/2")
        self.assertEqual(row0["images"], {"mail": ["r0.png", "r1.png"]})
        self.assertEqual(row0["trade"], {"gold": 100, "items": [1, 2, 3], "sub": {"names": ["a", "b"]}})
        self.assertEqual(fresh["images"], {"mail": ["top0.png", "top1.png"]})
        self.assertEqual(fresh["fps_tools"], [])

    def test_begin_result_is_isolated(self) -> None:
        snapshot = run_report.begin("单测任务B", "all", [("a", "A"), ("b", "B")])
        snapshot["rows"].append({"key": "evil"})
        snapshot["rows"][0]["name"] = "篡改"
        snapshot["rows"][0]["images"]["x"] = ["y.png"]
        fresh = run_report.active()
        assert fresh is not None
        self.assertEqual([row["key"] for row in fresh["rows"]], ["a", "b"])
        self.assertEqual(fresh["rows"][0]["name"], "A")
        self.assertEqual(fresh["rows"][0]["images"], {})

    def test_mark_extension_fields_are_cloned(self) -> None:
        run_report.mark("scheduled", True)
        run_report.mark("extra", {"nested": [1, 2], "table": {"k": ["v"]}})
        snap = run_report.active()
        assert snap is not None
        self.assertIs(snap["scheduled"], True)
        snap["extra"]["nested"].append(3)
        snap["extra"]["table"]["k"].append("evil")
        fresh = run_report.active()
        assert fresh is not None
        self.assertEqual(fresh["extra"], {"nested": [1, 2], "table": {"k": ["v"]}})

    def test_finish_and_latest_return_isolated_snapshots(self) -> None:
        finished = run_report.finish("done")
        assert finished is not None
        finished["rows"].clear()
        finished["notice"] = "篡改"
        first = run_report.latest()
        assert first is not None
        self.assertEqual(len(first["rows"]), 22)
        self.assertEqual(first["notice"], "说明")
        first["rows"][0]["images"]["mail"].append("evil.png")
        second = run_report.latest()
        assert second is not None
        self.assertEqual(second["rows"][0]["images"], {"mail": ["r0.png", "r1.png"]})
        self.assertIsNone(run_report.active())

    def test_stopped_row_returns_copy(self) -> None:
        report = {
            "label": "单测任务",
            "ended": run_report.ENDED_STOPPED,
            "finished": time.time(),
            "rows": [
                {
                    "key": "a",
                    "state": run_report.SKIP,
                    "started": time.time() - 5,
                    "note": "手动停止",
                    "images": {"k": ["p.png"]},
                    "trade": {"items": [1]},
                }
            ],
        }
        row = run_report.stopped_row(report, now=time.time())
        assert row is not None
        row["images"]["k"].append("evil.png")
        row["trade"]["items"].append(2)
        row["note"] = "篡改"
        self.assertEqual(report["rows"][0]["images"], {"k": ["p.png"]})
        self.assertEqual(report["rows"][0]["trade"], {"items": [1]})
        self.assertEqual(report["rows"][0]["note"], "手动停止")


# --------------------------------------------------------------------------- GUI modules


class _QtTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from PySide6.QtWidgets import QApplication
        except Exception:  # pragma: no cover
            raise unittest.SkipTest("PySide6 不可用")
        cls.app = QApplication.instance() or QApplication([])


class PlayerCallCardStyleTests(_QtTestCase):
    def test_set_call_does_not_reparse_unchanged_style_sheet(self) -> None:
        from yes_nk.gui.shell import player_call_card as pcc

        class _CountingCallCard(pcc.CallCard):
            def __init__(self) -> None:
                self.style_calls: list[str] = []
                super().__init__()

            def setStyleSheet(self, sheet: str) -> None:  # type: ignore[override]
                self.style_calls.append(sheet)
                super().setStyleSheet(sheet)

        with mock.patch.object(pcc.theme, "style_sheet", return_value="QSS-A") as sheet:
            card = _CountingCallCard()
            try:
                self.assertEqual(card.style_calls, ["QSS-A"], "构造时设置一次样式")
                card.set_call("需要你操作", "扫码验证")
                card.set_call("需要你操作", "扫码验证2")
                self.assertEqual(card.style_calls, ["QSS-A"], "主题未变时 set_call 不得重设 QSS")
                sheet.return_value = "QSS-B"
                card._apply_style()  # 模拟 theme.on_theme_changed 回调
                self.assertEqual(card.style_calls, ["QSS-A", "QSS-B"])
                card.set_call("需要你操作", "验证码已更新")
                self.assertEqual(card.style_calls, ["QSS-A", "QSS-B"])
                card.set_call("另一条", "内容")
                sheet.return_value = "QSS-B"
                self.assertEqual(len(card.style_calls), 2)
            finally:
                card.close()
                card.deleteLater()
                self.app.processEvents()


class LiveScreenshotWorkerFitTests(_QtTestCase):
    def test_request_frame_passes_preview_pixel_size_to_worker(self) -> None:
        from PySide6.QtCore import QSize

        from yes_nk.gui.live_screenshot import create_live_screenshot_widget

        live = create_live_screenshot_widget()
        live._active = True
        live.preview.setFixedSize(480, 270)
        captured: list = []
        try:
            with mock.patch.object(
                live, "_capture_image", side_effect=lambda fit=None: captured.append(fit) or (None, None)
            ):
                live._request_frame()
                fut = live._capture_future
                if fut is not None:
                    fut.result(timeout=5)
                self.assertEqual(live._preview_pixel_size(), (480, 270))
                self.assertEqual(captured, [(480, 270)])
            # 预览框尺寸无效时回退为 None（worker 侧再退到 NATIVE_MAX_SIZE）
            live.preview.setFixedSize(QSize(0, 0))
            live._capture_pending = False
            with mock.patch.object(
                live, "_capture_image", side_effect=lambda fit=None: captured.append(fit) or (None, None)
            ):
                live._request_frame()
                fut = live._capture_future
                if fut is not None:
                    fut.result(timeout=5)
            self.assertEqual(captured[-1], None)
        finally:
            live._active = False
            live.close()
            live.deleteLater()
            self.app.processEvents()

    def test_preview_label_skips_smooth_rescale_for_prefit_image(self) -> None:
        from PySide6.QtGui import QImage

        from yes_nk.gui.live_screenshot import create_live_screenshot_widget

        live = create_live_screenshot_widget()
        try:
            live.preview.setFixedSize(480, 270)
            dpr = max(1.0, float(live.preview.devicePixelRatioF() or 1.0))
            tw, th = max(1, round(480 * dpr)), max(1, round(270 * dpr))
            fitted = QImage(tw, th, QImage.Format.Format_RGB888)
            fitted.fill(0x336699)
            live.preview.set_image(fitted)
            pm = live.preview.pixmap()
            self.assertIsNotNone(pm)
            assert pm is not None
            self.assertEqual((pm.width(), pm.height()), (tw, th))
            self.assertAlmostEqual(pm.devicePixelRatio(), dpr, places=3)
            # 旧行为保留：小于预览框的图仍由 Qt 平滑放大到目标尺寸
            small = QImage(64, 36, QImage.Format.Format_RGB888)
            small.fill(0x336699)
            live.preview.set_image(small)
            pm2 = live.preview.pixmap()
            assert pm2 is not None
            self.assertEqual((pm2.width(), pm2.height()), (tw, th))
        finally:
            live.close()
            live.deleteLater()
            self.app.processEvents()

    def test_capture_image_scales_in_worker_when_fit_given(self) -> None:
        from yes_nk.gui.live_screenshot import create_live_screenshot_widget
        from yes_nk.gui.shell import data as shell_data

        raw = _ui_frame(height=1080, width=1920, seed=31)

        class _FakeMethod:
            def connected(self) -> bool:
                return True

            def get_name(self) -> str:
                return "BitBlt_RenderFull"

            def get_frame(self):
                return raw

        class _FakeDM:
            capture_method = _FakeMethod()

            def get_preferred_device(self):
                return object()

        class _FakeOg:
            executor = None
            device_manager = _FakeDM()

        live = create_live_screenshot_widget()
        live.resize(520, 320)
        shell_data.set_og_override(_FakeOg())
        try:
            qimg, status = live._capture_image((480, 270))
            self.assertIsNotNone(qimg)
            assert qimg is not None
            self.assertEqual((qimg.width(), qimg.height()), (480, 270))
            self.assertIn("1920×1080 原生", status or "")
            self.assertEqual(live._last_raw_frame.shape[:2], (1080, 1920), "原图仍保留完整分辨率")

            live._own_capture_at = 0.0
            full, status_full = live._capture_image(None)
            self.assertIsNotNone(full)
            assert full is not None
            self.assertEqual((full.width(), full.height()), (1920, 1080))
            self.assertIn("1920×1080 原生", status_full or "")
        finally:
            shell_data.set_og_override(None)
            live.close()
            live.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()