"""frame_recorder 异步低开销全流程录帧：性能、节流、队列满降级与向后兼容测试。"""

from __future__ import annotations

import json
import statistics
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import cv2
import numpy as np

from yes_nk.utils import frame_recorder


def _base_frame(width: int = 1600, height: int = 900) -> np.ndarray:
    """构造类 UI 截图（渐变背景 + 若干按钮/文字），用于近似真实桌面帧的编码开销。"""
    y = np.linspace(0, 255, height, dtype=np.float32)[:, None]
    x = np.linspace(0, 255, width, dtype=np.float32)[None, :]
    img = np.empty((height, width, 3), dtype=np.float32)
    img[..., 0] = 40 + y * 0.5
    img[..., 1] = 60 + x * 0.4
    img[..., 2] = 120 + 35 * np.sin(x / 47.0 + y / 113.0)
    base = np.clip(img, 0, 255).astype(np.uint8)
    for row in range(max(1, height // 160)):
        y0 = 30 + row * 130
        if y0 + 80 >= height:
            break
        cv2.rectangle(base, (40, y0), (420, y0 + 80), (230 - row * 25, 80 + row * 20, 90), -1)
        cv2.putText(
            base,
            f"MENU {row}",
            (60, y0 + 55),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (255, 255, 255),
            2,
        )
    return base


def _variant(base: np.ndarray, seed: int) -> np.ndarray:
    """基于基准帧快速生成大面积换色的新画面（确保缩略图均值差远大于 NEW_FRAME_MIN_DIFF）。"""
    frame = base.copy()
    height, width = frame.shape[:2]
    # 底部 3/4 区域整体换色：亮度随 seed 显著变化（相邻/测试用 seed 的亮度差 >= 37，缩略图均值差 >> 3.0）
    level = int(30 + (seed * 37) % 180)
    color = (min(255, level + 8), level, max(0, level - 8))
    cv2.rectangle(frame, (0, height // 4), (width - 1, height - 1), color, -1)
    cv2.putText(
        frame,
        f"P{seed}",
        (int(width * 0.08), int(height * 0.86)),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.3,
        (255, 255, 255),
        3,
    )
    return frame


def _read_rows(session_dir: Path) -> list[dict]:
    path = session_dir / "reads.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


class _Hit:
    def __init__(self) -> None:
        self.name = "hit"
        self.x = 10
        self.y = 20
        self.width = 30
        self.height = 40
        self.confidence = 0.93


class FrameRecorderPerfTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        frame_recorder.stop_recording(timeout=5.0)

    def tearDown(self) -> None:
        frame_recorder.stop_recording(timeout=5.0)
        self._tmp.cleanup()

    def test_backward_compatible_api_surface(self) -> None:
        self.assertFalse(frame_recorder.is_active())
        self.assertIsNone(frame_recorder.frame_name(None))
        self.assertIsNone(frame_recorder.frame_name(np.zeros((100, 100, 3), dtype=np.uint8)))

        rec_root = self.tmp / "api"
        session = frame_recorder.start_recording(rec_root)
        self.assertTrue(frame_recorder.is_active())
        self.assertEqual(frame_recorder.folder(), session)

        frame = _variant(_base_frame(1600, 900), 0)
        name = frame_recorder.frame_name(frame)
        self.assertEqual(name, "00001_1280x720.jpg")
        # 同一画面去重返回同一文件名，且不重复写盘
        self.assertEqual(frame_recorder.frame_name(frame), name)
        # 小裁剪块 / 过小画面不录帧
        self.assertIsNone(frame_recorder.frame_name(np.zeros((10, 10, 3), dtype=np.uint8)))

        frame_recorder.note("ocr", frame, task="api", name="box", box="b@1,2,3x4", match="x", text=["a"])
        frame_recorder.note("click_box", frame, task="api", target="t", box="t@1,2,3x4")
        frame_recorder.note("send_key", frame, task="api", key="ESC")
        stats = frame_recorder.session_stats()
        self.assertEqual(stats["frames"], 1)
        self.assertEqual(stats["reads"], 3)
        self.assertTrue(stats["active"])
        self.assertEqual(stats["format"], "jpg")

        frame_recorder.stop_recording()
        self.assertFalse(frame_recorder.is_active())
        self.assertEqual(len(list(session.glob("*.jpg"))), 1)
        rows = _read_rows(session)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["frame"], name)
        for row in rows:
            self.assertIn("t", row)
            self.assertIn("kind", row)
            self.assertIn("frame", row)

        summary = frame_recorder.latest_session_summary(rec_root)
        self.assertIsNotNone(summary)
        assert summary is not None
        self.assertIn("去重截图：1 张", summary)
        self.assertIn("key=ESC", summary)
        self.assertIn("click_box target=t", summary)

        # 历史 PNG 会话仍能被摘要统计（向后兼容）
        legacy_root = self.tmp / "legacy"
        legacy = legacy_root / "20260101-000000"
        legacy.mkdir(parents=True)
        cv2.imwrite(str(legacy / "00001_1600x900.png"), np.zeros((10, 10, 3), dtype=np.uint8))
        (legacy / "reads.jsonl").write_text(
            json.dumps({"t": 1, "kind": "find_one", "frame": "00001_1600x900.png", "task": "old"}) + "\n",
            encoding="utf-8",
        )
        legacy_summary = frame_recorder.latest_session_summary(legacy_root)
        self.assertIsNotNone(legacy_summary)
        assert legacy_summary is not None
        self.assertIn("去重截图：1 张", legacy_summary)

    def test_note_50_calls_average_blocking_far_below_budget(self) -> None:
        rec_root = self.tmp / "perf_note"
        session = frame_recorder.start_recording(rec_root)
        base = _base_frame(1600, 900)
        times_ms: list[float] = []
        loop_start = time.perf_counter()
        for i in range(50):
            frame = _variant(base, i)
            t0 = time.perf_counter()
            frame_recorder.note(
                "find_one",
                frame,
                task="性能测试任务",
                feature=f"feat_{i}",
                threshold=0.8,
                roi="",
                matched=True,
                score=0.9,
                hit_box=[1, 2, 3, 4],
            )
            times_ms.append((time.perf_counter() - t0) * 1000)
        loop_elapsed = time.perf_counter() - loop_start

        avg_ms = statistics.mean(times_ms)
        p95_ms = sorted(times_ms)[44]
        stats = frame_recorder.session_stats()
        self.assertEqual(stats["reads"], 50)
        self.assertEqual(stats["frames"], 1)
        self.assertTrue(frame_recorder.flush(5.0))

        rows = _read_rows(session)
        self.assertEqual(len(rows), 50)
        jpgs = sorted(session.glob("*.jpg"))
        self.assertEqual(len(jpgs), 1)
        self.assertEqual(rows[0]["frame"], jpgs[0].name)
        self.assertTrue(all(row["frame"] == jpgs[0].name for row in rows))
        self.assertEqual(stats["dropped"], 0)

        print(
            f"\n[perf] note()x50 changing 1600x900: avg={avg_ms:.3f}ms p95={p95_ms:.3f}ms "
            f"max={max(times_ms):.3f}ms total={sum(times_ms):.2f}ms loop_elapsed={loop_elapsed:.3f}s"
        )
        # 50 次调用整体应落在 0.5s 节流窗口内，只写 1 张图
        self.assertLess(loop_elapsed, frame_recorder.MIN_FRAME_INTERVAL)
        self.assertLess(avg_ms, 1.0)
        self.assertLess(avg_ms, 5.0)
        self.assertLess(p95_ms, 5.0)

    def test_find_one_wrapper_50_calls_non_blocking(self) -> None:
        from ok import BaseTask as OkBaseTask

        from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask

        rec_root = self.tmp / "perf_find_one"
        session = frame_recorder.start_recording(rec_root)
        base = _base_frame(1600, 900)

        class _PerfTask(BaseNikkeTask):
            def __init__(self, executor_frame: np.ndarray) -> None:
                super().__init__()
                self.name = "查找性能测试任务"
                self.executor.frame = executor_frame

        task = _PerfTask(_variant(base, 0))
        times_ms: list[float] = []
        loop_start = time.perf_counter()
        with mock.patch.object(OkBaseTask, "find_one", return_value=_Hit()):
            for i in range(50):
                task.executor.frame = _variant(base, i)
                t0 = time.perf_counter()
                hit = task.find_one(f"feature_{i}", threshold=0.85)
                times_ms.append((time.perf_counter() - t0) * 1000)
                self.assertIsNotNone(hit)
        loop_elapsed = time.perf_counter() - loop_start

        avg_ms = statistics.mean(times_ms)
        p95_ms = sorted(times_ms)[44]
        self.assertTrue(frame_recorder.flush(5.0))
        self.assertLess(loop_elapsed, frame_recorder.MIN_FRAME_INTERVAL)

        rows = _read_rows(session)
        self.assertEqual(len(rows), 50)
        self.assertEqual([row["kind"] for row in rows], ["find_one"] * 50)
        self.assertEqual(rows[0]["task"], "查找性能测试任务")
        self.assertEqual(rows[0]["feature"], "feature_0")
        self.assertTrue(rows[0]["matched"])
        self.assertEqual(rows[0]["hit_box"], [10, 20, 30, 40])
        self.assertEqual(rows[0]["threshold"], 0.85)
        self.assertEqual(rows[0]["score"], 0.93)
        jpgs = sorted(session.glob("*.jpg"))
        self.assertEqual(len(jpgs), 1)
        self.assertTrue(all(row["frame"] == jpgs[0].name for row in rows))

        print(
            f"\n[perf] find_one()x50 changing 1600x900: avg={avg_ms:.3f}ms p95={p95_ms:.3f}ms "
            f"max={max(times_ms):.3f}ms total={sum(times_ms):.2f}ms loop_elapsed={loop_elapsed:.3f}s"
        )
        self.assertLess(avg_ms, 1.0)
        self.assertLess(avg_ms, 5.0)

    def test_min_frame_interval_throttles_continuous_changes_and_key_actions_get_frames(self) -> None:
        rec_root = self.tmp / "throttle"
        session = frame_recorder.start_recording(rec_root)
        base = _base_frame(1280, 720)

        # 0.5s 节流窗口内连续 30 次画面变化：只应有 1 张图落盘，且全部行都指向它
        burst_start = time.monotonic()
        for i in range(30):
            frame_recorder.note(
                "find_one",
                _variant(base, i),
                task="节流任务",
                feature=f"burst_{i}",
                matched=True,
                score=0.9,
            )
        burst_elapsed = time.monotonic() - burst_start
        self.assertLess(burst_elapsed, frame_recorder.MIN_FRAME_INTERVAL)
        self.assertTrue(frame_recorder.flush(3.0))
        self.assertEqual(len(list(session.glob("*.jpg"))), 1)
        rows = _read_rows(session)
        self.assertEqual(len(rows), 30)
        first_name = rows[0]["frame"]
        self.assertTrue(all(row["frame"] == first_name for row in rows))

        # 仍在 0.5s 窗口内：画面变化但被节流，复用上一帧名，不新增图片
        frame_recorder.note("find_one", _variant(base, 99), task="节流任务", feature="inside_window", matched=False, score=None)
        self.assertTrue(frame_recorder.flush(3.0))
        self.assertEqual(len(list(session.glob("*.jpg"))), 1)

        # 等 0.5s 窗口过去（相对第 1 张帧的入队时刻）-> 常规帧允许写新图
        remain = frame_recorder.MIN_FRAME_INTERVAL - (time.monotonic() - burst_start)
        time.sleep(max(0.0, remain) + 0.08)
        frame_recorder.note("find_one", _variant(base, 100), task="节流任务", feature="after_window", matched=True, score=0.8)
        self.assertTrue(frame_recorder.flush(3.0))
        jpgs = sorted(session.glob("*.jpg"))
        self.assertEqual(len(jpgs), 2)
        self.assertEqual(jpgs[1].name, "00002_1280x720.jpg")
        latest_name = jpgs[-1].name

        # 关键动作在 KEY_ACTION_MIN_INTERVAL 内且画面有变化 -> 复用刚入队的最新帧名，不额外爆写
        frame_recorder.note("click_box", _variant(base, 150), task="节流任务", target="btn_a", box="btn_a@1,2,3x4")
        self.assertTrue(frame_recorder.flush(3.0))
        self.assertEqual(len(list(session.glob("*.jpg"))), 2)
        rows = _read_rows(session)
        self.assertEqual(rows[-1]["kind"], "click_box")
        self.assertEqual(rows[-1]["frame"], latest_name)

        # 关键动作：等待短间隔 KEY_ACTION_MIN_INTERVAL（仍远小于 0.5s）后画面有变化 -> 允许独立存帧
        time.sleep(frame_recorder.KEY_ACTION_MIN_INTERVAL + 0.06)
        frame_recorder.note("click_relative", _variant(base, 200), task="节流任务", x=0.5, y=0.5)
        self.assertTrue(frame_recorder.flush(3.0))
        jpgs = sorted(session.glob("*.jpg"))
        self.assertEqual(len(jpgs), 3)
        rows = _read_rows(session)
        self.assertEqual(rows[-1]["kind"], "click_relative")
        self.assertEqual(rows[-1]["frame"], jpgs[-1].name)

        # 关键动作 send_key：短间隔后画面有变化 -> 独立存帧
        time.sleep(frame_recorder.KEY_ACTION_MIN_INTERVAL + 0.06)
        frame_recorder.note("send_key", _variant(base, 260), task="节流任务", key="ESC")
        self.assertTrue(frame_recorder.flush(3.0))
        jpgs = sorted(session.glob("*.jpg"))
        self.assertEqual(len(jpgs), 4)
        rows = _read_rows(session)
        self.assertEqual(rows[-1]["kind"], "send_key")
        self.assertEqual(rows[-1]["frame"], jpgs[-1].name)
        self.assertEqual(len(rows), 30 + 1 + 1 + 1 + 1 + 1)

        # 落盘文件名与 reads.jsonl 引用完全一致，且不存在未引用的多余图片
        referenced = {row["frame"] for row in rows if row.get("frame")}
        on_disk = {p.name for p in session.glob("*.*") if p.suffix.lower() in (".jpg", ".png")}
        self.assertEqual(referenced, on_disk)

    def test_reads_jsonl_frames_exist_as_jpg_within_1280x720(self) -> None:
        rec_root = self.tmp / "dims"
        session = frame_recorder.start_recording(rec_root)
        frame_1080 = _variant(_base_frame(1920, 1080), 1)
        frame_900 = _variant(_base_frame(1600, 900), 2)
        frame_odd = _variant(_base_frame(1600, 1000), 3)

        frame_recorder.note("find_one", frame_1080, task="尺寸任务", feature="f_1080", matched=True, score=0.9)
        time.sleep(frame_recorder.KEY_ACTION_MIN_INTERVAL + 0.06)
        frame_recorder.note("click_box", frame_900, task="尺寸任务", target="lobby_mail_icon", box="lobby_mail_icon@1,2,3x4")
        time.sleep(frame_recorder.KEY_ACTION_MIN_INTERVAL + 0.06)
        frame_recorder.note("click_relative", frame_odd, task="尺寸任务", x=0.66, y=0.54)
        time.sleep(frame_recorder.KEY_ACTION_MIN_INTERVAL + 0.06)
        frame_recorder.note("send_key", _variant(_base_frame(1600, 900), 4), task="尺寸任务", key="ESC")
        stopped = frame_recorder.stop_recording()
        self.assertEqual(stopped, session)

        rows = _read_rows(session)
        self.assertEqual(len(rows), 4)
        names: set[str] = set()
        for row in rows:
            self.assertIn("t", row)
            self.assertIn("kind", row)
            self.assertIn("frame", row)
            fname = row.get("frame")
            self.assertIsInstance(fname, str, row)
            assert isinstance(fname, str)
            names.add(fname)
            self.assertTrue(fname.endswith(".jpg"))
            path = session / fname
            self.assertTrue(path.is_file(), f"missing frame {fname}")
            img = cv2.imread(str(path))
            self.assertIsNotNone(img)
            assert img is not None
            height, width = img.shape[:2]
            self.assertLessEqual(width, 1280)
            self.assertLessEqual(height, 720)
        self.assertEqual(len(names), 4)
        self.assertEqual(len(list(session.glob("*.jpg"))), 4)
        self.assertEqual(len(list(session.glob("*.png"))), 0)

        # 16:9 原图精确缩放到 1280x720；非 16:9 原图等比缩放且不超过 1280x720
        sizes = {name: cv2.imread(str(session / name)).shape[1::-1] for name in names}
        self.assertEqual(sizes["00001_1280x720.jpg"], (1280, 720))
        self.assertEqual(sizes["00002_1280x720.jpg"], (1280, 720))
        self.assertEqual(sizes["00003_1152x720.jpg"], (1152, 720))
        self.assertEqual(sizes["00004_1280x720.jpg"], (1280, 720))

    def test_png_format_can_still_be_selected(self) -> None:
        rec_root = self.tmp / "png_mode"
        with mock.patch.object(frame_recorder, "IMAGE_FORMAT", "png"):
            session = frame_recorder.start_recording(rec_root)
            self.assertEqual(frame_recorder.session_stats()["format"], "png")
            frame_recorder.note("find_one", _variant(_base_frame(1600, 900), 5), task="png任务", feature="f", matched=True, score=0.5)
            frame_recorder.stop_recording()
        pngs = sorted(session.glob("*.png"))
        self.assertEqual(len(pngs), 1)
        self.assertEqual(pngs[0].name, "00001_1280x720.png")
        self.assertEqual(len(list(session.glob("*.jpg"))), 0)
        rows = _read_rows(session)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["frame"], "00001_1280x720.png")
        img = cv2.imread(str(pngs[0]))
        assert img is not None
        self.assertEqual((img.shape[1], img.shape[0]), (1280, 720))

    def test_queue_full_drops_safely_without_blocking_and_never_leaves_dead_links(self) -> None:
        rec_root = self.tmp / "queue_full"
        session = frame_recorder.start_recording(rec_root)
        base = _base_frame(640, 360)
        started = threading.Event()
        release = threading.Event()
        orig_write = frame_recorder._write_frame_job
        times_ms: list[float] = []

        def gated_write(job: dict) -> bool:
            started.set()
            release.wait(5.0)
            return orig_write(job)

        try:
            with (
                mock.patch.object(frame_recorder, "_write_frame_job", side_effect=gated_write),
                mock.patch.object(frame_recorder, "MIN_FRAME_INTERVAL", 0.0),
                mock.patch.object(frame_recorder, "KEY_ACTION_MIN_INTERVAL", 0.0),
            ):
                # 第 1 帧立刻被后台线程取走并卡在 gated_write 中
                frame_recorder.note("find_one", _variant(base, 0), task="队列任务", feature="seed", matched=True, score=0.9)
                self.assertTrue(started.wait(2.0))
                time.sleep(0.01)
                # 后台被卡住时灌入 40 个连续变化的常规帧：非关键帧配额（12）之外应安全丢弃并计数
                for i in range(1, 41):
                    frame = _variant(base, i)
                    t0 = time.perf_counter()
                    frame_recorder.note("find_one", frame, task="队列任务", feature=f"flood_{i}", matched=True, score=0.9)
                    times_ms.append((time.perf_counter() - t0) * 1000)
                # 4 个关键动作帧可使用预留槽位，仍不阻塞
                for i in range(41, 45):
                    frame = _variant(base, i)
                    t0 = time.perf_counter()
                    frame_recorder.note("click_box", frame, task="队列任务", target=f"btn_{i}", box=f"btn_{i}@1,1,1x1")
                    times_ms.append((time.perf_counter() - t0) * 1000)
                # 第 5 个关键动作超出总容量：安全丢弃并标记，不抛异常不阻塞
                t0 = time.perf_counter()
                frame_recorder.note("click_box", _variant(base, 45), task="队列任务", target="btn_overflow", box="btn_overflow@1,1,1x1")
                times_ms.append((time.perf_counter() - t0) * 1000)
                stats = frame_recorder.session_stats()
        finally:
            release.set()

        stopped = frame_recorder.stop_recording(timeout=5.0)
        self.assertEqual(stopped, session)

        avg_ms = statistics.mean(times_ms)
        self.assertLess(avg_ms, 1.0)
        self.assertLess(max(times_ms), 25.0)
        self.assertEqual(stats["reads"], 46)
        # 1 帧（后台处理中）+ 12 非关键 + 4 关键预留 = 17 帧入队，其余 29 帧被丢弃
        self.assertEqual(stats["frames"], 17)
        self.assertEqual(stats["dropped"], 29)
        # 未排空任务 = 17 个帧任务 + 46 条 reads.jsonl 行任务
        self.assertEqual(stats["pending"], 17 + 46)

        rows = _read_rows(session)
        self.assertEqual(len(rows), 46)
        skipped = [row for row in rows if row.get("frame_skipped") == "queue_full"]
        self.assertEqual(len(skipped), 29)
        # 被丢弃的帧不会产生悬空文件名：要么复用上一已入队帧名，要么为 None，且所有引用文件真实存在
        last_good = None
        for row in rows:
            fname = row.get("frame")
            if row.get("frame_skipped") == "queue_full":
                self.assertEqual(fname, last_good)
            else:
                last_good = fname
            if fname is not None:
                self.assertTrue((session / fname).is_file(), f"dead link: {fname}")
        self.assertEqual(skipped[-1]["frame"], "00017_640x360.jpg")
        self.assertEqual(len(list(session.glob("*.jpg"))), 17)
        self.assertEqual(len(list(session.glob("*.png"))), 0)

    def test_concurrent_note_calls_are_thread_safe(self) -> None:
        rec_root = self.tmp / "threads"
        session = frame_recorder.start_recording(rec_root)
        base = _base_frame(640, 360)
        errors: list[BaseException] = []

        def worker(tid: int) -> None:
            try:
                for i in range(30):
                    frame_recorder.note(
                        "find_one",
                        _variant(base, tid * 100 + i),
                        task=f"并发任务{tid}",
                        feature=f"f{i}",
                        matched=True,
                        score=0.5,
                    )
            except BaseException as exc:  # pragma: no cover - 失败时输出到主线程断言
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(tid,)) for tid in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10.0)
        self.assertEqual(errors, [])
        self.assertTrue(frame_recorder.flush(5.0))
        self.assertEqual(frame_recorder.stop_recording(), session)

        rows = _read_rows(session)
        self.assertEqual(len(rows), 120)
        files = {p.name for p in session.glob("*.jpg")}
        self.assertGreaterEqual(len(files), 1)
        for row in rows:
            self.assertIn(row["frame"], files)
            self.assertTrue((session / row["frame"]).is_file())

    def test_stop_recording_flushes_pending_queue_and_cleans_empty_session(self) -> None:
        rec_root = self.tmp / "flush"
        session = frame_recorder.start_recording(rec_root)
        base = _base_frame(1600, 900)
        for i in range(5):
            frame_recorder.note("find_one", _variant(base, i), task="刷盘任务", feature=f"f{i}", matched=False, score=None)
        ret = frame_recorder.stop_recording()
        self.assertEqual(ret, session)

        # stop_recording 返回时队列必须已经排空：文件与 reads.jsonl 立即可见
        jpgs = sorted(session.glob("*.jpg"))
        self.assertEqual(len(jpgs), 1)
        rows = _read_rows(session)
        self.assertEqual(len(rows), 5)
        for row in rows:
            self.assertEqual(row["frame"], jpgs[0].name)
            self.assertTrue((session / jpgs[0].name).is_file())
        self.assertEqual(frame_recorder.session_stats()["pending"], 0)

        # 空会话目录在 stop_recording 时自动清理
        empty_session = frame_recorder.start_recording(rec_root)
        self.assertTrue(empty_session.is_dir())
        frame_recorder.stop_recording()
        self.assertFalse(empty_session.exists())

    def test_stop_recording_respects_timeout_when_writer_stuck(self) -> None:
        rec_root = self.tmp / "timeout"
        session = frame_recorder.start_recording(rec_root)
        base = _base_frame(640, 360)
        started = threading.Event()
        gate = threading.Event()
        orig_write = frame_recorder._write_frame_job

        def stuck_write(job: dict) -> bool:
            started.set()
            gate.wait(10.0)
            return orig_write(job)

        elapsed = 0.0
        try:
            with (
                mock.patch.object(frame_recorder, "_write_frame_job", side_effect=stuck_write),
                mock.patch.object(frame_recorder, "MIN_FRAME_INTERVAL", 0.0),
            ):
                frame_recorder.note("find_one", _variant(base, 0), task="超时任务", feature="f0", matched=True, score=0.9)
                self.assertTrue(started.wait(2.0))
                frame_recorder.note("find_one", _variant(base, 1), task="超时任务", feature="f1", matched=True, score=0.9)
                t0 = time.perf_counter()
                out = frame_recorder.stop_recording(timeout=0.25)
                elapsed = time.perf_counter() - t0
        finally:
            gate.set()

        self.assertEqual(out, session)
        self.assertGreaterEqual(elapsed, 0.2)
        self.assertLess(elapsed, 1.5)
        # 放行后后台线程仍会继续把队列写完
        self.assertTrue(frame_recorder.flush(5.0))
        rows = _read_rows(session)
        self.assertEqual(len(rows), 2)
        for row in rows:
            fname = row["frame"]
            self.assertIsInstance(fname, str)
            self.assertTrue((session / fname).is_file())


