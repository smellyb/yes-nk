"""Detect sustained flat frames with corroboration from Unity Player.log."""

from __future__ import annotations

import os
from pathlib import Path
from time import monotonic

import numpy as np



ZERO_SIZE_LINE = b"RenderTexture.Create failed: width & height must be larger than 0"
ZERO_SIZE_LINES_PER_LOOK = 3
NO_PICTURE_SECONDS = 15.0
NO_PICTURE_FALLBACK_SECONDS = 60.0
# Read at most this much of what the log grew by since the last look.
LOG_READ_BYTES = 256 * 1024
FLAT_SHARE = 0.99
FLAT_LEVEL = 16


def player_log_path() -> Path | None:
    """The game's own log (Unity Player.log) of this Windows user."""
    override = os.environ.get("YES_NK_PLAYER_LOG")
    if override:
        return Path(override)
    home = os.environ.get("USERPROFILE")
    if not home:
        return None
    root = Path(home) / "AppData" / "LocalLow"
    try:
        logs = list(root.glob("*/*/Player.log"))
        matching = [
            p for p in logs
            if any(mark in str(p.relative_to(root)).lower() for mark in ("nikke", "胜利女神", "shiftup", "proximabeta"))
        ]
        return max(matching or logs, key=lambda p: p.stat().st_mtime, default=None)
    except OSError:
        return None


def flat_picture(frame) -> bool:
    """Nearly all of ``frame`` is one or two flat colours (nothing drawn)."""
    if frame is None or getattr(frame, "ndim", 0) < 2 or getattr(frame, "size", 0) == 0:
        return False
    small = np.asarray(frame)[::8, ::8]
    if small.ndim == 2:
        codes = (small // FLAT_LEVEL).astype(np.int32).ravel()
    else:
        quant = (small[..., :3] // FLAT_LEVEL).astype(np.int32)
        codes = (quant[..., 0] * 256 + quant[..., 1] * 16 + quant[..., 2]).ravel()
    if codes.size == 0:
        return False
    counts = np.bincount(codes)
    top_two = np.sort(counts)[-2:].sum()
    return float(top_two) / float(codes.size) >= FLAT_SHARE


class ZeroSizeLog:
    """New size-0 lines the game's log got since the last look."""

    def __init__(self, path: Path | None = None):
        self.path = path if path is not None else player_log_path()
        self._offset: int | None = None

    def new_lines(self) -> int | None:
        """How many size-0 lines were added since the last call; None when
        the log cannot be read (no file, no access)."""
        if self.path is None:
            return None
        try:
            size = self.path.stat().st_size
            start = 0 if self._offset is None or size < self._offset else self._offset
            start = max(start, size - LOG_READ_BYTES)
            with open(self.path, "rb") as log:
                log.seek(start)
                chunk = log.read(size - start)
        except OSError:
            self._offset = None
            return None
        self._offset = size
        return chunk.count(ZERO_SIZE_LINE)


class NoPictureWatch:
    """Looks one capture at a time; ``look`` is True once the game has drawn
    nothing for long enough (see the module notes)."""

    def __init__(self, log: ZeroSizeLog | None = None, clock=monotonic):
        self.log = log if log is not None else ZeroSizeLog()
        self.clock = clock
        self.since: float | None = None
        self.proof = ""

    def reset(self) -> None:
        self.since = None
        self.proof = ""

    def look(self, frame) -> bool:
        lines = self.log.new_lines()
        if not flat_picture(frame):
            self.reset()
            return False
        if lines is None:
            limit, proof = NO_PICTURE_FALLBACK_SECONDS, "截图一直是纯色"
        elif lines >= ZERO_SIZE_LINES_PER_LOOK:
            limit, proof = NO_PICTURE_SECONDS, "游戏日志一直写画面大小为 0，截图一直是纯色"
        else:
            self.reset()
            return False
        now = self.clock()
        if self.since is None or self.proof != proof:
            self.since, self.proof = now, proof
            return False
        return now - self.since >= limit

    def held_for(self) -> float:
        return 0.0 if self.since is None else self.clock() - self.since
