"""
Path Data Builder - Refactored components for building HVAC path data
Breaks down large methods into focused, testable components
"""

import logging
from typing import Dict, List, Optional, Any
import json
from sqlalchemy.orm import Session

from models.hvac import HVACPath, HVACSegment, HVACComponent, SilencerProduct
from models.mechanical import MechanicalUnit
from .hvac_constants import NUM_OCTAVE_BANDS
from .mechanical_spectrum_select import mechanical_unit_spectrum_for_path

logger = logging.getLogger(__name__)


def inject_silencer_elements(segment_data_list: List[Dict], hvac_path: HVACPath, session: Session) -> List[Dict]:
    """Inject silencer element dicts into the segment data list based on the path's element_sequence.
    
    Silencer entries in the element_sequence are positioned relative to other segments.
    This function reads those positions and inserts silencer dicts with their
    insertion loss data so the noise engine can process them.
    """
    element_sequence = None
    try:
        if hasattr(hvac_path, 'get_element_sequence'):
            element_sequence = hvac_path.get_element_sequence()
        elif hasattr(hvac_path, 'element_sequence') and hvac_path.element_sequence:
            element_sequence = json.loads(hvac_path.element_sequence)
    except Exception:
        pass
    
    if not element_sequence:
        return segment_data_list
    
    silencer_entries = [
        (i, entry) for i, entry in enumerate(element_sequence)
        if entry.get('type') == 'silencer'
    ]
    
    if not silencer_entries:
        return segment_data_list
    
    # Build a mapping from sequence index to segment data list index.
    # The element_sequence contains component, segment, and silencer entries interleaved.
    # Segments in element_sequence map 1:1 to segment_data_list entries (in order).
    seg_indices_in_seq = [
        i for i, entry in enumerate(element_sequence)
        if entry.get('type') == 'segment'
    ]
    
    result = list(segment_data_list)
    insertion_offset = 0
    
    for seq_idx, sil_entry in silencer_entries:
        sil_component_id = sil_entry.get('id')
        if not sil_component_id:
            continue
        
        try:
            comp = session.query(HVACComponent).filter(HVACComponent.id == sil_component_id).first()
            if not comp or not comp.is_silencer:
                continue
            
            il_data = {}
            if comp.selected_product_id:
                product = session.query(SilencerProduct).filter(
                    SilencerProduct.id == comp.selected_product_id
                ).first()
                if product:
                    il_data = {
                        '63': float(product.insertion_loss_63 or 0),
                        '125': float(product.insertion_loss_125 or 0),
                        '250': float(product.insertion_loss_250 or 0),
                        '500': float(product.insertion_loss_500 or 0),
                        '1000': float(product.insertion_loss_1000 or 0),
                        '2000': float(product.insertion_loss_2000 or 0),
                        '4000': float(product.insertion_loss_4000 or 0),
                        '8000': float(product.insertion_loss_8000 or 0),
                    }
            
            silencer_dict = {
                'element_type': 'silencer',
                'silencer_product_id': comp.selected_product_id,
                'insertion_loss_data': il_data,
            }
            
            # Determine insert position: find the preceding segment in the sequence
            preceding_seg_list_idx = -1
            for s_list_idx, s_seq_idx in enumerate(seg_indices_in_seq):
                if s_seq_idx < seq_idx:
                    preceding_seg_list_idx = s_list_idx
                else:
                    break
            
            insert_pos = preceding_seg_list_idx + 1 + insertion_offset
            result.insert(insert_pos, silencer_dict)
            insertion_offset += 1
            
        except Exception:
            continue
    
    return result


