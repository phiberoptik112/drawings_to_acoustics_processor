"""
Receiver room correction: the single place that converts terminal sound power
(Lw) into sound pressure (Lp) in the occupied room.

NC criteria apply to sound pressure in the room, so every NC that is reported
for a room must come through ``apply_receiver_correction``.

Method: Schultz, ASHRAE Handbook, HVAC Applications 2015, Ch. 48
    Eq. 27  Lp = Lw + A - B          single source, V < 15,000 ft^3   (Tables 35, 36)
    Eq. 28  Lp = Lw - C - 5          single source, 15,000 to 150,000 ft^3 (Table 37)
    Eq. 29  Lp(5) = Lw(s) - D        distributed ceiling array        (Table 38)

Rules (see docs/fixes/RECEIVER_ROOM_CORRECTION_BUG.md):
  * The equation is chosen from the room volume, never by the caller.
  * The 8 kHz band receives the same correction as the 4 kHz band.
  * No silent defaults: missing inputs give ``applied=False`` and a warning.
"""

from dataclasses import dataclass, field
from typing import List, Optional

from .acoustic_utilities import SpectrumProcessor

NUM_BANDS = 8  # 63 Hz to 8 kHz
EQ27_MAX_VOLUME_FT3 = 15000.0
EQ28_MAX_VOLUME_FT3 = 150000.0

UNCORRECTED_WARNING = "NC based on terminal sound power: receiver room data missing"

# Table ranges in the ASHRAE data, used only to warn when a value is clamped.
_TABLE_36_DISTANCE_RANGE = (3.0, 20.0)
_TABLE_37_DISTANCE_RANGE = (3.0, 32.0)
_TABLE_38_HEIGHT_RANGES = ((8.0, 9.0), (10.0, 12.0), (14.0, 16.0))
_TABLE_38_AREA_RANGES = ((100.0, 150.0), (200.0, 250.0))


@dataclass
class ReceiverRoomParams:
    """Room data needed to convert terminal Lw to room Lp."""
    volume_ft3: Optional[float]
    distance_ft: Optional[float]                  # single-source methods
    method: str = "single"                        # "single" | "distributed"
    ceiling_height_ft: Optional[float] = None     # distributed (Eq. 29)
    floor_area_per_diffuser_ft2: Optional[float] = None
    notes: List[str] = field(default_factory=list)  # assumptions made while building params


@dataclass
class ReceiverCorrectionResult:
    applied: bool
    equation: Optional[str]                       # "eq27" | "eq28" | "eq29"
    lp_spectrum: List[float]                      # 8 bands, 63 Hz to 8 kHz (empty if not applied)
    lp_dba: float
    nc_rating: Optional[int]
    warnings: List[str]


_calculator = None


def _get_calculator():
    """Lazily create the per-band calculator (its module is slow to import)."""
    global _calculator
    if _calculator is None:
        from .receiver_room_sound_correction_calculations import ReceiverRoomSoundCorrection
        _calculator = ReceiverRoomSoundCorrection()
    return _calculator


def _positive(value) -> Optional[float]:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _not_applied(warnings: List[str]) -> ReceiverCorrectionResult:
    return ReceiverCorrectionResult(
        applied=False, equation=None, lp_spectrum=[], lp_dba=0.0,
        nc_rating=None, warnings=warnings,
    )


def select_equation(params: ReceiverRoomParams) -> Optional[str]:
    """Return the ASHRAE equation implied by the room, or None if it cannot be chosen."""
    if (params.method or "single").lower().startswith("dist"):
        return "eq29"
    volume = _positive(params.volume_ft3)
    if volume is None:
        return None
    return "eq27" if volume < EQ27_MAX_VOLUME_FT3 else "eq28"


