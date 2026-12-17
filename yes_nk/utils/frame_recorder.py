"""开发者调试用全流程帧录制与识别/动作流水记录器（对齐 YES-BD2 utils/frame_recorder.py 并增强动作追踪）。

开启方式：
1. 在桌面端「问题排查」页点击「开启全流程录帧」（会写入 `yes_nk_config.json` 并同步到桌面分身）；
2. 设置环境变量 `NK_RECORD_FRAMES=<目录>`（或 `YES_NK_RECORD_FRAMES`）；
3. 启动参数 `--record-frames [目录]`。

开启后（低开销异步架构，调试常开也不会卡任务执行线程）：
- 仅当抓到的画面相对上一保存帧均值变化 >= `NEW_FRAME_MIN_DIFF` 时，才在后台写盘队列中保存一帧：
  默认 JPEG（`JPEG_QUALITY=80`，扩展名 `.jpg`；可用环境变量 `NK_RECORD_FRAMES_FORMAT=png` 或常量
  `IMAGE_FORMAT` 切回 PNG），等比缩放至不超过 `SAVE_MAX_SIZE`（默认 1280×720），最多 `MAX_FRAMES` 张；
- 常规帧按 `MIN_FRAME_INTERVAL`（默认 0.5s，约 2 FPS）节流；`click_box` / `click_relative` / `send_key`
  等关键动作若画面有变化，可按更短的 `KEY_ACTION_MIN_INTERVAL` 独立存档，否则复用刚入队的最新帧名，
  保证每次操作都能在 `reads.jsonl` 中准确关联到对应画面；
- 图片缩放、编码、落盘以及 `reads.jsonl` 写入全部由单一后台守护线程从有界队列异步完成，
  任务线程只做极轻量的采样去重判断；帧号预占等共享状态只在 `_lock` 内停留 <0.5ms，
  整帧拷贝在 `_lock` 之外完成（且输入已是 C-contiguous 3 通道时退化为一次 memcpy），
  不堵塞其他线程的 folder()/session_stats()/stop_recording()。队列满时安全丢弃非关键中间帧并计数，
  在记录中明确标注降级，绝不阻塞任务线程、绝不无限涨内存，也不留悬空文件名；
- 每次 `find_one`、`ocr`、`click_box`、`click_relative`、`send_key` 都会往 `reads.jsonl` 追加一行结构化记录。
"""

from __future__ import annotations

import atexit
from collections import deque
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
FORMAT_ENV = "NK_RECORD_FRAMES_FORMAT"
JPEG_QUALITY_ENV = "NK_RECORD_FRAMES_JPEG_QUALITY"


def _env_int(name: str, default: int) -> int:
    try:
        raw = os.environ.get(name, "").strip()
        return int(raw) if raw else default
    except ValueError:
        return default


# 默认低开销 JPEG；设为 "png"（或环境变量 NK_RECORD_FRAMES_FORMAT=png）可切回 PNG。
IMAGE_FORMAT = (os.environ.get(FORMAT_ENV, "").strip().lower() or "jpg")
JPEG_QUALITY = max(1, min(100, _env_int(JPEG_QUALITY_ENV, 80)))
PNG_COMPRESSION = 3
MAX_FRAMES = 1500
SAVE_MAX_SIZE = (1280, 720)
NEW_FRAME_MIN_DIFF = 3.0
MIN_FRAME_INTERVAL = 0.5
KEY_ACTION_MIN_INTERVAL = 0.1
KEY_ACTION_KINDS = frozenset({"click_box", "click_relative", "send_key"})
THUMB_STRIDE = 32
QUEUE_MAXSIZE = 16
KEY_FRAME_RESERVE = 4
ROW_QUEUE_MAXSIZE = 512
FLUSH_TIMEOUT = 3.0
ATEXIT_FLUSH_TIMEOUT = 2.5

_lock = threading.Lock()
_state: dict[str, Any] = {
    "dir": None,
    "count": 0,
    "reads": 0,
    "thumb": None,
    "name": None,
    "last_frame_at": 0.0,
    "dropped": 0,
    "installed": False,
}
_depth = threading.local()


