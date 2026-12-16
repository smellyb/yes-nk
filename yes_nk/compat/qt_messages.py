"""Record fatal Qt messages before faulthandler and bound repeated diagnostics."""

from __future__ import annotations

import logging

MAX_WARNINGS = 200  # distinct warning texts kept per run; Qt can repeat one forever

_state = {"installed": False, "seen": set(), "crash_file": None}


def _logger():
    try:
        from ok.util.logger import Logger

        return Logger.get_logger("qt")
    except Exception:  # before ok loads, or without it
        return logging.getLogger("qt")


def _where(context) -> str:
    try:
        file, line = getattr(context, "file", None), getattr(context, "line", 0)
        return f" ({file}:{line})" if file else ""
    except Exception:
        return ""


def handle(kind_name: str, text: str, where: str = "") -> None:
    """One Qt message; ``kind_name`` is "fatal", "critical", "warning", …"""
    line = f"Qt {kind_name}: {text}{where}"
    if kind_name == "fatal":
        crash_file = _state["crash_file"]
        if crash_file is not None:
            try:
                crash_file.write(line + "\n")
                crash_file.flush()
            except Exception:
                pass
        _logger().error(line)
        return
    if kind_name not in ("critical", "warning"):
        return
    seen = _state["seen"]
    if (kind_name, text) in seen or len(seen) >= MAX_WARNINGS:
        return
    seen.add((kind_name, text))
    if kind_name == "critical":
        _logger().error(line)
    else:
        _logger().warning(line)


def install(crash_log=None, *, crash_file=None) -> bool:
    """Route Qt's messages; ``crash_file`` is the open faulthandler file."""
    _state["crash_file"] = crash_log if crash_log is not None else crash_file
    if _state["installed"]:
        return True
    try:
        from PySide6.QtCore import QtMsgType, qInstallMessageHandler
    except Exception:
        return False
    names = {
        QtMsgType.QtFatalMsg: "fatal",
        QtMsgType.QtCriticalMsg: "critical",
        QtMsgType.QtWarningMsg: "warning",
    }

    def handler(kind, context, message):
        try:
            handle(names.get(kind, "info"), str(message), _where(context))
        except Exception:
            pass  # a message handler must never raise into Qt

    qInstallMessageHandler(handler)
    _state["installed"] = True
    _state["handler"] = handler  # kept alive for the app's lifetime
    return True
