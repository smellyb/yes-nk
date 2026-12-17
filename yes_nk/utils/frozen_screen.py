"""死机/卡死看门狗（对齐 YES-BD2 src/utils/frozen_screen.py）。

追踪连续多帧画面变化与点击效果：
- 静止超 FROZEN_SCREEN_SECONDS (10s) 且非黑屏/加载字样/刚切屏加载，抛出 FrozenScreen；
- 多次点击后画面仍停滞超 PRESSED_STILL_SECONDS (30s)，抛出 FrozenScreen；
- 加载黑屏、Loading 百分比/文字画面分别给予最长 45s 宽限。
"""

from __future__ import annotations

from dataclasses import dataclass
import re
import time
from typing import Any, Iterable

import numpy as np

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]

from yes_nk.utils.wait_limits import (
    CHANGED_LOAD_SECONDS,
    LOADING_MAX_SECONDS,
    STUCK_SECONDS,
    is_loading_dark,
    is_loading_splash,
    scene_moved,
)

FROZEN_SCREEN_SECONDS = STUCK_SECONDS
FROZEN_GAP_SECONDS = 5.0
THUMB_SIZE = (192, 108)
THUMB_FAST_MIN_WIDTH = 640
THUMB_FAST_MIN_HEIGHT = 360
PIXEL_DIFF = 6
CHANGED_PIXELS = 4
INEFFECTIVE_PRESSES = 3
LOADING_WORDS_SECONDS = LOADING_MAX_SECONDS
PRESSED_STILL_SECONDS = 3 * FROZEN_SCREEN_SECONDS
PRESSED_STILL_MIN_PRESSES = 3
LOADING_WORDS = (
    "nowloading",
    "loading",
    "加载",
    "载入",
    "读取中",
    "连接中",
    "连线中",
    "通信中",
    "请稍候",
    "系统处理中",
    "下载中",
)
LOADING_PERCENT_CORNER = 0.75
_PERCENT = re.compile(r"^(\d{1,3})\s*[%％]$")
LOADING_RING_ROI = (1770 / 1920, 930 / 1080, 1910 / 1920, 1070 / 1080)


def loading_words(text: object) -> str:
    """命中加载提示词时返回对应关键词，否则返回空串。"""
    flat = "".join(str(text or "").split()).lower()
    return next((word for word in LOADING_WORDS if word in flat), "")


def loading_percent(boxes: Iterable[Any] | None, width: int, height: int) -> str:
    """检测右下角加载圈内的百分比进度（如 '94%'），屏蔽前哨站 '000%' 等补零数值。"""
    for box in boxes or ():
        match = _PERCENT.match("".join(str(getattr(box, "name", "") or "").split()))
        if not match:
            continue
        raw = match.group(1)
        if (len(raw) >= 2 and raw.startswith("0")) or int(raw) > 100:
            continue
        try:
            cx = float(box.x) + float(box.width) / 2
            cy = float(box.y) + float(box.height) / 2
        except (AttributeError, TypeError, ValueError):
            continue
        if cx >= width * LOADING_PERCENT_CORNER and cy >= height * LOADING_PERCENT_CORNER:
            return f"{int(raw)}%"
    return ""


def ring_crop(frame: Any) -> Any:
    """裁剪右下角加载圆环区域（LOADING_RING_ROI）。"""
    height, width = frame.shape[:2]
    x0, y0, x1, y1 = LOADING_RING_ROI
    return frame[int(y0 * height) : int(y1 * height), int(x0 * width) : int(x1 * width)]


def ring_percent(boxes: Iterable[Any] | None) -> str:
    """从局部加载圆环 OCR 结果中读取百分比，屏蔽 '000%'/'00%'/'031%' 等前哨站防御倍率。"""
    for box in boxes or ():
        match = _PERCENT.match("".join(str(getattr(box, "name", "") or "").split()))
        if not match:
            continue
        raw = match.group(1)
        if (len(raw) >= 2 and raw.startswith("0")) or int(raw) > 100:
            continue
        return f"{int(raw)}%"
    return ""


def loading_sign(boxes: Iterable[Any] | None, width: int, height: int) -> str:
    """综合判断整帧 OCR 结果是否处于加载中。"""
    return loading_percent(boxes, width, height) or loading_words(
        " ".join(str(getattr(box, "name", "")) for box in boxes or ())
    )


