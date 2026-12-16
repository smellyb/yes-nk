"""回报到 GitHub.

玩家在问题摘要按「回报到 GitHub」：

1. 弹出存档窗口，玩家自己选存到哪，存一个 zip：这次的问题摘要资料、完整
   记录、当掉记录（crash log）、停下时的游戏画面和问题摘要图像/文本；
2. 打开文件夹并选中这个 zip；
3. 浏览器打开 YES-NK 的新问题页，标题和内容已经填好（版本、画面、停在哪）；
4. 玩家把 zip 拖进页面再按提交。没有 GitHub 账号就把 zip 发给作者。

工具自己不连网、不上传：只存文件，打开文件夹和浏览器。
zip 会公开在 GitHub 上，所以和匿名上传一样，不含账号名称、电脑用户名、
文件夹路径（report_upload.anonymize）。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import subprocess
import sys
import time
from urllib.parse import quote

from yes_nk.utils import report_upload

ISSUE_URL = "https://github.com/smellyb/yes-nk/issues/new"
# GitHub takes attachments up to 25 MB; the summary picture, then the small
# frames, are left out when a zip would be bigger.
MAX_BYTES = 24 * 1024 * 1024
# A longer address is refused by GitHub (414) or cut by some browsers: the
# summary lines are cut from the end until it fits.
MAX_URL = 6000
TITLE_CHARS = 80
# The crash log in the zip (the 完整记录 already starts with its end).
CRASH_CHARS = 512 * 1024

ROOT = Path(__file__).resolve().parents[2]
LOGS_DIR = ROOT / "logs"

# The tool's own log files that go in.  ok-script rotates at midnight;
# yes-nk/ok-script/ok-nk names are all taken.
LOG_PATTERNS = ("yes-nk*.log", "ok-script*.log", "ok-nk*.log")
LOG_FILES_KEPT = 3
LOG_TAIL_BYTES = 4 * 1024 * 1024
# Crash logs of the last days, newest first.
CRASH_DAYS = 3
CRASH_FILES = 5

_ENDED_TEXT = {
    "done": "已完成",
    "failed": "失败了",
    "stopped": "手动停止",
    "error": "异常中断",
    "aborted": "中途停止",
    "setup": "开跑前停止",
}


def _local(ts: float) -> datetime:
    return datetime.fromtimestamp(ts).astimezone()


def zip_name(record: dict | None) -> str:
    """「YES-NK-回报-1215-1530.zip」 in the player's script."""
    record = record or {}
    moment = _local(float(record.get("finished") or time.time()))
    return f"YES-NK-回报-{moment:%m%d-%H%M}.zip"


# ------------------------------------------------------------------ zip


def _version_text() -> str:
    try:
        from yes_nk import __version__

        version = str(__version__ or "").strip().lstrip("vV")
        return f"v{version}" if version else ""
    except Exception:
        return ""


def crash_file(record: dict, logs: Path) -> tuple[str, str]:
    """(file name, text) of the crash log this run left, or ("", "")."""
    logs = Path(logs)
    name = str((record.get("problem") or {}).get("crash_log") or "")
    if name:
        path = logs / Path(name).name
        try:
            return path.name, path.read_text(encoding="utf-8", errors="replace")[-CRASH_CHARS:]
        except OSError:
            pass
    if not record.get("started") and not record.get("finished"):
        return "", ""
    try:
        since = float(record.get("started") or record.get("finished") or 0)
        until = float(record.get("finished") or time.time())
    except (TypeError, ValueError):
        return "", ""
    try:
        from yes_nk.tasks import run_alive  # type: ignore[attr-defined]

        found, text = run_alive.crash_log(logs, since, until + 5)
        if found or text:
            return str(found or ""), str(text or "")[-CRASH_CHARS:]
    except Exception:
        pass
    best = None
    try:
        for path in logs.glob("crash-*.log"):
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size > 0 and since - 1 <= stat.st_mtime <= until + 5:
                if best is None or stat.st_mtime > best[0]:
                    best = (stat.st_mtime, path)
    except OSError:
        return "", ""
    if best is None:
        return "", ""
    try:
        return best[1].name, best[1].read_text(encoding="utf-8", errors="replace")[-CRASH_CHARS:]
    except OSError:
        return "", ""


def _tail(path: Path, size: int) -> str:
    try:
        total = path.stat().st_size
        with open(path, "rb") as file:
            if total > size:
                file.seek(total - size)
            return file.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _scrub(text: str) -> str:
    return report_upload._scrub(str(text or ""))


