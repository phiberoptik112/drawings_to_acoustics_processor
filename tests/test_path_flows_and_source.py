"""
Tests for docs/reviews/CALCULATION_AUDIT.md Part 2, P2 (segment flows) and P3 (library source unit).

P2: a segment's saved flow rate is used as entered. Only a segment with no saved flow inherits
    the flow upstream of it. Velocity follows the final flow; flow rising along the path is reported.
P3: the MechanicalUnit picked as a path's source lives in hvac_paths.primary_source_unit_id, not in
    primary_source_id (a foreign key to hvac_components). Old rows are repaired on startup.
"""
import json
import os
import sys
import tempfile
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from calculations.hvac_path_calculator import HVACPathCalculator  # noqa: E402


# --------------------------------------------------------------------------------------
# P2: flow propagation (no database needed)
# --------------------------------------------------------------------------------------

def _seg(flow, w=12.0, h=8.0, order=1):
    return SimpleNamespace(
        id=order, segment_order=order, length=10.0, duct_width=w, duct_height=h, diameter=0.0,
        duct_shape='rectangular', duct_type='sheet_metal', insulation=None, lining_thickness=0.0,
        flow_rate=flow, fittings=[], from_component=None, to_component=None,
    )


@pytest.fixture
def calc():
    return HVACPathCalculator(project_id=1)


class TestFlowPropagation:
    def test_entered_branch_flow_is_kept(self, calc):
        """2000 cfm main to a 400 cfm branch: the old code replaced 400 with 1600 (2000 x 0.8)."""
        segs = [_seg(2000, 24, 12, 1), _seg(400, 10, 8, 2), _seg(400, 10, 8, 3)]
        data = calc._build_segments_with_flow_propagation(segs, 2000, 'test', 1)
        assert [d['flow_rate'] for d in data] == [2000, 400, 400]
        assert [d['flow_rate_source'] for d in data] == ['saved', 'saved', 'saved']
        assert calc.last_flow_warnings == []

    def test_first_segment_keeps_its_own_flow(self, calc):
        data = calc._build_segments_with_flow_propagation([_seg(1500)], 2000, 'test', 1)
        assert data[0]['flow_rate'] == 1500

    def test_missing_flows_inherit_from_upstream(self, calc):
        segs = [_seg(None, order=1), _seg(400, order=2), _seg(0, order=3)]
        data = calc._build_segments_with_flow_propagation(segs, 2000, 'test', 1)
        assert [d['flow_rate'] for d in data] == [2000, 400, 400]
        assert [d['flow_rate_source'] for d in data] == ['source', 'saved', 'inherited']

    def test_velocity_matches_final_flow(self, calc):
        segs = [_seg(2000, 24, 12, 1), _seg(None, 10, 8, 2)]
        data = calc._build_segments_with_flow_propagation(segs, 2000, 'test', 1)
        assert data[0]['flow_velocity'] == pytest.approx(2000 / (24 * 12 / 144))   # 1000 fpm
        assert data[1]['flow_velocity'] == pytest.approx(2000 / (10 * 8 / 144))    # inherited 2000 cfm
        assert data[1]['flow_velocity_ft_s'] == pytest.approx(data[1]['flow_velocity'] / 60)

    def test_circular_velocity(self, calc):
        seg = _seg(500)
        seg.duct_shape, seg.diameter = 'circular', 10.0
        data = calc._build_segments_with_flow_propagation([seg], 500, 'test', 1)
        area = 3.141592653589793 * (10 / 24) ** 2
        assert data[0]['flow_velocity'] == pytest.approx(500 / area)

    def test_rising_flow_is_reported_not_changed(self, calc):
        segs = [_seg(400, order=1), _seg(900, order=2)]
        data = calc._build_segments_with_flow_propagation(segs, 400, 'test', 1)
        assert [d['flow_rate'] for d in data] == [400, 900]
        assert len(calc.last_flow_warnings) == 1
        assert 'Segment 2 flow (900 CFM) is higher than segment 1 (400 CFM)' in calc.last_flow_warnings[0]