class FrozenScreen(Exception):
    """画面长时间无响应或无效点击死循环触发的异常。"""


def monotonic() -> float:
    """优先复用 mouse_guard.clock（扣除等玩家停手的时间），不可用时回退 time.monotonic。"""
    try:
        from yes_nk.utils import mouse_guard

        clock_fn = getattr(mouse_guard, "clock", None)
        if callable(clock_fn):
            return float(clock_fn())
    except Exception:
        pass
    return time.monotonic()


class ItemTooLong(FrozenScreen):
    """单项任务运行超出时间上限（ItemClock）。"""


ITEM_ACTIVE_GAP_SECONDS = 30.0
ITEM_REFIRE_SECONDS = 60.0


class ItemClock:
    """追踪单项任务的累计活跃运行时间，防止画面持续变化却死循环。"""

    def __init__(self, limit: float, label: str = "") -> None:
        self.limit = float(limit)
        self.label = label
        self.active = 0.0
        self.seen: float | None = None
        self.fired_at: float | None = None
        self.off = False

    @property
    def fired(self) -> bool:
        return self.fired_at is not None

    def why(self) -> str:
        return f"这一项跑了 {self.limit / 60:.0f} 分钟还没做完（一直在重复，没有往下走）"

    def look(self, now: float | None = None) -> None:
        if self.off or self.limit <= 0:
            return
        now = monotonic() if now is None else now
        if self.seen is not None and 0 <= now - self.seen <= ITEM_ACTIVE_GAP_SECONDS:
            self.active += now - self.seen
        self.seen = now
        if self.active < self.limit:
            return
        if self.fired_at is not None and self.active - self.fired_at < ITEM_REFIRE_SECONDS:
            return
        self.fired_at = self.active
        raise ItemTooLong(self.why())


