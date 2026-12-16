"""开发者调试用全流程帧录制与识别/动作流水记录器（对齐 YES-BD2 utils/frame_recorder.py 并增强动作追踪）。

开启方式：
1. 在桌面端「问题排查」页点击「开启全流程录帧」（会写入 `yes_nk_config.json` 并同步到桌面分身）；
2. 设置环境变量 `NK_RECORD_FRAMES=<目录>`（或 `YES_NK_RECORD_FRAMES`）；
3. 启动参数 `--record-frames [目录]`。

开启后：
- 仅当抓到的画面相对上一保存帧均值变化 >= `NEW_FRAME_MIN_DIFF` 时，才保存 PNG（上限 `SAVE_MAX_SIZE`，最多 `MAX_FRAMES` 张）；
- 每次 `find_one`、`ocr`、`click_box`、`click_relative`、`send_key` 都会往 `reads.jsonl` 追加一行结构化记录。
"""

from __future__ import annotations

import atexit
import functools
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any

import cv2
import numpy as np

from yes_nk.utils import image_io, test_run

ENV = "NK_RECORD_FRAMES"
LEGACY_ENV = "BD2_RECORD_FRAMES"
MAX_FRAMES = 1500
SAVE_MAX_SIZE = (1920, 1080)
NEW_FRAME_MIN_DIFF = 3.0

_lock = threading.Lock()
_state: dict[str, Any] = {
    "dir": None,
    "count": 0,
    "reads": 0,
    "thumb": None,
    "name": None,
    "installed": False,
}
_depth = threading.local()


def default_record_dir() -> Path:
    """默认全流程录帧输出根目录。"""
    if test_run.active():
        return test_run.scratch() / "screenshots" / "recorded_frames"
    from yes_nk.config import PROJECT_ROOT

    return PROJECT_ROOT / "screenshots" / "recorded_frames"


def _override_config_path(config_path: Path | None = None) -> Path | None:
    if config_path is not None:
        return Path(config_path)
    if test_run.active():
        return None
    from yes_nk.config import USER_OVERRIDE_CONFIG

    return USER_OVERRIDE_CONFIG


def configured_enabled(config_path: Path | None = None) -> bool:
    """从 yes_nk_config.json 读取是否勾选了持久化全流程录帧开关。"""
    path = _override_config_path(config_path)
    if path is None or not path.exists():
        return False
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    ui = payload.get("ui")
    if not isinstance(ui, dict):
        return False
    return bool(ui.get("record_frames", False))


def set_configured_enabled(enabled: bool, config_path: Path | None = None) -> bool:
    """将全流程录帧开关写入 yes_nk_config.json（供重启与桌面分身子进程继承）。"""
    path = _override_config_path(config_path)
    if path is None:
        return False
    try:
        payload: dict[str, Any] = {}
        if path.exists():
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                payload = raw
        ui = payload.get("ui")
        if not isinstance(ui, dict):
            ui = {}
            payload["ui"] = ui
        ui["record_frames"] = bool(enabled)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return True
    except (OSError, ValueError):
        return False


def folder() -> Path | None:
    """当前录制目录；未开启返回 None。"""
    with _lock:
        return _state["dir"]


def is_active() -> bool:
    return folder() is not None


def session_stats() -> dict[str, Any]:
    """返回当前录帧会话状态与已写入帧数/记录条数。"""
    with _lock:
        target = _state["dir"]
        return {
            "active": target is not None,
            "dir": str(target) if target is not None else None,
            "frames": int(_state["count"]),
            "reads": int(_state["reads"]),
        }


def _thumb(frame: np.ndarray) -> np.ndarray:
    return frame[::16, ::16, :3].astype(np.float32).mean(axis=2)


