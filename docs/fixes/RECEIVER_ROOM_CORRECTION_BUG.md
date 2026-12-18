# Bug: Headline NC is calculated from terminal sound power (Lw), not room sound pressure (Lp)

**Branch / commit checked:** `noise_proximity_detection` @ `7ced40b` (Dec 10, 2026)
**Severity:** High for client deliverables. Every NC shown on the main screens, saved to the database and exported to the HVAC Paths, NC Analysis and Project Summary sheets reads high: 5 to 20 NC points high, or 6 to 21 dB(A).
**Area:** `src/calculations/hvac_noise_engine.py`, `hvac_path_calculator.py`, `space_noise_service.py`. The correction logic is also duplicated in 4 other files.

---

## Summary

The ASHRAE receiver-room correction (Schultz method, ASHRAE Handbook, HVAC Applications 2015, Ch. 48, Eq. 26 to 29, Tables 35 to 38) is implemented in `ReceiverRoomSoundCorrection`. The main engine never calls it. `HVACNoiseEngine.__init__` creates `self.room_calc` (line 163), but nothing ever uses it. `calculate_path_noise()` rates NC directly on the **sound power spectrum at the terminal** (line 730), and that number is stored as the path's NC.

NC criteria apply to **sound pressure in the occupied room**. Skipping the Lw to Lp step means every engine NC is overstated. The overstatement grows with room volume and listener distance.

Only four places apply the correction, each with its own copy of the logic and with different results.

## Where it goes wrong

| Location | What happens |
| --- | --- |
| `hvac_noise_engine.py:163` | `self.room_calc = ReceiverRoomSoundCorrection()` is created but never used. |
| `hvac_noise_engine.py:730` | `nc_rating = self._calculate_nc_rating(current_spectrum)`, where `current_spectrum` is the terminal **Lw**. |
| `hvac_noise_engine.py:1543-1550` | The terminal step only flags `room_correction_available`. The flag is never acted on, and `room_absorption` (sabins) isn't an input to the Schultz equations anyway. |
| `hvac_path_calculator.py:438-439` | Saves the uncorrected value: `hvac_path.calculated_nc = calc_results['nc_rating']`. |
| `space_noise_service.py:~113` | `_calculate_path_spectrum()` adds the duct path's **Lw** to radiated-noise contributions that are already **Lp** (`receiver_lp_spectrum`, lines 198 and 290). This mixes two different quantities in one energy sum, so the space NC is wrong whenever both are present. |

### Consumers showing the uncorrected value

`HVACPath.calculated_nc` and `SpaceNoiseService` feed:

- the drawing interface path tooltip and info panel (`drawing_interface.py` 2493, 3785, 4377)
- the HVAC management widget (`hvac_management_widget.py` 492, 581)
- the results dashboard and its compliance issue list (`results_widget.py` 438 to 814)
- the space edit dialog path list (`space_edit_dialog.py` 1725)
- the path dialog summary (`hvac_path_dialog.py` 1986)
- Excel: **Project Summary**, **HVAC Paths** and **NC Analysis** (`excel_exporter.py` 206, 378, 509)
- `Space.get_mechanical_noise_status()` through `SpaceNoiseService`

### Places that do apply the correction, inconsistently

| File | Method choice | 8 kHz band | Missing inputs |
| --- | --- | --- | --- |
| `ui/widgets/path_analysis_panel.py:562` (`_apply_receiver_room_correction`) | Always Eq. 27, even above 15,000 ft³ | Padded with 0.0 dB | Distance defaults to 10 ft without telling the user |
| `ui/dialogs/hvac_receiver_dialog.py:~386` | Always Eq. 27 (or Eq. 29 if distributed) | Padded with 0.0 dB | Distance defaults to 10 ft |
| `calculations/adjacency_engine.py:800` (`_compute_shultz`) | `auto`: Eq. 27 below 15,000 ft³, Eq. 28 above | 4 kHz minus 3 dB | Volume defaults to 1,000 ft³ |
| `calculations/radiated_noise_calculator.py:490` (`_apply_shultz_correction`) | Its own wrapper | Its own handling | Its own defaults |

The **LEED - Background Noise** sheet is correct only because it reads the latest saved receiver-dialog result (`excel_exporter.py` ~815). It is blank for any space where nobody opened that dialog and saved.

