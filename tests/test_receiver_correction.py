"""
Tests for the receiver room correction fix (docs/fixes/RECEIVER_ROOM_CORRECTION_BUG.md).

NC criteria apply to sound pressure (Lp) in the occupied room. These tests check
that terminal sound power (Lw) is converted to room Lp by one shared function,
with the ASHRAE equation chosen from the room volume, and that every consumer
reports the same corrected NC.
"""

import math
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from calculations.receiver_correction import (
    ReceiverRoomParams, apply_receiver_correction, format_nc, format_noise, saved_noise_dba,
    select_equation, UNCORRECTED_WARNING,
)
from calculations.acoustic_utilities import SpectrumProcessor
from calculations.hvac_noise_engine import HVACNoiseEngine, PathElement

FLAT_50 = [50.0] * 8
QUIET = [52, 50, 46, 42, 38, 34, 30, 26]
LOUD = [66, 63, 58, 53, 48, 43, 38, 33]
BAND_500 = 3


def single(volume, distance):
    return ReceiverRoomParams(volume_ft3=volume, distance_ft=distance, method='single')


# ---------------------------------------------------------------------------
# Equations, worked by hand from ASHRAE 2015 Ch. 48 Tables 35-38
# ---------------------------------------------------------------------------

class TestEquationsByHand:
    def test_eq27_hand_check(self):
        # 500 Hz, V = 4,000 ft3 -> A = -1; r = 10 ft -> B = 10; Lp = 50 - 1 - 10 = 39
        res = apply_receiver_correction(FLAT_50, single(4000, 10))
        assert res.applied and res.equation == 'eq27'
        assert res.lp_spectrum[BAND_500] == pytest.approx(39.0)

    def test_eq28_hand_check(self):
        # 500 Hz, r = 10 ft -> C = 12; Lp = 50 - 12 - 5 = 33
        res = apply_receiver_correction(FLAT_50, single(30000, 10))
        assert res.applied and res.equation == 'eq28'
        assert res.lp_spectrum[BAND_500] == pytest.approx(33.0)

    def test_eq29_hand_check(self):
        # 500 Hz, ceiling 10-12 ft, 100-150 ft2 per diffuser -> D = 7; Lp = 50 - 7 = 43
        res = apply_receiver_correction(FLAT_50, ReceiverRoomParams(
            volume_ft3=None, distance_ft=None, method='distributed',
            ceiling_height_ft=10, floor_area_per_diffuser_ft2=150))
        assert res.applied and res.equation == 'eq29'
        assert res.lp_spectrum[BAND_500] == pytest.approx(43.0)


class TestEquationSelection:
    @pytest.mark.parametrize("volume,equation,warns", [
        (14999, 'eq27', False),
        (15000, 'eq28', False),
        (150000, 'eq28', False),
        (150001, 'eq28', True),
    ])
    def test_selection_by_volume(self, volume, equation, warns):
        res = apply_receiver_correction(FLAT_50, single(volume, 10))
        assert res.applied
        assert res.equation == equation
        assert select_equation(single(volume, 10)) == equation
        assert any('150,000' in w for w in res.warnings) == warns

    def test_eq28_not_eq27_above_15000(self):
        # The old path panel and receiver dialog forced Eq. 27 here (NC 35 instead of NC 30)
        res = apply_receiver_correction(LOUD, single(30000, 20))
        assert res.equation == 'eq28'
        assert res.nc_rating == 30


class TestEightKilohertzBand:
    @pytest.mark.parametrize("params", [
        single(4000, 10), single(30000, 10),
        ReceiverRoomParams(None, None, 'distributed', 10, 150),
    ])
    def test_8k_change_equals_4k_change(self, params):
        res = apply_receiver_correction(LOUD, params)
        delta_4k = res.lp_spectrum[6] - LOUD[6]
        delta_8k = res.lp_spectrum[7] - LOUD[7]
        assert delta_8k == pytest.approx(delta_4k)


