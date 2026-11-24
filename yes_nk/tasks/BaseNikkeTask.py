"""YES-NK 任务基类，完整对齐 YES-BD2 (ok-script) 的混合识别与闭环状态机工作方式。

识别与执行核心原则（复刻 YES-BD2 实战经验）：
1. 局部 ROI 模板匹配（ok-script COCO 特征 `find_one`）+ 局部 ROI OCR 文字识别（`box_of_screen` + `ocr`）；
2. 关键动作闭环确认（`press_and_confirm` / `press_next` / `enter_page`）：按了必须看到目标画面或进度，
   仅对无害导航动作在原画面未变时安全补按/ESC/固定位兜底，付费/抽卡/战斗按钮严格 `harmless=False` 绝不重复按；
3. 全程帧级看门狗（`FrozenWatch` / `ProgressWait` / `wait_battle_result`）：黑屏与加载提示给予 45 秒宽限，
   真卡死 10 秒触发 `FrozenScreen` 并按步骤归位大厅。
"""

from __future__ import annotations

import math
import re
import time
from typing import Any, Callable, Iterable, Optional, Sequence

from yes_nk.scene.NikkeScene import NikkeROI, NikkeScene, NormalizedBox
from yes_nk.utils.frozen_screen import (
    LOADING_RING_ROI,
    FrozenScreen,
    FrozenWatch,
    loading_percent,
    loading_words,
    ring_percent,
)
from yes_nk.utils.press_confirm import CONFIRM_TIMEOUT_SECONDS, POLL_SECONDS, RETRY_AFTER_SECONDS
from yes_nk.utils.press_confirm import PressOutcome
from yes_nk.utils.press_confirm import press_and_confirm as _press_and_confirm
from yes_nk.utils.press_next import Next, NextOutcome
from yes_nk.utils.press_next import press_next as _press_next
from yes_nk.utils.screen_unchanged import screen_changed, small_screen
from yes_nk.utils.wait_limits import (
    LOADING_MAX_SECONDS,
    STUCK_SECONDS,
    ProgressWait,
    is_loading_dark,
    read_loading_sign,
    scene,
)
from yes_nk.utils.window_1080p import evaluate_client_geometry

try:
    from ok import BaseTask as _OkBaseTask
    from ok import TriggerTask as _OkTriggerTask
    from ok.task.exceptions import FinishedException, TaskDisabledException

    _HAS_OK_TASK = True
except Exception:  # pragma: no cover - 非 Windows 或无 ok-script 环境下启用可测试基类
    _HAS_OK_TASK = False

    class FinishedException(Exception):  # type: ignore[no-redef]
        pass

    class TaskDisabledException(Exception):  # type: ignore[no-redef]
        pass

    class _OkBaseTask:  # type: ignore[no-redef]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self.name: str = self.__class__.__name__
            self.description: str = ""
            self.default_config: dict[str, Any] = {}
            self.config: dict[str, Any] = {}
            self.scene: Any = None

        def log_info(self, message: str, notify: bool = False) -> None:
            _ = (message, notify)

        def log_error(self, message: str, exception: Any = None, notify: bool = False) -> None:
            _ = (message, exception, notify)

        def sleep(self, seconds: float) -> None:
            _ = seconds

        def box_of_screen(self, x1: float, y1: float, x2: float, y2: float, name: str = "") -> Any:
            return (x1, y1, x2, y2, name)

        def ocr(self, *args: Any, **kwargs: Any) -> list[Any]:
            _ = (args, kwargs)
            return []

        def find_one(self, feature_name: str, *args: Any, **kwargs: Any) -> Any:
            _ = (feature_name, args, kwargs)
            return None

        def click(self, *args: Any, **kwargs: Any) -> None:
            _ = (args, kwargs)

        def click_box(self, box: Any, *args: Any, **kwargs: Any) -> None:
            _ = (box, args, kwargs)

        def click_relative(self, x: float, y: float, *args: Any, **kwargs: Any) -> None:
            _ = (x, y, args, kwargs)

        def send_key(self, key: str, *args: Any, **kwargs: Any) -> None:
            _ = (key, args, kwargs)

    class _OkTriggerTask(_OkBaseTask):  # type: ignore[no-redef]
        pass


class _StandaloneMethodStub:
    width = 1920
    height = 1080


class _StandaloneInteractionStub:
    def on_run(self) -> None:
        return None


class _StandaloneDeviceManagerStub:
    supported_ratio = None


class _StandaloneExecutorStub:
    """无引擎直连单测时供 ok.BaseTask.__init__ 读取的最小占位执行器。"""

    scene = None
    feature_set = None
    frame = None
    device_manager = _StandaloneDeviceManagerStub()
    paused = False
    method = _StandaloneMethodStub()
    interaction = _StandaloneInteractionStub()

    def __init__(self) -> None:
        self.config: dict[str, Any] = {}

    def enqueue_onetime_task(self, _task: Any) -> None:
        return None

    def nullable_frame(self) -> None:
        return None


_SAFE_CENTER_DIALOG_FORBIDDEN = (
    "珠宝",
    "钻石",
    "￥",
    "¥",
    "消耗",
    "购买",
    "付费",
    "招募",
    "刷新",
    "放弃",
    "解散",
    "删除",
    "退出游戏",
)


class _SimpleBox:
    """无 ok-script 依赖下的轻量边界框占位对象（兼容 click_box 接口）。"""

    def __init__(self, x: int, y: int, width: int, height: int, confidence: float = 1.0, name: str = "") -> None:
        self.x = int(x)
        self.y = int(y)
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.confidence = float(confidence)
        self.name = name

    def relative_with_variance(self, relative_x: float = 0.5, relative_y: float = 0.5) -> tuple[int, int]:
        return (
            int(round(self.x + self.width * relative_x)),
            int(round(self.y + self.height * relative_y)),
        )


def _make_box(x: int, y: int, width: int, height: int, confidence: float, name: str) -> Any:
    try:
        from ok.feature.Box import Box

        return Box(x, y, width, height, confidence=confidence, name=name)
    except Exception:
        return _SimpleBox(x, y, width, height, confidence=confidence, name=name)