# --------------------------------------------------------------------------------------
# Database fixtures
# --------------------------------------------------------------------------------------

UNIT_BANDS = [81.0, 79.0, 75.0, 70.0, 66.0, 62.0, 58.0, 54.0]


@pytest.fixture
def db():
    from models import database
    tmpdir = tempfile.mkdtemp()
    database.initialize_database(os.path.join(tmpdir, 'test.db'))
    yield database
    database.close_database()


def _project(session):
    from models.project import Project
    from models.drawing import Drawing
    project = Project(name="Path source test")
    session.add(project)
    session.flush()
    drawing = Drawing(project_id=project.id, name="M-101", file_path="m101.pdf")
    session.add(drawing)
    session.flush()
    return project, drawing


def _component(session, project, drawing, name, ctype, cfm=None):
    from models.hvac import HVACComponent
    c = HVACComponent(project_id=project.id, drawing_id=drawing.id, name=name, component_type=ctype,
                      x_position=0, y_position=0, noise_level=50.0, cfm=cfm)
    session.add(c)
    session.flush()
    return c


def _unit(session, project, name, unit_type='RTU', bands=None):
    from models.mechanical import MechanicalUnit
    u = MechanicalUnit(project_id=project.id, name=name, unit_type=unit_type,
                       outlet_levels_json=json.dumps(bands) if bands else None)
    session.add(u)
    session.flush()
    return u


def _path(session, project, components, flows, **path_kwargs):
    """Path through `components` in order, one segment between each pair."""
    from models.hvac import HVACPath, HVACSegment
    path = HVACPath(project_id=project.id, name="Supply", **path_kwargs)
    session.add(path)
    session.flush()
    for i, (a, b) in enumerate(zip(components, components[1:])):
        session.add(HVACSegment(hvac_path_id=path.id, from_component_id=a.id, to_component_id=b.id,
                                length=10.0, segment_order=i + 1, duct_width=12.0, duct_height=8.0,
                                duct_shape='rectangular', duct_type='sheet_metal', flow_rate=flows[i]))
    session.flush()
    return path


# --------------------------------------------------------------------------------------
# P2 end to end: saved flows reach the path data
# --------------------------------------------------------------------------------------

def test_saved_branch_flow_reaches_path_data(db):
    session = db.get_session()
    project, drawing = _project(session)
    ahu = _component(session, project, drawing, "AHU-1", 'ahu', cfm=2000)
    tee = _component(session, project, drawing, "BT-1", 'branch_takeoff_90')
    diff = _component(session, project, drawing, "D-1", 'diffuser', cfm=400)
    path = _path(session, project, [ahu, tee, diff], [2000, 400], primary_source_id=ahu.id)
    session.commit()
    path_id, project_id = path.id, project.id
    session.close()

    from models.hvac import HVACPath
    session = db.get_session()
    hvac_path = session.query(HVACPath).get(path_id)
    calc = HVACPathCalculator(project_id)
    data = calc._build_path_data_within_session(hvac_path, session)
    session.close()
    assert [s['flow_rate'] for s in data['segments']] == [2000, 400]
    assert data['flow_warnings'] == []


# --------------------------------------------------------------------------------------
# P3: the picked library unit drives the source spectrum
# --------------------------------------------------------------------------------------

def _source_bands_for(db, *, pick_unit):
    from models.hvac import HVACPath
    session = db.get_session()
    project, drawing = _project(session)
    ahu = _component(session, project, drawing, "AHU-1", 'ahu', cfm=1000)
    diff = _component(session, project, drawing, "D-1", 'diffuser', cfm=1000)
    unit = _unit(session, project, "RTU-9", 'RTU', UNIT_BANDS)   # name and type don't match the component
    path = _path(session, project, [ahu, diff], [1000], primary_source_id=ahu.id,
                 primary_source_unit_id=unit.id if pick_unit else None)
    session.commit()
    path_id, project_id = path.id, project.id
    session.close()

    session = db.get_session()
    data = HVACPathCalculator(project_id)._build_path_data_within_session(
        session.query(HVACPath).get(path_id), session)
    session.close()
    return data['source_component'].get('octave_band_levels')


