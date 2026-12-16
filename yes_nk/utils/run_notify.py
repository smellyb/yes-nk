"""跑完通知：一键完成日常跑完，把结果发到玩家自己的微信 / Webhook。

首推 Server酱（sct.ftqq.com）：玩家用微信扫码登录、复制自己的 SendKey，
贴进「设置」。默认关闭；开着才会在跑完时送出一则，工具从不读网页。
免费版每人每天 5 则。

也可以配置一个通用 Webhook（``webhook_on`` + ``webhook_url``）：POST 一段
JSON（标题、内容、来源、版本、游戏日、结果、完成/失败/跳过数、失败项、用时）。

隐私：消息只有游戏日、完成/失败/跳过几项、失败的项目和原因、用时、账号编号
（有几个账号时）和版本号；没有账号名称、电脑用户名称、资料夹或截图。
SendKey 与 Webhook 地址只存在这台电脑的 configs/run_notify.json。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from yes_nk.compat.safe_json import write_text_atomic
from yes_nk.utils.game_day import game_day_key

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
# Shared by every account and by the tool in 桌面分身 (same configs folder).
SETTINGS_FILE = ROOT / "configs" / "run_notify.json"
ON_KEY = "on"
SENDKEY_KEY = "sendkey"
LAST_AT_KEY = "last_at"
LAST_ERROR_KEY = "last_error"
PROBLEM_DAY_KEY = "problem_day"
WEBHOOK_ON_KEY = "webhook_on"
WEBHOOK_URL_KEY = "webhook_url"

SITE = "https://sct.ftqq.com/sendkey"
TIMEOUT = 15  # s; it runs beside the tool, never holds a run up
TITLE_MAX = 32  # Server酱: 标题最长 32 字
FREE_PER_DAY = 5
SOURCE = "YES-NK"

# Entry states, the same words as run_report rows.
WAIT = "wait"
DONE = "done"
SKIP = "skip"
FAIL = "fail"
ENDED_DONE = "done"
ENDED_FAILED = "failed"
ENDED_STOPPED = "stopped"
ENDED_ERROR = "error"
ENDED_SETUP = "setup"
ENDED_ABORTED = "aborted"

# Server酱 Turbo keys start with SCT; Server酱³ keys are sctp<uid>t… and go to
# their own host.
_TURBO = re.compile(r"^SCT[0-9A-Za-z]{6,}$")
_SC3 = re.compile(r"^sctp(\d+)t[0-9A-Za-z]{4,}$")

NO_NETWORK = "网络连不上 Server酱，看看电脑有没有连网"
BAD_KEY = "SendKey 不对，请重新复制贴上"
BAD_SHAPE = "SendKey 格式不对：要贴 SCT 开头的那一串"
OUT_OF_QUOTA = "今天的免费次数用完了（每天 5 则），明天会恢复"
SERVER_SAID = "Server酱 回复：{message}"
NO_WEBHOOK_NETWORK = "网络连不上 Webhook，看看电脑有没有连网"
BAD_WEBHOOK_URL = "Webhook 地址要以 http:// 或 https:// 开头"

TEST_TITLE = "YES-NK 测试"
TEST_BODY = "收到这则，跑完通知就设定好了。"


# ------------------------------------------------------------------ settings


def _read() -> dict:
    try:
        saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _write(saved: dict) -> None:
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(SETTINGS_FILE, json.dumps(saved, ensure_ascii=False))
    except OSError as exc:
        logger.warning(f"run notify: not saved ({exc})")


def enabled() -> bool:
    return bool(_read().get(ON_KEY, False))


def set_enabled(on: bool) -> None:
    saved = _read()
    saved[ON_KEY] = bool(on)
    _write(saved)


def sendkey() -> str:
    return str(_read().get(SENDKEY_KEY) or "")


def set_sendkey(key: str) -> None:
    saved = _read()
    key = clean(key)
    if key != saved.get(SENDKEY_KEY):
        saved[SENDKEY_KEY] = key
        saved.pop(LAST_AT_KEY, None)
        saved.pop(LAST_ERROR_KEY, None)
    _write(saved)


def webhook_on() -> bool:
    return bool(_read().get(WEBHOOK_ON_KEY, False))


def set_webhook_on(on: bool) -> None:
    saved = _read()
    saved[WEBHOOK_ON_KEY] = bool(on)
    _write(saved)


def webhook_url() -> str:
    return str(_read().get(WEBHOOK_URL_KEY) or "").strip()


def set_webhook_url(url: str) -> None:
    saved = _read()
    url = str(url or "").strip()
    if url != saved.get(WEBHOOK_URL_KEY):
        saved[WEBHOOK_URL_KEY] = url
        saved.pop(LAST_AT_KEY, None)
        saved.pop(LAST_ERROR_KEY, None)
    _write(saved)


def _valid_webhook_url(url: str) -> bool:
    text = str(url or "").strip().lower()
    return text.startswith("http://") or text.startswith("https://")


def webhook_enabled() -> bool:
    return webhook_on() and bool(webhook_url()) and _valid_webhook_url(webhook_url())


def last_result() -> tuple[float | None, str]:
    """When the last message went out (or was tried) and why it failed ("" = sent)."""
    saved = _read()
    at = saved.get(LAST_AT_KEY)
    return (float(at) if isinstance(at, (int, float)) else None), str(
        saved.get(LAST_ERROR_KEY) or ""
    )


def _record(error: str) -> None:
    saved = _read()
    saved[LAST_AT_KEY] = time.time()
    saved[LAST_ERROR_KEY] = error
    _write(saved)


# ------------------------------------------------------------------ the key


def clean(key: str) -> str:
    """What the player pasted, without spaces, quotes or a whole send address."""
    text = str(key or "").strip().strip("\"'“”‘’").strip()
    found = re.search(r"(sctp\d+t[0-9A-Za-z]+|SCT[0-9A-Za-z]+)", text)
    return found.group(1) if found else re.sub(r"\s+", "", text)


def valid(key: str) -> bool:
    return endpoint(key) is not None


def endpoint(key: str) -> str | None:
    key = clean(key)
    sc3 = _SC3.match(key)
    if sc3:
        return f"https://{sc3.group(1)}.push.ft07.com/send/{key}.send"
    if _TURBO.match(key):
        return f"https://sctapi.ftqq.com/{key}.send"
    return None


def masked(key: str) -> str:
    """SCT12…9xQ: enough to recognise it, not enough to use it."""
    key = clean(key)
    return f"{key[:5]}…{key[-3:]}" if len(key) > 10 else key


# ------------------------------------------------------------------ sending


def _text(template: str, **values) -> str:
    try:
        return str(template).format(**values)
    except (KeyError, IndexError, ValueError):
        return str(template)


def send(key: str, title: str, body: str, opener=urllib.request.urlopen) -> str:
    """Send one message; "" when Server酱 took it, else why not (player words)."""
    url = endpoint(key)
    if url is None:
        return BAD_SHAPE
    data = urllib.parse.urlencode({"title": title[:TITLE_MAX], "desp": body, "noip": 1}).encode(
        "utf-8"
    )
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
            "User-Agent": SOURCE,
        },
    )
    try:
        with opener(request, timeout=TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except Exception:
            raw = b""
        if not raw:
            return BAD_KEY if exc.code in (401, 403, 404) else NO_NETWORK
    except (urllib.error.URLError, OSError, TimeoutError):
        return NO_NETWORK
    try:
        reply = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return NO_NETWORK
    if not isinstance(reply, dict):
        return NO_NETWORK
    code = reply.get("code", reply.get("errno"))
    if code in (0, "0"):
        return ""
    message = str(reply.get("message") or reply.get("info") or reply.get("error") or code)
    lowered = message.lower()
    if any(word in lowered for word in ("超过", "次数", "limit", "quota")):
        return OUT_OF_QUOTA
    if any(word in lowered for word in ("key", "token", "不存在", "无效", "错误")):
        return BAD_KEY
    return SERVER_SAID.replace("{message}", message[:80])


def send_webhook(url: str, payload: dict, opener=urllib.request.urlopen) -> str:
    """POST ``payload`` as JSON; "" when taken, else why not (player words)."""
    url = str(url or "").strip()
    if not _valid_webhook_url(url):
        return BAD_WEBHOOK_URL
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": f"{SOURCE}/{_version()}",
        },
    )
    try:
        with opener(request, timeout=TIMEOUT) as response:
            status = getattr(response, "status", None)
            if status is None:
                getcode = getattr(response, "getcode", None)
                status = getcode() if callable(getcode) else 200
            raw = response.read() if hasattr(response, "read") else b""
            if isinstance(status, int) and not 200 <= status < 300:
                message = raw.decode("utf-8", "replace")[:60] if isinstance(raw, bytes) else str(raw)[:60]
                return SERVER_SAID.replace("{message}", message or f"HTTP {status}")
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
            message = raw.decode("utf-8", "replace")[:60] if raw else f"HTTP {exc.code}"
        except Exception:
            message = f"HTTP {exc.code}"
        return SERVER_SAID.replace("{message}", message)
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return NO_WEBHOOK_NETWORK
    return ""


def send_test(key: str | None = None, opener=urllib.request.urlopen) -> str:
    """The 发测试 button: one short message, its result remembered like a run's."""
    resolved = sendkey() if key is None else str(key)
    error = send(resolved, f"{SOURCE} {TEST_TITLE}"[:TITLE_MAX], TEST_BODY, opener)
    _record(error)
    return error


