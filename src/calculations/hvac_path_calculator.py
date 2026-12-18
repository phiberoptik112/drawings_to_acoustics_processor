"""
HVAC Path Calculator - Complete HVAC path noise analysis system
"""

import logging
import math
from typing import Dict, List, Tuple, Optional, Any
from dataclasses import dataclass
from models import get_session
from models.hvac import HVACPath, HVACSegment, HVACComponent, SegmentFitting
from sqlalchemy.orm import selectinload
from models.mechanical import MechanicalUnit
from data.components import STANDARD_COMPONENTS, STANDARD_FITTINGS
from .hvac_noise_engine import HVACNoiseEngine
from .receiver_correction import ReceiverRoomParams, saved_noise_dba
from .debug_logger import debug_logger
from .result_types import CalculationResult, PathCreationResult, OperationResult
from .hvac_constants import (
    DEFAULT_DUCT_WIDTH_IN, DEFAULT_DUCT_HEIGHT_IN, DEFAULT_FLOW_VELOCITY_FPM,
    NUM_OCTAVE_BANDS, FREQUENCY_BAND_LABELS, DEFAULT_SPECTRUM_LEVELS,
    DEFAULT_NC_RATING, MAX_PATH_ELEMENTS, INCHES_PER_FOOT,
    DEFAULT_CFM_VALUES, DEFAULT_CFM_FALLBACK, get_default_cfm_for_component,
    DEFAULT_COMPONENT_NOISE_LEVELS
)
from .mechanical_spectrum_select import mechanical_unit_spectrum_for_path
# Debug export imports
import os
from datetime import datetime
import json as _json
import csv as _csv
from utils import get_user_data_directory
from utils.platform_utils import env_flag

logger = logging.getLogger(__name__)


@dataclass
class PathAnalysisResult:
    """Result of HVAC path analysis"""
    path_id: int
    path_name: str
    source_noise: float
    terminal_noise: float
    total_attenuation: float
    nc_rating: int
    calculation_valid: bool
    segment_results: List[Dict]
    warnings: List[str]
    error_message: Optional[str] = None
    debug_log: Optional[List[Dict]] = None
    # Receiver room correction (nc_rating is the room NC when nc_basis == 'Lp')
    nc_basis: str = 'Lw'
    terminal_lw_nc: Optional[int] = None
    terminal_lw_spectrum: Optional[List[float]] = None
    receiver_lp_spectrum: Optional[List[float]] = None
    receiver_lp_dba: Optional[float] = None
    receiver_correction_applied: bool = False
    receiver_equation: Optional[str] = None


def build_receiver_params(hvac_path: HVACPath, session=None) -> Optional[ReceiverRoomParams]:
    """Build receiver room data for a path from its target space and saved preferences.

    Returns None when the path has no target space. Missing values are passed
    through as None so the correction reports them instead of guessing.
    Must be called while ``hvac_path`` is attached to an open session.
    """
    space = getattr(hvac_path, 'target_space', None)
    if space is None:
        return None

    volume = space.volume
    if not volume and space.floor_area and space.ceiling_height:
        volume = float(space.floor_area) * float(space.ceiling_height)

    method = (getattr(hvac_path, 'receiver_method', None) or 'single').lower()
    method = 'distributed' if method.startswith('dist') else 'single'
    notes: List[str] = []
    floor_area_per_diffuser = None

    if method == 'distributed':
        # Prefer the value the user entered in the receiver dialog (latest saved result).
        try:
            from models.hvac import HVACReceiverResult
            if session is not None:
                latest = (session.query(HVACReceiverResult)
                          .filter(HVACReceiverResult.space_id == space.id)
                          .order_by(HVACReceiverResult.calculation_date.desc(), HVACReceiverResult.id.desc())
                          .first())
                if latest and (latest.distributed_floor_area_per_diffuser or 0) > 0:
                    floor_area_per_diffuser = float(latest.distributed_floor_area_per_diffuser)
        except Exception:
            floor_area_per_diffuser = None
        if floor_area_per_diffuser is None and space.floor_area:
            n_paths = len(getattr(space, 'hvac_paths', None) or []) or 1
            floor_area_per_diffuser = float(space.floor_area) / n_paths
            notes.append(f"Floor area per diffuser estimated as space floor area / {n_paths} "
                         f"path(s) serving the space = {floor_area_per_diffuser:.0f} ft²")

    return ReceiverRoomParams(
        volume_ft3=float(volume) if volume else None,
        distance_ft=getattr(hvac_path, 'receiver_distance_ft', None),
        method=method,
        ceiling_height_ft=space.ceiling_height,
        floor_area_per_diffuser_ft2=floor_area_per_diffuser,
        notes=notes,
    )