def frame_name(frame: Any) -> str | None:
    """将整帧（非小裁剪块）去重落盘并返回文件名，未开启或超限返回 None。"""
    if frame is None or getattr(frame, "ndim", 0) != 3:
        return None
    shape = getattr(frame, "shape", ())
    if len(shape) < 3 or shape[0] < 200 or shape[1] < 300:
        return None
    with _lock:
        target_dir = _state["dir"]
        if target_dir is None:
            return None
        thumb = _thumb(frame)
        last = _state["thumb"]
        if (
            last is not None
            and last.shape == thumb.shape
            and float(np.abs(last - thumb).mean()) < NEW_FRAME_MIN_DIFF
        ):
            return _state["name"]
        if _state["count"] >= MAX_FRAMES:
            return None
        _state["count"] += 1
        name = f"{_state['count']:05d}_{shape[1]}x{shape[0]}.png"
        _state["thumb"], _state["name"] = thumb, name

    image = frame[:, :, :3]
    width, height = SAVE_MAX_SIZE
    if image.shape[1] > width or image.shape[0] > height:
        image = cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA)
    image_io.write(target_dir / name, image, [cv2.IMWRITE_PNG_COMPRESSION, 3])
    return name


def _format_box(box: Any) -> str:
    if box is None:
        return ""
    if isinstance(box, (tuple, list)):
        return ",".join(str(x) for x in box)
    name = getattr(box, "name", "")
    coords = [
        getattr(box, "x", None),
        getattr(box, "y", None),
        getattr(box, "width", None),
        getattr(box, "height", None),
    ]
    if all(v is not None for v in coords):
        tag = f"{name}@" if name else ""
        return f"{tag}{coords[0]},{coords[1]},{coords[2]}x{coords[3]}"
    return str(box)


def note(kind: str, frame: Any, **fields: Any) -> None:
    """向 reads.jsonl 追加一条识别/OCR/动作记录。"""
    target_dir = folder()
    if target_dir is None:
        return
    try:
        fname = frame_name(frame)
        row = {"t": round(time.time(), 2), "kind": kind, "frame": fname, **fields}
        with _lock:
            current_dir = _state["dir"]
            if current_dir is None:
                return
            with open(current_dir / "reads.jsonl", "a", encoding="utf-8") as out:
                out.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
            _state["reads"] = int(_state["reads"]) + 1
    except Exception:
        pass


def _resolve_task_frame(task: Any, explicit: Any = None) -> Any:
    if explicit is not None:
        return explicit
    executor = getattr(task, "executor", None)
    if executor is not None:
        frame = getattr(executor, "_frame", None)
        if frame is not None:
            return frame
        frame = getattr(executor, "frame", None)
        if frame is not None:
            return frame
    return getattr(task, "frame", None)


def _wrap_find_one(task_class: type[Any]) -> None:
    original = task_class.find_one
    if getattr(original, "_yes_nk_recorded", False):
        return

    @functools.wraps(original)
    def find_one(self: Any, feature_name: str, *args: Any, **kwargs: Any) -> Any:
        depth = getattr(_depth, "n", 0)
        _depth.n = depth + 1
        try:
            hit = original(self, feature_name, *args, **kwargs)
        finally:
            _depth.n = depth
        if depth == 0 and is_active():
            frame = _resolve_task_frame(self, kwargs.get("frame"))
            conf = getattr(hit, "confidence", None) if hit is not None else None
            box_info = (
                [
                    int(getattr(hit, "x", 0)),
                    int(getattr(hit, "y", 0)),
                    int(getattr(hit, "width", 0)),
                    int(getattr(hit, "height", 0)),
                ]
                if hit is not None and hasattr(hit, "x")
                else None
            )
            note(
                "find_one",
                frame,
                task=str(getattr(self, "name", "") or ""),
                feature=str(feature_name or ""),
                threshold=kwargs.get("threshold"),
                roi=_format_box(kwargs.get("box")),
                matched=hit is not None,
                score=round(float(conf), 4) if isinstance(conf, (int, float)) else None,
                hit_box=box_info,
            )
        return hit

    find_one._yes_nk_recorded = True  # type: ignore[attr-defined]
    task_class.find_one = find_one


