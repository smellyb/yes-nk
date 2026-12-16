"""加快 ok-script 主窗口构建速度（对齐 YES-BD2 src/compat/startup_speed.py）。

ok-script 默认在主窗口初始化时为隐藏的旧版任务页面逐一挂载全局事件过滤器与所有 ConfigCard 控件。
本补丁在注入版 Shell 启动阶段跳过隐藏页面的全局滚动拦截器并延后 ConfigCard 内部控件构建，
显著缩短工具启动时间，功能配置完全不变。
"""

from __future__ import annotations

import logging
import sys
from typing import Any

try:
    from ok import Logger

    logger = Logger.get_logger(__name__)
except Exception:  # pragma: no cover
    logger = logging.getLogger(__name__)

PATCH_MARKER = "_ok_nk_startup_speed"
_building = True


def building() -> bool:
    return _building


def finish_building() -> None:
    """主窗口与 Shell 构建完成后调用，恢复后续弹窗滚动区域的默认保护。"""
    global _building
    _building = False


def _touch_scrolling_without_guard(original: Any) -> Any:
    def enable_touch_scrolling(scroll_area: Any) -> Any:
        if not _building:
            return original(scroll_area)
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QScroller

        viewport = scroll_area.viewport()
        viewport.setAttribute(Qt.WA_AcceptTouchEvents, True)
        QScroller.grabGesture(viewport, QScroller.ScrollerGestureType.TouchGesture)
        return None

    enable_touch_scrolling._ok_nk_original = original
    return enable_touch_scrolling


def install_touch_guard_skip() -> None:
    import ok.ui.qt.util.touch_scroll as touch_scroll

    original = touch_scroll.enable_touch_scrolling
    if getattr(original, "_ok_nk_original", None) is not None:
        return
    patched = _touch_scrolling_without_guard(original)
    import ok.ui.qt.MainWindow  # noqa: F401
    import ok.ui.qt.widget.Tab  # noqa: F401

    for name, module in list(sys.modules.items()):
        if name.startswith("ok.") and getattr(module, "enable_touch_scrolling", None) is original:
            module.enable_touch_scrolling = patched


def install_lazy_config_cards() -> None:
    """将 ok-script 原生 ConfigCard 的控件创建推迟至卡片首次展开时。"""
    from ok.ui.qt.tasks.ConfigCard import ConfigCard, ConfigContentMixin

    if getattr(ConfigCard, PATCH_MARKER, False):
        return
    build_content = ConfigContentMixin._init_config_content
    set_expand = ConfigCard.setExpand
    update_config = ConfigContentMixin.update_config

    def _init_config_content(
        self: Any,
        task: Any,
        config: Any,
        default_config: Any,
        config_description: Any,
        config_type: Any,
    ) -> Any:
        empty = not config or not (config.has_user_config() or default_config or config_type)
        if empty:
            return build_content(
                self, task, config, default_config, config_description, config_type
            )
        self.config = config
        self.config_widgets = []
        self.config_widget_by_key = {}
        self.config_keys = []
        self.default_config = default_config
        self.config_description = config_description
        self.config_type = config_type
        self.sub_configs_rules = {}
        self.sub_configs_controlled_keys = {}
        self.task = task
        self.reset_config = None
        self._ok_nk_pending_content = (
            task,
            config,
            default_config,
            config_description,
            config_type,
        )
        return None

    def _build_pending(self: Any) -> None:
        pending = getattr(self, "_ok_nk_pending_content", None)
        if pending is None:
            return
        self._ok_nk_pending_content = None
        task = getattr(self, "task", None) or pending[0]
        build_content(self, task, *pending[1:])

    def setExpand(self: Any, isExpand: bool) -> Any:
        if isExpand:
            try:
                _build_pending(self)
            except Exception as exc:
                logger.error(f"building the settings of {getattr(self, 'task', None)} failed", exc)
        return set_expand(self, isExpand)

    def _update_config(self: Any) -> Any:
        if getattr(self, "_ok_nk_pending_content", None) is not None:
            return None
        return update_config(self)

    ConfigCard._init_config_content = _init_config_content  # type: ignore[method-assign]
    ConfigCard.setExpand = setExpand  # type: ignore[method-assign]
    ConfigCard.update_config = _update_config  # type: ignore[method-assign]
    ConfigCard.build_pending_content = _build_pending  # type: ignore[attr-defined]
    setattr(ConfigCard, PATCH_MARKER, True)


def install_qss_cache() -> None:
    """Cache QSS resources and render separately for each palette, theme and font."""
    import qfluentwidgets.common.style_sheet as style_sheet

    if getattr(style_sheet, PATCH_MARKER, False):
        return
    read_file = style_sheet.getStyleSheetFromFile
    render = style_sheet.renderQss
    files: dict[str, str] = {}
    rendered: dict[tuple, str] = {}

    def getStyleSheetFromFile(file):
        if not isinstance(file, str):
            return read_file(file)
        text = files.get(file)
        if text is None:
            text = read_file(file)
            if text:
                files[file] = text
        return text

    def renderQss(qss: str) -> str:
        try:
            qconfig = style_sheet.qconfig
            color = qconfig.get(qconfig._cfg.themeColor)
            key = (
                qss,
                color.rgba(),
                bool(style_sheet.isDarkTheme()),
                tuple(qconfig.get(qconfig.fontFamilies) or ()),
            )
        except Exception:
            return render(qss)
        text = rendered.get(key)
        if text is None:
            text = render(qss)
            if len(rendered) > 2000:
                rendered.clear()
            rendered[key] = text
        return text

    style_sheet.getStyleSheetFromFile = getStyleSheetFromFile
    style_sheet.renderQss = renderQss
    setattr(style_sheet, PATCH_MARKER, True)


def install() -> bool:
    """启用启动加速补丁（无 ok-script / PySide6 时安全返回 False）。"""
    installed = False
    for step in (install_qss_cache, install_touch_guard_skip, install_lazy_config_cards):
        try:
            step()
            installed = True
        except Exception as exc:
            logger.debug(f"startup speed-up {step.__name__} skipped: {exc}")
    return installed
