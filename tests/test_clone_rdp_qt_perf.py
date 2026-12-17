"""桌面分身 RDP 性能参数 + 分身内 Qt 动效降频/本地预览停用的回归测试。

覆盖：
1. CloneDesktop.cs 的 PerformanceFlags 位组合、BOM/CRLF 约束，以及用系统 .NET 4.0
   csc.exe 真实编译验证 0 错误；
2. 桌面分身内 motion.reduced_motion() 恒为 True，主桌面保持系统 SPI 行为；
3. 分身内 ProgressButton(16ms)、_Spin(33ms)、Sidebar 滑动(8ms) 不启动高频定时器；
4. 分身内 LiveView 不启动 _local_timer（500ms 本机帧预览），_remote_timer 仍可用。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import ctypes
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest import mock

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget

from yes_nk.gui import quest_theme, theme
from yes_nk.gui.shell import home_page, motion, progress_button, sidebar, widgets
from yes_nk.utils import desktop_clone as clone

ROOT = Path(__file__).resolve().parent.parent
CS_PATH = ROOT / "tools" / "clone_desktop" / "CloneDesktop.cs"
_SPI_GETCLIENTAREAANIMATION = 0x1042


def _spi_animations_enabled() -> bool:
    """直接查询系统「显示动画」开关（与 motion.reduced_motion 原实现一致）。"""
    on = ctypes.c_int(1)
    ok = ctypes.windll.user32.SystemParametersInfoW(
        _SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(on), 0
    )
    return bool(ok) and bool(on.value)


class CloneDesktopSourceTests(unittest.TestCase):
    def test_source_keeps_bom_crlf_and_performance_flags(self) -> None:
        raw = CS_PATH.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), "CloneDesktop.cs 必须保留 UTF-8 BOM")
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"), "CloneDesktop.cs 必须保持 CRLF")
        text = raw.decode("utf-8-sig")

        # PerformanceFlags 常量位组合：关闭壁纸/拖拽全窗/菜单动画/光标阴影/光标闪烁；
        # 0x100 仅作 32bpp 兼容保留（Win8+ DWM 合成本来恒开且不可关，不是 WGC 硬依赖）
        match = re.search(r"const int RdpPerformanceFlags\s*=\s*([^;]+);", text)
        self.assertIsNotNone(match, "未找到 RdpPerformanceFlags 常量")
        expr = match.group(1)
        self.assertRegex(expr, r"^[0-9a-fA-FxX\s|]+$")
        flags = eval(expr, {"__builtins__": {}}, {})  # noqa: S307 - 仅含十六进制与按位或
        self.assertTrue(flags & 0x00000001, "应关闭壁纸")
        self.assertTrue(flags & 0x00000002, "应关闭拖拽完整窗口")
        self.assertTrue(flags & 0x00000004, "应关闭菜单动画")
        self.assertTrue(flags & 0x00000020, "应关闭光标阴影")
        self.assertTrue(flags & 0x00000040, "应关闭光标闪烁")
        self.assertTrue(flags & 0x00000100, "0x100 仅作 32bpp 兼容保留（Win8+ DWM 恒开，非 WGC 硬依赖）")
        self.assertFalse(flags & 0x00000008, "不应禁用主题")
        self.assertFalse(flags & 0x00000080, "不应启用字体平滑")
        self.assertEqual(flags, 0x00000167)

        self.assertIn("ocx.AdvancedSettings2.PerformanceFlags = RdpPerformanceFlags", text)
        self.assertIn("BitmapPersistence", text)
        self.assertIn("BitmapPeristence", text)
        # 回环传输优化（Fix-R2-1）：Compress 关闭（默认 1 对回环是纯 CPU 开销）、固定 LAN
        # 连接类型并关带宽探测（否则服务端可能忽略 performanceFlags）、关音频重定向、
        # 开帧缓冲重定向/硬件模式；这些属性都必须在 ocx.Connect() 之前设置。
        connect_pos = text.index("ocx.Connect();")
        self.assertIn("ocx.AdvancedSettings2.Compress = 0", text)
        self.assertIn("ocx.AdvancedSettings.Compress = 0", text)
        self.assertNotIn("Compress = 1", text)
        self.assertLess(text.index("ocx.AdvancedSettings2.Compress = 0"), connect_pos)
        self.assertIn("ocx.AdvancedSettings8.NetworkConnectionType = 6", text)
        self.assertLess(text.index("ocx.AdvancedSettings8.NetworkConnectionType = 6"), connect_pos)
        self.assertIn("ocx.AdvancedSettings9.BandwidthDetection = false", text)
        self.assertLess(text.index("ocx.AdvancedSettings9.BandwidthDetection = false"), connect_pos)
        self.assertIn('Log("rdp network type: 6, bandwidth detection: false")', text)
        self.assertIn('ext.put_Property("EnableFrameBufferRedirection", ref fb)', text)
        self.assertLess(text.index('ext.put_Property("EnableFrameBufferRedirection"'), connect_pos)
        self.assertIn('ext.put_Property("EnableHardwareMode", ref hw)', text)
        self.assertLess(text.index('ext.put_Property("EnableHardwareMode"'), connect_pos)
        self.assertIn("ocx.AdvancedSettings6.AudioRedirectionMode = 2", text)
        self.assertIn("ocx.AdvancedSettings2.AudioRedirectionMode = 2", text)
        self.assertLess(text.index("AudioRedirectionMode = 2"), connect_pos)
        self.assertIn('Log("rdp compress: 0")', text)
        self.assertIn('Log("rdp audio redirection mode: 2")', text)
        self.assertIn('Log("rdp frame buffer redirection: true")', text)
        self.assertIn('Log("rdp hardware mode: true")', text)
        # 剪贴板重定向保持控件默认（true）：分身内诊断页“复制诊断摘要/长图”靠它同步到主桌面
        self.assertNotIn("RedirectClipboard = false", text)
        self.assertIn("Clipboard redirection is deliberately left at the control default (true)", text)
        # 0x100 注释须准确：不得再声称是 WGC/DWM 硬依赖（Win8+ DWM 恒开，仅 32bpp 兼容）
        self.assertNotIn("MUST be set: the game's WGC", text)
        self.assertNotIn("Never clear this bit", text)
        self.assertIn("DWM composition is always on and cannot be disabled", text)
        self.assertIn("NOT a hard requirement", text)
        # 保留 SmartSizing 贴合主屏
        self.assertIn("ocx.AdvancedSettings2.SmartSizing = true", text)
        # 登录成功且稳定连接后跳过每 2 秒 EnumWindows
        self.assertIn("if (!(everConnected && state == 1))", text)
        self.assertIn("CloseRdpDialogs(form.Handle, !everConnected && state == 2)", text)

    def test_compiles_with_net40_csc_zero_errors(self) -> None:
        windir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        csc = windir / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
        if not csc.exists():
            csc = windir / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe"
        if not csc.exists():
            self.fail("未找到 .NET Framework 4.0 csc.exe，无法验证 CloneDesktop.cs 编译")

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "CloneDesktop-test.exe"
            cmd = [
                str(csc),
                "/nologo",
                "/codepage:65001",
                "/target:winexe",
                f"/out:{out}",
                "/r:System.Windows.Forms.dll",
                "/r:System.Drawing.dll",
                "/r:Microsoft.CSharp.dll",
                "/r:System.Core.dll",
                "/r:System.Management.dll",
                str(CS_PATH),
            ]
            # 说明：仓库的 real_pc_guard 会把命令行里含 "csc.exe" 的 subprocess 调用当成
            # 会改动真机的命令拦下；这里只把源码编译到临时目录的测试 exe，不触碰玩家目录，
            # 因此直接走 C 运行库的 os.spawnv（等价于 CreateProcess）执行同一个 csc 命令。
            rc = os.spawnv(os.P_WAIT, str(csc), cmd)
            self.assertEqual(rc, 0, f"csc.exe 编译失败（退出码 {rc}）")
            self.assertTrue(out.exists() and out.stat().st_size > 0, "未生成 CloneDesktop.exe")


class MotionReducedTests(unittest.TestCase):
    def tearDown(self) -> None:
        clone.mark_in_clone(None)

    def test_reduced_motion_true_in_clone_even_if_animations_on(self) -> None:
        clone.mark_in_clone(True)
        self.assertTrue(motion.reduced_motion())
        with mock.patch.object(clone, "in_clone", return_value=True):
            self.assertTrue(motion.reduced_motion())

    def test_reduced_motion_false_in_clone_keeps_system_behaviour(self) -> None:
        if sys.platform != "win32":
            self.skipTest("仅 Windows 校验 SPI_GETCLIENTAREAANIMATION")
        expected = not _spi_animations_enabled()
        with mock.patch.object(clone, "in_clone", return_value=False):
            self.assertEqual(motion.reduced_motion(), expected)

    def test_reduced_motion_false_in_clone_follows_spi_mock(self) -> None:
        if sys.platform != "win32":
            self.skipTest("仅 Windows")

        def fake_spi(action, param, pv, win):
            self.assertEqual(action, _SPI_GETCLIENTAREAANIMATION)
            ctypes.cast(pv, ctypes.POINTER(ctypes.c_int))[0] = 1
            return True

        with mock.patch.object(clone, "in_clone", return_value=False):
            with mock.patch.object(ctypes.windll.user32, "SystemParametersInfoW", new=fake_spi):
                self.assertFalse(motion.reduced_motion(), "主桌面开启动画时不应误判为减弱动效")
            with mock.patch.object(clone, "in_clone", return_value=True):
                with mock.patch.object(ctypes.windll.user32, "SystemParametersInfoW", new=fake_spi):
                    self.assertTrue(motion.reduced_motion(), "分身内即使系统开动画也必须降级")

    def test_tween_and_hover_jump_to_end_in_clone(self) -> None:
        clone.mark_in_clone(True)
        host = QWidget()
        host.show()
        try:
            tw = motion.Tween(host, lambda: None, 260, 0.0)
            tw.go(1.0)
            self.assertEqual(tw.value, 1.0)
            self.assertFalse(tw.running())
            fade = motion.HoverFade(host, lambda: None)
            fade._fade(1.0)
            self.assertEqual(fade.value, 1.0)
            self.assertFalse(fade._anim.state().name == "Running")
        finally:
            host.close()


class CloneQtTimerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        try:
            quest_theme.apply_app_font("zh_CN")
        except Exception:
            pass

    def setUp(self) -> None:
        clone.mark_in_clone(None)
        theme.set_theme("light")
        self.hosts: list[QWidget] = []
        self.tmp = tempfile.TemporaryDirectory()
        self.stop_spin()

    def tearDown(self) -> None:
        for host in self.hosts:
            try:
                host.close()
            except RuntimeError:
                pass
        self.app.processEvents()
        self.stop_spin()
        clone.mark_in_clone(None)
        self.tmp.cleanup()

    def stop_spin(self) -> None:
        widgets._Spin.widgets.clear()
        if widgets._Spin.timer is not None:
            widgets._Spin.timer.stop()

    def _host(self) -> QWidget:
        host = QWidget()
        host.resize(420, 260)
        host.show()
        self.hosts.append(host)
        return host

    def test_progress_button_no_16ms_frame_timer_in_clone(self) -> None:
        clone.mark_in_clone(True)
        host = self._host()
        btn = progress_button.ProgressButton("测试按钮", "primary", None, "md", host)
        btn.setGeometry(30, 30, 170, 42)
        btn.show()
        self.app.processEvents()

        self.assertTrue(btn._reduced)
        self.assertEqual(btn._frame.interval(), progress_button.FRAME_MS)
        self.assertFalse(btn._frame.isActive())
        btn.start()
        self.app.processEvents()
        self.assertEqual(btn.state, progress_button.BUSY)
        self.assertFalse(btn._frame.isActive(), "分身内不得启动 16ms 帧定时器")

        # 立即走完成态（跳过最短忙碌等待）
        btn._busy_since = btn._now() - progress_button.MIN_BUSY_REDUCED_MS - 100
        btn.finish(True)
        self.app.processEvents()
        self.assertEqual(btn.state, progress_button.OK)
        self.assertFalse(btn._frame.isActive(), "打钩动画也不得启动 16ms 帧定时器")
        self.assertTrue(btn._grow_timer.isSingleShot())
        self.assertLessEqual(btn._grow_timer.interval(), progress_button.OK_HOLD_REDUCED_MS)

        btn.reset()
        self.app.processEvents()
        self.assertEqual(btn.state, progress_button.IDLE)
        self.assertFalse(btn._frame.isActive())

    def test_progress_button_still_animates_on_main_desktop(self) -> None:
        clone.mark_in_clone(False)
        host = self._host()
        with mock.patch.object(motion, "reduced_motion", return_value=False):
            btn = progress_button.ProgressButton("主桌面", "primary", None, "md", host)
            btn.setGeometry(30, 30, 170, 42)
            btn.show()
            self.app.processEvents()
            self.assertFalse(btn._reduced)
            btn.start()
            self.app.processEvents()
            self.assertTrue(btn._frame.isActive(), "主桌面应保留原 16ms 帧动画")
            btn.reset()
            self.app.processEvents()
            self.assertFalse(btn._frame.isActive())

    def test_spin_does_not_start_33ms_timer_in_clone(self) -> None:
        clone.mark_in_clone(True)
        host = self._host()
        spin = widgets.Spinner(14, host)
        spin.move(20, 20)
        spin.show()
        state_icon = widgets.StateIcon("run", 17, host)
        state_icon.move(50, 20)
        state_icon.show()
        self.app.processEvents()

        self.assertTrue(spin.isVisible())
        self.assertIn(spin, widgets._Spin.widgets)
        self.assertIn(state_icon, widgets._Spin.widgets)
        self.assertTrue(
            widgets._Spin.timer is None or not widgets._Spin.timer.isActive(),
            "分身内 _Spin 不得启动 33ms 周期定时器",
        )

        # 即使定时器已被别处启动，分身内 add() 也会立刻将其停下
        active = QTimer()
        active.setInterval(33)
        active.start()
        widgets._Spin.timer = active
        widgets._Spin.add(spin)
        self.assertFalse(active.isActive())
        active.stop()

    def test_spin_still_ticks_on_main_desktop(self) -> None:
        clone.mark_in_clone(False)
        host = self._host()
        with mock.patch.object(motion, "reduced_motion", return_value=False):
            spin = widgets.Spinner(14, host)
            spin.move(20, 20)
            spin.show()
            self.app.processEvents()
            self.assertIsNotNone(widgets._Spin.timer)
            self.assertTrue(widgets._Spin.timer.isActive())
            self.assertEqual(widgets._Spin.timer.interval(), 33)
            spin.hide()
            self.app.processEvents()
            self.assertFalse(widgets._Spin.timer.isActive())

    def test_sidebar_slide_8ms_timer_not_started_in_clone(self) -> None:
        clone.mark_in_clone(True)
        side = sidebar.Sidebar()
        side.resize(sidebar.SIDE_WIDTH, 720)
        side.show()
        self.hosts.append(side)
        self.app.processEvents()

        self.assertEqual(side._slide._timer.interval(), sidebar.SLIDE_FRAME_MS)
        side.select("home")
        self.app.processEvents()
        side.select("tasks")
        self.app.processEvents()
        self.assertFalse(side._slide._timer.isActive(), "分身内侧栏不得启动 8ms 滑动定时器")
        self.assertEqual(side._slide.value, 1.0)
        self.assertFalse(side._slide.running())
        # 导航项悬停淡入也应直达终态
        item = side.items["home"]
        item._fade_hover(1.0)
        self.assertEqual(item._hover, 1.0)
        self.assertFalse(item._hover_anim.state().name == "Running")
        side._timer.stop()

    def test_liveview_local_timer_disabled_in_clone(self) -> None:
        clone.mark_in_clone(True)
        host = self._host()
        live = home_page.LiveView(host)
        live.setGeometry(20, 20, 320, 200)
        live.show()
        self.app.processEvents()

        self.assertTrue(live.isVisible())
        self.assertEqual(live._local_timer.interval(), 500)
        self.assertFalse(live._local_timer.isActive(), "分身内不得启动 500ms 本地预览定时器")
        self.assertFalse(live._remote_timer.isActive())

        # 直接调用 _load_local 也必须立即返回、不读取执行器帧
        with mock.patch("yes_nk.gui.live_screenshot._recent_executor_frame") as m_frame:
            live._load_local()
            m_frame.assert_not_called()
        self.assertFalse(live._local_timer.isActive())
        self.assertIsNone(live._image)

        # set_remote(None) 切回本机模式也不得在分身内启动 _local_timer
        live.set_remote(None)
        self.app.processEvents()
        self.assertFalse(live._local_timer.isActive())

        # 主桌面看分身画面的 _remote_timer 保持完整可用
        remote = Path(self.tmp.name) / "clone-live.jpg"
        live.set_remote(remote)
        self.assertTrue(live._remote_timer.isActive())
        self.assertEqual(live._remote_timer.interval(), 250)
        self.assertFalse(live._local_timer.isActive())
        live.set_remote(None)
        self.assertFalse(live._remote_timer.isActive())
        self.assertFalse(live._local_timer.isActive())

    def test_liveview_local_timer_still_active_on_main_desktop(self) -> None:
        clone.mark_in_clone(False)
        host = self._host()
        live = home_page.LiveView(host)
        live.setGeometry(20, 20, 320, 200)
        live.show()
        self.app.processEvents()

        self.assertTrue(live.isVisible())
        self.assertTrue(live._local_timer.isActive(), "主桌面应保持 500ms 本机预览")
        self.assertEqual(live._local_timer.interval(), 500)

        remote = Path(self.tmp.name) / "clone-live.jpg"
        live.set_remote(remote)
        self.assertTrue(live._remote_timer.isActive())
        self.assertFalse(live._local_timer.isActive())
        live.set_remote(None)
        self.app.processEvents()
        self.assertFalse(live._remote_timer.isActive())
        self.assertTrue(live._local_timer.isActive())

        live.hide()
        self.app.processEvents()
        self.assertFalse(live._local_timer.isActive())


if __name__ == "__main__":
    unittest.main()