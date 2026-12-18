"""
Tests for the space mechanical noise total (SpaceNoiseService).

1. Sources left out of the total (no room Lp) are counted and shown with the NC.
2. There is one space total: duct paths, in-space sources and radiated equipment,
   used by both the dashboard status and the HVAC receiver dialog.
3. Radiated noise reports the values it assumes (distance, roof STC, ...).
"""

import math
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from calculations.receiver_correction import ReceiverRoomParams, apply_receiver_correction
from calculations.hvac_noise_engine import HVACNoiseEngine
from calculations.radiated_noise_calculator import RadiatedNoiseCalculator
from calculations.space_noise_service import SpaceNoiseService, SourceContribution

BANDS = [63, 125, 250, 500, 1000, 2000, 4000, 8000]
RADIATED_LP = [40.0, 38.0, 35.0, 31.0, 28.0, 24.0, 20.0, 16.0]
VOLUME = 4000.0


def energy_sum(*spectra):
    return [10 * math.log10(sum(10 ** (s[i] / 10) for s in spectra)) for i in range(8)]


def estimated_lw(dba):
    return [float(x) for x in HVACNoiseEngine().estimate_octave_bands_from_dba(dba, 'typical_hvac').to_list()]


# ---------------------------------------------------------------------------
# A real project: two duct paths (one without a receiver distance), one
# in-space source and one stored radiated contribution
# ---------------------------------------------------------------------------

@pytest.fixture
def temp_project_db():
    from models import database
    tmpdir = tempfile.mkdtemp()
    database.initialize_database(os.path.join(tmpdir, 'test.db'))
    yield database
    database.close_database()


def _make_space(session):
    from models.project import Project
    from models.drawing import Drawing
    from models.space import Space, SpaceNoiseSource
    from models.hvac import HVACComponent, HVACSegment, HVACPath
    from models.radiated_noise import RadiatedNoisePath

    project = Project(name="Space total test")
    session.add(project)
    session.flush()
    drawing = Drawing(project_id=project.id, name="M-101", file_path="m101.pdf")
    session.add(drawing)
    session.flush()
    space = Space(project_id=project.id, name="Conference", floor_area=400.0,
                  ceiling_height=10.0, volume=VOLUME)
    session.add(space)
    session.flush()

    ahu = HVACComponent(project_id=project.id, drawing_id=drawing.id, name="AHU-1",
                        component_type='ahu', x_position=0, y_position=0, noise_level=55.0, cfm=1000)
    d1 = HVACComponent(project_id=project.id, drawing_id=drawing.id, name="D-1",
                       component_type='diffuser', x_position=100, y_position=0, noise_level=30.0, cfm=500)
    d2 = HVACComponent(project_id=project.id, drawing_id=drawing.id, name="D-2",
                       component_type='diffuser', x_position=100, y_position=50, noise_level=30.0, cfm=500)
    session.add_all([ahu, d1, d2])
    session.flush()

    paths = []
    for name, diff, distance in (("Supply 1", d1, 10.0), ("Supply 2", d2, None)):
        path = HVACPath(project_id=project.id, name=name, target_space_id=space.id,
                        primary_source_id=ahu.id, receiver_distance_ft=distance, receiver_method='single')
        session.add(path)
        session.flush()
        session.add(HVACSegment(hvac_path_id=path.id, from_component_id=ahu.id, to_component_id=diff.id,
                                length=20.0, segment_order=1, duct_width=12.0, duct_height=8.0,
                                duct_shape='rectangular', duct_type='sheet_metal'))
        paths.append(path)

    session.add(SpaceNoiseSource(space_id=space.id, name="Unit Heater-1", base_noise_dba=45.0,
                                 distance_to_receiver_ft=8.0, outlet_configuration='single'))

    rp = RadiatedNoisePath(hvac_component_id=ahu.id, receiver_space_id=space.id,
                           resolved_placement='above_ceiling', distance_ft=5.0,
                           calculation_notes="Distance to receiver not set; 5 ft assumed")
    rp.set_receiver_lp_spectrum(RADIATED_LP)
    session.add(rp)
    session.commit()
    return project.id, space.id, [p.id for p in paths]


def _load_space(session, space_id):
    from models.space import Space
    return session.query(Space).filter(Space.id == space_id).first()


