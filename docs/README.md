# Project Documentation

Development notes for the Acoustic Analysis Tool. The main user-facing docs are
[`../README.md`](../README.md) (overview and usage) and [`../CLAUDE.md`](../CLAUDE.md)
(developer and AI-assistant guide). Build and deployment docs are in [`../build/`](../build/).

## Folder layout

| Folder | What's in it | When to read it |
|---|---|---|
| [`product/`](product/) | Product requirements documents | To see what the tool is meant to do and why |
| [`guides/`](guides/) | Quickstarts and how-to guides for features | To learn how to use or find a feature |
| [`guides/migrations/`](guides/migrations/) | Steps for data and schema migrations | Before you run a migration script |
| [`features/`](features/) | Notes on how finished features were built | Before you change a feature |
| [`plans/`](plans/) | Plans and proposals for future or in-progress work | Before you start a planned change |
| [`investigations/`](investigations/) | Debug analyses of bugs, some still open | When you work on one of those bugs again |
| [`fixes/`](fixes/) | Summaries of bugs that were fixed | When a similar bug comes back |
| [`reviews/`](reviews/) | Code reviews | For known quality issues and suggested refactors |
| [`history/`](history/) | Phase summaries and completed-milestone reports | For project history only |

**Where to put a new doc:** if it describes work that hasn't happened yet, it goes in `plans/`.
If it's a bug still being worked on, it goes in `investigations/`. Once the work is done, move it to
`features/` or `fixes/`.

---

## product/
- `prd.md`: Revised PRD for the full tool (drawings, spaces, HVAC noise).
- `rt_prd.md`: Original PRD for the RT60 / reverberation-time analysis.

## guides/
- `MECHANICAL_SCHEDULE_IMPORT_QUICKSTART.md`: Importing mechanical equipment schedules from drawings (OCR wizard).
- `WINDOWS_SETUP.md`: Running the app from source on Windows (`run_windows.bat`), and updating with `git pull`.
- `ACOUSTIC_MATERIALS_QUICKSTART.md`: Using the Acoustic Materials tab in the Component Library.
- `MATERIAL_SCHEDULES_QUICKSTART.md`: Creating and comparing material schedules.
- `PARTITION_ISOLATION_QUICKSTART.md`: Using the partition isolation (STC) feature.
- `MATERIAL_SEARCH_GUIDE.md`: The frequency-based advanced material search.
- `BUTTON_LOCATION_GUIDE.md`: Where the Advanced Material Search button is in each dialog.
- `PROJECT_SETTINGS_UI_GUIDE.md`: Walkthrough of the Project Settings dialog.
- `COMPONENT_LIBRARY_VISUAL_GUIDE.md`: Modal vs non-modal Component Library behavior, with diagrams.
- `NON_MODAL_DIALOG_VISUAL_GUIDE.md`: Modal vs non-modal Edit Space dialog behavior, with diagrams.
- `PATH_NOISE_CALCULATION_MAPPING.md`: How HVAC UI tools map to the path noise calculation pipeline (for troubleshooting).

### guides/migrations/
- `MATERIALS_MIGRATION_GUIDE.md`: Moving STANDARD_MATERIALS into the Component Library (`scripts/migrations/migrate_materials_to_component_library.py`).
- `ELEMENT_MATCHING_MIGRATION_GUIDE.md`: Switching to the new element matching service and coordinate normalizer.
- `PATH_RESTRUCTURING_GUIDE.md`: Restructuring HVAC paths so elbows are components.