def _serialize_match(match_val: Any) -> Any:
    if isinstance(match_val, re.Pattern):
        return match_val.pattern
    if isinstance(match_val, (list, tuple)):
        return [m.pattern if isinstance(m, re.Pattern) else m for m in match_val]
    return match_val


def _wrap_ocr(task_class: type[Any]) -> None:
    original = task_class.ocr
    if getattr(original, "_yes_nk_recorded", False):
        return

    @functools.wraps(original)
    def ocr(self: Any, *args: Any, **kwargs: Any) -> Any:
        depth = getattr(_depth, "n", 0)
        _depth.n = depth + 1
        try:
            boxes = original(self, *args, **kwargs)
        finally:
            _depth.n = depth
        if depth == 0 and is_active():
            frame = _resolve_task_frame(self, kwargs.get("frame"))
            box_arg = kwargs.get("box")
            note(
                "ocr",
                frame,
                task=str(getattr(self, "name", "") or ""),
                name=str(kwargs.get("name", "") or getattr(box_arg, "name", "") or ""),
                box=_format_box(box_arg),
                match=_serialize_match(kwargs.get("match")),
                text=[str(getattr(b, "name", "")) for b in (boxes or ())],
            )
        return boxes

    ocr._yes_nk_recorded = True  # type: ignore[attr-defined]
    task_class.ocr = ocr


def _wrap_click_box(task_class: type[Any]) -> None:
    original = task_class.click_box
    if getattr(original, "_yes_nk_recorded", False):
        return

    @functools.wraps(original)
    def click_box(self: Any, box: Any, *args: Any, **kwargs: Any) -> Any:
        if is_active():
            frame = _resolve_task_frame(self)
            note(
                "click_box",
                frame,
                task=str(getattr(self, "name", "") or ""),
                target=str(getattr(box, "name", "") or ""),
                box=_format_box(box),
            )
        return original(self, box, *args, **kwargs)

    click_box._yes_nk_recorded = True  # type: ignore[attr-defined]
    task_class.click_box = click_box


def _wrap_click_relative(task_class: type[Any]) -> None:
    original = getattr(task_class, "click_relative", None)
    if original is None or getattr(original, "_yes_nk_recorded", False):
        return

    @functools.wraps(original)
    def click_relative(self: Any, x: float, y: float, *args: Any, **kwargs: Any) -> Any:
        if is_active():
            frame = _resolve_task_frame(self)
            note(
                "click_relative",
                frame,
                task=str(getattr(self, "name", "") or ""),
                x=round(float(x), 4),
                y=round(float(y), 4),
            )
        return original(self, x, y, *args, **kwargs)

    click_relative._yes_nk_recorded = True  # type: ignore[attr-defined]
    task_class.click_relative = click_relative


def _wrap_send_key(task_class: type[Any]) -> None:
    original = getattr(task_class, "send_key", None)
    if original is None or getattr(original, "_yes_nk_recorded", False):
        return

    @functools.wraps(original)
    def send_key(self: Any, key: str, *args: Any, **kwargs: Any) -> Any:
        if is_active():
            frame = _resolve_task_frame(self)
            note(
                "send_key",
                frame,
                task=str(getattr(self, "name", "") or ""),
                key=str(key or ""),
            )
        return original(self, key, *args, **kwargs)

    send_key._yes_nk_recorded = True  # type: ignore[attr-defined]
    task_class.send_key = send_key


def _ensure_wrapped() -> None:
    from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask, BaseNikkeTriggerTask

    with _lock:
        if _state["installed"]:
            return
        for cls in (BaseNikkeTask, BaseNikkeTriggerTask):
            _wrap_find_one(cls)
            _wrap_ocr(cls)
            _wrap_click_box(cls)
            _wrap_click_relative(cls)
            _wrap_send_key(cls)
        _state["installed"] = True