### Secondary problems found along the way

1. **Eq. 27 forced above 15,000 ft³.** Table 35 stops at 15,000 ft³, and `_interpolate_table_35` clamps to that row. For the loud spectrum below at 20 ft, forcing Eq. 27 gives NC 35 where Eq. 28 gives NC 30, at 15,000, 30,000 and 100,000 ft³ alike.
2. **No upper bound.** Eq. 28 is valid only to 150,000 ft³. Nothing warns above that.
3. **Band count mismatch.** The engine works in 8 bands (63 Hz to 8 kHz). `calculate_octave_band_spectrum()` accepts exactly 7 (63 Hz to 4 kHz). Every caller slices and pads in its own way.
4. **Misleading comments.** `_initialize_table_35_data` and `_initialize_table_36_data` say "Equation (26)" in the inline comment and "Equation (27)" in the docstring. Tables 35 and 36 belong to Eq. 27.

## How big the error is

The repo's own calculators were run on two terminal spectra. NC values are on the engine's 5-point grid.

- Quiet diffuser Lw: 52 / 50 / 46 / 42 / 38 / 34 / 30 / 26 dB
- Loud VAV branch Lw: 66 / 63 / 58 / 53 / 48 / 43 / 38 / 33 dB

| Room | Volume (ft³) | Distance (ft) | Equation | Quiet: NC shown today | Quiet: NC corrected | Loud: NC shown today | Loud: NC corrected | dB(A) overstatement |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Small office | 1,500 | 5 | 27 | 40 | 35 | 50 | 45 | 6 |
| Conference room | 4,000 | 10 | 27 | 40 | 25 | 50 | 40 | 11 |
| Classroom | 9,000 | 12 | 27 | 40 | 25 | 50 | 40 | 13 |
| Large room | 30,000 | 20 | 28 | 40 | 15 | 50 | 30 | 21 |

The error always reads high, which is the conservative direction. It still matters: it would flag rooms that actually pass, push extra silencers or lining onto the mechanical engineer, and fail LEED screens that should pass.

## Proposed fix

### 1. One shared correction function

Add `src/calculations/receiver_correction.py`. It becomes the only code that converts terminal Lw to room Lp.

```python
@dataclass
class ReceiverRoomParams:
    volume_ft3: float
    distance_ft: Optional[float]                 # single-source methods
    method: str = "single"                       # "single" | "distributed"
    ceiling_height_ft: Optional[float] = None    # distributed (Eq. 29)
    floor_area_per_diffuser_ft2: Optional[float] = None

@dataclass
class ReceiverCorrectionResult:
    applied: bool
    equation: Optional[str]                      # "eq27" | "eq28" | "eq29"
    lp_spectrum: List[float]                     # 8 bands, 63 Hz to 8 kHz
    lp_dba: float
    nc_rating: int
    warnings: List[str]

def apply_receiver_correction(lw_spectrum_8, params) -> ReceiverCorrectionResult: ...
```

Rules:

- **Choose the equation from the volume, never from the caller.** Use Eq. 27 below 15,000 ft³, Eq. 28 from 15,000 to 150,000 ft³, and Eq. 28 with a warning above 150,000 ft³. Use Eq. 29 when `method == "distributed"`.
- **Handle the 8 kHz band one way everywhere.** Apply the 4 kHz correction to it: `Lp_8k = Lw_8k + (Lp_4k - Lw_4k)`. That replaces both the 0 dB pad and the 4 kHz minus 3 dB rule.
- **No silent defaults.** If the volume is missing, or the distance is missing for a single source, return `applied=False` with a warning. Don't substitute 10 ft or 1,000 ft³. Callers then show that the NC is uncorrected.
- **Keep the existing calculator for the per-band math.** Fix its Table 35 and 36 comments while you're in the file.

### 2. Wire it into the engine

- Add `receiver: Optional[ReceiverRoomParams] = None` to `HVACNoiseEngine.calculate_path_noise()`. After the terminal element, call `apply_receiver_correction()` when `receiver` is given.
- Extend `PathResult` with:
  - `terminal_lw_spectrum`, `terminal_lw_dba`, `terminal_lw_nc` (what is calculated today, kept for reference)
  - `receiver_lp_spectrum`, `receiver_lp_dba`, `receiver_correction_applied`, `receiver_equation`
