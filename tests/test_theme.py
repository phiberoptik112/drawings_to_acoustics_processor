"""The main widgets take their colors from the system palette, also after a live switch."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from drawing.pdf_viewer import PDFViewer
from help.help_panel import HelpPanelWidget
from ui.theme import ThemeWatcher

LIGHT = QPalette(QColor("#efefef"))
DARK = QPalette(QColor("#323232"))


@pytest.fixture
def app():
    app = QApplication.instance() or QApplication([])
    saved = app.palette()
    watcher = ThemeWatcher(app)
    yield app
    app.removeEventFilter(watcher)
    watcher.deleteLater()
    app.setPalette(saved)


def _switch(app, palette):
    app.setPalette(palette)
    for _ in range(3):
        app.processEvents()


def _toolbar_background(viewer):
    toolbar = viewer.page_label.parentWidget()
    return toolbar.grab().toImage().pixelColor(3, 3)


def test_pdf_toolbar_follows_theme_while_open(app):
    _switch(app, LIGHT)
    viewer = PDFViewer()
    viewer.resize(900, 400)
    viewer.show()
    _switch(app, LIGHT)
    assert _toolbar_background(viewer).lightness() > 200
    _switch(app, DARK)
    assert _toolbar_background(viewer).lightness() < 80
    assert viewer.page_label.palette().color(QPalette.WindowText).lightness() > 200
    viewer.close()


def test_help_text_is_rerendered_on_theme_change(app):
    _switch(app, LIGHT)
    panel = HelpPanelWidget()
    panel.show()
    panel._set_overview_html("<p><code>Overview text</code></p>")

    def code_background():
        cursor = panel.overview_browser.textCursor()
        cursor.setPosition(1)
        return cursor.charFormat().background().color()

    assert code_background().lightness() > 200
    _switch(app, DARK)
    assert code_background().lightness() < 80
    assert "Overview text" in panel.overview_browser.toPlainText()
    panel.close()
