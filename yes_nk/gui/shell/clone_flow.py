"""桌面分身跨进程双向闭环（对齐 YES-BD2 shell/clone_flow.py）。

负责主桌面与桌面分身子会话之间的完整闭环：
- 主桌面投递 pending-run.json、读取 clone-status.json 实时进度与报表、发送 clone-control.txt 控制指令；
- 分身内部定时轮询 pending-run.json 自动接单开跑、每秒发布 clone-status.json、消费远程 pause/resume/stop；
- 250ms 发布分身实时画面 JPEG 到 clone-live.jpg，并把分身内通知/呼救透传到主桌面；
- 驱动分身内的开机自启清理与远控软件清理，以及主桌面全局热键的前台归属判断。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from yes_nk import __version__
from yes_nk.gui.shell import data
from yes_nk.tasks import run_report
from yes_nk.utils import desktop_clone as clone
from yes_nk.utils import player_call

logger = logging.getLogger(__name__)

FRESH_SECONDS = 5.0
JOB_MAX_AGE_SECONDS = 600.0

LIVE_WIDTH = 960
LIVE_INTERVAL_MS = 250
LIVE_FRAME_AGE = 0.3
OWN_CAPTURE_GAP = 0.5

NOTICE_KEEP_SECONDS = 300.0
NOTICE_MAX = 5
NOTICE_CHECK_MS = 1000
STARTUP_SWEEP_MS = 5000

_notices: list[dict[str, Any]] = []
_notices_lock = threading.Lock()
_notices_hooked = {"on": False}

_notice_watch: dict[str, Any] = {"timer": None, "since": None}
_startup_pause_timer: Any = None
_loop_timers: list[Any] = []

_last_live: dict[str, Any] = {"running": False, "frame": None, "own_at": 0.0}


def _tr(text: str) -> str:
    try:
        from yes_nk.gui.shell.widgets import t

        return t(text)
    except Exception:
        return str(text)


class RemoteTask:
    """分身内正在运行任务的远程代理，供主桌面 UI 统一渲染。"""

    def __init__(self, status: dict[str, Any]) -> None:
        self.status = dict(status)
        self.name: str = str(status.get("task") or "")
        self.paused: bool = bool(status.get("paused", False))
        self.waiting: bool = bool(status.get("waiting", False))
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


def _want_record_frames() -> bool:
    from yes_nk.utils import frame_recorder

    return bool(frame_recorder.is_active() or frame_recorder.configured_enabled())


def hand_to_clone(task: Any, run_mode: str | None = None) -> bool:
    """若桌面分身内已有工具运行中，直接写入 pending-run.json 移交执行。"""
    if task is None or clone.in_clone() or not clone.tool_running_in_clone():
        return False
    clone.request_job(
        str(getattr(task, "name", "") or data.DAILY_TASK_NAME),
        run_mode,
        record_frames=_want_record_frames(),
    )
    return True


def open_clone_for_task(
    task_name: str,
    run_mode: str | None = None,
    debug: bool = False,
    move_uri: str | None = None,
    record_frames: bool | None = None,
) -> tuple[bool, str]:
    """为指定任务投递工单并拉起（或复用）桌面分身窗口。"""
    if clone.in_clone():
        return False, "当前已在桌面分身内"

    rec = _want_record_frames() if record_frames is None else bool(record_frames)

    if clone.viewer_running() and clone.tool_running_in_clone():
        clone.request_job(task_name, run_mode, record_frames=rec)
        return True, "已将任务交给运行中的桌面分身"

    clone.request_job(task_name, run_mode, record_frames=rec)
    opened = clone.open_viewer(
        launch_tool=True,
        debug=debug,
        move_uri=move_uri,
        record_frames=rec,
    )
    if opened:
        return True, (
            "已打开桌面分身并投递任务，分身内会优先启动 WeGame（若尚未自动登录请先在分身内登录 WeGame，登录后会自动打开游戏并同步进度）。"
        )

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


def log_remote_press(command: str, source: Any) -> None:
    """记录谁发出了远程暂停 / 继续 / 停止指令（按钮、托盘、热键或 HUD）。"""
    label = source if isinstance(source, str) else "button"
    logger.info(f"clone: {command} sent to the 桌面分身 ({label})")


# ----------------------------------------------------------- status payloads


def _task_log(current: Any, report: dict[str, Any] | None) -> str:
    if isinstance(report, dict):
        entries = report.get("logs")
        if isinstance(entries, list) and entries:
            newest = entries[-1]
            text = (
                str(newest.get("text") or "") if isinstance(newest, dict) else str(newest)
            ).strip()
            if text:
                return text
    if current is None:
        return ""
    info = getattr(current, "info", None)
    if isinstance(info, dict):
        text = str(info.get("Log") or "").strip()
        if text:
            return text
    for attr in ("log_text", "last_log", "log"):
        value = getattr(current, attr, None)
        if callable(value):
            try:
                value = value()
            except Exception:
                value = None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def build_status_payload() -> dict[str, Any]:
    """在分身内收集当前执行状态与实时报表，用于写入 clone-status.json。"""
    report = run_report.active()
    current = data.current_task() if data.busy() else None
    wait_stage = ""
    if current is None and report is None:
        try:
            from yes_nk.compat import wegame_guard

            wait_stage = wegame_guard.current_wait_stage()
        except Exception:
            wait_stage = ""

    task_name = str(
        getattr(current, "name", "")
        or (report.get("label") if report else "")
        or (data.DAILY_TASK_NAME if wait_stage else "")
        or ""
    )
    stage = str(
        getattr(current, "current_subtask_name", "")
        or (report.get("current") if report else "")
        or wait_stage
        or ""
    )
    running = current is not None or report is not None or bool(wait_stage)
    return {
        "at": time.time(),
        "version": __version__,
        "running": running,
        "report": report,
        "task": task_name,
        "paused": bool(getattr(current, "paused", False)) if current is not None else False,
        "waiting": bool(getattr(current, "waiting_for_player", False))
        if current is not None
        else False,
        "started": getattr(current, "start_time", None) if current is not None else None,
        "stage": stage,
        "log": _task_log(current, report),
        "notices": recent_notices(),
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
    _last_live["running"] = bool(payload.get("running"))
    try:
        _hook_notices()
    except Exception:
        pass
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

    from yes_nk.utils import frame_recorder

    want_rec = job.get("record_frames")
    if want_rec is None:
        want_rec = frame_recorder.configured_enabled()
    if want_rec and not frame_recorder.is_active():
        frame_recorder.start_recording(frame_recorder.default_record_dir())
    elif want_rec is False and frame_recorder.is_active() and not frame_recorder.configured_enabled():
        frame_recorder.stop_recording()

    return actions.start(task, run_mode=job.get("run_mode"))


# ------------------------------------------------------------ notices from clone


def remember_notice(
    message: Any,
    title: Any = None,
    error: bool = False,
    tray: bool = False,
    *_rest: Any,
) -> None:
    """在分身内记录任务通过 communicate.notification 发出的托盘通知。"""
    if not tray or not str(message or "").strip():
        return
    with _notices_lock:
        now = time.time()
        if _notices and now <= _notices[-1]["at"]:
            now = float(_notices[-1]["at"]) + 0.001
        _notices.append(
            {
                "at": now,
                "message": str(message),
                "title": str(title or ""),
                "error": bool(error),
            }
        )
        del _notices[:-NOTICE_MAX]


def recent_notices(now: float | None = None) -> list[dict[str, Any]]:
    """最近 ``NOTICE_KEEP_SECONDS`` 秒内保存的分身通知。"""
    moment = time.time() if now is None else float(now)
    with _notices_lock:
        return [dict(n) for n in _notices if moment - float(n["at"]) < NOTICE_KEEP_SECONDS]


def _hook_notices() -> None:
    """把 ok-script 的全局通知信号接到分身通知缓存（幂等）。"""
    if _notices_hooked["on"]:
        return
    try:
        from ok.core.events import communicate

        connect = getattr(communicate.notification, "connect", None)
        if callable(connect):
            connect(remember_notice)
            _notices_hooked["on"] = True
    except Exception as exc:
        logger.debug(f"clone: notices not hooked ({exc})")


def new_notices(status: dict[str, Any] | None, since: float) -> list[dict[str, Any]]:
    """状态快照中时间晚于 ``since`` 的通知，按时间从旧到新排序。"""
    found: list[dict[str, Any]] = []
    raw = (status or {}).get("notices") if isinstance(status, dict) else None
    for notice in raw or []:
        if not isinstance(notice, dict):
            continue
        try:
            at = float(notice.get("at", 0.0))
        except (TypeError, ValueError):
            continue
        if at > since and str(notice.get("message") or "").strip():
            found.append(notice)
    return sorted(found, key=lambda item: float(item.get("at", 0.0)))


def relay_notices(window: Any) -> int:
    """主桌面：把分身内新产生的通知展示到这里（吐司 + 「需要你」提示音/卡片）。"""
    if clone.in_clone():
        return 0
    since = _notice_watch.get("since")
    if since is None:
        since = 0.0
    shown = 0
    try:
        status = clone.read_status(FRESH_SECONDS)
    except Exception:
        status = None
    for notice in new_notices(status, float(since)):
        try:
            at = float(notice.get("at", 0.0))
        except (TypeError, ValueError):
            at = 0.0
        _notice_watch["since"] = max(float(_notice_watch.get("since") or 0.0), at)
        text = str(notice.get("message") or "")
        logger.info(f"clone: notice from the 桌面分身 shown here: {text}")
        is_call = player_call.is_call(notice.get("title"))
        if window is not None:
            show = getattr(window, "show_notification", None)
            if callable(show):
                if is_call:
                    title = f"{_tr('桌面分身')} · {_tr(player_call.CALL_TITLE)}"
                else:
                    title = str(notice.get("title") or _tr("桌面分身"))
                try:
                    show(
                        text,
                        title,
                        error=bool(notice.get("error")),
                        tray=True,
                    )
                except TypeError:
                    try:
                        show(text, title)
                    except Exception:
                        pass
                except Exception:
                    pass
        if is_call:
            calls = None
            try:
                from yes_nk.gui.shell import player_call_card

                calls = getattr(player_call_card, "_calls", {}).get("calls")
            except Exception:
                calls = None
            if calls is not None:
                # 避免 Calls.call 重复播放提示音；由下面统一播放一次。
                try:
                    if hasattr(calls, "_clock"):
                        calls.rang_at = calls._clock()
                    else:
                        calls.rang_at = time.monotonic()
                except Exception:
                    pass
            try:
                player_call.play_sound()
            except Exception:
                pass
            try:
                from yes_nk.gui.shell import player_call_card

                player_call_card.call_from_clone(text)
            except Exception:
                pass
        shown += 1
    return shown


def watch_clone_notices(window: Any) -> Any:
    """主桌面：每秒轮询分身状态并透传新通知（返回 QTimer 或 None）。"""
    if clone.in_clone():
        return None
    try:
        from PySide6.QtCore import QObject, QTimer
    except ImportError:
        return None
    from yes_nk.gui.shell.safe import guarded

    existing = _notice_watch.get("timer")
    if existing is not None:
        try:
            import shiboken6

            valid = bool(shiboken6.isValid(existing))
        except Exception:
            valid = True
        if valid:
            try:
                if existing.isActive() and existing.parent() is window:
                    return existing
            except Exception:
                pass
            try:
                existing.stop()
                existing.deleteLater()
            except Exception:
                pass

    _notice_watch["since"] = time.time()
    parent = window if isinstance(window, QObject) else None
    timer = QTimer(parent)
    timer.timeout.connect(guarded("clone notices", lambda: relay_notices(window)))
    timer.start(NOTICE_CHECK_MS)
    _notice_watch["timer"] = timer
    return timer


# ------------------------------------------------------- notification / sweeps


def _restore_paused_startup() -> None:
    fn = getattr(clone, "restore_paused_startup_when_done", None)
    if not callable(fn):
        return
    try:
        from yes_nk.utils import test_run

        if (
            test_run.active()
            and getattr(fn, "__module__", "") == "yes_nk.utils.desktop_clone"
        ):
            return
    except Exception:
        pass
    try:
        restored = fn()
    except Exception:
        return
    if restored:
        logger.info(f"clone: startup programs put back after the sign-in {restored}")


def watch_paused_startup(parent: Any) -> Any:
    """定期把分身登录期间暂停的开机自启项还原（含分身内与主桌面）。"""
    global _startup_pause_timer
    try:
        from PySide6.QtCore import QObject, QTimer
    except ImportError:
        return None
    from yes_nk.gui.shell.safe import guarded

    existing = _startup_pause_timer
    if existing is not None:
        try:
            import shiboken6

            valid = bool(shiboken6.isValid(existing))
        except Exception:
            valid = True
        if valid:
            try:
                if existing.isActive() and existing.parent() is parent:
                    return existing
            except Exception:
                pass
            try:
                existing.stop()
                existing.deleteLater()
            except Exception:
                pass

    guarded("clone startup pause", _restore_paused_startup)()
    timer = QTimer(parent if isinstance(parent, QObject) else None)
    timer.timeout.connect(guarded("clone startup pause", _restore_paused_startup))
    timer.start(STARTUP_SWEEP_MS)
    _startup_pause_timer = timer
    return timer


def _call_system_sweep(name: str) -> list[str]:
    """调用桌面分身的系统清理函数；在单测进程里跳过真实函数避免误伤本机程序。"""
    fn = getattr(clone, name, None)
    if not callable(fn):
        return []
    try:
        from yes_nk.utils import test_run

        if (
            test_run.active()
            and getattr(fn, "__module__", "") == "yes_nk.utils.desktop_clone"
        ):
            return []
    except Exception:
        pass
    try:
        result = fn()
    except Exception:
        return []
    return list(result) if isinstance(result, (list, tuple, set)) else []


def _close_startup_programs() -> None:
    closed = _call_system_sweep("close_startup_programs")
    if closed:
        logger.info(f"clone: closed startup programs {closed}")


def _close_remote_tools() -> None:
    left: list[str] = []
    closed = _call_system_sweep("close_remote_tools")
    if closed:
        logger.info(f"clone: closed remote-control programs in the clone {closed}")
    _ = left


# --------------------------------------------------------------- live picture


def _capture_live_frame() -> Any:
    """获取当前正在运行任务的最新帧；无近期帧时自行抓取一次（限频）。"""
    frame = None
    try:
        from yes_nk.gui.live_screenshot import _recent_executor_frame

        frame = _recent_executor_frame(LIVE_FRAME_AGE)
    except Exception:
        frame = None
    if frame is not None:
        return frame

    # 兼容部分 fake/旧执行器直接挂载 frame 帧缓存的场景。
    try:
        executor = data.executor()
        if executor is not None:
            last = float(getattr(executor, "_last_frame_time", 0) or 0)
            fresh = last <= 0 or (time.time() - last) <= max(LIVE_FRAME_AGE, 1.0)
            if fresh:
                for attr in ("frame", "_frame"):
                    candidate = getattr(executor, attr, None)
                    if candidate is not None and hasattr(candidate, "shape"):
                        return candidate
    except Exception:
        pass

    now = time.time()
    if now - float(_last_live.get("own_at", 0.0)) < OWN_CAPTURE_GAP:
        return None
    _last_live["own_at"] = now
    try:
        method = getattr(data.device_manager(), "capture_method", None)
        if method is None:
            return None
        connected = getattr(method, "connected", None)
        if callable(connected):
            try:
                if not connected():
                    return None
            except Exception:
                return None
        elif connected is False:
            return None
        getter = getattr(method, "get_frame", None)
        if not callable(getter):
            return None
        return getter()
    except Exception:
        return None


def _running_now() -> bool:
    try:
        if run_report.active() is not None:
            return True
    except Exception:
        pass
    try:
        if data.busy():
            return True
    except Exception:
        pass
    return bool(_last_live.get("running"))


def publish_live_frame() -> bool:
    """分身内：将当前画面缩放到 <=960px 宽并按 JPEG q80 写入 clone-live.jpg。"""
    if not _running_now():
        return False
    frame = _capture_live_frame()
    if frame is None or frame is _last_live.get("frame"):
        return False
    try:
        height, width = int(frame.shape[0]), int(frame.shape[1])
    except Exception:
        return False
    if width <= 0 or height <= 0:
        return False
    try:
        import cv2

        out = frame
        if width > LIVE_WIDTH:
            out = cv2.resize(
                frame,
                (LIVE_WIDTH, max(1, round(height * LIVE_WIDTH / width))),
            )
        ok, encoded = cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, 80])
    except Exception:
        return False
    if not ok:
        return False
    _last_live["frame"] = frame
    try:
        clone.write_live(encoded.tobytes())
    except OSError:
        # 主桌面可能正在读旧图；下一拍再写。
        _last_live["frame"] = None
        return False
    except Exception:
        _last_live["frame"] = None
        return False
    return True


_publish_live = publish_live_frame


# --------------------------------------------------------------- front guard


def front_is_ours() -> bool:
    """当前前台窗口是否属于本工具或桌面分身 Viewer。

    分身内跑任务时主桌面可自由使用其它程序，全局暂停/停止键只在工具或
    分身窗口处于前台时生效，避免在浏览器/聊天窗口误暂停挂机。
    """
    try:
        import os

        import psutil
        import win32gui
        import win32process

        front = win32gui.GetForegroundWindow()
        if not front:
            return False
        _thread, pid = win32process.GetWindowThreadProcessId(front)
        if pid == os.getpid():
            return True
        name = psutil.Process(pid).name().lower()
        viewer_name = getattr(getattr(clone, "VIEWER", None), "name", "")
        return bool(viewer_name) and name == str(viewer_name).lower()
    except Exception:
        return True


# --------------------------------------------------------------- clone loops


def _stop_old_loops() -> None:
    global _loop_timers
    for timer in _loop_timers:
        try:
            timer.stop()
        except Exception:
            pass
    _loop_timers = []


def start_clone_loops(parent_qobject: Any = None) -> list[Any]:
    """在分身内且 PySide6 可用时启动状态发布、任务轮询、实时画面与清理定时器。"""
    if not clone.in_clone():
        return []
    try:
        from PySide6.QtCore import QTimer
    except ImportError:
        return []

    _stop_old_loops()
    _hook_notices()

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

    def _safe_live() -> None:
        try:
            publish_live_frame()
        except Exception:
            pass

    def _safe_sweep() -> None:
        try:
            _close_startup_programs()
        except Exception:
            pass
        try:
            _close_remote_tools()
        except Exception:
            pass

    status_timer = QTimer(parent_qobject)
    status_timer.setInterval(1000)
    status_timer.timeout.connect(_safe_publish)

    job_timer = QTimer(parent_qobject)
    job_timer.setInterval(2000)
    job_timer.timeout.connect(_safe_poll)

    live_timer = QTimer(parent_qobject)
    live_timer.setInterval(LIVE_INTERVAL_MS)
    live_timer.timeout.connect(_safe_live)

    sweep_timer = QTimer(parent_qobject)
    sweep_timer.setInterval(STARTUP_SWEEP_MS)
    sweep_timer.timeout.connect(_safe_sweep)

    _safe_poll()
    _safe_publish()
    _safe_sweep()

    status_timer.start()
    job_timer.start()
    live_timer.start()
    sweep_timer.start()

    global _loop_timers
    _loop_timers = [status_timer, job_timer, live_timer, sweep_timer]
    return list(_loop_timers)


def run_pending_job_soon(parent_qobject: Any = None) -> list[Any]:
    """分身内兼容接口：拉起任务轮询/状态发布/实时画面循环。"""
    if not clone.in_clone():
        return []
    return start_clone_loops(parent_qobject)
