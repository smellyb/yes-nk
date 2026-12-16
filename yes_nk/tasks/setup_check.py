"""任务开跑前环境与账号检查（对齐 YES-BD2 tasks/setup_check.py）。

职责：
1. ``accounts_stop(task)``：当 ``accounts.unreadable()`` 返回损坏或被占用时写 ``NOT_STARTED_KEY`` 并阻断运行；
2. ``look(task)``：抓帧执行 ``colour_check.check_settled``（每 600 秒最多告警一次，不阻断）、
   记录运行中的 ``fps_tools``（不阻断），并在登录界面识别到当前 ``maintenance_notice`` 维护窗口时返回中止提示；
3. ``started_alone(task)``：判断当前任务是否为玩家直接发起的单任务运行。
"""

from __future__ import annotations

from datetime import datetime
import logging
import time
from typing import Any

from yes_nk.tasks.run_history import NOT_STARTED_KEY
from yes_nk.utils import accounts, colour_check, fps_tools, maintenance_notice
from yes_nk.utils.game_day import GAME_TZ
from yes_nk.utils.stop_exc import reraise_if_stopping

logger = logging.getLogger(__name__)

COLOUR_KEY = "画面颜色"
COLOUR_MESSAGE = (
    "画面颜色和游戏原本的差很多，可能开着 HDR 或显卡的颜色滤镜，有些判断可能不准。"
    "建议关掉后再跑，这次照常执行。"
)
NOTIFY_GAP_SECONDS = 600.0

ACCOUNTS_TEXTS: dict[str, tuple[str, str]] = {
    accounts.BROKEN: (
        "账号清单文件坏了，工具分不出现在是哪个账号，为免把进度记到别的账号，这次没有开始跑。"
        "坏的文件已另存为 configs/accounts.json.corrupt。请删掉 configs/accounts.json；"
        "有其他账号的话，到账号页加回来并切到当前游戏账号，再按开始。",
        "账号清单文件坏了，分不出是哪个账号。删掉 configs/accounts.json 后再按开始。",
    ),
    accounts.BUSY: (
        "账号清单文件暂时打不开（可能被防毒软件或另一进程占用），工具分不出现在是哪个账号，"
        "这次没有开始跑。请稍后再按开始。",
        "账号清单文件暂时打不开，稍后再按开始。",
    ),
}

_last_colour_notice = {"at": 0.0}


def reset() -> None:
    """重置节流状态（主要用于单元测试）。"""
    _last_colour_notice["at"] = 0.0


def started_alone(task: Any) -> bool:
    """判断任务是否为玩家直接点击运行的顶层任务（非 DailyTask 子流水线）。"""
    executor = getattr(task, "executor", None)
    return executor is not None and getattr(executor, "current_task", None) is task


def _remind(task: Any, text: str, notify: bool = True) -> None:
    info_set = getattr(task, "info_set", None)
    if callable(info_set):
        try:
            info_set("开跑前检查", text)
        except Exception:
            pass
    warn = getattr(task, "log_warning", None)
    if callable(warn):
        try:
            warn(text, notify=notify)
        except TypeError:
            warn(text)


def _colour_notify(now: float) -> bool:
    last = _last_colour_notice["at"]
    if last and now - last < NOTIFY_GAP_SECONDS:
        return False
    _last_colour_notice["at"] = now
    return True


def _capture_next(task: Any) -> Any:
    for method_name in ("next_frame", "capture_frame"):
        fn = getattr(task, method_name, None)
        if callable(fn):
            try:
                frame = fn()
                if frame is not None:
                    return frame
            except Exception:
                reraise_if_stopping()
    return None


def _sleep_fn(task: Any):
    fn = getattr(task, "sleep", None)
    if callable(fn):
        return fn
    return lambda _sec: None


def _check_colours(task: Any, frame: Any, now: float) -> None:
    check = colour_check.check_settled(
        frame,
        lambda: _capture_next(task),
        _sleep_fn(task),
    )
    if check.distance is None and not check.issue:
        return
    colour_check.remember(check)
    info_set = getattr(task, "info_set", None)
    if callable(info_set):
        try:
            info_set(COLOUR_KEY, check.detail)
        except Exception:
            pass
    if check.distorted or check.degraded:
        _remind(task, COLOUR_MESSAGE, notify=_colour_notify(now))


def _check_fps_tools(task: Any) -> None:
    tools = fps_tools.running()
    if not tools:
        return
    joined = fps_tools.joined(tools)
    info_set = getattr(task, "info_set", None)
    if callable(info_set):
        try:
            info_set("FPS工具", joined)
        except Exception:
            pass
    log_info = getattr(task, "log_info", None)
    if callable(log_info):
        log_info(f"开跑前检查：检测到运行中的 FPS/叠加层工具（{joined}）")


def _check_maintenance(task: Any, frame: Any, wall_now: float | None = None) -> str:
    ocr_fn = getattr(task, "ocr", None)
    if not callable(ocr_fn) or frame is None:
        return ""
    try:
        boxes = ocr_fn(frame=frame) or []
    except Exception:
        reraise_if_stopping()
        return ""
    text = " ".join(str(getattr(box, "name", box) or "") for box in boxes).strip()
    if not text:
        return ""
    moment = datetime.fromtimestamp(
        time.time() if wall_now is None else float(wall_now), tz=GAME_TZ
    )
    notice = maintenance_notice.read(text, moment)
    if notice is None or not notice.now_in(moment):
        return ""
    msg = maintenance_notice.message(notice, closed=False)
    _remind(task, msg, notify=True)
    return msg


def accounts_stop(task: Any) -> str:
    """账号清单无法读取时阻断运行，并返回短提示；正常返回空串。"""
    problem = accounts.unreadable()
    if not problem:
        return ""
    message, notice = ACCOUNTS_TEXTS.get(
        problem,
        ("账号清单文件无法读取，请检查 configs/accounts.json。", "账号清单文件无法读取。"),
    )
    _remind(task, message)
    info_set = getattr(task, "info_set", None)
    if callable(info_set):
        try:
            info_set(NOT_STARTED_KEY, notice)
        except Exception:
            pass
    return notice


def look(task: Any, now: float | None = None, wall_now: float | None = None) -> str:
    """开跑前环境自检：维护公告返回阻断文案，其余异常/提醒仅提示不阻断。"""
    now = time.monotonic() if now is None else float(now)
    try:
        _check_fps_tools(task)
        frame = _capture_next(task)
        if frame is None:
            return ""
        _check_colours(task, frame, now)
        maint_msg = _check_maintenance(task, frame, wall_now=wall_now)
        if maint_msg:
            return maint_msg
    except Exception as exc:
        reraise_if_stopping()
        logger.warning(f"setup check failed: {exc}")
    return ""


__all__ = [
    "ACCOUNTS_TEXTS",
    "COLOUR_KEY",
    "COLOUR_MESSAGE",
    "NOTIFY_GAP_SECONDS",
    "accounts_stop",
    "look",
    "reset",
    "started_alone",
]
