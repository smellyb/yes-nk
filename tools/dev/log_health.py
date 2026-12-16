"""Health check of YES-NK run logs: find where a run went round in circles.

Scans ``logs/yes-nk*.log`` (or explicitly supplied log files) for stretches
where a task kept logging without advancing ("no new step for N minutes"),
groups WARNING/ERROR counts, counts tool restarts, and summarizes daily runs
when given ``configs/run_log.json``.

Usage:
    python tools/dev/log_health.py [LOG ...] [--run-log configs/run_log.json]
        [--stall-minutes 4] [--out report.md]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LINE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ (?P<level>[A-Z]+) (?P<thread>\S+) "
    r"(?P<logger>[^:\s]+):(?P<message>.*)$"
)
NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)?")
SKIP_MESSAGES = ("info_set ", "OCR ")
TASK_LOGGER = re.compile(r"Task$")
TOOL_STARTS = ("ok-script init", "YES-NK Shell")
NEW_RUN_GAP = timedelta(minutes=10)
NOT_FAILURES = ("手动停止",)


@dataclass
class Line:
    at: datetime
    level: str
    thread: str
    logger: str
    message: str

    @property
    def key(self) -> str:
        return NUMBER.sub("N", self.message.strip())


@dataclass
class Stall:
    logger: str
    start: datetime
    end: datetime
    lines: int
    top: list[tuple[str, int]]

    @property
    def minutes(self) -> float:
        return (self.end - self.start).total_seconds() / 60


@dataclass
class Report:
    stalls: list[Stall] = field(default_factory=list)
    warnings: Counter = field(default_factory=Counter)
    first_seen: dict = field(default_factory=dict)
    last_seen: dict = field(default_factory=dict)
    starts: list[datetime] = field(default_factory=list)
    lines: int = 0


def parse(lines) -> list[Line]:
    out = []
    for raw in lines:
        found = LINE.match(raw.rstrip("\n"))
        if not found:
            continue
        try:
            at = datetime.strptime(found["ts"], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        out.append(Line(at, found["level"], found["thread"], found["logger"], found["message"]))
    return out


def analyse(lines: list[Line], stall_minutes: float = 4.0) -> Report:
    report = Report(lines=len(lines))
    limit = timedelta(minutes=stall_minutes)
    seen: dict[str, set] = defaultdict(set)
    last_new: dict[str, datetime] = {}
    last_at: dict[str, datetime] = {}
    repeats: dict[str, Counter] = defaultdict(Counter)

    def close(logger: str) -> None:
        if logger in last_new and last_at[logger] - last_new[logger] >= limit:
            report.stalls.append(
                Stall(
                    logger,
                    last_new[logger],
                    last_at[logger],
                    sum(repeats[logger].values()),
                    repeats[logger].most_common(3),
                )
            )

    def reset(logger: str) -> None:
        seen.pop(logger, None)
        last_new.pop(logger, None)
        last_at.pop(logger, None)
        repeats.pop(logger, None)

    for line in lines:
        if any(marker in line.message for marker in TOOL_STARTS):
            report.starts.append(line.at)
            for logger in list(last_at):
                close(logger)
                reset(logger)
            continue
        if line.level in ("WARNING", "ERROR"):
            key = f"{line.level} {line.logger}:{line.key}"
            report.warnings[key] += 1
            report.first_seen.setdefault(key, line.at)
            report.last_seen[key] = line.at
        if (
            line.thread != "TaskExecutor"
            or not TASK_LOGGER.search(line.logger)
            or line.message.startswith(SKIP_MESSAGES)
        ):
            continue
        logger = line.logger
        if logger in last_at and line.at - last_at[logger] > NEW_RUN_GAP:
            close(logger)
            reset(logger)
        if line.key not in seen[logger]:
            close(logger)
            seen[logger].add(line.key)
            last_new[logger] = line.at
            repeats[logger] = Counter()
        else:
            repeats[logger][line.key] += 1
        last_at[logger] = line.at
    for logger in list(last_at):
        close(logger)
    report.stalls.sort(key=lambda stall: stall.start)
    return report


def daily_runs(run_log: dict) -> list[tuple[str, int, list[tuple[str, str, str]]]]:
    """(day, items, [(item, state, note)] of the items that did not end well)."""
    out = []
    for day, rows in sorted((run_log.get("days") or {}).items()):
        bad = [
            (row.get("name", ""), row.get("state", ""), str(row.get("note", "")))
            for row in rows
            if row.get("state") == "fail"
            or (row.get("state") == "skip" and not any(w in str(row.get("note", "")) for w in NOT_FAILURES))
        ]
        out.append((day, len(rows), bad))
    return out


def render(report: Report, runs=None) -> str:
    out = ["# YES-NK 日志体检", ""]
    if runs is not None:
        clean = sum(1 for _day, _n, bad in runs if not any(state == "fail" for _i, state, _note in bad))
        out += [f"## 每天一键日常：{clean}/{len(runs)} 天没有失败项", ""]
        for day, items, bad in runs:
            if bad:
                out.append(f"- {day}（{items} 项）")
                out += [f"  - {item}：{state}，{note[:80]}" for item, state, note in bad]
        out.append("")
    out += [f"## 绕圈／一直等（{len(report.stalls)} 段，同一个任务只重复旧的话）", ""]
    for stall in report.stalls:
        out.append(
            f"- {stall.start:%m-%d %H:%M}–{stall.end:%H:%M}（{stall.minutes:.0f} 分）"
            f" {stall.logger}，重复 {stall.lines} 行"
        )
        out += [f"  - ×{count} {text[:110]}" for text, count in stall.top]
    out += ["", f"## 警告和错误（{sum(report.warnings.values())} 行，{len(report.warnings)} 种）", ""]
    for key, count in report.warnings.most_common(40):
        out.append(
            f"- ×{count} {report.first_seen[key]:%m-%d %H:%M}～{report.last_seen[key]:%m-%d %H:%M} {key[:150]}"
        )
    out += ["", f"工具启动 {len(report.starts)} 次；共读 {report.lines} 行。", ""]
    return "\n".join(out)


def default_log_paths() -> list[Path]:
    logs_dir = ROOT / "logs"
    if not logs_dir.is_dir():
        return []
    return sorted(logs_dir.glob("yes-nk*.log"))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("logs", nargs="*", type=Path)
    parser.add_argument("--run-log", type=Path)
    parser.add_argument("--stall-minutes", type=float, default=4.0)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    log_paths = args.logs or default_log_paths()
    lines: list[Line] = []
    for path in log_paths:
        if path.is_file():
            lines += parse(path.read_text(encoding="utf-8", errors="replace").splitlines())
    lines.sort(key=lambda line: line.at)
    runs = None
    run_log_path = args.run_log
    if run_log_path is None and (ROOT / "configs" / "run_log.json").is_file():
        run_log_path = ROOT / "configs" / "run_log.json"
    if run_log_path and run_log_path.is_file():
        runs = daily_runs(json.loads(run_log_path.read_text(encoding="utf-8")))
    text = render(analyse(lines, args.stall_minutes), runs)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
