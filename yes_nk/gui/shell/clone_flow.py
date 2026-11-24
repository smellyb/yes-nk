"""桌面分身跨进程双向闭环（对齐 YES-BD2 shell/clone_flow.py）。

负责主桌面与桌面分身子会话之间的完整闭环：
- 主桌面投递 pending-run.json、读取 clone-status.json 实时进度与报表、发送 clone-control.txt 控制指令；
- 分身内部定时轮询 pending-run.json 自动接单开跑、每秒发布 clone-status.json、消费远程 pause/resume/stop。
"""

from __future__ import annotations

import time
from typing import Any

from yes_nk import __version__
from yes_nk.gui.shell import data
from yes_nk.tasks import run_report
from yes_nk.utils import desktop_clone as clone

FRESH_SECONDS = 5.0
JOB_MAX_AGE_SECONDS = 600.0


class RemoteTask:
    """分身内正在运行任务的远程代理，供主桌面 UI 统一渲染。"""

    def __init__(self, status: dict[str, Any]) -> None:
        self.status = dict(status)
        self.name: str = str(status.get("task") or "")
        self.paused: bool = bool(status.get("paused", False))
        self.start_time: Any = status.get("started")
        self.stage: str = str(status.get("stage") or "")
        self.report: dict[str, Any] | None = status.get("report")
        self.remote: bool = True


def available() -> bool:
    """当前环境是否允许从主桌面发起桌面分身。"""
    return clone.supported() and not clone.in_clone()


def remote_task(fresh_seconds: float = FRESH_SECONDS) -> RemoteTask | None:
    """在主桌面读取分身内正在运行的任务；无运行或心跳超时返回 None。"""
    if clone.in_clone():
        return None
    status = clone.read_status(max_age=fresh_seconds)
    if not status or not status.get("running"):
        return None
    return RemoteTask(status)


def busy_in_clone() -> bool:
    return remote_task() is not None


def active_run() -> tuple[dict[str, Any] | None, Any]:
    """返回当前活动运行态：(report, task)，优先本地，其次分身远程任务。"""
    local_report = run_report.active()
    local_task = data.current_task() if data.busy() else None
    if local_report is not None or local_task is not None:
        return local_report, local_task

    remote = remote_task()
    if remote is not None:
        return remote.report, remote
    return None, None


def hand_to_clone(task: Any, run_mode: str | None = None) -> bool:
    """若桌面分身内已有工具运行中，直接写入 pending-run.json 移交执行。"""
    if task is None or clone.in_clone() or not clone.tool_running_in_clone():
        return False
    clone.request_job(str(getattr(task, "name", "") or data.DAILY_TASK_NAME), run_mode)
    return True


def open_clone_for_task(
    task_name: str,
    run_mode: str | None = None,
    debug: bool = False,
    move_uri: str | None = None,
) -> tuple[bool, str]:
    """为指定任务投递工单并拉起（或复用）桌面分身窗口。"""
    if clone.in_clone():
        return False, "当前已在桌面分身内"

    if clone.viewer_running() and clone.tool_running_in_clone():
        clone.request_job(task_name, run_mode)
        return True, "已将任务交给运行中的桌面分身"

    clone.request_job(task_name, run_mode)
    opened = clone.open_viewer(launch_tool=True, debug=debug, move_uri=move_uri)
    if opened:
        return True, "已打开桌面分身并投递任务，进度将实时同步到主桌面"

    clone.clear_job()
    why = clone.open_failure.get("why", "blocked")
    if why == "declined":
        return False, "未在 Windows 管理员确认框中点击「是」，已取消打开桌面分身。"
    return (
        False,
        f"无法启动 CloneDesktop.exe（可能被杀毒软件拦截），请将 {clone.DATA_DIR} 加入信任区后重试。",
    )


def remote_control(command: str) -> None:
    clone.send_control(command)


def build_status_payload() -> dict[str, Any]:
    """在分身内收集当前执行状态与实时报表，用于写入 clone-status.json。"""
    report = run_report.active()
    current = data.current_task() if data.busy() else None
    task_name = str(
        getattr(current, "name", "") or (report.get("label") if report else "") or ""
    )
    stage = str(
        getattr(current, "current_subtask_name", "")
        or (report.get("current") if report else "")
        or ""
    )
    running = current is not None or report is not None
    return {
        "at": time.time(),
        "version": __version__,
        "running": running,
        "report": report,
        "task": task_name,
        "paused": bool(getattr(current, "paused", False)) if current is not None else False,
        "started": getattr(current, "start_time", None) if current is not None else None,
        "stage": stage,
    }


def apply_control() -> str | None:
    """在分身内消费主桌面下发的 pause / resume / stop 指令。"""
    from yes_nk.gui.shell import actions

    cmd = clone.take_control()
    if cmd is None:
        return None

    current = data.current_task() if data.busy() else None
    if current is None:
        if cmd == "stop":
            queued = next(
                (t for t in data.onetime_tasks() if getattr(t, "enabled", False)),
                None,
            )
            if queued is not None:
                actions.stop(queued)
                return "stop"
        return None

    if cmd == "stop":
        actions.stop(current)
        return "stop"
    if cmd == "pause":
        if not getattr(current, "paused", False) and hasattr(current, "pause"):
            current.pause()
        return "pause"
    if cmd == "resume":
        if getattr(current, "paused", False) and hasattr(current, "unpause"):
            current.unpause()
        return "resume"
    return None


def publish_status() -> dict[str, Any]:
    """在分身内处理控制指令并向 clone-status.json 发布最新状态快照。"""
    apply_control()
    payload = build_status_payload()
    clone.write_status(payload)
    return payload


def poll_pending_job(max_age: float = JOB_MAX_AGE_SECONDS) -> tuple[bool, str]:
    """在分身内轮询并消费 pending-run.json，自动拉起对应任务。"""
    from yes_nk.gui.shell import actions

    if data.busy():
        return False, "busy"

    job = clone.take_job(max_age=max_age)
    if job is None:
        return False, "none"

    task_name = str(job.get("task") or data.DAILY_TASK_NAME)
    task = data.task_by_name(task_name) or data.daily_task()
    if task is None:
        return False, "no_task"

    return actions.start(task, run_mode=job.get("run_mode"))


def start_clone_loops(parent_qobject: Any = None) -> list[Any]:
    """在分身内且 PySide6 可用时启动状态发布与任务轮询定时器。"""
    if not clone.in_clone():
        return []
    try:
        from PySide6.QtCore import QTimer
    except ImportError:
        return []

    def _safe_poll() -> None:
        try:
            poll_pending_job()
        except Exception:
            pass

    def _safe_publish() -> None:
        try:
            publish_status()
        except Exception:
            pass

    status_timer = QTimer(parent_qobject)
    status_timer.setInterval(1000)
    status_timer.timeout.connect(_safe_publish)

    job_timer = QTimer(parent_qobject)
    job_timer.setInterval(2000)
    job_timer.timeout.connect(_safe_poll)

    _safe_poll()
    _safe_publish()

    status_timer.start()
    job_timer.start()
    return [status_timer, job_timer]
