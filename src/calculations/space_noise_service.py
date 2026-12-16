"""
Space Noise Service - Handles mechanical background noise calculations for spaces.

This service extracts the calculation logic from Space.calculate_mechanical_background_noise()
to improve testability and separation of concerns.

Includes:
- HVAC path noise (duct-borne)
- Equipment radiated noise (VAVs, AHUs, etc. through ceilings/roofs)
"""

import logging
import math
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

# Standard octave band frequencies
STANDARD_BANDS = [63, 125, 250, 500, 1000, 2000, 4000, 8000]


@dataclass
class RadiatedNoiseContribution:
    """Single radiated noise contribution from equipment"""
    component_id: int
    component_name: str
    component_type: str
    placement: str
    nc_contribution: Optional[float]
    spectrum: List[float]  # 8-band Lp spectrum


@dataclass
class NoiseCalculationResult:
    """Result of a space mechanical noise calculation"""
    nc_rating: Optional[int]
    sound_pressure_levels: Dict[int, float]
    paths_analyzed: int
    success: bool
    error: Optional[str] = None
    # New: radiated noise details
    radiated_contributions: List[RadiatedNoiseContribution] = field(default_factory=list)
    radiated_nc_total: Optional[float] = None
    # Paths left out of the total because they could not be corrected to room Lp
    paths_uncorrected: int = 0
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for backward compatibility"""
        result = {
            'nc_rating': self.nc_rating,
            'sound_pressure_levels': self.sound_pressure_levels,
            'paths_analyzed': self.paths_analyzed,
            'success': self.success
        }
        if self.error:
            result['error'] = self.error
        result['paths_uncorrected'] = self.paths_uncorrected
        if self.warnings:
            result['warnings'] = list(self.warnings)
        # Include radiated noise info
        if self.radiated_contributions:
            result['radiated_contributions'] = [
                {
                    'component_id': rc.component_id,
                    'component_name': rc.component_name,
                    'component_type': rc.component_type,
                    'placement': rc.placement,
                    'nc_contribution': rc.nc_contribution,
                    'spectrum': rc.spectrum,
                }
                for rc in self.radiated_contributions
            ]
            result['radiated_nc_total'] = self.radiated_nc_total
        return result


class SpaceNoiseService:
    """Service for calculating mechanical background noise in spaces.

    Combines:
    - HVAC path noise (duct-borne from diffusers)
    - Equipment radiated noise (VAVs, AHUs through ceilings/roofs)
    """

    def __init__(self):
        """Initialize the service with required calculators."""
        from calculations.hvac_path_calculator import HVACPathCalculator
        self.path_calculator = HVACPathCalculator()
        self._radiated_calculator = None

    @property
    def radiated_calculator(self):
        """Lazy-load the radiated noise calculator."""
        if self._radiated_calculator is None:
            from calculations.radiated_noise_calculator import RadiatedNoiseCalculator
            self._radiated_calculator = RadiatedNoiseCalculator()
        return self._radiated_calculator

    def calculate_space_noise(self, space, include_radiated: bool = True) -> NoiseCalculationResult:
        """Calculate mechanical background noise from all sources serving a space.

        Args:
            space: Space model instance with hvac_paths relationship
            include_radiated: Whether to include radiated noise from equipment

        Returns:
            NoiseCalculationResult with NC rating, spectrum, and analysis details
        """
        total_energy_by_freq = {freq: 0.0 for freq in STANDARD_BANDS}
        paths_analyzed = 0
        paths_uncorrected = 0
        warnings: List[str] = []
        radiated_contributions = []
        has_any_source = False

        # 1. Calculate HVAC path (duct-borne) noise as receiver-room Lp, so it adds
        #    to the radiated contributions (also Lp) as the same quantity.
        if space.hvac_paths:
            has_any_source = True
            for path in space.hvac_paths:
                try:
                    path_warnings: List[str] = []
                    spectrum = self._calculate_path_spectrum(path, path_warnings)
                    if spectrum:
                        self._accumulate_energy(total_energy_by_freq, spectrum)
                        paths_analyzed += 1
                    else:
                        paths_uncorrected += 1
                        name = getattr(path, 'name', None) or f"Path {getattr(path, 'id', '?')}"
                        reason = "; ".join(path_warnings) or "calculation failed"
                        warnings.append(f"{name} left out of space total: {reason}")
                except Exception as e:
                    logger.error(f"Error calculating noise for path {getattr(path, 'id', '?')}: {e}")
                    continue

        # 2. Calculate radiated noise from equipment
        if include_radiated:
            radiated_result = self._calculate_radiated_contributions(space)
            if radiated_result:
                has_any_source = True
                radiated_contributions = radiated_result['contributions']
                radiated_energy = radiated_result['total_energy']

                # Add radiated energy to total
                for freq in STANDARD_BANDS:
                    total_energy_by_freq[freq] += radiated_energy.get(freq, 0.0)

        if not has_any_source:
            return NoiseCalculationResult(
                nc_rating=None,
                sound_pressure_levels={},
                paths_analyzed=0,
                success=False,
                error='No HVAC paths or radiated noise sources found serving this space'
            )

        if paths_analyzed == 0 and not radiated_contributions and paths_uncorrected:
            return NoiseCalculationResult(
                nc_rating=None,
                sound_pressure_levels={},
                paths_analyzed=0,
                success=False,
                error='No path could be corrected to room sound pressure: receiver room data missing',
                paths_uncorrected=paths_uncorrected,
                warnings=warnings,
            )

        # Convert energy back to dB SPL
        final_sound_levels = self._energy_to_db(total_energy_by_freq)

        # Calculate combined NC rating
        nc_rating = self._calculate_nc_rating(final_sound_levels)

        # Calculate radiated-only NC for reference
        radiated_nc = None
        if radiated_contributions:
            radiated_only_energy = {freq: 0.0 for freq in STANDARD_BANDS}
            for contrib in radiated_contributions:
                self._accumulate_energy(radiated_only_energy, contrib.spectrum)
            radiated_only_levels = self._energy_to_db(radiated_only_energy)
            radiated_nc = self._calculate_nc_rating(radiated_only_levels)

        return NoiseCalculationResult(
            nc_rating=nc_rating,
            sound_pressure_levels=final_sound_levels,
            paths_analyzed=paths_analyzed,
            success=True,
            radiated_contributions=radiated_contributions,
            radiated_nc_total=radiated_nc,
            paths_uncorrected=paths_uncorrected,
            warnings=warnings,
        )

    def _calculate_radiated_contributions(self, space) -> Optional[Dict[str, Any]]:
        """Calculate radiated noise contributions from equipment.

        Looks up RadiatedNoisePath records for this space, or calculates
        on-the-fly if none exist.

        Args:
            space: Space model instance

        Returns:
            Dict with 'contributions' list and 'total_energy' dict, or None
        """
        from models import get_session
        from models.radiated_noise import RadiatedNoisePath
        from models.hvac import HVACComponent
        from sqlalchemy.orm import joinedload

        contributions = []
        total_energy = {freq: 0.0 for freq in STANDARD_BANDS}

        session = get_session()
        try:
            # First, check for existing RadiatedNoisePath records
            radiated_paths = session.query(RadiatedNoisePath).options(
                joinedload(RadiatedNoisePath.hvac_component)
            ).filter_by(receiver_space_id=space.id).all()

            if radiated_paths:
                # Use pre-calculated paths
                for rp in radiated_paths:
                    spectrum = rp.get_receiver_lp_spectrum()
                    if not any(v > 0 for v in spectrum):
                        continue

                    comp = rp.hvac_component
                    comp_name = comp.name if comp else f"Component {rp.hvac_component_id}"
                    comp_type = comp.component_type if comp else "unknown"

                    contributions.append(RadiatedNoiseContribution(
                        component_id=rp.hvac_component_id,
                        component_name=comp_name,
                        component_type=comp_type,
                        placement=rp.resolved_placement or "unknown",
                        nc_contribution=rp.nc_contribution,
                        spectrum=spectrum,
                    ))

                    # Add to total energy
                    self._accumulate_energy(total_energy, spectrum)

            else:
                # Calculate on-the-fly for components that affect this space
                contributions, total_energy = self._calculate_radiated_on_fly(space, session)

        except Exception as e:
            logger.error(f"Error calculating radiated contributions for space {space.id}: {e}")
            return None
        finally:
            session.close()

        if not contributions:
            return None

        return {
            'contributions': contributions,
            'total_energy': total_energy,
        }

    def _calculate_radiated_on_fly(self, space, session) -> tuple:
        """Calculate radiated noise on-the-fly when no RadiatedNoisePath exists.

        Finds HVAC components that serve this space and calculates their
        radiated noise contribution.

        Args:
            space: Space model instance
            session: SQLAlchemy session

        Returns:
            Tuple of (contributions list, total_energy dict)
        """
        from models.hvac import HVACComponent, HVACPath
        from sqlalchemy.orm import joinedload

        contributions = []
        total_energy = {freq: 0.0 for freq in STANDARD_BANDS}

        try:
            # Find paths serving this space
            paths = session.query(HVACPath).filter_by(target_space_id=space.id).all()
            if not paths:
                return contributions, total_energy

            # Collect component IDs from paths
            component_ids = set()
            for path in paths:
                if path.primary_source_id:
                    component_ids.add(path.primary_source_id)

                # Also check element sequence for VAVs, etc.
                sequence = path.get_element_sequence()
                for item in sequence:
                    if item.get('type') == 'component':
                        component_ids.add(item.get('id'))

            if not component_ids:
                return contributions, total_energy

            # Load components that have radiated noise
            components = session.query(HVACComponent).filter(
                HVACComponent.id.in_(component_ids)
            ).all()

            # Calculate radiated noise for each
            for comp in components:
                if not comp.has_radiated_noise():
                    continue

                result = self.radiated_calculator.calculate_radiated_noise(comp, space)
                if result.get('error'):
                    continue

                spectrum = result.get('receiver_lp_spectrum', [0.0] * 8)
                if not any(v > 0 for v in spectrum):
                    continue

                contributions.append(RadiatedNoiseContribution(
                    component_id=comp.id,
                    component_name=comp.name or f"Component {comp.id}",
                    component_type=comp.component_type or "unknown",
                    placement=result.get('placement', 'unknown'),
                    nc_contribution=result.get('nc_contribution'),
                    spectrum=spectrum,
                ))

                self._accumulate_energy(total_energy, spectrum)

        except Exception as e:
            logger.error(f"Error in on-the-fly radiated calculation: {e}")

        return contributions, total_energy

    def _calculate_path_spectrum(self, path, warnings: Optional[List[str]] = None) -> Optional[List[float]]:
        """Calculate the receiver-room sound pressure (Lp) spectrum for one HVAC path.

        Args:
            path: HVACPath model instance
            warnings: Optional list that receives the reason when no Lp is returned

        Returns:
            List of 8 octave band Lp levels, or None if the path could not be
            calculated or corrected to room Lp (terminal Lw is never returned).
        """
        from models import get_session
        from sqlalchemy.orm import selectinload
        from models.hvac import HVACPath, HVACSegment
        from calculations.hvac_path_calculator import build_receiver_params

        if warnings is None:
            warnings = []
        receiver_params = None
        session = get_session()
        try:
            # Eager-load all required relationships
            db_path = (
                session.query(HVACPath)
                .options(
                    selectinload(HVACPath.segments).selectinload(HVACSegment.fittings),
                    selectinload(HVACPath.segments).selectinload(HVACSegment.from_component),
                    selectinload(HVACPath.segments).selectinload(HVACSegment.to_component),
                    selectinload(HVACPath.primary_source),
                    selectinload(HVACPath.target_space),
                )
                .filter(HVACPath.id == getattr(path, 'id', None))
                .first()
            )
            if db_path is not None:
                receiver_params = build_receiver_params(db_path, session)
        finally:
            try:
                session.close()
            except Exception:
                pass

        if not db_path:
            return None

        # Build path data and calculate spectrum
        path_data = self.path_calculator.build_path_data_from_db(db_path)
        if not path_data:
            return None

        if receiver_params is None:
            warnings.append("path has no target space")
            return None

        calc = self.path_calculator.noise_calculator.calculate_hvac_path_noise(path_data, receiver=receiver_params)
        if not calc.get('calculation_valid', False):
            warnings.append(calc.get('error') or "path calculation failed")
            return None
        if not calc.get('receiver_correction_applied'):
            warnings.extend(w for w in (calc.get('warnings') or []) if 'receiver room data missing' in w)
            return None
        return calc.get('receiver_lp_spectrum') or None

    def _accumulate_energy(self, total_energy: Dict[int, float], spectrum: List[float]) -> None:
        """Accumulate energy from a spectrum into the total energy dict.

        Energy addition: 10^(level/10) for each frequency band.

        Args:
            total_energy: Dictionary to accumulate into {freq: energy}
            spectrum: List of dB levels for each frequency band
        """
        for i, freq in enumerate(STANDARD_BANDS):
            if i < len(spectrum):
                level = float(spectrum[i] or 0.0)
                total_energy[freq] += 10 ** (level / 10.0)

    def _energy_to_db(self, energy_by_freq: Dict[int, float]) -> Dict[int, float]:
        """Convert accumulated energy back to dB levels.

        Args:
            energy_by_freq: Dictionary of {freq: energy}

        Returns:
            Dictionary of {freq: dB_level}
        """
        return {
            freq: 10 * math.log10(energy) if energy > 0 else 0.0
            for freq, energy in energy_by_freq.items()
        }

    def _calculate_nc_rating(self, sound_levels: Dict[int, float]) -> Optional[int]:
        """Calculate NC rating from octave band sound levels.

        Args:
            sound_levels: Dictionary of {freq: dB_level}

        Returns:
            NC rating as integer, or None if calculation fails
        """
        if not any(level > 0 for level in sound_levels.values()):
            return None

        try:
            from calculations.nc_rating_analyzer import OctaveBandData
            octave_data = OctaveBandData(
                freq_63=sound_levels.get(63, 0.0),
                freq_125=sound_levels.get(125, 0.0),
                freq_250=sound_levels.get(250, 0.0),
                freq_500=sound_levels.get(500, 0.0),
                freq_1000=sound_levels.get(1000, 0.0),
                freq_2000=sound_levels.get(2000, 0.0),
                freq_4000=sound_levels.get(4000, 0.0),
                freq_8000=sound_levels.get(8000, 0.0),
            )

            if hasattr(self.path_calculator, 'nc_analyzer'):
                nc_results = self.path_calculator.nc_analyzer.analyze_nc_rating(octave_data)
                if nc_results and isinstance(nc_results, dict):
                    return nc_results.get('nc_rating')

            # Fallback to noise calculator
            spectrum_list = [sound_levels.get(f, 0.0) for f in STANDARD_BANDS]
            return self.path_calculator.noise_calculator.calculate_nc_rating(spectrum_list)

        except Exception as e:
            logger.error(f"Error calculating NC rating: {e}")
            return None


# Module-level singleton for convenience
_service_instance: Optional[SpaceNoiseService] = None


def get_space_noise_service() -> SpaceNoiseService:
    """Get the singleton SpaceNoiseService instance."""
    global _service_instance
    if _service_instance is None:
        _service_instance = SpaceNoiseService()
    return _service_instance


def calculate_space_mechanical_noise(space) -> Dict[str, Any]:
    """Convenience function to calculate mechanical noise for a space.

    This function provides backward compatibility with the old
    Space.calculate_mechanical_background_noise() method.

    Args:
        space: Space model instance

    Returns:
        Dictionary with nc_rating, sound_pressure_levels, paths_analyzed, success
    """
    service = get_space_noise_service()
    result = service.calculate_space_noise(space)
    return result.to_dict()
