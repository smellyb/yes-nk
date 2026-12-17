"""嵌入式游戏画面实时预览控件（对齐 YES-BD2 ui/live_screenshot.py，支持 HiDPI 原画质与 16:9 坐标拾取）。

直接在壳内显示 WGC / BitBlt 后台抓图，不经过游戏窗口前置切换：
- 自动复用 TaskExecutor 最近一帧（<=80ms），空闲时在独立单线程抓图避免卡顿 UI；
- 保留最高 1920×1080 原画质并用设备像素比 (DPR) 等比高清渲染，支持一键「查看原图」；
- 支持鼠标悬停/点击预览图直接读取归一化百分比与 1920×1080 参考像素坐标，方便校准 ROI 与点击点。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
import subprocess
import sys
import time
from typing import Any

import cv2
import numpy as np

from yes_nk.gui.shell import data

PREVIEW_INTERVAL_MS = 120
PREVIEW_MIN_WIDTH = 480
PREVIEW_ASPECT_WIDTH = 16
PREVIEW_ASPECT_HEIGHT = 9
CAPTURE_TIMEOUT_SECONDS = 2.0
NATIVE_MAX_SIZE = (1920, 1080)


def _fit_frame(frame: np.ndarray, fit: tuple[int, int] | None) -> np.ndarray:
    if not fit or fit[0] <= 0 or fit[1] <= 0:
        return frame
    height, width = frame.shape[:2]
    if width <= 0 or height <= 0:
        return frame
    scale = min(fit[0] / width, fit[1] / height)
    if scale >= 1.0:
        return frame
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return cv2.resize(frame, size, interpolation=cv2.INTER_AREA)


def _recent_executor_frame(max_age: float = 0.08) -> np.ndarray | None:
    executor = data.executor()
    if executor is None:
        return None
    nullable = getattr(executor, "nullable_frame", None)
    frame = nullable() if callable(nullable) else getattr(executor, "_frame", None)
    if frame is None:
        return None
    last_frame_time = float(getattr(executor, "_last_frame_time", 0) or 0)
    if last_frame_time > 0 and time.time() - last_frame_time > max_age:
        return None
    return frame


def create_live_screenshot_widget(parent: Any = None) -> Any:
    """构建 PySide6 `LiveScreenshotWidget` 实例（延迟导入 Qt 保持无头单测安全）。"""
    from PySide6.QtCore import QSize, Qt, QTimer, Signal
    from PySide6.QtGui import QImage, QPixmap
    from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget

    from yes_nk.gui import theme
    from yes_nk.gui.shell.widgets import Alert, Button, Text, hbox, set_prop, vbox

    class LivePreviewLabel(QLabel):
        point_picked = Signal(float, float)
        point_hovered = Signal(float, float)

        def __init__(self) -> None:
            super().__init__()
            self._image: QImage | None = None
            self.setMouseTracking(True)
            self.setWordWrap(True)
            self.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.setMinimumSize(
                PREVIEW_MIN_WIDTH, self.heightForWidth(PREVIEW_MIN_WIDTH)
            )
            policy = QSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
            policy.setHeightForWidth(True)
            self.setSizePolicy(policy)
            self.setText("点击「开启实时预览」查看后台游戏抓图")
            self._apply_theme()
            theme.on_theme_changed(self, self._apply_theme)

        def _apply_theme(self) -> None:
            tokens = theme.tokens()
            radius = int(theme.size("corner_small"))
            fg = theme.rgba("on_primary", 0.72)
            self.setStyleSheet(
                f"QLabel {{ background-color: {tokens['shot']}; border-radius: {radius}px;"
                f" color: {fg}; font-size: {theme.size('text_md')}px; }}"
            )

        def hasHeightForWidth(self) -> bool:
            return True

        def heightForWidth(self, width: int) -> int:
            return max(
                1, round(width * PREVIEW_ASPECT_HEIGHT / PREVIEW_ASPECT_WIDTH)
            )

        def sizeHint(self) -> QSize:
            return QSize(960, 540)

        def set_image(self, image: QImage | None) -> None:
            self._image = image
            self._update_pixmap()

        def resizeEvent(self, event: Any) -> None:
            super().resizeEvent(event)
            self._sync_aspect_height()
            self._update_pixmap()

        def _sync_aspect_height(self) -> None:
            width = self.width()
            if width <= 0:
                return
            target_h = self.heightForWidth(width)
            if self.minimumHeight() != target_h or self.maximumHeight() != target_h:
                self.setMinimumHeight(target_h)
                self.setMaximumHeight(target_h)

        def _update_pixmap(self) -> None:
            if self._image is None or self._image.isNull():
                self.clear()
                self.setText("等待后台截图...")
                return
            pixmap = QPixmap.fromImage(self._image)
            dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
            target = QSize(
                max(1, round(self.width() * dpr)),
                max(1, round(self.height() * dpr)),
            )
            # 抓图 worker 已按预览框物理像素尺寸做过 INTER_AREA 缩放时，这里直接贴图，
            # 不再在 GUI 线程每 120ms 对整幅图做 SmoothTransformation 重采样。
            if (
                pixmap.width() <= target.width()
                and pixmap.height() <= target.height()
                and target.width() - pixmap.width() <= 1
                and target.height() - pixmap.height() <= 1
            ):
                scaled = pixmap
            else:
                scaled = pixmap.scaled(
                    target,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            scaled.setDevicePixelRatio(dpr)
            self.setText("")
            self.setPixmap(scaled)

        def _norm_pos(self, pos: Any) -> tuple[float, float] | None:
            pm = self.pixmap()
            if pm is None or pm.isNull():
                w, h = float(max(1, self.width())), float(max(1, self.height()))
                ox, oy = 0.0, 0.0
            else:
                dpr = max(1.0, float(pm.devicePixelRatio() or 1.0))
                w = float(max(1.0, pm.width() / dpr))
                h = float(max(1.0, pm.height() / dpr))
                ox = max(0.0, (self.width() - w) / 2.0)
                oy = max(0.0, (self.height() - h) / 2.0)
            nx = (float(pos.x()) - ox) / w
            ny = (float(pos.y()) - oy) / h
            if 0.0 <= nx <= 1.0 and 0.0 <= ny <= 1.0:
                return nx, ny
            return None

        def mouseMoveEvent(self, event: Any) -> None:
            pt = self._norm_pos(event.position())
            if pt is not None:
                self.point_hovered.emit(pt[0], pt[1])
            super().mouseMoveEvent(event)

        def mousePressEvent(self, event: Any) -> None:
            if event.button() == Qt.MouseButton.LeftButton:
                pt = self._norm_pos(event.position())
                if pt is not None:
                    self.point_picked.emit(pt[0], pt[1])
            super().mousePressEvent(event)

    class LiveScreenshotWidget(QWidget):
        frame_ready = Signal(QImage, str)
        status_ready = Signal(str)
        point_picked = Signal(float, float)

        def __init__(self, widget_parent: Any = None) -> None:
            super().__init__(widget_parent)
            self._capture_executor = self._new_capture_executor()
            self._capture_pending = False
            self._capture_pending_at = 0.0
            self._capture_future: Any = None
            self._last_status = ""
            self._last_frame_at = 0.0
            self._last_raw_frame: np.ndarray | None = None
            self._active = False
            self.reuse_frame_age = 0.08
            self.own_capture_gap = 0.08
            self._own_capture_at = 0.0

            self.preview = LivePreviewLabel()
            self.status_label = Text("预览已暂停", "muted", self, elide=True)
            self.coord_label = Text(
                "坐标拾取：点击画面可填入单击测试坐标", "muted", self, elide=True
            )
            self.black_screen_alert = Alert(
                "warn",
                self,
                text="检测到疑似黑屏（均亮 < 2.0），请确认游戏未最小化且未处于独占全屏。",
            )
            self.black_screen_alert.hide()

            self.btn_toggle = Button(
                "开启实时预览", "secondary", "play", "sm", self, on_click=self.toggle_preview
            )
            self.btn_snapshot = Button(
                "单次抓取一帧", "secondary", "crosshair", "sm", self, on_click=self.capture_once
            )
            self.btn_open_full = Button(
                "查看原图 (1:1)", "secondary", "maximize-2", "sm", self, on_click=self.open_full_image
            )

            ctrl_row = hbox(None, (0, 0, 0, 0), 8)
            ctrl_row.addWidget(self.btn_toggle)
            ctrl_row.addWidget(self.btn_snapshot)
            ctrl_row.addWidget(self.btn_open_full)
            ctrl_row.addWidget(self.status_label, 1)

            layout = vbox(self, (0, 0, 0, 0), 6)
            layout.addLayout(ctrl_row)
            layout.addWidget(self.black_screen_alert)
            layout.addWidget(self.preview)
            layout.addWidget(self.coord_label)

            self._timer = QTimer(self)
            self._timer.setInterval(PREVIEW_INTERVAL_MS)
            self._timer.timeout.connect(self._request_frame)

            self.frame_ready.connect(self._display_frame)
            self.status_ready.connect(self._display_empty)
            self.preview.point_hovered.connect(self._on_point_hovered)
            self.preview.point_picked.connect(self._on_point_picked)
            self.destroyed.connect(self._shutdown)
            self._apply_theme()
            theme.on_theme_changed(self, self._apply_theme)

        def _apply_theme(self) -> None:
            self.setStyleSheet(theme.style_sheet())

        @staticmethod
        def _new_capture_executor() -> ThreadPoolExecutor:
            return ThreadPoolExecutor(
                max_workers=1, thread_name_prefix="YesNkLivePreview"
            )

        def _on_point_hovered(self, nx: float, ny: float) -> None:
            rx, ry = round(nx * 1920), round(ny * 1080)
            self.coord_label.set_text(
                f"悬停：({nx * 100:.1f}%, {ny * 100:.1f}%) · 1080P 参考像素 ({rx}, {ry})"
            )

        def _on_point_picked(self, nx: float, ny: float) -> None:
            rx, ry = round(nx * 1920), round(ny * 1080)
            self.coord_label.set_text(
                f"已拾取：({nx * 100:.1f}%, {ny * 100:.1f}%) · 1080P=({rx}, {ry})，已同步至测试坐标"
            )
            self.point_picked.emit(nx, ny)

        def toggle_preview(self) -> None:
            if self._active:
                self.stop_preview()
            else:
                self.start_preview()

        def start_preview(self) -> None:
            self._active = True
            self.btn_toggle.set_label("暂停实时预览")
            self.btn_toggle.set_icon_name("pause")
            if not self._timer.isActive():
                self._timer.start()
            self._request_frame()

        def stop_preview(self) -> None:
            self._active = False
            self.btn_toggle.set_label("开启实时预览")
            self.btn_toggle.set_icon_name("play")
            if self._timer.isActive():
                self._timer.stop()
            self._display_status("预览已暂停")

        def hideEvent(self, event: Any) -> None:
            if self._active:
                self.stop_preview()
            super().hideEvent(event)

        def capture_once(self) -> None:
            self._request_frame(force=True)

        def open_full_image(self) -> bool:
            """将当前原始高分辨率帧保存到 screenshots/probes/ 并用系统看图器打开。"""
            frame = self._last_raw_frame
            if frame is None:
                self._display_status("暂无可查看的截图，请先抓取一帧")
                return False
            from yes_nk.tasks.BaseNikkeTask import probe_output_dir
            from yes_nk.utils import image_io

            out_dir = probe_output_dir()
            out_dir.mkdir(parents=True, exist_ok=True)
            out_path = out_dir / "live_preview_latest.png"
            if not image_io.write(out_path, frame):
                return False
            try:
                if sys.platform == "win32":
                    os.startfile(str(out_path))  # type: ignore[attr-defined]
                else:
                    subprocess.Popen(["xdg-open", str(out_path)])
                self._display_status(f"已打开原图 {frame.shape[1]}×{frame.shape[0]}：{out_path.name}")
                return True
            except Exception:
                return False

        @staticmethod
        def _frame_to_image(frame: np.ndarray) -> QImage:
            if frame.ndim == 2:
                rgb = cv2.cvtColor(frame, cv2.COLOR_GRAY2RGB)
            elif frame.shape[2] == 4:
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGRA2RGB)
            else:
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            height, width = rgb.shape[:2]
            return QImage(
                rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888
            ).copy()

        def _capture_image(
            self, fit: tuple[int, int] | None = None
        ) -> tuple[QImage | None, str | None]:
            dm = data.device_manager()
            if dm is None:
                return None, "引擎未连接（请通过 main.py / main_debug.py 启动）"
            get_pref = getattr(dm, "get_preferred_device", None)
            if callable(get_pref) and get_pref() is None:
                return None, "等待识别《胜利女神：新的希望》窗口"
            method = getattr(dm, "capture_method", None)
            if method is None:
                return None, "等待初始化抓图方式"
            try:
                conn = getattr(method, "connected", None)
                if callable(conn) and not conn():
                    return None, "抓图句柄未连接"
            except Exception:
                return None, "抓图状态异常"

            frame = _recent_executor_frame(self.reuse_frame_age)
            if frame is None:
                now = time.time()
                if now - self._own_capture_at < self.own_capture_gap:
                    return None, None
                self._own_capture_at = now
                frame = method.get_frame()
            if frame is None:
                return None, "暂无截图（游戏窗口可能被最小化或未启动）"

            h, w = frame.shape[:2]
            self._last_raw_frame = frame[:, :, :3].copy() if frame.ndim >= 3 else frame.copy()
            target_fit = fit if fit is not None else NATIVE_MAX_SIZE
            luma = float(frame[::8, ::8, :3].mean()) if frame.ndim >= 3 else float(frame[::8, ::8].mean())
            img = self._frame_to_image(_fit_frame(frame, target_fit))
            mname = method.get_name() if callable(getattr(method, "get_name", None)) else str(method)
            dark_hint = " · 警告:疑似黑屏" if luma < 2.0 else ""
            return img, f"{w}×{h} 原生 · {mname} · 均亮 {luma:.1f}{dark_hint}"

        def _preview_pixel_size(self) -> tuple[int, int] | None:
            """当前预览框的物理像素尺寸（仅 GUI 线程调用），交给抓图 worker 预先缩放。"""
            preview = self.preview
            width = int(preview.width())
            height = int(preview.height())
            if width <= 0 or height <= 0:
                return None
            dpr = max(1.0, float(preview.devicePixelRatioF() or 1.0))
            return max(1, round(width * dpr)), max(1, round(height * dpr))

        def _request_frame(self, force: bool = False) -> None:
            if not self._active and not force:
                return
            if self._capture_pending:
                if time.time() - self._capture_pending_at < CAPTURE_TIMEOUT_SECONDS:
                    return
                self._restart_capture_executor()
            self._capture_pending = True
            self._capture_pending_at = time.time()
            # 在 GUI 线程读取预览框尺寸，把缩放放到 worker 线程的 _capture_image(fit) 里做。
            fit = self._preview_pixel_size()
            try:
                fut = self._capture_executor.submit(self._capture_image, fit)
            except RuntimeError:
                self._capture_pending = False
                return
            self._capture_future = fut
            fut.add_done_callback(
                lambda f, keep_display=force: self._on_capture_done(f, keep_display)
            )

        def _on_capture_done(self, fut: Any, force: bool) -> None:
            try:
                img, status = fut.result()
                if img is not None:
                    self.frame_ready.emit(img, status or "")
                elif status:
                    self.status_ready.emit(status)
            except Exception as exc:
                self.status_ready.emit(f"抓图异常：{exc}")
            finally:
                if fut is self._capture_future:
                    self._capture_pending = False
                    self._capture_pending_at = 0.0
                    self._capture_future = None
                _ = force

        def _display_frame(self, image: QImage, status: str) -> None:
            self._last_frame_at = time.time()
            self.preview.set_image(image)
            self._display_status(status)

        def _display_empty(self, status: str) -> None:
            self.preview.set_image(None)
            self._display_status(status)

        def _display_status(self, status: str) -> None:
            is_dark_warn = "疑似黑屏" in status
            self.black_screen_alert.setVisible(is_dark_warn)
            set_prop(self.status_label, "role", "warn" if is_dark_warn else "muted")
            if status == self._last_status:
                return
            self._last_status = status
            self.status_label.set_text(status)

        def _restart_capture_executor(self) -> None:
            old = self._capture_executor
            self._capture_executor = self._new_capture_executor()
            self._capture_pending = False
            self._capture_pending_at = 0.0
            self._capture_future = None
            old.shutdown(wait=False, cancel_futures=True)

        def _shutdown(self) -> None:
            self.stop_preview()
            self._capture_executor.shutdown(wait=False, cancel_futures=True)

    return LiveScreenshotWidget(parent)
