"""One duct route over several pages: floors, risers and the path built from them."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from drawing import ToolType
from models import Drawing, DrawingElement, Project, RouteLink, get_session
from models import database as db
from models.drawing_location import DrawingLocation
from models.hvac import HVACComponent, HVACPath, HVACSegment
from ui.dialogs.hvac_path_dialog import HVACPathDialog
from ui.dialogs.riser_dialog import RiserDialog
from utils import floors

ROOF, LEVEL_2, BASEMENT = 1, 2, 3


@pytest.fixture
def project(tmp_path, monkeypatch):
    QApplication.instance() or QApplication([])
    for name in ("warning", "critical", "question"):
        monkeypatch.setattr(QMessageBox, name, lambda *a, **k: pytest.fail(f"dialog: {a[1:]}"))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)

    import fitz
    pdf = str(tmp_path / "m.pdf")
    doc = fitz.open()
    for _ in range(3):
        doc.new_page(width=1224, height=792)
    doc.save(pdf)
    doc.close()

    saved = db.engine, db.SessionLocal
    db.engine = db.SessionLocal = None
    db.initialize_database(str(tmp_path / "t.db"))
    session = get_session()
    row = Project(name="P")
    session.add(row)
    session.flush()
    drawings = [Drawing(project_id=row.id, name=name, file_path=pdf,
                        scale_ratio=9.0, scale_string="1/8\"=1'0\"") for name in ("M-1", "M-2")]
    session.add_all(drawings)
    session.commit()
    ids = row.id, drawings[0].id, drawings[1].id
    session.close()
    yield ids
    db.close_database()
    db.engine, db.SessionLocal = saved


@pytest.fixture
def open_window(project):
    from ui.drawing_interface import DrawingInterface
    windows = []

    def open_(drawing_id=project[1]):
        win = DrawingInterface(drawing_id, project[0])
        win.show()
        QTest.qWait(20)
        windows.append(win)
        return win
    yield open_
    for win in windows:
        win.close()
        win.deleteLater()
    QApplication.processEvents()


@pytest.fixture
def window(open_window):
    return open_window()


def _click(win, x, y):
    QTest.mouseClick(win.drawing_overlay, Qt.LeftButton, Qt.NoModifier, QPoint(x, y))
    QTest.qWait(1)  # picked points are handled after the click itself


def _place(win, comp_type, x, y):
    win.component_combo.setCurrentIndex(win.component_combo.findData(comp_type))
    win.set_drawing_tool(ToolType.COMPONENT)
    _click(win, x, y)


def _duct(win, start, end):
    win.set_drawing_tool(ToolType.SEGMENT)
    overlay = win.drawing_overlay
    QTest.mousePress(overlay, Qt.LeftButton, Qt.NoModifier, QPoint(*start))
    QTest.mouseMove(overlay, QPoint(*end))
    QTest.mouseRelease(overlay, Qt.LeftButton, Qt.NoModifier, QPoint(*end))


def _set_floors(project, **elevations):
    session = get_session()
    for name, height in elevations.items():
        floors.set_page_floor(session, project[1], globals()[name], name, height)
    session.commit()
    session.close()


def _answer_riser(monkeypatch, page, length=None, waiting=False):
    """Fill in the riser dialog as a user would."""
    def exec_(dialog):
        for i in range(dialog.target.count()):
            data = dialog.target.itemData(i)
            if (hasattr(data, "length_ft") if waiting else data == page):
                dialog.target.setCurrentIndex(i)
                break
        else:
            pytest.fail("choice not offered")
        if length is not None:
            dialog.length.setValue(length)
        dialog.accept()
        return dialog.result()
    monkeypatch.setattr(RiserDialog, "exec", exec_)


def _draw_roof_to_basement(win, project, monkeypatch, length=None):
    """AHU on the roof, down a riser at the same spot, to a diffuser in the basement."""
    _place(win, "ahu", 200, 200)
    _answer_riser(monkeypatch, (project[1], BASEMENT), length)
    win.start_riser()
    _click(win, 500, 200)                       # leaves the roof...
    assert win.current_page_number == BASEMENT  # ...and we are taken downstairs
    _click(win, 500, 200)
    _place(win, "diffuser", 500, 500)
    _duct(win, (500, 200), (500, 500))
    win.pdf_viewer.go_to_page(ROOF)
    _duct(win, (200, 200), (500, 200))


def _save_path(win, monkeypatch, start_type, name="Riser path"):
    start = next(c for c in win.drawing_overlay.components if c["component_type"] == start_type)
    monkeypatch.setattr(HVACPathDialog, "show", lambda self: None)
    win.create_path_from_component(start)
    dialog = next(iter(win._open_hvac_dialogs))
    dialog.name_edit.setText(name)
    dialog.save_path()
    session = get_session()
    path = session.query(HVACPath).filter_by(name=name).one()
    win.hvac_path_calculator.calculate_path_noise(path.id)
    session.refresh(path)
    return session, path


def _summary(path):
    segments = sorted(path.segments, key=lambda s: s.segment_order)
    return [(s.from_component.component_type, s.to_component.component_type, round(s.length, 1))
            for s in segments]


def _drawn(win, kind="components"):
    return [e for e in getattr(win.drawing_overlay, kind)
            if e["page_number"] == win.current_page_number]


# --- floors ---------------------------------------------------------------

def test_floor_reaches_everything_already_on_the_page(project):
    session = get_session()
    session.add(HVACComponent(project_id=project[0], drawing_id=project[1], page_number=ROOF,
                              name="AHU", component_type="ahu", x_position=1, y_position=1))
    floors.set_page_floor(session, project[1], ROOF, "Roof", 88)
    session.commit()
    assert session.query(HVACComponent).one().floor_label == "Roof"
    rows = {(r["drawing_name"], r["page_number"]): r for r in floors.project_pages(session, project[0])}
    assert len(rows) == 6  # both drawings, all pages, also those never opened
    assert rows["M-1", ROOF]["floor_label"] == "Roof"
    assert rows["M-1", ROOF]["elevation_ft"] == 88
    session.close()


def test_floors_dialog_saves_and_jumps(window, project):
    from ui.dialogs.floors_dialog import ELEVATION, FLOOR, FloorsDialog
    dialog = FloorsDialog(window, project[0], (project[1], ROOF))
    dialog.table.item(BASEMENT - 1, FLOOR).setText("Basement")
    dialog.table.item(BASEMENT - 1, ELEVATION).setText("-12.5")
    dialog.table.setCurrentCell(BASEMENT - 1, FLOOR)
    dialog._save_and_go()
    assert dialog.go_to == (project[1], BASEMENT)
    window.navigate_to_location(*dialog.go_to)
    assert window.floor_label_display.text() == "Basement \u00b7 -12.5 ft"


# --- ducts drawn before there is a path -----------------------------------

def test_ducts_survive_a_page_change_before_joining_a_path(window):
    _place(window, "ahu", 200, 200)
    _place(window, "vav", 500, 200)
    _duct(window, (200, 200), (500, 200))
    window.drawing_overlay.segments.append(  # attached to nothing
        {"type": "segment", "start_x": 300, "start_y": 600, "end_x": 400, "end_y": 600,
         "page_number": ROOF})
    length = window.drawing_overlay.segments[0]["length_real"]
    for _ in range(2):
        window.pdf_viewer.go_to_page(LEVEL_2)
        assert not _drawn(window, "segments")
        window.pdf_viewer.go_to_page(ROOF)
    (duct,) = _drawn(window, "segments")
    assert duct["length_real"] == length
    assert (duct["from_component"]["component_type"], duct["to_component"]["component_type"]) == ("ahu", "vav")


# --- risers ---------------------------------------------------------------

@pytest.mark.parametrize("start_page, start_type", [(ROOF, "ahu"), (BASEMENT, "diffuser")])
def test_route_through_a_riser_becomes_one_path(window, project, monkeypatch, start_page, start_type):
    _set_floors(project, ROOF=88, BASEMENT=0)
    _draw_roof_to_basement(window, project, monkeypatch)
    window.pdf_viewer.go_to_page(start_page)
    lengths = {}
    for page in (ROOF, BASEMENT):
        window.pdf_viewer.go_to_page(page)
        lengths[page] = round(_drawn(window, "segments")[0]["length_real"], 1)
    window.pdf_viewer.go_to_page(start_page)

    session, path = _save_path(window, monkeypatch, start_type)
    assert _summary(path) == [("ahu", "riser", lengths[ROOF]), ("riser", "riser", 88.0),
                              ("riser", "diffuser", lengths[BASEMENT])]
    assert path.primary_source.component_type == "ahu"  # wherever we started from
    assert path.calculated_noise is not None
    segments = sorted(path.segments, key=lambda s: s.segment_order)
    assert len({s.flow_rate for s in segments}) == 1  # the riser passes the flow on
    assert [s.from_component.floor_label for s in segments] == ["ROOF", "ROOF", "BASEMENT"]
    pages = {(l.drawing_id, l.page_number) for l in session.query(DrawingLocation)
             .filter_by(element_id=path.id)}
    assert pages == {(project[1], ROOF), (project[1], BASEMENT)}
    session.close()


def test_saved_route_shows_each_page_its_own_part(window, project, monkeypatch, open_window):
    _set_floors(project, ROOF=88, BASEMENT=0)
    _draw_roof_to_basement(window, project, monkeypatch)
    session, _path = _save_path(window, monkeypatch, "ahu")
    session.close()
    expected = {ROOF: ["ahu", "riser"], LEVEL_2: [], BASEMENT: ["diffuser", "riser"]}

    def check(win):
        for page in (BASEMENT, LEVEL_2, ROOF, BASEMENT):
            win.pdf_viewer.go_to_page(page)
            assert sorted(c["component_type"] for c in _drawn(win)) == expected[page]
            assert len(_drawn(win, "segments")) == (1 if expected[page] else 0)
        session = get_session()
        rows = session.query(DrawingElement)
        assert rows.filter_by(element_type="component").count() == 4
        assert rows.filter_by(element_type="segment").count() == 2
        session.close()
    check(window)
    window.close()
    check(open_window())


def test_riser_marker_says_where_it_goes(window, project, monkeypatch):
    _set_floors(project, ROOF=88, BASEMENT=0)
    _draw_roof_to_basement(window, project, monkeypatch)
    names = [c["name"] for c in _drawn(window) if c["component_type"] == "riser"]
    assert names == ["R1 \u2192 BASEMENT, 88 ft"]
    window.pdf_viewer.zoom_in()
    assert [c["name"] for c in _drawn(window) if c["component_type"] == "riser"] == names


def test_changing_an_elevation_updates_saved_paths(window, project, monkeypatch):
    _set_floors(project, ROOF=88, BASEMENT=0)
    _draw_roof_to_basement(window, project, monkeypatch)
    session, path = _save_path(window, monkeypatch, "ahu")
    before, path_id = path.calculated_noise, path.id
    session.close()

    session = get_session()
    changed = floors.set_page_floor(session, project[1], BASEMENT, "BASEMENT", 78)
    session.commit()
    session.close()
    assert changed == {path_id}
    window._recalculate_paths(changed)
    session = get_session()
    path = session.get(HVACPath, path_id)
    assert [s[2] for s in _summary(path)][1] == 10.0
    assert path.calculated_noise > before  # 78 ft less duct, less attenuation

    # A typed-in length is left alone from then on
    link = session.query(RouteLink).one()
    floors.set_link_length(session, link, 95.0, from_floors=False)
    assert floors.set_page_floor(session, project[1], BASEMENT, "BASEMENT", 0) == set()
    assert link.length_ft == 95.0
    session.close()


def test_riser_left_half_placed_can_be_finished_later(window, project, monkeypatch):
    _place(window, "ahu", 200, 200)
    _answer_riser(monkeypatch, (project[1], BASEMENT), length=88)
    window.start_riser()
    _click(window, 500, 200)
    QTest.keyClick(window.drawing_overlay, Qt.Key_Escape)
    window.pdf_viewer.go_to_page(ROOF)
    assert "not placed there yet" in next(
        c["name"] for c in _drawn(window) if c["component_type"] == "riser")

    window.pdf_viewer.go_to_page(BASEMENT)
    _answer_riser(monkeypatch, None, waiting=True)
    window.start_riser()
    _click(window, 640, 300)
    session = get_session()
    assert session.query(RouteLink).count() == 1
    session.close()
    window.pdf_viewer.go_to_page(ROOF)
    assert next(c["name"] for c in _drawn(window)
                if c["component_type"] == "riser") == "R1 \u2192 Page 3, 88 ft"


def test_riser_to_a_page_of_another_drawing(open_window, project, monkeypatch):
    roof = open_window()
    basement = open_window(project[2])
    _place(roof, "ahu", 200, 200)
    _answer_riser(monkeypatch, (project[2], 1), length=88)
    roof.start_riser()
    _click(roof, 500, 200)
    _duct(roof, (200, 200), (500, 200))
    _click(basement, 500, 200)  # the other window is waiting for this
    _place(basement, "diffuser", 500, 500)
    _duct(basement, (500, 200), (500, 500))

    session, path = _save_path(roof, monkeypatch, "ahu")
    assert [s[:2] for s in _summary(path)] == [
        ("ahu", "riser"), ("riser", "riser"), ("riser", "diffuser")]
    assert {(e.drawing_id, e.page_number) for e in session.query(DrawingElement)
            .filter_by(hvac_path_id=path.id)} == {(project[1], 1), (project[2], 1)}
    session.close()


def test_second_path_can_share_the_roof_run(window, project, monkeypatch):
    """Another terminal off the same riser makes a second path; the first keeps its elements."""
    _set_floors(project, ROOF=88, BASEMENT=0)
    _draw_roof_to_basement(window, project, monkeypatch)
    session, first = _save_path(window, monkeypatch, "ahu", "First")
    first_id, summary = first.id, _summary(first)
    session.close()
    window._open_hvac_dialogs.clear()
    session, second = _save_path(window, monkeypatch, "ahu", "Second")
    assert _summary(second) == summary
    assert _summary(session.get(HVACPath, first_id)) == summary
    session.close()
    window.pdf_viewer.go_to_page(BASEMENT)
    assert sorted(c["component_type"] for c in _drawn(window)) == ["diffuser", "riser"]


def test_positions_are_stored_at_full_size_when_zoomed(window, project, monkeypatch):
    window.pdf_viewer.set_zoom(2.0)
    _place(window, "ahu", 400, 400)
    _place(window, "vav", 800, 400)
    _duct(window, (400, 400), (800, 400))
    session, path = _save_path(window, monkeypatch, "ahu")
    assert floors.project_pages(session, project[0])[ROOF - 1]["components"] == 2
    assert session.query(DrawingElement).filter_by(hvac_path_id=None).count() == 0
    assert sorted(c.x_position for c in session.query(HVACComponent)) == [200, 400]
    session.close()


# --- adjacency --------------------------------------------------------------

def test_roof_ducts_are_not_compared_with_basement_rooms(project):
    from calculations.adjacency_engine import AdjacencyEngine
    from models.space import RoomBoundary, Space
    session = get_session()
    ids = {}
    for name, page, x in (("ahu", ROOF, 100), ("up", ROOF, 300), ("down", BASEMENT, 900), ("diff", BASEMENT, 1000)):
        comp = HVACComponent(project_id=project[0], drawing_id=project[1], page_number=page, name=name,
                             component_type="riser" if name in ("up", "down") else "ahu",
                             x_position=x, y_position=100)
        session.add(comp)
        session.flush()
        ids[name] = comp.id
    path = HVACPath(project_id=project[0], name="Long", path_type="supply", calculated_nc=40)
    session.add(path)
    session.flush()
    for n, (a, b) in enumerate((("ahu", "up"), ("up", "down"), ("down", "diff")), 1):
        session.add(HVACSegment(hvac_path_id=path.id, from_component_id=ids[a],
                                to_component_id=ids[b], length=10, segment_order=n))
    # A basement room straight below the roof run, nowhere near the basement duct
    space = Space(project_id=project[0], drawing_id=project[1], name="Studio")
    session.add(space)
    session.flush()
    session.add(RoomBoundary(space_id=space.id, drawing_id=project[1], page_number=BASEMENT,
                             x_position=150, y_position=80, width=100, height=60))
    session.commit()
    session.close()
    results = AdjacencyEngine(project[0]).run_for_page(project[1], BASEMENT)
    assert not results.warnings
    assert not results.hvac_proximities
