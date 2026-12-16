"""有限等待与卡顿超时控制（对齐 YES-BD2 src/utils/wait_limits.py）。

核心规则：
- 任何页面/弹窗/识别等待在画面静止且非加载时最多等待 STUCK_SECONDS (10s)；
- 黑屏加载 / 明确加载提示 / 按下后换屏但静止等待分别放宽至 LOADING_MAX_SECONDS (45s)
  与 CHANGED_LOAD_SECONDS (20s)；
- 等待期间每隔 POPUP_LOOK_SECONDS 自动尝试清理遮挡弹窗。
"""

from __future__ import annotations

from typing import Any, Callable

STUCK_SECONDS = 10.0
LOADING_MAX_SECONDS = 45.0
CHANGED_LOAD_SECONDS = 20.0
LOADING_DARK_P95 = 40
SCENE_MOVE_MIN_DIFF = 3.0
MISS_GRACE_SECONDS = 3.0
WALK_PAN_MIN_DIFF = 8.0
POPUP_LOOK_SECONDS = 4.0
POPUP_CLOSES_MAX = 3


def capped(seconds: Any, limit: float = STUCK_SECONDS) -> float:
    """将等待秒数安全限制在 ``limit`` 以内。"""
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return limit
    return min(max(0.0, value), limit)


def _thumb(frame: Any) -> Any:
    if frame is None or getattr(frame, "size", 0) == 0 or getattr(frame, "ndim", 0) < 2:
        return None
    small = frame[::8, ::8]
    if small.ndim == 3:
        small = small[..., :3].mean(axis=2)
    return small.astype("float32")


def scene(frame: Any) -> Any:
    """生成用于对比画面变化的 1/8 灰度缩略图（无帧返回 None）。"""
    return _thumb(frame)


def scene_moved(before: Any, picture: Any, min_diff: float = SCENE_MOVE_MIN_DIFF) -> bool:
    """判断两张缩略图是否发生有效画面切换。"""
    if before is None or picture is None:
        return False
    if before.shape != picture.shape:
        return True
    return float(abs(picture.astype("float32") - before.astype("float32")).mean()) >= min_diff


def scene_at_press(task: Any) -> Any:
    """读取任务上次按键瞬间的缩略图。"""
    return getattr(task, "_scene_at_press", None)


class StillTimer:
    """统计画面连续静止的秒数，动画/战斗推进会重置计时。"""

    def __init__(self, min_diff: float = SCENE_MOVE_MIN_DIFF) -> None:
        self.min_diff = min_diff
        self.picture: Any = None
        self.since: float | None = None

    def reset(self) -> None:
        self.picture = None
        self.since = None

    def still_for(self, frame: Any, now: float) -> float:
        picture = _thumb(frame)
        if picture is None:
            if self.since is None:
                self.since = now
            return now - self.since
        if (
            self.picture is None
            or self.picture.shape != picture.shape
            or float(abs(picture - self.picture).mean()) >= self.min_diff
        ):
            self.picture, self.since = picture, now
        return now - self.since


class HeldFor:
    """统计某标志连续出现的时长，允许短暂漏识别（``grace`` 内不重置）。"""

    def __init__(self, grace: float = MISS_GRACE_SECONDS) -> None:
        self.grace = grace
        self.since: float | None = None
        self.last_seen: float | None = None

    def reset(self) -> None:
        self.since = None
        self.last_seen = None

    def _lapsed(self, now: float) -> bool:
        return self.last_seen is None or now - self.last_seen > self.grace

    def look(self, shown: bool, now: float) -> float:
        if shown:
            if self.since is None or self._lapsed(now):
                self.since = now
            self.last_seen = now
            return now - self.since
        if self._lapsed(now):
            self.since = None
        return self.held(now)

    def held(self, now: float) -> float:
        if self.since is None or self._lapsed(now):
            return 0.0
        return now - self.since

    def showing(self, now: float) -> bool:
        return not self._lapsed(now)


