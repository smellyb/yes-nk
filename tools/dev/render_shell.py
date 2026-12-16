"""Offscreen full-page visual renderer and layout fit auditor for YES-NK.

Usage:
    python tools/dev/render_shell.py --out <dir> [--themes light,dark] [--sizes 1200x760,960x640]

Sets ``QT_QPA_PLATFORM=offscreen``, instantiates ``create_shell_host(standalone=True)``,
injects realistic isolated mock data (ReportPage TaskRuns, ProblemPage problem record,
HomePage idle/running/summary states, and RunConfirm modal), renders every available
page as PNGs into ``--out``, runs ``tests.ui_fit_audit.audit_widget(...)`` on each
screen, writes ``fit.jsonl``, and prints a concise pass/issue summary.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "tests") not in sys.path:
    sys.path.insert(0, str(ROOT / "tests"))
os.chdir(ROOT)


def _parse_sizes(raw: str) -> list[tuple[int, int, str]]:
    out: list[tuple[int, int, str]] = []
    for part in str(raw or "1200x760,960x640").split(","):
        item = part.strip().lower()
        if not item:
            continue
        w_str, h_str = item.split("x", 1)
        out.append((int(w_str), int(h_str), f"{int(w_str)}x{int(h_str)}"))
    return out or [(1200, 760, "1200x760")]


def _parse_themes(raw: str) -> list[str]:
    themes = [t.strip().lower() for t in str(raw or "light,dark").split(",") if t.strip()]
    return [t for t in themes if t in ("light", "dark")] or ["light", "dark"]


def _settle(rounds: int = 8) -> None:
    from PySide6.QtWidgets import QApplication

    for _ in range(rounds):
        QApplication.processEvents()


def _wait(ms: int) -> None:
    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _write_mock_image(path: Path, width: int = 640, height: int = 360) -> None:
    from PySide6.QtGui import QColor, QImage, QPainter

    path.parent.mkdir(parents=True, exist_ok=True)
    img = QImage(width, height, QImage.Format.Format_RGB32)
    img.fill(QColor("#23222E"))
    painter = QPainter(img)
    painter.fillRect(40, 40, width - 80, height - 80, QColor("#7467C4"))
    painter.end()
    img.save(str(path))


def _install_mock_data(tmp_dir: Path) -> dict[str, object]:
    """Inject realistic mock data into isolated temp storage (never real configs/)."""
    from yes_nk.tasks import problem_report, run_log, run_report

    configs_dir = tmp_dir / "configs"
    configs_dir.mkdir(parents=True, exist_ok=True)
    problems_dir = tmp_dir / "problem_report"
    problems_dir.mkdir(parents=True, exist_ok=True)

    run_report.set_storage_dir(configs_dir)

    sample_shot = tmp_dir / "sample_shot.png"
    _write_mock_image(sample_shot)

    now = time.time()
    today = run_log.day_key(now)

    # 1. Mock run_log entries for ReportPage grouped TaskRuns
    run_log_data = {
        "days": {
            today: [
                {
                    "name": "启动登录与签到奖励",
                    "state": run_log.DONE,
                    "started": now - 420,
                    "finished": now - 395,
                    "duration": 25.0,
                    "via": "一键日常",
                    "note": "",
                },
                {
                    "name": "邮箱一键领取",
                    "state": run_log.DONE,
                    "started": now - 390,
                    "finished": now - 378,
                    "duration": 12.0,
                    "via": "一键日常",
                    "note": "",
                },
                {
                    "name": "前哨基地收菜与一举歼灭",
                    "state": run_log.DONE,
                    "started": now - 375,
                    "finished": now - 350,
                    "duration": 25.0,
                    "via": "桌面分身",
                    "note": "已执行免费一举歼灭",
                },
                {
                    "name": "拦截战挑战与快速扫荡",
                    "state": run_log.FAIL,
                    "started": now - 340,
                    "finished": now - 295,
                    "duration": 45.0,
                    "via": "一键日常",
                    "note": "未识别到异常个体快速战斗入口",
                    "images": {"fail": [str(sample_shot)]},
                },
                {
                    "name": "拦截战挑战与快速扫荡",
                    "state": run_log.DONE,
                    "started": now - 260,
                    "finished": now - 220,
                    "duration": 40.0,
                    "via": "单独执行",
                    "note": "重试通过",
                },
            ]
        }
    }
    (configs_dir / "run_log.json").write_text(
        json.dumps(run_log_data, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 2. Mock run_reports.json for host legacy/current report page & summary
    summary_report = {
        "label": "全量日常一条龙",
        "mode": "all",
        "started": now - 420,
        "finished": now - 180,
        "ended": run_report.ENDED_DONE,
        "rows": [
            {
                "key": "启动登录与签到奖励",
                "name": "启动登录与签到奖励",
                "state": run_report.DONE,
                "started": now - 420,
                "finished": now - 395,
                "duration": 25.0,
                "note": "登录签到已完成",
            },
            {
                "key": "邮箱一键领取",
                "name": "邮箱一键领取",
                "state": run_report.DONE,
                "started": now - 390,
                "finished": now - 378,
                "duration": 12.0,
                "note": "全部领取",
            },
            {
                "key": "拦截战挑战与快速扫荡",
                "name": "拦截战挑战与快速扫荡",
                "state": run_report.DONE,
                "started": now - 260,
                "finished": now - 220,
                "duration": 40.0,
                "note": "快速战斗 3/3",
            },
        ],
    }
    (configs_dir / "run_reports.json").write_text(
        json.dumps(summary_report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (configs_dir / f"run_log_{today}.json").write_text(
        json.dumps(summary_report["rows"], ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # Point run_log to isolated temp folder so real configs/run_log.json is untouched
    orig_log_path = run_log._log_path
    orig_report_path = run_log._report_path
    run_log._log_path = lambda folder=None: (Path(folder) if folder else configs_dir) / "run_log.json"
    run_log._report_path = lambda folder=None: (Path(folder) if folder else configs_dir) / "run_reports.json"

    # 3. Mock problem_report record for ProblemPage
    orig_prob_root = problem_report._root_override
    problem_report._root_override = problems_dir
    day_dir = problems_dir / today
    day_dir.mkdir(parents=True, exist_ok=True)
    prob_frame = day_dir / "fail_frame.jpg"
    _write_mock_image(prob_frame, 960, 540)
    prob_log = day_dir / "fail-log.txt"
    prob_log.write_text(
        "10:12:01 INFO TaskExecutor InterceptionTask: 进入方舟 -> 拦截战\n"
        "10:12:45 WARN TaskExecutor InterceptionTask: 未识别到快速战斗按钮\n",
        encoding="utf-8",
    )
    prob_record = {
        "label": "全量日常一条龙",
        "started": now - 340,
        "finished": now - 295,
        "ended": problem_report.FAILED,
        "log_file": prob_log.name,
        "env": {
            "version": "0.1.0",
            "capture_method": "WGC",
            "game_size": [1920, 1080],
            "clone": False,
        },
        "problem": {
            "task": "拦截战挑战与快速扫荡",
            "stage": "识别快速战斗按钮",
            "note": "OCR 未命中快速战斗或扫荡入口",
            "frame": prob_frame.name,
            "steps": [
                {"at": now - 335, "task": "拦截战挑战与快速扫荡", "text": "进入方舟"},
                {"at": now - 320, "task": "拦截战挑战与快速扫荡", "text": "点击拦截战"},
                {"at": now - 300, "task": "拦截战挑战与快速扫荡", "text": "等待异常个体界面稳定"},
            ],
            "reads": [
                {"at": now - 300, "key": "当前界面", "text": "方舟大厅"},
                {"at": now - 296, "key": "OCR命中", "text": "无"},
            ],
            "logs": [
                {"at": now - 330, "text": "INFO InterceptionTask: 进入方舟 -> 拦截战", "count": 1},
                {"at": now - 296, "text": "WARN InterceptionTask: 未识别到快速战斗按钮", "count": 2},
            ],
            "before": [{"at": now - 300, "file": prob_frame.name}],
        },
        "extra_problems": [],
    }
    (day_dir / "20261216-101245-InterceptionTask.json").write_text(
        json.dumps(prob_record, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    return {
        "configs_dir": configs_dir,
        "summary_report": summary_report,
        "orig_log_path": orig_log_path,
        "orig_report_path": orig_report_path,
        "orig_prob_root": orig_prob_root,
    }


def _composite(window, dialog) -> object:
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QPainter

    picture = window.grab()
    if dialog is not None and dialog.isWindow() and dialog is not window:
        overlay = dialog.grab()
        painter = QPainter(picture)
        if dialog.size() == window.size():
            offset = QPoint(0, 0)
        else:
            offset = dialog.mapToGlobal(dialog.rect().topLeft()) - window.mapToGlobal(
                window.rect().topLeft()
            )
        painter.drawPixmap(offset, overlay)
        painter.end()
    return picture


def _apply_theme(host, mode: str) -> None:
    if hasattr(host, "apply_theme"):
        host.apply_theme(mode, save=False)
    try:
        from yes_nk.gui import theme

        if hasattr(theme, "set_theme_mode"):
            theme.set_theme_mode(mode)
        elif hasattr(theme, "set_dark"):
            theme.set_dark(mode == "dark")
    except Exception:
        pass


def _show_widget_in_host(host, page_widget, fallback_stack) -> None:
    """Display either a built-in host page or a standalone fallback page widget."""
    stack = getattr(host, "stack", None)
    if stack is not None:
        idx = stack.indexOf(page_widget)
        if idx < 0:
            idx = stack.addWidget(page_widget)
        stack.setCurrentIndex(idx)
    elif fallback_stack is not None:
        idx = fallback_stack.indexOf(page_widget)
        if idx < 0:
            idx = fallback_stack.addWidget(page_widget)
        fallback_stack.setCurrentIndex(idx)


def _mock_run_confirm_items() -> list[dict]:
    return [
        {
            "key": "启动登录与签到奖励",
            "name": "启动登录与签到奖励",
            "short": "启动登录",
            "category": "启动与奖励",
            "included": True,
            "done": True,
            "done_text": "今日已完成",
            "duration": 25.0,
        },
        {
            "key": "邮箱一键领取",
            "name": "邮箱一键领取",
            "short": "收取邮箱",
            "category": "启动与奖励",
            "included": True,
            "done": False,
            "duration": 12.0,
        },
        {
            "key": "前哨基地收菜与一举歼灭",
            "name": "前哨基地收菜与一举歼灭",
            "short": "前哨防御",
            "category": "日常养成",
            "included": True,
            "done": False,
            "duration": 25.0,
        },
        {
            "key": "拦截战挑战与快速扫荡",
            "name": "拦截战挑战与快速扫荡",
            "short": "拦截战",
            "category": "副本挑战",
            "included": True,
            "done": False,
            "duration": 45.0,
        },
    ]


def render(out_dir: Path, themes: list[str], sizes: list[tuple[int, int, str]]) -> int:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMainWindow
    from ui_fit_audit import audit_widget

    from yes_nk.gui.desktop_client import create_shell_host
    from yes_nk.gui.shell import clone_flow
    from yes_nk.tasks import problem_report, run_log, run_report

    out_dir.mkdir(parents=True, exist_ok=True)
    fit_path = out_dir / "fit.jsonl"
    if fit_path.exists():
        fit_path.unlink()

    app = QApplication.instance() or QApplication([])
    results: list[dict] = []

    with tempfile.TemporaryDirectory(prefix="yes_nk_render_") as tmp:
        mock_ctx = _install_mock_data(Path(tmp))
        try:
            win = QMainWindow()
            win.setWindowTitle("YES-NK Visual Audit")
            host = create_shell_host(parent_window=win, standalone=True)
            if hasattr(host, "live_timer") and host.live_timer.isActive():
                host.live_timer.stop()
            root_widget = getattr(host, "root_widget", None)
            if root_widget is not None:
                win.setCentralWidget(root_widget)
            win.show()
            _settle()

            # Prepare optional Wave 4A-4C fallback pages if not yet wired in host.pages
            extra_pages: dict[str, object] = {}
            pages_map = getattr(host, "pages", {}) or {}
            if "problem" not in pages_map:
                try:
                    from yes_nk.gui.shell.problem_page import ProblemPage

                    extra_pages["problem"] = ProblemPage(
                        navigate=lambda k: host.navigate(k) if hasattr(host, "navigate") else None
                    )
                except Exception:
                    traceback.print_exc()
            if "guide" not in pages_map:
                try:
                    from yes_nk.gui.shell.guide_page import GuidePage

                    extra_pages["guide"] = GuidePage(
                        navigate=lambda k: host.navigate(k) if hasattr(host, "navigate") else None
                    )
                except Exception:
                    traceback.print_exc()
            if "about" not in pages_map:
                try:
                    from yes_nk.gui.shell.about_page import AboutPage

                    extra_pages["about"] = AboutPage(window=win)
                except Exception:
                    traceback.print_exc()

            def record_screen(target_widget, grab_widget, theme_name: str, size_label: str, page_name: str) -> None:
                _wait(460)
                _settle(12)
                screen_id = f"{theme_name}-{size_label}-{page_name}"
                png_path = out_dir / f"{screen_id}.png"
                if grab_widget is not None:
                    grab_widget.grab().save(str(png_path))
                issues = audit_widget(target_widget)
                entry = {
                    "screen": screen_id,
                    "theme": theme_name,
                    "size": size_label,
                    "page": page_name,
                    "issue_count": len(issues),
                    "problems": issues,
                    "ok": len(issues) == 0,
                }
                results.append(entry)
                with fit_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")

            orig_active_run = clone_flow.active_run

            for mode in themes:
                _apply_theme(host, mode)
                _settle()
                for w, h, size_label in sizes:
                    win.setMinimumSize(min(w, 640), min(h, 480))
                    win.resize(w, h)
                    _wait(60)
                    _settle(10)

                    # 1. home_idle
                    if "home" in pages_map:
                        host.navigate("home")
                        if hasattr(host, "_refresh_home_metrics"):
                            host._refresh_home_metrics()
                        record_screen(win, win, mode, size_label, "home_idle")

                        # 2. home_running (mock active run)
                        now = time.time()
                        running_report = {
                            "label": "全量日常一条龙",
                            "mode": "all",
                            "started": now - 45,
                            "finished": None,
                            "current": "邮箱一键领取",
                            "rows": [
                                {"key": "启动登录与签到奖励", "name": "启动登录与签到奖励", "state": run_report.DONE, "started": now - 45, "finished": now - 20},
                                {"key": "邮箱一键领取", "name": "邮箱一键领取", "state": run_report.RUN, "started": now - 20},
                                {"key": "前哨基地收菜与一举歼灭", "name": "前哨基地收菜与一举歼灭", "state": run_report.WAIT},
                            ],
                        }
                        fake_task = SimpleNamespace(
                            name="全量日常一条龙",
                            current_subtask_name="邮箱一键领取 · 识别全部领取",
                            stage="邮箱一键领取",
                            remote=False,
                            paused=False,
                        )
                        try:
                            clone_flow.active_run = lambda r=running_report, t=fake_task: (r, t)
                            home_page = pages_map["home"]
                            if hasattr(home_page, "show_running"):
                                home_page.show_running(running_report, fake_task)
                            if hasattr(host, "_refresh_home_metrics"):
                                host._refresh_home_metrics()
                            record_screen(win, win, mode, size_label, "home_running")
                        finally:
                            clone_flow.active_run = orig_active_run
                            if hasattr(host, "_refresh_home_metrics"):
                                host._refresh_home_metrics()

                        # 3. home_summary (show summary settlement view)
                        home_page = pages_map["home"]
                        if hasattr(home_page, "show_report"):
                            home_page.show_report(mock_ctx["summary_report"])
                        elif hasattr(home_page, "show_summary"):
                            home_page.show_summary(mock_ctx["summary_report"])
                        elif hasattr(home_page, "set_view"):
                            home_page.set_view("summary")
                        record_screen(win, win, mode, size_label, "home_summary")
                        if hasattr(home_page, "leave_summary"):
                            home_page.leave_summary()
                        elif hasattr(home_page, "show_idle"):
                            home_page.show_idle()
                        elif hasattr(home_page, "set_view"):
                            home_page.set_view("idle")

                    # 4. Standard pages in host.pages + fallback Wave 4A-4C pages
                    ordered_pages = (
                        "tasks",
                        "report",
                        "problem",
                        "clone",
                        "debug",
                        "settings",
                        "guide",
                        "about",
                    )
                    for key in ordered_pages:
                        widget = pages_map.get(key)
                        if widget is not None:
                            host.navigate(key)
                            if hasattr(widget, "refresh"):
                                try:
                                    widget.refresh()
                                except Exception:
                                    pass
                            record_screen(win, win, mode, size_label, key)
                        elif key in extra_pages:
                            fb = extra_pages[key]
                            _show_widget_in_host(host, fb, getattr(host, "stack", None))
                            if hasattr(fb, "refresh"):
                                try:
                                    fb.refresh()
                                except Exception:
                                    pass
                            record_screen(win, win, mode, size_label, key)

                    # 5. RunConfirm modal
                    try:
                        from yes_nk.gui.shell.run_confirm import RunConfirm

                        dlg = RunConfirm(
                            win,
                            _mock_run_confirm_items(),
                            mode="incomplete",
                            in_clone=False,
                            eta_seconds=185.0,
                        )
                        if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
                            dlg.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, False)
                        dlg.setGeometry(win.geometry())
                        dlg.show()
                        dlg.resize(win.size())
                        if hasattr(dlg, "_place"):
                            dlg._place()
                        _wait(280)
                        _settle(10)
                        screen_id = f"{mode}-{size_label}-run_confirm"
                        _composite(win, dlg).save(str(out_dir / f"{screen_id}.png"))
                        issues = audit_widget(dlg)
                        entry = {
                            "screen": screen_id,
                            "theme": mode,
                            "size": size_label,
                            "page": "run_confirm",
                            "issue_count": len(issues),
                            "problems": issues,
                            "ok": len(issues) == 0,
                        }
                        results.append(entry)
                        with fit_path.open("a", encoding="utf-8") as fh:
                            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                        dlg.hide()
                        dlg.deleteLater()
                        _settle(4)
                    except Exception:
                        traceback.print_exc()

            win.close()
            _settle(4)
        finally:
            run_report.set_storage_dir(None)
            run_log._log_path = mock_ctx["orig_log_path"]
            run_log._report_path = mock_ctx["orig_report_path"]
            problem_report._root_override = mock_ctx["orig_prob_root"]

    total = len(results)
    passed = sum(1 for r in results if r["ok"])
    failed = total - passed
    total_issues = sum(r["issue_count"] for r in results)
    print(
        f"[render_shell] rendered={total} passed={passed} with_issues={failed} "
        f"total_issues={total_issues} fit_jsonl={fit_path}"
    )
    for r in results:
        if not r["ok"]:
            print(f"  ISSUE {r['screen']}: {r['issue_count']} problem(s) -> {r['problems'][:2]}")
    app.quit()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Offscreen full-page visual renderer for YES-NK.")
    parser.add_argument("--out", required=True, type=Path, help="Output directory for PNGs and fit.jsonl")
    parser.add_argument("--themes", default="light,dark", help="Comma-separated themes (light,dark)")
    parser.add_argument("--sizes", default="1200x760,960x640", help="Comma-separated WxH sizes")
    args = parser.parse_args(argv)

    from tools.live_test_guard import keep_until_exit

    keep_until_exit(["configs", "yes_nk_config.json"], name="render_shell", after_exit=False)
    return render(
        args.out.resolve(),
        _parse_themes(args.themes),
        _parse_sizes(args.sizes),
    )


if __name__ == "__main__":
    raise SystemExit(main())
