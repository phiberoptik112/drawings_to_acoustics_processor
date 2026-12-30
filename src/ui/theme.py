"""
System light/dark theme support.

Stylesheets take neutral colors from the palette with QSS ``palette(role)``
instead of hex values, e.g. ``background-color: palette(base)``. Qt resolves
those when a stylesheet is applied but not again when the system theme changes
while the app is open, so ThemeWatcher re-applies them.
"""

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication


def reapply_palette_styles():
    """Re-resolve the palette in every widget that has a stylesheet.

    All of them, not just those using palette(): Qt also keeps the old palette
    for a widget whose stylesheet only sets, say, the font weight.
    """
    for widget in QApplication.allWidgets():
        sheet = widget.styleSheet()
        if sheet:
            widget.setStyleSheet(sheet)


class ThemeWatcher(QObject):
    """Install one on the QApplication to follow theme changes at runtime."""

    def __init__(self, app):
        super().__init__(app)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(0)  # after Qt has updated the widgets' palettes
        self._timer.timeout.connect(reapply_palette_styles)
        app.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.ApplicationPaletteChange and obj is self.parent():
            self._timer.start()
        return False