# ------------------------------------------------------------------ summary


def _version() -> str:
    try:
        from yes_nk import __version__

        return str(__version__ or "")
    except Exception:
        return ""


def _account_line() -> str:
    """The account's number when there are several; never its name."""
    try:
        from yes_nk.utils import accounts

        if accounts.has_several():
            return _text("账号 {n}", n=accounts.current().number)
    except Exception:
        pass
    return ""


_USER_FOLDER = re.compile(r"(?i)((?:\b[a-z]:)?[\\/]+users[\\/]+)[^\\/\"'\n]+")


def _scrub(text: str) -> str:
    try:
        from yes_nk.tasks.problem_report import scrub

        return scrub(text)
    except Exception:
        return _USER_FOLDER.sub(lambda match: match.group(1) + "<用户>", str(text or ""))


def _started(report: dict) -> bool:
    """False for a report 定时启动 wrote when the run never got going (no rows)."""
    return bool(report.get("rows"))


def summary(report: dict) -> tuple[str, str]:
    """(title, Markdown body) of a finished 一键完成日常 report."""
    rows = report.get("rows") or []
    if not isinstance(rows, list):
        rows = []
    done = [row for row in rows if row.get("state") == DONE]
    failed = [row for row in rows if row.get("state") == FAIL]
    skipped = [row for row in rows if row.get("state") in (SKIP, WAIT)]
    day = game_day_key(report.get("started") or report.get("finished") or None)[5:].replace("-", "/")
    ended = report.get("ended")
    if ended == ENDED_SETUP or not _started(report):
        title_text = _text("日常 {day}：没有开始跑", day=day)
    elif ended in (ENDED_ABORTED, ENDED_ERROR):
        title_text = _text("日常 {day}：中途停了", day=day)
    elif failed:
        title_text = _text("日常 {day}：{n} 项失败", day=day, n=len(failed))
    else:
        title_text = _text("日常 {day}：全部完成", day=day)
    title = f"{SOURCE} {title_text}"[:TITLE_MAX]

    lines = []
    if rows:
        counts = [_text("完成 {n} 项", n=len(done))]
        if failed:
            counts.append(_text("失败 {n} 项", n=len(failed)))
        if skipped:
            counts.append(_text("跳过 {n} 项", n=len(skipped)))
        lines.append(" · ".join(counts))
    for row in failed:
        name = _text(str(row.get("name") or row.get("key") or ""))
        note = _scrub(_text(str(row.get("note") or "")))
        lines.append(f"- ✗ **{name}**" + (f"：{note}" if note else ""))
    notice = _scrub(_text(str(report.get("notice") or "")))
    if notice:
        lines.append(notice)
    minutes = 0
    if report.get("started") and report.get("finished"):
        minutes = max(1, round((float(report["finished"]) - float(report["started"])) / 60))
    tail = [_text("用时 {n} 分钟", n=minutes)] if minutes else []
    account = _account_line()
    if account:
        tail.append(account)
    version = _version()
    if version:
        tail.append(f"{SOURCE} {version}")
    if tail:
        lines.append(" · ".join(tail))
    return title, "\n\n".join(lines)


