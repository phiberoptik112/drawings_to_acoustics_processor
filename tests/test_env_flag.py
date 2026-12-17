"""Tests for env_flag and the HVAC path-data builder default."""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

from utils.platform_utils import env_flag  # noqa: E402

FLAG = 'ACOUSTIC_TEST_ENV_FLAG'


@pytest.mark.parametrize('value', ['1', 'true', 'TRUE', 'yes', 'on', ' On '])
def test_on_values(monkeypatch, value):
    monkeypatch.setenv(FLAG, value)
    assert env_flag(FLAG) is True
    assert env_flag(FLAG, default=False) is True


@pytest.mark.parametrize('value', ['0', 'false', 'False', 'no', 'off', '', '  '])
def test_off_values(monkeypatch, value):
    monkeypatch.setenv(FLAG, value)
    assert env_flag(FLAG) is False
    assert env_flag(FLAG, default=True) is False


def test_unset_uses_default(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    assert env_flag(FLAG) is False
    assert env_flag(FLAG, default=True) is True


def test_unrecognised_value_uses_default(monkeypatch):
    monkeypatch.setenv(FLAG, 'sometimes')
    assert env_flag(FLAG) is False
    assert env_flag(FLAG, default=True) is True


def test_reads_environment_on_each_call(monkeypatch):
    monkeypatch.setenv(FLAG, '1')
    assert env_flag(FLAG) is True
    monkeypatch.setenv(FLAG, '0')
    assert env_flag(FLAG) is False


def test_debug_export_zero_is_off(monkeypatch):
    """init.sh exports HVAC_DEBUG_EXPORT=0; that must mean off."""
    monkeypatch.setenv('HVAC_DEBUG_EXPORT', '0')
    from calculations.hvac_path_calculator import HVACPathCalculator
    assert HVACPathCalculator().debug_export_enabled is False


def test_path_data_builder_on_without_launcher(monkeypatch):
    """The builder choice must not depend on a launcher setting the variable."""
    monkeypatch.delenv('HVAC_USE_PATH_DATA_BUILDER', raising=False)
    assert env_flag('HVAC_USE_PATH_DATA_BUILDER', default=True) is True
    monkeypatch.setenv('HVAC_USE_PATH_DATA_BUILDER', '0')
    assert env_flag('HVAC_USE_PATH_DATA_BUILDER', default=True) is False
