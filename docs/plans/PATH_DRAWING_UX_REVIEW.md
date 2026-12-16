# HVAC Path Drawing — UX Review & Proposed Workflow

*Review date: 2026-12-15 · Branch: `drawing_ux_fixing`*

## TL;DR

The workflow feels rough for three main reasons:

1. **No explicit "path session".** Nothing you draw belongs to a path. Membership gets guessed at save time: a BFS walk from one list item, or (Tools menu) *every* component and segment on the sheet. It is then matched back to overlay objects by x/y position. This is also a likely root cause of the duplicate and visibility bugs.
2. **No feedback before you commit.** The overlay never turns on mouse tracking. That means no ghost of the component under the cursor, no highlight on the snap target, and no cursor change per tool. You learn whether a duct connected only when the dialog drops it.
3. **Every element looks the same.** Draft, saved, unconnected and other-path elements all draw as grey dots and orange lines.

The fix is a **Path Builder** mode with a visible draft path, plus live snap and validation feedback. Below: what's wrong now (with file references), the proposed flow, and a phased plan. Phase 1 is a set of small, low-risk changes.

---

## 1. How it works today

```
Toolbar: [Rectangle*] [Component] [Segment] [Polygon] [Edit] [Measure] | Save | Clear
Left panel: Drawing Mode label · Component Type combo (only when Component tool) ·
            Scale · Saved Spaces · "Path Element List" [🏠 New Space][🔀 New Path][Delete] ·
            Saved Paths [Refresh][Show All][Hide All] [➕ New Path]
```

The typical path today:
1. Click **Component**, pick a type in the left-panel combo, then click on the drawing. The component appears on mouse release.
2. Repeat for each component, changing the combo each time the type changes.
3. Click **Segment**, then *drag* from one component to another. Each drag makes one segment. Snapping happens only on release.
4. Select **one** item in the Path Element List and click **🔀 New Path**. The code BFS-walks the whole drawing from that item (`create_path_from_component`, `drawing_interface.py:1756`), filters segments with "either endpoint matches" plus an x/y-equality fallback (`drawing_interface.py:1922`), and opens `HVACPathDialog`.
5. The dialog converts the drawing dicts into stand-in objects and **silently skips any segment with no connected component** (`hvac_path_dialog.py:216`). On save, `on_path_saved` re-registers overlay elements by matching positions.

## 2. Problems found

### Feedback and affordance

| # | Issue | Where |
|---|---|---|
| F1 | Overlay never calls `setMouseTracking(True)`. Move events arrive only while a button is held, so there's no hover preview. The hover → analysis-panel highlight (`_handle_hover_detection`) never fires from the drawing side. | `drawing_overlay.py:442` |
| F2 | Overlay has no focus policy, so `keyPressEvent` (Escape to cancel) never receives keys. | `drawing_overlay.py:518` |
| F3 | Component tool: the nice per-type preview shapes in `ComponentTool.draw_preview` are visible only between press and release, so you effectively never see them. | `drawing_tools.py:200` |
| F4 | Segment tool: `to_component` is resolved only in `finish()`, so the green "connected" ring never shows on the *target* while dragging. The 20 px yellow circle follows the cursor but doesn't say whether anything is inside it. | `drawing_tools.py:416`, `:553` |
| F5 | A segment that misses a component is created anyway with `from/to = None`, with no warning, and is later dropped by the path dialog. | `drawing_tools.py:480`, `hvac_path_dialog.py:216` |
| F6 | No cursor change per tool. The only mode indicator is a small label in the left panel, far from the canvas. | `drawing_interface.py:263` |

### Visual language

| # | Issue | Where |
|---|---|---|
| V1 | All components render as the same 8 px circle. Only fan, grille, branch and elbow get colors, so AHU, VAV, diffuser, silencer and so on are all the same grey. The label is the raw key (`vav`). | `drawing_overlay.py:1300-1340` |
| V2 | Draft, saved, other-path and unconnected elements look identical (orange line, grey dot). There's no way to see "what will go into this path". | `draw_components` / `draw_segments` |
| V3 | Segment labels show length only, not order or direction (source → terminal). | `drawing_overlay.py:1415` |

### Workflow and model

