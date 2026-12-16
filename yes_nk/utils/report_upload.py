"""匿名上传完整记录 / 本地打包。

玩家多半只在留言区贴截图，完整记录贴不进去；这里把一次运行的记录打成一个
zip（report.json / log.txt / 游戏画面 / 摘要图或摘要文本）。不含账号名称、
电脑用户名、资料夹路径。

上传站当前未部署（URL 为空）：未启用时上传函数直接返回提示，不连网。
"""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import re
import urllib.error
import urllib.request
import zipfile

# The upload station is not set up yet; while URL is empty the report page's
# buttons work locally: no network, no code.
STATION_URL = ""
URL = ""
TIMEOUT = 30  # s
# The upload station takes at most this much; the summary picture is left
# out first, then the small frames, when a bundle is bigger.
MAX_BYTES = 4 * 1024 * 1024
CODE = re.compile(r"^[2-9A-HJ-NP-Z]{6}$")
CODE_KEY = "upload_code"

NO_NETWORK = "连不上上传站，请检查网络后再按一次"
TOO_BIG = "这次的记录太大，没能上传"
SERVER_SAID = "上传站没收下：{message}"
NOTHING = "这一次没有可以上传的记录"

# Paths in a loaded record that point into this PC; the bundle carries the
# files themselves instead.
_LOCAL_KEYS = ("path", "frame_path", "log_path", "before_paths", "extra_frame_paths")

_USER_FOLDER = re.compile(r"(?i)((?:\b[a-z]:)?[\\/]+users[\\/]+)[^\\/\"'\n]+")


# ------------------------------------------------------------------ privacy


def _scrub(text: str) -> str:
    try:
        from yes_nk.tasks.problem_report import scrub

        return scrub(text)
    except Exception:
        return _USER_FOLDER.sub(lambda match: match.group(1) + "<用户>", str(text or ""))


def _account_names() -> list[tuple[str, str]]:
    """(name, 「账号 N」) for every account the player named."""
    try:
        from yes_nk.utils import accounts

        rows = accounts.accounts()
    except Exception:
        return []
    found = []
    for index, account in enumerate(rows, 1):
        name = str(getattr(account, "name", "") or "").strip()
        if len(name) >= 2:  # one letter would blank every word that has it
            found.append((name, f"账号 {index}"))
    found.sort(key=lambda pair: len(pair[0]), reverse=True)
    return found


def anonymize(text: str, names: list[tuple[str, str]] | None = None) -> str:
    """No Windows user name, no account name."""
    text = _scrub(text)
    for name, label in _account_names() if names is None else names:
        text = text.replace(name, label)
    return text


# ------------------------------------------------------------------ bundle


def _read(path) -> bytes | None:
    try:
        return Path(path).read_bytes()
    except (OSError, TypeError):
        return None


def jpeg(image) -> bytes | None:
    """A QImage as JPEG bytes (a PNG with frames is several MB)."""
    try:
        from PySide6.QtCore import QBuffer, QIODevice

        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        if not image.save(buffer, "JPG", 85):
            return None
        return bytes(buffer.data())
    except Exception:
        return None


def _picture(record: dict) -> bytes | None:
    try:
        # Qt 绘图（QPainter/QFont）需要现有 GUI 应用；无 GUI（测试/服务）时跳过。
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.instance() is None:
            return None
        from yes_nk.gui.shell import problem_image

        return jpeg(problem_image.render(record))
    except Exception:
        return None


def _related_path(record: dict, value) -> Path:
    path = Path(str(value))
    if path.is_absolute():
        return path
    base = record.get("path")
    if base:
        candidate = Path(str(base)).parent / path
        if candidate.is_file():
            return candidate
    return path


def _log_text(record: dict) -> str:
    for key in ("log_path", "log_file"):
        value = record.get(key)
        if not value:
            continue
        path = _related_path(record, value) if key == "log_file" else Path(str(value))
        raw = _read(path)
        if raw:
            return raw.decode("utf-8", "replace")
    try:
        from yes_nk.tasks.problem_report import format_record_summary

        return format_record_summary(record) + "\n"
    except Exception:
        data = {key: value for key, value in record.items() if key not in _LOCAL_KEYS}
        return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


def _frame_parts(record: dict) -> tuple[bytes | None, str]:
    frame_path = record.get("frame_path")
    if not frame_path:
        problem = record.get("problem") or {}
        frame_name = problem.get("frame") if isinstance(problem, dict) else None
        if frame_name:
            frame_path = _related_path(record, frame_name)
    if not frame_path:
        return None, ""
    path = _related_path(record, frame_path)
    raw = _read(path)
    return raw, path.suffix if raw else ""