def report_payload(report: dict, title: str, body: str) -> dict:
    """The JSON payload a generic webhook receives."""
    rows = report.get("rows") or []
    if not isinstance(rows, list):
        rows = []
    done = sum(1 for row in rows if row.get("state") == DONE)
    failed_rows = [row for row in rows if row.get("state") == FAIL]
    skipped = sum(1 for row in rows if row.get("state") in (SKIP, WAIT))
    started = report.get("started")
    finished = report.get("finished")
    duration_minutes = 0
    if started and finished:
        duration_minutes = max(0, round((float(finished) - float(started)) / 60))
    return {
        "title": title,
        "content": body,
        "source": SOURCE,
        "version": _version(),
        "day": game_day_key(started or finished or None),
        "ended": str(report.get("ended") or ""),
        "done": done,
        "failed": len(failed_rows),
        "skipped": skipped,
        "failed_items": [
            {
                "name": _scrub(str(row.get("name") or row.get("key") or "")),
                "note": _scrub(str(row.get("note") or "")),
            }
            for row in failed_rows
        ],
        "duration_minutes": duration_minutes,
    }


def _problem_payload(
    title: str, body: str, day_key: str, why: str, maintenance: bool
) -> dict:
    return {
        "title": title,
        "content": body,
        "source": SOURCE,
        "version": _version(),
        "day": day_key,
        "ended": "maintenance" if maintenance else "problem",
        "done": 0,
        "failed": 0,
        "skipped": 0,
        "failed_items": [],
        "duration_minutes": 0,
    }


