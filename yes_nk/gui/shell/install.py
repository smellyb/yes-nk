"""将 YES-NK 原生 Shell 侧边栏与 9 大页面装配到独立窗口或 ok-script 主窗口。

对齐 YES-BD2 ``src/ui/shell/install.py``：
- ``LaterPages`` 延迟建页（首页 / 使用说明 / 关于先建，其余 100ms 后或首次访问时构建）；
- 完整导航历史、鼠标侧键 / Alt+←→ 返回前进、220ms PageCover 切页与 550ms ThemeReveal；
- 崩溃恢复横幅（run_alive）、桌面分身通知/实时画面透传、托盘/热键/静音/游戏 HUD/定时任务与防休眠；
- 单测/离屏模式下安全跳过真实 Win32 热键、系统托盘与 COM 静音守护。
"""

from __future__ import annotations

from collections import deque
from datetime import datetime
import logging
import os
from typing import Any, Callable

try:
    from PySide6.QtCore import QEvent, QObject, QPoint, QTimer, Signal
except Exception:  # pragma: no cover - 无 PySide6 时仍允许导入辅助函数
    QEvent = None  # type: ignore[assignment]

    class QObject:  # type: ignore[no-redef]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            _ = (args, kwargs)

    class QTimer:  # type: ignore[no-redef]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            _ = (args, kwargs)

    class QPoint:  # type: ignore[no-redef]
        def __init__(self, x: int = 0, y: int = 0) -> None:
            self._x, self._y = x, y

        def x(self) -> int:
            return self._x

        def y(self) -> int:
            return self._y

    class Signal:  # type: ignore[no-redef]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            _ = (args, kwargs)

        def __get__(self, owner: Any, obj_type: Any = None) -> Any:
            return None


from yes_nk.gui.shell import actions, autorun, clone_flow, data
from yes_nk.gui.theme import DARK_TOKENS, LIGHT_TOKENS
from yes_nk.utils import desktop_clone as clone

logger = logging.getLogger(__name__)

MIN_WIDTH = 960
MIN_HEIGHT = 640
KEEP_AWAKE_CHECK_MS = 5000
LATER_PAGES_DELAY_MS = 100
AUTORUN_OPEN_DELAY_MS = 1500

_RUN_ALIVE_HOOKED = {"on": False}


def _noop(*_args: Any, **_kwargs: Any) -> None:
    return None


# ---------------------------------------------------------------- LaterPages