## features/
- `MECHANICAL_SCHEDULE_IMPORT_IMPLEMENTATION_SUMMARY.md`: How the mechanical schedule import (OCR, table detection, column mapping) was built.
- `MECHANICAL_SCHEDULE_IMPORT_TESTING.md`: Test cases for the mechanical schedule import.
**HVAC paths and calculations**
- `HVAC_PATHING_IMPLEMENTATION.md`: The HVAC pathing system (components, segments, paths).
- `HVAC_PATH_DRAWING_SETS_IMPLEMENTATION.md`: HVAC paths tied to drawing sets, and path comparison.
- `PATH_VISIBILITY_IMPLEMENTATION.md`: Showing and hiding paths on the drawing overlay.
- `PATH_ANALYSIS_PANEL_IMPLEMENTATION.md`: The path analysis side panel.
- `END_REFLECTION_LOSS_INTEGRATION_SUMMARY.md`: Adding end reflection loss (ERL) to path noise.
- `ELBOW_TURNING_VANES_IMPLEMENTATION_SUMMARY.md`: Elbow turning vanes and lining options.
- `FITTING_DISABLE_SUMMARY.md`: Why segment fitting calculations were turned off, and what changed.
- `ENHANCED_CALCULATOR_FLOW_TRACER_IMPLEMENTATION.md`: The calculator flow tracer used for debugging (`./init.sh setup`).

**Spaces, materials and drawings**
- `SPACES_DATABASE_FEATURE.md`: The Spaces database model and how it fits the app.
- `SPACE_DRAWING_SETS_EXTENSION.md`: Spaces tied to drawing sets.
- `ENHANCED_MATERIALS_DIALOG.md`: Support for several materials per surface in the Edit Space dialog.
- `ACOUSTIC_MATERIALS_TAB_ENHANCEMENT.md`: Design of the Acoustic Materials tab.
- `ACOUSTIC_MATERIALS_TAB_IMPLEMENTATION_SUMMARY.md`: How the Acoustic Materials tab was built.
- `MATERIAL_SCHEDULES_IMPLEMENTATION.md`: The material schedules feature.
- `DRAWING_OVERLAY_ZOOM_ANCHORING.md`: Keeping overlay elements in place when zooming.

**Dialogs, settings and export**
- `NON_MODAL_DIALOGS_SUMMARY.md`: Overview of the change to non-modal dialogs.
- `NON_MODAL_SPACE_EDIT_DIALOG.md`: Non-modal Edit Space Properties dialog.
- `NON_MODAL_SPACE_EDIT_CHANGES_SUMMARY.md`: Short list of changes for the non-modal Edit Space dialog.
- `NON_MODAL_COMPONENT_LIBRARY.md`: Non-modal Component Library dialog.
- `COMPONENT_LIBRARY_NON_MODAL_SUMMARY.md`: Short summary of the non-modal Component Library change.
- `PROJECT_SETTINGS_IMPLEMENTATION.md`: How Project Settings were built.
- `PROJECT_SETTINGS_COMPLETE.md`: Completion report for Project Settings.
- `LEED_EXPORT_FEATURE.md`: Export to the LEED acoustic performance template.

## plans/
- `WINDOWS_BACKLOG_PLAN.md`: Fixes and features from the first Windows run (Dec 2026), with PR links and what comes later.
- `RELEASE_BRANCH_PLAN.md`: Consolidating branches into `main` and cutting the user-facing `release` branch (Dec 2026).
- `UI_WORKFLOW_REFACTOR_PLAN.md`: Plan to unify the dashboard and drawing workflows.
- `drawing_sets_comparison_plan.md`: Detailed plan for drawing sets and comparisons.
- `HVAC_PATH_CALCULATOR_IMPROVEMENT_PLAN.md`: Improvements to the HVAC path calculator.
- `HVAC_CALCULATIONS_REFACTORING_ANALYSIS.md`: Analysis and proposal for refactoring the HVAC calculations.
- `CFM_FLOW_AND_ENGINE_PLAN.md`: CFM inheritance, passive components, and splitting up the calculation engine.
- `PATH_JUNCTION_ELEMENTS_IMPLEMENTATION_PLAN.md`: Standalone junction elements in HVAC paths.
- `PARTITION_ISOLATION_IMPLEMENTATION_PLAN.md`: Partition isolation (STC) feature plan.
- `MATCH_LINE_COORDINATE_SYSTEM.md`: Future feature: a shared coordinate system across drawings joined at match lines.
- `INIT_SCRIPT_ENHANCEMENT_PLAN.md`: Plan for adding the flow tracer to `init.sh`.