def start_recording(target_dir: str | Path) -> Path:
    """在运行期显式开启全流程帧录制并创建独立会话目录。"""
    root_dir = Path(target_dir)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    session_dir = root_dir / stamp
    if session_dir.exists():
        session_dir = root_dir / f"{stamp}-p{os.getpid()}"
    session_dir.mkdir(parents=True, exist_ok=True)
    with _lock:
        _state["dir"] = session_dir
        _state["count"] = 0
        _state["reads"] = 0
        _state["thumb"] = None
        _state["name"] = None
    _ensure_wrapped()
    return session_dir


def stop_recording() -> Path | None:
    """停止当前帧录制，保留有内容的会话并清理空目录；返回刚才的目录或 None。"""
    with _lock:
        prev = _state["dir"]
        _state["dir"] = None
        _state["count"] = 0
        _state["reads"] = 0
        _state["thumb"] = None
        _state["name"] = None
    if prev is not None and prev.is_dir():
        try:
            if not any(prev.iterdir()):
                prev.rmdir()
        except OSError:
            pass
    return prev


def install() -> Path | None:
    """检测环境变量或持久化开关并在开启时自动激活录帧（单测模式下忽略持久配置）。"""
    target = (
        os.environ.get(ENV, "").strip()
        or os.environ.get(LEGACY_ENV, "").strip()
    )
    if not target and not test_run.active() and configured_enabled():
        target = str(default_record_dir())
    if not target:
        return folder()
    current = folder()
    if current is not None:
        return current
    return start_recording(target)


def latest_session_summary(
    root_dir: Path | None = None,
    limit_tail: int = 20,
) -> str | None:
    """汇总最新一条含有效数据的录制会话（供问题排查页展示或 AI 读取）。"""
    base = Path(root_dir) if root_dir is not None else default_record_dir()
    if not base.is_dir():
        return None
    candidates = sorted(
        base.glob("*/reads.jsonl"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        return None
    jsonl_path = candidates[0]
    session_dir = jsonl_path.parent
    png_count = len(list(session_dir.glob("*.png")))
    lines = [
        ln
        for ln in jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if ln.strip()
    ]
    kind_counts: dict[str, int] = {}
    task_stats: dict[str, list[int]] = {}  # [total, misses]
    parsed_rows: list[dict[str, Any]] = []
    for raw in lines:
        try:
            row = json.loads(raw)
        except ValueError:
            continue
        parsed_rows.append(row)
        kind = str(row.get("kind") or "unknown")
        kind_counts[kind] = kind_counts.get(kind, 0) + 1
        tname = str(row.get("task") or "<未命名>")
        stat = task_stats.setdefault(tname, [0, 0])
        stat[0] += 1
        if kind == "find_one" and row.get("matched") is False:
            stat[1] += 1
        elif kind == "ocr" and not row.get("text"):
            stat[1] += 1

    out = [
        f"录制会话：{session_dir}",
        f"去重截图：{png_count} 张 · 事件记录：{len(parsed_rows)} 条",
        "事件分类：" + "，".join(f"{k}={v}" for k, v in sorted(kind_counts.items())),
        "",
        "按任务统计（总记录 / 未命中次数）：",
    ]
    for tname, (total, misses) in task_stats.items():
        out.append(f"- {tname}: {total} 条（未命中/空读 {misses} 次）")
    out.append("")
    out.append(f"最近 {min(limit_tail, len(parsed_rows))} 条轨迹：")
    for row in parsed_rows[-limit_tail:]:
        kind = row.get("kind")
        task = row.get("task") or "-"
        frame = row.get("frame") or "-"
        if kind == "find_one":
            detail = f"feature={row.get('feature')} matched={row.get('matched')} score={row.get('score')}"
        elif kind == "ocr":
            detail = f"box={row.get('name') or row.get('box')} text={row.get('text')}"
        elif kind == "click_box":
            detail = f"click_box target={row.get('target')} box={row.get('box')}"
        elif kind == "click_relative":
            detail = f"click_relative ({row.get('x')}, {row.get('y')})"
        elif kind == "send_key":
            detail = f"key={row.get('key')}"
        else:
            detail = str(row)
        out.append(f"  [{frame}] {task} | {kind}: {detail}")
    return "\n".join(out)


atexit.register(stop_recording)