- Make **`nc_rating` the room NC (from Lp) whenever the correction was applied**. Otherwise it stays the Lw-based value, plus a warning that says `"NC based on terminal sound power: receiver room data missing"`.
- Remove the unused `self.room_calc` and the `room_correction_available` metadata in `_calculate_terminal_effect`.

This picks the "wire it into the engine" option over "keep it separate and relabel". The engine is where every consumer gets its NC, so fixing it there fixes all of them at once.

### 3. Pass room data in and save what was used

- In `hvac_path_calculator.py`, build `ReceiverRoomParams` from `path.target_space`: volume, or floor area times ceiling height, plus ceiling height and diffuser count. Take `receiver_distance_ft` and `receiver_method` from the `HVACPath`. Pass the result to the engine.
- Save `calculated_nc` as the corrected room NC. Add a migration with two new `HVACPath` columns:
  - `nc_basis` (`'Lp'` or `'Lw'`)
  - `terminal_lw_nc` (float)
- Show `nc_basis` wherever NC is displayed, for example `NC-35` or `NC-40 (uncorrected)`.

### 4. Make the space total consistent

Change `SpaceNoiseService._calculate_path_spectrum()` to return the receiver **Lp** spectrum. The duct-borne and radiated contributions then add up as the same quantity. If a path has no room data, leave it out of the total and add a warning, instead of mixing in Lw.

### 5. Remove the duplicate code

Change these four to call `apply_receiver_correction()` and delete their own slicing, padding and equation choice:

- `path_analysis_panel._apply_receiver_room_correction`
- `hvac_receiver_dialog`, for both the path rows and the in-space sources
- `adjacency_engine._compute_shultz`
- `radiated_noise_calculator._apply_shultz_correction`

Once the engine returns corrected results, the panel can read them straight from the result.

### 6. Re-save existing projects

Add a "Recalculate all paths" step, or run it on project open when `nc_basis` is null, so stored `calculated_nc` values are refreshed.

## Tests to add

- **Equation checks against ASHRAE, worked by hand.**
  - Eq. 27: Lw 50 dB at 500 Hz, V = 4,000 ft³, r = 10 ft, so A = -1 and B = 10, giving Lp = 39 dB.
  - Repeat at one Eq. 28 point and one Eq. 29 point.
- **Equation selection.** V = 14,999, 15,000, 150,000 and 150,001 ft³ choose Eq. 27, Eq. 28, Eq. 28 and Eq. 28 with a warning.
- **8 kHz rule.** The Lp change at 8 kHz equals the Lp change at 4 kHz.
- **Missing inputs.** Volume 0 or None, or distance None, give `applied=False` with a warning and no default distance.
- **Engine regression.** With `receiver=None`, `PathResult` matches today's output band for band, with `nc_basis='Lw'`.
- **Same answer everywhere.** For one path and one room, the engine, path analysis panel, receiver dialog and adjacency engine report the same NC and Lp spectrum.
- **Space total.** For a space with one duct path and one radiated source, the `SpaceNoiseService` total equals the energy sum of the two Lp spectra.
- **Saved values.** After `hvac_path_calculator` runs, `HVACPath.calculated_nc` equals the corrected NC and `nc_basis == 'Lp'`.
- **Back-test.** Rerun at least one completed project and compare room NCs with the signed-off spreadsheet values. This is the first step of the pilot.

## Acceptance criteria

1. Every screen and export shows the same NC for a given path and room, matching the receiver dialog for the same inputs.
2. The NC Analysis, HVAC Paths and Project Summary sheets use the corrected NC.
3. A path with no room data shows its NC as uncorrected. It is never silently corrected with default values.
4. The 4 duplicate correction blocks are gone and every caller uses `apply_receiver_correction()`.
5. Every new test passes, and the existing edge-case suites still pass.

## Out of scope, noted for later

- The Schultz equations assume typical furnished rooms, as their source data does. Very dead or very live rooms may need a check against the room's actual absorption from the RT60 model, using the classic `Lp = Lw + 10 log(Q/4πr² + 4/R)` as a cross-check.
- Several calculator modules import seaborn and call `plt.style.use()` when they load. That slows startup and breaks imports wherever seaborn isn't installed. It is a separate cleanup.
