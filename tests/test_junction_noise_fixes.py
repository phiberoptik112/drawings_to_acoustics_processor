"""
Hand-check tests for the junction fixes (docs/reviews/CALCULATION_AUDIT.md H1, H2).

H1: junction regenerated noise is the Reynolds & Bledsoe sound power, with no +50 dB offset.
H2: upstream sound power divides at a junction (ASHRAE HVAC Applications Ch. 48):
    dL = 10 log10(A_path / (A_path + A_other)), or 10 log10(Q_path / Q_total) when only flows are known.
"""
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

from calculations.hvac_noise_engine import (  # noqa: E402
    HVACNoiseEngine,
    PathElement,
    branch_power_division_db,
)
from calculations.junction_elbow_generated_noise_calculations import (  # noqa: E402
    JunctionElbowNoiseCalculator,
    JunctionType,
)

BANDS = [63, 125, 250, 500, 1000, 2000, 4000, 8000]
SOURCE = [78, 76, 72, 68, 64, 60, 56, 52]


# --------------------------------------------------------------------------------------
# branch_power_division_db
# --------------------------------------------------------------------------------------

class TestBranchPowerDivision:
    def test_area_method_matches_hand_calc(self):
        # 10x8 branch off a 24x12 main continuation: 10 log(80 / 368) = -6.63 dB
        db, method = branch_power_division_db(path_area=80 / 144, other_area=288 / 144)
        assert method == 'area'
        assert db == pytest.approx(-10 * math.log10(80 / 368), abs=1e-9)
        assert db == pytest.approx(6.63, abs=0.01)

    def test_following_the_main_gets_the_larger_share(self):
        db, _ = branch_power_division_db(path_area=288 / 144, other_area=80 / 144)
        assert db == pytest.approx(-10 * math.log10(288 / 368), abs=1e-9)  # 1.06 dB

    def test_equal_split_is_3_db(self):
        db, _ = branch_power_division_db(path_area=1.0, other_area=1.0)
        assert db == pytest.approx(3.01, abs=0.01)

    def test_flow_method_when_areas_unknown(self):
        db, method = branch_power_division_db(path_flow=400, total_flow=2000)
        assert method == 'flow'
        assert db == pytest.approx(-10 * math.log10(0.2), abs=1e-9)  # 6.99 dB

    def test_area_takes_precedence_over_flow(self):
        _, method = branch_power_division_db(path_area=1, other_area=1, path_flow=400, total_flow=2000)
        assert method == 'area'

    @pytest.mark.parametrize("kwargs", [
        {},
        {'path_flow': 2000, 'total_flow': 2000},   # no split
        {'path_flow': 2500, 'total_flow': 2000},   # flow increases: not a split
        {'path_area': 1.0},                        # other arm unknown, no flows
        {'path_area': 0.0, 'other_area': 1.0},
    ])
    def test_no_division_without_data(self, kwargs):
        assert branch_power_division_db(**kwargs) == (0.0, None)


# --------------------------------------------------------------------------------------
# Engine
# --------------------------------------------------------------------------------------

def _duct(eid, w, h, cfm, length):
    return PathElement(element_type='duct', element_id=eid, length=length, width=w, height=h,
                       duct_shape='rectangular', duct_type='sheet_metal', lining_thickness=0,
                       flow_rate=cfm, flow_velocity=cfm / (w * h / 144))


def _junction(eid='j', explicit=False):
    kwargs = dict(element_type='junction', element_id=eid, width=10, height=8, duct_shape='rectangular',
                  flow_rate=400, flow_velocity=720, fitting_type='branch_takeoff_90')
    if explicit:
        kwargs.update(junction_branch_width=10, junction_branch_height=8,
                      junction_main_width=24, junction_main_height=12,
                      junction_branch_cfm=400, junction_main_cfm=1600)
    return PathElement(**kwargs)