def recent_logs(logs: Path, now: float | None = None) -> list[tuple[str, str]]:
    """(name in the zip, text): the tool's logs and the last days' crash logs."""
    logs = Path(logs)
    now = time.time() if now is None else float(now)
    found: list[tuple[str, str]] = []
    tool_logs = []
    for pattern in LOG_PATTERNS:
        try:
            paths = logs.glob(pattern)
        except OSError:
            continue
        for path in paths:
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size > 0 and now - stat.st_mtime <= CRASH_DAYS * 86400:
                tool_logs.append((stat.st_mtime, path))
    tool_logs.sort(reverse=True)
    seen: set[str] = set()
    for _, path in tool_logs:
        if path.name in seen:
            continue
        text = _tail(path, LOG_TAIL_BYTES)
        if text.strip():
            seen.add(path.name)
            found.append((f"logs/{path.name}", _scrub(text)))
        if len(seen) >= LOG_FILES_KEPT:
            break
    crashes = []
    try:
        for path in logs.glob("crash-*.log"):
            try:
                stat = path.stat()
            except OSError:
                continue
            if stat.st_size > 0 and now - stat.st_mtime <= CRASH_DAYS * 86400:
                crashes.append((stat.st_mtime, path))
    except OSError:
        pass
    crashes.sort(reverse=True)
    for _, path in crashes[:CRASH_FILES]:
        text = _tail(path, CRASH_CHARS)
        if text.strip():
            found.append((f"logs/{path.name}", _scrub(text)))
    return found


def _logs_folder() -> Path:
    return LOGS_DIR


def summary_text(record: dict | None) -> str:
    """Plain-text problem summary (when no rendered picture is available)."""
    if not record:
        return f"YES-NK {_version_text()}\n没有选运行记录，只附了日志。\n"
    try:
        from yes_nk.tasks.problem_report import format_record_summary

        text = format_record_summary(record)
        if text.strip():
            return _scrub(text) + "\n"
    except Exception:
        pass
    lines = [
        f"{record.get('label') or '任务'} | {_ENDED_TEXT.get(str(record.get('ended') or ''), str(record.get('ended') or ''))}"
    ]
    problem = record.get("problem") or {}
    if isinstance(problem, dict) and problem:
        lines.append(f"停在：{problem.get('task') or '-'} / {problem.get('stage') or '-'}")
        if problem.get("note"):
            lines.append(f"原因：{problem['note']}")
    return _scrub("\n".join(lines)) + "\n"


def pack(
    record: dict | None,
    picture=None,
    logs: Path | None = None,
    now: float | None = None,
) -> bytes | None:
    """The zip's bytes; None when even the bare record is too big.

    ``picture(record) -> bytes`` gives the problem summary picture.  Without
    ``picture`` the text summary ``问题摘要.txt`` replaces it.
    """
    logs = _logs_folder() if logs is None else Path(logs)
    extra: list[tuple[str, str]] = []
    if record:
        name, text = crash_file(record, logs)
        if name and text:
            extra.append((f"logs/{name}", _scrub(text)))
    taken = {Path(name).name for name, _ in extra}
    extra += [
        (name, text)
        for name, text in recent_logs(logs, now)
        if Path(name).name not in taken
    ]
    if not record:
        info = f"YES-NK {_version_text()}\n没有选运行记录，只附了日志。\n"
        names = report_upload._account_names()
        parts = [("说明.txt", info.encode("utf-8"))] + [
            (name, report_upload.anonymize(text, names).encode("utf-8"))
            for name, text in extra
        ]
        packed = report_upload._zip(parts)
        return packed if len(packed) <= MAX_BYTES else None
    if picture is None:
        extra.append(("问题摘要.txt", summary_text(record)))
        picture_arg = lambda _record: None  # noqa: E731
    elif callable(picture):
        picture_arg = picture
    else:
        data = bytes(picture)
        picture_arg = lambda _record, _data=data: _data  # noqa: E731
    return report_upload.bundle(
        record,
        picture=picture_arg,
        max_bytes=MAX_BYTES,
        extra=extra,
        picture_name="问题摘要.png",
    )


def png_of(image) -> bytes | None:
    """A QImage as PNG bytes."""
    try:
        from PySide6.QtCore import QBuffer, QIODevice

        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        if image.isNull() or not image.save(buffer, "PNG"):
            return None
        return bytes(buffer.data())
    except Exception:
        return None


