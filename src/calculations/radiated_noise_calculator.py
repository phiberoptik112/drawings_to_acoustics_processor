"""
Radiated Noise Calculator

Calculates equipment radiated noise at receivers through various transmission paths:
- Above suspended ceiling (AHRI 885 ceiling attenuation)
- In plenum space (distance + ceiling attenuation)
- Exposed in space (direct Shultz calculation)
- Rooftop units (roof TL + Shultz)

Based on:
- AHRI 885-2008 Appendix E: Ceiling Attenuation
- ASHRAE 2015 Applications Handbook Chapter 48: Shultz Method
"""

import math
from typing import List, Dict, Optional, Tuple
from datetime import datetime

from .receiver_correction import ReceiverCorrectionResult, ReceiverRoomParams, apply_receiver_correction


class RadiatedNoiseCalculator:
    """
    Calculator for equipment radiated noise at receiver spaces.

    Supports multiple equipment placement contexts:
    - 'above_ceiling': Equipment above suspended ceiling
    - 'in_plenum': Equipment in plenum space with distance to ceiling
    - 'exposed_in_space': Equipment exposed directly in the space
    - 'rooftop': Rooftop unit above roof/ceiling assembly
    """

    # AHRI 885 Appendix E ceiling attenuation (dB) for 6 octave bands
    # Frequencies: [125, 250, 500, 1000, 2000, 4000] Hz
    CEILING_ATTENUATION = {
        'mineral_fiber_lay_in': [18, 19, 20, 26, 31, 36],
        'glass_fiber_lay_in': [16, 17, 18, 24, 29, 34],
        'gypsum_board': [22, 24, 26, 30, 35, 40],
        'exposed_structure': [0, 0, 0, 0, 0, 0],
        'custom': None,  # Use space-defined custom values
        'roof_deck': None,  # Use STC-to-TL conversion
    }

    # Values assumed when the component or space leaves them blank. Every use is
    # reported in the result's 'warnings' so the assumption shows with the NC.
    DEFAULT_DISTANCE_TO_RECEIVER_FT = 5.0
    DEFAULT_PLENUM_HEIGHT_FT = 3.0
    DEFAULT_HEIGHT_ABOVE_ROOF_FT = 10.0
    DEFAULT_ROOF_STC = 35

    # Octave band center frequencies (8-band for compatibility with existing system)
    FREQUENCIES_8_BAND = [63, 125, 250, 500, 1000, 2000, 4000, 8000]
    FREQUENCIES_6_BAND = [125, 250, 500, 1000, 2000, 4000]

    # A-weighting adjustments for 8 octave bands
    A_WEIGHTS = [-26.2, -16.1, -8.6, -3.2, 0.0, 1.2, 1.0, -1.1]

    def __init__(self):
        """Initialize the radiated noise calculator."""

    def stc_to_tl(self, stc: int) -> List[float]:
        """
        Convert STC rating to frequency-dependent transmission loss.

        Uses ASHRAE approximation for converting single-number STC rating
        to octave-band TL values. The relationship is based on typical
        lightweight roof/floor assemblies.

        Args:
            stc: Sound Transmission Class rating

        Returns:
            List of TL values for 6 octave bands [125, 250, 500, 1000, 2000, 4000] Hz
        """
        # STC is based on a contour that roughly follows this pattern:
        # The reference contour has specific values relative to STC at 500 Hz
        # TL_500 ≈ STC for most assemblies

        # ASHRAE reference contour offsets from 500 Hz TL
        # Based on STC contour shape (approximate)
        offsets = [-12, -6, 0, +3, +4, +3]  # Relative to 500 Hz

        tl_values = []
        for offset in offsets:
            tl = stc + offset
            tl_values.append(max(0, tl))  # Ensure non-negative

        return tl_values

    def extend_6band_to_8band(self, spectrum_6band: List[float]) -> List[float]:
        """
        Extend a 6-band spectrum to 8 bands by extrapolation.

        Estimates 63 Hz (low) and 8000 Hz (high) values based on
        neighboring bands.

        Args:
            spectrum_6band: 6-band spectrum [125, 250, 500, 1000, 2000, 4000]

        Returns:
            8-band spectrum [63, 125, 250, 500, 1000, 2000, 4000, 8000]
        """
        if len(spectrum_6band) != 6:
            raise ValueError("spectrum_6band must have exactly 6 values")

        # Extrapolate 63 Hz: extend trend from 125-250 Hz
        delta_low = spectrum_6band[0] - spectrum_6band[1]
        value_63 = spectrum_6band[0] + delta_low

        # Extrapolate 8000 Hz: extend trend from 2000-4000 Hz
        delta_high = spectrum_6band[5] - spectrum_6band[4]
        value_8000 = spectrum_6band[5] + delta_high

        return [value_63] + spectrum_6band + [value_8000]

    def truncate_8band_to_6band(self, spectrum_8band: List[float]) -> List[float]:
        """
        Truncate 8-band spectrum to 6 bands by dropping 63 and 8000 Hz.

        Args:
            spectrum_8band: 8-band spectrum [63, 125, 250, 500, 1000, 2000, 4000, 8000]

        Returns:
            6-band spectrum [125, 250, 500, 1000, 2000, 4000]
        """
        if len(spectrum_8band) != 8:
            raise ValueError("spectrum_8band must have exactly 8 values")
        return spectrum_8band[1:7]

    def get_ceiling_attenuation(self, ceiling_type: str, custom_values: Optional[List[float]] = None) -> List[float]:
        """
        Get ceiling attenuation values for the specified ceiling type.

        Args:
            ceiling_type: Type of ceiling assembly
            custom_values: Custom attenuation values (6 bands) if ceiling_type='custom'

        Returns:
            6-band attenuation values [125, 250, 500, 1000, 2000, 4000] Hz
        """
        if ceiling_type == 'custom' and custom_values:
            return custom_values
        elif ceiling_type in self.CEILING_ATTENUATION:
            attn = self.CEILING_ATTENUATION[ceiling_type]
            if attn is not None:
                return attn
        # Default to mineral fiber if unknown
        return self.CEILING_ATTENUATION['mineral_fiber_lay_in']

    def calculate_distance_loss(self, distance_ft: float) -> float:
        """
        Calculate distance loss using inverse-square law.

        Lp_loss = 20 * log10(r) where r is distance in feet

        Args:
            distance_ft: Distance from source in feet

        Returns:
            Distance loss in dB (positive value to subtract)
        """
        if distance_ft < 1:
            distance_ft = 1  # Minimum distance
        return 20 * math.log10(distance_ft)

    def calculate_above_ceiling(
        self,
        source_lw_spectrum: List[float],
        receiver_space,
        distance_ft: float = 5.0,
    ) -> Dict:
        """
        Calculate radiated noise from equipment above suspended ceiling.

        Uses AHRI 885 Appendix E ceiling attenuation factors.

        Args:
            source_lw_spectrum: 8-band radiated sound power level spectrum
            receiver_space: Space object with ceiling assembly properties
            distance_ft: Distance from ceiling to receiver point

        Returns:
            Dictionary with transmitted Lw spectrum, receiver Lp spectrum, NC, dBA
        """
        # Get ceiling attenuation for this space
        ceiling_type = getattr(receiver_space, 'ceiling_assembly_type', 'mineral_fiber_lay_in')
        custom_values = None

        if ceiling_type == 'custom':
            custom_values = [
                getattr(receiver_space, 'ceiling_attn_125', 0) or 0,
                getattr(receiver_space, 'ceiling_attn_250', 0) or 0,
                getattr(receiver_space, 'ceiling_attn_500', 0) or 0,
                getattr(receiver_space, 'ceiling_attn_1000', 0) or 0,
                getattr(receiver_space, 'ceiling_attn_2000', 0) or 0,
                getattr(receiver_space, 'ceiling_attn_4000', 0) or 0,
            ]

        ceiling_attn_6band = self.get_ceiling_attenuation(ceiling_type, custom_values)
        ceiling_attn_8band = self.extend_6band_to_8band(ceiling_attn_6band)

        # Apply ceiling attenuation to source spectrum
        transmitted_lw = []
        for i, (lw, attn) in enumerate(zip(source_lw_spectrum, ceiling_attn_8band)):
            transmitted = max(0, lw - attn)
            transmitted_lw.append(transmitted)

        # Apply Shultz room correction
        correction = self._apply_shultz_correction(
            transmitted_lw, distance_ft, self._room_volume(receiver_space)
        )
        if not correction.applied:
            return self._uncorrected_result(source_lw_spectrum, transmitted_lw, correction.warnings)
        receiver_lp = correction.lp_spectrum

        # Calculate NC and dBA
        nc_rating = self._calculate_nc_rating(receiver_lp)
        dba = self._calculate_dba(receiver_lp)

        return {
            'source_lw_spectrum': source_lw_spectrum,
            'transmitted_lw_spectrum': transmitted_lw,
            'receiver_lp_spectrum': receiver_lp,
            'nc_contribution': nc_rating,
            'dba_contribution': dba,
            'warnings': list(correction.warnings),
            'placement': 'above_ceiling',
            'ceiling_type': ceiling_type,
            'ceiling_attenuation': ceiling_attn_8band,
        }

    def calculate_rooftop(
        self,
        source_lw_spectrum: List[float],
        receiver_space,
        distance_ft: float = 10.0,
    ) -> Dict:
        """
        Calculate radiated noise from rooftop unit through roof assembly.

        Uses STC-to-TL conversion for roof transmission loss.

        Args:
            source_lw_spectrum: 8-band radiated sound power level spectrum
            receiver_space: Space object with roof_assembly_stc property
            distance_ft: Distance from roof to receiver point

        Returns:
            Dictionary with transmitted Lw spectrum, receiver Lp spectrum, NC, dBA
        """
        # Get roof assembly STC
        roof_stc = getattr(receiver_space, 'roof_assembly_stc', None)
        assumptions: List[str] = []
        if roof_stc is None:
            # Default STC for typical lightweight roof
            roof_stc = self.DEFAULT_ROOF_STC
            assumptions.append(f"Roof assembly STC not set; STC {roof_stc} (lightweight roof) assumed")

        # Convert STC to TL per frequency
        roof_tl_6band = self.stc_to_tl(roof_stc)
        roof_tl_8band = self.extend_6band_to_8band(roof_tl_6band)

        # Apply roof TL to source spectrum
        transmitted_lw = []
        for lw, tl in zip(source_lw_spectrum, roof_tl_8band):
            transmitted = max(0, lw - tl)
            transmitted_lw.append(transmitted)

        # Apply Shultz room correction
        correction = self._apply_shultz_correction(
            transmitted_lw, distance_ft, self._room_volume(receiver_space)
        )
        if not correction.applied:
            return self._uncorrected_result(source_lw_spectrum, transmitted_lw,
                                            assumptions + correction.warnings)
        receiver_lp = correction.lp_spectrum

        # Calculate NC and dBA
        nc_rating = self._calculate_nc_rating(receiver_lp)
        dba = self._calculate_dba(receiver_lp)

        return {
            'source_lw_spectrum': source_lw_spectrum,
            'transmitted_lw_spectrum': transmitted_lw,
            'receiver_lp_spectrum': receiver_lp,
            'nc_contribution': nc_rating,
            'dba_contribution': dba,
            'warnings': assumptions + list(correction.warnings),
            'placement': 'rooftop',
            'roof_stc': roof_stc,
            'roof_tl': roof_tl_8band,
        }

    def calculate_in_plenum(
        self,
        source_lw_spectrum: List[float],
        receiver_space,
        plenum_height_ft: float = 3.0,
        distance_to_receiver_ft: float = 5.0,
    ) -> Dict:
        """
        Calculate radiated noise from equipment in plenum space.

        Applies distance loss to ceiling, then ceiling attenuation, then Shultz.

        Args:
            source_lw_spectrum: 8-band radiated sound power level spectrum
            receiver_space: Space object with ceiling assembly properties
            plenum_height_ft: Distance from equipment to ceiling plane
            distance_to_receiver_ft: Distance from ceiling to receiver point

        Returns:
            Dictionary with transmitted Lw spectrum, receiver Lp spectrum, NC, dBA
        """
        # First, apply distance loss from equipment to ceiling
        plenum_distance_loss = self.calculate_distance_loss(plenum_height_ft)

        after_plenum_lw = []
        for lw in source_lw_spectrum:
            after_plenum_lw.append(max(0, lw - plenum_distance_loss))

        # Then apply ceiling attenuation
        ceiling_type = getattr(receiver_space, 'ceiling_assembly_type', 'mineral_fiber_lay_in')
        custom_values = None

        if ceiling_type == 'custom':
            custom_values = [
                getattr(receiver_space, 'ceiling_attn_125', 0) or 0,
                getattr(receiver_space, 'ceiling_attn_250', 0) or 0,
                getattr(receiver_space, 'ceiling_attn_500', 0) or 0,
                getattr(receiver_space, 'ceiling_attn_1000', 0) or 0,
                getattr(receiver_space, 'ceiling_attn_2000', 0) or 0,
                getattr(receiver_space, 'ceiling_attn_4000', 0) or 0,
            ]

        ceiling_attn_6band = self.get_ceiling_attenuation(ceiling_type, custom_values)
        ceiling_attn_8band = self.extend_6band_to_8band(ceiling_attn_6band)

        transmitted_lw = []
        for lw, attn in zip(after_plenum_lw, ceiling_attn_8band):
            transmitted_lw.append(max(0, lw - attn))

        # Apply Shultz room correction
        correction = self._apply_shultz_correction(
            transmitted_lw, distance_to_receiver_ft, self._room_volume(receiver_space)
        )
        if not correction.applied:
            return self._uncorrected_result(source_lw_spectrum, transmitted_lw, correction.warnings)
        receiver_lp = correction.lp_spectrum

        # Calculate NC and dBA
        nc_rating = self._calculate_nc_rating(receiver_lp)
        dba = self._calculate_dba(receiver_lp)

        return {
            'source_lw_spectrum': source_lw_spectrum,
            'transmitted_lw_spectrum': transmitted_lw,
            'receiver_lp_spectrum': receiver_lp,
            'nc_contribution': nc_rating,
            'dba_contribution': dba,
            'warnings': list(correction.warnings),
            'placement': 'in_plenum',
            'plenum_height_ft': plenum_height_ft,
            'plenum_distance_loss': plenum_distance_loss,
            'ceiling_type': ceiling_type,
            'ceiling_attenuation': ceiling_attn_8band,
        }

    def calculate_exposed(
        self,
        source_lw_spectrum: List[float],
        receiver_space,
        distance_ft: float,
    ) -> Dict:
        """
        Calculate radiated noise from exposed equipment in space.

        No ceiling attenuation - direct Shultz calculation.

        Args:
            source_lw_spectrum: 8-band radiated sound power level spectrum
            receiver_space: Space object with volume property
            distance_ft: Distance from equipment to receiver point

        Returns:
            Dictionary with receiver Lp spectrum, NC, dBA
        """
        # No transmission loss for exposed equipment
        transmitted_lw = source_lw_spectrum.copy()

        # Apply Shultz room correction
        correction = self._apply_shultz_correction(
            transmitted_lw, distance_ft, self._room_volume(receiver_space)
        )
        if not correction.applied:
            return self._uncorrected_result(source_lw_spectrum, transmitted_lw, correction.warnings)
        receiver_lp = correction.lp_spectrum

        # Calculate NC and dBA
        nc_rating = self._calculate_nc_rating(receiver_lp)
        dba = self._calculate_dba(receiver_lp)

        return {
            'source_lw_spectrum': source_lw_spectrum,
            'transmitted_lw_spectrum': transmitted_lw,
            'receiver_lp_spectrum': receiver_lp,
            'nc_contribution': nc_rating,
            'dba_contribution': dba,
            'warnings': list(correction.warnings),
            'placement': 'exposed_in_space',
        }

    def calculate_radiated_noise(
        self,
        component,
        receiver_space,
        source_lw_spectrum: Optional[List[float]] = None,
    ) -> Dict:
        """
        Calculate radiated noise contribution based on component placement.

        Auto-resolves placement context and calls appropriate calculation method.

        Args:
            component: HVACComponent with placement context and noise properties
            receiver_space: Space object receiving the radiated noise
            source_lw_spectrum: Optional override for radiated spectrum (8-band)

        Returns:
            Dictionary with calculation results
        """
        assumptions: List[str] = []

        # Get radiated spectrum from component or use provided
        if source_lw_spectrum is None:
            source_lw_spectrum = self._get_component_radiated_spectrum(component)
            if source_lw_spectrum:
                assumptions.append(
                    f"Radiated spectrum estimated from overall level "
                    f"{float(component.noise_level):g} dB(A) with a typical HVAC shape")

        if not source_lw_spectrum or len(source_lw_spectrum) != 8:
            # Return empty result if no valid spectrum
            return {
                'source_lw_spectrum': [0.0] * 8,
                'transmitted_lw_spectrum': [0.0] * 8,
                'receiver_lp_spectrum': [0.0] * 8,
                'nc_contribution': None,
                'dba_contribution': None,
                'placement': None,
                'error': 'No valid radiated spectrum available',
                'warnings': ['No valid radiated spectrum available'],
            }

        # Resolve placement context
        placement = component.get_resolved_placement(receiver_space)

        # Get distance parameters. Blank values are assumed and reported, never silent.
        distance_ft = self._positive(getattr(component, 'distance_to_receiver_ft', None))
        if distance_ft is None:
            distance_ft = self.DEFAULT_DISTANCE_TO_RECEIVER_FT
            assumptions.append(f"Distance to receiver not set; {distance_ft:g} ft assumed")

        # Calculate based on placement
        if placement == 'rooftop':
            height_above_roof = self._positive(getattr(component, 'height_above_roof_ft', None))
            if height_above_roof is None:
                height_above_roof = self.DEFAULT_HEIGHT_ABOVE_ROOF_FT
                assumptions.append(f"Height above roof not set; {height_above_roof:g} ft assumed")
            receiver_distance = height_above_roof + distance_ft
            result = self.calculate_rooftop(
                source_lw_spectrum, receiver_space, receiver_distance
            )
        elif placement == 'in_plenum':
            # The component has no plenum-height field: the receiver distance doubles
            # as the equipment-to-ceiling distance, as before. Say so in the result.
            if getattr(component, 'distance_to_receiver_ft', None):
                plenum_height = distance_ft
                assumptions.append(f"Plenum height taken from the distance to receiver ({plenum_height:g} ft)")
            else:
                plenum_height = self.DEFAULT_PLENUM_HEIGHT_FT
                assumptions.append(f"Plenum height not set; {plenum_height:g} ft assumed")
            receiver_distance = distance_ft
            result = self.calculate_in_plenum(
                source_lw_spectrum, receiver_space, plenum_height, distance_ft
            )
        elif placement == 'exposed_in_space':
            receiver_distance = distance_ft
            result = self.calculate_exposed(
                source_lw_spectrum, receiver_space, distance_ft
            )
        else:
            if placement != 'above_ceiling':
                assumptions.append(f"Unknown placement {placement!r}; treated as above ceiling")
            receiver_distance = distance_ft
            result = self.calculate_above_ceiling(
                source_lw_spectrum, receiver_space, distance_ft
            )

        result['distance_ft'] = receiver_distance
        result['warnings'] = assumptions + list(result.get('warnings') or [])
        return result

    @staticmethod
    def _positive(value) -> Optional[float]:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return None
        return v if v > 0 else None

    def _get_component_radiated_spectrum(self, component) -> Optional[List[float]]:
        """
        Get the radiated noise spectrum from an HVAC component.

        Looks for mechanical unit data or falls back to estimated spectrum.

        Args:
            component: HVACComponent object

        Returns:
            8-band radiated Lw spectrum or None
        """
        # Try to get from mechanical unit data
        # This would be implemented based on how mechanical units are linked
        # For now, estimate from base noise level

        noise_level = getattr(component, 'noise_level', None)
        if noise_level is None:
            return None

        # Estimate 8-band spectrum from overall dB(A) using typical HVAC shape
        # Typical radiated spectrum shape (relative to 1000 Hz)
        typical_shape = [5, 3, 1, -1, 0, -2, -4, -6]

        spectrum = []
        for shape in typical_shape:
            # Approximate: overall dB(A) ≈ highest band + 3 dB
            lw = noise_level - 3 + shape
            spectrum.append(max(0, lw))

        return spectrum

    @staticmethod
    def _room_volume(receiver_space) -> Optional[float]:
        """Room volume in ft³ from the space, or None if it is unknown."""
        volume = getattr(receiver_space, 'volume', None)
        if volume:
            return float(volume)
        floor_area = getattr(receiver_space, 'floor_area', None)
        height = getattr(receiver_space, 'ceiling_height', None)
        if floor_area and height:
            return float(floor_area) * float(height)
        return None

    @staticmethod
    def _uncorrected_result(source_lw_spectrum: List[float], transmitted_lw: List[float],
                            warnings: List[str]) -> Dict:
        """Result for a contribution that could not be converted to room Lp."""
        return {
            'source_lw_spectrum': source_lw_spectrum,
            'transmitted_lw_spectrum': transmitted_lw,
            'receiver_lp_spectrum': [0.0] * 8,
            'nc_contribution': None,
            'dba_contribution': None,
            'placement': None,
            'error': '; '.join(warnings) or 'Receiver room correction not applied',
            'warnings': list(warnings),
        }

    def _apply_shultz_correction(
        self,
        lw_spectrum: List[float],
        distance_ft: Optional[float],
        room_volume: Optional[float],
    ) -> ReceiverCorrectionResult:
        """
        Convert transmitted Lw to receiver Lp with the shared receiver room correction
        (ASHRAE 2015 Ch. 48; equation chosen from the room volume).

        Args:
            lw_spectrum: 8-band sound power level spectrum
            distance_ft: Distance from source in feet
            room_volume: Room volume in cubic feet (None if unknown)

        Returns:
            ReceiverCorrectionResult; ``lp_spectrum`` is the 8-band receiver Lp when applied
        """
        return apply_receiver_correction(
            [float(x) for x in lw_spectrum],
            ReceiverRoomParams(volume_ft3=room_volume, distance_ft=distance_ft, method='single'),
        )

    def _calculate_nc_rating(self, lp_spectrum: List[float]) -> Optional[int]:
        """
        Calculate NC rating from Lp spectrum.

        Args:
            lp_spectrum: 8-band sound pressure level spectrum

        Returns:
            NC rating or None if cannot calculate
        """
        # NC curves defined for 8 octave bands (63-8000 Hz)
        # NC rating is determined by the band that exceeds its NC curve by the most
        NC_CURVES = {
            15: [47, 36, 29, 22, 17, 14, 12, 11],
            20: [51, 40, 33, 26, 22, 19, 17, 16],
            25: [54, 44, 37, 31, 27, 24, 22, 21],
            30: [57, 48, 41, 35, 31, 29, 28, 27],
            35: [60, 52, 45, 40, 36, 34, 33, 32],
            40: [64, 56, 50, 45, 41, 39, 38, 37],
            45: [67, 60, 54, 49, 46, 44, 43, 42],
            50: [71, 64, 58, 54, 51, 49, 48, 47],
            55: [74, 67, 62, 58, 56, 54, 53, 52],
            60: [77, 71, 67, 63, 61, 59, 58, 57],
            65: [80, 75, 71, 68, 66, 64, 63, 62],
        }

        if not lp_spectrum or len(lp_spectrum) != 8:
            return None

        # Find the NC rating where all bands are at or below the curve
        for nc in sorted(NC_CURVES.keys()):
            curve = NC_CURVES[nc]
            exceeds = False
            for lp, limit in zip(lp_spectrum, curve):
                if lp > limit:
                    exceeds = True
                    break
            if not exceeds:
                return nc

        # If exceeds NC-65, return 65+
        return 65

    def _calculate_dba(self, lp_spectrum: List[float]) -> Optional[float]:
        """
        Calculate A-weighted sound pressure level from spectrum.

        Args:
            lp_spectrum: 8-band sound pressure level spectrum

        Returns:
            dB(A) level or None
        """
        if not lp_spectrum or len(lp_spectrum) != 8:
            return None

        # Apply A-weighting and sum energy
        total_energy = 0
        for lp, a_weight in zip(lp_spectrum, self.A_WEIGHTS):
            weighted = lp + a_weight
            total_energy += 10 ** (weighted / 10)

        if total_energy <= 0:
            return 0

        return 10 * math.log10(total_energy)