class TestMissingInputs:
    @pytest.mark.parametrize("volume", [0, None, -5])
    def test_missing_volume(self, volume):
        res = apply_receiver_correction(FLAT_50, single(volume, 10))
        assert not res.applied
        assert res.nc_rating is None and res.lp_spectrum == []
        assert any(UNCORRECTED_WARNING in w for w in res.warnings)

    def test_missing_distance_has_no_default(self):
        res = apply_receiver_correction(FLAT_50, single(4000, None))
        assert not res.applied
        assert any('receiver distance' in w for w in res.warnings)

    def test_none_params(self):
        res = apply_receiver_correction(FLAT_50, None)
        assert not res.applied and res.warnings == [UNCORRECTED_WARNING]

    def test_distributed_missing_area(self):
        res = apply_receiver_correction(FLAT_50, ReceiverRoomParams(None, None, 'distributed', 10, None))
        assert not res.applied
        assert any('floor area per diffuser' in w for w in res.warnings)

    def test_wrong_band_count_rejected(self):
        with pytest.raises(ValueError):
            apply_receiver_correction(FLAT_50[:7], single(4000, 10))


class TestErrorMagnitude:
    """The table in the bug report: NC shown today (Lw) vs corrected (Lp)."""

    @pytest.mark.parametrize("volume,distance,quiet_nc,loud_nc", [
        (1500, 5, 35, 45),
        (4000, 10, 25, 40),
        (9000, 12, 25, 40),
        (30000, 20, 15, 30),
    ])
    def test_corrected_nc(self, volume, distance, quiet_nc, loud_nc):
        assert apply_receiver_correction(QUIET, single(volume, distance)).nc_rating == quiet_nc
        assert apply_receiver_correction(LOUD, single(volume, distance)).nc_rating == loud_nc
        assert SpectrumProcessor.calculate_nc_rating(QUIET) == 40
        assert SpectrumProcessor.calculate_nc_rating(LOUD) == 50


def test_format_nc():
    assert format_nc(35, 'Lp') == 'NC-35'
    assert format_nc(40, 'Lw') == 'NC-40 (uncorrected)'
    assert format_nc(40, None) == 'NC-40 (uncorrected)'
    assert format_nc(None, 'Lp') == 'N/A'


def test_format_noise():
    assert format_noise(38.24, 'Lp') == '38.2 dB(A)'
    assert format_noise(52.0, 'Lw') == '52.0 dB(A) (terminal Lw)'
    assert format_noise(None, 'Lp') == 'N/A'


def test_saved_noise_dba():
    assert saved_noise_dba({'receiver_correction_applied': True, 'receiver_lp_dba': 38.0,
                            'terminal_noise': 52.0}) == 38.0
    assert saved_noise_dba({'receiver_correction_applied': False, 'receiver_lp_dba': None,
                            'terminal_noise': 52.0}) == 52.0


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------

def _simple_path():
    return [
        PathElement(element_type='source', element_id='src', octave_band_levels=list(LOUD)),
        PathElement(element_type='duct', element_id='d1', length=10.0, width=12.0, height=8.0,
                    duct_shape='rectangular', duct_type='sheet_metal', flow_rate=500.0),
    ]


class TestEngine:
    def test_without_receiver_is_unchanged_and_flagged(self):
        engine = HVACNoiseEngine()
        res = engine.calculate_path_noise(_simple_path())
        assert res.calculation_valid
        assert res.nc_basis == 'Lw'
        assert res.nc_rating == SpectrumProcessor.calculate_nc_rating(res.octave_band_spectrum)
        assert res.terminal_lw_spectrum == res.octave_band_spectrum
        assert res.terminal_lw_nc == res.nc_rating
        assert not res.receiver_correction_applied
        assert UNCORRECTED_WARNING in res.warnings

    def test_with_receiver_reports_room_nc(self):
        engine = HVACNoiseEngine()
        base = engine.calculate_path_noise(_simple_path())
        res = engine.calculate_path_noise(_simple_path(), receiver=single(4000, 10))
        expected = apply_receiver_correction(base.octave_band_spectrum, single(4000, 10))
        # Terminal Lw is unchanged band for band
        assert res.octave_band_spectrum == pytest.approx(base.octave_band_spectrum)
        assert res.terminal_lw_nc == base.nc_rating
        # nc_rating is the room NC
        assert res.nc_basis == 'Lp' and res.receiver_correction_applied
        assert res.receiver_equation == 'eq27'
        assert res.nc_rating == expected.nc_rating
        assert res.receiver_lp_spectrum == pytest.approx(expected.lp_spectrum)
        assert res.nc_rating < res.terminal_lw_nc

    def test_receiver_with_missing_data_stays_lw(self):
        res = HVACNoiseEngine().calculate_path_noise(_simple_path(), receiver=single(None, 10))
        assert res.nc_basis == 'Lw' and not res.receiver_correction_applied
        assert any(UNCORRECTED_WARNING in w for w in res.warnings)

    def test_unused_room_calc_removed(self):
        assert not hasattr(HVACNoiseEngine(), 'room_calc')