def test_space_total_sums_all_three_source_kinds(temp_project_db):
    from calculations.hvac_path_calculator import HVACPathCalculator

    session = temp_project_db.get_session()
    project_id, space_id, (path1_id, _) = _make_space(session)
    session.close()

    path1 = HVACPathCalculator(project_id).calculate_path_noise(path1_id)
    assert path1.receiver_correction_applied
    heater_lp = apply_receiver_correction(
        estimated_lw(45.0), ReceiverRoomParams(VOLUME, 8.0, 'single')).lp_spectrum

    session = temp_project_db.get_session()
    space = _load_space(session, space_id)
    result = SpaceNoiseService().calculate_space_noise(space)
    session.close()

    assert result.success
    expected = energy_sum(path1.receiver_lp_spectrum, heater_lp, RADIATED_LP)
    for i, f in enumerate(BANDS):
        assert result.sound_pressure_levels[f] == pytest.approx(expected[i])

    kinds = {(s.kind, s.name): s for s in result.sources}
    assert kinds[('path', 'Supply 1')].included
    assert kinds[('space_source', 'Unit Heater-1')].included
    assert kinds[('radiated', 'AHU-1')].included
    assert result.total_dba is not None


def test_left_out_path_is_counted_and_explained(temp_project_db):
    session = temp_project_db.get_session()
    _, space_id, _ = _make_space(session)
    space = _load_space(session, space_id)
    result = SpaceNoiseService().calculate_space_noise(space)
    session.close()

    assert result.sources_excluded == 1
    assert result.paths_uncorrected == 1
    [left_out] = result.excluded_sources
    assert left_out.name == "Supply 2"
    # Left-out sources come first, with the reason
    assert result.warnings[0].startswith("Supply 2 left out of space total")
    assert "receiver distance" in result.warnings[0]
    # Assumptions stored with radiated records are passed on
    assert any("Radiated: AHU-1" in w and "5 ft assumed" in w for w in result.warnings)


def test_space_status_says_sources_are_missing(temp_project_db):
    session = temp_project_db.get_session()
    _, space_id, _ = _make_space(session)
    space = _load_space(session, space_id)
    status = space.get_mechanical_noise_status()
    session.close()

    assert status['nc_rating'] is not None
    assert status['sources_excluded'] == 1
    assert "1 source(s) left out" in status['message']
    assert "actual NC may be higher" in status['message']


def test_space_status_when_no_source_can_be_corrected(monkeypatch):
    from models.space import Space

    monkeypatch.setattr(Space, 'calculate_mechanical_background_noise', lambda self: {
        'success': False, 'nc_rating': None, 'sources_excluded': 2,
        'warnings': ["Supply 1 left out of space total: receiver room data missing (room volume)"],
    })
    status = Space().get_mechanical_noise_status()
    assert status['status'] == 'uncorrected'
    assert status['message'].startswith("No NC: 2 source(s) left out")
    assert status['warnings']


def test_receiver_dialog_reports_the_shared_total(temp_project_db, monkeypatch):
    """The receiver dialog and the dashboard give the same space NC and spectrum."""
    pytest.importorskip("PySide6")
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from ui.dialogs.hvac_receiver_dialog import HVACReceiverDialog
    from models.hvac import HVACReceiverResult

    def fail(*args, **kwargs):
        raise AssertionError(f"dialog showed a message box: {args[1:]}")
    monkeypatch.setattr(QMessageBox, 'critical', fail)
    monkeypatch.setattr(QMessageBox, 'information', lambda *a, **k: None)

    app = QApplication.instance() or QApplication([])
    session = temp_project_db.get_session()
    _, space_id, _ = _make_space(session)
    session.close()

    dialog = HVACReceiverDialog(None, space_id)
    dialog.calculate_combined_noise()   # saves the distances shown in the table first
    dialog_results = dialog._latest_results
    assert dialog_results is not None

    session = temp_project_db.get_session()
    space = _load_space(session, space_id)
    service_result = SpaceNoiseService().calculate_space_noise(space)
    session.close()

    assert dialog_results['nc_rating'] == service_result.nc_rating
    assert dialog_results['spectrum_8'] == pytest.approx(
        [service_result.sound_pressure_levels[f] for f in BANDS])
    # Radiated equipment is now part of the dialog total
    assert any(r['name'] == 'AHU-1' and r['included'] for r in dialog_results['radiated_parameters'])

    dialog.save_calculation_results()
    session = temp_project_db.get_session()
    saved = session.query(HVACReceiverResult).filter_by(space_id=space_id).first()
    space = _load_space(session, space_id)
    assert space.calculated_nc == service_result.nc_rating
    assert saved.nc_rating == service_result.nc_rating
    session.close()
    dialog.deleteLater()


# ---------------------------------------------------------------------------
# In-space sources (no database)
# ---------------------------------------------------------------------------

