"""Component placement and duct drawing are told apart, and the active tool is always shown."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from models import Drawing, Project, get_session
from models import database as db
from drawing import ToolType


@pytest.fixture
def window(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    # Any unexpected modal would hang the test; fail on it instead
    for name in ("warning", "critical", "question", "information"):
        monkeypatch.setattr(QMessageBox, name, lambda *a, **k: pytest.fail(f"dialog: {a[1:]}"))

    import fitz
    pdf = str(tmp_path / "m.pdf")
    doc = fitz.open()
    doc.new_page(width=1224, height=792)
    doc.save(pdf)
    doc.close()

    saved = db.engine, db.SessionLocal
    db.engine = db.SessionLocal = None
    db.initialize_database(str(tmp_path / "t.db"))
    session = get_session()
    project = Project(name="P")
    session.add(project)
    session.flush()
    drawing = Drawing(project_id=project.id, name="M-1", file_path=pdf,
                      scale_ratio=9.0, scale_string="1/8\"=1'0\"")
    session.add(drawing)
    session.commit()
    ids = drawing.id, project.id
    session.close()

    from ui.drawing_interface import DrawingInterface
    win = DrawingInterface(*ids)
    win.show()
    QTest.qWait(20)
    yield win
    win.close()
    db.close_database()
    db.engine, db.SessionLocal = saved


def _click(win, x, y):
    QTest.mouseClick(win.drawing_overlay, Qt.LeftButton, Qt.NoModifier, QPoint(x, y))


def _drag(win, start, end):
    overlay = win.drawing_overlay
    QTest.mousePress(overlay, Qt.LeftButton, Qt.NoModifier, QPoint(*start))
    QTest.mouseMove(overlay, QPoint(*end))
    QTest.mouseRelease(overlay, Qt.LeftButton, Qt.NoModifier, QPoint(*end))


def test_dragging_between_components_with_component_tool_places_nothing(window):
    window.set_drawing_tool(ToolType.COMPONENT)
    _click(window, 200, 200)
    _click(window, 400, 200)
    assert len(window.drawing_overlay.components) == 2

    _drag(window, (200, 200), (400, 260))
    assert len(window.drawing_overlay.components) == 2
    assert "looks like a duct" in window.tool_badge.text()

    window.set_drawing_tool(ToolType.SEGMENT)
    _drag(window, (200, 200), (400, 200))
    assert len(window.drawing_overlay.segments) == 1


def test_small_drag_or_drag_from_empty_space_still_places(window):
    window.set_drawing_tool(ToolType.COMPONENT)
    _drag(window, (200, 200), (260, 200))
    assert [c['x'] for c in window.drawing_overlay.components] == [260]


def test_clicking_with_duct_tool_explains_itself_without_a_dialog(window):
    window.set_drawing_tool(ToolType.SEGMENT)
    _click(window, 300, 300)
    assert not window.drawing_overlay.segments
    assert "press C for the Component tool" in window.tool_badge.text()


def test_component_menu_arms_the_tool_and_names_it(window):
    vav = next(a for a in window.component_type_group.actions() if a.data() == "vav")
    vav.trigger()
    assert window._current_tool_type == ToolType.COMPONENT
    assert window.tool_actions[ToolType.COMPONENT].isChecked()
    assert window.tool_actions[ToolType.COMPONENT].text() == "Component: VAV Box"
    assert "VAV BOX" in window.tool_badge.text()
    _click(window, 200, 200)
    assert window.drawing_overlay.components[0]["component_type"] == "vav"


def test_noise_source_click_reaches_its_handler_once(window, monkeypatch):
    clicks = []
    monkeypatch.setattr(window, "_handle_noise_source_click", lambda x, y: clicks.append((x, y)))
    window._noise_source_action.trigger()
    assert "NOISE SOURCE" in window.tool_badge.text()
    _click(window, 300, 250)
    QTest.qWait(10)
    assert clicks == [(300, 250)]
    assert window.tool_actions[ToolType.SELECT].isChecked()


def test_picking_another_tool_leaves_noise_source_mode(window, monkeypatch):
    monkeypatch.setattr(window, "_handle_noise_source_click", lambda x, y: pytest.fail("placed"))
    window._noise_source_action.trigger()
    window.set_drawing_tool(ToolType.COMPONENT)
    _click(window, 300, 250)
    QTest.qWait(10)
    assert len(window.drawing_overlay.components) == 1


def test_escape_leaves_noise_source_mode(window):
    window._noise_source_action.trigger()
    QTest.keyClick(window.drawing_overlay, Qt.Key_Escape)
    assert not window._noise_source_marker_mode
    assert window.tool_actions[ToolType.SELECT].isChecked()
