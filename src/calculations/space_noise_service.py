"""
Space Noise Service - Handles mechanical background noise calculations for spaces.

This service extracts the calculation logic from Space.calculate_mechanical_background_noise()
to improve testability and separation of concerns.

Includes, all as receiver room sound pressure (Lp):
- HVAC path noise (duct-borne)
- In-space noise sources with no duct path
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
    warnings: List[str] = field(default_factory=list)  # assumptions made (distance, roof STC, ...)


@dataclass
class SourceContribution:
    """One noise source considered for the space total.

    ``included`` is False when the source could not be converted to room sound
    pressure (Lp); ``warnings`` then says why. Included sources may still carry
    warnings about assumed or out-of-range inputs.
    """
    kind: str                       # 'path' | 'space_source' | 'radiated'
    source_id: Optional[int]
    name: str
    included: bool
    spectrum: List[float] = field(default_factory=list)  # 8-band room Lp when included
    nc_rating: Optional[int] = None
    equation: Optional[str] = None  # 'eq27' | 'eq28' | 'eq29'
    method: Optional[str] = None    # 'single' | 'distributed'
    distance_ft: Optional[float] = None
    warnings: List[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        prefix = {'path': '', 'space_source': 'In-space source ', 'radiated': 'Radiated: '}.get(self.kind, '')
        return f"{prefix}{self.name}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            'kind': self.kind,
            'source_id': self.source_id,
            'name': self.name,
            'included': self.included,
            'spectrum': list(self.spectrum),
            'nc_rating': self.nc_rating,
            'equation': self.equation,
            'method': self.method,
            'distance_ft': self.distance_ft,
            'warnings': list(self.warnings),
        }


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
    # Every source considered (duct paths, in-space sources, radiated equipment)
    sources: List[SourceContribution] = field(default_factory=list)
    total_dba: Optional[float] = None

    @property
    def excluded_sources(self) -> List[SourceContribution]:
        """Sources left out of the total (no room Lp could be calculated)."""
        return [s for s in self.sources if not s.included]

    @property
    def sources_excluded(self) -> int:
        return len(self.excluded_sources)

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
        result['sources_excluded'] = self.sources_excluded
        result['total_dba'] = self.total_dba
        result['sources'] = [s.to_dict() for s in self.sources]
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
                    'warnings': list(rc.warnings),
                }
                for rc in self.radiated_contributions
            ]
            result['radiated_nc_total'] = self.radiated_nc_total
        return result


class SpaceNoiseService:
    """Service for calculating mechanical background noise in spaces.

    This is the one space total. It energy-sums, as receiver room sound
    pressure (Lp):
    - HVAC path noise (duct-borne, from diffusers)
    - In-space noise sources with no duct path (unit heaters, inline fans, ...)
    - Equipment radiated noise (VAVs, AHUs through ceilings/roofs)

    A source that cannot be converted to room Lp is left out and listed in
    ``result.sources`` with ``included=False`` and the reason.
    """

    def __init__(self):
        """Initialize the service with required calculators."""
        from calculations.hvac_path_calculator import HVACPathCalculator
        self.path_calculator = HVACPathCalculator()
        self._radiated_calculator = None
        self._noise_engine = None

    @property
    def radiated_calculator(self):
        """Lazy-load the radiated noise calculator."""
        if self._radiated_calculator is None:
            from calculations.radiated_noise_calculator import RadiatedNoiseCalculator
            self._radiated_calculator = RadiatedNoiseCalculator()
        return self._radiated_calculator

    @property
    def noise_engine(self):
        """Lazy-load the HVAC noise engine (used to estimate spectra from dB(A))."""
        if getattr(self, '_noise_engine', None) is None:
            from calculations.hvac_noise_engine import HVACNoiseEngine
            self._noise_engine = HVACNoiseEngine()
        return self._noise_engine

    def calculate_space_noise(self, space, include_radiated: bool = True,
                              distributed_overrides: Optional[Dict[str, float]] = None) -> NoiseCalculationResult:
        """Calculate mechanical background noise from all sources serving a space.

        Args:
            space: Space model instance with hvac_paths relationship
            include_radiated: Whether to include radiated noise from equipment
            distributed_overrides: Optional ``ceiling_height_ft`` and
                ``floor_area_per_diffuser_ft2`` for sources using the distributed
                array method (Eq. 29), e.g. the values entered in the receiver dialog.

        Returns:
            NoiseCalculationResult with NC rating, spectrum, and analysis details
        """
        sources: List[SourceContribution] = []

        # 1. HVAC path (duct-borne) noise as receiver-room Lp
        for path in list(getattr(space, 'hvac_paths', None) or []):
            try:
                sources.append(self._calculate_path_lp(path, distributed_overrides))
            except Exception as e:
                logger.error(f"Error calculating noise for path {getattr(path, 'id', '?')}: {e}")
                sources.append(SourceContribution(
                    kind='path', source_id=getattr(path, 'id', None),
                    name=getattr(path, 'name', None) or f"Path {getattr(path, 'id', '?')}",
                    included=False, warnings=[f"calculation failed: {e}"]))

        # 2. In-space noise sources (no duct path)
        sources.extend(self._calculate_space_source_contributions(space, distributed_overrides))

        # 3. Radiated noise from equipment
        radiated_contributions: List[RadiatedNoiseContribution] = []
        if include_radiated:
            radiated_result = self._calculate_radiated_contributions(space)
            if radiated_result:
                radiated_contributions = list(radiated_result.get('contributions') or [])
                for rc in radiated_contributions:
                    sources.append(SourceContribution(
                        kind='radiated', source_id=rc.component_id, name=rc.component_name,
                        included=True, spectrum=list(rc.spectrum),
                        nc_rating=rc.nc_contribution, warnings=list(rc.warnings)))
                sources.extend(radiated_result.get('excluded') or [])

        paths_analyzed = sum(1 for s in sources if s.kind == 'path' and s.included)
        paths_uncorrected = sum(1 for s in sources if s.kind == 'path' and not s.included)
        warnings = self._collect_warnings(sources)

        if not sources:
            return NoiseCalculationResult(
                nc_rating=None,
                sound_pressure_levels={},
                paths_analyzed=0,
                success=False,
                error='No HVAC paths or radiated noise sources found serving this space'
            )

        included = [s for s in sources if s.included]
        if not included:
            return NoiseCalculationResult(
                nc_rating=None,
                sound_pressure_levels={},
                paths_analyzed=0,
                success=False,
                error='No noise source could be corrected to room sound pressure: receiver room data missing',
                paths_uncorrected=paths_uncorrected,
                warnings=warnings,
                sources=sources,
            )

        # Energy sum of room Lp, then back to dB
        total_energy_by_freq = {freq: 0.0 for freq in STANDARD_BANDS}
        for s in included:
            self._accumulate_energy(total_energy_by_freq, s.spectrum)
        final_sound_levels = self._energy_to_db(total_energy_by_freq)

        # Calculate combined NC rating
        nc_rating = self._calculate_nc_rating(final_sound_levels)

        total_dba = None
        try:
            from calculations.acoustic_utilities import SpectrumProcessor
            total_dba = float(SpectrumProcessor.calculate_dba_from_spectrum(
                [final_sound_levels[f] for f in STANDARD_BANDS]))
        except Exception as e:
            logger.debug(f"dB(A) of space total failed: {e}")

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
            sources=sources,
            total_dba=total_dba,
        )

    @staticmethod
    def _collect_warnings(sources: List[SourceContribution]) -> List[str]:
        """Flatten per-source warnings, left-out sources first."""
        left_out = []
        notes = []
        for s in sources:
            if not s.included:
                reason = "; ".join(s.warnings) or "calculation failed"
                left_out.append(f"{s.label} left out of space total: {reason}")
            else:
                notes.extend(f"{s.label}: {w}" for w in s.warnings)
        return left_out + notes

    @staticmethod
    def _room_volume(space) -> Optional[float]:
        """Room volume in ft³ from the space, or None if it is unknown."""
        volume = getattr(space, 'volume', None)
        if volume:
            return float(volume)
        floor_area = getattr(space, 'floor_area', None)
        height = getattr(space, 'ceiling_height', None)
        if floor_area and height:
            return float(floor_area) * float(height)
        return None

    def _calculate_space_source_contributions(self, space,
                                              distributed_overrides: Optional[Dict[str, float]] = None
                                              ) -> List[SourceContribution]:
        """Room Lp of the space's in-space noise sources (sources with no duct path)."""
        space_id = getattr(space, 'id', None)
        if space_id is None:
            return []
        from models import get_session
        from models.space import SpaceNoiseSource

        try:
            session = get_session()
        except Exception as e:
            logger.error(f"Cannot load in-space noise sources for space {space_id}: {e}")
            return []
        try:
            rows = session.query(SpaceNoiseSource).filter_by(space_id=space_id).all()
        except Exception as e:
            logger.error(f"Error loading in-space noise sources for space {space_id}: {e}")
            rows = []
        finally:
            session.close()

        return [self._space_source_lp(src, space, distributed_overrides) for src in rows]

    def _space_source_lp(self, src, space,
                         distributed_overrides: Optional[Dict[str, float]] = None) -> SourceContribution:
        """Convert one in-space source's estimated Lw spectrum to room Lp."""
        from calculations.receiver_correction import ReceiverRoomParams, apply_receiver_correction

        name = getattr(src, 'name', None) or f"Source {getattr(src, 'id', '?')}"
        cfg = (getattr(src, 'outlet_configuration', None) or 'single').lower()
        method = 'single' if cfg == 'single' else 'distributed'
        distance = getattr(src, 'distance_to_receiver_ft', None)
        base = dict(kind='space_source', source_id=getattr(src, 'id', None), name=name,
                    method=method, distance_ft=distance)

        try:
            dba = float(getattr(src, 'base_noise_dba', None))
        except (TypeError, ValueError):
            dba = None
        if dba is None or dba <= 0:
            return SourceContribution(included=False, warnings=["overall dB(A) not set"], **base)

        lw_8 = [float(x) for x in self.noise_engine.estimate_octave_bands_from_dba(dba, 'typical_hvac').to_list()]
        notes = [f"spectrum estimated from {dba:g} dB(A) with a typical HVAC shape"]

        overrides = distributed_overrides or {}
        ceiling_height = overrides.get('ceiling_height_ft') or getattr(space, 'ceiling_height', None)
        floor_area = getattr(space, 'floor_area', None)
        num_outlets = max(1, int(getattr(src, 'num_outlets', None) or 1))
        params = ReceiverRoomParams(
            volume_ft3=self._room_volume(space),
            distance_ft=distance,
            method=method,
            ceiling_height_ft=ceiling_height,
            floor_area_per_diffuser_ft2=(float(floor_area) / num_outlets) if floor_area else None,
        )
        corr = apply_receiver_correction(lw_8, params)
        return SourceContribution(
            included=corr.applied,
            spectrum=list(corr.lp_spectrum) if corr.applied else [],
            nc_rating=corr.nc_rating,
            equation=corr.equation,
            warnings=notes + list(corr.warnings),
            **base,
        )

    def _calculate_radiated_contributions(self, space) -> Optional[Dict[str, Any]]:
        """Calculate radiated noise contributions from equipment.

        Looks up RadiatedNoisePath records for this space, or calculates
        on-the-fly if none exist.

        Args:
            space: Space model instance

        Returns:
            Dict with 'contributions' (included, room Lp), 'excluded'
            (SourceContribution entries that could not be converted to room Lp)
            and 'total_energy', or None when there is nothing to report
        """
        if getattr(space, 'id', None) is None:
            return None

        from models import get_session
        from models.radiated_noise import RadiatedNoisePath
        from sqlalchemy.orm import joinedload

        contributions = []
        excluded: List[SourceContribution] = []
        total_energy = {freq: 0.0 for freq in STANDARD_BANDS}

        try:
            session = get_session()
        except Exception as e:
            logger.error(f"Cannot load radiated noise for space {space.id}: {e}")
            return None
        try:
            # First, check for existing RadiatedNoisePath records
            radiated_paths = session.query(RadiatedNoisePath).options(
                joinedload(RadiatedNoisePath.hvac_component)
            ).filter_by(receiver_space_id=space.id).all()

            if radiated_paths:
                # Use pre-calculated paths
                for rp in radiated_paths:
                    comp = rp.hvac_component
                    comp_name = comp.name if comp else f"Component {rp.hvac_component_id}"
                    comp_type = comp.component_type if comp else "unknown"
                    notes = [n.strip() for n in (rp.calculation_notes or '').split(';') if n.strip()]

                    spectrum = rp.get_receiver_lp_spectrum()
                    if not any(v > 0 for v in spectrum):
                        excluded.append(SourceContribution(
                            kind='radiated', source_id=rp.hvac_component_id, name=comp_name,
                            included=False, warnings=notes or ["no receiver sound pressure stored"]))
                        continue

                    contributions.append(RadiatedNoiseContribution(
                        component_id=rp.hvac_component_id,
                        component_name=comp_name,
                        component_type=comp_type,
                        placement=rp.resolved_placement or "unknown",
                        nc_contribution=rp.nc_contribution,
                        spectrum=spectrum,
                        warnings=notes,
                    ))

                    # Add to total energy
                    self._accumulate_energy(total_energy, spectrum)

            else:
                # Calculate on-the-fly for components that affect this space
                contributions, total_energy, excluded = self._calculate_radiated_on_fly(space, session)

        except Exception as e:
            logger.error(f"Error calculating radiated contributions for space {space.id}: {e}")
            return None
        finally:
            session.close()

        if not contributions and not excluded:
            return None

        return {
            'contributions': contributions,
            'excluded': excluded,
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
            Tuple of (contributions list, total_energy dict, excluded list)
        """
        from models.hvac import HVACComponent, HVACPath

        contributions = []
        excluded: List[SourceContribution] = []
        total_energy = {freq: 0.0 for freq in STANDARD_BANDS}

        try:
            # Find paths serving this space
            paths = session.query(HVACPath).filter_by(target_space_id=space.id).all()
            if not paths:
                return contributions, total_energy, excluded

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
                return contributions, total_energy, excluded

            # Load components that have radiated noise
            components = session.query(HVACComponent).filter(
                HVACComponent.id.in_(component_ids)
            ).all()

            # Calculate radiated noise for each
            for comp in components:
                if not comp.has_radiated_noise():
                    continue

                comp_name = comp.name or f"Component {comp.id}"
                result = self.radiated_calculator.calculate_radiated_noise(comp, space)
                spectrum = result.get('receiver_lp_spectrum', [0.0] * 8)
                if result.get('error') or not any(v > 0 for v in spectrum):
                    excluded.append(SourceContribution(
                        kind='radiated', source_id=comp.id, name=comp_name, included=False,
                        distance_ft=result.get('distance_ft'),
                        warnings=list(result.get('warnings') or [])
                        or [result.get('error') or "no receiver sound pressure"]))
                    continue

                contributions.append(RadiatedNoiseContribution(
                    component_id=comp.id,
                    component_name=comp_name,
                    component_type=comp.component_type or "unknown",
                    placement=result.get('placement', 'unknown'),
                    nc_contribution=result.get('nc_contribution'),
                    spectrum=spectrum,
                    warnings=list(result.get('warnings') or []),
                ))

                self._accumulate_energy(total_energy, spectrum)

        except Exception as e:
            logger.error(f"Error in on-the-fly radiated calculation: {e}")

        return contributions, total_energy, excluded

    def _calculate_path_lp(self, path,
                           distributed_overrides: Optional[Dict[str, float]] = None) -> SourceContribution:
        """Calculate the receiver-room sound pressure (Lp) of one HVAC path.

        The engine gives the terminal sound power (Lw); the shared receiver room
        correction converts it to room Lp. When that is not possible the result
        has ``included=False`` and the reason (terminal Lw is never returned).
        """
        from dataclasses import replace
        from models import get_session
        from sqlalchemy.orm import selectinload
        from models.hvac import HVACPath, HVACSegment
        from calculations.hvac_path_calculator import build_receiver_params
        from calculations.receiver_correction import apply_receiver_correction

        path_id = getattr(path, 'id', None)
        contrib = SourceContribution(
            kind='path', source_id=path_id,
            name=getattr(path, 'name', None) or f"Path {path_id if path_id is not None else '?'}",
            included=False)

        receiver_params = None
        db_path = None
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
                .filter(HVACPath.id == path_id)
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
            contrib.warnings.append("path not found")
            return contrib

        if receiver_params is None:
            contrib.warnings.append("path has no target space")
            return contrib

        if distributed_overrides and receiver_params.method == 'distributed':
            changes = {}
            if distributed_overrides.get('ceiling_height_ft'):
                changes['ceiling_height_ft'] = float(distributed_overrides['ceiling_height_ft'])
            if distributed_overrides.get('floor_area_per_diffuser_ft2'):
                changes['floor_area_per_diffuser_ft2'] = float(distributed_overrides['floor_area_per_diffuser_ft2'])
                changes['notes'] = []  # the entered value replaces the estimate
            receiver_params = replace(receiver_params, **changes)

        contrib.method = receiver_params.method
        contrib.distance_ft = receiver_params.distance_ft

        # Build path data and calculate the terminal Lw spectrum
        path_data = self.path_calculator.build_path_data_from_db(db_path)
        if not path_data:
            contrib.warnings.append("path data could not be built")
            return contrib

        calc = self.path_calculator.noise_calculator.calculate_hvac_path_noise(path_data, receiver=None)
        terminal_lw = list(calc.get('terminal_lw_spectrum') or [])
        if not calc.get('calculation_valid', False) or len(terminal_lw) != len(STANDARD_BANDS):
            contrib.warnings.append(calc.get('error') or "path calculation failed")
            return contrib

        corr = apply_receiver_correction(terminal_lw, receiver_params)
        contrib.warnings.extend(corr.warnings)
        contrib.equation = corr.equation
        if not corr.applied:
            return contrib
        contrib.included = True
        contrib.spectrum = list(corr.lp_spectrum)
        contrib.nc_rating = corr.nc_rating
        return contrib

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
