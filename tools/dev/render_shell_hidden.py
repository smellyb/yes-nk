"""Render YES-NK Shell pages with Windows' real DirectWrite font engine without
ever flashing a visible window on the user's desktop (modeled on YES-BD2
``tools/dev/render_shell_hidden.py``).

Usage:
    python tools/dev/render_shell_hidden.py --out <dir> [--themes light,dark] [--sizes 1200x760,960x640]
"""

from __future__ import annotations

import os
import runpy
import sys

os.environ["QT_QPA_PLATFORM"] = "windows"

from PySide6.QtCore import QEvent, QObject, Qt, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

_show = QWidget.show
_set_visible = QWidget.setVisible


def _hide_window(widget: QWidget) -> None:
    if not widget.isWindow():
        return
    widget.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
    if widget.windowOpacity() != 0.0:
        widget.setWindowOpacity(0.0)
    if not widget.testAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen):
        widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)


def _wrap(original):
    def wrapped(self, *args, **kwargs):
        _hide_window(self)
        return original(self, *args, **kwargs)

    return wrapped


def _set_visible_hidden(self, visible):
    if visible:
        _hide_window(self)
    return _set_visible(self, visible)


QWidget.show = _wrap(_show)
QWidget.setVisible = _set_visible_hidden
for _name in ("showNormal", "showMaximized", "showMinimized", "showFullScreen", "raise_"):
    setattr(QWidget, _name, _wrap(getattr(QWidget, _name)))


class _Hider(QObject):
    def eventFilter(self, watched, event):
        if event.type() in (
            QEvent.Type.Polish,
            QEvent.Type.Show,
            QEvent.Type.WinIdChange,
        ) and isinstance(watched, QWidget):
            _hide_window(watched)
        return False


_original_init = QApplication.__init__


def _init(self, *args, **kwargs):
    _original_init(self, *args, **kwargs)
    from yes_nk.gui.quest_theme import apply_app_font

    apply_app_font()
    self._hider = _Hider()
    self.installEventFilter(self._hider)
    self._sweep = QTimer()
    self._sweep.timeout.connect(lambda: [_hide_window(w) for w in self.topLevelWidgets()])
    self._sweep.start(50)


QApplication.__init__ = _init

here = os.path.dirname(os.path.abspath(__file__))
sys.argv = [os.path.join(here, "render_shell.py"), *sys.argv[1:]]
runpy.run_path(sys.argv[0], run_name="__main__")