def test_picked_unit_supplies_the_source_spectrum(db):
    assert _source_bands_for(db, pick_unit=True) == UNIT_BANDS


def test_without_a_pick_the_unit_is_not_used(db):
    assert _source_bands_for(db, pick_unit=False) != UNIT_BANDS


def test_validation_accepts_component_source(db):
    """A path whose primary_source_id is a component no longer fails 'mechanical unit not found'."""
    from calculations.hvac_validation import HVACValidationFramework
    from models.hvac import HVACPath
    session = db.get_session()
    project, drawing = _project(session)
    ahu = _component(session, project, drawing, "AHU-1", 'ahu', cfm=1000)
    diff = _component(session, project, drawing, "D-1", 'diffuser', cfm=1000)
    path = _path(session, project, [ahu, diff], [1000], primary_source_id=ahu.id)
    session.commit()
    result = HVACValidationFramework(project.id).validate_path(session.query(HVACPath).get(path.id))
    session.close()
    assert not any('Mechanical unit' in e for e in result.errors)


# --------------------------------------------------------------------------------------
# P3: repairing rows written by older versions
# --------------------------------------------------------------------------------------

def test_repair_moves_unit_ids_out_of_component_column(db):
    from models.hvac import HVACPath
    from models.migrate_hvac_schema import repair_primary_source_unit_ids

    session = db.get_session()
    project, drawing = _project(session)
    # Components 1-3 belong to some other path; this path uses AHU-1 -> D-1.
    others = [_component(session, project, drawing, f"X-{i}", 'diffuser') for i in range(3)]
    ahu = _component(session, project, drawing, "AHU-1", 'ahu', cfm=1000)
    diff = _component(session, project, drawing, "D-1", 'diffuser', cfm=1000)
    units = [_unit(session, project, f"RTU-{i}") for i in range(3)]
    picked = units[-1]
    assert picked.id in {c.id for c in others}          # the old bug: the id also names a stray component
    legacy = _path(session, project, [ahu, diff], [1000], primary_source_id=picked.id)
    healthy = _path(session, project, [ahu, diff], [1000], primary_source_id=ahu.id)
    session.commit()

    assert repair_primary_source_unit_ids(session) == 1
    session.commit()
    session.expire_all()
    legacy = session.query(HVACPath).get(legacy.id)
    healthy = session.query(HVACPath).get(healthy.id)
    assert legacy.primary_source_unit_id == picked.id
    assert legacy.primary_source_id == ahu.id            # reset to the path's own first component
    assert healthy.primary_source_unit_id is None
    assert healthy.primary_source_id == ahu.id

    assert repair_primary_source_unit_ids(session) == 0  # idempotent
    session.close()


def test_repair_leaves_ids_that_belong_to_the_path(db):
    """An id that is one of the path's own components is a component, even if a unit shares the number."""
    from models.hvac import HVACPath
    from models.migrate_hvac_schema import repair_primary_source_unit_ids

    session = db.get_session()
    project, drawing = _project(session)
    ahu = _component(session, project, drawing, "AHU-1", 'ahu')
    diff = _component(session, project, drawing, "D-1", 'diffuser')
    for i in range(max(ahu.id, diff.id)):
        _unit(session, project, f"RTU-{i}")
    path = _path(session, project, [ahu, diff], [1000], primary_source_id=ahu.id)
    session.commit()
    assert repair_primary_source_unit_ids(session) == 0
    assert session.query(HVACPath).get(path.id).primary_source_id == ahu.id
    session.close()