def _path(junction=None):
    src = PathElement(element_type='source', element_id='src', octave_band_levels=list(SOURCE))
    term = PathElement(element_type='terminal', element_id='term', width=10, height=8,
                       duct_shape='rectangular', flow_rate=400)
    elements = [src, _duct('main', 24, 12, 2000, 30)]
    if junction is not None:
        elements.append(junction)
    elements += [_duct('branch', 10, 8, 400, 15), term]
    return elements


def _junction_result(result):
    rows = [r for r in result.element_results if r.get('element_type') == 'junction']
    assert len(rows) == 1
    return rows[0]


@pytest.fixture(scope='module')
def engine():
    return HVACNoiseEngine()


class TestJunctionInEngine:
    def test_generated_noise_equals_calculator_output(self, engine):
        """H1: the engine's junction spectrum is the calculator's branch Lw, unchanged."""
        result = engine.calculate_path_noise(_path(_junction(explicit=True)))
        row = _junction_result(result)

        calc = JunctionElbowNoiseCalculator().calculate_junction_noise_spectrum(
            branch_flow_rate=400, branch_cross_sectional_area=80 / 144,
            main_flow_rate=1600, main_cross_sectional_area=288 / 144,
            junction_type=JunctionType.BRANCH_TAKEOFF_90,
        )['branch_duct']
        expected = [max(0.0, calc[f"{f}Hz"]) if calc[f"{f}Hz"] > -40 else 0.0 for f in BANDS]
        assert row['generated_spectrum'] == pytest.approx(expected, abs=1e-6)
        # A 400 cfm branch at 720 fpm is a quiet source: well under 45 dB in every band.
        assert max(row['generated_spectrum']) < 45

    def test_explicit_sizes_use_area_division(self, engine):
        row = _junction_result(engine.calculate_path_noise(_path(_junction(explicit=True))))
        assert row['branch_division_method'] == 'area'
        assert row['branch_division_db'] == pytest.approx(6.63, abs=0.01)
        assert row['attenuation_spectrum'] == pytest.approx([row['branch_division_db']] * 8)

    def test_flows_only_use_flow_division(self, engine):
        row = _junction_result(engine.calculate_path_noise(_path(_junction(explicit=False))))
        assert row['branch_division_method'] == 'flow'
        assert row['branch_division_db'] == pytest.approx(10 * math.log10(2000 / 400), abs=0.01)

    def test_takeoff_now_lowers_downstream_noise(self, engine):
        """With division and no offset, a quiet takeoff reduces the duct-borne noise reaching the room."""
        without = engine.calculate_path_noise(_path(None))
        with_j = engine.calculate_path_noise(_path(_junction(explicit=True)))
        # Duct-borne noise dominates the quiet regenerated noise, so each band drops by about the division.
        for a, b in zip(without.octave_band_spectrum, with_j.octave_band_spectrum):
            assert b <= a
        assert without.terminal_noise_dba - with_j.terminal_noise_dba == pytest.approx(6.6, abs=0.5)

    def test_missing_data_warns_and_applies_no_division(self, engine):
        j = _junction()
        elements = _path(j)
        for e in elements[1:]:      # same flow up- and downstream, no arm sizes: no split to go on
            e.flow_rate = 2000.0
        result = engine.calculate_path_noise(elements)
        row = _junction_result(result)
        assert row['branch_division_db'] == 0.0
        assert any('branch power division not applied' in w for w in result.warnings)

    def test_standalone_junction_effect_has_no_offset(self, engine):
        """The fallback per-element junction calculation also uses the calculator's Lw as-is."""
        j = _junction()
        res = engine._calculate_junction_effect(j)
        calc = JunctionElbowNoiseCalculator().calculate_junction_noise_spectrum(
            branch_flow_rate=400, branch_cross_sectional_area=80 / 144,
            main_flow_rate=400, main_cross_sectional_area=80 / 144,
            junction_type=JunctionType.BRANCH_TAKEOFF_90,
        )['main_duct']
        expected = [max(0.0, calc[f"{f}Hz"]) if calc[f"{f}Hz"] > -40 else 0.0 for f in BANDS]
        assert res['generated_spectrum'] == pytest.approx(expected, abs=1e-6)
