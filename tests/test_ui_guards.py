"""Tests for UI slot/timer safety wrappers and aspect-ratio image fitting."""

from __future__ import annotations

import os
import unittest
from unittest import mock

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from yes_nk.gui.live_screenshot import _fit_frame
from yes_nk.gui.shell import safe
from yes_nk.gui.shell.safe import guarded


class GuardedTest(unittest.TestCase):
    def test_exception_is_swallowed_and_logged_once(self):
        calls = []

        def boom():
            calls.append(1)
            raise ValueError("bad")

        run = guarded("test", boom)
        with mock.patch.object(safe.logger, "error") as log_err:
            self.assertIsNone(run())
            self.assertIsNone(run())
        self.assertEqual(len(calls), 2)
        self.assertEqual(log_err.call_count, 1)

    def test_runtime_error_calls_on_gone(self):
        stopped = []

        def gone():
            raise RuntimeError("Internal C++ object already deleted")

        guarded("test", gone, lambda: stopped.append(True))()
        self.assertEqual(stopped, [True])

    def test_runtime_error_without_on_gone_is_logged_once(self):
        def gone():
            raise RuntimeError("Internal C++ object already deleted")

        run = guarded("test_gone", gone)
        with mock.patch.object(safe.logger, "error") as log_err:
            self.assertIsNone(run())
            self.assertIsNone(run())
        self.assertEqual(log_err.call_count, 1)

    def test_result_passes_through(self):
        self.assertEqual(guarded("test", lambda x: x + 1)(1), 2)


class PreviewFitTest(unittest.TestCase):
    def test_shrinks_to_fit_keeping_shape(self):
        frame = np.zeros((2160, 3840, 3), dtype=np.uint8)
        out = _fit_frame(frame, (480, 400))
        self.assertEqual(out.shape[:2], (270, 480))

    def test_never_enlarges(self):
        frame = np.zeros((90, 160, 3), dtype=np.uint8)
        self.assertIs(_fit_frame(frame, (480, 270)), frame)
        self.assertIs(_fit_frame(frame, None), frame)


class DrawFittedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_fitted_preserves_aspect_ratio_within_bounds(self):
        from PySide6.QtGui import QPixmap
        from yes_nk.gui.shell.widgets import fitted

        pm = QPixmap(1920, 1080)
        scaled = fitted(pm, 400, 300, 2.0)
        logical_w = scaled.width() / scaled.devicePixelRatio()
        logical_h = scaled.height() / scaled.devicePixelRatio()
        self.assertLessEqual(logical_w, 400.5)
        self.assertLessEqual(logical_h, 300.5)
        self.assertAlmostEqual(logical_w / logical_h, 16 / 9, delta=0.05)

    def test_draw_fitted_handles_valid_and_empty_inputs(self):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
        from yes_nk.gui.shell.widgets import draw_fitted

        canvas = QImage(320, 200, QImage.Format.Format_ARGB32)
        canvas.fill(QColor("#000000"))
        painter = QPainter(canvas)
        try:
            # Empty pixmap or zero rect returns cleanly without error
            draw_fitted(painter, QRectF(0, 0, 100, 100), QPixmap())
            pm = QPixmap(640, 360)
            pm.fill(QColor("#7467C4"))
            draw_fitted(painter, QRectF(0, 0, 0, 100), pm)
            draw_fitted(painter, QRectF(10, 10, 200, 150), pm, ratio=1.5)
        finally:
            painter.end()
        # Center of target rect received the drawn purple pixel
        center_pixel = canvas.pixelColor(110, 85)
        self.assertEqual(center_pixel.name().upper(), "#7467C4")


if __name__ == "__main__":
    unittest.main()
