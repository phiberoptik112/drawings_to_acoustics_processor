# Release Branch Plan (December 2026)

The goal is to get every branch into `main`, then cut a `release` branch from
`main` to be the user-facing branch for the coworker demo and after it.

## 1. Consolidate into main

**State on 2026-12-17.** Of the 40-plus local and remote branches, only three
had work that `origin/main` lacked:

| Branch | Unmerged work | Status |
|---|---|---|
| `drawing_ux_fixing` (= `origin/windows-support`) | 5 commits from Dec 16: repo reorganization, path-drawing hover/snap feedback, cross-page path copies, Windows support, page-less element hiding | Merged in `integrate/consolidate-main` |
| `claude/brave-panini-79349e` | Same first 4 commits, plus PathDataBuilder as the default and boolean `HVAC_*` flags | Merged in `integrate/consolidate-main` |
| `origin/cursor/development-environment-setup-3bf3` | An older `AGENTS.md`; main has a newer one from March | Not merged (superseded) |

The December work was built on a January 23 base, so it was 47 commits behind
main. The merge resolved conflicts in 7 files. See the merge commit messages
for each decision.

**Problems found and fixed in the merge:**
- main's new Noise Source toolbar button used the old `QButtonGroup` API, and
  the branch had replaced that group with a `QActionGroup`. Left as it was, the
  drawing window would have crashed on open.
- main's Dec 15–16 flow fixes (keeping saved segment flows and warning when flow
  rises along a path) were added only to the legacy path-data builder.
  brave-panini made `PathDataBuilder` the default on the same day, so those
  fixes were skipped by default. Both builders now share the flow step and give
  identical test results.
- With `HVAC_DEBUG_EXPORT` on, every path calculation failed with
  `unhashable type: 'slice'` because a debug print sliced a dict. This bug was
  on main too, and `init.sh`'s `HVAC_DEBUG_EXPORT=0` used to count as on.

**To finish:**
1. Push `integrate/consolidate-main` and open a PR into `main`. The repo already
   merges through PRs (#24–#29).
2. After it merges, fast-forward local `main` (`git checkout main && git pull`).
   It was 118 commits behind `origin/main`.

## 2. Work still outside main

- **`.claude/worktrees/space-nc-gaps` (`fix/space-nc-gaps`)** has uncommitted
  changes in 7 files, plus a new `tests/test_space_noise_total.py` (space noise
  totals, receiver correction). This looks like work in progress, possibly from
  another session. Finish it and send it as its own PR into `main` before
  cutting `release`, or cherry-pick it into `release` afterwards.
- **Cursor worktrees** at `~/.cursor/worktrees/drawings_to_acoustics_processor/`:
  `iux` and `jph` have uncommitted edits to `drawing_interface.py` and
  `drawing_overlay.py` from January (detached HEADs). `cft` has an untracked
  `COMPONENT_VISIBILITY_BUG_ANALYSIS.md`. These are probably superseded by the
  December overlay work. Review them, then discard them or save them to a branch.
- **Old cursor branches from August 2025**, each with 1 unmerged commit:
  `update-readme-…`, `enable-full-database-search-…`,
  `debug-path-creation-…`, `automate-path-fittings-…` and
  `add-polygon-drawing-…`. All are 120–145 commits behind main, and main covers
  their features (polygons and materials search are on main). Recommendation:
  don't merge them. Tag them if you want to keep them, then delete them.
- **Branch cleanup:** 25 remote and 12 local branches are already fully merged
  into `origin/main` and can be deleted once `release` exists.

## 3. Cut the release branch

```bash
git checkout main && git pull
git checkout -b release
git tag -a v1.0.0-demo -m "Coworker demo build"
git push -u origin release --follow-tags
```

**Branch policy (kept simple):**
- `main` is integration: feature PRs land here.
- `release` is what users run. Only fixes go into it. Make the fix on `main`
  and cherry-pick it to `release` with `git cherry-pick -x <sha>`. If a demo
  emergency forces a fix onto `release` first, merge `release` back into
  `main` afterwards.
- Tag each user-facing drop (`v1.0.1`, …). `build/build.py` already stamps
  versions from git.
- Users on a git clone (see `docs/guides/WINDOWS_SETUP.md`) should check out
  `release`, not `main`. Update that guide and `run_windows.bat` if they assume
  `main`.

## 4. Release readiness checklist (before the demo)

- [ ] **Tests:** on the integration branch, 419 pass, with 3 failures and 3
      collection errors left, all also present on main or older:
  - `test_api.py::TestRT60CalculationService::test_calculate_rt60_success` and
    `test_hvac_edge_cases.py::…::test_space_with_no_hvac_paths` fail on main too.
  - `tests/regression/test_non_modal_component_library.py`,
    `tests/regression/test_non_modal_space_dialog.py` (they import `init_db`,
    which no longer exists) and `tests/test_erl_integration_simple.py` don't
    import. These are old scripts that pytest now collects because the reorg
    moved them under `tests/`. Fix them or move them to `tests/manual/`.
  - Several old scripts set `HVAC_DEBUG_EXPORT=1` at import and never unset it,
    which leaks into later tests. Add a `tests/conftest.py` autouse fixture
    that clears `HVAC_*` env vars.
- [ ] **Console noise:** the calculation and overlay code prints many `DEBUG`
      lines, and `init.sh` turns on `HVAC_ENHANCED_TRACING=1` by default. For
      the demo, launch with tracing off or default it to off on `release`.
- [ ] **Local environment:** `.venv/bin/python` points at
      `/Users/jakepfitsch_home/.pyenv/versions/3.11.0`, which doesn't exist, so
      `source .venv/bin/activate && python src/main.py` fails. Recreate it with
      `python3.11 -m venv .venv && .venv/bin/pip install -r requirements.txt`.
- [ ] **Materials database:** confirm `materials/acoustic_materials.db` is
      present on the demo machine. Fresh worktrees fall back to 17 built-in
      materials.
- [ ] **Repo root tidy-up:** main added `CALCULATION_AUDIT.md`,
      `MECHANICAL_SCHEDULE_IMPORT_*.md` and `RECEIVER_ROOM_CORRECTION_BUG.md` at
      the root after the reorg. Move them into `docs/`. Tests and
      `receiver_correction.py` reference them by name, so update those too.
- [ ] **Manual click-through** on the demo project: draw a path across two
      pages, flip pages and check that nothing copies; place a noise source
      marker; place a silencer; run the path analysis; export to Excel.
- [ ] **README / release notes:** add the "What's new" list below.

## 5. What's new (draft release notes, Dec 10–17)

- Radiated noise for spaces: ceiling STC, rooftop transmission loss
  conversion, and an adjacency engine for radiated paths.
- Path NC and noise level are now rated on the room sound pressure level
  (receiver correction), not the terminal sound power.
- Junction noise fixes: removed a +50 dB offset and added branch power division.
- Entered segment flow rates are kept, and a warning shows when flow rises
  along a path.
- Path drawing: live hover ghost, snap targets, loose-end markers, an on-canvas
  tool badge, and duplicate-placement feedback.
- HVAC paths no longer copy onto every page you flip through, and page saves
  no longer rewrite path rows.
- Windows: run from a git clone with `run_windows.bat`.
- PathDataBuilder is the single default calculation builder, so results no
  longer depend on how the app was launched.
- A calculation audit report (`docs/reviews/CALCULATION_AUDIT.md`).
