# Windows Backlog Plan

Revised plan for the notes taken on December 28, 2026, the first time the UI was run on Windows in a while. Each item is one pull request against `main`.

## Status

| # | Item | PR | Depends on |
|---|---|---|---|
| 1 | First-install database errors | [#34](https://github.com/phiberoptik112/drawings_to_acoustics_processor/pull/34) | |
| 2 | Unpin PySide6 | [#35](https://github.com/phiberoptik112/drawings_to_acoustics_processor/pull/35) | |
| 3 | Follow the system light/dark theme | [#36](https://github.com/phiberoptik112/drawings_to_acoustics_processor/pull/36) | |
| 4 | Mouse wheel in the PDF viewer | [#37](https://github.com/phiberoptik112/drawings_to_acoustics_processor/pull/37) | |
| 5 | Component vs. duct placement | [#38](https://github.com/phiberoptik112/drawings_to_acoustics_processor/pull/38) | |
| 6 | Floors, and duct routes across pages | [#39](https://github.com/phiberoptik112/drawings_to_acoustics_processor/pull/39) | #38 |

Merged in this order, they combine without conflicts.

## What the review changed

- **Database errors.** Reading a file's block count fails on Windows, which broke opening the database a second time. Some columns were also missing from older databases. The fixes from the work-machine repo were not available here, so compare them with #34 before discarding them.
- **PySide6.** The floor is `>=6.9.1`. The pinned numpy needs Python 3.11 or later, so the setup scripts now ask for 3.11 to 3.13.
- **Component vs. duct.** `main` already had an on-canvas tool label. What was missing was a response to using the wrong tool. The Noise Src button also did nothing.
- **Cross-page routes.** Storing page numbers was not enough. Ducts drawn before a path existed were lost on every page change, and paths matched components by position without checking the page.
- **Shared floor model.** `DrawingPage` already existed and the adjacency engine already read it, so routes use it too. There is no second model.

## Check on Windows

None of this has been run on Windows yet.

1. Delete or rename the test database, start the app, close it, and start it again.
2. Switch Windows between light and dark while a drawing is open.
3. Scroll, Ctrl+scroll and Shift+scroll over a drawing with a mouse and a touchpad.
4. Draw the 7th-floor roof to basement route on the real drawing set, and compare its length with a hand takeoff.

## Later

These keep the focus on duct runs and are not started.

1. **One path per terminal.** A path takes in everything connected to it, so a trunk with several diffusers becomes one path. Risers make such trunks more common.
2. **Riser duct properties.** Copy size and lining from the duct that feeds the riser, and offer elbows at the top and bottom. A riser is currently straight 12x8 duct until edited.
3. **DOAS and RTU as component types.** Default airflows exist for both, but neither is in the component list.
4. **Vertical adjacency by elevation.** The engine compares a page with every other labeled page of the drawing. With elevations it can compare only the floors directly above and below.
5. **Wall types on drawings.** A wall type library (`WallType`) already exists. Let the user assign its types to the walls of a room on the drawing.
6. **Automated adjacency.** Depends on 4 and 5.
7. **Theme leftovers.** The Path Analysis panel and about 25 dialogs still use fixed colors.