# ---------------------------------------------------------------------------
# Same answer everywhere
# ---------------------------------------------------------------------------

class _FakeSpace:
    def __init__(self, volume, name="Room", floor_area=None, ceiling_height=None):
        self.id = 1
        self.volume = volume
        self.name = name
        self.floor_area = floor_area
        self.ceiling_height = ceiling_height


class _FakeQuery:
    def __init__(self, obj):
        self.obj = obj

    def filter_by(self, **kw):
        return self

    def first(self):
        return self.obj


class _FakeSession:
    def __init__(self, space):
        self.space = space

    def query(self, model):
        return _FakeQuery(self.space)


class TestSameAnswerEverywhere:
    VOLUME = 4000
    DISTANCE = 10.0

    def _reference(self):
        return apply_receiver_correction(LOUD, single(self.VOLUME, self.DISTANCE))

    def test_adjacency_engine(self):
        from calculations.adjacency_engine import AdjacencyEngine
        engine = AdjacencyEngine.__new__(AdjacencyEngine)
        lw_bands = {f: v for f, v in zip([63, 125, 250, 500, 1000, 2000, 4000, 8000], LOUD)}
        warnings = []
        lp, nc = engine._compute_shultz(lw_bands, self.DISTANCE, 1,
                                        _FakeSession(_FakeSpace(self.VOLUME)), warnings, "AHU-1")
        ref = self._reference()
        assert nc == ref.nc_rating
        assert [lp[k] for k in sorted(lp, key=int)] == pytest.approx(ref.lp_spectrum)

    def test_adjacency_engine_missing_volume_has_no_default(self):
        from calculations.adjacency_engine import AdjacencyEngine
        engine = AdjacencyEngine.__new__(AdjacencyEngine)
        warnings = []
        lp, nc = engine._compute_shultz({500: 50.0}, 10.0, 1, _FakeSession(_FakeSpace(None)), warnings, "AHU-1")
        assert lp is None and nc is None
        assert warnings and 'room volume' in warnings[0]

    def test_radiated_noise_calculator(self):
        from calculations.radiated_noise_calculator import RadiatedNoiseCalculator
        corr = RadiatedNoiseCalculator()._apply_shultz_correction(LOUD, self.DISTANCE, self.VOLUME)
        ref = self._reference()
        assert corr.lp_spectrum == pytest.approx(ref.lp_spectrum)
        assert corr.nc_rating == ref.nc_rating

    def test_radiated_missing_volume_is_error_not_default(self):
        from calculations.radiated_noise_calculator import RadiatedNoiseCalculator
        result = RadiatedNoiseCalculator().calculate_exposed(LOUD, _FakeSpace(None), 10.0)
        assert 'error' in result and result['nc_contribution'] is None

    def test_engine(self):
        # The engine applies the same function to its terminal spectrum.
        elements = [PathElement(element_type='source', element_id='s', octave_band_levels=list(LOUD))]
        res = HVACNoiseEngine().calculate_path_noise(elements, receiver=single(self.VOLUME, self.DISTANCE))
        ref = apply_receiver_correction(res.octave_band_spectrum, single(self.VOLUME, self.DISTANCE))
        assert res.nc_rating == ref.nc_rating