class SourceComponentBuilder:
    """Handles building source component data with mechanical unit integration"""
    
    def __init__(self, debug_logger, mechanical_unit_finder):
        self.debug_logger = debug_logger
        self.find_mechanical_unit = mechanical_unit_finder
    
    def build_source_from_component(self, source_comp, hvac_path, session) -> Dict:
        """Build source component data from HVACComponent"""
        
        # Enhanced debugging for source component
        logger.debug("--------------------------------")
        logger.debug("DEBUG_SOURCE: Building source component data from HVACComponent")
        logger.debug("--------------------------------")
        logger.debug("DEBUG_SOURCE: Source component object:")
        logger.debug("DEBUG_SOURCE:   Type: %s", type(source_comp))
        logger.debug("DEBUG_SOURCE:   ID: %s", getattr(source_comp, 'id', 'None'))
        logger.debug("DEBUG_SOURCE:   Name: %s", getattr(source_comp, 'name', 'None'))
        logger.debug("DEBUG_SOURCE:   Component type: %s", getattr(source_comp, 'component_type', 'None'))
        logger.debug("DEBUG_SOURCE:   Noise level: %s", getattr(source_comp, 'noise_level', 'None'))
        logger.debug("DEBUG_SOURCE:   CFM attribute: %s", getattr(source_comp, 'cfm', 'None'))
        logger.debug("DEBUG_SOURCE:   Has CFM attr: %s", hasattr(source_comp, 'cfm'))
        logger.debug("DEBUG_SOURCE:   All attributes: %s", [attr for attr in dir(source_comp) if not attr.startswith('_')])
        
        # Try to refresh the object from database
        try:
            session.refresh(source_comp)
            logger.debug("DEBUG_SOURCE: After refresh - CFM: %s", getattr(source_comp, 'cfm', 'None'))
        except Exception as e:
            logger.debug("DEBUG_SOURCE: Could not refresh object: %s", e)
        
        # Try direct database query
        try:
            from models.hvac import HVACComponent
            db_comp = session.query(HVACComponent).filter(HVACComponent.id == source_comp.id).first()
            if db_comp:
                logger.debug("DEBUG_SOURCE: Direct DB query - CFM: %s", db_comp.cfm)
            else:
                logger.debug("DEBUG_SOURCE: Direct DB query - Component not found")
        except Exception as e:
            logger.debug("DEBUG_SOURCE: Direct DB query failed: %s", e)
        
        # Try multiple approaches to get CFM value
        cfm_value = None
        
        # Approach 1: Direct attribute access
        cfm_value = getattr(source_comp, 'cfm', None)
        logger.debug("DEBUG_SOURCE: Approach 1 (direct attr) - CFM: %s", cfm_value)
        
        # Approach 2: Try direct database query if not found
        if cfm_value is None:
            try:
                from models.hvac import HVACComponent
                db_comp = session.query(HVACComponent).filter(HVACComponent.id == source_comp.id).first()
                if db_comp:
                    cfm_value = db_comp.cfm
                    logger.debug("DEBUG_SOURCE: Approach 2 (direct DB query) - CFM: %s", cfm_value)
            except Exception as e:
                logger.debug("DEBUG_SOURCE: Approach 2 failed: %s", e)
        
        # Approach 3: Try accessing via __dict__ if still not found
        if cfm_value is None:
            try:
                cfm_value = source_comp.__dict__.get('cfm')
                logger.debug("DEBUG_SOURCE: Approach 3 (__dict__) - CFM: %s", cfm_value)
            except Exception as e:
                logger.debug("DEBUG_SOURCE: Approach 3 failed: %s", e)
        
        source_data = {
            'component_type': source_comp.component_type,
            'noise_level': source_comp.noise_level,
            'flow_rate': cfm_value  # Include CFM from source component
        }
        
        # Debug CFM assignment
        cfm_value = source_data.get('flow_rate')
        logger.debug("DEBUG_SOURCE: Final source_data: %s", source_data)
        if cfm_value:
            self.debug_logger.info('PathBuilder', 
                f"Source component CFM assigned: {cfm_value} CFM", 
                {'component_type': source_comp.component_type, 'cfm': cfm_value})
        else:
            self.debug_logger.warning('PathBuilder', 
                f"Source component has no CFM value, will use defaults", 
                {'component_type': source_comp.component_type})
        
        # Try to enrich with mechanical unit spectrum
        try:
            unit = self.find_mechanical_unit(source_comp, getattr(hvac_path, 'project_id', None))
            if unit:
                pt = getattr(hvac_path, 'path_type', None) or 'supply'
                pref = getattr(source_comp, 'mechanical_noise_origin', None) or 'auto'
                octave_bands, origin = mechanical_unit_spectrum_for_path(unit, pt, pref)
                source_data['octave_band_levels'] = octave_bands
                if origin:
                    source_data['spectrum_origin'] = origin
                self.debug_logger.info('PathBuilder', 
                    f"Enriched source from mechanical unit '{unit.name}'", 
                    {'octave_bands': octave_bands, 'spectrum_origin': origin})
        except Exception as e:
            self.debug_logger.warning('PathBuilder', 
                "Failed to enrich source with mechanical unit bands", error=e)
        
        return source_data
    
    def build_source_from_mechanical_unit(
        self,
        unit: MechanicalUnit,
        hvac_path: Optional[HVACPath] = None,
        preference: Optional[str] = None,
    ) -> Dict:
        """Build source component data from MechanicalUnit"""
        pt = getattr(hvac_path, 'path_type', None) or 'supply' if hvac_path else 'supply'
        pref = preference if preference is not None else 'auto'
        octave_bands, origin = mechanical_unit_spectrum_for_path(unit, pt, pref)
        noise_level = getattr(unit, 'base_noise_dba', None)
        
        source_data = {
            'component_type': getattr(unit, 'unit_type', None) or 'unit',
            'noise_level': noise_level,
            'octave_band_levels': octave_bands,
        }
        if origin:
            source_data['spectrum_origin'] = origin
        
        self.debug_logger.info('PathBuilder', 
            f"Using mechanical unit '{unit.name}' as source", 
            {'noise_dba': noise_level, 'octave_bands': octave_bands, 'spectrum_origin': origin})
        
        return source_data
    
    def build_fallback_source(self, first_segment) -> Dict:
        """Build source from first segment's from_component (fallback)"""
        if not first_segment.from_component:
            return None
        
        comp = first_segment.from_component
        
        # Enhanced debugging for fallback source component
        logger.debug("--------------------------------")
        logger.debug("DEBUG_FALLBACK: Building fallback source component data from HVACComponent")
        logger.debug("--------------------------------")
        logger.debug("DEBUG_FALLBACK: Fallback source component object:")
        logger.debug("DEBUG_FALLBACK:   Type: %s", type(comp))
        logger.debug("DEBUG_FALLBACK:   ID: %s", getattr(comp, 'id', 'None'))
        logger.debug("DEBUG_FALLBACK:   Name: %s", getattr(comp, 'name', 'None'))
        logger.debug("DEBUG_FALLBACK:   Component type: %s", getattr(comp, 'component_type', 'None'))
        logger.debug("DEBUG_FALLBACK:   Noise level: %s", getattr(comp, 'noise_level', 'None'))
        logger.debug("DEBUG_FALLBACK:   CFM attribute: %s", getattr(comp, 'cfm', 'None'))
        logger.debug("DEBUG_FALLBACK:   Has CFM attr: %s", hasattr(comp, 'cfm'))
        logger.debug("DEBUG_FALLBACK:   All attributes: %s", [attr for attr in dir(comp) if not attr.startswith('_')])
        
        # Try to refresh the object from database
        try:
            # Get session from the segment's relationship
            session = comp._sa_instance_state.session
            session.refresh(comp)
            logger.debug("DEBUG_FALLBACK: After refresh - CFM: %s", getattr(comp, 'cfm', 'None'))
        except Exception as e:
            logger.debug("DEBUG_FALLBACK: Could not refresh object: %s", e)
        
        # Try direct database query
        try:
            from models.hvac import HVACComponent
            session = comp._sa_instance_state.session
            db_comp = session.query(HVACComponent).filter(HVACComponent.id == comp.id).first()
            if db_comp:
                logger.debug("DEBUG_FALLBACK: Direct DB query - CFM: %s", db_comp.cfm)
            else:
                logger.debug("DEBUG_FALLBACK: Direct DB query - Component not found")
        except Exception as e:
            logger.debug("DEBUG_FALLBACK: Direct DB query failed: %s", e)
        
        self.debug_logger.debug('PathBuilder', 
            "Using from_component as fallback source", {
                'comp_id': getattr(comp, 'id', None),
                'name': getattr(comp, 'name', None),
                'type': getattr(comp, 'component_type', None),
                'noise_level': getattr(comp, 'noise_level', None),
            })
        
        # Try multiple approaches to get CFM value
        cfm_value = None
        
        # Approach 1: Direct attribute access
        cfm_value = getattr(comp, 'cfm', None)
        logger.debug("DEBUG_FALLBACK: Approach 1 (direct attr) - CFM: %s", cfm_value)
        
        # Approach 2: Try direct database query if not found
        if cfm_value is None:
            try:
                from models.hvac import HVACComponent
                session = comp._sa_instance_state.session
                db_comp = session.query(HVACComponent).filter(HVACComponent.id == comp.id).first()
                if db_comp:
                    cfm_value = db_comp.cfm
                    logger.debug("DEBUG_FALLBACK: Approach 2 (direct DB query) - CFM: %s", cfm_value)
            except Exception as e:
                logger.debug("DEBUG_FALLBACK: Approach 2 failed: %s", e)
        
        # Approach 3: Try accessing via __dict__ if still not found
        if cfm_value is None:
            try:
                cfm_value = comp.__dict__.get('cfm')
                logger.debug("DEBUG_FALLBACK: Approach 3 (__dict__) - CFM: %s", cfm_value)
            except Exception as e:
                logger.debug("DEBUG_FALLBACK: Approach 3 failed: %s", e)
        
        source_data = {
            'component_type': comp.component_type,
            'noise_level': comp.noise_level,
            'flow_rate': cfm_value  # Include CFM from fallback component
        }
        
        # Debug CFM assignment for fallback
        cfm_value = source_data.get('flow_rate')
        logger.debug("DEBUG_FALLBACK: Final fallback source_data: %s", source_data)
        if cfm_value:
            self.debug_logger.info('PathBuilder', 
                f"Fallback source component CFM assigned: {cfm_value} CFM", 
                {'component_type': comp.component_type, 'cfm': cfm_value})
        else:
            self.debug_logger.warning('PathBuilder', 
                f"Fallback source component has no CFM value, will use defaults", 
                {'component_type': comp.component_type})
        
        return source_data


