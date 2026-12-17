"""运行问题摘要与失败现场保留包（对齐 YES-BD2 tasks/problem_report.py）。

每次任务运行自动在内存中保留：
- `"ok"` logger 的日志环形缓冲与本次运行完整线程日志（自动脱敏 Windows 用户名）；
- 失败前每 2 秒 1 帧的缩略图队列（最多 5 张，定位“如何走到卡点”而非仅最后一帧）；
- 任务最近阶段 `steps` 与每次 `info_set` 识别读数 `reads`。

当出现失败、卡死 (`FrozenScreen`)、手动停止或异常中断时，连同恢复大厅前定格的原分辨率 JPEG
截图、`*-b*.jpg` 前序小图与 `*-log.txt` 一起保存到 `screenshots/problem_report/<游戏日>/`，
支持在 UI 的「问题排查」页一键查看、复制诊断文本并打开目录。
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
from functools import wraps
import json
import logging
from pathlib import Path
import re
import shutil
import sys
import threading
import time
from typing import Any

from yes_nk import __version__
from yes_nk.compat.safe_json import write_text_atomic
from yes_nk.config import PROJECT_ROOT
from yes_nk.utils import image_io, test_run
from yes_nk.utils.game_day import GAME_TZ, game_day_key
from yes_nk.utils.plain_text import DIAGNOSTIC_PREFIX, plain

logger = logging.getLogger(__name__)

ROOT = ("screenshots", "problem_report")
KEEP_DAYS = 7
RING_SIZE = 600
LOG_LINES = 8
PROBLEM_LOG_LINES = 14
READ_LINES = 12
READ_WINDOW = 120.0
READ_CHARS = 120
READS_KEPT = 400
STUCK_KEEP_SECONDS = 5.0
FULL_LOG_LINES = 20000
STEP_LINES = 15
STEPS_KEPT = 400
NOTE_CHARS = 320
FRAME_WIDTH = 1920
BEFORE_FRAMES = 5
BEFORE_GAP = 2.0
BEFORE_WIDTH = 960
BEFORE_SKIP = 0.5
MAX_EXTRA_PROBLEMS = 15
INFO_SET_PREFIX = "info_set "
REPEAT_SECONDS = 120

_NOT_READS = frozenset({"状态", "当前阶段"})

DONE = "done"
FAILED = "failed"
ABORTED = "aborted"
STOPPED = "stopped"
ERROR = "error"
SETUP = "setup"
PROBLEM_ENDS = (FAILED, ABORTED, STOPPED, ERROR)

ENDED_TEXT = {
    DONE: "全部完成",
    FAILED: "有项目失败",
    ABORTED: "中途停了",
    STOPPED: "手动停止",
    ERROR: "出错停了",
    SETUP: "没有开始跑",
}

_lock = threading.RLock()
_current: dict[str, Any] | None = None
_depth = threading.local()
_root_override: str | Path | None = None
_before: deque[tuple[float, Any]] = deque(maxlen=BEFORE_FRAMES)
_reads: dict[tuple[int, str, str], tuple[float, str]] = {}
_last_written: dict[str, Any] = {}

_USER_FOLDER = re.compile(r"(?i)((?:\b[a-z]:)?[\\/]+users[\\/]+)[^\\/\"'\n]+")


def _clean(message: str) -> str:
    text = str(message or "").strip().splitlines()[0] if message else ""
    head, sep, rest = text.partition(":")
    if sep and head and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", head):
        text = rest
    return text.strip()


def scrub(text: str) -> str:
    """移除路径中的 Windows 用户名。"""
    return _USER_FOLDER.sub(lambda m: m.group(1) + "<用户>", str(text or ""))


def _shape(text: str) -> str:
    return re.sub(r"\d+(?:\.\d+)?", "#", text)


def fold(lines: list[tuple[float, int, str]]) -> list[dict[str, Any]]:
    """折叠相邻或两行交替重复的日志，附带次数计数。"""
    folded: list[dict[str, Any]] = []
    for at, level, text in lines:
        shape = _shape(text)
        for back in (1, 2):
            if len(folded) >= back and folded[-back]["shape"] == shape:
                entry = folded[-back]
                entry.update(at=at, text=text, level=max(entry["level"], level))
                entry["count"] += 1
                if back == 2:
                    folded.append(folded.pop(-2))
                break
        else:
            folded.append(
                {"at": at, "level": level, "text": text, "shape": shape, "count": 1}
            )
    return folded


class _Ring(logging.Handler):
    """常驻内存的 INFO+ 日志环形缓冲。"""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.lines: deque[tuple[float, int, int | None, str]] = deque(maxlen=RING_SIZE)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
        except Exception:
            return
        cleaned = _clean(message)
        if not cleaned.startswith(INFO_SET_PREFIX):
            _whole_add(record.created, record.levelno, message, record.thread)
        if cleaned.startswith((INFO_SET_PREFIX, DIAGNOSTIC_PREFIX)):
            return
        self.lines.append((record.created, record.levelno, record.thread, message))


_ring: _Ring | None = None


def _whole_add(at: float, level: int, message: str, thread: int | None = None) -> None:
    with _lock:
        current = _current
        if current is None:
            return
        if current.get("thread") != (threading.get_ident() if thread is None else thread):
            return
        whole = current.get("whole")
        if whole is not None:
            whole.append((at, level, message))


_WATCH_MARKER = "_yes_nk_problem_report_frames"


def _attach() -> None:
    if _ring is None:
        return
    for logger_name in ("ok", "yes_nk"):
        log = logging.getLogger(logger_name)
        if _ring not in log.handlers:
            log.addHandler(_ring)


def _watch_frames() -> None:
    try:
        from ok.task.TaskExecutor import TaskExecutor
    except Exception:
        return
    original = getattr(TaskExecutor, "next_frame", None)
    if original is None or getattr(original, _WATCH_MARKER, False):
        return

    @wraps(original)
    def next_frame_noted(self: Any, *args: Any, **kwargs: Any) -> Any:
        frame = original(self, *args, **kwargs)
        if frame is not None and _current is not None:
            note_frame(frame)
        return frame

    setattr(next_frame_noted, _WATCH_MARKER, True)
    TaskExecutor.next_frame = next_frame_noted


def install_log_ring() -> _Ring:
    """安装日志环与帧采样钩子（幂等）。"""
    global _ring
    with _lock:
        if _ring is None:
            _ring = _Ring()
        _attach()
        _watch_frames()
        return _ring


def uninstall_log_ring() -> None:
    """测试清理：卸载日志环与内存态。"""
    global _ring, _current
    with _lock:
        if _ring is not None:
            for logger_name in ("ok", "yes_nk"):
                log = logging.getLogger(logger_name)
                if _ring in log.handlers:
                    log.removeHandler(_ring)
            _ring = None
        _current = None
        _before.clear()
        _reads.clear()
        _last_written.clear()


def recent_lines(
    since: float | None, thread: int | None = None
) -> list[tuple[float, int, str]]:
    if _ring is None:
        return []
    found: list[tuple[float, int, str]] = []
    for at, level, ident, message in list(_ring.lines):
        if since is not None and at < since:
            continue
        if thread is not None and ident != thread:
            continue
        text = plain(scrub(_clean(message)))
        if text:
            found.append((at, level, text))
    return found


def note_read(task: Any, key: Any, value: Any, now: float | None = None) -> None:
    """记录任务每次关键 OCR/模板识别读数，用于故障复盘。"""
    name = str(key or "")
    if not name or name in _NOT_READS or _current is None:
        return
    try:
        text = plain(scrub(str(value)))
    except Exception:
        return
    text = " ".join(text.split())[:READ_CHARS]
    if not text or text == "-":
        return
    now = time.time() if now is None else now
    where = (threading.get_ident(), str(getattr(task, "name", "") or ""), name)
    with _lock:
        last = _reads.pop(where, None)
        _reads[where] = (now, text)
        while len(_reads) > READS_KEPT:
            _reads.pop(next(iter(_reads)))
    if last is None or last[1] != text:
        _whole_add(now, logging.INFO, f"读到 {name}：{text}")


def last_check(
    task: Any, within: float = READ_WINDOW, now: float | None = None
) -> tuple[str, str] | None:
    """返回当前线程指定任务最近一次有效读数的 ``(check_key, text)``。"""
    now = time.time() if now is None else now
    name = str(getattr(task, "name", "") or "")
    thread = threading.get_ident()
    best: tuple[float, str, str] | None = None
    with _lock:
        for (ident, task_name, key), (at, text) in _reads.items():
            if ident != thread or task_name != name or at < now - within:
                continue
            if best is None or at >= best[0]:
                best = (at, key, text)
    return None if best is None else (best[1], best[2])


def check_place(key: str) -> str:
    """去掉读数后缀（如 ``活动页 OCR`` -> ``活动页``）。"""
    text = re.sub(
        r"(?:\s*(?:OCR|关键字|关键词|分数|亮度p95)|_(?:peek|check))$",
        "",
        str(key or "").strip(),
        flags=re.I,
    )
    return text.strip() or str(key or "").strip()


def _readings(current: dict[str, Any], task_name: str, until: float) -> list[dict[str, str]]:
    thread = current.get("thread")
    cutoff = until - READ_WINDOW
    found: list[dict[str, Any]] = []
    with _lock:
        items = list(_reads.items())
    for (ident, name, key), (at, text) in items:
        if ident != thread or at < cutoff or at > until + 0.5:
            continue
        if task_name and name and name != task_name:
            continue
        found.append({"at": at, "key": key, "text": text})
    found.sort(key=lambda entry: entry["at"])
    return [{"key": e["key"], "text": e["text"]} for e in found[-READ_LINES:]]


def note_stage(task: Any, value: Any = None, now: float | None = None) -> None:
    """记录运行步骤轨迹，并清除已顺利推进后的旧回城快照。"""
    if _current is None:
        return
    now = time.time() if now is None else now
    name = str(getattr(task, "name", "") or "")
    step = ""
    if value is not None:
        step = plain(scrub(str(value))).strip()
        if name and step.startswith(name):
            step = step[len(name) :].lstrip("：: ")
        step = " ".join(step.split()).rstrip("。.")[:READ_CHARS]
    with _lock:
        current = _current
        if current is None or current.get("thread") != threading.get_ident():
            return
        steps = current.get("steps")
        if step and step != "-" and steps is not None:
            if not steps or steps[-1]["task"] != name or steps[-1]["text"] != step:
                steps.append({"at": now, "task": name, "text": step})
                _whole_add(now, logging.INFO, f"步骤 {name}：{step}")
        kept = current.get("give_up")
        if (
            kept is not None
            and kept.get("recovered")
            and kept.get("task") == name
        ):
            current.pop("give_up", None)


def _stage(task: Any) -> str:
    label = str(getattr(task, "_last_step_label", "") or "").strip()
    if label:
        return plain(scrub(label)).rstrip("。.")[:60]
    info = getattr(task, "info", None)
    if isinstance(info, dict):
        name = str(getattr(task, "name", "") or "")
        for key in ("当前阶段", "状态"):
            text = str(info.get(key) or "").strip()
            if text and text != "-":
                if name and text.startswith(name):
                    text = text[len(name) :].lstrip("：: ")
                return plain(text).rstrip("。.")[:60]
    return ""


def _last_frame(executor: Any) -> Any:
    if executor is None:
        return None
    frame = getattr(executor, "_frame", None)
    if frame is not None:
        return frame
    nullable_fn = getattr(executor, "nullable_frame", None)
    if callable(nullable_fn):
        try:
            frame = nullable_fn()
            if frame is not None:
                return frame
        except Exception:
            pass
    try:
        method = getattr(getattr(executor, "device_manager", None), "capture_method", None)
        return method.get_frame() if method is not None else None
    except Exception:
        return None


def _window_facts(hwnd: int) -> dict[str, Any]:
    if sys.platform != "win32" or hwnd <= 0:
        return {}
    facts: dict[str, Any] = {}
    try:
        import win32api
        import win32con
        import win32gui

        style = win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE)
        monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        left, top, right, bottom = win32api.GetMonitorInfo(monitor)["Monitor"]
        facts["monitor"] = [int(right - left), int(bottom - top)]
        client = win32gui.GetClientRect(hwnd)
        width, height = int(client[2] - client[0]), int(client[3] - client[1])
        facts["client_size"] = [width, height]
        if style & win32con.WS_CAPTION:
            facts["window_mode"] = "窗口化"
        elif (width, height) == (right - left, bottom - top):
            facts["window_mode"] = "全屏"
        else:
            facts["window_mode"] = "无边框"
        return facts
    except Exception:
        pass
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        style = user32.GetWindowLongW(hwnd, -16)  # GWL_STYLE
        rect = wintypes.RECT()
        if user32.GetClientRect(hwnd, ctypes.byref(rect)):
            facts["client_size"] = [
                int(rect.right - rect.left),
                int(rect.bottom - rect.top),
            ]
        ws_caption = 0x00C00000
        facts["window_mode"] = "窗口化" if (style & ws_caption) else "无边框/全屏"
    except Exception:
        pass
    return facts


def environment(executor: Any) -> dict[str, Any]:
    """收集游戏窗口、分辨率、抓图方式、显示器、HDR、FPS 工具与分身态，不含个人账号信息。"""
    info: dict[str, Any] = {"version": __version__}
    manager = getattr(executor, "device_manager", None)
    if manager is not None:
        method = getattr(manager, "capture_method", None)
        if method is not None:
            info["capture_method"] = (
                method.get_name() if callable(getattr(method, "get_name", None)) else str(method)
            )
        window = getattr(manager, "hwnd_window", None)
        if window is not None:
            w = int(getattr(window, "width", 0) or 0)
            h = int(getattr(window, "height", 0) or 0)
            if w > 0 and h > 0:
                info["game_size"] = [w, h]
            scaling = getattr(window, "scaling", None)
            if isinstance(scaling, (int, float)) and scaling > 0:
                info["scaling"] = round(float(scaling) * 100)
            hwnd = int(getattr(window, "hwnd", 0) or 0)
            if hwnd > 0:
                info.update(_window_facts(hwnd))
                try:
                    from yes_nk.capture.hdr_wgc import display_hdr_white

                    hdr, _white, detail = display_hdr_white(hwnd)
                    if "failed" not in detail and "no display" not in detail:
                        info["hdr"] = bool(hdr)
                except Exception:
                    pass
    try:
        from yes_nk.utils import fps_tools

        tools = fps_tools.running()
        if tools:
            info["fps_tools"] = tools
    except Exception:
        pass
    try:
        from yes_nk.utils import desktop_clone as clone

        info["clone"] = bool(clone.in_clone())
    except Exception:
        pass
    return info


def _bgra_parent(frame: Any, np: Any) -> Any:
    """若 frame 是连续 4 通道 BGRA 数组的 ``[..., :3]`` 非连续视图（ok get_frame 的产物），返回该父数组。"""
    base = getattr(frame, "base", None)
    if (
        isinstance(base, np.ndarray)
        and base.ndim == 3
        and frame.ndim == 3
        and base.shape[2] == 4
        and base.shape[:2] == frame.shape[:2]
        and base.strides == frame.strides
        and base.flags["C_CONTIGUOUS"]
        and base.__array_interface__["data"][0] == frame.__array_interface__["data"][0]
    ):
        return base
    return None


def _fast_resize(cv2: Any, np: Any, frame: Any, target: tuple[int, int]) -> Any:
    """cv2.INTER_AREA 缩小帧到 target=(w, h)，对 4 通道 / 非连续 strided 输入避免整帧隐式拷贝。

    原实现直接 ``cv2.resize(strided_view3, ...)``，OpenCV 会先把 strided 视图整帧拷贝成连续
    1920×1080×3（实测 12.08 ms/次）。这里按输入形态选最快且结果等价的路径（实测 0.5–1.6 ms）：
    - 连续 3 通道：直接 resize；连续 4 通道：先 resize 再 BGRA→BGR（与原实现顺序一致）；
    - strided 视图且父数组是连续 BGRA：直接 resize 父数组再 BGRA→BGR（逐像素等价）；
    - 其它 strided 视图：按整数步长抽样成接近目标尺寸的小块再拷贝/转色/resize。
    """
    height, width = frame.shape[:2]
    target_w, target_h = target
    if frame.flags["C_CONTIGUOUS"]:
        if frame.ndim == 3 and frame.shape[2] == 4:
            small = cv2.resize(frame, target, interpolation=cv2.INTER_AREA)
            return cv2.cvtColor(small, cv2.COLOR_BGRA2BGR)
        return cv2.resize(frame, target, interpolation=cv2.INTER_AREA)
    parent = _bgra_parent(frame, np)
    if parent is not None:
        small = cv2.resize(parent, target, interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(small, cv2.COLOR_BGRA2BGR)
    step = max(1, min(width // max(1, target_w), height // max(1, target_h)))
    if step > 1:
        small = np.ascontiguousarray(frame[::step, ::step])
        if small.ndim == 3 and small.shape[2] == 4:
            small = cv2.cvtColor(small, cv2.COLOR_BGRA2BGR)
        if small.shape[1] != target_w or small.shape[0] != target_h:
            small = cv2.resize(small, target, interpolation=cv2.INTER_AREA)
        return small
    small = frame.copy()
    if small.ndim == 3 and small.shape[2] == 4:
        small = cv2.cvtColor(small, cv2.COLOR_BGRA2BGR)
    return cv2.resize(small, target, interpolation=cv2.INTER_AREA)


def note_frame(frame: Any, now: float | None = None) -> None:
    """按 BEFORE_GAP 节流记录当前运行期的前序小图。"""
    if _current is None or frame is None:
        return
    now = time.time() if now is None else now
    with _lock:
        if _before and now - _before[-1][0] < BEFORE_GAP:
            return
    try:
        import cv2
        import numpy as np

        if not isinstance(frame, np.ndarray) or frame.ndim < 2:
            return
        height, width = frame.shape[:2]
        if width <= 0 or height <= 0:
            return
        if width > BEFORE_WIDTH:
            small = _fast_resize(
                cv2,
                np,
                frame,
                (BEFORE_WIDTH, max(1, round(height * BEFORE_WIDTH / width))),
            )
        else:
            small = frame.copy()
        if small.ndim == 3 and small.shape[2] == 4:
            small = cv2.cvtColor(small, cv2.COLOR_BGRA2BGR)
    except Exception:
        return
    with _lock:
        if _current is not None:
            _before.append((now, small))


def note_give_up(task: Any, frame: Any, now: float | None = None) -> None:
    """记录任务失败/放弃瞬间（恢复大厅之前）的画面、前序小图、日志与读数。"""
    if _current is None or frame is None:
        return
    now = time.time() if now is None else now
    try:
        import cv2
        import numpy as np

        if not isinstance(frame, np.ndarray) or frame.ndim < 2:
            return
        height, width = frame.shape[:2]
        if width > FRAME_WIDTH:
            kept = cv2.resize(
                frame,
                (FRAME_WIDTH, max(1, round(height * FRAME_WIDTH / width))),
                interpolation=cv2.INTER_AREA,
            )
        else:
            kept = frame.copy()
    except Exception:
        return

    with _lock:
        current = _current
        if current is None or current.get("thread") != threading.get_ident():
            return
        task_name = str(getattr(task, "name", "") or "")
        earlier = current.get("give_up") or {}
        stuck_stage = ""
        if (
            earlier.get("stuck")
            and earlier.get("task") == task_name
            and now - float(earlier.get("at") or 0) <= STUCK_KEEP_SECONDS
        ):
            stuck_stage = str(earlier.get("stage") or "")
        current["give_up"] = {
            "at": now,
            "task": task_name,
            "frame": kept,
            "before": [(at, sm) for at, sm in _before if at <= now - BEFORE_SKIP],
            "logs": _logs(current, now, PROBLEM_LOG_LINES),
            "reads": _readings(current, task_name, now),
            "steps": _steps(current, now),
            "stage": stuck_stage or _stage(task),
            "stuck": bool(stuck_stage),
            "recovered": False,
        }


def note_stuck(task: Any, step: str = "", now: float | None = None) -> None:
    """看门狗判定卡死时，直接用当前最后一帧定格现场。"""
    frame = _last_frame(getattr(task, "executor", None))
    note_give_up(task, frame, now)
    cleaned_step = plain(scrub(str(step or ""))).strip()[:READ_CHARS]
    with _lock:
        kept = _current.get("give_up") if _current is not None else None
        if kept is not None and kept.get("task") == str(getattr(task, "name", "") or ""):
            kept["stuck"] = True
            if cleaned_step:
                kept["stage"] = cleaned_step


def note_skip(task: Any, frame: Any, now: float | None = None) -> None:
    """记录任务跳过某一子项前的首次定格现场，避免被后续流程画面覆盖。"""
    if _current is None or frame is None:
        return
    now = time.time() if now is None else now
    try:
        import cv2
        import numpy as np

        if not isinstance(frame, np.ndarray) or frame.ndim < 2:
            return
        height, width = frame.shape[:2]
        if width > FRAME_WIDTH:
            kept = cv2.resize(
                frame,
                (FRAME_WIDTH, max(1, round(height * FRAME_WIDTH / width))),
                interpolation=cv2.INTER_AREA,
            )
        else:
            kept = frame.copy()
    except Exception:
        return
    with _lock:
        current = _current
        if current is None or current.get("thread") != threading.get_ident():
            return
        if current.get("skip") is not None:
            return
        task_name = str(getattr(task, "name", "") or "")
        current["skip"] = {
            "at": now,
            "task": task_name,
            "frame": kept,
            "before": [(at, sm) for at, sm in _before if at <= now - BEFORE_SKIP],
            "logs": _logs(current, now, PROBLEM_LOG_LINES),
            "reads": _readings(current, task_name, now),
            "steps": _steps(current, now),
        }


def forget_skip() -> None:
    """清除已记录的跳过定格现场（后续重试同一环节时使用）。"""
    with _lock:
        if _current is not None and _current.get("thread") == threading.get_ident():
            _current.pop("skip", None)


def note_leaving_step(task: Any, frame: Any, now: float | None = None) -> None:
    """准备从非大厅页面执行退回兜底前定格现场。"""
    if _current is None or frame is None:
        return
    with _lock:
        current = _current
        if current is None or current.get("thread") != threading.get_ident():
            return
        kept = current.get("give_up")
        task_name = str(getattr(task, "name", "") or "")
        if not (kept is not None and kept.get("task") == task_name and not kept.get("recovered")):
            note_give_up(task, frame, now)
            kept = current.get("give_up")
        if kept is not None:
            kept["recovered"] = True


def set_root(path: str | Path | None) -> None:
    global _root_override
    _root_override = path


def root() -> Path:
    if _root_override:
        return Path(_root_override)
    if test_run.active():
        return test_run.scratch().joinpath(*ROOT)
    return PROJECT_ROOT.joinpath(*ROOT)


def _stamp(ts: float) -> str:
    moment = datetime.fromtimestamp(ts, tz=GAME_TZ)
    return moment.strftime("%H%M%S") + f"-{int(ts * 1000) % 1000:03d}"


def _save_frame(frame: Any, ts: float, suffix: str = "", quality: int = 92) -> str:
    try:
        import cv2
        import numpy as np

        if not isinstance(frame, np.ndarray) or frame.ndim < 2:
            return ""
        height, width = frame.shape[:2]
        if width > FRAME_WIDTH:
            frame = cv2.resize(
                frame,
                (FRAME_WIDTH, max(1, round(height * FRAME_WIDTH / width))),
                interpolation=cv2.INTER_AREA,
            )
        if frame.ndim == 3 and frame.shape[2] == 4:
            frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
        folder = root() / game_day_key(ts)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{_stamp(ts)}{suffix}.jpg"
        if image_io.write(path, frame, [cv2.IMWRITE_JPEG_QUALITY, quality]):
            return path.name
    except Exception as exc:
        logger.error("problem report frame failed: %s", exc)
    return ""


def _prune() -> None:
    try:
        days = sorted(p for p in root().iterdir() if p.is_dir())
    except OSError:
        return
    for old in days[:-KEEP_DAYS]:
        shutil.rmtree(old, ignore_errors=True)


def full_log_text(lines: list[tuple[float, int, str]]) -> str:
    out: list[str] = []
    for at, level, message in lines:
        text = plain(_clean(scrub(message)))
        if not text:
            continue
        mark = "!" if level >= logging.WARNING else " "
        out.append(f"{datetime.fromtimestamp(at):%H:%M:%S}{mark} {text}")
    return "\n".join(out)


def _write(record: dict[str, Any], whole: list[tuple[float, int, str]] = ()) -> str | None:  # type: ignore[assignment]
    return save_outside_record(record, full_log_text(list(whole)) if whole else "")


def save_outside_record(record: dict[str, Any], text: str = "") -> str | None:
    """原子落盘一条问题摘要及其完整日志文本（亦供 run_alive 在运行外建档）。"""
    try:
        finished = float(record["finished"])
        folder = root() / game_day_key(finished)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{_stamp(finished)}.json"
        if text:
            log_file = path.with_name(f"{path.stem}-log.txt")
            write_text_atomic(log_file, text.rstrip("\n") + "\n")
            record["log_file"] = log_file.name
        write_text_atomic(path, json.dumps(record, ensure_ascii=False, indent=1))
        _prune()
        return str(path)
    except Exception as exc:
        logger.error("save problem report failed: %s", exc)
        return None


def _repeat_key(record: dict[str, Any]) -> tuple[Any, ...]:
    problem = record.get("problem") or {}
    return (
        record.get("label"),
        record.get("ended"),
        problem.get("task"),
        problem.get("stage"),
    )


def _frame_files(record: dict[str, Any]) -> list[str]:
    problem = record.get("problem") or {}
    names = [problem.get("frame")]
    names += [
        item.get("file")
        for item in problem.get("before") or []
        if isinstance(item, dict)
    ]
    names += [
        ep.get("frame")
        for ep in record.get("extra_problems") or []
        if isinstance(ep, dict)
    ]
    return [str(n) for n in names if n]


def _save(record: dict[str, Any], whole: list[tuple[float, int, str]] = ()) -> str | None:  # type: ignore[assignment]
    with _lock:
        last = dict(_last_written)
    key = _repeat_key(record)
    path = last.get("path")
    if (
        path
        and last.get("key") == key
        and 0 <= float(record["finished"]) - float(last.get("finished") or 0) <= REPEAT_SECONDS
    ):
        try:
            earlier = json.loads(Path(path).read_text(encoding="utf-8"))
            earlier["repeats"] = int(earlier.get("repeats") or 1) + 1
            earlier["finished"] = record["finished"]
            write_text_atomic(
                Path(path),
                json.dumps(earlier, ensure_ascii=False, indent=1),
            )
            for name in _frame_files(record):
                (Path(path).parent / name).unlink(missing_ok=True)
            with _lock:
                _last_written["finished"] = record["finished"]
            return str(path)
        except (OSError, ValueError):
            pass

    saved = _write(record, whole)
    with _lock:
        _last_written.clear()
        if saved:
            _last_written.update(key=key, path=saved, finished=record["finished"])
    return saved


def is_trigger(task: Any) -> bool:
    try:
        from ok import TriggerTask

        if isinstance(task, TriggerTask):
            return True
    except ImportError:
        pass
    executor = getattr(task, "executor", None)
    return any(other is task for other in (getattr(executor, "trigger_tasks", None) or []))


def records(limit: int = 60) -> list[dict[str, Any]]:
    """按结束时间倒序返回近期保存的问题摘要包。"""
    found: list[dict[str, Any]] = []
    try:
        files = sorted(root().glob("*/*.json"), reverse=True)
    except OSError:
        return []
    for path in files[: limit * 2]:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict) or not record.get("finished"):
            continue
        record["path"] = str(path)
        problem = record.get("problem") or {}
        frame = problem.get("frame")
        if frame:
            record["frame_path"] = str(path.parent / frame)
        if record.get("log_file"):
            record["log_path"] = str(path.parent / record["log_file"])
        before = [
            {"at": item.get("at"), "path": str(path.parent / item["file"])}
            for item in problem.get("before") or []
            if isinstance(item, dict) and item.get("file")
        ]
        if before:
            record["before_paths"] = before
        extra_paths = [
            str(path.parent / ep["frame"])
            for ep in record.get("extra_problems") or []
            if isinstance(ep, dict) and ep.get("frame")
        ]
        if extra_paths:
            record["extra_frame_paths"] = extra_paths
        found.append(record)
    found.sort(key=lambda r: r.get("finished") or 0, reverse=True)
    return found[:limit]


def find(label: str | None, finished: float | None) -> dict[str, Any] | None:
    """按批处理标签与结束时间（±5 秒）查找对应的问题摘要记录。"""
    if not finished:
        return None
    for record in records(20):
        if abs(float(record.get("finished") or 0) - float(finished)) <= 5 and (
            not label or record.get("label") == label
        ):
            return record
    return None


def depth() -> int:
    return getattr(_depth, "value", 0)


def begin(task: Any) -> None:
    global _current
    with _lock:
        _before.clear()
        _current = {
            "label": str(getattr(task, "name", "") or ""),
            "started": time.time(),
            "thread": threading.get_ident(),
            "problem": None,
            "extra_problems": [],
            "whole": deque(maxlen=FULL_LOG_LINES),
            "steps": deque(maxlen=STEPS_KEPT),
        }


def forget_give_up() -> None:
    with _lock:
        if _current is not None and _current.get("thread") == threading.get_ident():
            _current.pop("give_up", None)


def _drop() -> None:
    global _current
    with _lock:
        _current = None
        _before.clear()


def _steps(current: dict[str, Any], until: float) -> list[dict[str, Any]]:
    with _lock:
        found = [dict(s) for s in current.get("steps") or () if s["at"] <= until + 0.5]
    return found[-STEP_LINES:]


def _logs(
    current: dict[str, Any], until: float, count: int = LOG_LINES
) -> list[dict[str, Any]]:
    lines = [
        line
        for line in recent_lines(current.get("started"), current.get("thread"))
        if line[0] <= until + 0.5
    ]
    folded = fold(lines)[-count:]
    return [
        {
            "at": entry["at"],
            "level": entry["level"],
            "text": entry["text"][:NOTE_CHARS],
            "count": entry["count"],
        }
        for entry in folded
    ]


def _save_before(now: float, frames: list[tuple[float, Any]] | None = None) -> list[dict[str, Any]]:
    if frames is None:
        with _lock:
            frames = [(at, sm) for at, sm in _before if at <= now - BEFORE_SKIP]
    saved: list[dict[str, Any]] = []
    for index, (at, small) in enumerate(frames, start=1):
        name = _save_frame(small, now, suffix=f"-b{index}", quality=88)
        if name:
            saved.append({"at": at, "file": name})
    return saved


def _capture(
    task: Any,
    how: str,
    note: str,
    current: dict[str, Any],
    *,
    frame_suffix: str = "",
    include_before: bool = True,
) -> dict[str, Any]:
    now = time.time()
    executor = getattr(task, "executor", None)
    name = str(getattr(task, "name", "") or "")
    give_up = current.get("give_up") if how == "fail" else None
    if give_up is not None and give_up.get("task") != name:
        give_up = None
    if give_up is None and how == "fail":
        skip = current.get("skip")
        if skip is not None and skip.get("task") == name:
            give_up = skip
    problem: dict[str, Any] = {
        "at": give_up["at"] if give_up is not None else now,
        "how": how,
        "task": name,
        "stage": (give_up or {}).get("stage") or _stage(task),
        "note": plain(scrub(note))[:NOTE_CHARS],
        "env": environment(executor),
        "logs": (give_up or {}).get("logs") or _logs(current, now, PROBLEM_LOG_LINES),
        "reads": (give_up or {}).get("reads") or _readings(current, name, now),
        "steps": (give_up or {}).get("steps") or _steps(current, now),
    }
    frame = give_up["frame"] if give_up is not None else _last_frame(executor)
    if frame is not None:
        saved_name = _save_frame(frame, now, suffix=frame_suffix)
        if saved_name:
            problem["frame"] = saved_name
    if include_before and how != "stop":
        before = _save_before(now, give_up["before"] if give_up is not None else None)
        if before:
            problem["before"] = before
    return problem


def note_problem(task: Any, how: str, note: str = "") -> None:
    """保留本次运行遇到的失败/异常现场（首个为主现场，后续失败子任务亦各存一张定格图）。"""
    with _lock:
        current = _current
        if current is None:
            return
        try:
            if current.get("problem") is None:
                current["problem"] = _capture(task, how, note, current)
                return
            extras: list[dict[str, Any]] = current.setdefault("extra_problems", [])
            if len(extras) >= MAX_EXTRA_PROBLEMS:
                return
            tname = str(getattr(task, "name", "") or "")
            cleaned_note = plain(scrub(note))[:NOTE_CHARS]
            if any(
                ep.get("task") == tname and ep.get("how") == how and ep.get("note") == cleaned_note
                for ep in extras
            ):
                return
            extras.append(
                _capture(
                    task,
                    how,
                    note,
                    current,
                    frame_suffix=f"-f{len(extras) + 2}",
                    include_before=False,
                )
            )
        except Exception as exc:
            logger.error("problem report note failed: %s", exc)


def end(
    task: Any,
    ended: str | None,
    error: str = "",
    ok: bool = True,
    *,
    report: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    global _current
    with _lock:
        current = _current
        _current = None
    if current is None:
        return None
    try:
        return _end(task, current, ended, error, ok, report=report)
    except Exception as exc:
        logger.error("problem report failed: %s", exc)
        return None
    finally:
        with _lock:
            if _current is None:
                _before.clear()


def _problem_row(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    for row in rows:
        if row.get("state") == "fail":
            return row
    for row in rows:
        if row.get("started") and str(row.get("note") or "").startswith("手动停止"):
            return row
    return None


def _end(
    task: Any,
    current: dict[str, Any],
    ended: str | None,
    error: str,
    ok: bool,
    *,
    report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    now = time.time()
    record: dict[str, Any] = {
        "label": current["label"],
        "started": current["started"],
        "finished": now,
        "problem": current.get("problem"),
    }
    extras = list(current.get("extra_problems") or ())
    if extras:
        record["extra_problems"] = extras
    whole = list(current.get("whole") or ())
    if report:
        record["finished"] = float(report.get("finished") or now)
        rows = report.get("rows") or []
        record["counts"] = {
            state: sum(1 for row in rows if row.get("state") == state)
            for state in ("done", "skip", "fail")
        }
        ended = ended if ended in (STOPPED, ERROR) else report.get("ended") or ended
        if record["problem"] is None:
            row = _problem_row(rows)
            if row is not None and ended in PROBLEM_ENDS:
                record["problem"] = _capture(task, "fail", "", current)
                record["problem"]["task"] = str(row.get("name") or "")
                record["problem"]["note"] = plain(str(row.get("note") or ""))
        elif rows:
            row = next(
                (r for r in rows if r.get("name") == record["problem"].get("task")), None
            )
            if row is not None and row.get("note") and not record["problem"].get("note"):
                record["problem"]["note"] = plain(str(row["note"]))
    if ended is None:
        ended = DONE if ok else FAILED
    record["ended"] = ended
    if ended in PROBLEM_ENDS and record["problem"] is None:
        how = {STOPPED: "stop", ERROR: "error"}.get(ended, "fail")
        record["problem"] = _capture(task, how, error, current)
    if record["problem"] is None:
        record["env"] = environment(getattr(task, "executor", None))
        record["logs"] = _logs(current, now)
    _save(record, whole)
    return record


class run_scope:
    """环绕一次任务运行的上下文管理器；外层负责建包落盘，内层子任务共享上下文。"""

    def __init__(self, task: Any, keep: bool = True) -> None:
        self.task = task
        self.keep = keep
        self.outer = False
        self.result: Any = None
        self.ended: str | None = None
        self.report: dict[str, Any] | None = None

    def __enter__(self) -> run_scope:
        self.outer = depth() == 0 and self.keep and _ring is not None
        _depth.value = depth() + 1
        if self.outer:
            _attach()
            begin(self.task)
        elif depth() > 1:
            forget_give_up()
        return self

    def __exit__(self, kind: Any, error: Any, _trace: Any) -> bool:
        _depth.value = max(0, depth() - 1)
        if not self.outer:
            return False
        try:
            from ok.task.exceptions import FinishedException, TaskDisabledException
        except Exception:
            FinishedException = TaskDisabledException = ()  # type: ignore[misc,assignment]

        if FinishedException and kind is not None and issubclass(kind, FinishedException):
            _drop()
            return False
        if TaskDisabledException and kind is not None and issubclass(kind, TaskDisabledException):
            end(self.task, STOPPED, report=self.report)
        elif kind is not None:
            end(self.task, ERROR, str(error or ""), report=self.report)
        else:
            end(self.task, self.ended, ok=self.result is not False, report=self.report)
        return False


def format_record_summary(record: dict[str, Any]) -> str:
    """将问题摘要格式化为可直接复制粘贴的纯文本。"""
    ended = ENDED_TEXT.get(str(record.get("ended") or ""), str(record.get("ended") or ""))
    finished = float(record.get("finished") or 0)
    when = datetime.fromtimestamp(finished, tz=GAME_TZ).strftime("%Y-%m-%d %H:%M:%S") if finished else "-"
    lines = [f"{record.get('label') or '任务'} | {ended} | {when}"]
    problem = record.get("problem") or {}
    env = problem.get("env") or record.get("env") or {}
    env_bits = [
        f"v{env['version']}" if env.get("version") else "",
        f"{env['game_size'][0]}x{env['game_size'][1]}" if env.get("game_size") else "",
        str(env.get("capture_method") or ""),
        str(env.get("window_mode") or ""),
        "分身" if env.get("clone") else "",
    ]
    env_line = " · ".join(bit for bit in env_bits if bit)
    if env_line:
        lines.append(f"环境：{env_line}")
    if problem:
        lines.append(
            f"停在：{problem.get('task') or '-'} / {problem.get('stage') or '-'}"
        )
        if problem.get("note"):
            lines.append(f"原因：{problem['note']}")
        reads = list(problem.get("reads") or ())[-4:]
        if reads:
            lines.append(
                "读到："
                + "；".join(f"{r.get('key')}={r.get('text')}" for r in reads if r.get("key"))
            )
    extras = list(record.get("extra_problems") or ())
    if extras:
        lines.append(f"其余失败（{len(extras)} 项）：")
        for ep in extras:
            ep_frame = f" [{ep['frame']}]" if ep.get("frame") else ""
            lines.append(
                f"  * {ep.get('task') or '-'} / {ep.get('stage') or '-'}：{ep.get('note') or '-'}{ep_frame}"
            )
    logs = (problem.get("logs") or record.get("logs") or [])[-5:]
    for entry in logs:
        cnt = f" (x{entry['count']})" if int(entry.get("count") or 1) > 1 else ""
        lines.append(f"- {entry.get('text', '')}{cnt}")
    return "\n".join(lines)
