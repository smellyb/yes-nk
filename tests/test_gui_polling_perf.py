"""Fix-R2-2 回归测试：GUI 轮询风暴、LiveView 幂等/缩放缓存、幂等重绘、主题与定时读取缓存。

覆盖：
* ``LiveView.set_remote`` 重复调用不清空画面、不重复同步解码 JPEG；本地模式不闪烁清屏；
* ``LiveView`` 预缩放 QPixmap 缓存跨 repaint 命中；
* ``BoardTile.set_state`` / ``RunRow.set`` / ``Text.set_role`` / ``Text.set_text`` 幂等跳过无效更新；
* ``theme.style_sheet()`` 按模式缓存，换肤后返回新样式表；
* ``schedule_ui.settings()`` 的 mtime 缓存、克隆隔离与写入后刷新；
* ``data.game_connection_status()`` 探测 TTL 缓存（Windows）；
* ``ProgressButton`` 隐藏停 16ms 帧定时器、重新显示恢复。
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication, QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell import data, home_page, progress_button, schedule_ui, widgets
from yes_nk.utils import desktop_clone


class GuiPollingPerfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        theme.set_theme("light")
        desktop_clone.mark_in_clone(None)
        self.tmp = tempfile.TemporaryDirectory()
        self._old_settings_file = schedule_ui.SETTINGS_FILE
        self._old_override = schedule_ui._file_override
        schedule_ui._invalidate_settings_cache()
        self.hosts: list[QWidget] = []

    def tearDown(self) -> None:
        for host in self.hosts:
            try:
                host.close()
                host.deleteLater()
            except RuntimeError:
                pass
        self.app.processEvents()
        schedule_ui.SETTINGS_FILE = self._old_settings_file
        schedule_ui._file_override = self._old_override
        schedule_ui._invalidate_settings_cache()
        if hasattr(data, "_clear_connection_cache"):
            data._clear_connection_cache()
        theme.set_theme("light")
        desktop_clone.mark_in_clone(None)
        self.tmp.cleanup()

    def _host(self, width: int = 640, height: int = 420) -> QWidget:
        host = QWidget()
        host.resize(width, height)
        host.show()
        self.hosts.append(host)
        self.app.processEvents()
        return host

    def _jpeg(self, name: str = "clone-live.jpg") -> str:
        path = os.path.join(self.tmp.name, name)
        image = QImage(96, 54, QImage.Format.Format_RGB32)
        image.fill(QColor(90, 120, 200))
        self.assertTrue(image.save(path, "JPG"))
        return path

    # ------------------------------------------------------------ LiveView
    def test_liveview_set_remote_is_idempotent_and_does_not_redecode(self) -> None:
        host = self._host()
        live = home_page.LiveView(host)
        live.setGeometry(10, 10, 320, 200)
        live.show()
        self.app.processEvents()
        self.assertTrue(live.isVisible())
        self.assertTrue(live._local_timer.isActive())

        path = self._jpeg()
        real_qimage = home_page.QImage
        calls: list[tuple] = []

        def counting_image(*args, **kwargs):
            calls.append(args)
            return real_qimage(*args, **kwargs)

        with mock.patch.object(home_page, "QImage", side_effect=counting_image) as m_image:
            live.set_remote(path)
            self.assertEqual(m_image.call_count, 1)
            self.assertTrue(live.has_frame())
            self.assertEqual(live._remote_timer.interval(), 250)
            self.assertFalse(live._local_timer.isActive())
            stamp = live._remote_stamp
            cache_key = live._pixmap.cacheKey()
            self.assertIsNotNone(stamp)

            # 重复调用相同路径：幂等返回，不重置 stamp、不重复解码、不清空图像
            live.set_remote(path)
            live.set_remote(os.fspath(path))
            self.assertEqual(m_image.call_count, 1)
            self.assertEqual(live._remote_stamp, stamp)
            self.assertEqual(live._pixmap.cacheKey(), cache_key)
            self.assertTrue(live.has_frame())

        # 切回本地模式：只清一次；再次 set_remote(None) 不得清空当前帧（避免每秒闪烁）
        live.set_remote(None)
        self.assertFalse(live.has_frame())
        self.assertFalse(live._remote_timer.isActive())
        local_image = QImage(64, 36, QImage.Format.Format_RGB32)
        local_image.fill(QColor(30, 200, 120))
        live.set_image(local_image)
        self.assertTrue(live.has_frame())
        live.set_remote(None)
        self.assertTrue(live.has_frame(), "重复 set_remote(None) 不得清空本地画面")
        self.assertTrue(live._local_timer.isActive())

    def test_liveview_scaled_pixmap_cache_hits_across_paints(self) -> None:
        host = self._host()
        live = home_page.LiveView(host)
        live.setGeometry(10, 10, 320, 180)
        live.show()
        self.app.processEvents()
        image = QImage(160, 90, QImage.Format.Format_RGB32)
        image.fill(QColor(80, 100, 180))
        live.set_image(image)
        live.grab()
        self.assertIsNotNone(live._scaled)
        first_key, first_pixmap = live._scaled
        self.assertFalse(first_pixmap.isNull())
        self.assertGreater(first_pixmap.width(), 0)
        live.grab()
        self.assertIs(live._scaled[1], first_pixmap)
        self.assertEqual(live._scaled[0], first_key)
        # 更新图像后旧缩放缓存失效
        newer = QImage(160, 90, QImage.Format.Format_RGB32)
        newer.fill(QColor(180, 100, 80))
        live.set_image(newer)
        self.assertIsNone(live._scaled)
        live.grab()
        self.assertIsNotNone(live._scaled)
        self.assertNotEqual(live._scaled[0][0], first_key[0])

    # ------------------------------------------------------------ BoardTile / RunRow
    def test_board_tile_set_state_skips_unchanged_repaint(self) -> None:
        host = self._host()
        tile = home_page.BoardTile(
            "邮箱一键领取",
            {"short_name": "邮箱", "icon": "mail", "kind": "plain", "frequency": "daily"},
            True,
            False,
            None,
            on_toggle=lambda *_a: None,
            on_open=lambda *_a: None,
            parent=host,
        )
        tile.show()
        self.app.processEvents()
        record = {"finished": 1700000000, "ok": True, "days": {}}
        tile.set_state(True, False, record)
        with (
            mock.patch.object(tile, "update") as m_update,
            mock.patch.object(tile.name, "set_role") as m_name_role,
            mock.patch.object(tile.state_label, "set_text") as m_state_text,
            mock.patch.object(tile.state_label, "set_role") as m_state_role,
            mock.patch.object(tile.dots, "set_days") as m_days,
        ):
            tile.set_state(True, False, record)
            self.assertEqual(m_update.call_count, 0)
            self.assertEqual(m_name_role.call_count, 0)
            self.assertEqual(m_state_text.call_count, 0)
            self.assertEqual(m_state_role.call_count, 0)
            self.assertEqual(m_days.call_count, 0)

            tile.set_state(False, False, record)
            self.assertEqual(m_update.call_count, 1)
            self.assertEqual(m_name_role.call_count, 1)
            self.assertEqual(m_state_text.call_count, 1)
            self.assertEqual(m_state_role.call_count, 1)
            self.assertEqual(m_days.call_count, 1)

    def test_run_row_set_skips_unchanged_updates(self) -> None:
        host = self._host()
        row = home_page.RunRow("邮箱一键领取", host)
        row.set("run", "进行中（2/3）", "00:12")
        with (
            mock.patch.object(row.icon, "set_state") as m_icon,
            mock.patch.object(row.name, "set_role") as m_name_role,
            mock.patch.object(row.note, "set_text") as m_note_text,
            mock.patch.object(row.time, "set_text") as m_time_text,
            mock.patch.object(row, "update") as m_update,
        ):
            row.set("run", "进行中（2/3）", "00:12")
            for m in (m_icon, m_name_role, m_note_text, m_time_text, m_update):
                self.assertEqual(m.call_count, 0)
            row.set("run", "进行中（3/3）", "00:14")
            self.assertEqual(m_note_text.call_count, 1)
            self.assertEqual(m_time_text.call_count, 1)
            self.assertEqual(m_update.call_count, 0)  # state 未变不重绘高亮

    # ------------------------------------------------------------ Text
    def test_text_set_role_and_set_text_are_idempotent(self) -> None:
        host = self._host()
        label = widgets.Text("一个很长很长会被省略的任务名称测试文本", "h3", host, elide=True)
        label.setGeometry(0, 0, 40, 24)
        label.show()
        self.app.processEvents()
        label.set_role("muted")
        label.set_text("一个很长很长会被省略的任务名称测试文本")

        with (
            mock.patch.object(label, "_apply_weight", wraps=label._apply_weight) as m_weight,
            mock.patch.object(widgets, "QFontMetrics", wraps=widgets.QFontMetrics) as m_metrics,
            mock.patch.object(label, "setText", wraps=label.setText) as m_set_text,
        ):
            # 相同角色：跳过 _apply_weight（QFont 重建）
            label.set_role("muted")
            self.assertEqual(m_weight.call_count, 0)
            # 相同文本：省略标签跳过 QFontMetrics 重算与 setText
            label.set_text("一个很长很长会被省略的任务名称测试文本")
            self.assertEqual(m_metrics.call_count, 0)
            self.assertEqual(m_set_text.call_count, 0)

            # 角色变化必须生效
            label.set_role("h3")
            self.assertEqual(m_weight.call_count, 1)
            # 文本变化必须生效并重新省略
            label.set_text("新的任务名称变化了")
            self.assertEqual(label.full_text(), "新的任务名称变化了")
            self.assertGreaterEqual(m_set_text.call_count, 1)

    # ------------------------------------------------------------ theme
    def test_theme_style_sheet_cached_and_changes_with_mode(self) -> None:
        theme.set_theme("light")
        light_1 = theme.style_sheet()
        light_2 = theme.style_sheet()
        self.assertIs(light_1, light_2, "同模式下应命中缓存返回同一对象")
        self.assertIs(theme.style_sheet("light"), light_1)
        self.assertIn(theme.tokens("light")["bg"], light_1)

        theme.set_theme("dark")
        dark_1 = theme.style_sheet()
        dark_2 = theme.style_sheet()
        self.assertIs(dark_1, dark_2)
        self.assertNotEqual(dark_1, light_1)
        self.assertIn(theme.tokens("dark")["bg"], dark_1)
        self.assertNotIn(theme.tokens("light")["bg"], dark_1.split("QWidget#shellPage")[1].split("}")[0])

        # 显式传 mode 仍各自命中互不串味
        self.assertIs(theme.style_sheet("light"), light_1)
        self.assertIs(theme.style_sheet("dark"), dark_1)

    # ------------------------------------------------------------ schedule_ui
    def test_schedule_settings_mtime_cache_and_refresh_after_store(self) -> None:
        path = os.path.join(self.tmp.name, "scheduled_start.json")
        schedule_ui.set_settings_file(path)
        plan = schedule_ui.Settings(
            enabled=True,
            slots=[schedule_ui.Slot(hour=21, minute=0, days=[0, 1, 2, 3, 4, 5, 6])],
        )
        with (
            mock.patch.object(schedule_ui, "_backend", return_value=None),
            mock.patch.object(
                schedule_ui, "_read_json", wraps=schedule_ui._read_json
            ) as m_read,
        ):
            self.assertEqual(schedule_ui.store(plan), "")
            first = schedule_ui.settings()
            self.assertEqual(m_read.call_count, 1)
            second = schedule_ui.settings()
            self.assertEqual(m_read.call_count, 1, "mtime/size 未变时应命中缓存")
            self.assertIsNot(first, second, "应返回克隆副本避免调用方污染缓存")
            self.assertTrue(second.enabled)
            self.assertEqual(len(second.slots), 1)

            # 调用方修改返回值不影响缓存
            first.enabled = False
            self.assertTrue(schedule_ui.settings().enabled)

            # 写回后缓存失效并读到新值
            plan.enabled = False
            self.assertEqual(schedule_ui.store(plan), "")
            third = schedule_ui.settings()
            self.assertEqual(m_read.call_count, 2)
            self.assertFalse(third.enabled)

            # 同 tick 复用 settings() 结果计算 next_text
            clock, _day = schedule_ui.next_text(current=third)
            self.assertEqual((clock, _day), ("", ""))
            self.assertEqual(m_read.call_count, 2)

    def test_schedule_settings_cache_key_tracks_file_changes_on_disk(self) -> None:
        path = os.path.join(self.tmp.name, "scheduled_start.json")
        schedule_ui.set_settings_file(path)
        with mock.patch.object(schedule_ui, "_backend", return_value=None):
            self.assertFalse(schedule_ui.settings().enabled)
            # 外部写入（改变 mtime/size）后应自动失效
            other = schedule_ui.Settings(
                enabled=True,
                slots=[schedule_ui.Slot(hour=8, minute=15, days=[0, 1, 2, 3, 4, 5, 6])],
            )
            with open(path, "w", encoding="utf-8") as handle:
                import json

                handle.write(json.dumps(other.to_dict(), ensure_ascii=False, indent=2))
            loaded = schedule_ui.settings()
            self.assertTrue(loaded.enabled)
            self.assertEqual(loaded.slots[0].hour, 8)
            self.assertEqual(loaded.slots[0].minute, 15)

    # ------------------------------------------------------------ data TTL
    def test_game_connection_status_probe_ttl_cache(self) -> None:
        if sys.platform != "win32":
            self.skipTest("windows-only EnumWindows probe path")
        data._clear_connection_cache()
        with (
            mock.patch.object(data, "device_manager", return_value=None),
            mock.patch.object(data, "find_nikke_hwnd", return_value=0) as m_find,
        ):
            first = data.game_connection_status("NIKKE")
            second = data.game_connection_status("NIKKE")
            self.assertFalse(first["connected"])
            self.assertFalse(second["connected"])
            self.assertEqual(m_find.call_count, 1, "TTL 内重复查询应命中缓存")
            # 不同窗口标题不共用缓存
            data.game_connection_status("OtherTitle")
            self.assertEqual(m_find.call_count, 2)
            # 显式清空后重新探测
            data._clear_connection_cache()
            data.game_connection_status("NIKKE")
            self.assertEqual(m_find.call_count, 3)

    # ------------------------------------------------------------ ProgressButton
    def test_progress_button_stops_frame_timer_when_hidden(self) -> None:
        host = self._host()
        with mock.patch.object(progress_button, "reduced_motion", return_value=False):
            btn = progress_button.ProgressButton("运行中", "primary", None, "md", host)
        btn.setGeometry(20, 20, 170, 42)
        btn.show()
        self.app.processEvents()
        self.assertFalse(btn._reduced)
        btn.start()
        self.app.processEvents()
        self.assertTrue(btn._frame.isActive())

        btn.hide()
        self.app.processEvents()
        self.assertFalse(btn._frame.isActive(), "隐藏后必须停止 16ms 帧定时器")

        btn.show()
        self.app.processEvents()
        self.assertTrue(btn.isVisible())
        self.assertTrue(btn._frame.isActive(), "重新显示且仍 BUSY 时恢复帧定时器")
        btn.reset()
        self.app.processEvents()
        self.assertFalse(btn._frame.isActive())


if __name__ == "__main__":
    unittest.main()