| # | Issue | Where |
|---|---|---|
| W1 | **Two different "New Path" buttons.** `🔀 New Path` creates a path from the selected list item. `➕ New Path` clears the draft and resets. A third entry, Tools → *Create HVAC Path*, uses **every** element on the drawing. | `drawing_interface.py:390`, `:430`, `:192` |
| W2 | Path membership is inferred, not recorded. BFS, "either endpoint" filtering and position-based re-matching (`±5 px`, `drawing_interface.py:2421`) all exist because elements carry no draft-path ID. | `drawing_interface.py:1814-1960`, `:2400-2430` |
| W3 | Rectangle is the default tool (`drawing_tools.py:814`), and drawing a rectangle auto-opens the Space dialog. A stray drag right after opening a drawing pops a modal. | `drawing_interface.py:776` |
| W4 | Switching to Rectangle or Polygon **clears the Path Element List**. You lose track of an in-progress path if you stop to draw a room. | `drawing_interface.py:676` |
| W5 | One click on a Saved Path silently enters "editing" mode. After that, **every** new component or segment raises a modal *"Add to Existing Path?"*. Choosing *Yes* only adds it to the list; nothing is persisted (`# For now, add to the list`). | `drawing_interface.py:787-808`, `:847`, `:4714` |
| W6 | Canvas selection in Edit mode (`_selected_components/_selected_segments`) isn't linked to the element list or to path creation. You can box-select a run but can't make a path from that selection. | `drawing_overlay.py:1671` |
| W7 | Segment hit-testing uses the bounding box, not distance to the line. A diagonal duct grabs clicks anywhere in its rectangle. Component hit-testing is first-match, not nearest. | `drawing_overlay.py:1772-1795` |
| W8 | Component type lives in a combo that appears only when the Component tool is active. Changing type means going back to the left panel each time. | `drawing_interface.py:279` |

---

## 3. Proposed workflow: "Path Builder"

### 3.1 Split modes at the top level

```
[ Spaces | HVAC ]   ← segmented control on the toolbar
Spaces tools: Select · Rectangle · Polygon · Measure
HVAC tools:   Select · Component · Duct · Measure
```

- The default tool on open is **Select**.
- Space tools never touch the path draft, which fixes W3 and W4.

### 3.2 An explicit draft path

**Start New Path** (one button, replacing both W1 buttons) creates a draft:

```
┌────────────────────────────────────────────────────────────────────┐
│ ● Building: "Path 4 – VAV-2 to Rm 204"  3 components · 2 ducts      │
│   ⚠ Duct 2 end not connected        [Finish & Save…] [Cancel draft] │
└────────────────────────────────────────────────────────────────────┘
```

- A colored banner pinned over the canvas shows the draft name, live counts, the top validation issue, and Finish/Cancel.
- Every component or duct created while the draft is active gets a `draft_path_id` stamp in `DrawingOverlay.handle_element_created`. **Membership is recorded, not inferred.** The BFS and position-matching code goes away. This matters for the persistence bugs too, because the save step can register exactly the objects it was handed.
- **Finish & Save…** opens `HVACPathDialog` with exactly the draft's elements. It is disabled, with a tooltip giving the reason, until the draft is valid (below).
- **Cancel draft** removes the draft's elements after a confirm.
- **Edit path** (context menu or double-click on a saved path) reopens that path as the draft. New elements join it directly, with no per-element modal (fixes W5). The banner reads *"Editing: Path 2"*.
- A single click on a saved path only **selects and highlights** it. It doesn't change modes.

### 3.3 Duct tool: click-to-click polyline, with connections enforced

Replace drag-one-segment with routing that follows how you trace ductwork on a plan:

1. **Click on a component (or a duct endpoint) to start.** Starting in empty space is refused, with a status hint: *"Start a duct on a component or duct end"*.
2. **Each further click** adds a vertex. Clicking empty space adds a bend, which can optionally auto-insert an elbow fitting on that segment. Clicking a component ends the run there.
3. **Double-click, Enter or Esc** finishes. **Backspace** removes the last vertex.
4. **While routing, press a component hotkey (1–9) to drop that component at the cursor** and continue from it. A whole run (AHU → silencer → VAV → diffuser) then takes one tool and no left-panel trips.

Live feedback the whole time:
- A rubber-band line from the last vertex to the cursor, labeled with **real length** (`14'-6"`) instead of px.
- **Snap ring:** a green filled ring on the candidate component or endpoint within the snap radius, plus a pointing-hand cursor. Nothing in range shows a plain crosshair.
- Axis lock (horizontal or vertical) shown as a faint guide line. Hold Shift to free-angle.

### 3.4 Component palette