class _WriteQueue:
    """有界异步写盘队列：帧任务优先于行任务，单消费者守护线程排空。"""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.frames: deque[dict[str, Any]] = deque()
        self.rows: deque[tuple[Path, dict[str, Any]]] = deque()
        self.key_frames = 0
        self.outstanding = 0
        self.dropped_rows = 0
        self.worker: threading.Thread | None = None

    def _ensure_worker_locked(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            return
        thread = threading.Thread(target=_writer_loop, name="nk-frame-recorder", daemon=True)
        self.worker = thread
        thread.start()

    def put_frame(self, job: dict[str, Any], key: bool) -> bool:
        """非阻塞入队；队列满（或非关键帧占满预留外配额）立即返回 False。"""
        with self.cond:
            total = len(self.frames)
            if total >= QUEUE_MAXSIZE:
                return False
            if not key:
                non_key = total - self.key_frames
                if non_key >= max(1, QUEUE_MAXSIZE - KEY_FRAME_RESERVE):
                    return False
            self.frames.append(job)
            if key:
                self.key_frames += 1
            self.outstanding += 1
            self._ensure_worker_locked()
            self.cond.notify_all()
            return True

    def put_row(self, session_dir: Path, row: dict[str, Any]) -> None:
        """非阻塞入队；行队列自身有界，极端积压时丢弃最旧行并计数。"""
        with self.cond:
            while len(self.rows) >= ROW_QUEUE_MAXSIZE:
                self.rows.popleft()
                self.outstanding -= 1
                self.dropped_rows += 1
            self.rows.append((session_dir, row))
            self.outstanding += 1
            self._ensure_worker_locked()
            self.cond.notify_all()

    def wait_idle(self, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self.cond:
            while self.outstanding > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.cond.wait(timeout=remaining)
            return True


_queue = _WriteQueue()


def _frame_format() -> str:
    return "png" if str(IMAGE_FORMAT).strip().lower().lstrip(".") == "png" else "jpg"


def _write_frame_job(job: dict[str, Any]) -> bool:
    """后台线程：缩放 + 编码 + 落盘单帧。"""
    try:
        image = job["image"]
        max_w, max_h = int(SAVE_MAX_SIZE[0]), int(SAVE_MAX_SIZE[1])
        height, width = int(image.shape[0]), int(image.shape[1])
        if width > max_w or height > max_h:
            scale = min(max_w / float(width), max_h / float(height))
            new_w = max(1, min(max_w, int(round(width * scale))))
            new_h = max(1, min(max_h, int(round(height * scale))))
            image = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_AREA)
        if job.get("format") == "png":
            params = [cv2.IMWRITE_PNG_COMPRESSION, int(PNG_COMPRESSION)]
        else:
            params = [cv2.IMWRITE_JPEG_QUALITY, int(JPEG_QUALITY)]
        return bool(image_io.write(job["path"], image, params))
    except Exception:
        return False


def _write_row_batch(
    batch: list[tuple[Path, dict[str, Any]]],
    failed: set[tuple[str, str]],
    last_ok: dict[str, str | None],
) -> None:
    """后台线程：追加 reads.jsonl；若引用的帧写盘失败则降级复用上一成功帧名并标注。"""
    grouped: dict[Path, list[str]] = {}
    for session_dir, row in batch:
        dir_key_text = str(session_dir)
        frame = row.get("frame")
        if isinstance(frame, str) and (dir_key_text, frame) in failed:
            row["frame"] = last_ok.get(dir_key_text)
            row.setdefault("frame_skipped", "write_failed")
        try:
            line = json.dumps(row, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            continue
        grouped.setdefault(session_dir, []).append(line + "\n")
    for session_dir, lines in grouped.items():
        try:
            with open(session_dir / "reads.jsonl", "a", encoding="utf-8") as out:
                out.writelines(lines)
        except OSError:
            continue


def _writer_loop() -> None:
    """单一后台守护线程：帧任务优先（保证行落盘前图片已存在），再批量写行。"""
    q = _queue
    failed: set[tuple[str, str]] = set()
    last_ok: dict[str, str | None] = {}
    while True:
        frame_job: dict[str, Any] | None = None
        row_batch: list[tuple[Path, dict[str, Any]]] = []
        with q.cond:
            while not q.frames and not q.rows:
                q.cond.wait()
            if q.frames:
                frame_job = q.frames.popleft()
                if frame_job.get("key"):
                    q.key_frames = max(0, q.key_frames - 1)
            else:
                while q.rows and len(row_batch) < 64:
                    row_batch.append(q.rows.popleft())
        processed = 1 if frame_job is not None else len(row_batch)
        try:
            if frame_job is not None:
                try:
                    ok = _write_frame_job(frame_job)
                except Exception:
                    ok = False
                dir_key = str(frame_job["dir_key"])
                fname = str(frame_job["name"])
                if ok:
                    last_ok[dir_key] = fname
                else:
                    failed.add((dir_key, fname))
            elif row_batch:
                try:
                    _write_row_batch(row_batch, failed, last_ok)
                except Exception:
                    pass
        finally:
            with q.cond:
                q.outstanding = max(0, q.outstanding - processed)
                q.cond.notify_all()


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
    """返回当前录帧会话状态与已入队帧数/记录条数。"""
    with _lock:
        target = _state["dir"]
        with _queue.cond:
            pending = int(_queue.outstanding)
            dropped_rows = int(_queue.dropped_rows)
        return {
            "active": target is not None,
            "dir": str(target) if target is not None else None,
            "frames": int(_state["count"]),
            "reads": int(_state["reads"]),
            "dropped": int(_state["dropped"]),
            "dropped_rows": dropped_rows,
            "pending": pending,
            "format": _frame_format(),
        }


def _thumb(frame: np.ndarray) -> np.ndarray:
    """步长 32 抽样的亮度缩略图（仅 ~1/1024 像素，持 GIL 时间极短）。"""
    return frame[::THUMB_STRIDE, ::THUMB_STRIDE, :3].astype(np.float32).mean(axis=2)


def _scaled_dims(width: int, height: int) -> tuple[int, int]:
    max_w, max_h = int(SAVE_MAX_SIZE[0]), int(SAVE_MAX_SIZE[1])
    if width <= max_w and height <= max_h:
        return width, height
    scale = min(max_w / float(width), max_h / float(height))
    new_w = max(1, min(max_w, int(round(width * scale))))
    new_h = max(1, min(max_h, int(round(height * scale))))
    return new_w, new_h


def _frame_to_bgr_contiguous(frame: Any) -> np.ndarray:
    """把帧准备成独立、C-contiguous 的 3 通道副本（在 ``_lock`` 之外调用）。

    共享 Python（i7-8750H / cv2 5.0.0 / 1920x1080）实测：
    - 输入已是 C-contiguous 3 通道 uint8：``frame.copy()`` ≈ 1.5ms（纯 memcpy）；
    - ok ``crop_image`` 裁掉边框后的 3 通道视图（行内像素连续、仅行间有间隙，strides=(full_w*3, 3, 1)）：
      ``np.array(view, copy=True, order="C")`` 逐行 memcpy ≈ 1.7ms，远快于逐通道拷贝 ≈ 3.7ms；
    - 4 通道 BGRA：``cv2.cvtColor(frame, COLOR_BGRA2BGR)`` ≈ 1.5ms（即使带行填充的 strided 视图）；
    - 非连续 3 通道视图（旧抓帧路径的 ``frame[:, :, :3]``，像素间有 stride）：逐通道拷贝 ≈ 4.5ms，
      远快于 ``np.array(view, copy=True, order="C")`` 的逐像素 gather（≈ 11-13ms）。
    """
    shape = frame.shape
    channels = int(shape[2]) if len(shape) >= 3 else 0
    if channels == 3 and frame.dtype == np.uint8:
        if frame.flags["C_CONTIGUOUS"]:
            return frame.copy()
        strides = frame.strides
        if strides[2] == 1 and strides[1] == 3:
            return np.array(frame, copy=True, order="C")
    if channels == 4 and frame.dtype == np.uint8 and cv2 is not None:
        try:
            return cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
        except Exception:
            pass
    if channels >= 3:
        view = frame[:, :, :3]
        if view.flags["C_CONTIGUOUS"]:
            return np.array(view, copy=True, order="C")
        out = np.empty((shape[0], shape[1], 3), dtype=frame.dtype)
        out[:, :, 0] = view[:, :, 0]
        out[:, :, 1] = view[:, :, 1]
        out[:, :, 2] = view[:, :, 2]
        return out
    return np.array(frame[:, :, :3], copy=True, order="C")


def _record_frame(kind: str, frame: Any, now: float | None = None) -> tuple[str | None, str | None]:
    """去重/节流判断并在决定保存时拷贝入队；返回 (帧文件名, 降级原因)。

    ``_lock`` 只覆盖“去重/节流判断 + 帧号（文件名）预占”，持锁时间 <0.5ms；耗时的整帧拷贝与
    入队在锁外完成，不再让其它线程的 ``folder()``/``session_stats()``/``stop_recording()`` 陪等 13ms。
    返回的文件名只可能是已入队（后台必定落盘，除非写盘失败由写线程降级标注）的名字或 None，
    不会返回因队列满而被丢弃的帧名，避免 reads.jsonl 出现悬空引用。
    """
    if frame is None or getattr(frame, "ndim", 0) != 3:
        return None, None
    shape = getattr(frame, "shape", ())
    if len(shape) < 3 or shape[0] < 200 or shape[1] < 300:
        return None, None
    stamp = time.monotonic() if now is None else now
    thumb = _thumb(frame)
    is_key = kind in KEY_ACTION_KINDS
    with _lock:
        target_dir = _state["dir"]
        if target_dir is None:
            return None, None
        last = _state["thumb"]
        last_name = _state["name"]
        if (
            last is not None
            and last.shape == thumb.shape
            and float(np.abs(last - thumb).mean()) < NEW_FRAME_MIN_DIFF
        ):
            return last_name, None
        interval = KEY_ACTION_MIN_INTERVAL if is_key else MIN_FRAME_INTERVAL
        if last_name is not None and (stamp - float(_state["last_frame_at"])) < interval:
            return last_name, None
        if int(_state["count"]) >= MAX_FRAMES:
            return None, None
        seq = int(_state["count"]) + 1
        out_w, out_h = _scaled_dims(int(shape[1]), int(shape[0]))
        ext = _frame_format()
        name = f"{seq:05d}_{out_w}x{out_h}.{ext}"
        # 预占帧号与文件名：并发调用者立刻看到新名字（节流窗口内复用），且不会分到同一个帧号。
        previous = (last, last_name, float(_state["last_frame_at"]))
        _state["count"] = seq
        _state["thumb"] = thumb
        _state["name"] = name
        _state["last_frame_at"] = stamp

    def _rollback() -> None:
        # 只有仍是本次预占的那一格才回滚，避免覆盖并发期间别人新预占的帧。
        if _state["dir"] != target_dir or _state["name"] != name:
            return
        _state["count"] = seq - 1
        _state["thumb"], _state["name"], _state["last_frame_at"] = previous

    # ---- 以下均在 _lock 之外：耗时拷贝/转换不阻塞其它线程 ----
    try:
        # 仅在真正决定保存该帧时才做不可变拷贝；跳过/节流帧不拷贝整帧。
        image = _frame_to_bgr_contiguous(frame)
    except Exception:
        with _lock:
            _rollback()
        return last_name, "copy_failed"
    job = {
        "dir_key": target_dir,
        "path": target_dir / name,
        "name": name,
        "image": image,
        "format": ext,
        "key": is_key,
    }
    with _lock:
        if _state["dir"] != target_dir:
            # 拷贝期间会话被 stop_recording()/切换：丢弃本帧并撤销预占，不向已停止的会话写盘。
            _rollback()
            return last_name, None
        enqueued = _queue.put_frame(job, key=is_key)
        if not enqueued:
            _rollback()
            _state["dropped"] = int(_state["dropped"]) + 1
            return last_name, "queue_full"
    return name, None


def frame_name(frame: Any) -> str | None:
    """将整帧（非小裁剪块）去重/节流并异步入队落盘，立即返回文件名；未开启或超限返回 None。"""
    name, _ = _record_frame("frame", frame)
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
    """向 reads.jsonl 追加一条识别/OCR/动作记录（异步入队，任务线程零磁盘 I/O）。"""
    target_dir = folder()
    if target_dir is None:
        return
    try:
        name, skipped = _record_frame(kind, frame)
        row: dict[str, Any] = {"t": round(time.time(), 2), "kind": kind, "frame": name, **fields}
        if skipped:
            row.setdefault("frame_skipped", skipped)
        with _lock:
            current_dir = _state["dir"]
            if current_dir is None or current_dir != target_dir:
                return
            _state["reads"] = int(_state["reads"]) + 1
        _queue.put_row(target_dir, row)
    except Exception:
        pass


def flush(timeout: float = FLUSH_TIMEOUT) -> bool:
    """等待后台写盘队列排空；超时返回 False（不抛异常）。"""
    try:
        return _queue.wait_idle(timeout)
    except Exception:
        return False


def _instance_attr_without_descriptor(obj: Any, name: str) -> Any:
    """只从实例 ``__dict__`` 读普通字段，绝不触发类上的 ``@property``/描述符。

    ok 的 ``TaskExecutor.frame``（以及 ``BaseTask.frame``）是阻塞 property：
    ``paused=True`` 时 getter 会 ``while self.paused: sleep(1)`` 死循环卡死调用线程，
    因此不能用 ``getattr(executor, "frame")``。测试替身（``SimpleNamespace(frame=img)`` 或
    ``executor.frame = img`` 的 stub）把帧放在实例 ``__dict__`` 里，本函数安全兼容它们。
    """
    try:
        namespace = obj.__dict__
    except Exception:
        return None
    if isinstance(namespace, dict):
        return namespace.get(name)
    return None


def _resolve_task_frame(task: Any, explicit: Any = None) -> Any:
    """取当前帧：显式传入 > executor._frame > executor 普通字段 frame > executor.nullable_frame()。

    绝不访问阻塞属性 ``executor.frame`` / ``task.frame``（ok 的 ``@property`` 在 paused 时会死循环）。
    """
    if explicit is not None:
        return explicit
    executor = getattr(task, "executor", None)
    if executor is not None:
        frame = getattr(executor, "_frame", None)
        if frame is not None:
            return frame
        frame = _instance_attr_without_descriptor(executor, "frame")
        if frame is not None:
            return frame
        nullable_frame = getattr(executor, "nullable_frame", None)
        if callable(nullable_frame):
            try:
                frame = nullable_frame()
            except Exception:
                frame = None
            if frame is not None:
                return frame
    frame = getattr(task, "_frame", None)
    if frame is not None:
        return frame
    frame = _instance_attr_without_descriptor(task, "frame")
    if frame is not None:
        return frame
    nullable_frame = getattr(task, "nullable_frame", None)
    if callable(nullable_frame):
        try:
            frame = nullable_frame()
        except Exception:
            frame = None
        if frame is not None:
            return frame
    return None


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
        _state["last_frame_at"] = 0.0
        _state["dropped"] = 0
    _ensure_wrapped()
    return session_dir


def stop_recording(timeout: float = FLUSH_TIMEOUT) -> Path | None:
    """停止当前帧录制：带超时排空后台写盘队列，保留有内容的会话并清理空目录；返回刚才的目录或 None。"""
    with _lock:
        prev = _state["dir"]
        _state["dir"] = None
        _state["count"] = 0
        _state["reads"] = 0
        _state["thumb"] = None
        _state["name"] = None
        _state["last_frame_at"] = 0.0
        _state["dropped"] = 0
    drained = _queue.wait_idle(timeout)
    if prev is not None and drained and prev.is_dir():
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
    image_count = sum(
        1
        for entry in session_dir.iterdir()
        if entry.is_file() and entry.suffix.lower() in (".jpg", ".jpeg", ".png")
    )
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
        f"去重截图：{image_count} 张 · 事件记录：{len(parsed_rows)} 条",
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


def _on_exit() -> None:
    try:
        stop_recording(timeout=ATEXIT_FLUSH_TIMEOUT)
    except Exception:
        pass


atexit.register(_on_exit)