LOGIN_STUCK = "登录卡住了，游戏一直没进到主页，一键日常没有开始跑。请看一下游戏画面"
# Game day a problem before the run was already sent for (once a day is enough).
_problem_day: str | None = None


def _problem_said(day_key: str) -> bool:
    return _problem_day == day_key or _read().get(PROBLEM_DAY_KEY) == day_key


def _channel_plan(allow_server: bool = True) -> tuple[str, str]:
    """(sendkey to use or "", webhook url to use or "")."""
    server_on = allow_server and enabled() and valid(sendkey())
    hook_on = webhook_enabled()
    return (sendkey() if server_on else "", webhook_url() if hook_on else "")


def _deliver(
    title: str,
    body: str,
    key: str,
    url: str,
    payload: dict | None,
    start=None,
) -> bool:
    def go() -> None:
        errors: list[str] = []
        if key:
            try:
                error = send(key, title, body)
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            if error:
                errors.append(error)
        if url:
            try:
                error = send_webhook(url, payload or {"title": title, "content": body})
            except Exception as exc:
                error = str(exc) or type(exc).__name__
            if error:
                errors.append(error)
        error = "；".join(part for part in errors if part)
        _record(error)
        if error:
            logger.warning(f"run notify: not sent ({error})")
        else:
            logger.info("run notify: sent")

    if start is None:
        threading.Thread(target=go, name="RunNotify", daemon=True).start()
    else:
        start(go)
    return True


def after_problem(
    why: str, start=None, *, maintenance: bool = False
) -> bool:
    """Something kept 一键完成日常 from starting at all (login stuck, 维护, …)."""
    global _problem_day
    day_key = game_day_key()
    if _problem_said(day_key):
        return False
    if not enabled() and not webhook_enabled():
        return False
    key, url = _channel_plan()
    if not key and not url:
        logger.warning("run notify: on, but no usable SendKey/Webhook")
        return False
    _problem_day = day_key
    saved = _read()
    saved[PROBLEM_DAY_KEY] = day_key
    _write(saved)
    day = day_key[5:].replace("-", "/")
    title = f"{SOURCE} {_text('日常 {day}：没有开始跑', day=day)}"[:TITLE_MAX]
    tail = [part for part in (_account_line(), f"{SOURCE} {_version()}" if _version() else "") if part]
    body = "\n\n".join([f"- ✗ {_scrub(_text(str(why or '')))}", " · ".join(tail)])
    payload = _problem_payload(title, body, day_key, str(why or ""), maintenance)
    return _deliver(title, body, key, url, payload, start)


def after_run(report: dict | None, start=None) -> bool:
    """Called when 一键完成日常 ends; sends beside the tool when switched on."""
    if not report or report.get("ended") == ENDED_STOPPED:
        return False
    if (
        not _started(report)
        and not report.get("maintenance")
        and _problem_said(game_day_key(report.get("started") or report.get("finished") or None))
    ):
        return False
    server_requested = enabled()
    hook_requested = webhook_on()
    if not server_requested and not hook_requested:
        return False
    key, url = _channel_plan()
    if server_requested and not key:
        logger.warning("run notify: on, but no usable SendKey")
    if hook_requested and not url:
        logger.warning("run notify: webhook on, but URL is invalid")
    if not key and not url:
        return False
    try:
        title, body = summary(report)
    except Exception as exc:
        title, body = f"{SOURCE} 日常结果", str(exc)
    try:
        payload = report_payload(report, title, body)
    except Exception:
        payload = {"title": title, "content": body, "source": SOURCE}
    return _deliver(title, body, key, url, payload, start)


__all__ = [
    "BAD_KEY",
    "BAD_SHAPE",
    "ENDED_ABORTED",
    "ENDED_DONE",
    "ENDED_ERROR",
    "ENDED_FAILED",
    "ENDED_SETUP",
    "ENDED_STOPPED",
    "LOGIN_STUCK",
    "NO_NETWORK",
    "NO_WEBHOOK_NETWORK",
    "OUT_OF_QUOTA",
    "SETTINGS_FILE",
    "SITE",
    "SOURCE",
    "TEST_BODY",
    "TEST_TITLE",
    "TIMEOUT",
    "TITLE_MAX",
    "after_problem",
    "after_run",
    "clean",
    "enabled",
    "endpoint",
    "last_result",
    "masked",
    "report_payload",
    "send",
    "send_test",
    "send_webhook",
    "sendkey",
    "set_enabled",
    "set_sendkey",
    "set_webhook_on",
    "set_webhook_url",
    "summary",
    "valid",
    "webhook_enabled",
    "webhook_on",
    "webhook_url",
]