class PathValidator:
    """Handles validation of path data during construction"""
    
    def __init__(self, debug_logger):
        self.debug_logger = debug_logger
    
    def validate_source_spectrum(self, source_component: Dict) -> bool:
        """Validate that source has required octave band spectrum"""
        bands = source_component.get('octave_band_levels')
        valid_bands = (isinstance(bands, list) and 
                      len(bands) == NUM_OCTAVE_BANDS and 
                      any(isinstance(b, (int, float)) for b in bands))
        
        if not valid_bands:
            self.debug_logger.warning('PathBuilder', 
                "Source missing valid octave band spectrum — proceeding; engine will estimate spectrum from dBA if available",
                {'source_component': source_component})
            return True
        
        return True
    
    def validate_path_completeness(self, path_data: Dict) -> bool:
        """Validate that path data has all required components"""
        required_keys = ['source_component', 'segments']
        
        for key in required_keys:
            if key not in path_data:
                self.debug_logger.error('PathBuilder', 
                    f"Path data missing required key: {key}")
                return False
        
        # Check segments not empty
        if not path_data['segments']:
            self.debug_logger.error('PathBuilder', 
                "Path has no segments")
            return False
        
        return True
    
    def run_range_validation(self, path_data: Dict, validation_framework):
        """Run range validation on path data"""
        try:
            range_validation = validation_framework.validate_calculation_ranges(path_data)
            path_data['validation_result'] = range_validation
            
            if range_validation.has_messages():
                self.debug_logger.info('PathBuilder', 
                    "Path data range validation completed", {
                        'errors': range_validation.errors,
                        'warnings': range_validation.warnings
                    })
        except Exception as e:
            self.debug_logger.error('PathBuilder', 
                "Range validation failed", error=e)


