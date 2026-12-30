"""Mouse wheel and middle-button navigation over a drawing with its overlay."""

import os
import sys

import fitz
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from drawing.drawing_overlay import DrawingOverlay
from drawing.drawing_tools import ToolType
from drawing.pdf_viewer import PDFViewer

AT = QPoint(200, 150)


class Rig:
    def __init__(self, pdf_path):
        self.viewer = PDFViewer()
        self.overlay = DrawingOverlay()
        self.overlay.setParent(self.viewer.pdf_label)
        self.viewer.add_navigation_source(self.overlay)
        self.viewer.scale_changed.connect(self.overlay.set_zoom_factor)
        self.viewer.scale_changed.connect(lambda _z: self.overlay.resize(self.viewer.pixmap.size()))
        self.viewer.resize(700, 500)
        self.viewer.show()
        assert self.viewer.load_pdf(pdf_path)
        self.overlay.resize(self.viewer.pixmap.size())
        QTest.qWait(20)
        self.h = self.viewer.scroll_area.horizontalScrollBar()
        self.v = self.viewer.scroll_area.verticalScrollBar()

    def wheel(self, delta, modifiers=Qt.NoModifier):
        glob = self.viewer.scroll_area.viewport().mapToGlobal(AT)
        QApplication.sendEvent(self.overlay, QWheelEvent(
            QPointF(self.overlay.mapFromGlobal(glob)), QPointF(glob), QPoint(), QPoint(0, delta),
            Qt.NoButton, modifiers, Qt.NoScrollPhase, False))
        QTest.qWait(40)

    def page_point_under_cursor(self):
        glob = self.viewer.scroll_area.viewport().mapToGlobal(AT)
        pos = self.viewer.pdf_label.mapFromGlobal(glob)
        return pos.x() / self.viewer.zoom_factor, pos.y() / self.viewer.zoom_factor


@pytest.fixture
def rig(tmp_path):
    QApplication.instance() or QApplication([])
    path = str(tmp_path / "sheet.pdf")
    doc = fitz.open()
    doc.new_page(width=1224, height=792)
    doc.save(path)
    doc.close()
    rig = Rig(path)
    yield rig
    rig.viewer.close()


def test_wheel_scrolls_vertically_and_shift_wheel_sideways(rig):
    rig.wheel(-120)
    assert rig.v.value() > 0 and rig.h.value() == 0
    down = rig.v.value()
    rig.wheel(-120, Qt.ShiftModifier)
    assert rig.h.value() > 0 and rig.v.value() == down
    assert rig.viewer.zoom_factor == 1.0


def test_ctrl_wheel_zooms_around_the_cursor(rig):
    rig.wheel(-120)
    before = rig.page_point_under_cursor()
    for delta in (120, 240, -120):
        rig.wheel(delta, Qt.ControlModifier)
        assert rig.page_point_under_cursor() == pytest.approx(before, abs=1.5)
    assert rig.viewer.zoom_factor == pytest.approx(1.2 ** 2)


def test_ctrl_wheel_stays_within_zoom_limits(rig):
    rig.wheel(120 * 50, Qt.ControlModifier)
    assert rig.viewer.zoom_factor == 4.0
    rig.wheel(-120 * 50, Qt.ControlModifier)
    assert rig.viewer.zoom_factor == 0.25


def test_presets_stay_selectable_after_a_custom_zoom(rig):
    rig.wheel(120, Qt.ControlModifier)
    assert rig.viewer.zoom_combo.placeholderText() == "120%"
    rig.viewer.zoom_combo.setCurrentText("100%")
    assert rig.viewer.zoom_factor == 1.0


def test_half_drawn_polygon_keeps_its_place_when_zooming(rig):
    rig.overlay.set_tool(ToolType.POLYGON)
    tool = rig.overlay.tool_manager.get_current_tool()
    tool.start(QPoint(300, 300))
    tool.add_vertex(QPoint(600, 300))
    rig.wheel(120, Qt.ControlModifier)
    assert [(p.x(), p.y()) for p in tool.vertices] == [(360, 360), (720, 360)]


def test_middle_button_drag_pans(rig):
    def send(kind, pos, button, buttons):
        QApplication.sendEvent(rig.overlay, QMouseEvent(
            kind, QPointF(pos), QPointF(pos), button, buttons, Qt.NoModifier))

    send(QEvent.MouseButtonPress, QPoint(300, 300), Qt.MiddleButton, Qt.MiddleButton)
    send(QEvent.MouseMove, QPoint(250, 270), Qt.NoButton, Qt.MiddleButton)
    send(QEvent.MouseButtonRelease, QPoint(250, 270), Qt.MiddleButton, Qt.NoButton)
    assert (rig.h.value(), rig.v.value()) == (50, 30)
    send(QEvent.MouseMove, QPoint(200, 200), Qt.NoButton, Qt.NoButton)
    assert (rig.h.value(), rig.v.value()) == (50, 30)
