"""WeGame 启动与登录等待守卫（对齐 YES-BD2 src/compat/starter_guard.py）。

职责：
1. 拦截 ok-script `StartController.execute`：
   - 防止国服 WeGame 安装目录下误直接启动 `nikke.exe`（自动改用 `WeGameLauncher\\launcher.exe` / `wegame.exe`）；
   - 为启动器/WeGame 剔除误传的 Unity `-dx11` 启动参数；
   - 写入当前等待阶段文本，方便桌面分身把「正在等待 WeGame 登录」同步到主桌面 UI。
2. 拦截 `StartController._wait_until_started_window_stable`：
   - 桌面分身或主桌面中 WeGame 正在显示登录界面（扫码/账号登录）或启动游戏过程中，
     不因默认的 120s 窗口等待超时提前报错中止，而是持续给出清晰提示并延长等待窗口上限（默认 600s），
     等 WeGame 完成登录并真正拉起 `nikke.exe` 后无缝继续执行日常。
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from functools import wraps
from importlib import import_module
import logging
import ntpath
import os
import sys
import threading
import time
from typing import Any, Callable, Iterable, Sequence

from yes_nk.game_path import (
    WEGAME_SESSION_PROCESS_NAMES,
    is_launcher_exe_path,
    is_wegame_install,
    resolve_launcher_exe_path,
)

try:
    from ok import Logger

    logger = Logger.get_logger(__name__)
except Exception:  # pragma: no cover
    logger = logging.getLogger(__name__)

ENV_WEGAME_WAIT_SECONDS = "YES_NK_WEGAME_WAIT_SECONDS"
ENV_WEGAME_GRACE_SECONDS = "YES_NK_WEGAME_GRACE_SECONDS"
ENV_WEGAME_AUTO_CLICK = "YES_NK_WEGAME_AUTO_CLICK"
DEFAULT_WEGAME_WAIT_SECONDS = 600.0
DEFAULT_WEGAME_GRACE_SECONDS = 15.0
DEFAULT_POST_LOGIN_GRACE_SECONDS = 90.0
DEFAULT_PROCESS_GRACE_SECONDS = 45.0
RE_NOTIFY_SECONDS = 60.0
AUTO_CLICK_SETTLE_SECONDS = 2.0
AUTO_CLICK_COOLDOWN_SECONDS = 8.0
# 未点中（没抓到画面 / 没检测到按钮 / 点击未生效）后，隔多久才再抓一次窗口。
# 原先每个 1s 守卫轮询都会同步调一次 PrintWindow，会持续给 WeGame 的 UI 线程
# 发同步消息；提高到 3s 既保留重试能力又明显降低频率（点中后的冷却仍按
# AUTO_CLICK_COOLDOWN_SECONDS 计算）。
AUTO_CLICK_PROBE_INTERVAL_SECONDS = 3.0
AUTO_CLICK_MAX_ATTEMPTS = 3
AUTO_CLICK_DIAG_INTERVAL_SECONDS = 10.0

_EXECUTE_WRAP_MARKER = "_yes_nk_wegame_execute_guard"
_WAIT_WRAP_MARKER = "_yes_nk_wegame_wait_guard"
_STAGE_LOCK = threading.Lock()
_GUARD_STATE: dict[str, Any] = {
    "waiting_stage": "",
    "last_notify_at": 0.0,
    "last_auto_click_diag_at": None,
}

_WEGAME_UI_EXE_NAMES: frozenset[str] = frozenset(
    {"wegame.exe", "launcher.exe", "taslogin.exe", "tgp_daemon.exe"}
)
_WEGAME_FORBIDDEN_BTN_TEXTS: tuple[str, ...] = (
    "更新",
    "下载",
    "安装",
    "登录",
    "修复",
    "校验",
    "运行中",
    "启动中",
    "暂停",
    "预约",
)
_WEGAME_LAUNCH_BTN_TEXTS: tuple[str, ...] = ("启动", "开始游戏")
# WeGame 详情页右下角扫描区域（归一化坐标 x1, y1, x2, y2）
_WEGAME_LAUNCH_ROI: tuple[float, float, float, float] = (0.55, 0.72, 0.99, 0.99)


@dataclass(frozen=True)
class WeGameWindow:
    pid: int
    exe_name: str
    title: str
    width: int
    height: int
    hwnd: int = 0
    left: int = 0
    top: int = 0


def get_wegame_auto_click_enabled(env: dict[str, str] | None = None) -> bool:
    raw = (env if env is not None else os.environ).get(ENV_WEGAME_AUTO_CLICK, "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def get_wegame_wait_seconds(env: dict[str, str] | None = None) -> float:
    raw = (env if env is not None else os.environ).get(
        ENV_WEGAME_WAIT_SECONDS, str(DEFAULT_WEGAME_WAIT_SECONDS)
    ).strip()
    try:
        return max(120.0, float(raw))
    except ValueError:
        return DEFAULT_WEGAME_WAIT_SECONDS


def get_wegame_grace_seconds(env: dict[str, str] | None = None) -> float:
    raw = (env if env is not None else os.environ).get(
        ENV_WEGAME_GRACE_SECONDS, str(DEFAULT_WEGAME_GRACE_SECONDS)
    ).strip()
    try:
        return max(1.0, float(raw))
    except ValueError:
        return DEFAULT_WEGAME_GRACE_SECONDS


def current_wait_stage() -> str:
    with _STAGE_LOCK:
        return str(_GUARD_STATE.get("waiting_stage") or "")


def set_wait_stage(stage: str) -> None:
    with _STAGE_LOCK:
        _GUARD_STATE["waiting_stage"] = str(stage or "").strip()


def clear_wait_stage() -> None:
    set_wait_stage("")


def reset_wegame_guard_state() -> None:
    with _STAGE_LOCK:
        _GUARD_STATE["waiting_stage"] = ""
        _GUARD_STATE["last_notify_at"] = 0.0
        _GUARD_STATE["last_auto_click_diag_at"] = None


def _current_session_id() -> int | None:
    if os.name != "nt":
        return None
    try:
        sid = ctypes.c_ulong(0)
        if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid)):
            return int(sid.value)
    except Exception:
        return None
    return None


def _pid_in_session(pid: int, own_session: int | None) -> bool:
    if own_session is None or os.name != "nt":
        return True
    try:
        sid = ctypes.c_ulong(0)
        if not ctypes.windll.kernel32.ProcessIdToSessionId(int(pid), ctypes.byref(sid)):
            return False
        return int(sid.value) == own_session
    except Exception:
        return False


def find_session_wegame_processes(
    exe_names: Iterable[str] = WEGAME_SESSION_PROCESS_NAMES,
) -> list[str]:
    """返回当前 Windows 会话内仍在运行的 WeGame 相关进程名。"""
    if os.name != "nt":
        return []
    try:
        import psutil
    except ImportError:
        return []

    allowed = {name.casefold() for name in exe_names}
    own_session = _current_session_id()
    found: list[str] = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            name = (proc.info.get("name") or "").strip()
            pid = int(proc.info.get("pid") or 0)
        except Exception:
            continue
        if not name or name.casefold() not in allowed or pid <= 0:
            continue
        if _pid_in_session(pid, own_session):
            found.append(name.casefold())
    return found


def find_session_wegame_windows(
    exe_names: Iterable[str] = _WEGAME_UI_EXE_NAMES,
) -> list[WeGameWindow]:
    """枚举当前 Windows 会话内可见的 WeGame / 启动器窗口。"""
    if os.name != "nt":
        return []
    try:
        import ctypes.wintypes as wintypes
        import psutil
    except Exception:
        return []

    user32 = ctypes.windll.user32
    allowed = {name.casefold() for name in exe_names}
    own_session = _current_session_id()
    windows: list[WeGameWindow] = []
    pid_exe_cache: dict[int, tuple[bool, str]] = {}

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def enum_callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_val = int(pid.value)
        cached = pid_exe_cache.get(pid_val)
        if cached is None:
            in_sess = _pid_in_session(pid_val, own_session)
            exe_name = ""
            if in_sess:
                try:
                    exe_path = psutil.Process(pid_val).exe() or ""
                    exe_name = os.path.basename(exe_path).casefold()
                except Exception:
                    exe_name = ""
            cached = (in_sess, exe_name)
            pid_exe_cache[pid_val] = cached
        in_sess, exe_name = cached
        if not in_sess or exe_name not in allowed:
            return True
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        width = max(0, rect.right - rect.left)
        height = max(0, rect.bottom - rect.top)
        if width < 80 or height < 50:
            return True
        windows.append(
            WeGameWindow(
                pid_val,
                exe_name,
                title,
                width,
                height,
                hwnd=int(hwnd),
                left=int(rect.left),
                top=int(rect.top),
            )
        )
        return True

    user32.EnumWindows(enum_callback, 0)
    windows.sort(key=lambda w: w.width * w.height, reverse=True)
    return windows


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", ctypes.c_uint32 * 3),
    ]


class _WgKEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _WgMOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_long),
        ("dy", ctypes.c_long),
        ("mouseData", ctypes.c_ulong),
        ("dwFlags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _WgHARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_ulong),
        ("wParamL", ctypes.c_ushort),
        ("wParamH", ctypes.c_ushort),
    ]


class _WgINPUTUnion(ctypes.Union):
    _fields_ = [
        ("mi", _WgMOUSEINPUT),
        ("ki", _WgKEYBDINPUT),
        ("hi", _WgHARDWAREINPUT),
    ]


class _WgINPUT(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_ulong),
        ("union", _WgINPUTUnion),
    ]


def capture_window_bgr(win: WeGameWindow) -> Any:
    """捕获 WeGame/启动器窗口当前 BGR 画面；非 Windows 或无效窗口返回 None。"""
    if os.name != "nt" or win.hwnd <= 0 or win.width < 200 or win.height < 120:
        return None
    try:
        import numpy as np
    except Exception:
        return None

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    w, h = int(win.width), int(win.height)
    hwnd = int(win.hwnd)
    src_dc = 0
    mem_dc = 0
    hbmp = 0
    old_obj = 0
    screen_dc = 0
    try:
        # PrintWindow is a synchronous cross-process message: against a hung
        # (not responding) WeGame window it can block this thread for a long
        # time.  IsHungAppWindow just reads the window's hung flag, so check it
        # first and simply skip this capture round when the window is hung.
        try:
            if bool(user32.IsHungAppWindow(hwnd)):
                return None
        except Exception:
            pass
        src_dc = user32.GetWindowDC(hwnd)
        if not src_dc:
            return None
        mem_dc = gdi32.CreateCompatibleDC(src_dc)
        if not mem_dc:
            return None

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB

        bits_ptr = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), 0, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            return None
        old_obj = gdi32.SelectObject(mem_dc, hbmp)

        ok_pw = bool(user32.PrintWindow(hwnd, mem_dc, 2))
        buf_size = w * h * 4
        raw = (ctypes.c_uint8 * buf_size).from_address(bits_ptr.value)
        bgra = np.ctypeslib.as_array(raw).reshape((h, w, 4)).copy()
        bgr = bgra[:, :, :3]

        pw_mean = float(bgr.mean())
        pw_std = float(bgr.std())
        if (not ok_pw) or pw_mean < 3.0 or pw_std < 2.0:
            screen_dc = user32.GetDC(0)
            if screen_dc:
                gdi32.BitBlt(mem_dc, 0, 0, w, h, screen_dc, int(win.left), int(win.top), 0x00CC0020)
                raw = (ctypes.c_uint8 * buf_size).from_address(bits_ptr.value)
                bgra = np.ctypeslib.as_array(raw).reshape((h, w, 4)).copy()
                bgr = bgra[:, :, :3]

        if float(bgr.mean()) < 1.0:
            return None
        return np.ascontiguousarray(bgr)
    except Exception:
        return None
    finally:
        try:
            if mem_dc and old_obj:
                gdi32.SelectObject(mem_dc, old_obj)
            if hbmp:
                gdi32.DeleteObject(hbmp)
            if mem_dc:
                gdi32.DeleteDC(mem_dc)
            if screen_dc:
                user32.ReleaseDC(0, screen_dc)
            if src_dc:
                user32.ReleaseDC(hwnd, src_dc)
        except Exception:
            pass


@dataclass(frozen=True)
class _OcrHit:
    text: str
    box: tuple[float, float, float, float] | None = None  # x1, y1, x2, y2


def _normalize_ocr_box(raw: Any) -> tuple[float, float, float, float] | None:
    """将各种 OCR 框格式统一成 `(x1, y1, x2, y2)` 像素坐标。"""
    if raw is None:
        return None
    if isinstance(raw, dict):
        for kx1, ky1, kx2, ky2 in (
            ("x1", "y1", "x2", "y2"),
            ("left", "top", "right", "bottom"),
            ("xmin", "ymin", "xmax", "ymax"),
        ):
            if all(k in raw for k in (kx1, ky1, kx2, ky2)):
                try:
                    x1, y1, x2, y2 = (
                        float(raw[kx1]),
                        float(raw[ky1]),
                        float(raw[kx2]),
                        float(raw[ky2]),
                    )
                    if x2 >= x1 and y2 >= y1:
                        return (x1, y1, x2, y2)
                except (TypeError, ValueError):
                    pass
        if all(k in raw for k in ("x", "y", "w", "h")):
            try:
                x, y, bw, bh = float(raw["x"]), float(raw["y"]), float(raw["w"]), float(raw["h"])
                if bw > 0 and bh > 0:
                    return (x, y, x + bw, y + bh)
            except (TypeError, ValueError):
                pass
        if all(k in raw for k in ("x", "y", "width", "height")):
            try:
                x, y = float(raw["x"]), float(raw["y"])
                bw, bh = float(raw["width"]), float(raw["height"])
                if bw > 0 and bh > 0:
                    return (x, y, x + bw, y + bh)
            except (TypeError, ValueError):
                pass
        for key in ("points", "polygon", "pos"):
            if key in raw:
                normalized = _normalize_ocr_box(raw[key])
                if normalized is not None:
                    return normalized
        return None
    if all(hasattr(raw, attr) for attr in ("x", "y", "width", "height")):
        try:
            x, y = float(raw.x), float(raw.y)
            bw, bh = float(raw.width), float(raw.height)
            if bw > 0 and bh > 0:
                return (x, y, x + bw, y + bh)
        except (TypeError, ValueError, AttributeError):
            pass
    if isinstance(raw, (list, tuple)):
        # 4 点多边形 [[x, y], ...]（RapidOCR / ONNXRapidOCR 输出）
        if len(raw) >= 3 and all(
            isinstance(pt, (list, tuple)) and len(pt) >= 2 for pt in raw
        ):
            try:
                xs = [float(pt[0]) for pt in raw]
                ys = [float(pt[1]) for pt in raw]
                return (min(xs), min(ys), max(xs), max(ys))
            except (TypeError, ValueError):
                pass
        if len(raw) == 4 and all(isinstance(v, (int, float)) for v in raw):
            x1, y1, x2, y2 = (float(v) for v in raw)
            if x2 >= x1 and y2 >= y1:
                return (x1, y1, x2, y2)
            # 兼容 (x, y, w, h)
            if x1 >= 0 and y1 >= 0 and x2 > 0 and y2 > 0:
                return (x1, y1, x1 + x2, y1 + y2)
    return None


def _coerce_ocr_hit(item: Any) -> _OcrHit | None:
    """尝试把单条 OCR 输出转换为 `_OcrHit`；无法识别则返回 None 交由递归处理。"""
    if isinstance(item, str):
        text = item.strip()
        return _OcrHit(text) if text else None
    if isinstance(item, dict):
        raw_text = item.get("text", item.get("txt", item.get("name", item.get("label", ""))))
        if isinstance(raw_text, (list, tuple)):
            raw_text = " ".join(str(t) for t in raw_text)
        text = str(raw_text or "").strip()
        if not text:
            return None
        box = None
        for key in ("box", "bbox", "rect", "position", "pos", "points", "polygon"):
            if key in item:
                box = _normalize_ocr_box(item[key])
                if box is not None:
                    break
        if box is None:
            box = _normalize_ocr_box(item)
        return _OcrHit(text, box)
    if all(hasattr(item, attr) for attr in ("name", "x", "y", "width", "height")):
        text = str(getattr(item, "name", "") or "").strip()
        if not text:
            return None
        return _OcrHit(text, _normalize_ocr_box(item))
    if isinstance(item, (list, tuple)):
        # (box, (text, confidence))
        if (
            len(item) >= 2
            and isinstance(item[1], (list, tuple))
            and item[1]
            and isinstance(item[1][0], str)
        ):
            text = str(item[1][0] or "").strip()
            if text:
                return _OcrHit(text, _normalize_ocr_box(item[0]))
            return None
        # (text, box)
        if (
            len(item) == 2
            and isinstance(item[0], str)
            and not isinstance(item[1], str)
        ):
            text = item[0].strip()
            box = _normalize_ocr_box(item[1])
            if text and box is not None:
                return _OcrHit(text, box)
            return None
        # (box, text, confidence)
        if len(item) >= 3 and isinstance(item[1], str) and isinstance(item[2], (int, float)):
            text = item[1].strip()
            if text:
                return _OcrHit(text, _normalize_ocr_box(item[0]))
            return None
        # (box, text)
        if (
            len(item) == 2
            and isinstance(item[1], str)
            and not isinstance(item[0], str)
        ):
            text = item[1].strip()
            box = _normalize_ocr_box(item[0])
            if text and box is not None:
                return _OcrHit(text, box)
            return None
    return None


def _extract_ocr_hits(res: Any, _depth: int = 0) -> list[_OcrHit]:
    """兼容 onnxocr / RapidOCR / PaddleOCR / dgocr 及测试回调的输出格式。"""
    if res is None or _depth > 6:
        return []
    if isinstance(res, _OcrHit):
        return [res] if res.text.strip() else []
    if isinstance(res, str):
        text = res.strip()
        return [_OcrHit(text)] if text else []

    # RapidOCR 新版本输出对象：.txts / .boxes / .scores
    txts = getattr(res, "txts", None)
    boxes = getattr(res, "boxes", None)
    if (
        not isinstance(res, (dict, list, tuple, str))
        and txts is not None
        and boxes is not None
    ):
        hits: list[_OcrHit] = []
        try:
            for txt, box in zip(list(txts), list(boxes)):
                text = str(txt or "").strip()
                if text:
                    hits.append(_OcrHit(text, _normalize_ocr_box(box)))
        except Exception:
            return []
        return hits

    if isinstance(res, dict):
        if "rec_texts" in res:
            texts = res.get("rec_texts") or []
            rec_boxes = res.get("rec_boxes")
            if rec_boxes is None:
                rec_boxes = res.get("boxes")
            hits = []
            for idx, txt in enumerate(list(texts)):
                text = str(txt or "").strip()
                if not text:
                    continue
                box = None
                if rec_boxes is not None and idx < len(rec_boxes):
                    box = _normalize_ocr_box(rec_boxes[idx])
                hits.append(_OcrHit(text, box))
            return hits
        hit = _coerce_ocr_hit(res)
        if hit is not None:
            return [hit]
        out: list[_OcrHit] = []
        for value in res.values():
            out.extend(_extract_ocr_hits(value, _depth + 1))
        return out

    if isinstance(res, (list, tuple)):
        hits = []
        for elem in res:
            if isinstance(elem, _OcrHit):
                if elem.text.strip():
                    hits.append(elem)
                continue
            if isinstance(elem, str):
                text = elem.strip()
                if text:
                    hits.append(_OcrHit(text))
                continue
            hit = _coerce_ocr_hit(elem)
            if hit is not None:
                hits.append(hit)
                continue
            hits.extend(_extract_ocr_hits(elem, _depth + 1))
        return hits

    hit = _coerce_ocr_hit(res)
    return [hit] if hit is not None else []


def _get_initialized_ocr_lib() -> Any:
    """获取 ok-script 已初始化好的 OCR 引擎，避免冷启动加载模型。"""
    ok_mod = sys.modules.get("ok")
    if ok_mod is None:
        return None
    executor = getattr(getattr(ok_mod, "og", None), "executor", None)
    if executor is None:
        return None
    for attr in ("ocr_libs", "_ocr_lib"):
        mapping = getattr(executor, attr, None)
        if isinstance(mapping, dict) and mapping:
            lib = mapping.get("default") or next(iter(mapping.values()), None)
            if lib is not None:
                return lib
    getter = getattr(executor, "ocr_lib", None)
    if callable(getter):
        try:
            return getter("default")
        except Exception:
            return None
    return None


def _invoke_ocr_lib(lib: Any, crop_bgr: Any) -> list[_OcrHit]:
    attempts: list[Callable[[], Any]] = []
    ocr_method = getattr(lib, "ocr", None)
    if callable(ocr_method):
        attempts.append(lambda: ocr_method(crop_bgr))
    if callable(lib):
        attempts.append(lambda: lib(crop_bgr))
    predict = getattr(lib, "predict", None)
    if callable(predict):
        attempts.append(lambda: predict(crop_bgr))
    run = getattr(lib, "run", None)
    if callable(run):
        attempts.append(lambda: run(crop_bgr))
    for attempt in attempts:
        try:
            res = attempt()
        except Exception:
            continue
        return _extract_ocr_hits(res)
    return []


def _try_ocr_crop_boxes(crop_bgr: Any) -> list[_OcrHit]:
    """复用 ok-script 已初始化 OCR 引擎识别裁剪图，返回带框文本结果。"""
    lib = _get_initialized_ocr_lib()
    if lib is None:
        return []
    try:
        return _invoke_ocr_lib(lib, crop_bgr)
    except Exception:
        return []


def _try_ocr_crop(crop_bgr: Any) -> list[str]:
    """仅复用 ok-script 已初始化好的 OCR 引擎识别按钮文字，避免冷启动模型。"""
    return [hit.text for hit in _try_ocr_crop_boxes(crop_bgr)]


def _button_geometry_valid(bx: int, by: int, bw: int, bh: int, area: int, w: int, h: int) -> bool:
    if not (max(60, int(0.10 * w)) <= bw <= int(0.36 * w)):
        return False
    if not (max(20, int(0.04 * h)) <= bh <= int(0.14 * h)):
        return False
    aspect = bw / float(max(1, bh))
    if not (2.0 <= aspect <= 8.5):
        return False
    solidity = area / float(max(1, bw * bh))
    return solidity >= 0.45


def find_wegame_launch_button(
    frame_bgr: Any,
    *,
    ocr_fn: Callable[[Any], Any] | None = None,
) -> tuple[int, int, int, int] | None:
    """在 WeGame 游戏详情页右下角检测金橙色「⚡ 启动」大按钮，返回 `(cx, cy, w, h)` 或 None。

    路径 1：HSV 颜色 + 形态学闭运算 + 连通域形态校验 + 禁止词 OCR 拦截；
    路径 2：颜色路径未命中时，在右下角 ROI 做带框 OCR 兜底，匹配「启动 / 开始游戏」并拦截禁止词。
    """
    try:
        import numpy as np
    except Exception:
        return None
    if not isinstance(frame_bgr, np.ndarray) or frame_bgr.ndim < 3:
        return None
    h, w = int(frame_bgr.shape[0]), int(frame_bgr.shape[1])
    if h < 200 or w < 320:
        return None

    rx1 = int(_WEGAME_LAUNCH_ROI[0] * w)
    ry1 = int(_WEGAME_LAUNCH_ROI[1] * h)
    rx2 = int(_WEGAME_LAUNCH_ROI[2] * w)
    ry2 = int(_WEGAME_LAUNCH_ROI[3] * h)
    crop = frame_bgr[ry1:ry2, rx1:rx2, :3]
    if crop.size == 0:
        return None

    try:
        import cv2
    except Exception:
        cv2 = None  # type: ignore[assignment]

    reader = ocr_fn if ocr_fn is not None else _try_ocr_crop_boxes

    candidates: list[tuple[int, int, int, int, int]] = []
    if cv2 is not None:
        hsv = cv2.cvtColor(np.ascontiguousarray(crop), cv2.COLOR_BGR2HSV)
        H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        mask = ((H >= 8) & (H <= 42) & (S >= 95) & (V >= 150)).astype(np.uint8) * 255
        kernel_size = max(3, int(round(min(w, h) * 0.014)))
        if kernel_size % 2 == 0:
            kernel_size += 1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel_size, kernel_size))
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)
        num, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for idx in range(1, int(num)):
            candidates.append(
                (
                    int(stats[idx][4]),
                    int(stats[idx][0]),
                    int(stats[idx][1]),
                    int(stats[idx][2]),
                    int(stats[idx][3]),
                )
            )
    else:
        b = crop[:, :, 0].astype(np.int16)
        g = crop[:, :, 1].astype(np.int16)
        r = crop[:, :, 2].astype(np.int16)
        mask = (r >= 160) & (g >= 100) & (b <= 130) & ((r - b) >= 70)
        ys, xs = np.nonzero(mask)
        if ys.size:
            bx, by = int(xs.min()), int(ys.min())
            bw = int(xs.max()) - bx + 1
            bh = int(ys.max()) - by + 1
            area = int(mask[by : by + bh, bx : bx + bw].sum())
            candidates.append((area, bx, by, bw, bh))

    candidates.sort(reverse=True)
    for area, bx, by, bw, bh in candidates:
        if not _button_geometry_valid(bx, by, bw, bh, area, w, h):
            continue
        abs_x = rx1 + bx
        abs_y = ry1 + by
        px1 = max(0, abs_x - 8)
        py1 = max(0, abs_y - 6)
        px2 = min(w, abs_x + bw + 8)
        py2 = min(h, abs_y + bh + 6)
        btn_crop = frame_bgr[py1:py2, px1:px2, :3]

        try:
            texts = [hit.text for hit in _extract_ocr_hits(reader(btn_crop))]
        except Exception:
            texts = []
        if texts:
            joined = "".join(str(t) for t in texts)
            if any(tok in joined for tok in _WEGAME_FORBIDDEN_BTN_TEXTS):
                continue

        return (abs_x + bw // 2, abs_y + bh // 2, bw, bh)

    # 路径 2：颜色路径未命中时，对右下角 ROI 做带框 OCR 兜底
    try:
        roi_hits = _extract_ocr_hits(reader(crop))
    except Exception:
        roi_hits = []
    roi_w = max(1, rx2 - rx1)
    roi_h = max(1, ry2 - ry1)
    for hit in roi_hits:
        text = hit.text.strip()
        if not text:
            continue
        if any(tok in text for tok in _WEGAME_FORBIDDEN_BTN_TEXTS):
            continue
        if not any(tok in text for tok in _WEGAME_LAUNCH_BTN_TEXTS):
            continue
        box = hit.box
        if box is None:
            continue
        x1, y1, x2, y2 = box
        if (
            -2 <= x1 < x2 <= roi_w + 2
            and -2 <= y1 < y2 <= roi_h + 2
        ):
            ax1, ay1, ax2, ay2 = rx1 + x1, ry1 + y1, rx1 + x2, ry1 + y2
        elif 0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h:
            # 兼容回调直接返回整帧坐标
            ax1, ay1, ax2, ay2 = x1, y1, x2, y2
        else:
            continue
        ax1 = max(0.0, ax1)
        ay1 = max(0.0, ay1)
        ax2 = min(float(w), ax2)
        ay2 = min(float(h), ay2)
        bw = int(round(ax2 - ax1))
        bh = int(round(ay2 - ay1))
        if bw <= 0 or bh <= 0:
            continue
        cx = int(round((ax1 + ax2) / 2.0))
        cy = int(round((ay1 + ay2) / 2.0))
        if not (rx1 <= cx <= rx2 and ry1 <= cy <= ry2):
            continue
        return (cx, cy, bw, bh)

    return None


def _activate_foreground_window(hwnd: int) -> bool:
    """尽最大努力把目标窗口切到前台；兼容 Windows 前台锁（AttachThreadInput 兜底）。"""
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    try:
        user32.BringWindowToTop(hwnd)
    except Exception:
        pass
    try:
        if user32.SetForegroundWindow(hwnd):
            return True
    except Exception:
        pass

    fg_hwnd = 0
    fg_tid = 0
    cur_tid = 0
    attached = False
    try:
        fg_hwnd = int(user32.GetForegroundWindow() or 0)
        cur_tid = int(kernel32.GetCurrentThreadId())
        fg_tid = int(user32.GetWindowThreadProcessId(fg_hwnd, None) or 0) if fg_hwnd else 0
        if fg_tid and cur_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False
    finally:
        if attached:
            try:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
            except Exception:
                pass


def click_wegame_window_point(win: WeGameWindow, rel_x: int, rel_y: int) -> bool:
    """激活 WeGame 窗口并在客户端内安全点击目标像素，结束后恢复原鼠标位置。"""
    if os.name != "nt" or win.hwnd <= 0:
        return False
    import ctypes.wintypes as wintypes

    user32 = ctypes.windll.user32
    hwnd = int(win.hwnd)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    _activate_foreground_window(hwnd)
    time.sleep(0.08)

    old_pt = wintypes.POINT()
    has_old = bool(user32.GetCursorPos(ctypes.byref(old_pt)))
    target_x = int(win.left) + int(rel_x)
    target_y = int(win.top) + int(rel_y)
    try:
        user32.SetCursorPos(target_x, target_y)
        time.sleep(0.05)

        down = _WgINPUT()
        down.type = 0  # INPUT_MOUSE
        down.union.mi = _WgMOUSEINPUT(0, 0, 0, 0x0002, 0, 0)  # MOUSEEVENTF_LEFTDOWN
        user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(_WgINPUT))
        time.sleep(0.06)

        up = _WgINPUT()
        up.type = 0
        up.union.mi = _WgMOUSEINPUT(0, 0, 0, 0x0004, 0, 0)  # MOUSEEVENTF_LEFTUP
        user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(_WgINPUT))
        time.sleep(0.04)
        return True
    except Exception:
        return False
    finally:
        if has_old:
            try:
                user32.SetCursorPos(int(old_pt.x), int(old_pt.y))
            except Exception:
                pass


def _log_auto_click_diag(reason: str, win: WeGameWindow) -> None:
    """按节流间隔记录自动点击未命中的具体原因，避免静默失败。"""
    now = time.monotonic()
    with _STAGE_LOCK:
        last = _GUARD_STATE.get("last_auto_click_diag_at")
        if last is not None and (now - float(last)) < AUTO_CLICK_DIAG_INTERVAL_SECONDS:
            return
        _GUARD_STATE["last_auto_click_diag_at"] = now
    logger.info(
        f"wegame_guard: auto-click skipped ({reason}) on window "
        f"exe_name={win.exe_name!r} width={win.width} height={win.height} hwnd={win.hwnd}"
    )


def try_auto_click_wegame_launch(
    windows: Sequence[WeGameWindow],
    *,
    capture_fn: Callable[[WeGameWindow], Any] | None = None,
    detect_fn: Callable[[Any], tuple[int, int, int, int] | None] | None = None,
    click_fn: Callable[[WeGameWindow, int, int], bool] | None = None,
) -> bool:
    """扫描可见 WeGame 窗口，检测到右下角黄色「⚡ 启动」按钮时自动点击启动游戏。"""
    cap = capture_fn or capture_window_bgr
    det = detect_fn or find_wegame_launch_button
    clk = click_fn or click_wegame_window_point
    using_default_capture = capture_fn is None

    for win in windows:
        if win.width < 320 or win.height < 200:
            continue
        if using_default_capture and win.hwnd <= 0:
            continue
        frame = cap(win)
        if frame is None:
            _log_auto_click_diag("capture returned None", win)
            continue
        hit = det(frame)
        if hit is None:
            _log_auto_click_diag("launch button not detected", win)
            continue
        cx, cy, bw, bh = hit
        logger.info(
            f"wegame_guard: auto-clicking WeGame launch button at ({cx}, {cy}) "
            f"[{bw}x{bh}] on {win.exe_name!r}"
        )
        if clk(win, cx, cy):
            return True
        _log_auto_click_diag("click failed", win)
    return False


def _emit_notification(message: str, title: str) -> None:
    try:
        communicate = import_module("ok.core.events").communicate
        communicate.notification.emit(message, title, True, True, "start", None, None)
    except Exception:
        pass


def notify_wegame_login_wait(windows: Iterable[WeGameWindow], elapsed_seconds: float) -> None:
    lines = [
        f"WeGame / 启动器已打开 {elapsed_seconds:.0f} 秒，尚未检测到《胜利女神：新的希望》窗口。",
        "《胜利女神：新的希望》国服需要先登录 WeGame 才能正常进入游戏。",
        "请先在桌面分身（或当前桌面）的 WeGame 窗口完成账号/扫码登录；登录后会自动打开游戏并继续日常。",
    ]
    message = "\n".join(lines)
    logger.warning(f"wegame waiting for login/launch ({elapsed_seconds:.0f}s): {list(windows)}")
    now = time.monotonic()
    with _STAGE_LOCK:
        if now - float(_GUARD_STATE.get("last_notify_at", 0.0)) < RE_NOTIFY_SECONDS:
            return
        _GUARD_STATE["last_notify_at"] = now
    _emit_notification(message, "需要先登录 WeGame")


def prepare_launch_command(
    game_cmd: Any,
    arguments: str | None = None,
) -> tuple[Any, str | None, bool]:
    """在国服 WeGame 安装下避免直接裸拉 `nikke.exe`，并清理不适用的 DX11 参数。"""
    raw = str(game_cmd or "").strip().strip('"')
    if not raw or "://" in raw:
        return game_cmd, arguments, False

    cmd_path = raw
    is_wegame = is_launcher_exe_path(cmd_path) or is_wegame_install(cmd_path)
    if ntpath.basename(cmd_path).casefold() == "nikke.exe" and is_wegame:
        upgraded = resolve_launcher_exe_path(running_path=cmd_path)
        if upgraded:
            logger.info(f"wegame_guard: redirect direct nikke.exe -> {upgraded}")
            cmd_path = upgraded

    clean_args = arguments
    if is_launcher_exe_path(cmd_path):
        if clean_args and "-dx11" in clean_args.lower():
            filtered = [
                tok
                for tok in clean_args.split()
                if tok.lower() not in {"-dx11", "-d3d11", "-force-d3d11"}
            ]
            clean_args = " ".join(filtered) or None
        return cmd_path, clean_args, True

    return cmd_path, clean_args, is_wegame


def wrap_wegame_execute(current_execute: Callable[..., Any]) -> Callable[..., Any]:
    if getattr(current_execute, _EXECUTE_WRAP_MARKER, False):
        return current_execute

    @wraps(current_execute)
    def execute_via_wegame(game_cmd: Any, arguments: Any = None, start_method: str = "start") -> Any:
        prepared_cmd, prepared_args, is_wegame = prepare_launch_command(game_cmd, arguments)
        if is_wegame:
            set_wait_stage("正在拉起 WeGame（需已登录 WeGame 才能启动游戏）...")
        return current_execute(prepared_cmd, arguments=prepared_args, start_method=start_method)

    setattr(execute_via_wegame, _EXECUTE_WRAP_MARKER, True)
    return execute_via_wegame


def _get_default_hwnd_window() -> Any:
    og = import_module("ok").og
    return getattr(og.device_manager, "hwnd_window", None)


def _default_emit_starting(finished: bool, msg: str | None, remaining: int) -> None:
    try:
        communicate = import_module("ok.core.events").communicate
        communicate.starting_emulator.emit(finished, msg, remaining)
    except Exception:
        pass


def wait_for_started_window(
    controller: Any,
    *,
    get_hwnd_window: Callable[[], Any] | None = None,
    find_windows: Callable[[], list[WeGameWindow]] | None = None,
    find_processes: Callable[[], list[str]] | None = None,
    emit_starting: Callable[[bool, str | None, int], Any] | None = None,
    notify: Callable[[list[WeGameWindow], float], None] | None = None,
    try_auto_click: Callable[[list[WeGameWindow]], bool] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    grace_seconds: float | None = None,
    max_wait_seconds: float | None = None,
    post_login_grace_seconds: float = DEFAULT_POST_LOGIN_GRACE_SECONDS,
) -> bool:
    """等待 `nikke.exe` 窗口出现并稳定；若 WeGame 仍在登录或待启动页，则自动尝试点「启动」并动态延长超时。"""
    hwnd_getter = get_hwnd_window or _get_default_hwnd_window
    window_finder = find_windows or find_session_wegame_windows
    proc_finder = find_processes or find_session_wegame_processes
    emitter = emit_starting or _default_emit_starting
    notifier = notify or notify_wegame_login_wait
    auto_clicker = (
        try_auto_click
        if try_auto_click is not None
        else (try_auto_click_wegame_launch if get_wegame_auto_click_enabled() else None)
    )

    start = clock()
    base_timeout = max(1.0, float(getattr(controller, "start_timeout", 120.0) or 120.0))
    max_wait = max(
        base_timeout,
        get_wegame_wait_seconds() if max_wait_seconds is None else float(max_wait_seconds),
    )
    grace = get_wegame_grace_seconds() if grace_seconds is None else max(0.5, float(grace_seconds))
    base_deadline = start + base_timeout
    max_deadline = start + max_wait

    min_width, min_height = getattr(controller, "STARTED_WINDOW_MIN_SIZE", (100, 100))
    stable_seconds = max(0.0, float(getattr(controller, "STARTED_WINDOW_STABLE_SECONDS", 2.0)))
    poll_interval = max(0.05, float(getattr(controller, "STARTED_WINDOW_POLL_INTERVAL", 0.2)))

    stable_size: tuple[int, int] | None = None
    stable_since: float | None = None
    wegame_visible_since: float | None = None
    last_visible_at: float | None = None
    last_process_at: float | None = None
    last_notified_at: float | None = None
    auto_click_attempts = 0
    last_auto_click_at: float | None = None
    last_auto_click_probe_at: float | None = None
    last_emit_at = start - 2.0
    next_guard_poll_at = start

    exit_event = getattr(controller, "exit_event", None)
    try:
        while not (exit_event is not None and exit_event.is_set()):
            now = clock()
            hwnd_window = hwnd_getter()
            if hwnd_window is not None:
                hwnd_window.do_update_window_size()
                size = (int(hwnd_window.width), int(hwnd_window.height))
                if hwnd_window.hwnd and size[0] >= min_width and size[1] >= min_height:
                    if size != stable_size:
                        logger.info(
                            f"waiting for started window to stabilize, current size {size[0]}x{size[1]}"
                        )
                        stable_size = size
                        stable_since = now
                    elif stable_since is not None and (now - stable_since >= stable_seconds):
                        logger.info(
                            f"started window size stable for {stable_seconds:g}s: {size[0]}x{size[1]}"
                        )
                        return True
                else:
                    stable_size = None
                    stable_since = None

            if now >= next_guard_poll_at:
                next_guard_poll_at = now + 1.0
                windows = window_finder()
                procs = proc_finder() if not windows else []
                if windows:
                    if wegame_visible_since is None:
                        wegame_visible_since = now
                        logger.info(f"wegame/launcher window visible: {windows[0]}")
                    last_visible_at = now
                    last_process_at = now
                    elapsed_visible = now - wegame_visible_since
                    if (
                        auto_clicker is not None
                        and auto_click_attempts < AUTO_CLICK_MAX_ATTEMPTS
                        and elapsed_visible >= AUTO_CLICK_SETTLE_SECONDS
                        and (
                            last_auto_click_at is None
                            or (now - last_auto_click_at >= AUTO_CLICK_COOLDOWN_SECONDS)
                        )
                        and (
                            last_auto_click_probe_at is None
                            or (now - last_auto_click_probe_at >= AUTO_CLICK_PROBE_INTERVAL_SECONDS)
                        )
                    ):
                        last_auto_click_probe_at = now
                        clicked = bool(auto_clicker(windows))
                        if clicked:
                            auto_click_attempts += 1
                            last_auto_click_at = now
                            set_wait_stage(
                                "已自动点击 WeGame「启动」按钮，等待《胜利女神：新的希望》启动..."
                            )
                    if elapsed_visible >= grace:
                        set_wait_stage("等待 WeGame 登录后启动《胜利女神：新的希望》...")
                        if last_notified_at is None or (now - last_notified_at >= RE_NOTIFY_SECONDS):
                            last_notified_at = now
                            notifier(windows, elapsed_visible)
                else:
                    wegame_visible_since = None
                    if procs:
                        last_process_at = now
                        if not current_wait_stage():
                            set_wait_stage("WeGame 正在启动《胜利女神：新的希望》...")

            effective_deadline = base_deadline
            if last_visible_at is not None:
                effective_deadline = max(
                    effective_deadline,
                    min(max_deadline, last_visible_at + float(post_login_grace_seconds)),
                )
            elif last_process_at is not None:
                effective_deadline = max(
                    effective_deadline,
                    min(max_deadline, last_process_at + DEFAULT_PROCESS_GRACE_SECONDS),
                )

            remaining = effective_deadline - now
            if now - last_emit_at >= 2.0:
                last_emit_at = now
                emitter(False, None, max(0, int(remaining)))

            if remaining <= 0:
                if last_visible_at is not None:
                    timeout_msg = "等待 WeGame 登录或拉起《胜利女神：新的希望》超时，请确认已在 WeGame 完成登录并重试。"
                else:
                    tr_fn = getattr(controller, "tr", lambda text: text)
                    timeout_msg = tr_fn("Start game timeout!")
                emitter(True, timeout_msg, 0)
                return False

            sleep(poll_interval)
    finally:
        clear_wait_stage()

    return False


def enable_wegame_launch_guard() -> bool:
    """将 WeGame 启动器重定向与登录等待守卫安全挂载到 ok-script StartController。"""
    try:
        start_controller = import_module("ok.core.start_controller")
    except ImportError:
        return False

    current_execute = getattr(start_controller, "execute", None)
    if callable(current_execute) and not getattr(current_execute, _EXECUTE_WRAP_MARKER, False):
        start_controller.execute = wrap_wegame_execute(current_execute)

    ctrl_cls = getattr(start_controller, "StartController", None)
    if ctrl_cls is not None:
        current_wait = getattr(ctrl_cls, "_wait_until_started_window_stable", None)
        if callable(current_wait) and not getattr(current_wait, _WAIT_WRAP_MARKER, False):

            def _wait_with_wegame_guard(self: Any) -> bool:
                return wait_for_started_window(self)

            setattr(_wait_with_wegame_guard, _WAIT_WRAP_MARKER, True)
            setattr(_wait_with_wegame_guard, "_yes_nk_original", current_wait)
            ctrl_cls._wait_until_started_window_stable = _wait_with_wegame_guard
    return True
