"""将 YES-NK 原生 Shell 侧边栏与页面直接注入 ok-script 主窗口（对齐 YES-BD2 install.py）。"""

from __future__ import annotations

from typing import Any

from yes_nk.gui.shell import actions, autorun, clone_flow
from yes_nk.gui.theme import DARK_TOKENS, LIGHT_TOKENS
from yes_nk.utils import desktop_clone as clone

MIN_WIDTH = 960
MIN_HEIGHT = 640


def _noop(*_args: Any, **_kwargs: Any) -> None:
    return None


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
        stack.setCurrentWidget(page)


class _ShellBase:
    pass


def install_shell(window: Any) -> Any:
    """幂等注入 YES-NK Shell 至 ok-script 主窗口，失败时返回 None 并保留原界面。"""
    existing = getattr(window, "_yes_nk_shell", None)
    if existing is not None:
        return existing

    try:
        from PySide6.QtCore import QObject, QTimer

        from yes_nk.gui.desktop_client import create_shell_host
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

            for page in self.host.pages.values():
                try:
                    page.setProperty("isStackedTransparent", True)
                except Exception:
                    pass
                stack.addWidget(page)

            h_box = getattr(target_window, "hBoxLayout", None)
            if h_box is not None:
                h_box.insertWidget(0, self.host.sidebar)

            _hide_old_navigation(target_window)
            _tidy_title_bar(target_window)
            _use_flat_background(target_window)

            try:
                if target_window.minimumWidth() < MIN_WIDTH or target_window.minimumHeight() < MIN_HEIGHT:
                    target_window.setMinimumSize(
                        max(target_window.minimumWidth(), MIN_WIDTH),
                        max(target_window.minimumHeight(), MIN_HEIGHT),
                    )
            except Exception:
                pass

            try:
                stack.currentChanged.connect(self._on_page_changed)
            except Exception:
                pass

            self._take_over_start_switch()
            actions.on_started(lambda: self.host.navigate("home"))
            self.host.navigate("home")

            if clone.in_clone():
                self._clone_timers = clone_flow.start_clone_loops(self)
                if hasattr(target_window, "showMinimized"):
                    QTimer.singleShot(1500, target_window.showMinimized)
                    QTimer.singleShot(4500, target_window.showMinimized)
            else:
                self._clone_timers = []
                autorun.schedule_autorun(
                    self,
                    self.host.controller,
                    on_log=self.host.append_log,
                )

        def _on_page_changed(self, _index: int) -> None:
            stack = getattr(self.window, "stackedWidget", None)
            if stack is None:
                return
            current = stack.currentWidget()
            for key, page in self.host.pages.items():
                if page is current:
                    for nav_key, item in self.host.nav_items.items():
                        item.set_selected(nav_key == key)
                    return
            if current is not None:
                # 拦截 ok-script 出错/暂停时自动切回旧版 start_tab/about_tab，只保留顶部提示条并留在现代首页
                try:
                    QTimer.singleShot(0, lambda: self.host.navigate("home"))
                except Exception:
                    pass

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
            if hasattr(self.window, "show_notification"):
                try:
                    msg = (
                        self.window.tr("Start Success.")
                        if not paused
                        else self.window.tr("Pause Success.")
                    )
                    self.window.show_notification(msg, tray=False)
                except Exception:
                    pass

    try:
        shell = Shell(window)
    except Exception:
        return None

    window._yes_nk_shell = shell
    try:
        from yes_nk.compat.startup_speed import finish_building

        finish_building()
    except Exception:
        pass
    return shell