def apply_receiver_correction(lw_spectrum_8: List[float],
                              params: Optional[ReceiverRoomParams]) -> ReceiverCorrectionResult:
    """Convert an 8-band terminal Lw spectrum to the receiver Lp spectrum.

    Returns ``applied=False`` (with warnings, never a guessed value) when the
    room data needed for the selected method is missing.
    """
    if lw_spectrum_8 is None or len(lw_spectrum_8) != NUM_BANDS:
        n = 0 if lw_spectrum_8 is None else len(lw_spectrum_8)
        raise ValueError(f"lw_spectrum_8 must have {NUM_BANDS} bands (63 Hz to 8 kHz), got {n}")
    if params is None:
        return _not_applied([UNCORRECTED_WARNING])

    lw = [float(x) for x in lw_spectrum_8]
    lw7 = lw[:7]
    warnings: List[str] = list(params.notes or [])
    method = (params.method or "single").lower()
    calc = _get_calculator()

    if method.startswith("dist"):
        height = _positive(params.ceiling_height_ft)
        area = _positive(params.floor_area_per_diffuser_ft2)
        missing = []
        if height is None:
            missing.append("ceiling height")
        if area is None:
            missing.append("floor area per diffuser")
        if missing:
            return _not_applied(warnings + [
                f"{UNCORRECTED_WARNING} (distributed array needs {', '.join(missing)})"])
        if not any(lo <= height <= hi for lo, hi in _TABLE_38_HEIGHT_RANGES):
            warnings.append(f"Ceiling height {height:g} ft is outside ASHRAE Table 38 ranges; "
                            "nearest tabulated row used")
        if not any(lo <= area <= hi for lo, hi in _TABLE_38_AREA_RANGES):
            warnings.append(f"Floor area per diffuser {area:g} ft² is outside ASHRAE Table 38 ranges; "
                            "nearest tabulated row used")
        lp7 = calc.calculate_distributed_array_spectrum(lw7, height, area)['sound_pressure_levels']
        equation = "eq29"
    else:
        volume = _positive(params.volume_ft3)
        distance = _positive(params.distance_ft)
        missing = []
        if volume is None:
            missing.append("room volume")
        if distance is None:
            missing.append("receiver distance")
        if missing:
            return _not_applied(warnings + [f"{UNCORRECTED_WARNING} ({', '.join(missing)})"])

        if volume < EQ27_MAX_VOLUME_FT3:
            equation = "eq27"
            lo, hi = _TABLE_36_DISTANCE_RANGE
            lp7 = calc.calculate_octave_band_spectrum(lw7, distance, volume, method='equation_27')['sound_pressure_levels']
        else:
            equation = "eq28"
            lo, hi = _TABLE_37_DISTANCE_RANGE
            if volume > EQ28_MAX_VOLUME_FT3:
                warnings.append(f"Room volume {volume:,.0f} ft³ exceeds the 150,000 ft³ limit of "
                                "ASHRAE Eq. 28; result is an extrapolation")
            lp7 = calc.calculate_octave_band_spectrum(lw7, distance, volume, method='equation_28')['sound_pressure_levels']
        if not (lo <= distance <= hi):
            warnings.append(f"Receiver distance {distance:g} ft is outside the ASHRAE table range "
                            f"({lo:g} to {hi:g} ft); nearest tabulated value used")

    lp = [float(x) for x in lp7]
    # 8 kHz receives the same correction as 4 kHz.
    lp.append(lw[7] + (lp[6] - lw[6]))

    return ReceiverCorrectionResult(
        applied=True,
        equation=equation,
        lp_spectrum=lp,
        lp_dba=SpectrumProcessor.calculate_dba_from_spectrum(lp),
        nc_rating=SpectrumProcessor.calculate_nc_rating(lp),
        warnings=warnings,
    )


def saved_noise_dba(calc_results: dict) -> Optional[float]:
    """dB(A) to store with a path: room Lp when corrected, otherwise terminal Lw."""
    if calc_results.get('receiver_correction_applied') and calc_results.get('receiver_lp_dba') is not None:
        return calc_results['receiver_lp_dba']
    return calc_results.get('terminal_noise')


def format_noise(dba_value, nc_basis: Optional[str]) -> str:
    """Format a path dB(A) for display, marking values that are terminal sound power."""
    if dba_value is None:
        return "N/A"
    try:
        text = f"{float(dba_value):.1f} dB(A)"
    except (TypeError, ValueError):
        return "N/A"
    return text if nc_basis == "Lp" else f"{text} (terminal Lw)"


def format_nc(nc_value, nc_basis: Optional[str]) -> str:
    """Format an NC for display, marking values not corrected to room Lp."""
    if nc_value is None:
        return "N/A"
    try:
        text = f"NC-{int(round(float(nc_value)))}"
    except (TypeError, ValueError):
        return "N/A"
    return text if nc_basis == "Lp" else f"{text} (uncorrected)"