def png(record: dict) -> bytes | None:
    """The problem summary picture as PNG bytes (drawn on the window's thread)."""
    try:
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.instance() is None:
            return None
        from yes_nk.gui.shell import problem_image  # type: ignore[attr-defined]

        return png_of(problem_image.render(record))
    except Exception:
        return None


def save(record: dict | None, path: Path, picture=None, logs: Path | None = None) -> bool:
    """Write the zip to ``path`` (the place the player picked)."""
    try:
        packed = pack(record, picture, logs)
    except Exception:
        return False
    if packed is None:
        return False
    try:
        Path(path).write_bytes(packed)
    except OSError:
        return False
    return True


# ------------------------------------------------------------------ issue page


def title(record: dict | None) -> str:
    """「停在：邮箱一键领取 · 未找到入口」, short."""
    if not record:
        return "问题回报（只附日志）"
    problem = record.get("problem") or {}
    if isinstance(problem, dict) and problem:
        task = str(problem.get("task") or "").strip()
        stage = str(problem.get("stage") or "").strip()
        note = str(problem.get("note") or "").strip()
        where = " · ".join(part for part in (task, stage) if part)
        if note:
            where = f"{where}：{note}" if where else note
        text = f"停在：{where}" if where else "停在：未知位置"
    else:
        label = str(record.get("label") or "").strip()
        ended = _ENDED_TEXT.get(str(record.get("ended") or ""), str(record.get("ended") or ""))
        text = " · ".join(part for part in (label, ended) if part) or "问题回报"
    text = _scrub(text)
    return text if len(text) <= TITLE_CHARS else text[: TITLE_CHARS - 1] + "…"


def _body(record: dict, summary_lines: list[str], name: str) -> str:
    parts = [
        f"> 请把刚保存的 **{name}** 拖到这个框里（它在刚才打开的文件夹里），等它上传完，再按 Create。",
        "\n".join(summary_lines),
        "补充说明（可不填）：",
    ]
    return "\n\n".join(parts) + "\n"


def _url(title_text: str, body: str) -> str:
    return f"{ISSUE_URL}?title={quote(title_text, safe='')}&body={quote(body, safe='')}"


def issue_url(record: dict | None, name: str) -> str:
    """The new-issue page with title and body filled in, never longer than MAX_URL."""
    title_text = title(record)
    if record:
        lines = summary_text(record).splitlines()
        lines = [line for line in lines if line.strip()] or ["（无摘要）"]
    else:
        record = {}
        lines = [
            f"【YES-NK {_version_text()}】没有选运行记录，只附了日志",
            "遇到什么问题、在哪一步：",
        ]
    url = _url(title_text, _body(record, lines, name))
    # The first lines say the version and where it stopped: cut from the end.
    while len(url) > MAX_URL and len(lines) > 1:
        lines = lines[:-1]
        url = _url(title_text, _body(record, lines, name))
    while len(url) > MAX_URL and lines and len(lines[0]) > 20:
        lines = [lines[0][: len(lines[0]) - 20] + "…"]
        url = _url(title_text, _body(record, lines, name))
    return url


# ------------------------------------------------------------------ open


def show_in_folder(path: Path, popen=subprocess.Popen, open_url=None) -> bool:
    """Open the folder with the zip selected (Windows Explorer), else the folder."""
    path = Path(path)
    if sys.platform == "win32":
        try:
            # One string: Explorer wants /select,"C:\a b\x.zip" as written.
            popen(f'explorer /select,"{path}"')
            return True
        except Exception:
            pass
    return _open(path.parent.as_uri(), open_url)


def open_issue_page(url: str, open_url=None) -> bool:
    return _open(url, open_url)


def _open(url: str, open_url=None) -> bool:
    if open_url is not None:
        try:
            return bool(open_url(url))
        except Exception:
            return False
    try:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        if QDesktopServices.openUrl(QUrl(url)):
            return True
    except Exception:
        pass
    try:
        import webbrowser

        return bool(webbrowser.open(url))
    except Exception:
        return False


__all__ = [
    "CRASH_CHARS",
    "CRASH_DAYS",
    "CRASH_FILES",
    "ISSUE_URL",
    "LOGS_DIR",
    "LOG_FILES_KEPT",
    "LOG_PATTERNS",
    "LOG_TAIL_BYTES",
    "MAX_BYTES",
    "MAX_URL",
    "TITLE_CHARS",
    "crash_file",
    "issue_url",
    "open_issue_page",
    "pack",
    "png",
    "png_of",
    "recent_logs",
    "save",
    "show_in_folder",
    "summary_text",
    "title",
    "zip_name",
]
