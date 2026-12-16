"""Part A Shell 9 大新页面/组件离屏功能、多主题与几何适配（1200x760 & 960x640）单元测试。"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHBoxLayout, QStackedWidget, QWidget

from tests import ui_fit_audit
from yes_nk import __version__
from yes_nk.gui import quest_theme, theme
from yes_nk.gui.shell import (
    about_page,
    fps_notice,
    guide_page,
    new_setting_notice,
    player_call_card,
    problem_page,
    run_confirm,
    sidebar,
    update_notes,
)
from yes_nk.tasks import DailyTask as DailyTaskMod
from yes_nk.tasks import problem_report
from yes_nk.utils import image_io


def _shell_window(side: sidebar.Sidebar, content: QWidget, w: int, h: int) -> QWidget:
    root = QWidget()
    root.resize(w, h)
    lay = QHBoxLayout(root)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(side)
    stack = QStackedWidget()
    stack.addWidget(content)
    lay.addWidget(stack, 1)
    root.show()
    QApplication.processEvents()
    return root


def _sample_record(tmp_path: Path) -> dict:
    now = time.time()
    frame_file = tmp_path / "stuck.jpg"
    image_io.write(frame_file, np.full((360, 640, 3), 85, dtype=np.uint8))
    before_paths = []
    for idx in range(problem_report.BEFORE_FRAMES):
        bf = tmp_path / f"b{idx + 1}.jpg"
        image_io.write(bf, np.full((180, 320, 3), 40 + idx * 20, dtype=np.uint8))
        before_paths.append({"at": now - (5 - idx) * 2, "path": str(bf)})

    rec_dir = tmp_path / "problem_report" / "2026-12-16"
    rec_dir.mkdir(parents=True, exist_ok=True)
    rec_json = rec_dir / "120000-000.json"
    rec_json.write_text("{}", encoding="utf-8")

    return {
        "path": str(rec_json),
        "label": "全量日常一条龙",
        "started": now - 45,
        "finished": now,
        "ended": problem_report.FAILED,
        "counts": {"done": 4, "skip": 2, "fail": 1},
        "frame_path": str(frame_file),
        "before_paths": before_paths,
        "problem": {
            "at": now,
            "how": "fail",
            "task": "竞技场（新人 + 特殊 + 冠军）",
            "stage": "查找对手列表",
            "note": "未找到对手战力数值",
            "env": {
                "version": __version__,
                "game_size": [1920, 1080],
                "window_mode": "窗口化",
                "capture_method": "WGC",
                "scaling": 100,
                "clone": False,
            },
            "steps": [
                {"at": now - 10, "task": "竞技场", "text": "进入方舟"},
                {"at": now - 4, "task": "竞技场", "text": "查找对手列表"},
            ],
            "reads": [{"key": "对手列表", "text": "未匹配战力区域"}],
            "logs": [{"at": now - 1, "level": 40, "text": "识别对手战力失败", "count": 1}],
        },
    }


class ShellPagesPart1Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        quest_theme.apply_app_font("zh_CN")

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        theme.set_theme("light")

    def tearDown(self) -> None:
        theme.set_theme("light")
        player_call_card._calls["calls"] = None
        self._tmp.cleanup()

    def _audit_page_both_modes_and_sizes(self, build_fn) -> None:
        for width, height in ((1200, 760), (960, 640)):
            side = sidebar.Sidebar()
            page = build_fn(side)
            win = _shell_window(side, page, width, height)
            try:
                for mode in ("light", "dark"):
                    theme.set_theme(mode)
                    self.app.processEvents()
                    issues = ui_fit_audit.audit_widget(win)
                    self.assertEqual(
                        issues,
                        [],
                        f"{type(page).__name__} @ {width}x{height} ({mode}) 几何问题: {issues}",
                    )
            finally:
                win.close()

    def test_sidebar_groups_badges_status_and_theme_signal(self) -> None:
        side = sidebar.Sidebar()
        expected_keys = {
            "home",
            "tasks",
            "report",
            "guide",
            "problem",
            "clone",
            "debug",
            "settings",
            "about",
        }
        self.assertEqual(set(side.items.keys()), expected_keys)
        self.assertEqual(side.width(), 216)

        nav_calls: list[str] = []
        theme_calls: list[tuple[str, object]] = []
        side.navigate.connect(nav_calls.append)
        side.theme_requested.connect(lambda m, pos: theme_calls.append((m, pos)))

        side.select("tasks")
        self.assertTrue(side.items["tasks"].is_selected())
        self.assertFalse(side.items["home"].is_selected())

        side.set_badge("tasks", "14/22")
        side.set_badge("problem", "2", "must")
        self.assertEqual(side.items["tasks"].badge_text(), "14/22")
        self.assertEqual(side.items["problem"].badge_text(), "2")

        side.items["debug"].click()
        self.assertEqual(nav_calls, ["debug"])

        side.theme_switch.button("dark").click()
        self.assertEqual(len(theme_calls), 1)
        self.assertEqual(theme_calls[0][0], "dark")
        self.assertIsInstance(theme_calls[0][1], QPoint)

        side.set_theme_mode("light")
        self.assertEqual(side.theme_switch.value(), "light")

        # Idle & Running 状态脚切换
        side.update_status(True, "nikke.exe", "1920×1080", running=False)
        self.assertEqual(side.footer.headline.full_text(), "已连接游戏")
        self.assertEqual(side.footer.line2.full_text(), "1920×1080")

        side.update_status(
            True,
            "正在执行",
            "",
            running=True,
            done=3,
            total=16,
            current_step="邮箱一键领取",
        )
        self.assertEqual(side.footer.line1.full_text(), "邮箱一键领取")
        self.assertEqual(side.footer.line2.full_text(), "3/16")

        win = _shell_window(side, QWidget(), 960, 640)
        try:
            for mode in ("light", "dark"):
                theme.set_theme(mode)
                self.app.processEvents()
                self.assertEqual(ui_fit_audit.audit_widget(side), [])
        finally:
            win.close()

    def test_run_confirm_modes_toggles_callbacks_and_fit_audit(self) -> None:
        items = [
            {
                "key": key,
                "name": key,
                "category": cat,
                "included": enabled,
                "done": idx < 2,
                "done_text": "今天 08:30" if idx < 2 else "",
                "duration": 25.0,
            }
            for idx, (key, cat, enabled, _cls) in enumerate(
                DailyTaskMod.ALL_PIPELINE_SPECS[:8]
            )
        ]

        confirmed: list[dict] = []
        cancelled: list[bool] = []
        host = QWidget()
        host.resize(1200, 760)
        host.show()
        self.app.processEvents()

        dlg = run_confirm.RunConfirm(
            host,
            items,
            mode="incomplete",
            in_clone=False,
            eta_seconds=360,
            on_confirm=confirmed.append,
            on_cancel=lambda: cancelled.append(True),
        )
        dlg.show()
        self.app.processEvents()

        # 默认 incomplete 跳过已完成的 2 项
        first_key = items[0]["key"]
        third_key = items[2]["key"]
        self.assertNotIn(first_key, dlg.run_keys())
        self.assertIn(third_key, dlg.run_keys())

        # 切换到全部重跑，已完成项也进入待跑集合
        dlg.mode_switch.button("all").click()
        self.assertEqual(dlg.mode, "all")
        self.assertIn(first_key, dlg.run_keys())

        # 点击 PickTile 临时取消勾选
        QTest.mouseClick(dlg.tiles[third_key], Qt.MouseButton.LeftButton)
        self.assertNotIn(third_key, dlg.run_keys())

        dlg.close_game.setChecked(True)
        dlg.continue_on_failure.setChecked(True)

        for width, height in ((1200, 760), (960, 640)):
            host.resize(width, height)
            for mode in ("light", "dark"):
                theme.set_theme(mode)
                self.app.processEvents()
                issues = ui_fit_audit.audit_widget(dlg)
                self.assertEqual(issues, [], f"RunConfirm {width}x{height} {mode}: {issues}")

        dlg.accept()
        self.assertEqual(len(confirmed), 1)
        self.assertTrue(confirmed[0]["close_game"])
        self.assertTrue(confirmed[0]["continue_on_failure"])

        dlg2 = run_confirm.RunConfirm(
            host,
            items,
            mode="incomplete",
            in_clone=True,
            on_cancel=lambda: cancelled.append(True),
        )
        dlg2.show()
        self.app.processEvents()
        self.assertEqual(dlg2.target_pill.full_text(), "桌面分身")
        dlg2.reject()
        self.assertEqual(cancelled, [True])
        host.close()

    def test_problem_page_empty_populated_actions_and_fit_audit(self) -> None:
        nav_targets: list[str] = []

        # 1. 空态审计
        with mock.patch.object(problem_report, "records", return_value=[]):
            self._audit_page_both_modes_and_sizes(
                lambda _s: problem_page.ProblemPage(navigate=nav_targets.append)
            )

        # 2. 有问题记录态审计 + 交互测试
        rec = _sample_record(self.tmp)
        with mock.patch.object(problem_report, "records", return_value=[rec]):
            self._audit_page_both_modes_and_sizes(
                lambda _s: problem_page.ProblemPage(navigate=nav_targets.append)
            )

            page = problem_page.ProblemPage(navigate=nav_targets.append)
            page.resize(900, 700)
            page.show()
            self.app.processEvents()

            self.assertFalse(page.empty.isVisible())
            self.assertTrue(page.columns.isVisible())

            # 复制长图 & 复制文字
            page.actions.copy_image_btn.click()
            self.assertFalse(QGuiApplication.clipboard().image().isNull())
            page.actions.copy_text_btn.click()
            self.assertIn("竞技场", QGuiApplication.clipboard().text())

            # 保存诊断长图
            save_target = self.tmp / "saved_diag.png"
            with mock.patch.object(
                problem_page.QFileDialog,
                "getSaveFileName",
                return_value=(str(save_target), "PNG (*.png)"),
            ):
                page.actions.save_image_btn.click()
            self.assertTrue(save_target.is_file())

            # 打包 GitHub ZIP
            zip_target = self.tmp / "issue_bundle.zip"
            with (
                mock.patch.object(
                    problem_page.QFileDialog,
                    "getSaveFileName",
                    return_value=(str(zip_target), "Zip (*.zip)"),
                ),
                mock.patch("yes_nk.utils.report_github.show_in_folder", return_value=True),
                mock.patch("yes_nk.utils.report_github.open_issue_page", return_value=True),
            ):
                page.actions.github_saved.guide = False
                page.actions.report_github.click()
            self.assertTrue(zip_target.is_file())
            self.assertTrue(page.actions.github_saved.isVisible())

            # 跳转调试工作台
            page.debug_nav_btn.click()
            self.assertEqual(nav_targets, ["debug"])
            page.close()

    def test_guide_page_carousel_seen_clears_badge_and_fit_audit(self) -> None:
        seen_file = self.tmp / "guide_seen.json"
        self.assertFalse(guide_page.seen(path=seen_file))

        def _build(side: sidebar.Sidebar) -> guide_page.GuidePage:
            return guide_page.GuidePage(sidebar=side, seen_file=seen_file)

        self._audit_page_both_modes_and_sizes(_build)

        side = sidebar.Sidebar()
        side.set_badge("guide", "必看", "must")
        nav_calls: list[str] = []
        gp = guide_page.GuidePage(
            navigate=nav_calls.append,
            sidebar=side,
            seen_file=seen_file,
        )
        self.assertEqual(len(gp.slides.cards), 4)
        self.assertEqual(gp.count.full_text(), "1 / 4")

        gp.next.click()
        self.assertEqual(gp.slides.index, 1)
        self.assertEqual(gp.count.full_text(), "2 / 4")

        gp.dots._on_pick(3)
        self.assertEqual(gp.slides.index, 3)
        self.assertFalse(gp.next.isEnabled())

        gp.show()
        self.app.processEvents()
        self.assertTrue(guide_page.seen(path=seen_file))
        self.assertEqual(side.items["guide"].badge_text(), "")
        gp.close()

    def test_update_notes_and_about_page(self) -> None:
        releases = update_notes.all_releases()
        self.assertGreaterEqual(len(releases), 1)
        versions = update_notes.load()
        self.assertIsNotNone(update_notes.notes_between(versions, None, f"v{__version__}"))
        self.assertEqual(update_notes.split_lines("• 第一条\n- 第二条"), ["第一条", "第二条"])

        self._audit_page_both_modes_and_sizes(lambda s: about_page.AboutPage(None, s))

        ap = about_page.AboutPage()
        self.assertTrue(ap.notes_box.is_expanded())
        ap.notes_box.toggle_btn.click()
        self.assertFalse(ap.notes_box.is_expanded())
        ap.notes_box.toggle_btn.click()
        self.assertTrue(ap.notes_box.is_expanded())
        self.assertGreaterEqual(len(ap.credit_rows), 5)

    def test_fps_notice_banner_and_countdown(self) -> None:
        navs: list[str] = []
        host = QWidget()
        host.resize(740, 400)
        lay = fps_notice.vbox(host, (12, 12, 12, 12), 8)
        banner = fps_notice.FpsBanner(on_navigate=navs.append)
        lay.addWidget(banner)
        host.show()

        self.assertFalse(banner.detect_and_update([], non_16_9=False, hdr_on=False, auto_detect=False))
        self.assertFalse(banner.isVisible())

        shown = banner.detect_and_update(
            ["RivaTuner (RTSS)"], non_16_9=True, hdr_on=True, auto_detect=False
        )
        self.assertTrue(shown)
        self.assertTrue(banner.isVisible())
        banner.settings_btn.click()
        banner.clone_btn.click()
        banner.guide_btn.click()
        self.assertEqual(navs, ["settings", "clone", "guide"])

        for mode in ("light", "dark"):
            theme.set_theme(mode)
            self.app.processEvents()
            self.assertEqual(ui_fit_audit.audit_widget(host), [])

        banner.close_btn.click()
        self.assertFalse(banner.isVisible())

        with mock.patch("yes_nk.utils.fps_tools.running", return_value=[]):
            self.assertTrue(fps_notice.go_ahead(host))

        dlg = fps_notice.FpsNotice(["Lossless Scaling"], host, seconds=3)
        dlg.show()
        self.app.processEvents()
        self.assertEqual(ui_fit_audit.audit_widget(dlg), [])
        dlg.go_button.click()
        host.close()

    def test_player_call_card_and_banner(self) -> None:
        resumed: list[bool] = []
        stopped: list[bool] = []

        host = QWidget()
        host.resize(740, 260)
        lay = player_call_card.vbox(host, (12, 12, 12, 12), 8)
        banner = player_call_card.PlayerCallBanner(
            on_resume=lambda: resumed.append(True),
            on_stop=lambda: stopped.append(True),
        )
        lay.addWidget(banner)
        host.show()

        banner.set_call("WeGame 需要扫码登录", "请在窗口中完成扫码后点击继续")
        self.assertTrue(banner.isVisible())
        self.assertIn("已等待", banner.elapsed_label.full_text())
        for mode in ("light", "dark"):
            theme.set_theme(mode)
            self.app.processEvents()
            self.assertEqual(ui_fit_audit.audit_widget(host), [])

        banner.resume_button.click()
        self.assertEqual(resumed, [True])
        self.assertFalse(banner.isVisible())

        banner.set_call("维护弹窗", "检测到维护提示")
        banner.stop_button.click()
        self.assertEqual(stopped, [True])

        # Calls + CallCard
        card = player_call_card.CallCard(
            on_resume=lambda: resumed.append(True),
            on_stop=lambda: stopped.append(True),
        )
        with mock.patch.object(player_call_card.player_call, "card_on", return_value=True):
            calls = player_call_card.Calls(
                host,
                make_card=lambda: card,
                sound=lambda: None,
            )
            calls.call("请完成验证码", from_clone=True)
            self.assertTrue(card.isVisible())
            self.assertIn("桌面分身", card.title.full_text())
            card.ok_button.click()
            self.assertEqual(len(resumed), 2)
        host.close()

    def test_new_setting_notice_once_per_version_and_schedule(self) -> None:
        seen_file = self.tmp / "new_setting_notice.json"
        self.assertTrue(new_setting_notice.should_show("0.1.0", seen_file))

        navs: list[str] = []
        card = new_setting_notice.NewSettingNoticeCard(
            navigate=navs.append,
            version="0.1.0",
            seen_file=seen_file,
        )
        host = QWidget()
        host.resize(740, 460)
        lay = new_setting_notice.vbox(host, (12, 12, 12, 12), 8)
        lay.addWidget(card)
        host.show()
        for mode in ("light", "dark"):
            theme.set_theme(mode)
            self.app.processEvents()
            self.assertEqual(ui_fit_audit.audit_widget(host), [])

        card.ack_btn.click()
        self.assertFalse(new_setting_notice.should_show("0.1.0", seen_file))

        # 新版本号会重新提示
        self.assertTrue(new_setting_notice.should_show("0.2.0", seen_file))

        class _FakeShell:
            def __init__(self) -> None:
                self.window = host
                self.shown: list[object] = []

            def navigate(self, key: str) -> None:
                navs.append(key)

            def show_notice_card(self, c: object) -> None:
                self.shown.append(c)

        shell = _FakeShell()
        timer = new_setting_notice.schedule(
            shell, delay_ms=0, version="0.2.0", seen_file=seen_file
        )
        self.assertIsNotNone(timer)
        assert timer is not None
        timer.stop()
        new_setting_notice.show_notice(shell, version="0.2.0", seen_file=seen_file)
        self.assertEqual(len(shell.shown), 1)
        host.close()


if __name__ == "__main__":
    unittest.main()