class HVACPathCalculator:
    """Comprehensive HVAC path noise calculation and management system"""
    
    def __init__(self, project_id: int = None):
        """Initialize the HVAC path calculator"""
        self.project_id = project_id
        self.noise_calculator = HVACNoiseEngine()
        # Debug logging is now handled by centralized logger
        self.debug_logger = debug_logger
        # Unified flag used throughout this class; avoids AttributeError in debug guards
        self.debug_export_enabled = env_flag('HVAC_DEBUG_EXPORT')
    
    def create_hvac_path_from_drawing(self, project_id: int, drawing_data: Dict) -> CalculationResult[HVACPath]:
        """
        Create HVAC path from drawing elements (components and segments)
        
        Args:
            project_id: Project ID
            drawing_data: Dictionary containing components and segments from drawing
            
        Returns:
            CalculationResult containing HVACPath on success or error details on failure
        """
        session = None
        try:
            components = drawing_data.get('components', [])
            segments = drawing_data.get('segments', [])
            
            if len(components) < 2:
                raise ValueError("Need at least 2 components to create HVAC path")
            
            if len(segments) == 0:
                raise ValueError("Need at least 1 segment to connect components")
            
            from models.database import get_hvac_session
            with get_hvac_session() as session:
                # Create HVAC components in database with auto-linking to mechanical units
                db_components = {}
                for comp_data in components:
                    component_type = comp_data.get('component_type', 'unknown')
                    
                    hvac_comp = HVACComponent(
                        project_id=project_id,
                        drawing_id=comp_data.get('drawing_id', 0),
                        page_number=comp_data.get('page_number', 1),  # Store page for multi-page PDFs
                        name=f"{component_type.upper()}-{len(db_components)+1}",
                        component_type=component_type,
                        x_position=comp_data.get('x', 0),
                        y_position=comp_data.get('y', 0),
                        # Provide a sensible default A-weighted level so a path can be calculated
                        # even when mechanical schedules are not linked yet.
                        noise_level=comp_data.get('noise_level')
                                    or DEFAULT_COMPONENT_NOISE_LEVELS.get(component_type.lower(), 50.0),
                        cfm=comp_data.get('cfm') or get_default_cfm_for_component(component_type)
                    )
                    session.add(hvac_comp)
                    session.flush()  # Get ID
                    # Link back to drawing component data so overlays get DB IDs
                    try:
                        comp_data['db_component_id'] = hvac_comp.id
                        comp_data['hvac_component_id'] = hvac_comp.id
                    except Exception:
                        pass
                    
                    # Auto-link with mechanical unit if possible
                    try:
                        matched_unit = self.find_matching_mechanical_unit(hvac_comp, project_id)
                        if matched_unit:
                            # Store reference for path primary source if this is first component (likely source)
                            if len(db_components) == 0:
                                import os
                                if env_flag('HVAC_DEBUG_EXPORT'):
                                    logger.debug("DEBUG: Linking primary source component '%s' to mechanical unit '%s'", hvac_comp.name, matched_unit.name)
                    except Exception as e:
                        import os
                        if env_flag('HVAC_DEBUG_EXPORT'):
                            logger.debug("DEBUG: Auto-linking failed for component '%s': %s", hvac_comp.name, e)
                    
                    db_components[len(db_components)] = hvac_comp
                
                # Create HVAC path with mechanical unit integration
                source_comp = db_components[0]
                terminal_comp = db_components[len(db_components)-1]
                
                # Try to find mechanical unit for primary source (for enrichment only)
                primary_source_unit_id = None
                try:
                    matched_unit = self.find_matching_mechanical_unit(source_comp, project_id)
                    if matched_unit:
                        primary_source_unit_id = matched_unit.id
                        import os
                        if env_flag('HVAC_DEBUG_EXPORT'):
                            logger.debug("DEBUG: Matched primary source component '%s' to mechanical unit '%s' for spectrum enrichment", source_comp.name, matched_unit.name)
                except Exception as e:
                    import os
                    if env_flag('HVAC_DEBUG_EXPORT'):
                        logger.debug("DEBUG: Could not match primary source to mechanical unit: %s", e)
                
                # Derive drawing_set_id from the first component's drawing
                drawing_set_id = None
                try:
                    if source_comp.drawing_id:
                        from models.drawing import Drawing
                        drawing = session.query(Drawing).filter(Drawing.id == source_comp.drawing_id).first()
                        if drawing and hasattr(drawing, 'drawing_set_id'):
                            drawing_set_id = drawing.drawing_set_id
                except Exception as e:
                    import os
                    if env_flag('HVAC_DEBUG_EXPORT'):
                        logger.debug("DEBUG: Could not derive drawing_set_id: %s", e)
                
                hvac_path = HVACPath(
                    project_id=project_id,
                    name=f"Path: {source_comp.component_type.upper()} to {terminal_comp.component_type.upper()}",
                    description=f"HVAC path from {source_comp.name} to {terminal_comp.name}",
                    path_type='supply',
                    # Store the HVACComponent as the primary source per schema
                    primary_source_id=source_comp.id,
                    # Auto-assign drawing set from source component's drawing
                    drawing_set_id=drawing_set_id
                )
                session.add(hvac_path)
                session.flush()  # Get ID
                
                # Create segments using actual connections from drawing
                created_segments: List[HVACSegment] = []
                import os
                debug_enabled = env_flag('HVAC_DEBUG_EXPORT')
                if debug_enabled:
                    logger.debug("DEBUG_PATH: Creating %s segments from drawing data:", len(segments))
                for i, seg_data in enumerate(segments):
                    if debug_enabled:
                        logger.debug("DEBUG_PATH: Segment %s data keys: %s", i, list(seg_data.keys()))
                        logger.debug("DEBUG_PATH: Segment %s length_real: %s", i, seg_data.get('length_real', 'MISSING'))
                        logger.debug("DEBUG_PATH: Segment %s duct_width: %s", i, seg_data.get('duct_width', 'MISSING'))
                        logger.debug("DEBUG_PATH: Segment %s duct_height: %s", i, seg_data.get('duct_height', 'MISSING'))
                    # Find the actual connected components
                    from_comp_id = None
                    to_comp_id = None
                    
                    # Find from_component
                    if seg_data.get('from_component'):
                        from_comp_data = seg_data['from_component']
                        for comp_idx, db_comp in db_components.items():
                            if (db_comp.x_position == from_comp_data.get('x', 0) and 
                                db_comp.y_position == from_comp_data.get('y', 0) and
                                db_comp.component_type == from_comp_data.get('component_type', 'unknown')):
                                from_comp_id = db_comp.id
                                break
                    
                    # Find to_component
                    if seg_data.get('to_component'):
                        to_comp_data = seg_data['to_component']
                        for comp_idx, db_comp in db_components.items():
                            if (db_comp.x_position == to_comp_data.get('x', 0) and 
                                db_comp.y_position == to_comp_data.get('y', 0) and
                                db_comp.component_type == to_comp_data.get('component_type', 'unknown')):
                                to_comp_id = db_comp.id
                                break
                    
                    # Only create segment if BOTH endpoints are resolved to satisfy NOT NULL FKs
                    if from_comp_id is not None and to_comp_id is not None:
                        # Get CFM from source component, fallback to defaults
                        from_comp = next((c for c in db_components.values() if c.id == from_comp_id), None)
                        segment_cfm = DEFAULT_CFM_FALLBACK
                        cfm_source = "fallback"
                        
                        if from_comp and hasattr(from_comp, 'cfm') and from_comp.cfm:
                            segment_cfm = from_comp.cfm
                            cfm_source = "component_cfm"
                        elif from_comp and hasattr(from_comp, 'component_type'):
                            segment_cfm = get_default_cfm_for_component(from_comp.component_type)
                            cfm_source = f"default_for_{from_comp.component_type}"
                        
                        # Debug CFM assignment
                        logger.debug("DEBUG_CFM: Segment %s CFM assignment:", i + 1)
                        logger.debug("DEBUG_CFM:   From component: %s", from_comp.component_type if from_comp else 'None')
                        logger.debug("DEBUG_CFM:   Component CFM: %s", getattr(from_comp, 'cfm', 'None') if from_comp else 'None')
                        logger.debug("DEBUG_CFM:   CFM source: %s", cfm_source)
                        logger.debug("DEBUG_CFM:   Final segment CFM: %s", segment_cfm)
                            
                        hvac_segment = HVACSegment(
                            hvac_path_id=hvac_path.id,
                            from_component_id=from_comp_id,
                            to_component_id=to_comp_id,
                            length=seg_data.get('length_real', 0),
                            segment_order=i+1,
                            # Persist duct dimensions from drawing if present; otherwise defaults
                            duct_width=seg_data.get('duct_width') or DEFAULT_DUCT_WIDTH_IN,
                            duct_height=seg_data.get('duct_height') or DEFAULT_DUCT_HEIGHT_IN,
                            duct_shape='rectangular',
                            duct_type='sheet_metal',
                            flow_rate=segment_cfm
                        )
                        session.add(hvac_segment)
                        session.flush()  # Ensure ID is available for linking
                        try:
                            seg_data['db_segment_id'] = hvac_segment.id
                            seg_data['hvac_segment_id'] = hvac_segment.id
                        except Exception:
                            pass
                        created_segments.append(hvac_segment)
                    else:
                        # Fallback: if neither endpoint matched by exact equality, try position/type match
                        # to be resilient to dict identity differences between overlay and calculator
                        fc = seg_data.get('from_component') or {}
                        tc = seg_data.get('to_component') or {}
                        def match_id_by_pos(cdict):
                            for _, db_comp in db_components.items():
                                if (db_comp.x_position == cdict.get('x', 0) and
                                    db_comp.y_position == cdict.get('y', 0) and
                                    db_comp.component_type == cdict.get('component_type', 'unknown')):
                                    return db_comp.id
                            return None
                        from_comp_id = match_id_by_pos(fc)
                        to_comp_id = match_id_by_pos(tc)
                        if from_comp_id is not None and to_comp_id is not None:
                            # Get CFM from fallback logic too
                            from_comp = next((c for c in db_components.values() if c.id == from_comp_id), None)
                            segment_cfm = DEFAULT_CFM_FALLBACK
                            if from_comp and hasattr(from_comp, 'cfm') and from_comp.cfm:
                                segment_cfm = from_comp.cfm
                            elif from_comp and hasattr(from_comp, 'component_type'):
                                segment_cfm = get_default_cfm_for_component(from_comp.component_type)
                                
                            hvac_segment = HVACSegment(
                                hvac_path_id=hvac_path.id,
                                from_component_id=from_comp_id,
                                to_component_id=to_comp_id,
                                length=seg_data.get('length_real', 0),
                                segment_order=i+1,
                                duct_width=seg_data.get('duct_width') or DEFAULT_DUCT_WIDTH_IN,
                                duct_height=seg_data.get('duct_height') or DEFAULT_DUCT_HEIGHT_IN,
                                duct_shape='rectangular',
                                duct_type='sheet_metal',
                                flow_rate=segment_cfm
                            )
                            session.add(hvac_segment)
                            session.flush()  # Ensure ID is available for linking
                            try:
                                seg_data['db_segment_id'] = hvac_segment.id
                                seg_data['hvac_segment_id'] = hvac_segment.id
                            except Exception:
                                pass
                            created_segments.append(hvac_segment)
                        else:
                            if self.debug_export_enabled:
                                logger.debug("DEBUG: Skipping segment %s creation - endpoints not both resolved (from=%s, to=%s)", i, from_comp_id, to_comp_id)
                
                # Reorder segments by connectivity from source to terminal
                try:
                    ordered = self._order_segments_by_connectivity(created_segments, preferred_source_component_id=getattr(source_comp, 'id', None))
                    for idx, seg in enumerate(ordered):
                        seg.segment_order = idx + 1
                    logger.debug("DEBUG: Reordered %s segments by connectivity from source -> terminal", len(ordered))
                except Exception as e:
                    logger.warning("Failed to reorder segments by connectivity: %s", e)

                
                # Session commit handled by context manager
                
                # Calculate noise for the new path (uses any saved source/receiver if available later)
                self.calculate_path_noise(hvac_path.id)
                
                return CalculationResult.success(
                    hvac_path,
                    metadata={
                        'components_created': len(db_components),
                        'segments_created': len(created_segments),
                        'mechanical_unit_linked': primary_source_unit_id is not None
                    }
                )
            
        except Exception as e:
            self.debug_logger.error('PathCalculator', 'Error creating HVAC path', error=e)
            return CalculationResult.error(f"Failed to create HVAC path: {str(e)}")
    
    def calculate_path_noise(self, path_id: int, debug: bool = False, origin: str = "user") -> PathAnalysisResult:
        """
        Calculate noise for a specific HVAC path with validation
        
        Args:
            path_id: HVAC path ID
            
        Returns:
            PathAnalysisResult with calculation details
        """
        from .hvac_validation import HVACValidationFramework
        # Delineated banner for calculator start
        try:
            if getattr(self, 'debug_export_enabled', False):
                logger.debug("\n===== [PATH CALCULATOR] START | origin=%s | path_id=%s =====", origin, path_id)
        except Exception:
            pass
        logger.debug("-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-")
        logger.debug("DEBUG_PATH_CALCULATOR: Starting NEW path noise calculation")
        logger.debug("-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-")
        # Pre-calculation validation
        validation_framework = HVACValidationFramework(self.project_id)
        
        try:
            from models.database import get_hvac_session
            with get_hvac_session() as session:
                path = session.query(HVACPath).filter(HVACPath.id == path_id).first()
                if path:
                    validation_result = validation_framework.validate_path(path)
                    

                    logger.debug("DEBUG: Pre-calculation validation - Valid: %s", validation_result.is_valid)
                    if validation_result.errors:
                        logger.debug("DEBUG: Validation errors: %s", validation_result.errors)
                    if validation_result.warnings:
                        logger.debug("DEBUG: Validation warnings: %s", validation_result.warnings)
                    
                    # Log validation issues but don't stop calculation unless critical
                    if not validation_result.is_valid and any("None" in error or "must have" in error for error in validation_result.errors):
                        logger.warning("Critical validation failure: %s", validation_result.errors)
                        # Return empty result for critical failures - need to check PathAnalysisResult structure
                        pass  # Continue with normal calculation for now
                        
        except Exception as e:
            if self.debug_export_enabled:
                logger.debug("DEBUG: Validation check failed: %s", e)
        
        session = None
        try:
            session = get_session()
            hvac_path = session.query(HVACPath).filter(HVACPath.id == path_id).first()
            
            if not hvac_path:
                raise ValueError(f"HVAC path with ID {path_id} not found")
            
            # Build path data for calculation
            # Thread origin via environment for downstream builders
            try:
                os.environ['HVAC_CALC_ORIGIN'] = origin or 'user'
            except Exception:
                pass
            try:
                logger.debug("--------------------------------")
                logger.debug("DEBUG_PATH_CALCULATOR: Building path data from database")
                logger.debug("--------------------------------")
                path_data = self.build_path_data_from_db(hvac_path)
            finally:
                try:
                    del os.environ['HVAC_CALC_ORIGIN']
                except Exception:
                    pass
            
            if not path_data:
                raise ValueError("Could not build path data from database")
            
            # Perform calculation with enhanced debugging
            if self.debug_export_enabled:
                logger.debug("DEBUG: Pre-calculation path_data structure:")
                logger.debug("DEBUG: - Source component: %s", str(path_data.get('source_component', {}))[:100])
                logger.debug("DEBUG: - Terminal component: %s", path_data.get('terminal_component', {}))
                logger.debug("DEBUG: - Segments count: %s", len(path_data.get('segments', [])))
                for i, seg in enumerate(path_data.get('segments', [])):
                    logger.debug("DEBUG: - Segment %s: length=%s, flow_rate=%s, duct=%sx%s", i + 1, seg.get('length'), seg.get('flow_rate'), seg.get('duct_width'), seg.get('duct_height'))
                
            receiver_params = build_receiver_params(hvac_path, session)
            calc_results = self.noise_calculator.calculate_hvac_path_noise(
                path_data, debug=debug, origin=origin, path_id=str(path_id), receiver=receiver_params)
            
            if self.debug_export_enabled:
                logger.debug("DEBUG: Post-calculation results:")
                logger.debug("DEBUG: - Source noise: %s dB(A)", calc_results.get('source_noise'))
                logger.debug("DEBUG: - Terminal noise: %s dB(A)", calc_results.get('terminal_noise'))
                logger.debug("DEBUG: - Calculation valid: %s", calc_results.get('calculation_valid'))
                logger.debug("DEBUG: - Error: %s", calc_results.get('error'))
                logger.debug("DEBUG: - Path segments count: %s", len(calc_results.get('path_segments', [])))
                if calc_results.get('warnings'):
                    logger.debug("DEBUG: - Warnings: %s", calc_results.get('warnings'))
            
            # Optional debug export
            try:
                if getattr(self, 'debug_export_enabled', False):
                    self._debug_export_path_result(hvac_path, path_data, calc_results)
            except Exception as e:
                logger.warning("Failed to export debug data for path %s: %s", hvac_path.id, e)
            
            # Update database with results
            if calc_results['calculation_valid']:
                # Room level and NC (from receiver Lp) when corrected; otherwise terminal Lw, flagged by nc_basis
                hvac_path.calculated_noise = saved_noise_dba(calc_results)
                hvac_path.calculated_nc = calc_results['nc_rating']
                hvac_path.nc_basis = calc_results.get('nc_basis', 'Lw')
                hvac_path.terminal_lw_nc = calc_results.get('terminal_lw_nc')
                session.commit()
            
            # Create result object
            if self.debug_export_enabled:
                logger.debug("DEBUG: Creating PathAnalysisResult with:")
                logger.debug("DEBUG: - calc_results['calculation_valid']: %s", calc_results['calculation_valid'])
                logger.debug("DEBUG: - calc_results['source_noise']: %s", calc_results['source_noise'])
                logger.debug("DEBUG: - calc_results['terminal_noise']: %s", calc_results['terminal_noise'])
            
            result = PathAnalysisResult(
                path_id=path_id,
                path_name=hvac_path.name,
                source_noise=calc_results['source_noise'],
                terminal_noise=calc_results['terminal_noise'],
                total_attenuation=calc_results['total_attenuation'],
                nc_rating=calc_results['nc_rating'],
                calculation_valid=calc_results['calculation_valid'],
                segment_results=calc_results['path_segments'],
                warnings=list(path_data.get('flow_warnings') or []) + list(calc_results.get('warnings', [])),
                error_message=calc_results.get('error'),
                debug_log=calc_results.get('debug_log'),
                nc_basis=calc_results.get('nc_basis', 'Lw'),
                terminal_lw_nc=calc_results.get('terminal_lw_nc'),
                terminal_lw_spectrum=calc_results.get('terminal_lw_spectrum') or calc_results.get('octave_band_spectrum'),
                receiver_lp_spectrum=calc_results.get('receiver_lp_spectrum'),
                receiver_lp_dba=calc_results.get('receiver_lp_dba'),
                receiver_correction_applied=bool(calc_results.get('receiver_correction_applied')),
                receiver_equation=calc_results.get('receiver_equation'),
            )
            
            session.close()
            try:
                if getattr(self, 'debug_export_enabled', False):
                    logger.debug("===== [PATH CALCULATOR] END   | origin=%s | valid=%s | nc=%s | terminal=%.1f dB(A) =====\n", origin, result.calculation_valid, result.nc_rating, result.terminal_noise)
            except Exception:
                pass
            return result
            
        except Exception as e:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
            end_result = PathAnalysisResult(
                path_id=path_id,
                path_name=f"Path {path_id}",
                source_noise=0,
                terminal_noise=0,
                total_attenuation=0,
                nc_rating=0,
                calculation_valid=False,
                segment_results=[],
                warnings=[],
                error_message=str(e)
            )
            try:
                if getattr(self, 'debug_export_enabled', False):
                    logger.debug("===== [PATH CALCULATOR] END   | origin=%s | valid=%s | error=1 =====\n", origin, end_result.calculation_valid)
            except Exception:
                pass
            return end_result
    
    def calculate_all_project_paths(self, project_id: int) -> List[PathAnalysisResult]:
        """
        Calculate noise for all HVAC paths in a project
        
        Args:
            project_id: Project ID
            
        Returns:
            List of PathAnalysisResult objects
        """
        results = []
        
        session = None
        try:
            session = get_session()
            hvac_paths = session.query(HVACPath).filter(
                HVACPath.project_id == project_id
            ).all()
            
            for hvac_path in hvac_paths:
                # Mark as background-origin for batch calculations
                os.environ['HVAC_CALC_ORIGIN'] = 'background'
                try:
                    result = self.calculate_path_noise(hvac_path.id, origin='background')
                finally:
                    try:
                        del os.environ['HVAC_CALC_ORIGIN']
                    except Exception:
                        pass
                results.append(result)
            
            session.close()
            
        except Exception as e:
            logger.error("Error calculating project paths: %s", e)
        
        return results
    
    def recalculate_paths_missing_nc_basis(self, project_id: int) -> int:
        """Recalculate saved paths whose NC predates the receiver room correction.

        Paths saved before the fix have ``nc_basis`` NULL and a ``calculated_nc``
        rated on terminal sound power. Returns the number of paths recalculated.
        """
        session = None
        try:
            session = get_session()
            path_ids = [pid for (pid,) in session.query(HVACPath.id).filter(
                HVACPath.project_id == project_id,
                HVACPath.nc_basis.is_(None),
            ).all()]
        except Exception as e:
            logger.error("Error finding paths to recalculate: %s", e)
            return 0
        finally:
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass

        for pid in path_ids:
            self.calculate_path_noise(pid, origin='background')
        return len(path_ids)

    def build_path_data_from_db(self, hvac_path: HVACPath) -> CalculationResult[Dict]:
        """
        Build path data structure from database HVAC path
        
        Args:
            hvac_path: HVACPath database object
            
        Returns:
            Path data dictionary for noise calculation
        """
        logger.debug("-=-=--=-=-=-=-=--=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-")
        logger.debug("DEBUG_ENTRY: build_path_data_from_db called")
        logger.debug("-=-=--=-=-=-=-=--=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-=-")
        logger.debug("DEBUG_ENTRY: hvac_path type: %s", type(hvac_path))
        logger.debug("DEBUG_ENTRY: hvac_path id: %s", getattr(hvac_path, 'id', 'None'))
        
        # Always refetch the path with eager-loaded relationships to avoid
        # lazy-loading on detached instances coming from the UI layer.
        try:
            original_obj = hvac_path
            path_id = getattr(hvac_path, 'id', None) if not isinstance(hvac_path, int) else int(hvac_path)
            if path_id is None:
                raise ValueError("HVACPath id is required to build path data")
            
            logger.debug("DEBUG_ENTRY: Using path_id: %s", path_id)
            
            from models.database import get_hvac_session
            with get_hvac_session() as session:
                hvac_path = (
                    session.query(HVACPath)
                    .options(
                        selectinload(HVACPath.segments).selectinload(HVACSegment.from_component),
                        selectinload(HVACPath.segments).selectinload(HVACSegment.to_component),
                        selectinload(HVACPath.segments).selectinload(HVACSegment.fittings),
                        selectinload(HVACPath.primary_source),
                        selectinload(HVACPath.primary_source_unit),
                    )
                    .filter(HVACPath.id == path_id)
                    .first()
                )
                
                if not hvac_path:
                    # Not visible in a new session (likely uncommitted). Build from provided objects.
                    return self._build_path_data_fallback(original_obj)
                # If new-session read shows no segments (likely not committed yet),
                # fall back to building from the provided in-session objects.
                try:
                    if not hvac_path.segments or len(hvac_path.segments) == 0:
                        return self._build_path_data_fallback(original_obj)
                except Exception:
                    pass
                # Build all path data within the session context to avoid detached instances
                return self._build_path_data_within_session(hvac_path, session)
                
        except Exception as e:
            if self.debug_export_enabled:
                logger.debug("DEBUG: Database path fetch failed: %s", e)
            # Fall through and try with the provided object
        
        # Fallback: try to build with the provided object (might be detached)
        return self._build_path_data_fallback(hvac_path)

    def _build_path_data_within_session(self, hvac_path: HVACPath, session) -> Optional[Dict]:
        """Build path data within an active database session to avoid detached instances"""
        logger.debug("DEBUG_LEGACY: _build_path_data_within_session called for path %s", getattr(hvac_path, 'id', 'unknown'))
        # PathDataBuilder is the standard builder. HVAC_USE_PATH_DATA_BUILDER=0 is
        # an explicit opt-out to the legacy builder below, for comparing results
        # only. The legacy builder is also used if PathDataBuilder fails.
        use_pdb = env_flag('HVAC_USE_PATH_DATA_BUILDER', default=True)
        if use_pdb:
            try:
                from .path_data_builder import PathDataBuilder
                # Wire dependencies
                segment_builder = self._build_segment_data
                mechanical_unit_finder = self.find_matching_mechanical_unit
                pdb = PathDataBuilder(self.debug_logger, segment_builder, mechanical_unit_finder)
                # Build ordered segments first using existing ordering logic
                segments = hvac_path.segments
                logger.debug("DEBUG_PDB: Number of segments: %s", len(segments) if segments else 0)
                try:
                    preferred_source_id = getattr(hvac_path, 'primary_source_id', None)
                    # Get explicit element sequence if available
                    element_sequence = None
                    if hasattr(hvac_path, 'get_element_sequence'):
                        try:
                            element_sequence = hvac_path.get_element_sequence()
                        except Exception:
                            pass
                    segments = self.order_segments_for_path(list(segments), preferred_source_id, element_sequence)
                except Exception as _e:
                    if self.debug_export_enabled:
                        logger.debug("DEBUG_PDB: Using stored segment order; connectivity ordering failed: %s", _e)
                # Validation framework for range checks
                try:
                    from .hvac_validation import HVACValidationFramework
                    validation_framework = HVACValidationFramework(self.project_id)
                except Exception:
                    validation_framework = None
                path_data = pdb.build_path_data(hvac_path, segments, validation_framework, session)
                if path_data is not None:
                    # Same segment flow rules as the legacy builder: keep each
                    # saved flow, inherit upstream flow where none was saved,
                    # and report flow that rises along the path.
                    try:
                        from .path_data_builder import inject_silencer_elements
                        source_cfm = (path_data.get('source_component') or {}).get('flow_rate')
                        source_cfm = float(source_cfm) if isinstance(source_cfm, (int, float)) else 0.0
                        effective_origin = os.environ.get('HVAC_CALC_ORIGIN') or 'user'
                        effective_path_id = int(getattr(hvac_path, 'id', 0) or 0)
                        flowed = self._build_segments_with_flow_propagation(
                            segments, source_cfm, effective_origin, effective_path_id)
                        path_data['segments'] = inject_silencer_elements(flowed, hvac_path, session)
                        path_data['flow_warnings'] = list(getattr(self, 'last_flow_warnings', []) or [])
                    except Exception as _fe:
                        logger.debug("DEBUG_PDB: segment flow propagation failed: %s; keeping builder segments", _fe)
                        path_data.setdefault('flow_warnings', [])
                    # Enhanced debug export
                    if self.debug_export_enabled:
                        self._export_enhanced_debug_data(hvac_path, path_data)
                    logger.debug("DEBUG_PDB: PathDataBuilder successfully built path data")
                    return path_data
                else:
                    logger.debug("DEBUG_PDB: PathDataBuilder returned None — falling back to legacy method")
            except Exception as _e:
                logger.debug("DEBUG_PDB: PathDataBuilder failed with error: %s; falling back to legacy method", _e)
        else:
            logger.debug("DEBUG_LEGACY: HVAC_USE_PATH_DATA_BUILDER is off - using the legacy path data builder")
        
        try:
            from models.mechanical import MechanicalUnit
            
            path_data = {
                'source_component': {},
                'terminal_component': {},
                'segments': []
            }
            
            segments = hvac_path.segments
            logger.debug("DEBUG_LEGACY: Number of segments: %s", len(segments) if segments else 0)
            if not segments:
                logger.debug("DEBUG_LEGACY: No segments found, returning None")
                return None
            
            # Ensure segments are ordered by actual connectivity or explicit sequence
            try:
                preferred_source_id = getattr(hvac_path, 'primary_source_id', None)
                # Get explicit element sequence if available
                element_sequence = None
                if hasattr(hvac_path, 'get_element_sequence'):
                    try:
                        element_sequence = hvac_path.get_element_sequence()
                    except Exception:
                        pass
                segments = self.order_segments_for_path(list(segments), preferred_source_id, element_sequence)
            except Exception as e:
                if self.debug_export_enabled:
                    logger.debug("DEBUG: Using stored segment order; connectivity ordering failed: %s", e)

            # Get source: prefer explicit HVACComponent relationship; otherwise derive from MechanicalUnit or first component
            source_cfm = None  # set from the source component when one is linked
            source_comp = getattr(hvac_path, 'primary_source', None)
            
            logger.debug("DEBUG_SOURCE_SELECTION: Source component selection logic:")
            logger.debug("DEBUG_SOURCE_SELECTION:   hvac_path.primary_source: %s", source_comp)
            logger.debug("DEBUG_SOURCE_SELECTION:   hvac_path.primary_source_id: %s", getattr(hvac_path, 'primary_source_id', None))
            logger.debug("DEBUG_SOURCE_SELECTION:   hvac_path.id: %s", getattr(hvac_path, 'id', None))
            logger.debug("DEBUG_SOURCE_SELECTION:   IMPORTANT: The configured primary source is ELBOW-1 (ID: 5)")
            logger.debug("DEBUG_SOURCE_SELECTION:   ELBOW-1 is a passive component - it will inherit CFM from upstream active components")
            logger.debug("DEBUG_SOURCE_SELECTION:   The actual CFM source should be RF 1-1 (ID: 197) - the active fan component")
            
            if source_comp is not None:
                # Enhanced debugging for source component in legacy method
                logger.debug("DEBUG_LEGACY_SOURCE: Source component found:")
                logger.debug("DEBUG_LEGACY_SOURCE:   Type: %s", type(source_comp))
                logger.debug("DEBUG_LEGACY_SOURCE:   ID: %s", getattr(source_comp, 'id', 'None'))
                logger.debug("DEBUG_LEGACY_SOURCE:   Name: %s", getattr(source_comp, 'name', 'None'))
                logger.debug("DEBUG_LEGACY_SOURCE:   Component type: %s", getattr(source_comp, 'component_type', 'None'))
                logger.debug("DEBUG_LEGACY_SOURCE:   Noise level: %s", getattr(source_comp, 'noise_level', 'None'))
                logger.debug("DEBUG_LEGACY_SOURCE:   CFM attribute: %s", getattr(source_comp, 'cfm', 'None'))
                logger.debug("DEBUG_LEGACY_SOURCE:   Has CFM attr: %s", hasattr(source_comp, 'cfm'))
                
                # Try to refresh the object from database
                try:
                    session.refresh(source_comp)
                    logger.debug("DEBUG_LEGACY_SOURCE: After refresh - CFM: %s", getattr(source_comp, 'cfm', 'None'))
                except Exception as e:
                    logger.debug("DEBUG_LEGACY_SOURCE: Could not refresh object: %s", e)
                
                # Try direct database query
                try:
                    from models.hvac import HVACComponent
                    db_comp = session.query(HVACComponent).filter(HVACComponent.id == source_comp.id).first()
                    if db_comp:
                        logger.debug("DEBUG_LEGACY_SOURCE: Direct DB query - CFM: %s", db_comp.cfm)
                        logger.debug("DEBUG_LEGACY_SOURCE: Direct DB query - Component name: %s", db_comp.name)
                        logger.debug("DEBUG_LEGACY_SOURCE: Direct DB query - Component type: %s", db_comp.component_type)
                        logger.debug("DEBUG_LEGACY_SOURCE: Direct DB query - All CFM-related fields:")
                        logger.debug("DEBUG_LEGACY_SOURCE:   cfm: %s", db_comp.cfm)
                        logger.debug("DEBUG_LEGACY_SOURCE:   airflow_cfm: %s", getattr(db_comp, 'airflow_cfm', 'No airflow_cfm field'))
                        logger.debug("DEBUG_LEGACY_SOURCE:   flow_rate: %s", getattr(db_comp, 'flow_rate', 'No flow_rate field'))
                    else:
                        logger.debug("DEBUG_LEGACY_SOURCE: Direct DB query - Component not found")
                except Exception as e:
                    logger.debug("DEBUG_LEGACY_SOURCE: Direct DB query failed: %s", e)
                
                # Seed from component; attempt to enrich with Mechanical Unit spectrum by matching
                if self.debug_export_enabled:
                    try:
                        logger.debug("DEBUG: Source component present: %s", {'id': getattr(source_comp, 'id', None), 'type': getattr(source_comp, 'component_type', None), 'noise_level': getattr(source_comp, 'noise_level', None), 'cfm': getattr(source_comp, 'cfm', None)})
                    except Exception:
                        pass
                
                # FIXED: Handle passive component CFM calculation
                source_cfm = getattr(source_comp, 'cfm', None)
                source_type = getattr(source_comp, 'component_type', '')
                
                # Check if this is a passive component that should inherit CFM from upstream
                passive_components = ['elbow', 'junction', 'tee', 'reducer', 'damper', 'silencer']
                is_passive = source_type.lower() in passive_components
                
                logger.debug("DEBUG_LEGACY_SOURCE: Component analysis:")
                logger.debug("DEBUG_LEGACY_SOURCE:   Component type: %s", source_type)
                logger.debug("DEBUG_LEGACY_SOURCE:   Is passive component: %s", is_passive)
                logger.debug("DEBUG_LEGACY_SOURCE:   Original CFM: %s", source_cfm)
                
                if is_passive and (source_cfm is None or source_cfm == 0):
                    # For passive components, find upstream active component
                    logger.debug("DEBUG_LEGACY_SOURCE: Passive component detected - finding upstream active component")
                    
                    # Look for active components in the path segments
                    active_cfm = None
                    for segment in segments:
                        from_comp = getattr(segment, 'from_component', None)
                        if from_comp:
                            from_type = getattr(from_comp, 'component_type', '')
                            from_cfm = getattr(from_comp, 'cfm', None)
                            
                            # Check if this is an active component (fan, ahu, etc.)
                            active_components = ['fan', 'ahu', 'unit', 'blower', 'compressor']
                            is_active = from_type.lower() in active_components
                            
                            logger.debug("DEBUG_LEGACY_SOURCE:   Checking component %s (%s): CFM=%s, Active=%s", getattr(from_comp, 'id', 'unknown'), from_type, from_cfm, is_active)
                            
                            if is_active and from_cfm and from_cfm > 0:
                                active_cfm = from_cfm
                                logger.debug("DEBUG_LEGACY_SOURCE:   Found active component with CFM: %s", active_cfm)
                                break
                    
                    if active_cfm:
                        source_cfm = active_cfm
                        logger.debug("DEBUG_LEGACY_SOURCE:   Using inherited CFM from active component: %s", source_cfm)
                    else:
                        # Emit explicit warning and fall back to conservative default
                        try:
                            from .hvac_constants import DEFAULT_CFM_FALLBACK as _DEFAULT_CFM
                        except Exception:
                            _DEFAULT_CFM = 500.0
                        logger.warning("Passive source has no upstream active CFM; falling back to default %.1f CFM", float(_DEFAULT_CFM))
                        source_cfm = source_cfm or _DEFAULT_CFM
                
                logger.debug("DEBUG_LEGACY_SOURCE: Final CFM value: %s", source_cfm)
                
                path_data['source_component'] = {
                    'component_type': source_comp.component_type,
                    'noise_level': source_comp.noise_level,
                    'flow_rate': source_cfm  # FIXED: Include CFM value
                }
                
                # Debug the source component data structure
                logger.debug("DEBUG_LEGACY_SOURCE_DATA: Created source_component data:")
                logger.debug("DEBUG_LEGACY_SOURCE_DATA:   Keys: %s", list(path_data['source_component'].keys()))
                logger.debug("DEBUG_LEGACY_SOURCE_DATA:   Full data: %s", path_data['source_component'])
                logger.debug("DEBUG_LEGACY_SOURCE_DATA:   flow_rate value: %s", path_data['source_component']['flow_rate'])
                logger.debug("DEBUG_LEGACY_SOURCE_DATA:   flow_rate type: %s", type(path_data['source_component']['flow_rate']))
                try:
                    unit = self.resolve_source_unit(hvac_path, source_comp)
                except Exception:
                    unit = None
                bands_set = False
                path_pt = getattr(hvac_path, 'path_type', None) or 'supply'
                src_pref = getattr(source_comp, 'mechanical_noise_origin', None) or 'auto'
                if unit is not None:
                    try:
                        octave_bands, origin = mechanical_unit_spectrum_for_path(
                            unit, path_pt, src_pref
                        )
                        if self.debug_export_enabled:
                            logger.debug("DEBUG: MU '%s' band origin: %s has_bands= %s", unit.name, origin, bool(octave_bands))
                        path_data['source_component']['octave_band_levels'] = octave_bands
                        if origin:
                            path_data['source_component']['spectrum_origin'] = origin
                        bands_set = bool(octave_bands)
                        if self.debug_export_enabled:
                            logger.debug("DEBUG: Enriched source from matched Mechanical Unit '%s' with bands: %s", unit.name, octave_bands)
                    except Exception as e:
                        if self.debug_export_enabled:
                            logger.debug("DEBUG: Failed to enrich source with Mechanical Unit bands: %s", e)
                # Fallback: if primary source had no MU bands, try the first segment's from_component (likely the fan)
                if not bands_set:
                    try:
                        first_seg = segments[0] if segments else None
                        from_comp = getattr(first_seg, 'from_component', None) if first_seg else None
                        if from_comp is not None:
                            if self.debug_export_enabled:
                                logger.debug("DEBUG: Fallback to first segment's from_component for MU bands: %s", {'id': getattr(from_comp, 'id', None), 'type': getattr(from_comp, 'component_type', None), 'name': getattr(from_comp, 'name', None)})
                            mu2 = self.find_matching_mechanical_unit(from_comp, getattr(hvac_path, 'project_id', self.project_id))
                            if mu2 is not None:
                                bands2, origin2 = mechanical_unit_spectrum_for_path(
                                    mu2, path_pt, src_pref
                                )
                                if bands2:
                                    # Preserve the original CFM value when overwriting with mechanical unit data
                                    original_cfm = path_data['source_component'].get('flow_rate', None)
                                    logger.debug("DEBUG_LEGACY_OVERWRITE: Preserving CFM value: %s", original_cfm)
                                    
                                    path_data['source_component'] = {
                                        'component_type': getattr(mu2, 'unit_type', None) or 'unit',
                                        'noise_level': getattr(mu2, 'base_noise_dba', None),
                                        'octave_band_levels': bands2,
                                        'flow_rate': original_cfm,  # FIXED: Preserve CFM value
                                    }
                                    if origin2:
                                        path_data['source_component']['spectrum_origin'] = origin2
                                    if self.debug_export_enabled:
                                        logger.debug("DEBUG: Fallback MU match '%s' provided bands: %s", mu2.name, bands2)
                    except Exception as e:
                        if self.debug_export_enabled:
                            logger.debug("DEBUG: Fallback MU band extraction failed: %s", e)
            else:
                # 1) The library unit picked as this path's source, if any
                unit = self.resolve_source_unit(hvac_path, None)

                # 2) If no direct unit link, try to match a MechanicalUnit to the first component
                matched_by_name = None
                try:
                    first_segment = segments[0]
                    if first_segment.from_component:
                        matched_by_name = self.find_matching_mechanical_unit(first_segment.from_component, getattr(hvac_path, 'project_id', self.project_id))
                except Exception:
                    matched_by_name = None

                unit = unit or matched_by_name

                if unit is not None:
                    path_pt = getattr(hvac_path, 'path_type', None) or 'supply'
                    psid = getattr(hvac_path, 'primary_source_unit_id', None)
                    if psid is not None and getattr(unit, 'id', None) == psid:
                        mu_pref = 'auto'
                    else:
                        fc0 = segments[0].from_component if segments else None
                        mu_pref = getattr(fc0, 'mechanical_noise_origin', None) or 'auto'
                    octave_bands, origin = mechanical_unit_spectrum_for_path(
                        unit, path_pt, mu_pref
                    )
                    if self.debug_export_enabled:
                        logger.debug("DEBUG: MU '%s' band origin: %s has_bands= %s", unit.name, origin, bool(octave_bands))
                    
                    # Do not derive A-weighted level from spectrum here; the engine uses the spectrum directly
                    noise_level = getattr(unit, 'base_noise_dba', None)
                    
                    path_data['source_component'] = {
                        'component_type': getattr(unit, 'unit_type', None) or 'unit',
                        'noise_level': noise_level,
                        'octave_band_levels': octave_bands,
                    }
                    if origin:
                        path_data['source_component']['spectrum_origin'] = origin
                    
                    if self.debug_export_enabled:
                        noise_str = f"{float(noise_level):.1f} dB(A)" if isinstance(noise_level, (int, float)) else "n/a"
                        logger.debug("DEBUG: Using mechanical unit '%s' as source with %s", unit.name, noise_str)
                        if octave_bands:
                            logger.debug("DEBUG: Octave bands: %s", octave_bands)
                else:
                    # 3) Fallback to first segment's from_component base noise level (no spectrum)
                    first_segment = segments[0]
                    if first_segment.from_component:
                        comp = first_segment.from_component
                        
                        # Enhanced debugging for fallback source component in legacy method
                        logger.debug("DEBUG_LEGACY_FALLBACK: Fallback source component found:")
                        logger.debug("DEBUG_LEGACY_FALLBACK:   Type: %s", type(comp))
                        logger.debug("DEBUG_LEGACY_FALLBACK:   ID: %s", getattr(comp, 'id', 'None'))
                        logger.debug("DEBUG_LEGACY_FALLBACK:   Name: %s", getattr(comp, 'name', 'None'))
                        logger.debug("DEBUG_LEGACY_FALLBACK:   Component type: %s", getattr(comp, 'component_type', 'None'))
                        logger.debug("DEBUG_LEGACY_FALLBACK:   Noise level: %s", getattr(comp, 'noise_level', 'None'))
                        logger.debug("DEBUG_LEGACY_FALLBACK:   CFM attribute: %s", getattr(comp, 'cfm', 'None'))
                        logger.debug("DEBUG_LEGACY_FALLBACK:   Has CFM attr: %s", hasattr(comp, 'cfm'))
                        
                        # Try to refresh the object from database
                        try:
                            session.refresh(comp)
                            logger.debug("DEBUG_LEGACY_FALLBACK: After refresh - CFM: %s", getattr(comp, 'cfm', 'None'))
                        except Exception as e:
                            logger.debug("DEBUG_LEGACY_FALLBACK: Could not refresh object: %s", e)
                        
                        # Try direct database query
                        try:
                            from models.hvac import HVACComponent
                            db_comp = session.query(HVACComponent).filter(HVACComponent.id == comp.id).first()
                            if db_comp:
                                logger.debug("DEBUG_LEGACY_FALLBACK: Direct DB query - CFM: %s", db_comp.cfm)
                            else:
                                logger.debug("DEBUG_LEGACY_FALLBACK: Direct DB query - Component not found")
                        except Exception as e:
                            logger.debug("DEBUG_LEGACY_FALLBACK: Direct DB query failed: %s", e)
                        
                        if self.debug_export_enabled:
                            logger.debug("DEBUG: No linked/matched MU. Using from_component as source: %s", {'comp_id': getattr(comp, 'id', None), 'name': getattr(comp, 'name', None), 'type': getattr(comp, 'component_type', None), 'noise_level': getattr(comp, 'noise_level', None), 'cfm': getattr(comp, 'cfm', None)})
                        
                        # FIXED: Include CFM value in fallback source component data
                        fallback_cfm = getattr(comp, 'cfm', None)
                        logger.debug("DEBUG_LEGACY_FALLBACK: Using CFM value: %s", fallback_cfm)
                        
                        path_data['source_component'] = {
                            'component_type': comp.component_type,
                            'noise_level': comp.noise_level,
                            'flow_rate': fallback_cfm  # FIXED: Include CFM value
                        }

            # Get terminal component
            last_segment = segments[-1]
            if last_segment.to_component:
                comp = last_segment.to_component
                path_data['terminal_component'] = {
                    'component_type': comp.component_type,
                    'noise_level': comp.noise_level
                }
            
            # Convert segments with proper flow rate propagation
            # Default origin to 'user' when not threaded from entrypoint
            effective_origin = 'user'
            try:
                # Attempt to capture origin from environment-driven background flows
                effective_origin = os.environ.get('HVAC_CALC_ORIGIN') or 'user'
            except Exception:
                effective_origin = 'user'
            try:
                effective_path_id = int(getattr(hvac_path, 'id', 0) or 0)
            except Exception:
                effective_path_id = 0
            path_data['segments'] = self._build_segments_with_flow_propagation(segments, source_cfm, effective_origin, effective_path_id)
            path_data['flow_warnings'] = list(getattr(self, 'last_flow_warnings', []) or [])
            
            # Inject silencer elements from the path's element_sequence
            try:
                from .path_data_builder import inject_silencer_elements
                path_data['segments'] = inject_silencer_elements(path_data['segments'], hvac_path, session)
            except Exception as sil_e:
                if self.debug_export_enabled:
                    logger.debug("DEBUG: Silencer injection failed: %s", sil_e)
            
            # Add validation and debug export
            try:
                from src.calculations.hvac_validation import HVACValidationFramework
                validation_framework = HVACValidationFramework(self.project_id)
                range_validation = validation_framework.validate_calculation_ranges(path_data)
                path_data['validation_result'] = range_validation
                
                if self.debug_export_enabled and range_validation.has_messages():
                    logger.debug("DEBUG: Path data range validation:")
                    if range_validation.errors:
                        logger.debug("  Errors: %s", range_validation.errors)
                    if range_validation.warnings:
                        logger.debug("  Warnings: %s", range_validation.warnings)
            except Exception as e:
                if self.debug_export_enabled:
                    logger.debug("DEBUG: Range validation failed: %s", e)
            
            # Do NOT require octave-band spectrum; engine can estimate from dBA.
            # Ensure at least a fallback A-weighted level is present.
            try:
                src = path_data.get('source_component') or {}
                if not isinstance(src, dict):
                    src = {}
                if src.get('noise_level') is None:
                    # Try to derive a rough default from component type; final fallback 50 dB(A)
                    ctype = (src.get('component_type') or '').lower()
                    src['noise_level'] = DEFAULT_COMPONENT_NOISE_LEVELS.get(ctype, 50.0)
                    path_data['source_component'] = src
            except Exception:
                # If anything goes wrong, still allow calculation with a reasonable default
                path_data['source_component'] = {
                    'component_type': 'unit',
                    'noise_level': 50.0
                }

            # Enhanced debug export
            if self.debug_export_enabled:
                self._export_enhanced_debug_data(hvac_path, path_data)
            
            # Final debugging of path_data before return
            logger.debug("DEBUG_LEGACY_FINAL: Final path_data before return:")
            logger.debug("DEBUG_LEGACY_FINAL:   path_data keys: %s", list(path_data.keys()))
            logger.debug("DEBUG_LEGACY_FINAL:   source_component: %s", path_data.get('source_component', {}))
            logger.debug("DEBUG_LEGACY_FINAL:   source_component keys: %s", list(path_data.get('source_component', {}).keys()))
            logger.debug("DEBUG_LEGACY_FINAL:   source_component flow_rate: %s", path_data.get('source_component', {}).get('flow_rate', 'None'))
            logger.debug("DEBUG_LEGACY_FINAL:   segments count: %s", len(path_data.get('segments', [])))
            
            return path_data
            
        except Exception as e:
            if self.debug_export_enabled:
                logger.debug("DEBUG: Session-based path data building failed: %s", e)
            return None

    def _build_path_data_fallback(self, hvac_path: HVACPath) -> Optional[Dict]:
        """Fallback builder that uses the provided ORM objects without a new session.

        This path is used when the caller hasn't committed yet (e.g., inside an
        open transaction), so a separate session can't see the new rows. We
        carefully avoid DB queries here and rely only on the objects provided.
        """
        try:
            if hvac_path is None:
                return None
            segments = list(getattr(hvac_path, 'segments', []) or [])
            if not segments:
                return None

            # Best-effort ordering if segment_order is present
            try:
                segments = sorted(segments, key=lambda s: getattr(s, 'segment_order', 0) or 0)
            except Exception:
                pass

            path_data = {
                'source_component': {},
                'terminal_component': {},
                'segments': []
            }

            # Determine source component (prefer explicit, else first segment's from_component)
            source_comp = getattr(hvac_path, 'primary_source', None)
            if source_comp is None and segments:
                try:
                    source_comp = getattr(segments[0], 'from_component', None)
                except Exception:
                    source_comp = None

            source_cfm = None
            source_noise = None
            source_type = None
            if source_comp is not None:
                source_cfm = getattr(source_comp, 'cfm', None)
                source_noise = getattr(source_comp, 'noise_level', None)
                source_type = getattr(source_comp, 'component_type', None)
                # Passive inheritance of CFM from upstream if needed
                try:
                    passive_components = {'elbow','junction','tee','reducer','damper','silencer'}
                    if (source_type or '').lower() in passive_components and (not source_cfm or source_cfm == 0):
                        up = getattr(segments[0], 'from_component', None) if segments else None
                        if up is not None and getattr(up, 'cfm', None):
                            source_cfm = getattr(up, 'cfm', None)
                except Exception:
                    pass
            # Reasonable fallbacks
            if source_cfm is None:
                try:
                    from .hvac_constants import DEFAULT_CFM_FALLBACK as _DEFAULT_CFM
                except Exception:
                    _DEFAULT_CFM = 500.0
                source_cfm = _DEFAULT_CFM
            if source_noise is None:
                source_noise = DEFAULT_COMPONENT_NOISE_LEVELS.get((source_type or '').lower(), 50.0)

            path_data['source_component'] = {
                'component_type': source_type or 'unit',
                'noise_level': float(source_noise) if isinstance(source_noise, (int, float)) else 50.0,
                'octave_band_levels': None,
                'flow_rate': float(source_cfm) if isinstance(source_cfm, (int, float)) else 0.0,
            }

            # Terminal component: last segment's to_component
            try:
                last_seg = segments[-1]
                term = getattr(last_seg, 'to_component', None)
                if term is not None:
                    path_data['terminal_component'] = {
                        'component_type': getattr(term, 'component_type', None),
                        'noise_level': getattr(term, 'noise_level', None)
                    }
            except Exception:
                pass

            # Build segments with propagated flow using object-level attributes only
            try:
                effective_origin = os.environ.get('HVAC_CALC_ORIGIN') or 'user'
            except Exception:
                effective_origin = 'user'
            try:
                effective_path_id = int(getattr(hvac_path, 'id', 0) or 0)
            except Exception:
                effective_path_id = 0
            path_data['segments'] = self._build_segments_with_flow_propagation(segments, float(source_cfm or 0.0), effective_origin, effective_path_id)
            path_data['flow_warnings'] = list(getattr(self, 'last_flow_warnings', []) or [])

            return path_data
        except Exception:
            return None

    def _build_segments_with_flow_propagation(self, segments: List, source_cfm: float, origin: str, path_id: int) -> List[Dict]:
        """Build segment data, keeping each segment's saved flow rate.

        A segment's saved flow_rate (what the user entered or the path was created with) is used as-is.
        Only a segment with no saved flow inherits the flow of the segment upstream of it (the source
        CFM for the first segment), i.e. no split is assumed where none was entered. Velocity is
        recomputed from the final flow so the two stay consistent. Flow that rises along the path is
        reported in self.last_flow_warnings.
        """
        segment_data_list = []
        self.last_flow_warnings = []
        upstream_flow = source_cfm if (isinstance(source_cfm, (int, float)) and source_cfm > 0) else None
        for i, segment in enumerate(segments):
            segment_data = self._build_segment_data(segment)
            if not segment_data:
                segment_data_list.append(segment_data)
                continue
            saved_flow = getattr(segment, 'flow_rate', None)
            if isinstance(saved_flow, (int, float)) and saved_flow > 0:
                flow, flow_source = float(saved_flow), 'saved'
            elif upstream_flow:
                flow, flow_source = float(upstream_flow), ('source' if i == 0 else 'inherited')
            else:
                flow, flow_source = segment_data.get('flow_rate'), 'default'
            segment_data['flow_rate'] = flow
            segment_data['flow_rate_source'] = flow_source
            area_ft2 = self._segment_area_ft2(segment_data)
            if flow and area_ft2 > 0:
                segment_data['flow_velocity'] = flow / area_ft2
                segment_data['flow_velocity_ft_s'] = segment_data['flow_velocity'] / 60.0
            if flow:
                upstream_flow = flow
            segment_data_list.append(segment_data)
            if self.debug_export_enabled:
                logger.debug("DEBUG_FLOW_PROPAGATION:   Segment %s: flow=%s CFM (%s)", i + 1, flow, flow_source)

        # Supply flow should not rise along a path; flag it so the user can check the entered values.
        flows = [sd.get('flow_rate') or 0.0 for sd in segment_data_list if sd]
        for j in range(1, len(flows)):
            if flows[j] > flows[j - 1] * 1.001:
                self.last_flow_warnings.append(
                    f"Segment {j + 1} flow ({flows[j]:.0f} CFM) is higher than segment {j} "
                    f"({flows[j - 1]:.0f} CFM); check the entered flow rates"
                )
        return segment_data_list

    @staticmethod
    def _segment_area_ft2(segment_data: Dict) -> float:
        """Cross-sectional area in ft² from a segment data dict."""
        shape = (segment_data.get('duct_shape') or 'rectangular').lower()
        if shape in ('circular', 'round'):
            diameter_in = segment_data.get('diameter') or 0.0
            return math.pi * (diameter_in / 24.0) ** 2
        width_in = segment_data.get('duct_width') or 0.0
        height_in = segment_data.get('duct_height') or 0.0
        return (width_in / 12.0) * (height_in / 12.0)

    def _build_segment_data(self, segment) -> Dict:
        """Build segment data dictionary from segment object with comprehensive debugging"""
        if self.debug_export_enabled:
            logger.debug("\nDEBUG_BUILD_SEG: Building segment data for segment ID %s", getattr(segment, 'id', 'unknown'))
            logger.debug("DEBUG_BUILD_SEG: Raw segment attributes:")
            logger.debug("DEBUG_BUILD_SEG:   length = %s", getattr(segment, 'length', 'missing'))
            logger.debug("DEBUG_BUILD_SEG:   duct_width = %s", getattr(segment, 'duct_width', 'missing'))
            logger.debug("DEBUG_BUILD_SEG:   duct_height = %s", getattr(segment, 'duct_height', 'missing'))
            logger.debug("DEBUG_BUILD_SEG:   diameter = %s", getattr(segment, 'diameter', 'missing'))
            logger.debug("DEBUG_BUILD_SEG:   duct_shape = %s", getattr(segment, 'duct_shape', 'missing'))
            logger.debug("DEBUG_BUILD_SEG:   duct_type = %s", getattr(segment, 'duct_type', 'missing'))
            logger.debug("DEBUG_BUILD_SEG:   flow_rate = %s", getattr(segment, 'flow_rate', 'missing'))
            logger.debug("DEBUG_BUILD_SEG:   segment_order = %s", getattr(segment, 'segment_order', 'missing'))
        
        segment_data = {
            'length': segment.length or 0,
            'duct_width': segment.duct_width or 12,
            'duct_height': segment.duct_height or 8,
            'diameter': getattr(segment, 'diameter', 0) or 0,
            'duct_shape': segment.duct_shape or 'rectangular',
            'duct_type': segment.duct_type or 'sheet_metal',
            'insulation': segment.insulation,
            'lining_thickness': getattr(segment, 'lining_thickness', 0) or 0,
            'fittings': []
        }
        
        if self.debug_export_enabled:
            logger.debug("DEBUG_BUILD_SEG: Built segment data:")
            logger.debug("DEBUG_BUILD_SEG:   length = %s", segment_data['length'])
            logger.debug("DEBUG_BUILD_SEG:   duct_width = %s", segment_data['duct_width'])
            logger.debug("DEBUG_BUILD_SEG:   duct_height = %s", segment_data['duct_height'])
            logger.debug("DEBUG_BUILD_SEG:   diameter = %s", segment_data.get('diameter', 0))
            logger.debug("DEBUG_BUILD_SEG:   duct_shape = %s", segment_data['duct_shape'])
        
        # Calculate flow data with CFM priority
        try:
            # Calculate duct area
            if (segment_data['duct_shape'] or '').lower() == 'rectangular':
                width_ft = (segment_data['duct_width'] or 0.0) / 12.0
                height_ft = (segment_data['duct_height'] or 0.0) / 12.0
                area_ft2 = max(0.0, width_ft * height_ft)
            else:
                diameter_in = segment_data.get('diameter', 0.0) or 1.0
                radius_ft = (diameter_in / 2.0) / 12.0
                area_ft2 = max(0.0, 3.141592653589793 * radius_ft * radius_ft)
            
            # Priority order: segment.flow_rate → calculated from area×velocity → default CFM
            segment_cfm = getattr(segment, 'flow_rate', None)
            cfm_source = "segment_flow_rate"
            
            if not segment_cfm:
                segment_cfm = area_ft2 * DEFAULT_FLOW_VELOCITY_FPM
                cfm_source = "calculated_from_area_velocity"
            if not segment_cfm or segment_cfm <= 0:
                segment_cfm = DEFAULT_CFM_FALLBACK
                cfm_source = "default_fallback"
                
            segment_data['flow_rate'] = segment_cfm
            
            # Debug CFM assignment in segment data builder
            if self.debug_export_enabled:
                logger.debug("DEBUG_BUILD_SEG: Segment %s CFM assignment:", getattr(segment, 'id', 'unknown'))
                logger.debug("DEBUG_BUILD_SEG:   Raw segment.flow_rate: %s", getattr(segment, 'flow_rate', 'None'))
                logger.debug("DEBUG_BUILD_SEG:   Calculated from area×velocity: %s", area_ft2 * DEFAULT_FLOW_VELOCITY_FPM)
                logger.debug("DEBUG_BUILD_SEG:   CFM source: %s", cfm_source)
                logger.debug("DEBUG_BUILD_SEG:   Final segment CFM: %s", segment_cfm)
            
            # Calculate velocity from CFM and area
            if area_ft2 > 0:
                segment_data['flow_velocity'] = segment_cfm / area_ft2  # fpm
                segment_data['flow_velocity_ft_s'] = segment_data['flow_velocity'] / 60  # ft/s for calculations
            else:
                segment_data['flow_velocity'] = DEFAULT_FLOW_VELOCITY_FPM
                segment_data['flow_velocity_ft_s'] = DEFAULT_FLOW_VELOCITY_FPM / 60

            if self.debug_export_enabled:
                logger.debug("DEBUG_BUILD_SEG:   flow_velocity = %.1f fpm", segment_data['flow_velocity'])
                logger.debug("DEBUG_BUILD_SEG:   flow_velocity_ft_s = %.3f ft/s", segment_data['flow_velocity_ft_s'])
                
            if self.debug_export_enabled:
                logger.debug("DEBUG_BUILD_SEG: Flow calculations:")
                logger.debug("DEBUG_BUILD_SEG:   area_ft2 = %s", area_ft2)
                logger.debug("DEBUG_BUILD_SEG:   segment_cfm = %s", segment_cfm)
                logger.debug("DEBUG_BUILD_SEG:   flow_velocity = %s", segment_data['flow_velocity'])
                
        except Exception as e:
            if self.debug_export_enabled:
                logger.debug("DEBUG_BUILD_SEG: Error in flow calculations: %s", e)
            segment_data['flow_rate'] = DEFAULT_CFM_FALLBACK
            segment_data['flow_velocity'] = DEFAULT_FLOW_VELOCITY_FPM
        
        # Add fittings
        try:
            for fitting in segment.fittings:
                fitting_data = {
                    'fitting_type': fitting.fitting_type,
                    'noise_adjustment': fitting.noise_adjustment or self.get_fitting_noise_adjustment(fitting.fitting_type),
                    'position': getattr(fitting, 'position_on_segment', 0.0) or 0.0
                }
                segment_data['fittings'].append(fitting_data)
        except Exception:
            pass
        
        # Extract elbow properties from connected components (ALWAYS check, regardless of fittings)
        try:
            from_comp = getattr(segment, 'from_component', None)
            to_comp = getattr(segment, 'to_component', None)
            from_type = (getattr(from_comp, 'component_type', '') or '').lower() if from_comp else ''
            to_type = (getattr(to_comp, 'component_type', '') or '').lower() if to_comp else ''
            
            elbow_comp = None
            if 'elbow' in from_type:
                elbow_comp = from_comp
            elif 'elbow' in to_type:
                elbow_comp = to_comp
            
            if elbow_comp:
                logger.debug("═══════════════════════════════════════════════════════")
                logger.debug("DEBUG_ELBOW_LINING: Extracting elbow properties from component")
                logger.debug("DEBUG_ELBOW_LINING:   Component ID: %s", getattr(elbow_comp, 'id', 'unknown'))
                logger.debug("DEBUG_ELBOW_LINING:   Component name: %s", getattr(elbow_comp, 'name', 'unknown'))
                logger.debug("DEBUG_ELBOW_LINING:   Component type: %s", getattr(elbow_comp, 'component_type', 'unknown'))
                
                # Get lining thickness
                lining = getattr(elbow_comp, 'lining_thickness', None)
                logger.debug("DEBUG_ELBOW_LINING:   Raw lining_thickness value: %s", lining)
                
                if lining and lining > 0:
                    segment_data['lining_thickness'] = lining
                    logger.debug("DEBUG_ELBOW_LINING:   ✓ LINING APPLIED: %s inches", lining)
                    logger.debug("DEBUG_ELBOW_LINING:   ✓ Overriding segment_data['lining_thickness'] with component value")
                else:
                    logger.debug("DEBUG_ELBOW_LINING:   ✗ NO LINING: value is %s", lining)
                
                # Get turning vane properties
                has_vanes = getattr(elbow_comp, 'has_turning_vanes', False)
                logger.debug("DEBUG_ELBOW_LINING:   has_turning_vanes: %s", has_vanes)
                
                if has_vanes:
                    segment_data['vane_chord_length'] = getattr(elbow_comp, 'vane_chord_length', 0)
                    segment_data['num_vanes'] = getattr(elbow_comp, 'num_vanes', 0)
                    segment_data['pressure_drop'] = getattr(elbow_comp, 'pressure_drop', None)
                    logger.debug("DEBUG_ELBOW_LINING:   ✓ TURNING VANES: chord=%s in, num=%s", segment_data.get('vane_chord_length'), segment_data.get('num_vanes'))
                else:
                    logger.debug("DEBUG_ELBOW_LINING:   ✗ NO TURNING VANES")
                
                logger.debug("DEBUG_ELBOW_LINING:   Final segment_data lining: %s", segment_data.get('lining_thickness', 'NOT SET'))
                logger.debug("═══════════════════════════════════════════════════════")
        except Exception as e:
            logger.warning("Error extracting elbow properties: %s", e)
            import traceback
            logger.debug("DEBUG_ELBOW_LINING: Traceback:\n%s", traceback.format_exc())

        # Derive fitting type
        fitting_types = [f.get('fitting_type', '') for f in segment_data['fittings']]
        logger.debug("DEBUG_BUILD_SEG: Fitting types: %s", fitting_types)
        inferred_type = None
        specific_type = None
        for ft in fitting_types:
            lower_ft = (ft or '').lower()
            if not specific_type and lower_ft:
                specific_type = lower_ft
            if lower_ft.startswith('elbow'):
                inferred_type = 'elbow'
            if 'tee' in lower_ft or 'junction' in lower_ft:
                inferred_type = inferred_type or 'junction'
        logger.debug("DEBUG_BUILD_SEG: Inferred type: %s", inferred_type)
        if specific_type:
            segment_data['fitting_type'] = specific_type
        elif inferred_type:
            segment_data['fitting_type'] = inferred_type
        else:
            # Infer from connected component types when no explicit fitting data is present
            try:
                from_comp_type = (getattr(segment, 'from_component', None) or getattr(segment, 'from_component', None)).component_type if getattr(segment, 'from_component', None) else ''
                to_comp_type = (getattr(segment, 'to_component', None) or getattr(segment, 'to_component', None)).component_type if getattr(segment, 'to_component', None) else ''
                fct = (from_comp_type or '').lower()
                tct = (to_comp_type or '').lower()
                # Common mappings
                if 'elbow' in fct or 'elbow' in tct:
                    segment_data['fitting_type'] = 'elbow'
                elif 'branch' in fct or 'branch' in tct or 'tee' in fct or 'tee' in tct:
                    # More specific mappings for JunctionType support via fitting_type
                    # Recognize explicit component types added to STANDARD_COMPONENTS
                    if 'junction_x' in fct or 'junction_x' in tct or 'x-junction' in fct or 'x-junction' in tct:
                        segment_data['fitting_type'] = 'x_junction'
                    elif 'branch_takeoff_90' in fct or 'branch_takeoff_90' in tct:
                        segment_data['fitting_type'] = 'branch_takeoff_90'
                    elif 'junction_t' in fct or 'junction_t' in tct or 't-junction' in fct or 't-junction' in tct:
                        segment_data['fitting_type'] = 'tee_junction'
                    else:
                        segment_data['fitting_type'] = 'junction'
                # Grille/diffuser do not change fitting_type; they are terminals
            except Exception:
                pass
        
        # Propagate user selection for BRANCH_TAKEOFF_90, if any, from adjacent components
        try:
            branch_choice = None
            logger.debug("DEBUG_BUILD_SEG: Branch choice: %s", branch_choice)
            if getattr(segment, 'from_component', None):
                branch_choice = getattr(segment.from_component, 'branch_takeoff_choice', None) or branch_choice
            logger.debug("DEBUG_BUILD_SEG: Branch choice: %s", branch_choice)
            if getattr(segment, 'to_component', None) and not branch_choice:
                branch_choice = getattr(segment.to_component, 'branch_takeoff_choice', None) or branch_choice
            logger.debug("DEBUG_BUILD_SEG: Branch choice: %s", branch_choice)
            if branch_choice:
                segment_data['branch_takeoff_choice'] = str(branch_choice)
        except Exception:
            pass
        
        # Debug: log branch_takeoff_choice propagated from components
        try:
            if 'branch_takeoff_choice' in segment_data and segment_data['branch_takeoff_choice']:
                if self.debug_export_enabled:
                    logger.debug("DEBUG_BUILD_SEG: Branch choice: %s", branch_choice)
                    logger.debug("DEBUG_BUILD_SEG:   branch_takeoff_choice propagated -> %s", segment_data['branch_takeoff_choice'])
        except Exception:
            pass

        # Propagate explicit branch/main duct dimensions from an adjacent branch_takeoff_90 component.
        # These are stored on HVACComponent and forwarded here so the noise engine can use them
        # instead of inferring geometry from neighboring segments.
        try:
            from_comp = getattr(segment, 'from_component', None)
            to_comp = getattr(segment, 'to_component', None)
            fct = (getattr(from_comp, 'component_type', '') or '').lower() if from_comp else ''
            tct = (getattr(to_comp, 'component_type', '') or '').lower() if to_comp else ''
            takeoff_comp = None
            if 'branch_takeoff_90' in fct:
                takeoff_comp = from_comp
            elif 'branch_takeoff_90' in tct:
                takeoff_comp = to_comp
            if takeoff_comp is not None:
                segment_data['junction_main_width'] = getattr(takeoff_comp, 'main_duct_width', None)
                segment_data['junction_main_height'] = getattr(takeoff_comp, 'main_duct_height', None)
                segment_data['junction_main_diameter'] = getattr(takeoff_comp, 'main_duct_diameter', None)
                segment_data['junction_main_shape'] = getattr(takeoff_comp, 'main_duct_shape', None) or 'rectangular'
                segment_data['junction_main_cfm'] = getattr(takeoff_comp, 'main_cfm', None)
                segment_data['junction_branch_width'] = getattr(takeoff_comp, 'branch_duct_width', None)
                segment_data['junction_branch_height'] = getattr(takeoff_comp, 'branch_duct_height', None)
                segment_data['junction_branch_diameter'] = getattr(takeoff_comp, 'branch_duct_diameter', None)
                segment_data['junction_branch_shape'] = getattr(takeoff_comp, 'branch_duct_shape', None) or 'rectangular'
                segment_data['junction_branch_cfm'] = getattr(takeoff_comp, 'branch_cfm', None)
                if self.debug_export_enabled:
                    logger.debug("DEBUG_BUILD_SEG: Explicit branch takeoff dims from component id=%s: main=%sx%s branch=%sx%s", getattr(takeoff_comp, 'id', '?'), segment_data.get('junction_main_width'), segment_data.get('junction_main_height'), segment_data.get('junction_branch_width'), segment_data.get('junction_branch_height'))
        except Exception:
            pass

        return segment_data

    def resolve_source_unit(self, hvac_path: HVACPath, component=None) -> Optional['MechanicalUnit']:
        """Mechanical unit that supplies a path's source spectrum.

        The unit the user picked from the library (hvac_path.primary_source_unit) wins. Otherwise the
        unit is matched to the source component by name/type. A picked unit from another project is ignored.
        """
        unit = getattr(hvac_path, 'primary_source_unit', None)
        if unit is not None:
            path_project = getattr(hvac_path, 'project_id', None)
            unit_project = getattr(unit, 'project_id', None)
            if path_project is None or unit_project is None or unit_project == path_project:
                return unit
        if component is not None:
            return self.find_matching_mechanical_unit(component, getattr(hvac_path, 'project_id', self.project_id))
        return None

    def find_matching_mechanical_unit(self, component: 'HVACComponent', project_id: int) -> Optional['MechanicalUnit']:
        """Find mechanical unit that matches drawn component
        
        Tries multiple matching strategies:
        1. Exact name match first
        2. Type and capacity matching  
        3. Type matching with fuzzy name similarity
        
        Args:
            component: HVACComponent to match
            project_id: Project ID to search within
            
        Returns:
            Matching MechanicalUnit or None
        """
        from models.database import get_hvac_session
        from models.mechanical import MechanicalUnit
        import os
        
        debug_enabled = env_flag('HVAC_DEBUG_EXPORT')
        
        with get_hvac_session() as session:
            # Try exact name match first
            if hasattr(component, 'name') and component.name:
                unit = session.query(MechanicalUnit).filter(
                    MechanicalUnit.project_id == project_id,
                    MechanicalUnit.name.ilike(component.name)  # Case insensitive
                ).first()
                
                if unit:
                    if debug_enabled:
                        logger.debug("DEBUG: Found exact name match: Component '%s' -> Unit '%s'", component.name, unit.name)
                    return unit
            
            # Try type + capacity matching for source components
            if hasattr(component, 'component_type') and component.component_type:
                # Map component types to mechanical unit types
                type_mappings = {
                    'ahu': ['AHU', 'Air Handling Unit'],
                    'doas': ['DOAS', 'Ducted Outdoor Air System'],
                    'rtu': ['RTU', 'Rooftop Unit'],
                    'rf': ['RF', 'Return Fan'], 
                    'sf': ['SF', 'Supply Fan'],
                    'vav': ['VAV', 'Variable Air Volume'],
                    'fan': ['RF', 'SF', 'Fan', 'EF'],
                    'air_handler': ['AHU', 'Air Handling Unit']
                }
                
                possible_types = type_mappings.get(component.component_type.lower(), [component.component_type.upper()])
                
                for unit_type in possible_types:
                    units = session.query(MechanicalUnit).filter(
                        MechanicalUnit.project_id == project_id,
                        MechanicalUnit.unit_type.ilike(f'%{unit_type}%')
                    ).all()
                    
                    if units:
                        if debug_enabled:
                            logger.debug("DEBUG: Found %s units of type '%s' for component type '%s'", len(units), unit_type, component.component_type)
                        
                        # If only one unit of this type, use it
                        if len(units) == 1:
                            if debug_enabled:
                                logger.debug("DEBUG: Single unit match: Component '%s' -> Unit '%s'", component.component_type, units[0].name)
                            return units[0]
                        
                        # If multiple units, try to match by name similarity
                        if hasattr(component, 'name') and component.name:
                            for unit in units:
                                # Simple fuzzy matching - check if component name contains unit identifier
                                component_name = str(component.name).upper()
                                unit_name = str(unit.name).upper()
                                
                                # Extract numbers from names for matching
                                import re
                                comp_numbers = re.findall(r'\d+', component_name)
                                unit_numbers = re.findall(r'\d+', unit_name)
                                
                                if comp_numbers and unit_numbers and comp_numbers[0] == unit_numbers[0]:
                                    if debug_enabled:
                                        logger.debug("DEBUG: Number-based match: Component '%s' -> Unit '%s'", component.name, unit.name)
                                    return unit
                                
                                # Check if unit name is contained in component name or vice versa
                                if unit_name in component_name or component_name in unit_name:
                                    if debug_enabled:
                                        logger.debug("DEBUG: Name similarity match: Component '%s' -> Unit '%s'", component.name, unit.name)
                                    return unit
                        
                        # Fallback: return first unit of matching type
                        if debug_enabled:
                            logger.debug("DEBUG: Fallback match: Component '%s' -> First unit '%s'", component.component_type, units[0].name)
                        return units[0]
            
            if debug_enabled:
                logger.debug("DEBUG: No mechanical unit match found for component '%s' type '%s'", getattr(component, 'name', 'unnamed'), getattr(component, 'component_type', 'unknown'))
            
            return None

    def order_segments_for_path(self, segments: List[HVACSegment], preferred_source_id: Optional[int] = None, 
                                  element_sequence: Optional[List[dict]] = None) -> List[HVACSegment]:
        """Unified segment ordering used by all components
        
        Orders segments by walking the chain from source to terminal.
        - If an explicit element_sequence is provided, use it to determine segment order.
        - If a preferred source component id is provided and exists in the chain, start from there.
        - Otherwise, start from a component that appears as a 'from' but never as a 'to'.
        - Fall back to existing segment_order if traversal fails.
        
        This is the single source of truth for segment ordering across the application.
        
        Args:
            segments: List of HVACSegment objects to order
            preferred_source_id: Optional preferred starting component ID
            element_sequence: Optional explicit element sequence from path.get_element_sequence()
                             Format: [{"type": "component", "id": 1}, {"type": "segment", "id": 1}, ...]
        
        Returns:
            List of segments in traversal order
        """
        import os
        
        try:
            if not segments:
                return []

            # Debug logging for segment ordering decisions
            debug_enabled = env_flag('HVAC_DEBUG_EXPORT')
            if debug_enabled:
                logger.debug("DEBUG: Starting segment ordering for %s segments", len(segments))
                logger.debug("DEBUG: Preferred source component ID: %s", preferred_source_id)
                logger.debug("DEBUG: Explicit element sequence provided: %s", element_sequence is not None)
                for i, seg in enumerate(segments):
                    seg_id = getattr(seg, 'id', f'stub_{i}')
                    from_id = getattr(seg, 'from_component_id', None)
                    to_id = getattr(seg, 'to_component_id', None)
                    order = getattr(seg, 'segment_order', 0)
                    logger.debug("DEBUG: Segment %s: %s -> %s (order: %s)", seg_id, from_id, to_id, order)

            # If an explicit element sequence is provided, use it
            if element_sequence:
                segment_ids_in_order = [
                    item['id'] for item in element_sequence 
                    if item.get('type') == 'segment' and item.get('id') is not None
                ]
                
                if segment_ids_in_order:
                    # Build a map of segment_id -> segment
                    segment_map = {getattr(seg, 'id', None): seg for seg in segments}
                    
                    ordered = []
                    for seg_id in segment_ids_in_order:
                        if seg_id in segment_map:
                            ordered.append(segment_map[seg_id])
                    
                    # Add any remaining segments not in the sequence
                    for seg in segments:
                        if seg not in ordered:
                            ordered.append(seg)
                    
                    if debug_enabled:
                        logger.debug("DEBUG: Used explicit element sequence, ordered %s segments", len(ordered))
                        for i, seg in enumerate(ordered):
                            seg_id = getattr(seg, 'id', f'stub_{i}')
                            logger.debug("DEBUG: Position %s: Segment %s", i + 1, seg_id)
                    
                    return ordered

            # Index mappings
            from_map = {}
            to_set = set()
            for seg in segments:
                fcid = getattr(seg, 'from_component_id', None)
                tcid = getattr(seg, 'to_component_id', None)
                if fcid is not None:
                    # Prefer the first observed mapping for simple paths
                    if fcid not in from_map:
                        from_map[fcid] = seg
                if tcid is not None:
                    to_set.add(tcid)

            # Determine start component
            start_comp_id = None
            if preferred_source_id and preferred_source_id in from_map:
                start_comp_id = preferred_source_id
                if debug_enabled:
                    logger.debug("DEBUG: Using preferred source component: %s", start_comp_id)
            else:
                # A 'from' that is never a 'to' is a likely source
                candidates = [fcid for fcid in from_map.keys() if fcid not in to_set]
                if candidates:
                    start_comp_id = candidates[0]
                    if debug_enabled:
                        logger.debug("DEBUG: Found source candidates: %s, using: %s", candidates, start_comp_id)
                else:
                    # Fallback: choose the lowest segment_order's from_component
                    try:
                        first_seg = sorted(segments, key=lambda s: getattr(s, 'segment_order', 0))[0]
                        start_comp_id = getattr(first_seg, 'from_component_id', None)
                        if debug_enabled:
                            logger.debug("DEBUG: Using fallback source from first segment: %s", start_comp_id)
                    except Exception:
                        start_comp_id = None
                        if debug_enabled:
                            logger.debug("DEBUG: Could not determine source component")

            # Traverse chain
            ordered: List[HVACSegment] = []
            visited = set()
            current = start_comp_id
            # Limit iterations to avoid infinite loops
            max_iters = len(segments) + 2
            iters = 0
            while current is not None and iters < max_iters:
                iters += 1
                seg = from_map.get(current)
                if seg is None:
                    if debug_enabled:
                        logger.debug("DEBUG: No segment found from component %s, stopping traversal", current)
                    break
                seg_id = getattr(seg, 'id', f'stub_{len(ordered)}')
                if seg_id in visited:
                    # Loop detected
                    if debug_enabled:
                        logger.debug("DEBUG: Loop detected at segment %s, stopping traversal", seg_id)
                    break
                ordered.append(seg)
                visited.add(seg_id)
                current = getattr(seg, 'to_component_id', None)
                if debug_enabled:
                    logger.debug("DEBUG: Added segment %s to position %s, next component: %s", seg_id, len(ordered), current)

            # If traversal did not include all segments, append remaining by existing order
            if len(ordered) < len(segments):
                remaining = [s for s in sorted(segments, key=lambda s: getattr(s, 'segment_order', 0)) if getattr(s, 'id', id(s)) not in visited]
                ordered.extend(remaining)
                if debug_enabled:
                    logger.debug("DEBUG: Added %s remaining segments by stored order", len(remaining))

            # Debug final ordering
            if debug_enabled:
                logger.debug("DEBUG: Final segment ordering:")
                for i, seg in enumerate(ordered):
                    seg_id = getattr(seg, 'id', f'stub_{i}')
                    from_id = getattr(seg, 'from_component_id', None)
                    to_id = getattr(seg, 'to_component_id', None)
                    logger.debug("DEBUG: Position %s: Segment %s: %s -> %s", i + 1, seg_id, from_id, to_id)

            return ordered if ordered else list(sorted(segments, key=lambda s: getattr(s, 'segment_order', 0)))
        except Exception as e:
            if env_flag('HVAC_DEBUG_EXPORT'):
                logger.debug("DEBUG: Segment ordering failed with error: %s, falling back to stored order", e)
            return list(sorted(segments, key=lambda s: getattr(s, 'segment_order', 0)))
    
    def _order_segments_by_connectivity(self, segments: List[HVACSegment], preferred_source_component_id: Optional[int] = None) -> List[HVACSegment]:
        """Legacy method - now delegates to unified ordering method"""
        return self.order_segments_for_path(segments, preferred_source_component_id)
    
    def get_component_noise_level(self, component_type: str) -> float:
        """Deprecated: standard base noise no longer used for path seeding."""
        return float('nan')
    
    def get_fitting_noise_adjustment(self, fitting_type: str) -> float:
        """Get standard noise adjustment for fitting type"""
        return STANDARD_FITTINGS.get(fitting_type, {}).get('noise_adjustment', 0.0)
    
    def _export_enhanced_debug_data(self, hvac_path, path_data):
        """Export enhanced debug data with all phases information"""
        try:
            import json
            from datetime import datetime
            
            # Ensure debug export directory exists
            debug_dir = os.path.expanduser("~/Documents/drawings_to_acoustics_processor/debug_data/debug_exports")
            os.makedirs(debug_dir, exist_ok=True)
            
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            path_name = getattr(hvac_path, 'name', 'unknown_path').replace(' ', '_').replace('/', '_')
            filename = f"hvac_debug_{path_name}_{timestamp}.json"
            filepath = os.path.join(debug_dir, filename)
            
            # Gather all debug information
            debug_data = {
                'metadata': {
                    'export_timestamp': timestamp,
                    'path_id': getattr(hvac_path, 'id', None),
                    'path_name': getattr(hvac_path, 'name', 'unknown'),
                    'project_id': self.project_id,
                    'debug_version': '2.0_enhanced'
                },
                'path_info': {
                    'name': getattr(hvac_path, 'name', 'unknown'),
                    'description': getattr(hvac_path, 'description', ''),
                    'path_type': getattr(hvac_path, 'path_type', 'unknown'),
                    'primary_source_id': getattr(hvac_path, 'primary_source_id', None),
                    'target_space_id': getattr(hvac_path, 'target_space_id', None)
                },
                'segment_ordering': {
                    'total_segments': len(getattr(hvac_path, 'segments', [])),
                    'segments': []
                },
                'mechanical_unit_integration': {},
                'validation_results': {},
                'path_data': path_data
            }
            
            # Enhanced segment ordering information
            segments = getattr(hvac_path, 'segments', [])
            for i, segment in enumerate(segments):
                seg_info = {
                    'position': i + 1,
                    'segment_id': getattr(segment, 'id', None),
                    'segment_order': getattr(segment, 'segment_order', None),
                    'from_component_id': getattr(segment, 'from_component_id', None),
                    'to_component_id': getattr(segment, 'to_component_id', None),
                    'length': getattr(segment, 'length', None),
                    'duct_dimensions': {
                        'width': getattr(segment, 'duct_width', None),
                        'height': getattr(segment, 'duct_height', None),
                        'shape': getattr(segment, 'duct_shape', None)
                    }
                }
                debug_data['segment_ordering']['segments'].append(seg_info)
            
            # Mechanical unit integration information
            if getattr(hvac_path, 'primary_source_unit_id', None):
                try:
                    from models.database import get_hvac_session
                    from models.mechanical import MechanicalUnit
                    
                    with get_hvac_session() as session:
                        unit = session.query(MechanicalUnit).filter(
                            MechanicalUnit.id == hvac_path.primary_source_unit_id
                        ).first()
                        
                        if unit:
                            debug_data['mechanical_unit_integration'] = {
                                'linked_unit_id': unit.id,
                                'linked_unit_name': unit.name,
                                'linked_unit_type': unit.unit_type,
                                'airflow_cfm': unit.airflow_cfm,
                                'external_static_inwg': unit.external_static_inwg,
                                'power_kw': unit.power_kw
                            }
                
                except Exception as e:
                    debug_data['mechanical_unit_integration'] = {'error': str(e)}
            
            # Validation results
            if path_data and path_data.get('validation_result'):
                validation = path_data['validation_result']
                debug_data['validation_results'] = {
                    'is_valid': validation.is_valid,
                    'errors': validation.errors,
                    'warnings': validation.warnings,
                    'info': validation.info
                }
            
            # Database session lifecycle info
            debug_data['session_info'] = {
                'session_management': 'unified_context_manager',
                'transaction_safety': 'automatic_rollback_on_error'
            }
            
            # Export to JSON
            with open(filepath, 'w', encoding='utf-8') as f:
                json.dump(debug_data, f, indent=2, default=str)
            
            logger.debug("DEBUG: Enhanced debug data exported to: %s", filepath)
            
        except Exception as e:
            logger.warning("Enhanced debug export failed: %s", e)
    
    def generate_debug_report(self, path_id: int) -> Dict[str, Any]:
        """Generate comprehensive debug report for a path"""
        from datetime import datetime
        
        report = {
            'path_id': path_id,
            'timestamp': datetime.now().isoformat(),
            'issues_detected': [],
            'recommendations': [],
            'system_health': {}
        }
        
        try:
            from models.database import get_hvac_session
            from .hvac_validation import HVACValidationFramework
            
            with get_hvac_session() as session:
                path = session.query(HVACPath).filter(HVACPath.id == path_id).first()
                
                if not path:
                    report['issues_detected'].append("Path not found in database")
                    return report
                
                # Run comprehensive validation
                validator = HVACValidationFramework(self.project_id)
                validation = validator.validate_path(path)
                
                report['validation_summary'] = {
                    'is_valid': validation.is_valid,
                    'error_count': len(validation.errors),
                    'warning_count': len(validation.warnings),
                    'info_count': len(validation.info)
                }
                
                # Detect common issues
                if not validation.is_valid:
                    report['issues_detected'].extend(validation.errors)
                
                if validation.warnings:
                    report['issues_detected'].extend(validation.warnings)
                
                # Check segment connectivity
                segments = path.segments
                if segments:
                    if len(segments) > 10:
                        report['recommendations'].append("Path has many segments - consider simplifying")
                    
                    # Check for missing connections
                    disconnected = 0
                    for seg in segments:
                        if not getattr(seg, 'from_component_id', None) or not getattr(seg, 'to_component_id', None):
                            disconnected += 1
                    
                    if disconnected > 0:
                        report['issues_detected'].append(f"{disconnected} segments have missing connections")
                
                # Check mechanical unit integration
                if path.primary_source_id:
                    report['system_health']['mechanical_unit_linked'] = True
                else:
                    report['recommendations'].append("Consider linking to a mechanical unit for more accurate calculations")
                
                report['system_health']['total_segments'] = len(segments) if segments else 0
                report['system_health']['has_validation_framework'] = True
                report['system_health']['unified_segment_ordering'] = True
                report['system_health']['session_management'] = 'enhanced'
                
        except Exception as e:
            report['issues_detected'].append(f"Debug report generation failed: {e}")
        
        return report
    
    # --- Debug export helper ---
    def _debug_export_path_result(self, hvac_path: HVACPath, path_data: Dict[str, Any], calc_results: Dict[str, Any]) -> None:
        """Export per-path, per-element spectra and summary as JSON and CSV.
        Controlled by HVAC_DEBUG_EXPORT env var (1/true/yes/on)."""
        try:
            # Prepare directory
            base_dir = os.path.join(get_user_data_directory(), "debug_exports", f"project_{getattr(hvac_path, 'project_id', 'unknown')}")
            os.makedirs(base_dir, exist_ok=True)
            # Prepare filenames
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            raw_name = getattr(hvac_path, 'name', '') or f"path_{hvac_path.id}"
            safe_name = ''.join(ch if (ch.isalnum() or ch in {'-', '_'}) else '_' for ch in raw_name)
            json_path = os.path.join(base_dir, f"path_{hvac_path.id}_{safe_name}_{timestamp}.json")
            csv_path = os.path.join(base_dir, f"path_{hvac_path.id}_{safe_name}_{timestamp}.csv")

            # Frequency bands (engine standard)
            bands = [63, 125, 250, 500, 1000, 2000, 4000, 8000]

            # Build JSON payload
            payload: Dict[str, Any] = {
                'project_id': getattr(hvac_path, 'project_id', None),
                'path_id': hvac_path.id,
                'path_name': raw_name,
                'timestamp': timestamp,
                'frequency_bands_hz': bands,
                'source': {
                    'noise_dba': calc_results.get('source_noise'),
                    'octave_band_levels': (path_data.get('source_component') or {}).get('octave_band_levels')
                },
                'terminal': {
                    'noise_dba': calc_results.get('terminal_noise'),
                    'octave_band_spectrum': calc_results.get('octave_band_spectrum')
                },
                'nc_rating': calc_results.get('nc_rating'),
                'total_attenuation_dba': calc_results.get('total_attenuation_dba', calc_results.get('total_attenuation')),
                'elements': []
            }

            segs: List[Dict[str, Any]] = path_data.get('segments', []) or []
            elements: List[Dict[str, Any]] = calc_results.get('path_segments', []) or []
            for elem in elements:
                order = int(elem.get('element_order', -1))
                etype = elem.get('element_type')
                geometry: Optional[Dict[str, Any]] = None
                # Map non-source, non-terminal elements to segment geometry by order-1
                if etype != 'source' and order >= 1 and order - 1 < len(segs):
                    s = segs[order - 1]
                    geometry = {
                        'length_ft': float(s.get('length', 0.0) or 0.0),
                        'duct_shape': s.get('duct_shape'),
                        'duct_type': s.get('duct_type'),
                        'width_in': float(s.get('duct_width', 0.0) or 0.0),
                        'height_in': float(s.get('duct_height', 0.0) or 0.0),
                        'diameter_in': float(s.get('diameter', 0.0) or 0.0),
                        'lining_in': float(s.get('lining_thickness', 0.0) or 0.0),
                    }
                payload['elements'].append({
                    'element_order': order,
                    'element_type': etype,
                    'element_id': elem.get('element_id'),
                    'noise_before_dba': elem.get('noise_before'),
                    'noise_after_dba': elem.get('noise_after_dba', elem.get('noise_after')),
                    'nc_rating': elem.get('nc_rating'),
                    'attenuation_dba': elem.get('attenuation_dba'),
                    'generated_dba': elem.get('generated_dba'),
                    'attenuation_spectrum': elem.get('attenuation_spectrum'),
                    'generated_spectrum': elem.get('generated_spectrum'),
                    'noise_after_spectrum': elem.get('noise_after_spectrum'),
                    'geometry': geometry,
                })

            # Write JSON
            with open(json_path, 'w', encoding='utf-8') as jf:
                _json.dump(payload, jf, indent=2)

            # Write CSV (per-element row with band columns)
            headers = [
                'project_id', 'path_id', 'path_name', 'timestamp',
                'element_order', 'element_type', 'element_id',
                'noise_before_dba', 'noise_after_dba', 'attenuation_dba', 'generated_dba', 'nc_rating',
                'length_ft', 'duct_shape', 'duct_type', 'width_in', 'height_in', 'diameter_in', 'lining_in'
            ]
            # Add band-specific columns
            headers += [f"after_{b}" for b in bands]
            headers += [f"att_{b}" for b in bands]
            headers += [f"gen_{b}" for b in bands]

            with open(csv_path, 'w', newline='', encoding='utf-8') as cf:
                writer = _csv.DictWriter(cf, fieldnames=headers)
                writer.writeheader()
                for elem in payload['elements']:
                    row = {
                        'project_id': payload['project_id'],
                        'path_id': payload['path_id'],
                        'path_name': payload['path_name'],
                        'timestamp': payload['timestamp'],
                        'element_order': elem.get('element_order'),
                        'element_type': elem.get('element_type'),
                        'element_id': elem.get('element_id'),
                        'noise_before_dba': elem.get('noise_before_dba'),
                        'noise_after_dba': elem.get('noise_after_dba'),
                        'attenuation_dba': elem.get('attenuation_dba'),
                        'generated_dba': elem.get('generated_dba'),
                        'nc_rating': elem.get('nc_rating'),
                        'length_ft': (elem.get('geometry') or {}).get('length_ft'),
                        'duct_shape': (elem.get('geometry') or {}).get('duct_shape'),
                        'duct_type': (elem.get('geometry') or {}).get('duct_type'),
                        'width_in': (elem.get('geometry') or {}).get('width_in'),
                        'height_in': (elem.get('geometry') or {}).get('height_in'),
                        'diameter_in': (elem.get('geometry') or {}).get('diameter_in'),
                        'lining_in': (elem.get('geometry') or {}).get('lining_in'),
                    }
                    after = elem.get('noise_after_spectrum') or []
                    att = elem.get('attenuation_spectrum') or []
                    gen = elem.get('generated_spectrum') or []
                    # Normalize to 8 values
                    def _pad(x):
                        if not isinstance(x, list):
                            return [0.0] * 8
                        return (list(x) + [0.0] * 8)[:8]
                    after8 = _pad(after)
                    att8 = _pad(att)
                    gen8 = _pad(gen)
                    for i, b in enumerate(bands):
                        row[f"after_{b}"] = after8[i]
                        row[f"att_{b}"] = att8[i]
                        row[f"gen_{b}"] = gen8[i]
                    writer.writerow(row)
        except Exception as ex:
            # Don't break main flow on debug export failures
            logger.warning("Exception during export for path %s: %s", getattr(hvac_path, 'id', '?'), ex)
    
    def update_segment_properties(self, segment_id: int, properties: Dict) -> bool:
        """
        Update HVAC segment properties
        
        Args:
            segment_id: Segment ID
            properties: Dictionary of properties to update
            
        Returns:
            True if successful
        """
        session = None
        try:
            session = get_session()
            segment = session.query(HVACSegment).filter(HVACSegment.id == segment_id).first()
            
            if not segment:
                session.close()
                return False
            
            # Update properties
            for key, value in properties.items():
                if hasattr(segment, key):
                    setattr(segment, key, value)
            
            session.commit()
            
            # Recalculate path noise (background origin)
            os.environ['HVAC_CALC_ORIGIN'] = 'background'
            try:
                self.calculate_path_noise(segment.hvac_path_id, origin='background')
            finally:
                try:
                    del os.environ['HVAC_CALC_ORIGIN']
                except Exception:
                    pass
            
            session.close()
            return True
            
        except Exception as e:
            if session is not None:
                try:
                    session.rollback()
                except Exception:
                    pass
                try:
                    session.close()
                except Exception:
                    pass
            logger.error("Error updating segment properties: %s", e)
            return False
    
    def add_segment_fitting(self, segment_id: int, fitting_type: str, position: float = 0.0) -> bool:
        """
        Add fitting to HVAC segment
        
        Args:
            segment_id: Segment ID
            fitting_type: Type of fitting
            position: Position on segment (feet from start)
            
        Returns:
            True if successful
        """
        session = None
        try:
            session = get_session()
            
            fitting = SegmentFitting(
                segment_id=segment_id,
                fitting_type=fitting_type,
                position_on_segment=position,
                noise_adjustment=self.get_fitting_noise_adjustment(fitting_type)
            )
            
            session.add(fitting)
            session.commit()
            
            # Recalculate path noise (background origin)
            segment = session.query(HVACSegment).filter(HVACSegment.id == segment_id).first()
            if segment:
                os.environ['HVAC_CALC_ORIGIN'] = 'background'
                try:
                    self.calculate_path_noise(segment.hvac_path_id, origin='background')
                finally:
                    try:
                        del os.environ['HVAC_CALC_ORIGIN']
                    except Exception:
                        pass
            
            session.close()
            return True
            
        except Exception as e:
            if session is not None:
                try:
                    session.rollback()
                except Exception:
                    pass
                try:
                    session.close()
                except Exception:
                    pass
            logger.error("Error adding segment fitting: %s", e)
            return False
    
    def get_path_summary(self, project_id: int) -> Dict:
        """
        Get summary of all HVAC paths in project
        
        Args:
            project_id: Project ID
            
        Returns:
            Summary dictionary
        """
        session = None
        try:
            session = get_session()
            
            hvac_paths = session.query(HVACPath).filter(
                HVACPath.project_id == project_id
            ).all()
            
            summary = {
                'total_paths': len(hvac_paths),
                'calculated_paths': 0,
                'avg_noise_level': 0.0,
                'avg_nc_rating': 0.0,
                'paths_by_type': {},
                'paths_over_nc45': 0
            }
            
            total_noise = 0.0
            total_nc = 0.0
            
            for path in hvac_paths:
                if path.calculated_noise is not None:
                    summary['calculated_paths'] += 1
                    total_noise += path.calculated_noise
                    
                    if path.calculated_nc is not None:
                        total_nc += path.calculated_nc
                        if path.calculated_nc > 45:
                            summary['paths_over_nc45'] += 1
                
                # Count by type
                path_type = path.path_type or 'unknown'
                summary['paths_by_type'][path_type] = summary['paths_by_type'].get(path_type, 0) + 1
            
            if summary['calculated_paths'] > 0:
                summary['avg_noise_level'] = total_noise / summary['calculated_paths']
                summary['avg_nc_rating'] = total_nc / summary['calculated_paths']
            
            session.close()
            return summary
            
        except Exception as e:
            try:
                if session is not None:
                    session.close()
            except Exception:
                pass
            logger.error("Error getting path summary: %s", e)
            return {
                'total_paths': 0,
                'calculated_paths': 0,
                'avg_noise_level': 0.0,
                'avg_nc_rating': 0.0,
                'paths_by_type': {},
                'paths_over_nc45': 0
            }
    
    def export_path_results(self, project_id: int) -> List[Dict]:
        """
        Export HVAC path results for Excel/reporting
        
        Args:
            project_id: Project ID
            
        Returns:
            List of path result dictionaries
        """
        results = []
        
        session = None
        try:
            session = get_session()
            
            hvac_paths = session.query(HVACPath).filter(
                HVACPath.project_id == project_id
            ).all()
            
            for path in hvac_paths:
                result = {
                    'Path Name': path.name,
                    'Path Type': path.path_type or 'supply',
                    'Description': path.description or '',
                    'Calculated Noise (dBA)': path.calculated_noise or 0,
                    'NC Rating': path.calculated_nc or 0,
                    'Noise / NC Basis': 'Room Lp' if path.nc_basis == 'Lp' else 'Terminal Lw (uncorrected)',
                    'Segment Count': len(path.segments),
                    'Total Length (ft)': sum(seg.length or 0 for seg in path.segments),
                    'Target Space': path.target_space.name if path.target_space else ''
                }
                results.append(result)
            
            session.close()
            
        except Exception as e:
            try:
                if session is not None:
                    session.close()
            except Exception:
                pass
            logger.error("Error exporting path results: %s", e)
        
        return results