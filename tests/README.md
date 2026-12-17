# Tests

Run everything from the repository root with the virtual environment active:

```bash
source .venv/bin/activate
python tests/test_mvp.py            # most test files are scripts you run directly
python -m pytest tests/test_segment_snapping.py tests/test_cfm_flow_engine.py tests/test_element_matching.py
```

| Location | What's in it |
|---|---|
| `tests/` | Main test suites: MVP checks, project structure, HVAC/CFM engine, element matching, material search, space-drawing integration, ERL |
| `tests/regression/` | Checks written to confirm a specific fix (segment dialog, Excel export, non-modal dialogs, button placement, low/medium-priority review fixes) |
| `tests/manual/` | Interactive or debug scripts that open a Qt window or print a lot of trace output; run them by hand, not in CI |

Some scripts (`test_low_priority_fixes.py`, `test_medium_priority_fixes.py`, `test_segment_fixes.py`)
use paths relative to the current directory, so run them from the repo root.