## investigations/
- `COMPONENT_VISIBILITY_BUG_ANALYSIS.md`: HVAC path components not showing on the drawing (Jan 2026).
- `ELEMENT_MATCHING_DEBUG_ANALYSIS.md`: How overlay elements are matched to DB records (Jan 2026).
- `HVAC_PATH_ISSUES_ANALYSIS_2025.md`: HVAC path issues with an implementation plan.
- `DRAWING_OVERLAY_DEBUG_PLAN.md`: Plan for debugging the drawing overlay.
- `DATABASE_REFRESH_ANALYSIS.md`: Database/UI refresh issues and a fix plan.
- `DATABASE_REFRESH_ANALYSIS_REVIEWED.md`: Reviewed and expanded version of the refresh analysis.
- `CFM_CALCULATION_DEBUG_SUMMARY.md`: Debugging of CFM values in path calculations.
- `ELBOW_LINING_DIAGNOSTIC.md`: Elbow lining attenuation issue analysis.
- `ELBOW_LINING_DEBUG_GUIDE.md`: How to read the elbow lining debug output.

## fixes/
- `RECEIVER_ROOM_CORRECTION_BUG.md`: Headline NC was rated on terminal sound power, not room sound pressure (fixed Dec 2026, PR #27).
- `PAGE_NAVIGATION_FIX_SUMMARY.md`: Element visibility when moving between pages.
- `DRAWING_OVERLAY_FIXES_SUMMARY.md`: Drawing overlay fixes.
- `DEBUG_PERSISTENCE_SUMMARY.md`: Segment geometry not kept when HVAC paths were saved.
- `HVAC_PATHING_DEBUG_SUMMARY.md`: Fixes to the HVAC pathing system.
- `HVAC_COMPONENT_LIBRARY_IMPORT_FIX.md`: Library-imported components not kept after reopening.
- `HVAC_CALCULATIONS_ANALYSIS_AND_FIXES.md`: HVAC calculation structure fixes.
- `SPECTRUM_COMBINATION_FIX.md`: Octave-band spectrum combination fix.
- `DUCT_DIMENSIONS_FIX_SUMMARY.md`: Path calculator reading old duct dimensions.
- `DUCT_LINING_ATTENUATION_FIX.md`: Duct lining attenuation fix.
- `SEGMENT_DIALOG_FIXES.md`: "Instance is not persistent" error in the segment dialog.
- `CEILING_AREA_FIX.md`: Ceiling area field fix.
- `EXCEL_EXPORT_FIXES_COMPLETE.md`: Excel export fixes.
- `EXCEL_EXPORT_ROOM_TYPE_FIX.md`: Excel export `room_type` field fix.
- `BUGFIX_UTILS_IMPORT.md`: `utils` import error fix.

### fixes/erl_calculation/
All the docs for the October 2025 ERL bug fix. Start with `ERL_FIX_DOCUMENTATION_INDEX.md`.
- `ERL_FIX_DOCUMENTATION_INDEX.md`: Index for this folder.
- `CRITICAL_BUG_FIX_SUMMARY.md`: Summary of the fix.
- `ERL_BUG_FIX_REPORT.md`: Full bug report.
- `ERL_COMPARISON_REFERENCE.md`: Comparison of ERL calculation methods.
- `ERL_FREQUENCY_MAPPING_VALIDATION.md`: Check of the spectrum frequency mapping.
- `ERL_VISUAL_DIAGRAM.md`: Diagrams of the fix.
- `ERL_FIX_GIT_COMMIT_MESSAGE.txt`: Draft commit message for the fix.

## reviews/
- `CALCULATION_AUDIT.md`: Dec 2026 audit of every calculation module against its published reference (ASHRAE, Reynolds & Bledsoe, AHRI, ANSI).
- `CODE_REVIEW.md`: Review of the whole codebase (architecture, issues, recommendations).
- `REVIEW_ERL_INTEGRATION.md`: Code review of the ERL integration.

## history/
- `PHASE2_SUMMARY.md`: Phase 2 (PDF viewer and drawing tools) summary.
- `PHASE3_SUMMARY.md`: Phase 3 (room properties and RT60) summary.
- `MIGRATION_COMPLETE.md`: Completion report for the materials migration.
