"""打开客户端自动运行今日剩余日常闭环（对齐 YES-BD2 shell/autorun.py）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from yes_nk.gui.shell import actions, clone_flow, data
from yes_nk.utils import desktop_clone as clone

DELAY_MS = 5000

_active_timer: Any = None
_cancelled: bool = False


def should_start(
    state: Any,
    in_clone: bool | None = None,
    *,
    ignore_enabled: bool = False,
) -> str | None:
    """判断当前是否满足自动运行条件；满足返回 None，否则返回跳过原因标识。"""
    inside = clone.in_clone() if in_clone is None else bool(in_clone)
    if inside:
        return "in_clone"
    if not ignore_enabled and not getattr(state, "autorun_enabled", False):
        return "off"

    use_clone = bool(getattr(state, "autorun_in_clone", False)) and clone_flow.available()
    if not use_clone and data.executor() is None:
        return "no_executor"
    if data.busy():
        return "busy"
    if clone_flow.busy_in_clone():
        return "busy_in_clone"

    toggles = dict(getattr(state, "daily_toggles", None) or {})
    if not data.remaining_tasks(toggles):
        return "nothing_left_today"
    return None


def trigger_autorun(
    controller: Any,
    on_log: Callable[[str], None] | None = None,
    *,
    ignore_enabled: bool = False,
) -> tuple[bool, str]:
    """执行自动运行检查，并在满足条件时启动只跑今日剩余模式。"""
    state = getattr(controller, "state", None)
    if state is None:
        if on_log is not None:
            on_log("[自动运行] 未触发：no_state")
        return False, "no_state"

    reason = should_start(state, ignore_enabled=ignore_enabled)
    if reason is not None:
        if on_log is not None:
            on_log(f"[自动运行] 未触发：{reason}")
        return False, reason

    if getattr(state, "autorun_in_clone", False) and clone_flow.available():
        move_uri = getattr(state, "game_exe_path", "") or None
        ok, msg = clone_flow.open_clone_for_task(
            data.DAILY_TASK_NAME,
            run_mode="incomplete",
            move_uri=move_uri,
        )
        if on_log is not None:
            on_log(f"[自动运行·分身] {msg}")
        return ok, msg

    ok, msg = actions.start(
        data.daily_task(),
        run_mode="incomplete",
        toggles=dict(getattr(state, "daily_toggles", None) or {}),
    )
    if on_log is not None:
        on_log(f"[自动运行] {msg}")
    return ok, msg


def cancel_autorun() -> None:
    """取消尚未触发的自动运行倒计时。"""
    global _active_timer, _cancelled
    _cancelled = True
    if _active_timer is not None:
        try:
            _active_timer.stop()
        except Exception:
            pass
        _active_timer = None


def schedule_autorun(
    parent_qobject: Any,
    controller: Any,
    delay_ms: int = DELAY_MS,
    on_log: Callable[[str], None] | None = None,
    *,
    ignore_enabled: bool = False,
) -> Any:
    """延迟指定毫秒后尝试触发打开自动运行（可由 cancel_autorun 取消）。"""
    global _active_timer, _cancelled
    cancel_autorun()
    state = getattr(controller, "state", None)
    if state is None or should_start(state, ignore_enabled=ignore_enabled) is not None:
        return None
    try:
        from PySide6.QtCore import QTimer
    except ImportError:
        return None

    _cancelled = False
    timer = QTimer(parent_qobject)
    timer.setSingleShot(True)
    timer.setInterval(max(0, int(delay_ms)))

    def _on_timeout() -> None:
        global _active_timer
        _active_timer = None
        if _cancelled:
            return
        trigger_autorun(controller, on_log=on_log, ignore_enabled=ignore_enabled)

    timer.timeout.connect(_on_timeout)
    _active_timer = timer
    timer.start()
    return timer


def schedule_on_open(shell: Any) -> Any:
    """窗口打开后：优先处理定时启动 pending 标记，否则按首页「打开就自动跑」调度。"""
    if clone.in_clone():
        return None
    if shell is None:
        return None

    controller = getattr(shell, "controller", None)
    on_log = getattr(shell, "append_log", None)

    pending = False
    try:
        from yes_nk.utils import scheduled_start

        pending = bool(scheduled_start.take_run_pending())
    except Exception:
        pending = False

    if pending:
        if callable(on_log):
            on_log("[自动运行] 检测到定时启动待执行标记，开始今日剩余日常")
        ok, _msg = trigger_autorun(controller, on_log=on_log, ignore_enabled=True)
        return bool(ok)

    state = getattr(controller, "state", None)
    if state is not None and bool(getattr(state, "autorun_enabled", False)):
        return schedule_autorun(shell, controller, on_log=on_log)
    return None
