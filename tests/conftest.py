"""Shared pytest setup.

Several older test scripts set HVAC_* environment variables (mostly
HVAC_DEBUG_EXPORT=1) when they are imported and never unset them. Collection
imports every module first, so those settings used to leak into every test that
ran later and change its results depending on test order. Each test now starts
with no HVAC_* variables set; a test that needs one sets it with monkeypatch.
"""
import os

import pytest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


@pytest.fixture(autouse=True)
def _clean_hvac_env(monkeypatch):
    for name in [k for k in os.environ if k.startswith('HVAC_')]:
        monkeypatch.delenv(name, raising=False)
