"""Every failure says why.

Many tasks end a failed step with 「<task>：<step>失败。」.  That names the
step but not what went wrong.  When such a run returns False, ``ensure``
adds the reason before the 问题摘要 keeps the moment.  The reason is the one
the task noted (``task._why``), else its last log line of this run, which
says what it waited for or read.  The 状态 line, the 当前阶段 the summary
shows as 「停在」 and the 结算 page's note then all carry it.
"""

from __future__ import annotations

import logging
import re
import threading

from yes_nk.tasks import problem_report

# Nothing written at all: the frame in the summary is all there is.
NO_REASON = "原因没有记录到，请看摘要里的游戏画面"
REASON_LIMIT = 60
# Going home after the failure is not why it failed.
_AFTER_FAILURE = ("恢复大厅", "恢复主页", "返回大厅", "失败后")
# Lines that never explain a failure: an OCR re-read, the fixed-wait tally,
# steps/reads, retry notes.
_HOUSEKEEPING = re.compile(
    r"^(OCR .*第一次没读到|固定等待共|读到 |步骤 |第 \d+/\d+ 次尝试回到大厅)"
)
_EMPTY_STATUS = {"", "-", "启动", "开始", "运行中"}
_PUNCTUATION = "：:。.，, "

CATEGORIES = (
    "点击死循环",
    "维护",
    "游戏闪退",
    "账号/WeGame",
    "回大厅失败",
    "识别失败",
    "网络/重连",
    "卡死/无响应",
    "其他",
)


def _strip_name(text: str, name: str) -> str:
    text = str(text or "").strip()
    if name and text.startswith(name):
        text = text[len(name):].lstrip(_PUNCTUATION)
    return text


def started_only(text: str, name: str = "") -> bool:
    """「启动邮箱一键领取」 or 「启动」/「-」: no step and no reason in it."""
    text = str(text or "").strip().rstrip(_PUNCTUATION)
    text = _strip_name(text, name)
    if name and text.endswith(name):
        text = text[: -len(name)]
    return text.strip(_PUNCTUATION) in _EMPTY_STATUS


def has_reason(status: str, name: str = "") -> bool:
    """「打开邮箱失败：等了15秒…」 has one; 「打开邮箱失败。」 does not."""
    text = _strip_name(status, name).rstrip(_PUNCTUATION)
    for word in ("失败", "部分流程未完成"):
        if word not in text:
            continue
        after = text.rsplit(word, 1)[1].strip(_PUNCTUATION)
        if re.search(r"[一-鿿A-Za-z0-9]", after):
            return True
    return False


def _cause_line(task, since: float, status: str) -> str:
    """The task's last log line of this run that is not the failure line itself."""
    name = str(getattr(task, "name", "") or "")
    plain_status = _strip_name(status, name).rstrip(_PUNCTUATION)
    try:
        lines = problem_report.recent_lines(since, threading.get_ident())
    except Exception:
        lines = []
    for _at, _level, text in reversed(lines):
        line = _strip_name(text, name).rstrip(_PUNCTUATION)
        if not line or line.startswith(_AFTER_FAILURE) or _HOUSEKEEPING.match(line):
            continue
        if plain_status and (line == plain_status or line.startswith(plain_status)):
            continue
        return line
    return ""


def reason_for(task, since: float, status: str) -> str:
    why = str(getattr(task, "_why", "") or "").strip().rstrip(_PUNCTUATION)
    if why:
        return why[:REASON_LIMIT]
    line = _cause_line(task, since, status)
    return line[:REASON_LIMIT] if line else NO_REASON


def _snapshot(task) -> dict:
    getter = getattr(task, "info_snapshot", None)
    if callable(getter):
        try:
            snapshot = getter()
            if isinstance(snapshot, dict):
                return snapshot
        except Exception:
            pass
    info = getattr(task, "info", None)
    return dict(info) if isinstance(info, dict) else {}


def _set_info(task, key: str, value) -> None:
    setter = getattr(task, "info_set", None)
    if callable(setter):
        setter(key, value)
        return
    info = getattr(task, "info", None)
    if isinstance(info, dict):
        info[str(key)] = value


def ensure(task, since: float, status_before: str | None = None) -> str:
    """Give a failed run's 状态 a reason; return the failure text, without the name."""
    try:
        return _ensure(task, since, status_before)
    except Exception:
        logging.getLogger(__name__).exception("失败原因整理出错")
        return ""


def _ensure(task, since: float, status_before: str | None) -> str:
    name = str(getattr(task, "name", "") or "")
    status = str(_snapshot(task).get("状态") or "").strip()
    if status_before is not None and status == str(status_before or "").strip():
        status = ""
    plain_status = _strip_name(status, name).rstrip(_PUNCTUATION)
    if has_reason(status, name):
        text = plain_status
    elif "失败" in plain_status:
        text = f"{plain_status}：{reason_for(task, since, status)}"
        _set_info(task, "状态", f"{name}：{text}。" if name else f"{text}。")
        warn = getattr(task, "log_warning", None)
        if callable(warn):
            warn(f"{name}：{text}。" if name else f"{text}。")
    elif plain_status in _EMPTY_STATUS or started_only(plain_status, name):
        text = f"失败：{reason_for(task, since, status)}"
    else:
        text = f"{plain_status}，失败：{reason_for(task, since, status)}"
    _set_info(task, "当前阶段", text)
    return text


def classify_failure(text: str) -> str:
    """Classify a free-form failure text into a structured category."""
    raw = str(text or "").strip().lower()
    if not raw:
        return "其他"

    def has(*words: str) -> bool:
        return any(word in raw for word in words)

    if has("点击死循环", "clickloop", "循环点击", "重复点击"):
        return "点击死循环"
    if has("维护", "維護", "停机", "maintenance", "メンテナンス", "점검"):
        return "维护"
    if has("闪退", "游戏已关闭", "游戏已退出", "崩溃", "crash"):
        return "游戏闪退"
    if has("wegame", "账号", "tgp", "launcher", "登录失败", "登录超时", "未登录"):
        return "账号/WeGame"
    if has("大厅", "主页") and has("失败", "未", "没", "无法", "回", "返回", "恢复"):
        return "回大厅失败"
    if has(
        "识别失败",
        "识别不到",
        "未识别",
        "无法识别",
        "未确认",
        "没看到",
        "未找到",
        "找不到",
        "看不到",
        "读不到",
        "没读到",
        "未读到",
        "等待战斗结算",
        "ocr",
    ):
        return "识别失败"
    if has("网络", "重连", "重新连接", "断线", "断开", "服务器", "连接失败", "连接超时"):
        return "网络/重连"
    if has("无响应", "卡死", "卡在", "画面长时间", "没有变化", "未响应", "长时间", "点了"):
        return "卡死/无响应"
    if has("超时", "timeout"):
        return "网络/重连"
    return "其他"


__all__ = [
    "CATEGORIES",
    "NO_REASON",
    "REASON_LIMIT",
    "classify_failure",
    "ensure",
    "has_reason",
    "reason_for",
    "started_only",
]