# ---------------------------------------------------------------------------
# Space total: duct path Lp + radiated Lp
# ---------------------------------------------------------------------------

def test_space_total_is_energy_sum_of_lp(monkeypatch):
    from calculations.space_noise_service import (
        SpaceNoiseService, RadiatedNoiseContribution, SourceContribution)

    path_lp = apply_receiver_correction(LOUD, single(4000, 10)).lp_spectrum
    radiated_lp = [40, 38, 35, 31, 28, 24, 20, 16]

    service = SpaceNoiseService.__new__(SpaceNoiseService)
    service._radiated_calculator = None

    class PathCalc:
        class noise_calculator:
            @staticmethod
            def calculate_nc_rating(spectrum):
                return SpectrumProcessor.calculate_nc_rating(spectrum)
    service.path_calculator = PathCalc()

    monkeypatch.setattr(service, '_calculate_path_lp', lambda path, overrides=None: SourceContribution(
        kind='path', source_id=1, name='Supply 1', included=True, spectrum=path_lp))
    monkeypatch.setattr(service, '_calculate_space_source_contributions', lambda space, overrides=None: [])
    monkeypatch.setattr(service, '_calculate_radiated_contributions', lambda space: {
        'contributions': [RadiatedNoiseContribution(1, 'VAV', 'vav', 'above_ceiling', None, radiated_lp)],
        'total_energy': {f: 10 ** (v / 10) for f, v in zip([63, 125, 250, 500, 1000, 2000, 4000, 8000], radiated_lp)},
    })

    class Space:
        id = 1
        hvac_paths = [object()]

    result = service.calculate_space_noise(Space())
    assert result.success
    for i, f in enumerate([63, 125, 250, 500, 1000, 2000, 4000, 8000]):
        expected = 10 * math.log10(10 ** (path_lp[i] / 10) + 10 ** (radiated_lp[i] / 10))
        assert result.sound_pressure_levels[f] == pytest.approx(expected)


def test_space_total_leaves_out_uncorrected_path(monkeypatch):
    from calculations.space_noise_service import SpaceNoiseService, SourceContribution

    service = SpaceNoiseService.__new__(SpaceNoiseService)

    def no_lp(path, overrides=None):
        return SourceContribution(kind='path', source_id=path.id, name=path.name, included=False,
                                  warnings=["receiver room data missing (room volume)"])

    monkeypatch.setattr(service, '_calculate_path_lp', no_lp)
    monkeypatch.setattr(service, '_calculate_space_source_contributions', lambda space, overrides=None: [])
    monkeypatch.setattr(service, '_calculate_radiated_contributions', lambda space: None)

    class Path:
        id = 7
        name = "Supply 1"

    class Space:
        id = 1
        hvac_paths = [Path()]

    result = service.calculate_space_noise(Space())
    assert not result.success
    assert result.paths_uncorrected == 1
    assert 'Supply 1' in result.warnings[0]


# ---------------------------------------------------------------------------
# Saved values: hvac_path_calculator writes the corrected room NC
# ---------------------------------------------------------------------------

@pytest.fixture
def temp_project_db():
    from models import database
    tmpdir = tempfile.mkdtemp()
    database.initialize_database(os.path.join(tmpdir, 'test.db'))
    yield database
    database.close_database()


