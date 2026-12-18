# Tests

Run everything from the repository root with the virtual environment active:

```bash
source .venv/bin/activate
python -m pytest                    # everything under tests/ except tests/manual/
python tests/test_mvp.py            # many test files also run as plain scripts
```

| Location | What's in it |
|---|---|
| `tests/` | Main test suites: MVP checks, project structure, HVAC/CFM engine, element matching, material search, space-drawing integration, ERL |
| `tests/regression/` | Checks written to confirm a specific fix (segment dialog, Excel export, cross-page path copies, button placement, low/medium-priority review fixes) |
| `tests/manual/` | Interactive or debug scripts that open a Qt window or print a lot of trace output (including the non-modal dialog checks and the simple ERL script); run them by hand. `pytest.ini` keeps pytest out of this folder |

Some scripts (`test_low_priority_fixes.py`, `test_medium_priority_fixes.py`, `test_segment_fixes.py`)
use paths relative to the current directory, so run them from the repo root.

`tests/conftest.py` clears every `HVAC_*` environment variable before each test, because some
older scripts set `HVAC_DEBUG_EXPORT=1` at import. A test that needs a flag sets it with
`monkeypatch.setenv`.
