# Calculation Audit: code vs. published references

Date: 2026-12-15 · Branch audited: `main` @ `49544a5` (after the receiver-correction fix, PR #27)

Scope: every module in `src/calculations/` that affects a reported dB, dB(A), NC or RT60 value,
checked against the reference each module cites (ASHRAE Handbook HVAC Applications Ch. 48,
Reynolds & Bledsoe *Algorithms for HVAC Acoustics*, AHRI 880 / 885, ANSI S12.2).
Numbers below come from running the code. Items marked **verify** are cases where the
code disagrees with my recollection of the published table and I could not confirm it from
an online source; check them against the book before changing anything.

The errors run in **both directions**, so current path results can't be assumed to be on the
conservative side.

---

## High: changes reported results materially

### H1. Junction generated noise gets an extra +50 dB (FIXED on `fix/junction-noise-branch-division`)
`hvac_noise_engine.py` ~L563 (context-aware junction block, the live path) and ~L1430
(`_calculate_junction_effect`): `generated_noise = val + 50.0  # Offset to make values reasonable`.
No reference supports this. The Reynolds & Bledsoe calculator already returns sound power in dB re 10⁻¹² W.

| 10×8 branch, 400 cfm, off 24×12 main, 2000 cfm | 63 | 125 | 250 | 500 | 1k | 2k | 4k | 8k | dB(A) |
|---|---|---|---|---|---|---|---|---|---|
| Calculator Lw | 39 | 35 | 30 | 24 | 17 | 10 | 1 | – | 26 |
| Engine uses (+50) | 89 | 85 | 80 | 74 | 67 | 60 | 51 | 42 | 76 |

Example path: AHU (78/76/72/68/64/60/56/52), 30 ft of 24×12, one branch takeoff, 15 ft of 10×8, then the diffuser.
Adding the takeoff raises the terminal Lw at 63 Hz from 47 to 68 dB, and the overall level from 69.0 to 72.6 dB(A).
Elbows without vanes use the *same* calculator **without** the +50, so the two are inconsistent.

### H2. No branch power division at takeoffs (FIXED on `fix/junction-noise-branch-division`)
ASHRAE Ch. 48: the sound power entering a branch is ΔL = 10·log(A_branch / ΣA_downstream).
The code has no such term (grepped the whole repo). The engine already works out whether the path
"follows the branch" (`downstream_flow < upstream_flow`) but never applies the split.
Example above: 10×8 off 24×12 gives **−6.6 dB missing** at every takeoff. Noise downstream is overpredicted.

### H3. 1-inch lined rectangular duct only attenuates at 125 Hz
`rectangular_duct_calculations.py` `_initialize_1inch_lining_data` stores only the 125 Hz column of
ASHRAE Table 17. `get_1inch_lining_insertion_loss` returns 0 dB at 250 Hz through 8 kHz.
The engine uses it for every lining thickness ≤ 1.0 in.

| 12×12 × 20 ft | 63 | 125 | 250 | 500 | 1k | 2k | 4k | 8k |
|---|---|---|---|---|---|---|---|---|
| Unlined | 8 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| 1.0 in lining | 0 | **8** | **0** | **0** | **0** | **0** | **0** | **0** |
| 1.5 in or 2 in lining | 0 | 10 | 32 | 70 | 100 | 82 | 56 | 28 |

The most common lining thickness gets nearly no credit, so noise is overpredicted. A 0.5 in change
in lining thickness changes the result by up to 100 dB.

### H4. Rectangular lined attenuation has no upper limit
The circular lined calculator caps IL at 40 dB (structure-borne flanking, per ASHRAE). The rectangular
lined calculator has no cap: 20 ft of 2 in lined 12×12 gives **100 dB at 1 kHz**.
Long lined runs are credited with impossible attenuation, so noise is **underpredicted**.

### H5. Circular lined duct, 250 Hz coefficient F is almost certainly a typo
`circular_duct_calculations.py` Table 5.6, 250 Hz: `F = 2.681E-04`. Every other F is on the order of 1e-05 to 1e-06,
and with this value the IL *increases* steeply with diameter, the opposite of the trend in every other band:

| Diameter (1 in lining) | 8" | 12" | 18" | 24" | 36" | 48" | 60" |
|---|---|---|---|---|---|---|---|
| 250 Hz IL dB/ft (code) | 1.02 | 1.27 | 2.23 | 4.24 | **12.7** | **29.5** | **40** |
| with F = 2.681E-06 | 0.89 | 0.81 | 0.69 | 0.57 | 0.35 | 0.18 | 0.08 |
| 125 Hz / 500 Hz for comparison (36") | 0.08 / 1.02 | | | | | | |

Large lined round ducts are overcredited at 250 Hz, so noise is **underpredicted**. (**verify** against Table 5.6.)

### H6. Turning-vane elbow noise is computed as roughly zero
`elbow_turning_vane_generated_noise_calculations.py` (Eqs. 4.7–4.12). The module's README has the same text, so this
was carried over from the source markdown:
- **Eq. 4.8**: uses `Q / S²`. The pressure-loss coefficient is ΔP over velocity pressure, i.e. 15.9e6·ΔP / (Q/S)².
  For 2000 cfm in a 24×12 elbow at 0.2 in. w.g., the code gives C = 6360 where the expected value is 3.18.
- **Eq. 4.10**: `Uc = 0.0167 * (Q/60) / (BF*S)`. The 0.0167 factor *is* the cfm-to-cfs conversion, so the code
  divides by 60 twice.
- **Eq. 4.7**: `10·log(Uc) + 50·log(S)`. The exponents look swapped: aerodynamic noise scales with velocity⁵, and the
  sibling junction Eq. 4.14 from the same source uses `50·log(U) + 10·log(S)`. (**verify**)
- **Eq. 4.12**: `log10(St) ** 2.3` with St < 1 raises a negative number to a non-integer power, which gives NaN.

Result for the example above: code gives NaN, −16, −17, −20, −24, −31, −40, −52 dB. The corrected reading gives about 41/42/42/41/38/34/27/18 dB.
Vane-elbow regenerated noise is effectively never counted, so noise is **underpredicted** at high velocity.

### H7. Diffuser/terminal self-noise is never added
`_convert_path_data_to_elements` stores the terminal component's `noise_level` on the terminal element, but
`_calculate_terminal_effect` only applies ERL and ignores it. ASHRAE treats diffuser-generated noise as a source
that is combined with the duct-borne noise, and it often sets the room NC. As it stands, **noise is underpredicted**
for any path where the diffuser is the loudest element.

---

## Medium

### M1. dB(A)-only sources get a spectrum about 8 dB too loud
`acoustic_utilities.SpectrumProcessor.estimate_spectrum_from_dba` adds the shape `[0,−2,−1,0,+1,+2,+1,−1]`
to the dB(A) value. The A-weighted sum of that spectrum is **dB(A) + 7.9**: a 50 dB(A) source becomes 57.9 dB(A).
The engine uses it whenever a source has no octave-band data (`hvac_noise_engine.py` ~L261).
`HVACNoiseEngine.estimate_octave_bands_from_dba(..., 'typical_hvac')` already exists and round-trips exactly (50 gives 50.0).

### M2. Unlined rectangular duct only attenuates at 63 Hz
ASHRAE Table 16 gives dB/ft at 63, 125, 250 and >250 Hz. The code stores and applies only 63 Hz.
Example: 30 ft of 12×12 misses about 6 dB at 125 Hz and 3 dB at 250 Hz. Interpolation at the extremes is inverted:
P/A below 0.7 (ducts larger than 72×72) gets the *largest* value, and P/A above 8 gets the smallest. A few 63 Hz values
(12×12 0.4, 24×24 0.3, 48×48 0.2) differ from my recollection of the table (0.35, 0.25, 0.15) (**verify**).

### M3. Equipment in the plenum: free-field distance loss applied to sound power
`radiated_noise_calculator.calculate_in_plenum` subtracts `20·log10(plenum_height)` from **Lw**, then applies
ceiling attenuation and the Schultz correction. 20·log r converts power to free-field *pressure*. It does not reduce
sound power, and no ASHRAE or AHRI 885 method uses it here. A 3 ft plenum gives −9.5 dB, so noise is underpredicted.

### M4. Ceiling attenuation values may already include the room effect (**verify**)
`CEILING_ATTENUATION['mineral_fiber_lay_in'] = [18,19,20,26,31,36]`, labeled "AHRI 885 Appendix E".
If these are the Appendix E *total* Lw→Lp radiated attenuations (which include the ceiling/space effect), applying
the Schultz correction afterwards double-counts the room. Compare with AHRI 885 / ASHRAE Ch. 48 Table D14
("Uncorrected Ceiling/Space Effect").

### M5. A default silencer is assumed without saying so
When no product is selected, `_calculate_silencer_effect` uses IL `[10,14,20,26,30,28,22,15]` without a warning.
Self-noise is a fixed placeholder `[0,0,0,5,8,10,8,5]` above 3000 cfm. Both should at least produce a path warning.

---

## Low

- **L1. Radiused elbows (Table 23)**: the code has 0/1/6/11 dB. My recollection is 0/1/2/3 (**verify**). The engine doesn't use radiused elbows today.
- **L2. STC→TL** offsets `[−12,−6,0,+3,+4,+3]` approximate the STC contour (about −16,−7,0,+3,+4,+4). They're labeled as approximate, which is fine for a screening estimate.
- **L3. Flex duct** shorter than 3 ft is clamped to the 3 ft row, which overstates IL for short connectors. Longer than 12 ft is clamped to 12 ft, which is conservative.
- **L4. RT60** has no air absorption term (4mV). It matters at 2–4 kHz in rooms above about 50,000 ft³.
- **L5. Junction calculator constants** `10·log(f/41)` and `RD/0.13` match the module's README, but I couldn't confirm them against the published Reynolds & Bledsoe text.
- **L6. `attenuation_dba`** is the A-weighted sum of an *attenuation* spectrum. It has no physical meaning and is display only.
- The elbow insertion loss is computed twice in `_calculate_elbow_effect`. This is harmless.

---

## Checked and correct

- NC curves (ANSI S12.2) and the NC rating rule, in all 4 copies
- Octave-band A-weighting, in all 7 copies
- Logarithmic level summation; per-band attenuation clamped at 0
- Sabine `0.049·V/A` and Eyring `0.049·V / (−S·ln(1−ᾱ))` (I-P); NRC used when no band is given
- Surface areas: wall area = perimeter × height; volume = floor × height
- End reflection loss: the Table 28 (flush) values and the AHRI 880 equation (a1 = 0.7 flush or 1.0 free, a2 = 2)
- Flex duct insertion loss, ASHRAE Table 25 (spot-checked 4", 6", 8", 12")
- Square elbows with and without vanes, Tables 22 and 24 (lined value for vanes at fw > 15 is worth a glance)
- 2-inch rectangular lining, Table 18 (spot-checked)
- Unlined circular duct, Table 5.5
- Receiver room correction, Schultz Eqs. 27/28/29 (fixed in PR #27)

## Suggested fix order
1. H1 (+50 offset) and H2 (branch division): small changes that move every path with a takeoff.
2. H3 and H4 (full Table 17 spectrum, 40 dB cap on rectangular lined), and H5 (one coefficient).
3. H7 (diffuser self-noise) and M1 (use the round-tripping dB(A) estimate).
4. H6 (turning vanes): re-derive from the book.
5. M2–M5 and the Low items.

Each fix should come with a hand-check test, the way `tests/test_receiver_correction.py` does it.

---

# Part 2: drawn path → saved records → calculation

This part traces a path from the drawing to the engine:
`DrawingInterface.create_hvac_path_from_drawing` → `HVACPathDialog.save_path` →
`HVACPathCalculator.create_hvac_path_from_drawing` (DB rows) → `_build_path_data_within_session` /
`_build_segment_data` → `HVACNoiseEngine._convert_path_data_to_elements` → `calculate_path_noise`.

## P1. Elbow and tee components the user places are never calculated (High)
`_determine_element_type` returns `'duct'` for any segment with a length or duct size, "regardless of fitting_type".
Every drawn segment has a length, so a segment whose end component is an elbow or tee becomes a plain duct.
`_calculate_fitting_effect_for_duct` exists but is never called. Shown with the engine's own converter:

```
segments tagged: None, 'elbow', 'tee_junction', 'branch_takeoff_90' (no explicit takeoff sizes)
elements built:  duct,  duct,    duct,           duct
```

Only a `branch_takeoff_90` component whose **branch size was entered in the component dialog** gets a junction element
(injected before the duct). Elbow insertion loss (Tables 22/24), elbow regenerated noise and tee/X-junction noise
never reach the result. The H1/H2 junction fix therefore only takes effect for takeoffs with entered sizes.

## P2. Flows the user enters are overwritten (High) (FIXED on `fix/junction-noise-branch-division`)
`_build_segments_with_flow_propagation`:
- Segment 1 always gets the source CFM, whatever was saved on it.
- Every later segment keeps its saved flow **only if it is within 50–150% of the previous segment**. Otherwise it is
  replaced by `previous × 0.8^index`, a made-up "20% per segment" reduction.

A 2000 cfm main feeding a 400 cfm branch fails the 50% test, so the branch is recalculated as 1600 cfm (index 1),
or 1024 cfm at index 2. Flow drives duct velocity, junction regenerated noise, and now the flow-based branch division,
so the user's numbers are replaced by invented ones exactly where they matter most.

## P3. The library source unit's id is saved in the component-id column (High) (FIXED on `fix/junction-noise-branch-division`)
`HVACPathDialog.select_primary_source_from_library` does `db_path.primary_source_id = unit.id` (a **MechanicalUnit** id),
but `HVACPath.primary_source_id` is a foreign key to **hvac_components**. SQLite doesn't enforce the key, so on the
next calculation `hvac_path.primary_source` loads whichever HVACComponent has that number: possibly a component from
another path or project, or none at all. Its noise level, CFM and type then become the path source, and
`order_segments_for_path` starts ordering from it. The MechanicalUnit lookup by `primary_source_id` only runs when
`primary_source` is None. (Confirmed in code; not reproduced against a real project database.)

## P4. "Create HVAC Path" takes every element on the page (Medium)
`DrawingInterface.create_hvac_path_from_drawing` sends `drawing_overlay.get_elements_data()`, which is **all**
components and segments on the overlay, to the dialog. On save, `create_hvac_path_from_drawing` uses
`self.drawing_components` (the full overlay list), not the dialog's list. Consequences:
- Two paths drawn on one page are saved as one path.
- The source is `components[0]` and the terminal is `components[-1]` in **placement order**, not the duct
  connectivity. Placing a diffuser first makes the diffuser the "source".
- New HVACComponent rows are created on every save, even for components that already exist (one cause of the
  duplicates in the path-duplicate notes).

## P5. Drawn properties are replaced by defaults on creation (Medium)
On creation every segment gets `duct_shape='rectangular'`, `duct_type='sheet_metal'` and no lining. Duct size falls
back to `DEFAULT_DUCT_WIDTH/HEIGHT_IN`, and flow is set to the *from* component's CFM (or a type default). Component
noise falls back to `DEFAULT_COMPONENT_NOISE_LEVELS`. None of this is flagged in the result, so an unedited path
calculates with placeholder ducts that look like real data.

## P6. Fragile matching by exact position (Low)
Segments are tied to components by **exact float equality** of x, y and type
(`create_hvac_path_from_drawing`). After save, overlay re-registration uses a 5 px tolerance. A component nudged by
a fraction of a pixel, or a zoom/scale round-off, leaves a segment unconnected, and it is silently dropped from the
path.

## P7. Smaller items
- `source_cfm` is only defined when `hvac_path.primary_source` is set. In the other branch, the flow-propagation call
  raises NameError and the builder falls back to its simpler path.
- Diffuser self-noise is stored on the terminal element but ignored (see H7).
- Not checked here: scale calibration (`pixels_to_real`) per page and zoom level. The CLAUDE.md lists scale
  persistence as a known issue, and it feeds every segment length.

## Suggested order for Part 2
1. P2 (stop overwriting entered flows: use saved segment flows, warn on non-conservation) and P3 (store the unit
   id in its own field, or resolve it as a unit). Both are small.
2. P1 (build elbow/junction elements from the fitting tag or the end component, in addition to the duct element).
3. P4 and P5 (create paths from the connected chain the user picked, reuse existing components, flag defaults).