class MotionWatch:
    """判断画面是否处于连续平移/动画中（需连续 ``looks`` 帧变化）。"""

    def __init__(self, looks: int = 2, min_diff: float = WALK_PAN_MIN_DIFF) -> None:
        self.looks = max(1, int(looks))
        self.min_diff = min_diff
        self.picture: Any = None
        self.moves = 0

    def reset(self) -> None:
        self.picture = None
        self.moves = 0

    def moving(self, frame: Any) -> bool:
        picture = _thumb(frame)
        if picture is None:
            self.reset()
            return False
        if scene_moved(self.picture, picture, self.min_diff):
            self.moves += 1
        else:
            self.moves = 0
        self.picture = picture
        return self.moves >= self.looks


def is_loading_dark(frame: Any) -> bool:
    """识别黑屏过场加载画面（全黑测试空帧不计）。"""
    try:
        if frame is None or not frame.any():
            return False
        import numpy as np

        return float(np.percentile(frame[..., :3], 95)) < LOADING_DARK_P95
    except (AttributeError, TypeError, IndexError, ValueError):
        return False


def is_loading_splash(frame: Any) -> bool:
    """识别纯白/浅灰/纯黑厂牌Logo过场画面（如 TETRA LINE / MISSILIS / 模拟室立方体），排除纯色测试空帧。"""
    try:
        small = _thumb(frame)
        if small is None:
            return False
        import numpy as np

        ptp = float(small.max() - small.min())
        if ptp < 20.0:
            return False
        std = float(small.std())
        med = float(np.median(small))
        flat = float((np.abs(small - med) <= 10.0).mean())
        return std <= 18.0 and flat >= 0.94
    except (AttributeError, TypeError, IndexError, ValueError):
        return False


_loading_reader: Callable[[Any], str] | None = None


def set_loading_reader(reader: Callable[[Any], str] | None) -> None:
    global _loading_reader
    _loading_reader = reader


def read_loading_sign(frame: Any) -> str:
    reader = _loading_reader
    if reader is None or frame is None:
        return ""
    try:
        return str(reader(frame) or "")
    except Exception as exc:
        if type(exc).__name__ in ("TaskDisabledException", "FinishedException", "FrozenScreen"):
            raise
        return ""


_popup_closer: Callable[[], bool] | None = None


def set_popup_closer(closer: Callable[[], bool] | None) -> None:
    global _popup_closer
    _popup_closer = closer


def close_popup() -> bool:
    closer = _popup_closer
    if closer is None:
        return False
    try:
        return bool(closer())
    except Exception as exc:
        if type(exc).__name__ in ("TaskDisabledException", "FinishedException", "FrozenScreen"):
            raise
        return False


class ProgressWait:
    """按画面是否真正在推进决定何时结束等待（卡死 10s，加载最长 45s）。"""

    def __init__(
        self,
        now: float,
        stuck: float = STUCK_SECONDS,
        cap: float = LOADING_MAX_SECONDS,
        before: Any = None,
        popups: bool = False,
    ) -> None:
        self.still = StillTimer()
        self.stuck = float(stuck)
        self.cap_at = now + float(cap)
        self.before = before
        self.popup_look_at: float | None = now + POPUP_LOOK_SECONDS if popups else None
        self.popup_closes = 0

    def over(self, frame: Any, now: float, loading: bool = False) -> bool:
        if now >= self.cap_at:
            return True
        if loading:
            self.still.reset()
            return False
        if self._closed_popup(now):
            self.still.reset()
            return False
        limit = self.stuck
        if self.before is not None and scene_moved(self.before, _thumb(frame)):
            limit = max(limit, CHANGED_LOAD_SECONDS)
        if self.still.still_for(frame, now) < limit:
            return False
        if read_loading_sign(frame):
            self.still.reset()
            return False
        return True

    def _closed_popup(self, now: float) -> bool:
        if self.popup_look_at is None or now < self.popup_look_at:
            return False
        if self.popup_closes >= POPUP_CLOSES_MAX:
            return False
        closed = close_popup()
        self.popup_look_at = now + POPUP_LOOK_SECONDS
        if closed:
            self.popup_closes += 1
        return closed


def load_wait(
    now: float,
    seconds: Any,
    before: Any = None,
    popups: bool = True,
) -> ProgressWait:
    """构建带加载与弹窗清理容忍的有限等待器。"""
    secs = max(0.0, float(seconds))
    return ProgressWait(
        now,
        stuck=min(secs, STUCK_SECONDS),
        cap=max(secs, LOADING_MAX_SECONDS),
        before=before,
        popups=popups,
    )