class _PausedBlockingExecutor:
    """模拟 paused=True 的真实 ok TaskExecutor：``.frame`` 是阻塞 property，这里一访问就抛错。"""

    def __init__(self, frame: object = None) -> None:
        self._frame = frame
        self.paused = True
        self.frame_reads = 0

    def nullable_frame(self):
        return self._frame

    @property
    def frame(self):
        self.frame_reads += 1
        raise AssertionError("frame_recorder 不得访问 executor.frame 阻塞属性")


class _PausedBlockingTask:
    """模拟 ok BaseTask.frame（property 转发 executor.frame）的任务替身，同时带动作方法供包装器测试。"""

    def __init__(self, executor: object) -> None:
        self.executor = executor
        self.name = "阻塞属性测试任务"
        self.frame_reads = 0

    @property
    def frame(self):
        self.frame_reads += 1
        raise AssertionError("frame_recorder 不得访问 task.frame 阻塞属性")

    def find_one(self, feature_name, *args, **kwargs):
        return None

    def ocr(self, *args, **kwargs):
        return []

    def click_box(self, box, *args, **kwargs):
        return None

    def click_relative(self, x, y, *args, **kwargs):
        return None

    def send_key(self, key, *args, **kwargs):
        return None


class FrameRecorderBlockingFrameTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        frame_recorder.stop_recording(timeout=5.0)

    def tearDown(self) -> None:
        frame_recorder.stop_recording(timeout=5.0)
        self._tmp.cleanup()

    def test_resolve_task_frame_never_touches_blocking_properties(self) -> None:
        executor = _PausedBlockingExecutor()
        task = _PausedBlockingTask(executor)
        # paused=True 且 _frame=None：安全返回 None，绝不触发 executor.frame / task.frame property
        self.assertIsNone(frame_recorder._resolve_task_frame(task))
        self.assertEqual((executor.frame_reads, task.frame_reads), (0, 0))

        # _frame 有缓存帧：直接返回 _frame
        frame = _variant(_base_frame(640, 360), 1)
        executor._frame = frame
        self.assertIs(frame_recorder._resolve_task_frame(task), frame)
        self.assertEqual((executor.frame_reads, task.frame_reads), (0, 0))

        # explicit 优先
        explicit = _variant(_base_frame(640, 360), 2)
        self.assertIs(frame_recorder._resolve_task_frame(task, explicit), explicit)
        self.assertEqual((executor.frame_reads, task.frame_reads), (0, 0))

        # 普通实例字段的测试替身仍兼容：SimpleNamespace(frame=img)
        plain_task = NS(executor=NS(_frame=None, frame=explicit), name="普通替身")
        self.assertIs(frame_recorder._resolve_task_frame(plain_task), explicit)
        # 直接带 .frame 实例字段的 task（无 executor）也兼容
        self.assertIs(frame_recorder._resolve_task_frame(NS(frame=explicit)), explicit)

        # 只有 nullable_frame() 可用的 executor
        class _NullableOnly:
            def __init__(self) -> None:
                self.calls = 0

            def nullable_frame(self):
                self.calls += 1
                return frame

        nullable_only = _NullableOnly()
        self.assertIs(frame_recorder._resolve_task_frame(NS(executor=nullable_only)), frame)
        self.assertEqual(nullable_only.calls, 1)

        # nullable_frame() 抛异常：吞掉并安全返回 None（不向上冒泡、不触发 .frame）
        class _NullableRaises:
            def nullable_frame(self):
                raise RuntimeError("boom")

        self.assertIsNone(frame_recorder._resolve_task_frame(NS(executor=_NullableRaises())))

    def test_wrapped_actions_and_note_never_touch_blocking_frame_property(self) -> None:
        rec_root = self.tmp / "blocking"
        session = frame_recorder.start_recording(rec_root)
        executor = _PausedBlockingExecutor()
        task = _PausedBlockingTask(executor)
        frame_recorder._wrap_find_one(_PausedBlockingTask)
        frame_recorder._wrap_ocr(_PausedBlockingTask)
        frame_recorder._wrap_click_box(_PausedBlockingTask)
        frame_recorder._wrap_click_relative(_PausedBlockingTask)
        frame_recorder._wrap_send_key(_PausedBlockingTask)

        # 1) paused=True 且无缓存帧：包装后的动作不阻塞不抛错，照常写行（frame=None）
        task.find_one("feature_x")
        task.ocr()
        task.click_box("btn")
        task.click_relative(0.5, 0.5)
        task.send_key("ESC")
        self.assertEqual((executor.frame_reads, task.frame_reads), (0, 0))
        self.assertTrue(frame_recorder.flush(5.0))
        rows = _read_rows(session)
        self.assertEqual(
            [row["kind"] for row in rows],
            ["find_one", "ocr", "click_box", "click_relative", "send_key"],
        )
        self.assertTrue(all(row["frame"] is None for row in rows))

        # 2) executor._frame 有缓存帧：不碰 .frame property 也能录到帧并落盘
        executor._frame = _variant(_base_frame(640, 360), 3)
        task.find_one("feature_y")
        self.assertEqual((executor.frame_reads, task.frame_reads), (0, 0))
        self.assertTrue(frame_recorder.flush(5.0))
        rows = _read_rows(session)
        last = rows[-1]
        self.assertEqual(last["kind"], "find_one")
        self.assertIsInstance(last["frame"], str)
        self.assertTrue((session / last["frame"]).is_file())

        # 3) 只带普通实例字段 executor.frame 的替身（现有 _StandaloneExecutorStub 风格）仍能取到帧
        plain_frame = _variant(_base_frame(640, 360), 4)
        stub_executor = NS(_frame=None, frame=plain_frame)
        frame_recorder.note(
            "click_box",
            frame_recorder._resolve_task_frame(NS(executor=stub_executor, name="普通替身")),
            task="普通替身",
            target="t",
        )
        self.assertTrue(frame_recorder.flush(5.0))
        rows = _read_rows(session)
        self.assertEqual(rows[-1]["kind"], "click_box")
        self.assertIsInstance(rows[-1]["frame"], str)
        self.assertTrue((session / rows[-1]["frame"]).is_file())


if __name__ == "__main__":
    unittest.main()