def _make_path(session, *, volume, distance):
    from models.project import Project
    from models.drawing import Drawing
    from models.space import Space
    from models.hvac import HVACComponent, HVACSegment, HVACPath

    project = Project(name="Receiver correction test")
    session.add(project)
    session.flush()
    drawing = Drawing(project_id=project.id, name="M-101", file_path="m101.pdf")
    session.add(drawing)
    session.flush()
    space = Space(project_id=project.id, name="Conference", floor_area=400.0,
                  ceiling_height=10.0, volume=volume)
    session.add(space)
    session.flush()
    ahu = HVACComponent(project_id=project.id, drawing_id=drawing.id, name="AHU-1",
                        component_type='ahu', x_position=0, y_position=0, noise_level=55.0, cfm=1000)
    diff = HVACComponent(project_id=project.id, drawing_id=drawing.id, name="D-1",
                         component_type='diffuser', x_position=100, y_position=0, noise_level=30.0, cfm=1000)
    session.add_all([ahu, diff])
    session.flush()
    path = HVACPath(project_id=project.id, name="Supply 1", target_space_id=space.id,
                    primary_source_id=ahu.id, receiver_distance_ft=distance, receiver_method='single')
    session.add(path)
    session.flush()
    session.add(HVACSegment(hvac_path_id=path.id, from_component_id=ahu.id, to_component_id=diff.id,
                            length=20.0, segment_order=1, duct_width=12.0, duct_height=8.0,
                            duct_shape='rectangular', duct_type='sheet_metal'))
    session.commit()
    return project.id, path.id


def test_saved_nc_is_corrected(temp_project_db):
    from calculations.hvac_path_calculator import HVACPathCalculator
    from models.hvac import HVACPath

    session = temp_project_db.get_session()
    project_id, path_id = _make_path(session, volume=4000.0, distance=10.0)
    session.close()

    result = HVACPathCalculator(project_id).calculate_path_noise(path_id)
    assert result.calculation_valid, result.error_message
    assert result.nc_basis == 'Lp' and result.receiver_correction_applied

    session = temp_project_db.get_session()
    saved = session.query(HVACPath).get(path_id)
    expected = apply_receiver_correction(result.terminal_lw_spectrum, single(4000.0, 10.0))
    assert saved.nc_basis == 'Lp'
    assert saved.calculated_nc == expected.nc_rating
    assert saved.terminal_lw_nc == SpectrumProcessor.calculate_nc_rating(result.terminal_lw_spectrum)
    assert saved.nc_display() == f"NC-{expected.nc_rating}"
    assert saved.calculated_nc < saved.terminal_lw_nc < 65  # not saturated at the top NC curve
    # Saved dB(A) is the room level, not the terminal level
    assert saved.calculated_noise == pytest.approx(expected.lp_dba)
    assert saved.calculated_noise == pytest.approx(result.receiver_lp_dba)
    assert saved.calculated_noise < result.terminal_noise
    assert saved.noise_display() == f"{expected.lp_dba:.1f} dB(A)"
    session.close()


def test_saved_nc_without_distance_is_flagged_uncorrected(temp_project_db):
    from calculations.hvac_path_calculator import HVACPathCalculator
    from models.hvac import HVACPath

    session = temp_project_db.get_session()
    project_id, path_id = _make_path(session, volume=4000.0, distance=None)
    session.close()

    result = HVACPathCalculator(project_id).calculate_path_noise(path_id)
    assert result.calculation_valid, result.error_message
    assert result.nc_basis == 'Lw'

    session = temp_project_db.get_session()
    saved = session.query(HVACPath).get(path_id)
    assert saved.nc_basis == 'Lw'
    assert saved.nc_display().endswith("(uncorrected)")
    assert saved.calculated_noise == pytest.approx(result.terminal_noise)
    assert saved.noise_display().endswith("(terminal Lw)")
    session.close()


def test_recalculate_paths_missing_nc_basis(temp_project_db):
    from calculations.hvac_path_calculator import HVACPathCalculator
    from models.hvac import HVACPath

    session = temp_project_db.get_session()
    project_id, path_id = _make_path(session, volume=4000.0, distance=10.0)
    stale = session.query(HVACPath).get(path_id)
    stale.calculated_nc = 50.0   # values saved before the fix (terminal Lw)
    stale.calculated_noise = 52.0
    stale.nc_basis = None
    session.commit()
    session.close()

    count = HVACPathCalculator(project_id).recalculate_paths_missing_nc_basis(project_id)
    assert count == 1

    session = temp_project_db.get_session()
    refreshed = session.query(HVACPath).get(path_id)
    assert refreshed.nc_basis == 'Lp'
    assert refreshed.calculated_nc < refreshed.terminal_lw_nc
    assert refreshed.calculated_noise < 52.0  # stale terminal value replaced by room Lp
    session.close()