class _Src:
    def __init__(self, dba, distance=8.0, cfg='single', num_outlets=None):
        self.id = 3
        self.name = "Inline Fan"
        self.base_noise_dba = dba
        self.distance_to_receiver_ft = distance
        self.outlet_configuration = cfg
        self.num_outlets = num_outlets


class _Room:
    id = 1
    volume = VOLUME
    floor_area = 400.0
    ceiling_height = 10.0


def test_space_source_matches_shared_correction():
    service = SpaceNoiseService.__new__(SpaceNoiseService)
    contrib = service._space_source_lp(_Src(45.0), _Room())
    expected = apply_receiver_correction(estimated_lw(45.0), ReceiverRoomParams(VOLUME, 8.0, 'single'))
    assert contrib.included and contrib.equation == 'eq27'
    assert contrib.spectrum == pytest.approx(expected.lp_spectrum)
    assert any("estimated from 45 dB(A)" in w for w in contrib.warnings)


def test_space_source_without_level_is_left_out():
    service = SpaceNoiseService.__new__(SpaceNoiseService)
    contrib = service._space_source_lp(_Src(None), _Room())
    assert not contrib.included
    assert contrib.warnings == ["overall dB(A) not set"]


def test_space_source_array_uses_override_ceiling_height():
    service = SpaceNoiseService.__new__(SpaceNoiseService)
    contrib = service._space_source_lp(_Src(45.0, cfg='array', num_outlets=4), _Room(),
                                       {'ceiling_height_ft': 9.0})
    expected = apply_receiver_correction(estimated_lw(45.0), ReceiverRoomParams(
        VOLUME, 8.0, 'distributed', ceiling_height_ft=9.0, floor_area_per_diffuser_ft2=100.0))
    assert contrib.equation == 'eq29'
    assert contrib.spectrum == pytest.approx(expected.lp_spectrum)


def test_all_sources_left_out_gives_no_nc(monkeypatch):
    service = SpaceNoiseService.__new__(SpaceNoiseService)
    monkeypatch.setattr(service, '_calculate_space_source_contributions', lambda space, overrides=None: [
        SourceContribution(kind='space_source', source_id=3, name="Inline Fan", included=False,
                           warnings=["overall dB(A) not set"])])
    monkeypatch.setattr(service, '_calculate_radiated_contributions', lambda space: None)

    class Room:
        id = 1
        hvac_paths = []

    result = service.calculate_space_noise(Room())
    assert not result.success and result.nc_rating is None
    assert result.sources_excluded == 1
    assert result.warnings == ["In-space source Inline Fan left out of space total: overall dB(A) not set"]


# ---------------------------------------------------------------------------
# Radiated noise: assumed values are reported
# ---------------------------------------------------------------------------

class _Comp:
    def __init__(self, placement, distance=None, height_above_roof=None):
        self.noise_level = 60.0
        self.distance_to_receiver_ft = distance
        self.height_above_roof_ft = height_above_roof
        self._placement = placement

    def get_resolved_placement(self, space):
        return self._placement


class _Ceiling(_Room):
    ceiling_assembly_type = 'mineral_fiber_lay_in'
    roof_assembly_stc = None


def test_radiated_missing_distance_is_reported():
    result = RadiatedNoiseCalculator().calculate_radiated_noise(_Comp('above_ceiling'), _Ceiling())
    assert result['distance_ft'] == 5.0
    assert "Distance to receiver not set; 5 ft assumed" in result['warnings']
    assert any("estimated from overall level 60" in w for w in result['warnings'])


def test_radiated_given_distance_has_no_distance_warning():
    result = RadiatedNoiseCalculator().calculate_radiated_noise(_Comp('above_ceiling', distance=6.0), _Ceiling())
    assert result['distance_ft'] == 6.0
    assert not any("Distance to receiver" in w for w in result['warnings'])


def test_rooftop_assumptions_are_reported():
    result = RadiatedNoiseCalculator().calculate_radiated_noise(_Comp('rooftop', distance=6.0), _Ceiling())
    assert result['distance_ft'] == 16.0   # assumed 10 ft above roof + 6 ft
    assert "Height above roof not set; 10 ft assumed" in result['warnings']
    assert "Roof assembly STC not set; STC 35 (lightweight roof) assumed" in result['warnings']


def test_plenum_height_source_is_reported():
    calc = RadiatedNoiseCalculator()
    blank = calc.calculate_radiated_noise(_Comp('in_plenum'), _Ceiling())
    assert "Plenum height not set; 3 ft assumed" in blank['warnings']
    given = calc.calculate_radiated_noise(_Comp('in_plenum', distance=4.0), _Ceiling())
    assert "Plenum height taken from the distance to receiver (4 ft)" in given['warnings']
    assert given['plenum_height_ft'] == 4.0
