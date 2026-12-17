"""Floating 布局自旋修复回归测试。

覆盖 ``Floating._place → content_height → invalidate → LayoutRequest →
QTimer.singleShot(0, _place)`` 自激死循环修复后的行为：

* ``RunConfirm`` 显示后 ``_place`` 在 500ms 内收敛，稳定期不再被调用；
* ``reject(); del; gc.collect()`` 后隐藏期 ``_place`` 严格为 0，无 pending singleShot 僵尸；
* 动态增删多行换行 ``Text`` 时面板高度正常增高/回落；
* 宿主/对话框 resize、模式切换、浅深主题切换不抛异常也不持续自旋。
"""

from __future__ import annotations

import gc
import os
import time
import unittest
import weakref

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from yes_nk.gui import quest_theme, theme
from yes_nk.gui.shell import floating, run_confirm
from yes_nk.gui.shell.widgets import Text as ShellText


def _items() -> list[dict]:
    return [
        {
            "key": f"task_{idx}",
            "name": f"任务项目 {idx}",
            "short": f"项目{idx}",
            "category": "日常养成",
            "icon": "heart",
            "kind": "plain",
            "included": True,
            "done": idx % 3 == 0,
            "done_text": "今天 08:30" if idx % 3 == 0 else "",
            "duration": 45.0,
        }
        for idx in range(8)
    ]


class FloatingSpinFixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        quest_theme.apply_app_font("zh_CN")

    def setUp(self) -> None:
        theme.set_theme("light")
        self._orig_place = floating.Floating._place
        self._calls: list[float] = []
        calls = self._calls
        orig = self._orig_place

        def counting_place(dialog) -> None:
            calls.append(time.perf_counter())
            orig(dialog)

        floating.Floating._place = counting_place
        self.host = QWidget()
        self.host.resize(1200, 760)
        self.host.show()
        QApplication.processEvents()

    def tearDown(self) -> None:
        floating.Floating._place = self._orig_place
        for child in self.host.findChildren(floating.Floating):
            try:
                child.reject()
            except RuntimeError:
                pass
        self.host.close()
        self.host.deleteLater()
        QApplication.processEvents()
        theme.set_theme("light")

    def _pump(self, ms: int) -> None:
        """在真实 Qt 事件循环（嵌套 QEventLoop）中运行 ms 毫秒，不触发窗口关闭。"""
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    def _dialog(self, **kwargs) -> run_confirm.RunConfirm:
        return run_confirm.RunConfirm(
            self.host,
            _items(),
            mode=kwargs.pop("mode", "incomplete"),
            in_clone=kwargs.pop("in_clone", False),
            eta_seconds=kwargs.pop("eta_seconds", 360),
            **kwargs,
        )

    def test_visible_place_converges_and_idle_does_not_spin(self) -> None:
        dlg = self._dialog()
        self._calls.clear()
        dlg.show()
        self._pump(500)

        self.assertTrue(dlg.isVisible())
        self.assertGreaterEqual(dlg.panel.width(), floating.Floating.PANEL_WIDTH)
        self.assertGreater(dlg.panel.height(), 100)
        self.assertLessEqual(
            len(self._calls),
            40,
            f"RunConfirm 显示后 500ms 内 _place 应已收敛，实际调用 {len(self._calls)} 次",
        )
        self.assertFalse(dlg._place_queued)

        self._calls.clear()
        self._pump(500)
        self.assertEqual(
            self._calls,
            [],
            f"稳定可见 500ms 内不应继续调用 _place，实际调用 {len(self._calls)} 次",
        )
        dlg.reject()

    def test_dynamic_wrapped_text_regrows_and_shrinks_panel(self) -> None:
        dlg = self._dialog()
        dlg.show()
        self._pump(500)
        self.assertTrue(dlg.isVisible())
        base_height = dlg.panel.height()

        self._calls.clear()
        extra = ShellText("额外的一行很长很长的说明文字 " * 4, "sub", wrap=True)
        dlg.column.addWidget(extra)
        self._pump(300)
        grown_height = dlg.panel.height()
        self.assertGreater(
            grown_height,
            base_height,
            f"加入多行换行 Text 后面板高度应增大：{base_height} -> {grown_height}",
        )
        self.assertTrue(extra.isVisible())
        self.assertGreaterEqual(len(self._calls), 1)
        self.assertLessEqual(len(self._calls), 10, "内容变更应只触发有限次重排")

        self._calls.clear()
        extra.setParent(None)
        extra.deleteLater()
        self._pump(300)
        self.assertEqual(
            dlg.panel.height(),
            base_height,
            "移除多行换行 Text 后面板高度应回落到原始值",
        )
        self.assertLessEqual(len(self._calls), 10, "内容移除应只触发有限次重排")

        self._calls.clear()
        self._pump(300)
        self.assertEqual(self._calls, [], "内容稳定后不应再调用 _place")
        dlg.reject()

    def test_reject_and_del_leaves_no_place_zombie(self) -> None:
        dlg = self._dialog()
        dlg.show()
        self._pump(500)
        self.assertTrue(dlg.isVisible())
        ref = weakref.ref(dlg)

        dlg.reject()
        self.assertFalse(dlg.isVisible())
        self.assertFalse(dlg._place_queued)
        del dlg
        gc.collect()
        gc.collect()

        self._calls.clear()
        self._pump(500)
        self.assertEqual(
            self._calls,
            [],
            f"reject + del + gc 后 500ms 内 _place 必须严格为 0，实际 {len(self._calls)} 次",
        )

        zombie = ref()
        if zombie is not None:
            # RunConfirm 的 Qt 父子所有权与子控件信号绑定可能让 Python 包装存活；
            # 这属于 Qt 对象树生命周期，不是 pending singleShot 僵尸。关键是不再被调度。
            self.assertFalse(zombie._place_queued)
            self.assertFalse(zombie.isVisible())
            self._calls.clear()
            self._pump(300)
            self.assertEqual(self._calls, [], "包装对象存活时也不应有任何 _place 调度")

    def test_reject_immediately_after_show_leaves_no_hidden_place_calls(self) -> None:
        dlg = self._dialog()
        dlg.show()
        dlg.reject()
        del dlg
        gc.collect()
        gc.collect()

        self._calls.clear()
        self._pump(500)
        self.assertEqual(
            self._calls,
            [],
            "显示后立即 reject 时，隐藏后的打开动画/定时器也不得继续调用 _place",
        )

    def test_bare_floating_wrapper_is_collectable_after_reject(self) -> None:
        class BareFloating(floating.Floating):
            pass

        dlg = BareFloating(None)
        dlg.show()
        self._pump(350)
        self.assertTrue(dlg.isVisible())
        ref = weakref.ref(dlg)

        dlg.reject()
        del dlg
        gc.collect()
        gc.collect()
        self.assertIsNone(ref(), "Floating 基类在 reject+del+gc 后不应被 pending singleShot 强引用")

        self._calls.clear()
        self._pump(300)
        self.assertEqual(self._calls, [])

    def test_resize_mode_and_theme_changes_do_not_spin_or_raise(self) -> None:
        dlg = self._dialog()
        dlg.show()
        self._pump(500)
        self.assertTrue(dlg.isVisible())

        self._calls.clear()
        self.host.resize(960, 640)
        self._pump(250)
        self.assertTrue(dlg.isVisible())
        self.assertGreaterEqual(dlg.panel.x(), 0)
        self.assertLessEqual(dlg.panel.width(), 960)
        self.assertLessEqual(len(self._calls), 10)

        self.host.resize(1200, 760)
        self._pump(250)
        self.assertTrue(dlg.isVisible())
        self.assertLessEqual(len(self._calls), 20)

        self._calls.clear()
        dlg.resize(900, 600)
        self._pump(250)
        self.assertTrue(dlg.isVisible())
        self.assertLessEqual(len(self._calls), 10)

        self._calls.clear()
        dlg.mode_switch.button("all").click()
        self._pump(250)
        self.assertEqual(dlg.mode, "all")
        self.assertLessEqual(len(self._calls), 10)

        self._calls.clear()
        theme.set_theme("dark")
        self._pump(250)
        self.assertTrue(dlg.isVisible())
        theme.set_theme("light")
        self._pump(250)
        self.assertTrue(dlg.isVisible())
        self.assertLessEqual(len(self._calls), 20)

        self._calls.clear()
        self._pump(400)
        self.assertEqual(
            self._calls,
            [],
            f"resize/模式/主题操作稳定后不应持续自旋，实际 {len(self._calls)} 次",
        )
        dlg.reject()


if __name__ == "__main__":
    unittest.main()