class SegmentProcessor:
    """Handles processing of HVAC segments"""
    
    def __init__(self, debug_logger, segment_data_builder):
        self.debug_logger = debug_logger
        self.build_segment_data = segment_data_builder
    
    def process_segments(self, segments: List[HVACSegment]) -> List[Dict]:
        """Process all segments and return segment data list"""
        segment_data_list = []
        logger.debug("--------------------------------")
        logger.debug("DEBUG_PATH_BUILDER: Processing segments")
        logger.debug("--------------------------------")
        for segment in segments:
            try:
                logger.debug("--------------------------------")
                logger.debug("DEBUG_PATH_BUILDER: Building segment data")
                logger.debug("--------------------------------")
                segment_data = self.build_segment_data(segment)
                logger.debug("DEBUG_PATH_BUILDER: Segment data: %s", segment_data)
                segment_data_list.append(segment_data)

                # FITTING-BASED ELEMENT INSERTION DISABLED
                # Note: Fittings are now considered optional/informational and do not affect NC calculations
                # Use standalone component-based elbows and junctions for acoustic modeling instead
                logger.debug("DEBUG_PATH_BUILDER: Fitting type: %s (fittings DISABLED for NC calc)", segment_data.get('fitting_type'))
                logger.debug("DEBUG_PATH_BUILDER: ⚠️  Use standalone component-based elbows/junctions for acoustic effects")
            except Exception as e:
                self.debug_logger.error('PathBuilder', 
                    f"Failed to process segment {getattr(segment, 'id', 'unknown')}", 
                    error=e)
                # Add placeholder segment to maintain order
                segment_data_list.append({
                    'length': 0.0,
                    'duct_width': 12.0,
                    'duct_height': 8.0,
                    'error': str(e)
                })
        
        self.debug_logger.info('PathBuilder', 
            f"Processed {len(segment_data_list)} segments")
        
        return segment_data_list