class LaterPages(dict):
    """Shell 的全部页面；部分页面延迟创建。

    ``pages[key]`` / ``pages.get(key)`` 访问尚未创建的页面时会先按顺序构建
    全部等待中的页面，确保调用方永远不会拿到缺失的页面。
    ``items()`` / ``values()`` 仅列已创建的页面（与 YES-BD2 一致）。
    """

    def __init__(self, add_page: Callable[[Any], None]) -> None:
        super().__init__()
        self._waiting: list[tuple[str, Callable[[], Any]]] = []
        self._add_page = add_page
        self._building = False

    def later(self, key: str, make: Callable[[], Any]) -> None:
        self._waiting.append((key, make))

    def waiting(self) -> list[str]:
        return [key for key, _ in self._waiting]

    def build_waiting(self) -> None:
        if self._building:
            return
        self._building = True
        try:
            while self._waiting:
                key, make = self._waiting.pop(0)
                try:
                    page = make()
                except Exception as exc:
                    logger.error("page %s could not be built: %s", key, exc)
                    continue
                dict.__setitem__(self, key, page)
                try:
                    self._add_page(page)
                except Exception as exc:
                    logger.error("page %s could not be attached: %s", key, exc)
        finally:
            self._building = False

    def add_now(self, key: str, page: Any) -> None:
        """立即放入一个已建好的页面并回调装配钩子。"""
        dict.__setitem__(self, key, page)
        self._add_page(page)

    def __getitem__(self, key: str) -> Any:
        if not dict.__contains__(self, key) and self._waiting:
            self.build_waiting()
        return dict.__getitem__(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        if not dict.__contains__(self, key) and self._waiting:
            self.build_waiting()
        return dict.get(self, key, default)

    def __contains__(self, key: object) -> bool:
        return dict.__contains__(self, key) or key in self.waiting()


def guarded_build(pages: LaterPages) -> Callable[[], Any]:
    from yes_nk.gui.shell.safe import guarded

    return guarded("build the other pages", pages.build_waiting)


# --------------------------------------------------------------- window utils


def _offscreen_platform() -> bool:
    """当前 Qt 是否运行在 offscreen 平台（无真实窗口可抓图）。"""
    try:
        if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
            return True
    except Exception:
        pass
    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None and str(app.platformName()).lower() == "offscreen":
            return True
    except Exception:
        pass
    return False


def _headless() -> bool:
    """单测进程或离屏平台返回 True，用于跳过真实系统级副作用。"""
    try:
        from yes_nk.utils import test_run

        if test_run.active():
            return True
    except Exception:
        pass
    return _offscreen_platform()


def _drop_old_touch_guards(window: Any) -> None:
    """移除旧版 ok 页面安装在全应用上的触摸滚动事件过滤器。"""
    try:
        from PySide6.QtWidgets import QAbstractScrollArea, QApplication
    except Exception:
        return
    app = QApplication.instance()
    if app is None:
        return
    dropped = 0
    try:
        for area in window.findChildren(QAbstractScrollArea):
            guard = getattr(area, "_touch_scroll_click_guard", None)
            if guard is not None:
                try:
                    app.removeEventFilter(guard)
                    dropped += 1
                except Exception:
                    pass
    except Exception:
        return
    if dropped:
        logger.info("shell: dropped %d old touch-scroll guards", dropped)


def _hide_old_navigation(window: Any) -> None:
    """永久隐藏 ok-script 自带左侧导航栏与窄窗折叠弹层。"""
    nav = getattr(window, "navigationInterface", None)
    if nav is None:
        return
    panel = getattr(nav, "panel", None)
    for target in (nav, panel):
        if target is not None:
            try:
                target.expand = _noop
                target.toggle = _noop
            except Exception:
                pass
    if panel is not None:
        try:
            window.removeEventFilter(panel)
        except Exception:
            pass
        try:
            if panel.parent() is not nav:
                panel.hide()
                panel.setParent(nav)
                panel.move(0, 0)
        except Exception:
            pass
    try:
        nav.hide()
    except Exception:
        pass


_OLD_OK_TAB_ATTRS = (
    "start_tab",
    "onetime_tab",
    "trigger_tab",
    "schedule_tab",
    "schedule_task_tab",
    "edit_task_tab",
    "template_tab",
    "debug_tab",
    "run_code_tab",
    "setting_tab",
    "about_tab",
    "notification_tab",
)
_OLD_OK_TAB_LIST_ATTRS = ("grouped_task_tabs", "global_config_tabs")
_OLD_OK_TAB_TIMER_ATTRS = ("timer", "rotateTimer", "search_timer")


def _silence_hidden_ok_tabs(window: Any) -> int:
    """停止被 YES-NK Shell 隐藏的旧 ok-script 页签内部仍在空转的 QTimer（返回停止数）。

    旧导航隐藏后页面本身仍留在 stackedWidget 与 window 属性上，其内部定时轮询不会
    自动停止：TaskTab.timer（1 s，且无 parent）、StatusBar.rotateTimer（50 ms=20 Hz）、
    ScheduleTaskTab.timer（5 s，无 parent）、EditTaskTab.timer（1 s）等。
    这里只遍历明确属于旧 ok 页签的控件子树，绝不触碰 YES-NK Shell 自己挂在
    window/ShellHost 上的定时器、YES-NK 页面（带 _shell_page_key 标记）以及
    communicate.executor_paused 连接。
    """
    try:
        from PySide6.QtCore import QTimer as _QtTimer
    except Exception:
        return 0

    roots: list[Any] = []
    seen: set[int] = set()

    def _add(obj: Any) -> None:
        if obj is None:
            return
        if isinstance(obj, dict):
            for item in obj.values():
                _add(item)
            return
        if isinstance(obj, (list, tuple, set)):
            for item in obj:
                _add(item)
            return
        marker = id(obj)
        if marker in seen:
            return
        seen.add(marker)
        roots.append(obj)

    for name in _OLD_OK_TAB_ATTRS:
        try:
            _add(getattr(window, name, None))
        except Exception:
            continue
    for name in _OLD_OK_TAB_LIST_ATTRS:
        try:
            _add(getattr(window, name, None))
        except Exception:
            continue
    try:
        _add(getattr(window, "imported_tabs", None))
    except Exception:
        pass

    # stackedWidget 中除 YES-NK Shell 页面（带 _shell_page_key）外的旧 ok 页，
    # 覆盖 debug_tab / run_code_tab / 自定义 tab 等未挂到 window 属性上的页。
    stack = getattr(window, "stackedWidget", None)
    if stack is not None:
        try:
            count = int(stack.count())
        except Exception:
            count = 0
        for index in range(count):
            try:
                page = stack.widget(index)
            except Exception:
                continue
            if page is None:
                continue
            try:
                if getattr(page, "_shell_page_key", None) is not None:
                    continue
            except Exception:
                pass
            _add(page)

    stopped = 0
    stopped_ids: set[int] = set()

    def _stop(timer: Any) -> None:
        nonlocal stopped
        if timer is None or id(timer) in stopped_ids:
            return
        stop_fn = getattr(timer, "stop", None)
        if not callable(stop_fn):
            return
        stopped_ids.add(id(timer))
        try:
            is_active = getattr(timer, "isActive", None)
            active = bool(is_active()) if callable(is_active) else True
        except Exception:
            active = True
        try:
            stop_fn()
        except Exception:
            return
        if active:
            stopped += 1

    for root in roots:
        for attr in _OLD_OK_TAB_TIMER_ATTRS:
            try:
                _stop(getattr(root, attr, None))
            except Exception:
                pass
        try:
            for child_attr in ("start_card", "status_bar", "log_window"):
                child = getattr(root, child_attr, None)
                if child is not None:
                    for nested_attr in _OLD_OK_TAB_TIMER_ATTRS:
                        _stop(getattr(child, nested_attr, None))
        except Exception:
            pass
        try:
            for timer in root.findChildren(_QtTimer):
                _stop(timer)
        except Exception:
            pass

    if stopped:
        logger.info("shell: silenced %d hidden ok-script timers", stopped)
    return stopped


def _tidy_title_bar(window: Any) -> None:
    """保留标题栏拖拽与最小化/关闭按钮，隐藏重复的标题文本与图标。"""
    bar = getattr(window, "titleBar", None)
    if bar is None:
        return
    for attr in ("iconLabel", "titleLabel"):
        lbl = getattr(bar, attr, None)
        if lbl is not None:
            try:
                lbl.hide()
            except Exception:
                pass
    try:
        bar.raise_()
    except Exception:
        pass


def _use_flat_background(window: Any) -> None:
    """关闭 Windows 11 Mica 半透明材质，改用淡紫 / 深色纯色底。"""
    try:
        window.setMicaEffectEnabled(False)
    except Exception:
        pass
    try:
        from PySide6.QtGui import QColor

        window.setCustomBackgroundColor(
            QColor(LIGHT_TOKENS["bg"]),
            QColor(DARK_TOKENS["bg"]),
        )
    except Exception:
        pass


def _switch_to_page(window: Any, page: Any) -> None:
    if hasattr(window, "switchTo"):
        window.switchTo(page)
        return
    stack = getattr(window, "stackedWidget", None)
    if stack is not None:
        try:
            stack.setCurrentWidget(page)
        except Exception:
            pass


# ---------------------------------------------------------------- ShellHost


class ShellHost(QObject):
    """承载 YES-NK 9 大页面、侧边栏、导航历史与桌面守护生态的统一宿主。"""

    hotkey_pressed = Signal(str)

    def __init__(
        self,
        parent_window: Any = None,
        switch_page: Callable[[Any], None] | None = None,
        standalone: bool = False,
    ) -> None:
        q_parent = parent_window if isinstance(parent_window, QObject) else None
        super().__init__(q_parent)
        self.parent_window = parent_window
        self._switch_page_cb = switch_page
        self._standalone = bool(standalone)
        self._headless = _headless()
        self._shutdown = False
        self._shown_key: str | None = None
        self._logs: deque[str] = deque(maxlen=500)
        self._page_keys: dict[int, str] = {}
        self._key_pages: dict[str, Any] = {}
        self.page_map: dict[str, int] = {}
        self._compat_params: dict[str, tuple[Any, Any]] = {}
        self._compat_param_widgets: list[Any] = []
        self._compat_key: str | None = None
        self._compat_stale = True
        self._compat_reset_btn: Any = None
        self._debug_refresh_cb: Callable[[], None] = lambda: None
        self._clone_timers: list[Any] = []
        self._notice_timer: Any = None
        self._startup_timer: Any = None
        self._sound_timer: Any = None
        self._game_status: Any = None
        self._player_calls: Any = None
        self._schedule_watch: Any = None
        self._keep_awake_timer: Any = None
        self._awake_timer: Any = None
        self._autorun_timer: Any = None
        self._new_setting_timer: Any = None
        self._tray: Any = None
        self._hotkeys_started = False
        self._after_start_cb: Callable[[], None] | None = None

        # 控制器：动态读取 USER_OVERRIDE_CONFIG 以便单测替换配置路径。
        try:
            from yes_nk.gui import controller as controller_module

            cfg_path = getattr(controller_module, "USER_OVERRIDE_CONFIG", None)
            if cfg_path is not None:
                self.controller = controller_module.DesktopClientController(cfg_path)
            else:
                self.controller = controller_module.DesktopClientController()
        except Exception:
            from yes_nk.gui.controller import DesktopClientController

            self.controller = DesktopClientController()

        from PySide6.QtWidgets import QHBoxLayout, QStackedWidget, QWidget

        # 根容器与页面堆栈
        if self._standalone:
            root = QWidget()
            root.setObjectName("ShellRoot")
            root_layout = QHBoxLayout(root)
            root_layout.setContentsMargins(0, 0, 0, 0)
            root_layout.setSpacing(0)
            self.root_widget: Any = root
            self._root_layout: Any = root_layout
            self.stack: Any = QStackedWidget(root)
            root_layout.addWidget(self.stack, 1)
            self.window: Any = parent_window if isinstance(parent_window, QWidget) else root
        else:
            self.root_widget = parent_window
            self._root_layout = None
            self.stack = (
                getattr(parent_window, "stackedWidget", None)
                if parent_window is not None
                else None
            )
            self.window = parent_window
        self._window = self.window if isinstance(self.window, QWidget) else None

        from yes_nk.gui.shell.sidebar import Sidebar

        self.sidebar = Sidebar()
        self.nav_items = self.sidebar.items
        if self._standalone:
            try:
                self._root_layout.insertWidget(0, self.sidebar)
            except Exception:
                pass
        else:
            h_box = getattr(parent_window, "hBoxLayout", None)
            if h_box is not None and self.sidebar.parent() is None:
                try:
                    h_box.insertWidget(0, self.sidebar)
                except Exception:
                    pass

        self.pages = LaterPages(self._add_later_page)

        # 立即构建核心三页
        self._place_page(
            "home",
            self._build_home_page(),
        )
        self._place_page(
            "guide",
            self._build_guide_page(),
        )
        self._place_page(
            "about",
            self._build_about_page(),
        )

        # 延迟页面：任务设定 / 今日报表 / 问题回报 / 桌面分身 / 调试工具 / 设置
        self.pages.later("tasks", self._wrap_later("tasks", self._build_tasks_page))
        self.pages.later("report", self._wrap_later("report", self._build_report_page))
        self.pages.later("problem", self._wrap_later("problem", self._build_problem_page))
        self.pages.later("clone", self._wrap_later("clone", self._build_clone_page))
        self.pages.later("debug", self._wrap_later("debug", self._build_debug_page))
        self.pages.later("settings", self._wrap_later("settings", self._build_settings_page))

        # 侧边栏信号
        self.sidebar.navigate.connect(self._sidebar_clicked)
        self.sidebar.theme_requested.connect(
            lambda mode, origin: self.apply_theme(mode, save=True, origin=origin)
        )

        # 导航历史与切页遮罩
        from yes_nk.gui.shell import motion, nav_history

        self.cover = motion.PageCover(self.stack) if self.stack is not None else None
        self.history = nav_history.History()
        key_window = self._window if isinstance(self._window, QObject) else self.root_widget
        self.back_forward: Any = None
        if isinstance(key_window, QObject):
            try:
                self.back_forward = nav_history.BackForward(
                    key_window, self.go_back, self.go_forward
                )
            except Exception:
                self.back_forward = None
        if self.stack is not None:
            try:
                self.stack.currentChanged.connect(self._on_stack_changed)
            except Exception:
                pass

        # 初始主题（不写盘、不播放揭示动画）
        initial_mode = str(getattr(self.controller.state, "theme_mode", "light") or "light")
        self.apply_theme(initial_mode, save=False)

        # 首次同步开关状态
        try:
            data.sync_toggles_to_daily_task(dict(self.controller.state.daily_toggles or {}))
        except Exception:
            pass

        # 监听关闭 / 销毁以便释放所有定时器
        seen: set[int] = set()
        for target in (self.root_widget, self._window, self.parent_window):
            if not isinstance(target, QWidget) or id(target) in seen:
                continue
            seen.add(id(target))
            try:
                target.installEventFilter(self)
            except Exception:
                pass

        # 运行期每秒轻量刷新侧栏状态脚
        from yes_nk.gui.shell.safe import guarded

        self.live_timer = QTimer(self)
        self.live_timer.setInterval(1000)
        self.live_timer.timeout.connect(guarded("shell live state", self.refresh_live_state))
        self.live_timer.start()
        self.refresh_live_state()

        # 独立模式立即建好全部页面；嵌入模式 100ms 后后台补建
        if self._standalone:
            self.pages.build_waiting()
        else:
            QTimer.singleShot(LATER_PAGES_DELAY_MS, guarded_build(self.pages))

        # 导航到首页并注册启动回调
        self.navigate("home")
        self._after_start_cb = self._after_start
        actions.on_started(self._after_start_cb)

        self._wire_ecosystem()
        self.append_log("YES-NK Shell 已就绪（模块化 9 页与桌面分身闭环已启用）。")

    # ------------------------------------------------------------ page builders

    def _wrap_later(self, key: str, factory: Callable[[], Any]) -> Callable[[], Any]:
        def build() -> Any:
            page = factory()
            try:
                page._shell_page_key = key
                page.setProperty("isStackedTransparent", True)
            except Exception:
                pass
            return page

        return build

    def _place_page(self, key: str, page: Any) -> Any:
        try:
            page._shell_page_key = key
            page.setProperty("isStackedTransparent", True)
        except Exception:
            pass
        self.pages.add_now(key, page)
        return page

    def _add_later_page(self, page: Any) -> None:
        key = getattr(page, "_shell_page_key", None)
        if key is not None:
            self._key_pages[str(key)] = page
            self._page_keys[id(page)] = str(key)
        if self.stack is not None:
            try:
                idx = self.stack.addWidget(page)
                if key is not None:
                    self.page_map[str(key)] = idx
            except Exception:
                pass
        if key == "tasks":
            self._attach_tasks_compat(page)

    def _build_home_page(self) -> Any:
        from yes_nk.gui.shell.home_page import HomePage

        return HomePage(self.open_task, self.navigate, controller=self.controller)

    def _build_tasks_page(self) -> Any:
        from yes_nk.gui.shell.task_page import TaskPage

        return TaskPage(self.controller, on_log=self.append_log)

    def _build_report_page(self) -> Any:
        from yes_nk.gui.shell.report_page import ReportPage

        return ReportPage(
            on_go_home=lambda: self.navigate("home"),
            on_open_problem=lambda _task=None: self.navigate("problem"),
        )

    def _build_guide_page(self) -> Any:
        from yes_nk.gui.shell.guide_page import GuidePage

        return GuidePage(self.navigate, self.sidebar)

    def _build_problem_page(self) -> Any:
        from yes_nk.gui.shell.problem_page import ProblemPage

        return ProblemPage(self.navigate)

    def _build_clone_page(self) -> Any:
        from yes_nk.gui.shell.clone_guide_page import CloneGuidePage

        return CloneGuidePage(self.controller)

    def _build_debug_page(self) -> Any:
        from yes_nk.gui.debug_page import build_debug_workbench_page

        page, refresh_cb = build_debug_workbench_page(
            append_log=self.append_log,
            msg_parent=self._msg_parent,
            on_record_toggled=lambda val: setattr(
                self.controller.state, "record_frames", bool(val)
            ),
        )
        self._debug_refresh_cb = refresh_cb
        return page

    def _build_settings_page(self) -> Any:
        from yes_nk.gui.shell.settings_page import SettingsPage

        return SettingsPage(self.controller, self.sidebar, window=self._window)

    def _build_about_page(self) -> Any:
        from yes_nk.gui.shell.about_page import AboutPage

        return AboutPage(self._window, self.sidebar)

    # --------------------------------------------------------------- ecosystem

    def _msg_parent(self) -> Any:
        if isinstance(self._window, Any):
            try:
                from PySide6.QtWidgets import QWidget

                if isinstance(self._window, QWidget):
                    return self._window
            except Exception:
                pass
        try:
            from PySide6.QtWidgets import QWidget

            if isinstance(self.root_widget, QWidget):
                return self.root_widget
        except Exception:
            pass
        return None

    def _wire_ecosystem(self) -> None:
        from yes_nk.gui.shell.safe import guarded

        # 1. 崩溃 / 意外关闭恢复（run_alive）
        try:
            from yes_nk.tasks import run_alive

            report = guarded("crashed run", run_alive.recover)()
            if isinstance(report, dict):
                home = dict.get(self.pages, "home")
                if home is not None and hasattr(home, "show_report"):
                    try:
                        home.show_report(report)
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            from PySide6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None and not _RUN_ALIVE_HOOKED["on"]:
                from yes_nk.tasks import run_alive

                app.aboutToQuit.connect(
                    guarded("run mark on quit", run_alive.note_quit)
                )
                _RUN_ALIVE_HOOKED["on"] = True
        except Exception:
            pass

        # 2. 桌面分身：分身内跑轮询/发布/实时画面，主桌面透传通知并还原开机项
        in_clone = False
        try:
            in_clone = bool(clone.in_clone())
        except Exception:
            in_clone = False
        if in_clone:
            try:
                self._clone_timers = clone_flow.start_clone_loops(self)
            except Exception:
                self._clone_timers = []
        else:
            try:
                self._notice_timer = clone_flow.watch_clone_notices(self)
            except Exception:
                self._notice_timer = None
            try:
                self._startup_timer = clone_flow.watch_paused_startup(self)
            except Exception:
                self._startup_timer = None

        # 3. 玩家呼救卡（需要你操作）
        try:
            import shiboken6
            from yes_nk.gui.shell import player_call_card

            existing = getattr(player_call_card, "_calls", {}).get("calls")
            if existing is not None and not shiboken6.isValid(existing):
                player_call_card._calls["calls"] = None
            self._player_calls = player_call_card.start(self)
        except Exception:
            self._player_calls = None

        # 4. 系统托盘 / 运行静音（单测与离屏跳过真实 OS 钩子）
        if not self._headless:
            try:
                from yes_nk.gui.shell import tray

                self._tray = tray.start(self.window)
            except Exception:
                self._tray = None
            try:
                from yes_nk.gui.shell import sound_watch

                self._sound_timer = sound_watch.start(self)
            except Exception:
                self._sound_timer = None

        # 5. 游戏内防截屏悬浮状态条
        try:
            from yes_nk.gui.shell import game_status

            self._game_status = game_status.start(self, self._on_hotkey)
        except Exception:
            self._game_status = None

        # 6. 全局暂停 / 停止热键（单测与离屏跳过真实 RegisterHotKey）
        try:
            self.hotkey_pressed.connect(self._on_hotkey)
        except Exception:
            pass
        if not self._headless:
            try:
                from yes_nk.gui.shell import hotkeys

                listener = hotkeys.start(self.hotkey_pressed.emit)
                self._hotkeys_started = listener is not None
            except Exception:
                self._hotkeys_started = False

        # 7. 定时任务检查器（15s）
        try:
            from yes_nk.gui.shell import schedule_ui

            self._schedule_watch = schedule_ui.start_watch(self)
        except Exception:
            self._schedule_watch = None

        # 8. 版本新特性引导与「打开就自动跑」（单测与离屏跳过弹窗/自动启动）
        if not self._headless:
            try:
                from yes_nk.gui.shell import new_setting_notice

                self._new_setting_timer = new_setting_notice.schedule(self)
            except Exception:
                self._new_setting_timer = None
            try:
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(
                    guarded(
                        "autorun on open",
                        lambda: autorun.schedule_on_open(self),
                    )
                )
                timer.start(AUTORUN_OPEN_DELAY_MS)
                self._autorun_timer = timer
            except Exception:
                self._autorun_timer = None

        # 9. 5s 防休眠守护
        try:
            timer = QTimer(self)
            timer.setInterval(KEEP_AWAKE_CHECK_MS)
            timer.timeout.connect(guarded("keep awake", self._keep_awake))
            timer.start()
            self._keep_awake_timer = timer
            self._awake_timer = timer
        except Exception:
            self._keep_awake_timer = None
            self._awake_timer = None

    def _keep_awake(self) -> None:
        from yes_nk.utils import keep_awake

        task = data.current_task()
        onetime = data.onetime_tasks()
        here = (task is not None and task in onetime) or data.waiting_for_login()
        paused = bool(getattr(task, "paused", False)) if task is not None else False
        level = keep_awake.level_for(
            here, paused, clone_flow.busy_in_clone(), keep_awake.on_clone_desktop()
        )
        keep_awake.apply(level)

    # ------------------------------------------------------------------ logs

    def append_log(self, msg: str) -> None:
        text = str(msg or "").strip()
        if not text:
            return
        stamp = datetime.now().strftime("%H:%M:%S")
        self._logs.append(f"[{stamp}] {text}")
        try:
            logger.info(text)
        except Exception:
            pass
        try:
            home = dict.get(self.pages, "home") if hasattr(self, "pages") else None
            if home is not None and hasattr(home, "append_log"):
                home.append_log(text)
        except Exception:
            pass

    def show_notification(
        self,
        message: Any,
        title: Any = "",
        error: bool = False,
        tray: bool = False,
    ) -> None:
        text = str(message or "").strip()
        if not text:
            return
        prefix = f"[{title}] " if title else ""
        self.append_log(prefix + text)
        parent = self.parent_window
        show = getattr(parent, "show_notification", None) if parent is not None else None
        if callable(show):
            try:
                show(text, title=title, error=bool(error), tray=bool(tray))
            except TypeError:
                try:
                    show(text, title)
                except Exception:
                    pass
            except Exception:
                pass

    # --------------------------------------------------------------- theme

    def _apply_root_style(self) -> None:
        if not self._standalone:
            return
        try:
            from PySide6.QtWidgets import QWidget
            from yes_nk.gui import theme as theme_mod

            if isinstance(self.root_widget, QWidget):
                bg = theme_mod.tokens()["bg"]
                self.root_widget.setStyleSheet(
                    f"QWidget#ShellRoot {{ background: {bg}; }}"
                )
        except Exception:
            pass

    def apply_theme(
        self,
        mode: str,
        save: bool = True,
        origin: Any = None,
    ) -> None:
        mode = "dark" if str(mode) == "dark" else "light"
        try:
            self.controller.state.theme_mode = mode
        except Exception:
            pass
        from yes_nk.gui import theme as theme_mod
        from yes_nk.gui.shell import motion

        win = self._window
        try:
            from PySide6.QtWidgets import QWidget

            if not isinstance(win, QWidget):
                win = self.root_widget if isinstance(self.root_widget, QWidget) else None
        except Exception:
            win = None

        was_dark = theme_mod.is_dark()
        reveal = None
        if save and origin is not None and win is not None:
            try:
                for stale in win.findChildren(motion.ThemeReveal):
                    stale.finish()
            except Exception:
                pass
            try:
                if (
                    not _offscreen_platform()
                    and not motion.reduced_motion()
                    and win.isVisible()
                    and not win.isMinimized()
                    and win.width() > 0
                ):
                    shot = win.grab()
                    if not shot.isNull():
                        local = None
                        try:
                            from PySide6.QtWidgets import QWidget

                            if isinstance(origin, QWidget):
                                local = origin.mapTo(win, origin.rect().center())
                            elif hasattr(origin, "x") and hasattr(origin, "y"):
                                local = win.mapFromGlobal(
                                    QPoint(int(origin.x()), int(origin.y()))
                                )
                        except Exception:
                            local = None
                        if local is not None:
                            reveal = motion.ThemeReveal(win, shot, local)
            except Exception:
                reveal = None

        theme_mod.set_theme(mode)
        if reveal is not None:
            try:
                if theme_mod.is_dark() == was_dark:
                    reveal.finish()
                else:
                    reveal.start()
            except Exception:
                try:
                    reveal.finish()
                except Exception:
                    pass
        try:
            self.sidebar.set_theme_mode(mode)
        except Exception:
            pass
        self._apply_root_style()
        if save:
            try:
                self.controller.save_state()
            except Exception:
                pass

    # ------------------------------------------------------------ navigation

    def _page_now(self, key: str) -> Any:
        try:
            return dict.get(self.pages, key)
        except Exception:
            return None

    def _key_for_page(self, page: Any) -> str | None:
        if page is None:
            return None
        key = self._page_keys.get(id(page))
        if key:
            return key
        for candidate_key, candidate in self._key_pages.items():
            if candidate is page:
                return candidate_key
        for candidate_key in ("home", "tasks", "report", "guide", "problem", "clone", "debug", "settings", "about"):
            if dict.get(self.pages, candidate_key) is page:
                return candidate_key
        return None

    def navigate(self, key: str) -> None:
        if not hasattr(self, "pages"):
            return
        page = self.pages.get(key)
        if page is None:
            return
        switched = False
        if self._switch_page_cb is not None:
            try:
                self._switch_page_cb(page)
                switched = True
            except Exception:
                switched = False
        if not switched and self.stack is not None:
            try:
                self.stack.setCurrentWidget(page)
                switched = True
            except Exception:
                switched = False
        if not switched and self._switch_page_cb is not None:
            try:
                self._switch_page_cb(page)
            except Exception:
                pass
        if self._shown_key != key:
            self._on_page_changed_for(page)

    def _on_stack_changed(self, _index: int = 0) -> None:
        if self._shutdown or self.stack is None:
            return
        try:
            current = self.stack.currentWidget()
        except Exception:
            return
        if current is None:
            return
        self._on_page_changed_for(current)

    def _on_page_changed_for(self, page: Any) -> None:
        key = self._key_for_page(page)
        if key is None:
            if page is None:
                return
            window = self.parent_window
            if window is not None and page is getattr(window, "about_tab", None):
                try:
                    QTimer.singleShot(0, lambda: self.navigate("about"))
                except Exception:
                    pass
            elif not self._standalone:
                logger.info(
                    "ok opened an old page (%s), back to home", type(page).__name__
                )
                try:
                    QTimer.singleShot(0, lambda: self.navigate("home"))
                except Exception:
                    pass
            return
        if self._shown_key == key:
            try:
                self.sidebar.select(key)
            except Exception:
                pass
            return
        self._shown_key = key
        try:
            self.history.arrived(key)
        except Exception:
            pass
        try:
            self.sidebar.select(key)
        except Exception:
            pass
        if self.cover is not None:
            try:
                self.cover.play(page)
            except Exception:
                pass
        self._page_entered(key)

    def _page_entered(self, key: str) -> None:
        if key == "debug":
            try:
                self._debug_refresh_cb()
            except Exception:
                pass
        elif key == "clone":
            page = self._page_now("clone")
            refresh = getattr(page, "refresh", None)
            if callable(refresh):
                try:
                    refresh()
                except Exception:
                    pass

    def _sidebar_clicked(self, key: str) -> None:
        if key == "home":
            home = self._page_now("home")
            leave = getattr(home, "leave_summary", None)
            if callable(leave):
                try:
                    leave()
                except Exception:
                    pass
        self.navigate(key)

    def go_back(self) -> None:
        key = self.history.go_back()
        if key is not None:
            self.navigate(key)

    def go_forward(self) -> None:
        key = self.history.go_forward()
        if key is not None:
            self.navigate(key)

    def _after_start(self) -> None:
        current = None
        if self.stack is not None:
            try:
                current = self.stack.currentWidget()
            except Exception:
                current = None
        keep = getattr(current, "keep_page_on_start", None)
        if callable(keep):
            try:
                if keep():
                    return
            except Exception:
                pass
        self.navigate("home")

    def open_task(self, page_key: str, task_key: str) -> None:
        page = self.pages.get(page_key)
        if page is None:
            return
        self.navigate(page_key)
        select = getattr(page, "select", None)
        if callable(select) and task_key:
            try:
                select(task_key)
            except Exception:
                pass
        if page_key == "tasks":
            self._compat_key = None
            self._compat_stale = True

    # ------------------------------------------------------- live state / compat

    def _refresh_home_metrics(self) -> None:
        page = self._page_now("home")
        refresh = getattr(page, "refresh", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass

    def _refresh_report_page(self) -> None:
        page = self._page_now("report")
        refresh = getattr(page, "refresh", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass

    def _refresh_clone_checks(self) -> None:
        page = self._page_now("clone")
        refresh = getattr(page, "refresh", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass

    def _refresh_task_detail_panel(self) -> None:
        page = self._page_now("tasks")
        refresh = getattr(page, "refresh", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass

    def refresh_live_state(self) -> None:
        """每秒同步一次分身运行态与游戏连接状态到侧边栏状态脚。"""
        if self._shutdown:
            return
        try:
            if clone_flow.busy_in_clone():
                remote = clone_flow.remote_task()
                report = getattr(remote, "report", None) if remote is not None else None
                rows = report.get("rows") if isinstance(report, dict) else None
                if isinstance(rows, list) and rows:
                    done = sum(
                        1
                        for row in rows
                        if isinstance(row, dict)
                        and row.get("state") in ("done", "skip", "fail")
                    )
                    step = (remote.stage or remote.name) if remote is not None else ""
                    self.sidebar.update_status(
                        True,
                        "正在执行",
                        "",
                        running=True,
                        done=done,
                        total=len(rows),
                        current_step=step,
                    )
                else:
                    detail = (
                        (remote.stage or remote.name)
                        if remote is not None
                        else "正在分身内执行"
                    )
                    self.sidebar.update_status(True, "正在执行", detail, running=True)
                return
            conn = data.game_connection_status(
                self.controller.state.window_title,
                self.controller.state.resolution,
            )
            if conn.get("connected"):
                self.sidebar.update_status(
                    True,
                    str(conn.get("line1") or "nikke.exe"),
                    str(conn.get("resolution") or self.controller.state.resolution),
                )
            else:
                self.sidebar.update_status(
                    False,
                    str(conn.get("headline") or "未连接游戏"),
                    str(conn.get("line2") or "未连接"),
                )
        except Exception:
            pass

    def _attach_tasks_compat(self, page: Any) -> None:
        """在任务页挂载旧版参数面板兼容桥（原生 Qt 控件 + 「恢复默认」按钮）。"""
        try:
            from PySide6.QtWidgets import QPushButton

            btn = QPushButton("恢复默认", page)
            btn.setObjectName("compatResetTaskParams")
            btn.hide()
            btn.clicked.connect(lambda *_args: self._reset_selected_task_params())
            self._compat_reset_btn = btn
        except Exception:
            self._compat_reset_btn = None

    def _select_task_in_page(self, key: str) -> None:
        page = self.pages.get("tasks")
        if page is None:
            return
        select = getattr(page, "select", None)
        if callable(select):
            try:
                select(key)
            except Exception:
                pass
        elif hasattr(page, "select_task"):
            try:
                page.select_task(key)
            except Exception:
                pass
        self._compat_key = None
        self._compat_stale = True

    def _ensure_compat_params(self) -> dict[str, tuple[Any, Any]]:
        page = self._page_now("tasks")
        if page is None:
            page = self.pages.get("tasks")
        if page is None:
            return {}
        key = str(getattr(page, "_selected_key", "") or "")
        if not self._compat_stale and self._compat_key == key and self._compat_params:
            return self._compat_params

        for widget in self._compat_param_widgets:
            try:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
            except Exception:
                pass
        self._compat_param_widgets = []
        self._compat_params = {}
        self._compat_key = key
        self._compat_stale = False

        try:
            from PySide6.QtWidgets import (
                QCheckBox,
                QComboBox,
                QDoubleSpinBox,
                QLineEdit,
                QSpinBox,
            )
            from yes_nk.gui.task_config_store import (
                coerce_param_value,
                get_task_class_for_key,
                get_task_param_specs,
                load_task_config,
            )
        except Exception:
            return self._compat_params

        form = getattr(page, "config_form", None)
        task_cls = get_task_class_for_key(key) if key else None
        specs: list[Any] = []
        if task_cls is not None:
            try:
                specs = list(get_task_param_specs(task_cls))
            except Exception:
                specs = []
        if not specs and form is not None:
            specs = list(getattr(form, "specs", []) or [])

        values: dict[str, Any] = dict(getattr(form, "values", {}) or {})
        if not values and task_cls is not None:
            try:
                live_task = (
                    page._live_task_for(key, task_cls)
                    if callable(getattr(page, "_live_task_for", None))
                    else None
                )
                values = load_task_config(
                    task_cls,
                    live_task=live_task,
                    config_dir=getattr(page, "_config_dir", None),
                )
            except Exception:
                values = {}

        for spec in specs:
            try:
                cur = coerce_param_value(spec, values.get(spec.key, spec.default))
            except Exception:
                cur = values.get(spec.key, spec.default)
            widget: Any = None
            try:
                if spec.kind == "bool":
                    widget = QCheckBox(str(spec.key), page)
                    widget.setChecked(bool(cur))
                    widget.toggled.connect(
                        lambda checked, pk=spec.key: self._on_compat_param(
                            pk, bool(checked)
                        )
                    )
                elif spec.kind == "choice":
                    combo = QComboBox(page)
                    choices = [str(option) for option in (spec.choices or [])]
                    cur_txt = str(cur if cur is not None else spec.default)
                    if cur_txt and cur_txt not in choices:
                        choices.append(cur_txt)
                    for option in choices:
                        combo.addItem(option)
                    try:
                        combo.setEditable(bool(spec.editable_choice))
                    except Exception:
                        pass
                    idx = combo.findText(cur_txt)
                    if idx >= 0:
                        combo.setCurrentIndex(idx)
                    else:
                        combo.setCurrentText(cur_txt)
                    combo.currentTextChanged.connect(
                        lambda text, pk=spec.key: self._on_compat_param(pk, str(text))
                    )
                    widget = combo
                elif spec.kind == "int":
                    spin = QSpinBox(page)
                    spin.setRange(
                        int(spec.min_val if spec.min_val is not None else 0),
                        int(spec.max_val if spec.max_val is not None else 999999),
                    )
                    spin.setSingleStep(int(spec.step if spec.step is not None else 1))
                    spin.setValue(int(cur))
                    spin.valueChanged.connect(
                        lambda val, pk=spec.key: self._on_compat_param(pk, int(val))
                    )
                    widget = spin
                elif spec.kind == "float":
                    dspin = QDoubleSpinBox(page)
                    dspin.setDecimals(max(1, int(spec.decimals)))
                    dspin.setRange(
                        float(spec.min_val if spec.min_val is not None else 0.0),
                        float(spec.max_val if spec.max_val is not None else 999999.0),
                    )
                    dspin.setSingleStep(
                        float(spec.step if spec.step is not None else 0.1)
                    )
                    dspin.setValue(float(cur))
                    dspin.valueChanged.connect(
                        lambda val, pk=spec.key: self._on_compat_param(pk, float(val))
                    )
                    widget = dspin
                else:
                    edit = QLineEdit(str(cur if cur is not None else ""), page)
                    if getattr(spec, "placeholder", ""):
                        edit.setPlaceholderText(str(spec.placeholder))
                    edit.editingFinished.connect(
                        lambda pk=spec.key, ed=edit: self._on_compat_param(pk, ed.text())
                    )
                    widget = edit
            except Exception:
                widget = None
            if widget is None:
                continue
            try:
                widget.setObjectName(f"compatParam::{spec.key}")
            except Exception:
                pass
            try:
                widget.hide()
            except Exception:
                pass
            self._compat_param_widgets.append(widget)
            self._compat_params[str(spec.key)] = (spec, widget)
        return self._compat_params

    def _on_compat_param(self, param_key: str, raw_value: Any) -> None:
        page = self._page_now("tasks")
        if page is None:
            return
        form = getattr(page, "config_form", None)
        if form is None:
            return
        try:
            form.set_value(param_key, raw_value, emit=True)
            return
        except Exception:
            pass
        entry = self._compat_params.get(param_key)
        if entry is None:
            return
        try:
            from yes_nk.gui.task_config_store import (
                coerce_param_value,
                get_task_class_for_key,
                save_task_config,
            )

            spec, _widget = entry
            coerced = coerce_param_value(spec, raw_value)
            form.values[param_key] = coerced
            key = str(getattr(page, "_selected_key", "") or "")
            task_cls = get_task_class_for_key(key)
            if task_cls is not None:
                live_task = (
                    page._live_task_for(key, task_cls)
                    if callable(getattr(page, "_live_task_for", None))
                    else None
                )
                save_task_config(
                    task_cls,
                    form.values,
                    live_task=live_task,
                    config_dir=getattr(page, "_config_dir", None),
                )
        except Exception:
            pass

    def _reset_selected_task_params(self) -> None:
        page = self._page_now("tasks")
        if page is None:
            return
        key = str(getattr(page, "_selected_key", "") or "")
        reset = getattr(page, "_on_reset_defaults", None)
        if key and callable(reset):
            try:
                reset(key)
            except Exception:
                pass
        self._compat_key = None
        self._compat_stale = True

    @property
    def _task_param_widgets(self) -> dict[str, tuple[Any, Any]]:
        return self._ensure_compat_params()

    @property
    def detail_advanced_card(self) -> Any:
        page = self._page_now("tasks")
        if page is None:
            page = self.pages.get("tasks")
        if page is None:
            return None
        return getattr(page, "detail_advanced_card", None)

    @property
    def btn_toggle_advanced_params(self) -> Any:
        page = self._page_now("tasks")
        if page is None:
            page = self.pages.get("tasks")
        if page is None:
            return None
        return getattr(page, "btn_toggle_advanced_params", None)

    # ----------------------------------------------------------- hotkeys / quit

    def _on_hotkey(self, action: str) -> None:
        try:
            from yes_nk.gui.shell import hotkeys

            if (
                not data.busy()
                and clone_flow.remote_task() is not None
                and not clone_flow.front_is_ours()
            ):
                logger.info(
                    "hotkey %s ignored: run is in clone and another app is in front",
                    action,
                )
                return
            home = self._page_now("home")
            if action == hotkeys.PAUSE:
                pause = getattr(home, "_pause", None)
                if callable(pause):
                    pause(source="hotkey")
                else:
                    actions.toggle_pause(source="hotkey")
            elif action == hotkeys.STOP:
                stop = getattr(home, "_stop", None)
                if callable(stop):
                    stop(source="hotkey")
                else:
                    actions.stop(source="hotkey")
        except Exception:
            pass

    def eventFilter(self, watched: Any, event: Any) -> bool:
        try:
            if QEvent is not None and event.type() == QEvent.Type.Close:
                if watched in (self.root_widget, self._window, self.parent_window):
                    self.shutdown()
        except Exception:
            pass
        return False

    def shutdown(self) -> None:
        """关闭窗口或退出时释放定时器、热键与全局监听，避免后台残留。"""
        if self._shutdown:
            return
        self._shutdown = True
        for attr in (
            "live_timer",
            "_autorun_timer",
            "_keep_awake_timer",
            "_awake_timer",
            "_notice_timer",
            "_startup_timer",
            "_sound_timer",
            "_schedule_watch",
            "_new_setting_timer",
        ):
            timer = getattr(self, attr, None)
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass
        if self._game_status is not None:
            try:
                self._game_status.stop()
            except Exception:
                pass
            self._game_status = None
        if self._player_calls is not None:
            try:
                timer = getattr(self._player_calls, "_timer", None)
                if timer is not None:
                    timer.stop()
            except Exception:
                pass
            try:
                from yes_nk.gui.shell import player_call_card

                if getattr(player_call_card, "_calls", {}).get("calls") is self._player_calls:
                    player_call_card._calls["calls"] = None
            except Exception:
                pass
            self._player_calls = None
        if self._hotkeys_started:
            try:
                from yes_nk.gui.shell import hotkeys

                hotkeys.stop()
            except Exception:
                pass
            self._hotkeys_started = False
        if self._schedule_watch is not None:
            try:
                from yes_nk.gui.shell import schedule_ui

                if getattr(schedule_ui, "_watch_timer", None) is self._schedule_watch:
                    schedule_ui.stop_watch()
            except Exception:
                pass
            self._schedule_watch = None
        for timer in list(self._clone_timers):
            try:
                timer.stop()
            except Exception:
                pass
        self._clone_timers = []
        try:
            autorun.cancel_autorun()
        except Exception:
            pass
        if self._after_start_cb is not None:
            try:
                actions.remove_started(self._after_start_cb)
            except Exception:
                pass
            self._after_start_cb = None


def create_shell_host(
    parent_window: Any = None,
    switch_page: Callable[[Any], None] | None = None,
    standalone: bool = False,
) -> ShellHost:
    """构建 YES-NK Shell 界面宿主（独立 QMainWindow 或 ok-script 主窗口均可复用）。"""
    return ShellHost(parent_window, switch_page, standalone)


# ---------------------------------------------------------------- ok-script install


def install_shell(window: Any) -> Any:
    """幂等注入 YES-NK Shell 至 ok-script 主窗口，失败时返回 None 并保留原界面。"""
    existing = getattr(window, "_yes_nk_shell", None)
    if existing is not None:
        return existing

    try:
        from PySide6.QtCore import QObject, QTimer
    except Exception:
        return None

    class Shell(QObject):
        def __init__(self, target_window: Any) -> None:
            super().__init__(target_window)
            self.window = target_window
            self.host = create_shell_host(
                parent_window=target_window,
                switch_page=lambda page: _switch_to_page(target_window, page),
                standalone=False,
            )

            stack = getattr(target_window, "stackedWidget", None)
            if stack is None:
                raise RuntimeError("ok-script MainWindow 缺少 stackedWidget")

            h_box = getattr(target_window, "hBoxLayout", None)
            if h_box is not None and self.host.sidebar.parent() is None:
                try:
                    h_box.insertWidget(0, self.host.sidebar)
                except Exception:
                    pass

            _hide_old_navigation(target_window)
            _tidy_title_bar(target_window)
            _use_flat_background(target_window)
            _drop_old_touch_guards(target_window)
            _silence_hidden_ok_tabs(target_window)

            try:
                from yes_nk.gui import theme as theme_mod

                theme_mod.sync_fluent_accent()
            except Exception:
                pass

            try:
                if (
                    target_window.minimumWidth() < MIN_WIDTH
                    or target_window.minimumHeight() < MIN_HEIGHT
                ):
                    target_window.setMinimumSize(
                        max(target_window.minimumWidth(), MIN_WIDTH),
                        max(target_window.minimumHeight(), MIN_HEIGHT),
                    )
            except Exception:
                pass

            self._take_over_start_switch()
            self.host.navigate("home")

        def _take_over_start_switch(self) -> None:
            """阻止 ok-script 启动或暂停任务时跳回旧的 start_tab 页面。"""
            try:
                from ok.core.events import communicate
            except Exception:
                return
            old_handler = getattr(self.window, "executor_paused", None)
            if old_handler is not None:
                try:
                    communicate.executor_paused.disconnect(old_handler)
                except Exception:
                    pass
            try:
                communicate.executor_paused.connect(self._executor_paused)
            except Exception:
                pass

        def _executor_paused(self, paused: bool) -> None:
            stack = getattr(self.window, "stackedWidget", None)
            start_tab = getattr(self.window, "start_tab", None)
            if not paused and stack is not None and stack.currentWidget() is start_tab:
                self.host.navigate("home")
            show = getattr(self.window, "show_notification", None)
            if callable(show):
                try:
                    tr = getattr(self.window, "tr", lambda s: s)
                    msg = tr("Start Success.") if not paused else tr("Pause Success.")
                    show(msg, tray=False)
                except Exception:
                    pass

    try:
        shell = Shell(window)
    except Exception as exc:
        logger.warning("shell: install failed (%s)", exc)
        return None

    window._yes_nk_shell = shell
    try:
        from yes_nk.compat.startup_speed import finish_building

        finish_building()
    except Exception:
        pass
    return shell