class BaseNikkeTask(_OkBaseTask):
    """所有《胜利女神：新的希望》一次性日常任务的公共闭环父类。"""

    # 子类可根据幂等安全性覆盖：仅幂等无消费任务可设为 True 启用回大厅后整段重试
    frozen_retry: bool = False
    failure_retry: bool | None = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        _used_stub = False
        if _HAS_OK_TASK and not args and "executor" not in kwargs and "app" not in kwargs:
            args = (_StandaloneExecutorStub(), None)
            _used_stub = True
        super().__init__(*args, **kwargs)
        if getattr(self, "config", None) is None:
            self.config = {}
        if _used_stub:
            if hasattr(self, "enable"):
                self.enable()
            else:
                self._enabled = True
        if getattr(self, "config", None) is None:
            self.config = {}
        self.nikke_scene: NikkeScene = NikkeScene()
        self.default_config.update(
            {
                "OCR 匹配阈值": 0.78,
                "模板匹配阈值": 0.82,
                "动作后基础等待(秒)": 0.8,
                "返回大厅最大重试次数": 8,
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

        self._frozen_watch: FrozenWatch | None = None
        self._scene_at_press: Any = None
        self._last_step_label: str = ""
        self._why: str = ""
        self._simulated_clock_offset: float = 0.0

    def _now(self) -> float:
        return time.monotonic() + self._simulated_clock_offset

    def _timed_sleep(self, seconds: float) -> None:
        secs = max(0.0, float(seconds))
        t0 = time.monotonic()
        self.sleep(secs)
        elapsed = time.monotonic() - t0
        if secs > 0 and elapsed < secs * 0.5:
            self._simulated_clock_offset += max(0.0, secs - elapsed)

    def _wait_step(self, multiplier: float = 1.0) -> None:
        base = float(self.config.get("动作后基础等待(秒)", 0.8))
        self._timed_sleep(max(0.1, base * multiplier))

    def _log_warn(self, message: str) -> None:
        warn_fn = getattr(self, "log_warning", None)
        if callable(warn_fn):
            warn_fn(message)
        else:
            self.log_info(message)

    def capture_frame(self) -> Any:
        """安全获取当前帧画面（无游戏运行时或单测环境下安全返回 None）。"""
        next_frame_fn = getattr(self, "next_frame", None)
        if callable(next_frame_fn):
            try:
                return next_frame_fn()
            except (TaskDisabledException, FinishedException, FrozenScreen):
                raise
            except Exception:
                return None
        return getattr(self, "frame", None)

    def notify_pressed(self, point: tuple | None = None, frame: Any = None) -> None:
        """记录按键时刻画面快照并同步通知 FrozenWatch。"""
        if frame is None:
            frame = self.capture_frame()
        self._scene_at_press = scene(frame)
        if self._frozen_watch is not None:
            self._frozen_watch.pressed(point)

    def notify_progress(self) -> None:
        """通知 FrozenWatch 当前流程已取得有效推进。"""
        if self._frozen_watch is not None:
            self._frozen_watch.progress()

    def detect_loading_sign(self, frame: Any = None) -> str:
        """检测加载圆环百分比或加载字样。无实帧时不触发 OCR，直接返回空串。"""
        if frame is None:
            return ""
        try:
            ring_boxes = self.ocr(box=self.roi(LOADING_RING_ROI, name="loading_ring")) or []
            pct = ring_percent(ring_boxes)
            if pct:
                return pct
        except (TaskDisabledException, FinishedException, FrozenScreen):
            raise
        except Exception:
            pass

        try:
            height, width = frame.shape[:2]
            text_boxes = self.ocr(box=self.roi((0.15, 0.70, 0.85, 0.98), name="loading_words")) or []
            pct2 = loading_percent(text_boxes, width, height)
            if pct2:
                return pct2
            joined = " ".join(str(getattr(item, "name", "") or "") for item in text_boxes)
            return loading_words(joined)
        except (TaskDisabledException, FinishedException, FrozenScreen):
            raise
        except Exception:
            return ""

    def is_loading_screen(self, frame: Any = None) -> bool:
        """判断当前是否处于过场加载状态（无帧直接返回 False）。"""
        if frame is None:
            frame = self.capture_frame()
        if frame is None:
            return False
        if is_loading_dark(frame):
            return True
        return bool(self.detect_loading_sign(frame))

    def watch_frame(self, frame: Any = None, now: float | None = None) -> Any:
        """喂帧给看门狗并在真卡死时附带可读步骤名抛出 FrozenScreen。"""
        if frame is None:
            frame = self.capture_frame()
        if self._frozen_watch is None or frame is None:
            return frame
        ts = self._now() if now is None else now
        try:
            self._frozen_watch.look(frame, now=ts)
        except FrozenScreen as exc:
            sign = read_loading_sign(frame) or self.detect_loading_sign(frame)
            if sign:
                self._frozen_watch.hold_for_loading(sign)
                return frame
            detail = str(exc).strip()
            step = self._last_step_label.strip()
            if step and detail:
                msg = f"{step}：{detail}"
            elif detail:
                msg = detail
            elif step:
                msg = f"{step}：画面长时间无响应"
            else:
                msg = "画面长时间无响应"
            self._why = msg
            raise FrozenScreen(msg) from exc
        return frame

    def roi(self, box: NormalizedBox, name: str = "") -> Any:
        x1, y1, x2, y2 = box
        return self.box_of_screen(x1, y1, x2, y2, name=name)

    def ocr_in_roi(
        self,
        box: NormalizedBox,
        match: Optional[str | re.Pattern[str] | Sequence[str]] = None,
        name: str = "",
    ) -> list[Any]:
        """在 16:9 归一化 ROI 内执行 OCR，缩小扫描范围提升帧率与准确率。"""
        threshold = float(self.config.get("OCR 匹配阈值", 0.78))
        target_box = self.roi(box, name=name)
        kwargs: dict[str, Any] = {"box": target_box, "threshold": threshold}
        if match is not None:
            kwargs["match"] = match
        return self.ocr(**kwargs) or []

    def has_ocr(
        self,
        box: NormalizedBox,
        keywords: str | Sequence[str],
        name: str = "",
    ) -> bool:
        patterns = [keywords] if isinstance(keywords, str) else list(keywords)
        return bool(self.ocr_in_roi(box, match=patterns, name=name))

    @staticmethod
    def _build_rotation_angles(angle_step: int, angle_range: int) -> list[float]:
        """生成与 MaaNikke RotatedOCR 一致的 0°/±step/±2step 交替角度序列。"""
        angles: list[float] = [0.0]
        step = int(angle_step)
        rng = int(angle_range)
        if step <= 0 or rng <= 0:
            return angles
        for idx in range(1, rng // step + 1):
            deg = float(idx * step)
            angles.append(+deg)
            angles.append(-deg)
        if rng % step != 0:
            angles.append(float(rng))
            angles.append(float(-rng))
        return angles

    @staticmethod
    def _rotate_and_enhance_crop(
        crop: Any,
        angle: float,
        scale_factor: int = 2,
        sharpen_strength: float = 1.0,
    ) -> Any:
        """按 MaaNikke RotatedOCR 流程对裁剪 ROI 做旋转 + LANCZOS 上采样 + Unsharp Mask 锐化。"""
        import numpy as np
        from PIL import Image, ImageFilter

        mode = "L" if getattr(crop, "ndim", 3) == 2 else "RGB"
        pil = Image.fromarray(crop, mode=mode)
        if angle != 0.0:
            pil = pil.rotate(angle, expand=True, fillcolor=0 if mode == "L" else (0, 0, 0))
        scale = max(1, int(scale_factor))
        if scale > 1:
            resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
            pil = pil.resize((pil.width * scale, pil.height * scale), resampling)
        if sharpen_strength > 0:
            blurred = pil.filter(ImageFilter.GaussianBlur(radius=2))
            orig_arr = np.array(pil, dtype=np.float32)
            blur_arr = np.array(blurred, dtype=np.float32)
            sharpened = orig_arr + float(sharpen_strength) * (orig_arr - blur_arr)
            arr = np.clip(sharpened, 0, 255).astype(np.uint8)
        else:
            arr = np.array(pil)
        if arr.ndim == 2:
            arr = np.stack([arr] * 3, axis=-1)
        return arr

    @staticmethod
    def _map_rotated_box(
        ocr_box: Any,
        angle: float,
        crop_size: tuple[int, int],
        roi_offset: tuple[int, int],
        scale: int,
    ) -> Any:
        """将旋转增强图上的 OCR 命中框逆映射回原始整帧坐标。"""
        crop_w, crop_h = crop_size
        roi_x, roi_y = roi_offset
        scale_val = max(1, int(scale))
        bx = float(getattr(ocr_box, "x", 0.0))
        by = float(getattr(ocr_box, "y", 0.0))
        bw = float(getattr(ocr_box, "width", crop_w * scale_val))
        bh = float(getattr(ocr_box, "height", crop_h * scale_val))
        conf = float(getattr(ocr_box, "confidence", 1.0))
        hit_name = str(getattr(ocr_box, "name", "") or "")

        rx, ry, rw, rh = bx / scale_val, by / scale_val, bw / scale_val, bh / scale_val
        rcx, rcy = rx + rw / 2.0, ry + rh / 2.0
        if angle == 0.0:
            ox = rcx + roi_x - rw / 2.0
            oy = rcy + roi_y - rh / 2.0
            return _make_box(int(round(ox)), int(round(oy)), max(1, int(round(rw))), max(1, int(round(rh))), conf, hit_name)

        rad_abs = math.radians(abs(angle))
        cos_a = abs(math.cos(rad_abs))
        sin_a = abs(math.sin(rad_abs))
        rotated_w = int(crop_h * sin_a + crop_w * cos_a)
        rotated_h = int(crop_h * cos_a + crop_w * sin_a)
        dx = rcx - rotated_w / 2.0
        dy = rcy - rotated_h / 2.0
        rad = math.radians(angle)
        cx_crop = dx * math.cos(rad) - dy * math.sin(rad) + crop_w / 2.0
        cy_crop = dx * math.sin(rad) + dy * math.cos(rad) + crop_h / 2.0
        ox = cx_crop + roi_x - rw / 2.0
        oy = cy_crop + roi_y - rh / 2.0
        return _make_box(int(round(ox)), int(round(oy)), max(1, int(round(rw))), max(1, int(round(rh))), conf, hit_name)

    def rotated_ocr_in_roi(
        self,
        box: NormalizedBox,
        match: Optional[str | re.Pattern[str] | Sequence[str]] = None,
        name: str = "",
        *,
        frame: Any = None,
        angle_step: int = 3,
        angle_range: int = 45,
        scale_factor: int = 2,
        sharpen_strength: float = 1.0,
        threshold: Optional[float] = None,
    ) -> list[Any]:
        """对齐 MaaNikke RotatedOCR：倾斜计数（如活动 0/5 票数）的旋转 + 上采样 + 锐化 OCR，带纯回退。"""
        if frame is None:
            direct_hits = self.ocr_in_roi(box, match=match, name=name)
            if direct_hits:
                return direct_hits

        src_frame = frame if frame is not None else self._peek_latest_frame()
        shape = getattr(src_frame, "shape", None)
        if src_frame is None or shape is None or len(shape) < 2:
            if frame is not None:
                return self.ocr_in_roi(box, match=match, name=name)
            return []

        try:
            import numpy as _np  # noqa: F401
            from PIL import Image as _PILImage  # noqa: F401
        except Exception:
            return self.ocr_in_roi(box, match=match, name=name)

        img_h, img_w = int(shape[0]), int(shape[1])
        x1, y1, x2, y2 = box
        px1 = max(0, int(round(x1 * img_w)))
        py1 = max(0, int(round(y1 * img_h)))
        px2 = min(img_w, int(round(x2 * img_w)))
        py2 = min(img_h, int(round(y2 * img_h)))
        cw, ch = px2 - px1, py2 - py1
        if cw <= 0 or ch <= 0:
            return []

        roi_crop = src_frame[py1:py2, px1:px2]
        th = float(threshold) if threshold is not None else float(self.config.get("OCR 匹配阈值", 0.78))
        scale = max(1, int(scale_factor))
        angles = self._build_rotation_angles(angle_step, angle_range)

        for deg in angles:
            try:
                test_img = self._rotate_and_enhance_crop(
                    roi_crop,
                    angle=deg,
                    scale_factor=scale,
                    sharpen_strength=sharpen_strength,
                )
            except Exception:
                return self.ocr_in_roi(box, match=match, name=name)

            test_h, test_w = int(test_img.shape[0]), int(test_img.shape[1])
            sub_box = _make_box(0, 0, test_w, test_h, 1.0, name or "rotated_ocr")
            kwargs: dict[str, Any] = {"box": sub_box, "threshold": th, "frame": test_img}
            if match is not None:
                kwargs["match"] = match
            try:
                hits = self.ocr(**kwargs) or []
            except TypeError:
                return self.ocr_in_roi(box, match=match, name=name)
            if hits:
                return [
                    self._map_rotated_box(
                        hit,
                        angle=deg,
                        crop_size=(cw, ch),
                        roi_offset=(px1, py1),
                        scale=scale,
                    )
                    for hit in hits
                ]
        return []

    def send_foreground_esc(self) -> bool:
        """在实机游戏窗口存在时走瞬时前台 Seize(SendInput) 发送真实 ESC，无头/单测安全返回 False。"""
        executor = getattr(self, "executor", None)
        if executor is None or isinstance(executor, _StandaloneExecutorStub):
            return False
        interaction = getattr(executor, "interaction", None)
        send_esc_fn = getattr(interaction, "send_foreground_esc", None)
        if callable(send_esc_fn):
            try:
                return bool(send_esc_fn())
            except Exception:
                return False
        return False

    def send_key(self, key: str, *args: Any, **kwargs: Any) -> Any:
        """发送按键；国服实机 ESC 优先走瞬时前台 Seize(SendInput)，无头/mock 环境保持原 send_key 行为。"""
        if str(key).strip().upper() in ("ESC", "ESCAPE") and self.send_foreground_esc():
            return None
        return super().send_key(key, *args, **kwargs)

    def find_feature_in_roi(
        self,
        feature_name: str,
        box: Optional[NormalizedBox] = None,
        threshold: Optional[float] = None,
    ) -> Any:
        """在指定归一化 ROI 中检索 COCO 特征模板；缺失特征或无引擎占位执行器时安全降级为 None。"""
        executor = getattr(self, "executor", None)
        if (
            isinstance(executor, _StandaloneExecutorStub)
            and executor.feature_set is None
            and type(self).find_one is _OkBaseTask.find_one
        ):
            return None
        feature_set = getattr(executor, "feature_set", None)
        if (
            feature_set is not None
            and getattr(feature_set, "width", 0) > 0
            and callable(getattr(feature_set, "feature_exists", None))
        ):
            try:
                if not feature_set.feature_exists(feature_name):
                    return None
            except Exception:
                return None

        th = threshold if threshold is not None else float(self.config.get("模板匹配阈值", 0.82))
        kwargs: dict[str, Any] = {"threshold": th}
        if box is not None:
            kwargs["box"] = self.roi(box, name=feature_name)
        try:
            return self.find_one(feature_name, **kwargs)
        except ValueError as exc:
            if "not found in featureDict" in str(exc):
                return None
            raise

    def click_ocr(
        self,
        keywords: str | Sequence[str],
        box: NormalizedBox,
        wait_after: float = 1.0,
        name: str = "",
    ) -> bool:
        """在局部 ROI 内按文字匹配并点击首个命中项。"""
        patterns = [keywords] if isinstance(keywords, str) else list(keywords)
        hits = self.ocr_in_roi(box, match=patterns, name=name)
        if not hits:
            return False
        self.notify_pressed()
        self.click_box(hits[0])
        if wait_after > 0:
            self._wait_step(wait_after)
        return True

    def click_feature_or_ocr(
        self,
        feature_name: str,
        ocr_keywords: str | Sequence[str],
        box: NormalizedBox,
        wait_after: float = 1.0,
    ) -> bool:
        """仿 YES-BD2 混合点击：优先匹配 COCO 图标特征，未命中时自动降级为局部 ROI OCR。"""
        feature_hit = self.find_feature_in_roi(feature_name, box=box)
        if feature_hit is not None:
            self.notify_pressed()
            self.click_box(feature_hit)
            if wait_after > 0:
                self._wait_step(wait_after)
            return True
        return self.click_ocr(ocr_keywords, box=box, wait_after=wait_after, name=feature_name)

    def press_and_confirm(
        self,
        label: str,
        press: Callable[[], object],
        confirmed: Callable[[], object],
        *,
        still_before: Callable[[], object] | None = None,
        harmless: bool = True,
        timeout: float | None = None,
        retry_after: float | None = None,
        poll: float | None = None,
        clock: Callable[[], float] | None = None,
    ) -> PressOutcome:
        """闭环按压原语：``harmless=False`` 强制 ``retries=0`` 杜绝误扣消费/重抽。"""
        self._last_step_label = label
        before_thumb = None
        if still_before is None and harmless:
            before_thumb = small_screen(self.capture_frame())
            if before_thumb is not None:
                still_before = lambda: not screen_changed(  # noqa: E731
                    before_thumb, small_screen(self.capture_frame())
                )

        def _wrapped_press() -> object:
            self.notify_pressed()
            return press()

        outcome = _press_and_confirm(
            label,
            _wrapped_press,
            confirmed,
            sleep=self._timed_sleep,
            log=self._log_warn,
            still_before=still_before,
            timeout=CONFIRM_TIMEOUT_SECONDS if timeout is None else timeout,
            retry_after=RETRY_AFTER_SECONDS if retry_after is None else retry_after,
            retries=1 if harmless else 0,
            poll=POLL_SECONDS if poll is None else poll,
            clock=self._now if clock is None else clock,
        )
        if outcome.confirmed:
            self.notify_progress()
        else:
            self._why = f"{label}：未确认完成（{outcome.reason}）"
        return outcome

    def press_next(
        self,
        label: str,
        press: Callable[[], object],
        nexts: Sequence[Next],
        *,
        key: tuple[str, Callable[[], object]] | None = None,
        fixed: Callable[[], object] | None = None,
        harmless: bool = True,
        timeout: float | None = None,
        retry_after: float | None = None,
        poll: float | None = None,
        clock: Callable[[], float] | None = None,
    ) -> NextOutcome:
        """带帧看门狗与有序补救的页面状态转移原语。"""
        self._last_step_label = label

        def _wrapped_press() -> object:
            self.notify_pressed()
            return press()

        wrapped_key = None
        if key is not None:
            key_label, key_fn = key
            wrapped_key = (
                key_label,
                lambda: (self.notify_pressed(), key_fn())[1],
            )

        wrapped_fixed = None
        if fixed is not None:
            wrapped_fixed = lambda: (self.notify_pressed(), fixed())[1]  # noqa: E731

        outcome = _press_next(
            label,
            _wrapped_press,
            nexts,
            capture=lambda: self.watch_frame(self.capture_frame()),
            sleep=self._timed_sleep,
            log=self._log_warn,
            key=wrapped_key,
            fixed=wrapped_fixed,
            harmless=harmless,
            timeout=CONFIRM_TIMEOUT_SECONDS if timeout is None else timeout,
            retry_after=RETRY_AFTER_SECONDS if retry_after is None else retry_after,
            poll=POLL_SECONDS if poll is None else poll,
            clock=self._now if clock is None else clock,
        )
        if outcome.reached:
            self.notify_progress()
        else:
            self._why = f"{label}：没看到目标画面（最后看到：{outcome.screen}）"
        return outcome

    def _peek_common_popup(self) -> bool:
        if self._find_any_popup_close_x() is not None:
            return True
        if self.has_ocr(NikkeROI.POPUP_TOP_RIGHT_CLOSE, ["关闭"], name="popup_close_peek"):
            return True
        return self.has_ocr(
            NikkeROI.POPUP_BOTTOM_DISMISS,
            ["点击画面继续", "点击继续", "确认", "确定", "重新连接"],
            name="popup_dismiss_peek",
        )

    def enter_page(
        self,
        page_name: str,
        entry_action: Callable[[], object],
        target_check: Callable[[Any], object],
        *,
        label: str = "",
        before_check: Callable[[Any], object] | None = None,
        key: tuple[str, Callable[[], object]] | None = None,
        fixed: Callable[[], object] | None = None,
        harmless: bool = True,
        timeout: float | None = None,
        handle_popups: bool = False,
    ) -> NextOutcome:
        """进入指定游戏页面的统一闭环封装（目标 Next 固定置首）。"""
        step_label = label or f"进入{page_name}"
        self._last_step_label = step_label

        self.notify_pressed()
        first_res = entry_action()
        if first_res is False:
            self._why = f"{step_label}：未找到入口"
            return NextOutcome(False, "未找到入口")

        nexts: list[Next] = [
            Next(page_name, seen=target_check, goal=True),
            Next("加载画面", seen=lambda fr: self.is_loading_screen(fr), loading=True),
        ]
        if handle_popups:
            nexts.append(
                Next(
                    "弹窗遮挡",
                    seen=lambda _fr: self._peek_common_popup(),
                    then=lambda _fr: self.handle_common_popups(),
                )
            )
        if before_check is not None:
            nexts.append(Next("原界面", seen=before_check, before=True))

        reached_fast = target_check(self.watch_frame(self.capture_frame()))
        if reached_fast:
            self.notify_progress()
            self.nikke_scene.mark(page_name)
            return NextOutcome(True, page_name)

        from collections import Counter
        from yes_nk.utils.press_next import _look

        handled_c: Counter[str] = Counter()
        t_out = CONFIRM_TIMEOUT_SECONDS if timeout is None else timeout
        r_after = RETRY_AFTER_SECONDS
        capture_fn = lambda: self.watch_frame(self.capture_frame())  # noqa: E731
        reached, last = _look(
            step_label,
            nexts,
            capture_fn,
            t_out,
            self._timed_sleep,
            self._log_warn,
            POLL_SECONDS,
            self._now,
            handled_c,
        )
        if reached:
            self.notify_progress()
            self.nikke_scene.mark(page_name)
            return NextOutcome(True, last)

        remedies: list[tuple[str, Callable[[], object]]] = []
        if harmless:
            remedies.append(("补按", entry_action))
            if key is not None:
                remedies.append((f"快捷键 {key[0]}", key[1]))
            if fixed is not None:
                remedies.append(("固定位置", fixed))

        before_names = {item.name for item in nexts if item.before}
        for remedy, act in remedies:
            if last not in before_names:
                break
            if remedy == "补按":
                self._timed_sleep(r_after)
                reached, last = _look(
                    step_label,
                    nexts,
                    capture_fn,
                    t_out,
                    self._timed_sleep,
                    self._log_warn,
                    POLL_SECONDS,
                    self._now,
                    handled_c,
                )
                if reached:
                    self.notify_progress()
                    self.nikke_scene.mark(page_name)
                    return NextOutcome(True, last)
                if last not in before_names:
                    break
            self._log_warn(f"{step_label}：按了没看到{page_name}（还是{last}），改用{remedy}。")
            self.notify_pressed()
            act()
            reached, last = _look(
                step_label,
                nexts,
                capture_fn,
                t_out,
                self._timed_sleep,
                self._log_warn,
                POLL_SECONDS,
                self._now,
                handled_c,
            )
            if reached:
                self.notify_progress()
                self.nikke_scene.mark(page_name)
                return NextOutcome(True, last, remedy)

        self._why = f"{step_label}：没看到{page_name}（最后看到：{last}）"
        return NextOutcome(False, last)

    def confirm_click_ocr(
        self,
        label: str,
        keywords: str | Sequence[str],
        box: NormalizedBox,
        *,
        confirmed: Callable[[], object] | None = None,
        harmless: bool = True,
        wait_after: float = 0.25,
        name: str = "",
    ) -> bool:
        """OCR 点击并做闭环确认（避免无确认反馈的盲点）。"""
        patterns = [keywords] if isinstance(keywords, str) else list(keywords)
        hits = self.ocr_in_roi(box, match=patterns, name=name)
        if not hits:
            return False

        before = small_screen(self.capture_frame()) if confirmed is None else None

        def _do_click() -> None:
            self.click_box(hits[0])
            if wait_after > 0:
                self._wait_step(wait_after)

        if confirmed is not None:
            return bool(
                self.press_and_confirm(
                    label,
                    _do_click,
                    confirmed,
                    harmless=harmless,
                )
            )

        self.notify_pressed()
        _do_click()
        if before is None:
            self.notify_progress()
            return True

        from yes_nk.utils.press_confirm import wait_for

        changed = wait_for(
            lambda: screen_changed(before, small_screen(self.capture_frame())),
            1.5,
            sleep=self._timed_sleep,
            poll=POLL_SECONDS,
            clock=self._now,
        )
        if changed:
            self.notify_progress()
        return True

    def confirm_click_feature_or_ocr(
        self,
        label: str,
        feature_name: str,
        ocr_keywords: str | Sequence[str],
        box: NormalizedBox,
        *,
        confirmed: Callable[[], object] | None = None,
        harmless: bool = True,
        wait_after: float = 0.25,
    ) -> bool:
        """模板/OCR 混合点击的闭环确认版本。"""
        feature_hit = self.find_feature_in_roi(feature_name, box=box)
        if feature_hit is None:
            return self.confirm_click_ocr(
                label,
                ocr_keywords,
                box,
                confirmed=confirmed,
                harmless=harmless,
                wait_after=wait_after,
                name=feature_name,
            )

        def _do_click() -> None:
            self.click_box(feature_hit)
            if wait_after > 0:
                self._wait_step(wait_after)

        if confirmed is not None:
            return bool(
                self.press_and_confirm(
                    label,
                    _do_click,
                    confirmed,
                    harmless=harmless,
                )
            )

        self.notify_pressed()
        _do_click()
        self.notify_progress()
        return True

    def _peek_latest_frame(self) -> Any:
        executor = getattr(self, "executor", None)
        nullable_fn = getattr(executor, "nullable_frame", None)
        if callable(nullable_fn):
            try:
                frame = nullable_fn()
                if frame is not None:
                    return frame
            except Exception:
                pass
        return getattr(self, "frame", None)

    @staticmethod
    def _is_lobby_nav_unobscured(frame: Any) -> bool:
        """弹窗或结算遮罩覆盖大厅时，底部导航条被暗化，最高亮度明显低于纯大厅界面。"""
        shape = getattr(frame, "shape", None)
        if shape is None or len(shape) < 2:
            return True
        h, w = int(shape[0]), int(shape[1])
        if h < 100 or w < 100:
            return True
        band = frame[int(h * 0.935) : int(h * 0.995), int(w * 0.36) : int(w * 0.64)]
        if getattr(band, "size", 0) <= 0:
            return True
        return int(band.max()) >= 150

    def _find_dark_header_close_x(self, frame: Any = None, threshold: float = 0.80) -> Any:
        """白底灰字模态弹窗（如派遣公告栏）的深色 X 关闭按钮反色匹配。"""
        target_frame = frame if frame is not None else self._peek_latest_frame()
        if target_frame is None:
            return None
        feature_set = getattr(getattr(self, "executor", None), "feature_set", None)
        if feature_set is None:
            return None
        try:
            import cv2

            if callable(getattr(feature_set, "check_size", None)):
                feature_set.check_size(target_frame)
            if callable(getattr(feature_set, "ensure_feature", None)):
                feature_set.ensure_feature("popup_close_x")
            feat = getattr(feature_set, "feature_dict", {}).get("popup_close_x")
            if feat is None or getattr(feat, "mat", None) is None:
                return None
            h, w = target_frame.shape[:2]
            rx1, ry1, rx2, ry2 = NikkeROI.POPUP_TOP_RIGHT_CLOSE
            px1, py1, px2, py2 = int(w * rx1), int(h * ry1), int(w * rx2), int(h * ry2)
            roi = target_frame[py1:py2, px1:px2]
            tmpl = feat.mat
            if roi.shape[0] < tmpl.shape[0] or roi.shape[1] < tmpl.shape[1]:
                return None
            inv_roi = 255 - (cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi)
            g_tmpl = cv2.cvtColor(tmpl, cv2.COLOR_BGR2GRAY) if tmpl.ndim == 3 else tmpl
            res = cv2.matchTemplate(inv_roi, g_tmpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if float(max_val) < threshold:
                return None
            return _make_box(
                px1 + int(max_loc[0]),
                py1 + int(max_loc[1]),
                int(tmpl.shape[1]),
                int(tmpl.shape[0]),
                float(max_val),
                "popup_close_x",
            )
        except Exception:
            return None

    def _find_any_popup_close_x(self, frame: Any = None) -> Any:
        hit = self.find_feature_in_roi("popup_close_x", box=NikkeROI.POPUP_TOP_RIGHT_CLOSE)
        if hit is not None:
            return hit
        return self._find_dark_header_close_x(frame=frame)

    def _dismiss_center_notice_popup(self) -> bool:
        """处理前景居中的安全通知弹窗（如好友收发完成通知），消费/破坏类弹窗一律跳过。"""
        center_hits = self.ocr_in_roi(NikkeROI.POPUP_CENTER_DIALOG, name="popup_center_safety")
        joined = " ".join(str(getattr(item, "name", "") or "") for item in center_hits)
        if any(tok in joined for tok in _SAFE_CENTER_DIALOG_FORBIDDEN):
            return False
        if self.click_ocr(
            ["确认", "确定", "重新连接", "重试", "知道了"],
            NikkeROI.POPUP_CENTER_DIALOG,
            wait_after=0.5,
            name="popup_center_confirm",
        ):
            self.nikke_scene.record_popup_dismissed()
            return True
        return False

    def _dismiss_reward_overlay(self, frame: Any = None) -> bool:
        """关闭无“点击继续”字样的纯“—— 奖励 ——”模糊遮罩界面。"""
        if not self.has_ocr(NikkeROI.POPUP_REWARD_HEADER, ["奖励"], name="popup_reward_header"):
            return False
        # 若底部仍可见高亮操作按钮（如通行证/任务页本身），绝不误触发空白点
        if self.has_ocr(
            NikkeROI.BOTTOM_ACTION_BAR,
            ["全部领取", "全部派遣", "赠送", "购买", "刷新", "开始"],
            name="popup_reward_guard",
        ):
            return False
        check_frame = frame if frame is not None else self._peek_latest_frame()
        if check_frame is not None and self._is_lobby_nav_unobscured(check_frame):
            return False
        self.notify_pressed()
        self.click_relative(0.50, 0.88)
        self._wait_step(0.6)
        self.nikke_scene.record_popup_dismissed()
        return True

    def in_lobby(self, frame: Any = None) -> bool:
        """通过底部固定菜单栏多关键词锚点及遮罩状态判断是否处于干净的游戏大厅。"""
        check_frame = frame if frame is not None else self._peek_latest_frame()
        if check_frame is not None and not self._is_lobby_nav_unobscured(check_frame):
            return False
        if self._find_any_popup_close_x(check_frame) is not None:
            return False
        hits = self.ocr_in_roi(
            NikkeROI.LOBBY_BOTTOM_NAV,
            match=list(NikkeScene.LOBBY_ANCHOR_KEYWORDS),
            name="lobby_nav",
        )
        if len(hits) >= 2:
            self.nikke_scene.mark("lobby")
            return True
        if self.find_feature_in_roi("lobby_ark_icon", box=NikkeROI.LOBBY_RIGHT_SHORTCUTS):
            self.nikke_scene.mark("lobby")
            return True
        return False

    def _dismiss_feibi_flash_sale(self) -> bool:
        """处理 MaaNikke feibifalshsale（菲比快闪礼包弹窗）：点击关闭/关闭画面 -> 确认。"""
        hits = self.ocr_in_roi(
            NikkeROI.FEIBI_FLASH_SALE_AREA,
            match=["同时出现的礼包", "选择一个购买", "SALE"],
            name="feibi_flash_sale",
        )
        if not hits:
            return False
        hit_texts = " ".join(str(getattr(item, "name", "") or "") for item in hits)
        is_feibi = ("同时出现的礼包" in hit_texts) or ("选择一个购买" in hit_texts)
        if not is_feibi:
            if not self.has_ocr(
                NikkeROI.FEIBI_FLASH_SALE_AREA,
                ["点击关闭", "关闭画面"],
                name="feibi_flash_sale_close_peek",
            ):
                return False
        closed = self.click_ocr(
            ["点击关闭", "关闭画面", "关闭"],
            NikkeROI.FEIBI_FLASH_SALE_AREA,
            wait_after=0.5,
            name="feibi_close_btn",
        )
        if closed:
            self.click_ocr(
                ["确认"],
                NikkeROI.POPUP_CENTER_DIALOG,
                wait_after=0.5,
                name="feibi_confirm_close",
            )
            self.nikke_scene.record_popup_dismissed()
            return True
        if is_feibi and self.click_ocr(
            ["确认"],
            NikkeROI.POPUP_CENTER_DIALOG,
            wait_after=0.5,
            name="feibi_confirm_close",
        ):
            self.nikke_scene.record_popup_dismissed()
            return True
        return False

    def _dismiss_pass_recommend_popup(self) -> bool:
        """处理购买PASS推荐/全新角色弹窗（close_passrewards / loginevent_newchare）。"""
        if self.has_ocr(
            NikkeROI.PASS_RECOMMEND_POPUP,
            ["购买PASS", "全新角色"],
            name="pass_recommend_popup",
        ):
            close_x = self._find_any_popup_close_x()
            self.notify_pressed()
            if close_x is not None:
                self.click_box(close_x)
            else:
                self.click_relative(1145.0 / 1280.0, 566.0 / 720.0)
            self._wait_step(0.5)
            self.nikke_scene.record_popup_dismissed()
            return True
        if self.has_ocr(
            NikkeROI.LOGIN_NEW_CHAR_POPUP,
            ["全新角色"],
            name="new_char_promo_popup",
        ):
            close_x = self._find_any_popup_close_x()
            self.notify_pressed()
            if close_x is not None:
                self.click_box(close_x)
            else:
                self.click_relative(1097.0 / 1280.0, 490.5 / 720.0)
            self._wait_step(0.5)
            self.nikke_scene.record_popup_dismissed()
            return True
        return False

    def _dismiss_no_claimable_popup(self) -> bool:
        """处理“没有可领取的奖励”/“没有可领取”提示弹窗（clickclaim_do_none）。"""
        if not self.has_ocr(
            NikkeROI.POPUP_NO_CLAIMABLE_REWARD,
            ["没有可领取的奖励", "没有可领取", "没有可领"],
            name="popup_no_claimable",
        ):
            return False
        if self.click_ocr(
            ["确认", "确定", "关闭"],
            NikkeROI.POPUP_CENTER_DIALOG,
            wait_after=0.5,
            name="popup_no_claimable_ok",
        ):
            self.nikke_scene.record_popup_dismissed()
            return True
        close_x = self._find_any_popup_close_x()
        self.notify_pressed()
        if close_x is not None:
            self.click_box(close_x)
        else:
            self.click_relative(1134.0 / 1280.0, 566.5 / 720.0)
        self._wait_step(0.5)
        self.nikke_scene.record_popup_dismissed()
        return True

    def _dismiss_raid_and_recruit_results(self) -> bool:
        """处理单人突击最终排名与招募结算误停页（soloraid_commonend / recruitpage）。"""
        if self.has_ocr(
            NikkeROI.SOLO_RAID_RESULT,
            ["单人突击最终排名", "最终排名", "RAID RESULT"],
            name="solo_raid_result_check",
        ):
            self.notify_pressed()
            self.click_relative(1093.0 / 1280.0, 353.0 / 720.0)
            self._wait_step(0.5)
            self.nikke_scene.record_popup_dismissed()
            return True
        if self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["RECRUITMENT", "RESULT"],
            name="recruit_result_check",
        ):
            if self.click_ocr(
                ["确认", "取消", "返回"],
                NikkeROI.RECRUIT_RESULT_ACTIONS,
                wait_after=0.5,
                name="recruit_result_dismiss",
            ):
                self.nikke_scene.record_popup_dismissed()
                return True
        return False

    def handle_common_popups(self) -> bool:
        """清理国服高频登录公告、每日签到、通知确认、奖励结算、PASS推荐与菲比快闪礼包弹窗。"""
        if self.click_feature_or_ocr(
            "popup_dont_show_today",
            ["今日不再显示", "今天不再显示"],
            NikkeROI.POPUP_CENTER_DIALOG,
            wait_after=0.3,
        ):
            self.log_info("已勾选弹窗“今日不再显示”")

        if self._dismiss_feibi_flash_sale():
            return True

        if self._dismiss_pass_recommend_popup():
            return True

        if self._dismiss_no_claimable_popup():
            return True

        if self._dismiss_raid_and_recruit_results():
            return True

        if self._dismiss_center_notice_popup():
            return True

        close_x = self._find_any_popup_close_x()
        if close_x is not None:
            self.notify_pressed()
            self.click_box(close_x)
            self._wait_step(0.5)
            self.nikke_scene.record_popup_dismissed()
            return True

        if self.click_ocr(
            ["关闭", "点击关闭画面"],
            NikkeROI.POPUP_TOP_RIGHT_CLOSE,
            wait_after=0.5,
            name="popup_close_x",
        ):
            self.nikke_scene.record_popup_dismissed()
            return True

        if self.click_ocr(
            ["点击画面继续", "点击继续", "确认", "确定", "重新连接", "点击空白处", "点击任意处"],
            NikkeROI.POPUP_BOTTOM_DISMISS,
            wait_after=0.5,
            name="popup_dismiss",
        ):
            self.nikke_scene.record_popup_dismissed()
            return True

        if self._dismiss_reward_overlay():
            return True

        return False

    def dismiss_popups_until_clear(self, max_rounds: int = 2) -> int:
        """有界循环清理连续弹窗；实帧画面无变化时提前结束避免死循环。"""
        closed = 0
        for _ in range(max(1, int(max_rounds))):
            before = small_screen(self.capture_frame())
            if not self.handle_common_popups():
                break
            closed += 1
            after = small_screen(self.capture_frame())
            if before is not None and after is not None and not screen_changed(before, after):
                break
        return closed

    def wait_battle_result(
        self,
        label: str,
        *,
        max_battle_seconds: float = 180.0,
        check_defeat: bool = False,
        result_keywords: Sequence[str] = (
            "点击画面继续",
            "点击继续",
            "下一关",
            "再次挑战",
            "确认",
            "返回",
        ),
        defeat_keywords: Sequence[str] = ("战斗失败", "失败", "DEFEAT", "FAILED"),
    ) -> tuple[bool, bool]:
        """闭环等待战斗结束并点击结算按钮，返回 (是否见到结算, 是否战败)。"""
        self._last_step_label = label
        waiter = ProgressWait(
            self._now(),
            stuck=STUCK_SECONDS,
            cap=max(STUCK_SECONDS, float(max_battle_seconds)),
            popups=False,
        )
        while True:
            frame = self.watch_frame(self.capture_frame())
            defeat_hits = (
                self.ocr_in_roi(
                    NikkeROI.BATTLE_RESULT_AREA,
                    match=list(defeat_keywords),
                    name="battle_defeat_check",
                )
                if check_defeat
                else []
            )
            result_hits = self.ocr_in_roi(
                NikkeROI.BATTLE_RESULT_AREA,
                match=list(result_keywords),
                name="battle_result_check",
            )
            if result_hits:
                self.notify_pressed()
                self.click_box(result_hits[0])
                self._timed_sleep(0.5)
                self.notify_progress()
                return True, bool(defeat_hits)
            if defeat_hits:
                self.notify_progress()
                return True, True

            loading = self.is_loading_screen(frame)
            if waiter.over(frame, self._now(), loading=loading):
                self._why = f"{label}：等待战斗结算超时"
                return False, bool(defeat_hits)
            self._timed_sleep(0.5)

    def ensure_in_lobby(self) -> bool:
        """确保游戏稳定停留在国服主大厅界面，等待加载、清理弹窗并逐级返回。"""
        self._last_step_label = "返回游戏大厅"
        max_attempts = int(self.config.get("返回大厅最大重试次数", 8))
        loading_deadline = self._now() + LOADING_MAX_SECONDS

        for attempt in range(max_attempts):
            if self.in_lobby():
                self.notify_progress()
                return True

            frame = self.watch_frame(self.capture_frame())
            if frame is not None and self.is_loading_screen(frame):
                if self._now() < loading_deadline:
                    self._timed_sleep(0.8)
                    if self.in_lobby():
                        self.notify_progress()
                        return True

            if self.handle_common_popups():
                continue

            before = small_screen(frame)
            clicked = self.click_feature_or_ocr(
                "nav_home_btn",
                ["大厅", "主界面"],
                NikkeROI.TOP_LEFT_BACK,
                wait_after=0.6,
            )
            if not clicked:
                clicked = self.click_feature_or_ocr(
                    "nav_back_btn",
                    ["返回", "关闭"],
                    NikkeROI.TOP_LEFT_BACK,
                    wait_after=0.6,
                )
            if not clicked:
                clicked = self.click_ocr(
                    ["返回", "关闭"],
                    NikkeROI.BACK_HOME_BOTTOM_LEFT,
                    wait_after=0.6,
                    name="back_bottom_left",
                )
            if not clicked:
                clicked = self.click_ocr(
                    ["大厅"],
                    NikkeROI.LOBBY_HOME_NAV_OCR,
                    wait_after=0.6,
                    name="lobby_home_nav",
                )
            if clicked:
                if before is not None:
                    after = small_screen(self.capture_frame())
                    if after is not None and not screen_changed(before, after):
                        self.send_key("ESC")
                        self.notify_pressed()
                        self._timed_sleep(0.4)
                continue

            self.log_info(f"第 {attempt + 1}/{max_attempts} 次尝试回到大厅...")
            self.send_key("ESC")
            if self.in_lobby():
                self.notify_progress()
                return True
            self.click_relative(0.50, 0.90)
            self.notify_pressed()
            self._wait_step(0.6)

        if self.in_lobby():
            self.notify_progress()
            return True
        self._why = "未能返回游戏大厅"
        return False

    def back_to_lobby(self) -> bool:
        """语义别名：子任务结束后统一归位至大厅。"""
        return self.ensure_in_lobby()

    def verify_window_1080p_compatibility(
        self, client_width: int, client_height: int, dpi_scale_percent: int = 100
    ) -> bool:
        """在任务启动前记录 1080P/16:9 客户区校验结论。"""
        report = evaluate_client_geometry(client_width, client_height, dpi_scale_percent)
        if report.is_valid:
            self.log_info(f"窗口校验通过: {report.recommendation}")
            return True
        self.log_error(f"窗口校验异常: {report.recommendation}")
        return False

    def run_steps_with_recovery(self, steps: Iterable[tuple[str, Any]]) -> bool:
        """顺序执行子步骤并在卡死或异常时发送 ESC 并安全归位大厅。"""
        try:
            for step_name, fn in steps:
                self._last_step_label = step_name
                self.log_info(f"[{self.name}] 执行步骤: {step_name}")
                fn()
            return True
        except (TaskDisabledException, FinishedException):
            raise
        except FrozenScreen as exc:
            why = str(exc) or self._why or "画面卡死"
            self._why = why
            self.log_error(f"[{self.name}] {why}")
            try:
                self.send_key("ESC")
            except Exception:
                pass
            self.back_to_lobby()
            return False
        except Exception as exc:
            self._why = str(exc) or type(exc).__name__
            self.log_error(f"[{self.name}] 执行失败: {exc}", exception=exc)
            self.back_to_lobby()
            return False


class BaseNikkeTriggerTask(_OkTriggerTask):
    """后台触发守护任务基类（用于断线重连与突发弹窗拦截）。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        _used_stub = False
        if _HAS_OK_TASK and not args and "executor" not in kwargs and "app" not in kwargs:
            args = (_StandaloneExecutorStub(), None)
            _used_stub = True
        super().__init__(*args, **kwargs)
        if getattr(self, "config", None) is None:
            self.config = {}
        if _used_stub:
            if hasattr(self, "enable"):
                self.enable()
            else:
                self._enabled = True
        if getattr(self, "config", None) is None:
            self.config = {}
        self.nikke_scene: NikkeScene = NikkeScene()
        self.default_config.update({"OCR 匹配阈值": 0.78})
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)