def thumbnail(frame: Any) -> np.ndarray | None:
    if frame is None or getattr(frame, "size", 0) == 0 or getattr(frame, "ndim", 0) not in (2, 3):
        return None
    if cv2 is not None:
        if frame.ndim == 2:
            return cv2.resize(frame, THUMB_SIZE, interpolation=cv2.INTER_AREA)
        height, width = frame.shape[:2]
        if height <= 0 or width <= 0:
            return None
        if width >= THUMB_FAST_MIN_WIDTH and height >= THUMB_FAST_MIN_HEIGHT:
            target_w, target_h = THUMB_SIZE
            # 大图快路径：先按整数步长抽样成 ~2×目标尺寸的小图（1920×1080 → 步长 5 → 216×384），
            # 只对这一小块做 ascontiguousarray/cvtColor/INTER_AREA，避免对整帧 strided 或 4 通道
            # 视图做 1920×1080×3 的整帧拷贝（实测 12.64 ms → ~0.6 ms）。
            step = max(1, min(height // (target_h * 2), width // (target_w * 2)))
            if step > 1:
                small = np.ascontiguousarray(frame[::step, ::step, :3])
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                return cv2.resize(gray, THUMB_SIZE, interpolation=cv2.INTER_AREA)
            if frame.flags["C_CONTIGUOUS"]:
                code = cv2.COLOR_BGRA2GRAY if frame.shape[2] == 4 else cv2.COLOR_BGR2GRAY
                gray = cv2.cvtColor(frame, code)
                return cv2.resize(gray, THUMB_SIZE, interpolation=cv2.INTER_AREA)
        # 小图（< 640×360）与步长为 1 的 strided 输入：保持原实现，逐像素完全一致。
        image = cv2.cvtColor(np.ascontiguousarray(frame[..., :3]), cv2.COLOR_BGR2GRAY)
        return cv2.resize(image, THUMB_SIZE, interpolation=cv2.INTER_AREA)

    # 无 cv2 时纯 NumPy 灰度和缩放兜底（目标形状 THUMB_SIZE = (W, H) -> (108, 192)）
    gray = frame if frame.ndim == 2 else frame[..., :3].mean(axis=2)
    h, w = gray.shape[:2]
    target_w, target_h = THUMB_SIZE
    y_idx = np.linspace(0, max(0, h - 1), target_h).astype(int)
    x_idx = np.linspace(0, max(0, w - 1), target_w).astype(int)
    return np.clip(gray[np.ix_(y_idx, x_idx)], 0, 255).astype(np.uint8)


def changed(a: np.ndarray, b: np.ndarray) -> bool:
    if a.shape != b.shape:
        return True
    if cv2 is not None:
        diff = cv2.absdiff(a, b)
    else:
        diff = np.abs(a.astype(np.int16) - b.astype(np.int16))
    return int(np.count_nonzero(diff > PIXEL_DIFF)) >= CHANGED_PIXELS


@dataclass
class FrozenWatch:
    """单次任务运行期间的画面卡死监控状态机。"""

    seconds: float = FROZEN_SCREEN_SECONDS
    picture: np.ndarray | None = None
    since: float = 0.0
    seen: float = 0.0
    paused: int = 0
    fired: bool = False
    last: np.ndarray | None = None
    at_last_press: np.ndarray | None = None
    last_point: tuple | None = None
    ineffective: int = 0
    loading_hold: bool = False
    loading_word: str = ""
    still_picture: np.ndarray | None = None
    still_from: float = 0.0
    presses_while_still: int = 0

    def hold_for_loading(self, word: str = "") -> None:
        """确认当前画面正在加载：撤回触发标记并延后上限至 LOADING_WORDS_SECONDS。"""
        self.fired = False
        self.loading_hold = True
        self.loading_word = word

    def pressed(self, point: tuple | None = None) -> None:
        """通知发生了一次点击/按键：重置静止窗口并累计同屏无效点击次数。"""
        self.picture = None
        if (
            point is not None
            and point == self.last_point
            and self.last is not None
            and self.at_last_press is not None
            and not changed(self.last, self.at_last_press)
        ):
            self.ineffective += 1
        else:
            self.ineffective = 0
        self.at_last_press = self.last
        self.last_point = point
        if self.still_picture is not None:
            self.presses_while_still += 1

    def progress(self) -> None:
        """通知业务层已识别出预期结果，重置所有卡死计时。"""
        self.picture = None
        self.still_picture = None

    def look(self, frame: Any, now: float | None = None) -> None:
        """采样一帧；超出对应场景耐心阈值时抛出 FrozenScreen。"""
        if self.paused:
            return
        if self.fired:
            raise FrozenScreen()
        now = monotonic() if now is None else now
        picture = thumbnail(frame)
        if picture is None:
            return
        self.last = picture
        if (
            self.picture is None
            or now - self.seen > FROZEN_GAP_SECONDS
            or changed(picture, self.picture)
        ):
            self.picture, self.since = picture, now
            self.loading_hold = False
        if (
            self.still_picture is None
            or now - self.seen > FROZEN_GAP_SECONDS
            or changed(picture, self.still_picture)
        ):
            self.still_picture, self.still_from, self.presses_while_still = picture, now, 0
        self.seen = now

        loading = is_loading_dark(picture[..., None]) or is_loading_splash(frame)
        changed_by_press = not loading and scene_moved(self.at_last_press, picture)
        if loading:
            limit = max(self.seconds, LOADING_MAX_SECONDS)
        elif self.loading_hold:
            limit = max(self.seconds, LOADING_WORDS_SECONDS)
        elif changed_by_press:
            limit = max(self.seconds, CHANGED_LOAD_SECONDS)
        else:
            limit = self.seconds

        if (
            not loading
            and not self.loading_hold
            and self.presses_while_still >= PRESSED_STILL_MIN_PRESSES
            and now - self.still_from >= PRESSED_STILL_SECONDS
        ):
            self.fired = True
            raise FrozenScreen(
                f"点了 {self.presses_while_still} 次，画面 {now - self.still_from:.0f} 秒都没有变化"
                "（点了没反应，或认不出这个画面）"
            )
        if now - self.since >= limit:
            self.fired = True
            if self.loading_hold:
                raise FrozenScreen(
                    f"画面停在「{self.loading_word or '加载'}」{limit:.0f} 秒没有结束"
                    "（可能网络或电脑比较慢）"
                )
            if loading:
                raise FrozenScreen(
                    f"黑色加载画面 {limit:.0f} 秒没有结束（可能网络或电脑比较慢）"
                )
            if changed_by_press:
                raise FrozenScreen(
                    f"点了之后画面换了，但停了 {limit:.0f} 秒没有往下走"
                    "（可能网络或电脑比较慢，或认不出这个画面）"
                )
            raise FrozenScreen()