def _small_frames(record: dict) -> list[tuple[str, bytes]]:
    found: list[tuple[str, bytes]] = []
    before = record.get("before_paths")
    if not before:
        problem = record.get("problem") or {}
        items = problem.get("before") if isinstance(problem, dict) else None
        before = []
        for item in items or []:
            if isinstance(item, dict) and item.get("file"):
                before.append({"path": _related_path(record, item["file"])})
    for index, item in enumerate(before or [], 1):
        if not isinstance(item, dict):
            continue
        raw_path = item.get("path") or item.get("file")
        if not raw_path:
            continue
        path = _related_path(record, raw_path)
        raw = _read(path)
        if raw:
            found.append((f"before-{index}{Path(str(raw_path)).suffix}", raw))
    return found


def bundle(
    record: dict,
    names: list[tuple[str, str]] | None = None,
    picture=_picture,
    max_bytes: int = MAX_BYTES,
    extra=(),
    picture_name: str = "summary.jpg",
) -> bytes | None:
    """The zip that goes up: report.json, log.txt, frames, summary image/text.

    ``extra`` are more (name, text) files that always go in, made anonymous
    the same way.
    """
    names = _account_names() if names is None else names
    data = {key: value for key, value in record.items() if key not in _LOCAL_KEYS}
    data.pop(CODE_KEY, None)
    report = anonymize(json.dumps(data, ensure_ascii=False, indent=1), names).encode("utf-8")
    log = _log_text(record)
    files = [
        ("report.json", report),
        ("log.txt", anonymize(log, names).encode("utf-8")),
    ]
    for name, text in extra:
        raw = text if isinstance(text, (bytes, bytearray)) else anonymize(str(text), names).encode("utf-8")
        files.append((str(name), bytes(raw)))
    frame, suffix = _frame_parts(record)
    if frame:
        files.append((f"frame{suffix}", frame))
    small = _small_frames(record)
    shot = None
    if callable(picture):
        try:
            shot = picture(record)
        except Exception:
            shot = None
    optional = [small, [(picture_name, shot)] if shot else []]
    # Biggest optional part first out until it fits.
    for keep in (2, 1, 0):
        parts = files + [entry for group in optional[:keep] for entry in group]
        packed = _zip(parts)
        if len(packed) <= max_bytes:
            return packed
    return None


def _zip(parts) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, raw in parts:  # report.json first: the station checks it
            archive.writestr(name, raw)
    return out.getvalue()


# ------------------------------------------------------------------ upload


def enabled() -> bool:
    """The upload station is set up (see URL)."""
    return bool(URL)


def upload(
    record: dict, opener=urllib.request.urlopen, version: str = "", picture=_picture
) -> tuple[str, str]:
    """(code, "") when the station took it, else ("", why not in player words)."""
    if not record or not enabled():
        return "", NOTHING
    try:
        packed = bundle(record, picture=picture)
    except Exception:
        return "", NOTHING
    if packed is None:
        return "", TOO_BIG
    request = urllib.request.Request(
        URL,
        data=base64.b64encode(packed),
        method="POST",
        headers={
            "Content-Type": "text/plain; charset=ascii",
            "User-Agent": f"YES-NK/{version or _version()}",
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
        if exc.code == 413:
            return "", TOO_BIG
        if not raw:
            return "", NO_NETWORK
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        return "", NO_NETWORK
    try:
        reply = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return "", NO_NETWORK
    code = str((reply or {}).get("code") or "") if isinstance(reply, dict) else ""
    if CODE.match(code):
        remember(record, code)
        return code, ""
    message = str((reply or {}).get("error") or "") if isinstance(reply, dict) else ""
    return "", SERVER_SAID.replace("{message}", message[:60]) if message else NO_NETWORK


def remember(record: dict, code: str) -> None:
    """The code goes in the record (and its file), so the picture shows it later."""
    record[CODE_KEY] = code
    path = record.get("path")
    if not path:
        return
    try:
        from yes_nk.compat.safe_json import write_text_atomic

        saved = json.loads(Path(path).read_text(encoding="utf-8"))
        saved[CODE_KEY] = code
        write_text_atomic(Path(path), json.dumps(saved, ensure_ascii=False, indent=1))
    except (OSError, ValueError, TypeError):
        pass


def _version() -> str:
    try:
        from yes_nk import __version__

        return str(__version__ or "")
    except Exception:
        return ""


__all__ = [
    "CODE",
    "CODE_KEY",
    "MAX_BYTES",
    "NO_NETWORK",
    "NOTHING",
    "SERVER_SAID",
    "STATION_URL",
    "TIMEOUT",
    "TOO_BIG",
    "URL",
    "anonymize",
    "bundle",
    "enabled",
    "jpeg",
    "remember",
    "upload",
]