class PathDataBuilder:
    """Main orchestrator for building path data"""
    
    def __init__(self, debug_logger, segment_data_builder, mechanical_unit_finder):
        self.debug_logger = debug_logger
        self.source_builder = SourceComponentBuilder(debug_logger, mechanical_unit_finder)
        self.validator = PathValidator(debug_logger)
        self.segment_processor = SegmentProcessor(debug_logger, segment_data_builder)
    
    def build_path_data(self, hvac_path: HVACPath, segments: List[HVACSegment], 
                       validation_framework, session: Session) -> Optional[Dict]:
        """
        Build complete path data from HVAC path and segments.
        
        This is the refactored version of _build_path_data_within_session,
        broken down into focused, testable components.
        """
        path_data = {
            'source_component': {},
            'segments': [],
            'terminal_component': {}
        }
        logger.debug("--------------------------------")
        logger.debug("DEBUG_PATH_BUILDER: Building path data")
        logger.debug("--------------------------------")
        
        # Step 1: Build source component data
        logger.debug("going into _build_source_component")
        source_data = self._build_source_component(hvac_path, segments, session)
        logger.debug("DEBUG_PATH_BUILDER: Source data: %s", source_data)
        if not source_data:
            self.debug_logger.error('PathBuilder', 
                "Failed to build source component data")
            return None
        path_data['source_component'] = source_data
        
        # Step 2: Validate source spectrum
        if not self.validator.validate_source_spectrum(source_data):
            return None
        
        # Step 3: Process segments
        segment_data_list = self.segment_processor.process_segments(segments)
        # Inject silencer elements from element_sequence
        segment_data_list = inject_silencer_elements(segment_data_list, hvac_path, session)
        # Pipeline visibility for segment ordering and types
        try:
            logger.debug("NOISE_PIPELINE: Emitted path elements (order):")
            for idx, seg in enumerate(segment_data_list):
                et = (seg.get('element_type') or 'duct') if isinstance(seg, dict) else 'duct'
                ft = (seg.get('fitting_type') or '-') if isinstance(seg, dict) else '-'
                fr = (seg.get('flow_rate') or 0.0) if isinstance(seg, dict) else 0.0
                logger.debug("  [%s] type=%s, fitting=%s, flow_rate=%s", idx, et, ft, fr)
        except Exception:
            pass
        path_data['segments'] = segment_data_list
        
        # Step 4: Build terminal component (if exists)
        terminal_data = self._build_terminal_component(hvac_path)
        if terminal_data:
            path_data['terminal_component'] = terminal_data
        
        # Step 5: Run validation
        if not self.validator.validate_path_completeness(path_data):
            return None
        
        self.validator.run_range_validation(path_data, validation_framework)
        
        self.debug_logger.info('PathBuilder', 
            "Successfully built path data", {
                'segments_count': len(segment_data_list),
                'has_terminal': bool(terminal_data)
            })
        
        return path_data
    
    def _build_source_component(self, hvac_path: HVACPath, segments: List[HVACSegment], 
                               session: Session) -> Optional[Dict]:
        """Build source component data with fallback strategies"""
        logger.debug("DEBUG_SOURCE_BUILD: Building source component for path %s", getattr(hvac_path, 'id', 'unknown'))
        logger.debug("--------------------------------")
        logger.debug("DEBUG_SOURCE_BUILD: Building source component")
        logger.debug("--------------------------------")
        # Keep a candidate source to use as last resort if equipment strategies fail
        src_candidate: Optional[Dict[str, Any]] = None
        # Strategy 0: the library mechanical unit the user picked as the source
        source_unit_id = getattr(hvac_path, 'primary_source_unit_id', None)
        if source_unit_id:
            unit = session.query(MechanicalUnit).filter(MechanicalUnit.id == source_unit_id).first()
            if unit:
                return self.source_builder.build_source_from_mechanical_unit(unit, hvac_path)

        # Strategy 1: Use explicit primary_source
        logger.debug("going into hvac_path to retrieve primary_source")
        source_comp = getattr(hvac_path, 'primary_source', None)
        logger.debug("DEBUG_SOURCE_BUILD: Strategy 1 - primary_source: %s", source_comp)
        if source_comp:
            # Validate component type as equipment-like; otherwise prefer MU/segment strategies
            comp_type = (getattr(source_comp, 'component_type', None) or '').lower()
            allowed_equipment_types = {
                'fan', 'ahu', 'equipment', 'unit', 'rtu', 'vav', 'fcu', 'silencer', 'mechanical_unit'
            }
            is_equipment_like = comp_type in allowed_equipment_types
            logger.debug("DEBUG_SOURCE_BUILD: Using Strategy 1 - primary_source")
            src = self.source_builder.build_source_from_component(source_comp, hvac_path, session)
            bands = (src or {}).get('octave_band_levels')
            if bands and isinstance(bands, list) and len(bands) == NUM_OCTAVE_BANDS:
                return src
            if not is_equipment_like:
                try:
                    self.debug_logger.warning('PathBuilder',
                        "Primary source is non-equipment type; deferring to MU/segment strategies",
                        {'component_id': getattr(source_comp, 'id', None), 'component_type': comp_type})
                except Exception:
                    pass
            # Try to enrich via first segment's from_component Mechanical Unit (legacy parity)

            try:
                if segments:
                    first_seg = segments[0]
                    from_comp = getattr(first_seg, 'from_component', None)
                else:
                    from_comp = None
                if from_comp is not None:
                    unit = self.source_builder.find_mechanical_unit(from_comp, getattr(hvac_path, 'project_id', None))
                    if unit:
                        pt = getattr(hvac_path, 'path_type', None) or 'supply'
                        pref = getattr(source_comp, 'mechanical_noise_origin', None) or 'auto'
                        octave_bands, origin = mechanical_unit_spectrum_for_path(unit, pt, pref)
                        if octave_bands:
                            # preserve flow_rate from existing src
                            src = src or {}
                            src['octave_band_levels'] = octave_bands
                            if origin:
                                src['spectrum_origin'] = origin
                            logger.debug("DEBUG_SOURCE_BUILD: Enriched primary_source from first segment MU bands")
                            return src
            except Exception as _e:
                logger.warning("MU enrichment from first segment failed: %s", _e)
            # For equipment-like components, accept as source; otherwise keep as candidate and try Strategy 2/3
            if is_equipment_like:
                return src
            else:
                src_candidate = src
        
        
        # Strategy 3: Use first segment's from_component
        logger.debug("DEBUG_SOURCE_BUILD: Strategy 3 - first segment from_component")
        logger.debug("DEBUG_SOURCE_BUILD: Number of segments: %s", len(segments) if segments else 0)
        if segments:
            logger.debug("DEBUG_SOURCE_BUILD: First segment from_component: %s", getattr(segments[0], 'from_component', None))
            # Try to map first segment's from_component to a Mechanical Unit first
            try:
                from_comp = getattr(segments[0], 'from_component', None)
                if from_comp is not None:
                    unit = self.source_builder.find_mechanical_unit(from_comp, getattr(hvac_path, 'project_id', None))
                else:
                    unit = None
                if unit:
                    logger.debug("DEBUG_SOURCE_BUILD: Strategy 3 - found Mechanical Unit for first segment from_component")
                    mo = getattr(from_comp, 'mechanical_noise_origin', None) or 'auto'
                    return self.source_builder.build_source_from_mechanical_unit(unit, hvac_path, mo)
            except Exception as _e:
                try:
                    self.debug_logger.warning('PathBuilder',
                        'Strategy 3 MU lookup failed; falling back to component source',
                        {'error': str(_e)})
                except Exception:
                    pass
            # Fallback to using the component directly
            fallback_source = self.source_builder.build_fallback_source(segments[0])
            if fallback_source:
                logger.debug("DEBUG_SOURCE_BUILD: Using Strategy 3 - fallback source")
                return fallback_source
        
        logger.debug("DEBUG_SOURCE_BUILD: No valid source component found")
        self.debug_logger.error('PathBuilder', 
            "No valid source component found")
        # As a last resort, return the Strategy 1 candidate if available
        if src_candidate:
            try:
                self.debug_logger.warning('PathBuilder',
                    'Returning non-equipment primary source as last resort',
                    {'component_id': getattr(source_comp, 'id', None), 'component_type': comp_type})
            except Exception:
                pass
            return src_candidate
        return None
    
    def _build_terminal_component(self, hvac_path: HVACPath) -> Optional[Dict]:
        """Build terminal component data if target space exists"""
        target_space = getattr(hvac_path, 'target_space', None)
        if target_space:
            return {
                'room_volume': getattr(target_space, 'volume', 1000.0),
                'room_absorption': getattr(target_space, 'total_absorption', 100.0)
            }
        return None