Replace the combo with a dockable palette strip: icon + name buttons, grouped as **Sources** (AHU, fan), **Inline** (silencer, damper, coil), **Terminals** (diffuser, grille) and **Fittings** (elbow, branch), with number-key shortcuts.

- Picking a palette item arms the Component tool, and the choice stays armed for repeated placement.
- A **ghost glyph follows the cursor** (needs F1). When the ghost is within snap range of a loose duct end, show a link preview, since `attach_component_to_nearby_segments` already exists.

### 3.5 Visual states (one shared renderer)

Move glyph drawing into one function used by both the tool preview and `draw_components`, so what you place is what you see.

| State | Component | Duct |
|---|---|---|
| Draft (current path) | Solid fill, accent blue outline | Solid blue 3 px, order badge ①②③ |
| Saved path (visible) | Path color, muted | Path color 2 px |
| Not in any path | Grey, dashed outline | Grey dashed |
| Problem | Red outline + ⚠ dot | Red dashed + red dot at the loose end |
| Hover / snap target | Green ring | Endpoint green ring |
| Selected | Cyan ring (as today) | Cyan (as today) |

Glyphs by category: **square** for sources, **diamond** for inline, **circle with ×** for terminals, and the existing **L and T** shapes for fittings. Labels use the component's display name (`VAV-2`), not the raw key.

### 3.6 Path panel becomes an ordered chain with live validation

Turn "Path Element List" into the draft's **ordered chain**, built from connectivity:

```
① AHU-1  (source)
   └─ Duct 1 · 24'-0" · 24×12
② SIL-1
   └─ Duct 2 · 12'-6"   ⚠ end not connected
③ VAV-2
   …
```

- Hovering a row highlights it on the canvas, and clicking a row selects it there. This is the selection sync W6 is missing.
- **Validation rules** (they drive the banner and the Finish button):
  - At least 2 components.
  - One contiguous chain.
  - Exactly one source at the start and a terminal at the end.
  - No floating duct ends.
  - Scale is set.
- **Create Path from Selection:** box-select on the canvas in Select mode, then turn exactly that selection into a draft.

### 3.7 Keyboard

`V` Select · `C` Component · `D` Duct · `R` Rectangle · `1–9` component type · `Esc` cancel current gesture · `Enter` finish duct run · `Ctrl+Enter` Finish & Save path · `Del` delete selection · `Ctrl+Z` undo last element (later phase).

---

## 4. Phased plan

### Phase 1: quick wins (small, low risk, no model changes)
1. In `DrawingOverlay.__init__`, call `setMouseTracking(True)` and `setFocusPolicy(Qt.StrongFocus)`. Add `DrawingTool.hover(point)` and call it from `mouseMoveEvent` when no button is down. *(F1, F2)*
2. Draw the component ghost on hover. *(F3)*
3. `SegmentTool.update()`: resolve the snap candidate continuously and draw the target ring. *(F4)*
4. On finishing an unconnected segment, show a status-bar warning and draw its loose end red. *(F5)*
5. Set the cursor per tool. Show the active tool name in a corner badge on the canvas. *(F6)*
6. Rename: `➕ New Path` becomes **Start New Path**, `🔀 New Path` becomes **Create Path from Selected…**, and Tools → *Create HVAC Path* becomes **Create Path from All Elements…**. *(W1)*
7. Default tool **Select**. Stop clearing the element list when switching to Rectangle or Polygon. *(W3, W4)*
8. Use point-to-segment distance for segment hit-testing, and the nearest component for component hit-testing. *(W7)*
9. Share one per-type glyph and color mapping between preview and render. *(V1)*

### Phase 2: draft path model
- Add `draft_path_id` stamping, the banner, the Finish/Cancel/Edit flows, and validation.
- Replace the per-element modal (W5).
- Feed `HVACPathDialog` exactly the draft elements. Retire the BFS and position re-matching in the save path.

### Phase 3: routing and palette
- Polyline Duct tool, palette with hotkeys, drop-a-component-while-routing.
- Ordered chain panel with two-way canvas sync.
- Undo stack.

## 5. Notes

- Phase 2 overlaps with the duplicate and visibility issues in `HVAC_PATH_ISSUES_ANALYSIS_2025.md`. With membership recorded at creation, `on_path_saved` can register the exact overlay objects, so position matching isn't needed.
- `draw_components` and `draw_segments` write to `.cursor/debug.log` with a hard-coded absolute path on **every paint**. That's worth removing or gating behind a flag before UX work: it costs time on every repaint and will break on any other machine.
