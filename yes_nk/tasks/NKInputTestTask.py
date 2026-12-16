"""NIKKE 输入链路对比探针任务（对齐 YES-BD2 tasks/BD2InputTestTask.py，含 Seize ESC 验证）。

专门排查“到底是没认到，还是点击/滚轮/按键没生效”：
1. 动作前保存 `00_before` 截图与 OCR；
2. 执行一次单点点击、区域滚轮或按键（ESC 走瞬时前台 Seize SendInput）；
3. 等待配置秒数后再保存 `01_after` 截图与 OCR，并计算画面均值变化 `visual_delta_mean` 与窗口/权限诊断信息，
   输出至 `screenshots/probes/nk_*_input_test_latest.txt`。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Callable

import numpy as np

from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask

try:
    from ok.util.process import is_admin as _ok_is_admin
except Exception:  # pragma: no cover

    def _ok_is_admin() -> bool:
        return False


try:
    from qfluentwidgets import FluentIcon

    _GAME_ICON = FluentIcon.GAME
    _GROUP_ICON = FluentIcon.BOOK_SHELF
except Exception:  # pragma: no cover
    _GAME_ICON = None
    _GROUP_ICON = None

REFERENCE_WIDTH = 1920
REFERENCE_HEIGHT = 1080
DEFAULT_WHEEL_REGION = (
    0.20,
    0.15,
    0.80,
    0.85,
)
WHEEL_DIRECTIONS = {"向上": 1, "向下": -1}
KEY_CHOICES = ("ESC", "SPACE", "ENTER")
REFERENCE_POINT_MODE_KEY = "点击 1920×1080 参考像素点"
REFERENCE_POINT_X_KEY = "单点横坐标像素"
REFERENCE_POINT_Y_KEY = "单点纵坐标像素"


class _NKInputProbeTask(BaseNikkeTask):
    """输入前后对比探针公共父类。"""

    output_prefix = "nk_input_test"
    output_latest = "nk_input_test_latest.txt"
    input_test_label = "输入测试文件"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.visible = True
        if _GAME_ICON is not None:
            self.icon = _GAME_ICON
        if _GROUP_ICON is not None:
            self.group_icon = _GROUP_ICON
        if not isinstance(getattr(self, "config_type", None), dict):
            self.config_type: dict[str, Any] = {}
        if not isinstance(getattr(self, "config_description", None), dict):
            self.config_description: dict[str, str] = {}
        self.default_config.update(
            {
                "每步等待秒数": 1.0,
                "OCR 识别阈值": 0.2,
            }
        )
        self.config_description.update(
            {
                "每步等待秒数": "执行输入动作后等待几秒再截取 01_after 画面。",
                "OCR 识别阈值": "记录前后帧 OCR 文本时使用的最低置信度。",
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    @staticmethod
    def _percent_to_relative(value: Any) -> float:
        return max(0.0, min(1.0, float(value) / 100.0))

    def _add_reference_point_config(self, default_x: int, default_y: int) -> None:
        self.default_config.update(
            {
                REFERENCE_POINT_MODE_KEY: False,
                REFERENCE_POINT_X_KEY: default_x,
                REFERENCE_POINT_Y_KEY: default_y,
            }
        )
        self.config_description.update(
            {
                REFERENCE_POINT_MODE_KEY: "开启后使用下面的 1920×1080 参考像素坐标；关闭时使用百分比。",
                REFERENCE_POINT_X_KEY: "1920×1080 参考横坐标像素，运行时按当前分辨率等比换算。",
                REFERENCE_POINT_Y_KEY: "1920×1080 参考纵坐标像素，运行时按当前分辨率等比换算。",
            }
        )
        self.config_type.update(
            {
                REFERENCE_POINT_X_KEY: {"min": 0, "max": REFERENCE_WIDTH, "step": 1},
                REFERENCE_POINT_Y_KEY: {"min": 0, "max": REFERENCE_HEIGHT, "step": 1},
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def _configured_reference_point(
        self, default_x: int, default_y: int
    ) -> tuple[float, float]:
        x = max(
            0,
            min(
                REFERENCE_WIDTH,
                int(self.config.get(REFERENCE_POINT_X_KEY, default_x)),
            ),
        )
        y = max(
            0,
            min(
                REFERENCE_HEIGHT,
                int(self.config.get(REFERENCE_POINT_Y_KEY, default_y)),
            ),
        )
        return x / REFERENCE_WIDTH, y / REFERENCE_HEIGHT

    def _diagnostic_lines(self) -> list[str]:
        executor = getattr(self, "executor", None)
        interaction = getattr(executor, "interaction", None)
        dm = getattr(executor, "device_manager", None)
        hwnd_window = getattr(dm, "hwnd_window", None)
        lines = [
            f"interaction={interaction.__class__.__name__ if interaction else '<none>'}",
            f"is_admin={bool(_ok_is_admin())}",
        ]
        if hwnd_window is not None:
            lines.extend(
                [
                    f"hwnd={getattr(hwnd_window, 'hwnd', 0)}",
                    f"hwnd_title={getattr(hwnd_window, 'hwnd_title', '')}",
                    f"hwnd_exists={bool(getattr(hwnd_window, 'exists', False))}",
                    f"hwnd_foreground={bool(getattr(hwnd_window, 'visible', False))}",
                    f"hwnd_pos={getattr(hwnd_window, 'x', 0)},{getattr(hwnd_window, 'y', 0)}",
                    f"hwnd_size={getattr(hwnd_window, 'width', 0)}x{getattr(hwnd_window, 'height', 0)}",
                ]
            )
        return lines

    def _capture_step(
        self,
        timestamp: str,
        step_name: str,
        lines: list[str],
        previous_frame: np.ndarray | None,
        ocr_threshold: float,
    ) -> np.ndarray:
        frame = self.capture_frame_or_raise(f"{self.output_prefix}_{timestamp}_{step_name}")
        boxes = self.ocr_frame(frame=frame, threshold=ocr_threshold)
        texts = [str(getattr(box, "name", "") or "") for box in boxes if getattr(box, "name", "")]
        lines.append(f"[{step_name}]")
        lines.append(f"ocr_text_count={len(texts)}")
        if texts:
            lines.append("ocr_texts=" + " | ".join(texts[:30]))
        if previous_frame is not None and getattr(previous_frame, "shape", None) == getattr(frame, "shape", None):
            delta = float(
                np.mean(np.abs(frame.astype(np.int16) - previous_frame.astype(np.int16)))
            )
            lines.append(f"visual_delta_mean={delta:.4f}")
        lines.append("")
        return frame

    def run_input_probe(
        self,
        action_name: str,
        details: list[str],
        action: Callable[[np.ndarray], Any],
    ) -> bool:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        step_sleep = max(0.0, float(self.config.get("每步等待秒数", 1.0)))
        ocr_threshold = float(self.config.get("OCR 识别阈值", 0.2))
        lines = [
            f"timestamp={timestamp}",
            f"test={action_name}",
            f"capture_method={self.capture_method_name}",
            *self._diagnostic_lines(),
            *details,
            "",
        ]
        before_frame = self._capture_step(
            timestamp,
            "00_before",
            lines,
            previous_frame=None,
            ocr_threshold=ocr_threshold,
        )
        self.log_info(f"输入测试开始：{action_name}")
        action_outcome = action(before_frame)
        if action_outcome is not None:
            lines.append(f"action_return={action_outcome}")
        if step_sleep > 0:
            self._timed_sleep(step_sleep)
        self._capture_step(
            timestamp,
            "01_after",
            lines,
            previous_frame=before_frame,
            ocr_threshold=ocr_threshold,
        )
        lines.append(f"result={action_name}")
        output_path = self.write_probe_text(
            self.output_latest,
            lines,
            info_label=self.input_test_label,
        )
        self.log_info(f"NIKKE 输入测试完成（{action_name}）：{output_path}")
        return True


class NKMouseClickInputTestTask(_NKInputProbeTask):
    """验证指定坐标后台鼠标点击是否生效。"""

    output_prefix = "nk_mouse_click_input_test"
    output_latest = "nk_mouse_click_input_test_latest.txt"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = "NIKKE 鼠标单击测试"
        self.description = "在指定相对百分比或 1920×1080 参考坐标单击一次，对比前后画面。"
        self.group_name = "测试"
        self.default_config.update(
            {
                "点击 X 百分比": 66.0,
                "点击 Y 百分比": 68.0,
            }
        )
        self.config_description.update(
            {
                "点击 X 百分比": "点击位置横向百分比（0~100，默认 66% 对应大厅方舟附近）。",
                "点击 Y 百分比": "点击位置纵向百分比（0~100，默认 68% 对应大厅方舟附近）。",
            }
        )
        self._add_reference_point_config(1280, 735)

    def _configured_click_point(self) -> tuple[bool, float, float]:
        use_ref = bool(self.config.get(REFERENCE_POINT_MODE_KEY, False))
        if use_ref:
            x, y = self._configured_reference_point(1280, 735)
        else:
            x = self._percent_to_relative(self.config.get("点击 X 百分比", 66.0))
            y = self._percent_to_relative(self.config.get("点击 Y 百分比", 68.0))
        return use_ref, x, y

    def run(self) -> bool:
        use_ref, click_x, click_y = self._configured_click_point()
        return self.run_input_probe(
            "mouse_click",
            [
                "coordinate_mode="
                + ("reference_pixel_point" if use_ref else "percent_point"),
                f"click={click_x:.6f},{click_y:.6f}",
            ],
            lambda _frame: self.click_relative(click_x, click_y),
        )


class NKMouseWheelInputTestTask(_NKInputProbeTask):
    """验证列表区域焦点点击与滚轮滑动是否生效。"""

    output_prefix = "nk_mouse_wheel_input_test"
    output_latest = "nk_mouse_wheel_input_test_latest.txt"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = "NIKKE 鼠标滚轮测试"
        self.description = "在指定区域焦点点击后连续发送滚轮事件，对比前后画面。"
        self.group_name = "测试"
        left, top, right, bottom = DEFAULT_WHEEL_REGION
        self.default_config.update(
            {
                "滚轮方向": "向下",
                "滚轮次数": 6,
                "滚轮间隔秒数": 0.1,
                "区域左 X 百分比": left * 100,
                "区域上 Y 百分比": top * 100,
                "区域右 X 百分比": right * 100,
                "区域下 Y 百分比": bottom * 100,
            }
        )
        self.config_type.update(
            {
                "滚轮方向": {"type": "drop_down", "options": list(WHEEL_DIRECTIONS)},
                "滚轮次数": {"min": 1, "max": 100, "step": 1},
                "滚轮间隔秒数": {"min": 0.0, "max": 2.0, "step": 0.05},
            }
        )
        self._add_reference_point_config(960, 540)

    def _wheel_point(self) -> tuple[bool, tuple[float, float]]:
        if bool(self.config.get(REFERENCE_POINT_MODE_KEY, False)):
            return True, self._configured_reference_point(960, 540)
        left = self._percent_to_relative(self.config.get("区域左 X 百分比", 20.0))
        top = self._percent_to_relative(self.config.get("区域上 Y 百分比", 15.0))
        right = self._percent_to_relative(self.config.get("区域右 X 百分比", 80.0))
        bottom = self._percent_to_relative(self.config.get("区域下 Y 百分比", 85.0))
        return False, ((left + right) / 2.0, (top + bottom) / 2.0)

    def _perform_wheel(
        self,
        frame: np.ndarray,
        center: tuple[float, float],
        amount: int,
        count: int,
        interval: float,
    ) -> str:
        interaction = getattr(getattr(self, "executor", None), "interaction", None)
        if interaction is None or not hasattr(interaction, "scroll"):
            raise RuntimeError("当前交互对象不支持滚轮输入测试")
        height, width = int(frame.shape[0]), int(frame.shape[1])
        x = round(center[0] * width)
        y = round(center[1] * height)

        def _do() -> None:
            interaction.click(x, y, move_back=False, name="nk_wheel_focus", down_time=0.02, move=True)
            for idx in range(count):
                interaction.scroll(x, y, amount)
                if idx + 1 < count and interval > 0:
                    self._timed_sleep(interval)

        if hasattr(interaction, "operate"):
            interaction.operate(_do, block=True, restore_cursor=True)
        else:
            _do()
        return f"scrolled({x},{y})x{count}@{amount}"

    def run(self) -> bool:
        direction = str(self.config.get("滚轮方向", "向下"))
        if direction not in WHEEL_DIRECTIONS:
            direction = "向下"
        amount = WHEEL_DIRECTIONS[direction]
        count = max(1, min(100, int(self.config.get("滚轮次数", 6))))
        interval = max(0.0, min(2.0, float(self.config.get("滚轮间隔秒数", 0.1))))
        use_ref, center = self._wheel_point()
        return self.run_input_probe(
            "mouse_wheel_down" if amount < 0 else "mouse_wheel_up",
            [
                "coordinate_mode=" + ("reference_pixel_point" if use_ref else "percent_region_center"),
                f"scroll_point={center[0]:.6f},{center[1]:.6f}",
                f"scroll_count={count}",
                f"scroll_amount={amount}",
            ],
            lambda frame: self._perform_wheel(frame, center, amount, count, interval),
        )


class NKKeyInputTestTask(_NKInputProbeTask):
    """验证按键与 MaaNikke 瞬时前台 Seize (SendInput) ESC 是否正常触发并切回原窗口。"""

    output_prefix = "nk_key_input_test"
    output_latest = "nk_key_input_test_latest.txt"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = "NIKKE 按键与 Seize ESC 测试"
        self.description = "发送一次按键（ESC 默认走瞬时前台 SendInput 扫描码并还原原窗口），对比前后画面。"
        self.group_name = "测试"
        self.default_config.update({"按键名称": "ESC"})
        self.config_description.update(
            {"按键名称": "要发送的按键名称，如 ESC / SPACE / ENTER。"}
        )
        self.config_type.update(
            {"按键名称": {"type": "drop_down", "options": list(KEY_CHOICES)}}
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def _send_test_key(self, key: str) -> str:
        norm = str(key or "ESC").strip().upper()
        if norm in ("ESC", "ESCAPE"):
            seize_ok = self.send_foreground_esc()
            if seize_ok:
                return "seize_sendinput_esc=True"
        self.send_key(norm)
        return f"send_key={norm}"

    def run(self) -> bool:
        key = str(self.config.get("按键名称", "ESC")).strip().upper() or "ESC"
        return self.run_input_probe(
            f"key_{key.lower()}",
            [f"target_key={key}"],
            lambda _frame: self._send_test_key(key),
        )
