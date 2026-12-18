"""
Space model - represents rooms/spaces for acoustic analysis
"""

from sqlalchemy import Column, Integer, String, DateTime, Text, ForeignKey, Float, Enum
from sqlalchemy.orm import relationship
from datetime import datetime
from .database import Base
import enum
import math
import logging
import warnings

logger = logging.getLogger(__name__)


class SurfaceType(enum.Enum):
    """Enum for surface types"""
    CEILING = "ceiling"
    WALL = "wall"
    FLOOR = "floor"


class SpaceSurfaceMaterial(Base):
    """Model for storing multiple materials per surface type in a space"""
    __tablename__ = 'space_surface_materials'
    
    id = Column(Integer, primary_key=True)
    space_id = Column(Integer, ForeignKey('spaces.id'), nullable=False)
    surface_type = Column(Enum(SurfaceType), nullable=False)
    material_key = Column(String(200), nullable=False)  # Reference to material in STANDARD_MATERIALS
    order_index = Column(Integer, default=0)  # For maintaining order of materials
    
    # Relationships
    space = relationship("Space", back_populates="surface_materials")
    
    def __repr__(self):
        return f"<SpaceSurfaceMaterial(space_id={self.space_id}, surface_type={self.surface_type.value}, material_key='{self.material_key}')>"
    
    def to_dict(self):
        """Convert space surface material to dictionary for JSON serialization"""
        return {
            'id': self.id,
            'space_id': self.space_id,
            'surface_type': self.surface_type.value if self.surface_type else None,
            'material_key': self.material_key,
            'order_index': self.order_index,
        }


class SpaceNoiseSource(Base):
    """Noise source within a space, no duct path. Uses Shultz method for receiver calculation."""
    __tablename__ = 'space_noise_sources'

    id = Column(Integer, primary_key=True)
    space_id = Column(Integer, ForeignKey('spaces.id'), nullable=False)
    name = Column(String(255), nullable=False)  # e.g., "Unit Heater-1", "Inline Fan"

    # Acoustic properties
    base_noise_dba = Column(Float)  # Overall dB(A) - used to estimate octave spectrum

    # Receiver characteristics (required by user)
    distance_to_receiver_ft = Column(Float, nullable=False)  # Distance to receiver in space
    outlet_configuration = Column(String(20), nullable=False)  # 'single' | 'array'

    # For array: number of outlets. floor_area_per_outlet = space.floor_area / num_outlets
    num_outlets = Column(Integer)  # Required when outlet_configuration='array'

    created_date = Column(DateTime, default=datetime.utcnow)

    space = relationship("Space", back_populates="space_noise_sources")

    def __repr__(self):
        return f"<SpaceNoiseSource(id={self.id}, name='{self.name}', space_id={self.space_id})>"

    def to_dict(self):
        return {
            'id': self.id,
            'space_id': self.space_id,
            'name': self.name,
            'base_noise_dba': self.base_noise_dba,
            'distance_to_receiver_ft': self.distance_to_receiver_ft,
            'outlet_configuration': self.outlet_configuration,
            'num_outlets': self.num_outlets,
            'created_date': self.created_date.isoformat() if self.created_date else None,
        }


class Space(Base):
    """Space model for storing room/space information"""
    __tablename__ = 'spaces'
    
    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey('projects.id'), nullable=False)
    drawing_id = Column(Integer, ForeignKey('drawings.id'), nullable=True)  # Direct reference to drawing
    drawing_set_id = Column(Integer, ForeignKey('drawing_sets.id'), nullable=True)  # Drawing set association
    name = Column(String(255), nullable=False)
    description = Column(Text)
    room_type = Column(String(100))  # Room type preset (office, classroom, auditorium, etc.)
    
    # Geometry (calculated from drawing)
    floor_area = Column(Float)      # square feet
    ceiling_area = Column(Float)    # square feet (defaults to floor_area if not set)
    ceiling_height = Column(Float)  # feet
    volume = Column(Float)          # cubic feet
    wall_area = Column(Float)       # square feet (calculated)
    total_surface_area = Column(Float)       # square feet (calculated)

    # Space identification for LEED compliance
    room_id = Column(String(50))  # e.g., "105", "A-201"
    location_in_project = Column(String(100))  # e.g., "Level 1", "Ground Floor"
    space_type = Column(String(100))  # e.g., "Classroom", "Office", "Corridor"
    
    # Acoustic properties
    target_rt60 = Column(Float, default=0.8)     # Target RT60 in seconds
    calculated_rt60 = Column(Float)              # Calculated RT60
    
    # Surface materials (for RT60 calculation)
    ceiling_material = Column(String(100))
    wall_material = Column(String(100))
    floor_material = Column(String(100))
    
    # HVAC noise
    target_nc = Column(Float)     # Target NC rating for this space
    calculated_nc = Column(Float)  # Calculated NC rating

    # Ceiling assembly for radiated noise calculations (per-space definition)
    # Options: 'mineral_fiber_lay_in', 'glass_fiber_lay_in', 'gypsum_board',
    #          'exposed_structure', 'roof_deck', 'custom'
    ceiling_assembly_type = Column(String(50), default='mineral_fiber_lay_in')

    # Custom ceiling attenuation values (dB) - used when ceiling_assembly_type='custom'
    # 6 octave bands: 125, 250, 500, 1000, 2000, 4000 Hz
    ceiling_attn_125 = Column(Float)
    ceiling_attn_250 = Column(Float)
    ceiling_attn_500 = Column(Float)
    ceiling_attn_1000 = Column(Float)
    ceiling_attn_2000 = Column(Float)
    ceiling_attn_4000 = Column(Float)

    # For rooftop units: roof assembly STC rating (used when ceiling_assembly_type='roof_deck')
    roof_assembly_stc = Column(Integer)

    created_date = Column(DateTime, default=datetime.utcnow)
    modified_date = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    project = relationship("Project", back_populates="spaces")
    drawing = relationship("Drawing", back_populates="spaces")  # Direct relationship to drawing
    drawing_set = relationship("DrawingSet")
    room_boundaries = relationship("RoomBoundary", back_populates="space", cascade="all, delete-orphan")
    hvac_paths = relationship("HVACPath", back_populates="target_space")
    space_noise_sources = relationship("SpaceNoiseSource", back_populates="space", cascade="all, delete-orphan")

    # Enhanced RT60 relationships
    surface_instances = relationship("RoomSurfaceInstance", back_populates="space", cascade="all, delete-orphan")
    rt60_results = relationship("RT60CalculationResult", back_populates="space", cascade="all, delete-orphan")
    # HVAC receiver results
    receiver_results = relationship("HVACReceiverResult", back_populates="space", cascade="all, delete-orphan")
    
    # New surface materials relationship
    surface_materials = relationship("SpaceSurfaceMaterial", back_populates="space", cascade="all, delete-orphan", order_by="SpaceSurfaceMaterial.order_index")
    
    # Partition isolation relationships
    partitions = relationship("SpacePartition", back_populates="space",
                             foreign_keys="SpacePartition.space_id",
                             cascade="all, delete-orphan")

    # Radiated noise paths affecting this space
    radiated_noise_paths = relationship("RadiatedNoisePath", back_populates="receiver_space",
                                        cascade="all, delete-orphan")
    breakout_noise_paths = relationship("BreakoutNoisePath", back_populates="receiver_space",
                                        cascade="all, delete-orphan")

    def __repr__(self):
        return f"<Space(id={self.id}, name='{self.name}', project_id={self.project_id})>"

    def get_drawing_locations(self):
        """Get all drawing locations where this space appears"""
        from models import get_session
        from models.drawing_location import DrawingLocation, LocationType
        from sqlalchemy.orm import joinedload

        session = get_session()
        try:
            locations = (
                session.query(DrawingLocation)
                .options(
                    joinedload(DrawingLocation.drawing_set),
                    joinedload(DrawingLocation.drawing)
                )
                .filter(
                    DrawingLocation.location_type == LocationType.SPACE,
                    DrawingLocation.element_id == self.id
                )
                .all()
            )
            return locations
        finally:
            session.close()

    def get_primary_location_label(self):
        """Get a summary of where this space is located"""
        locations = self.get_drawing_locations()

        if not locations:
            if self.drawing_set:
                return f"Set: {self.drawing_set.name}" if hasattr(self.drawing_set, 'name') else "In drawing set"
            elif self.drawing:
                return f"Dwg: {self.drawing.name}" if hasattr(self.drawing, 'name') else "In drawing"
            return "No location"

        # Return first location's label
        return locations[0].get_location_label()
    
    def get_ceiling_area(self):
        """Get ceiling area, defaulting to floor area if not explicitly set"""
        return self.ceiling_area if self.ceiling_area is not None else (self.floor_area or 0.0)
    
    def calculate_total_surface_area(self):
        """Calculate total surface area as floor + ceiling + walls (square feet).

        - Ceiling area uses `self.ceiling_area` if set, otherwise defaults to floor area.
        - Wall area uses `self.wall_area` if available; otherwise, it is
          estimated as `perimeter × ceiling_height`.
        """
        floor_area = self.floor_area or 0.0
        ceiling_area = self.get_ceiling_area()
        wall_area = self.wall_area
        if wall_area is None:
            perimeter = self.calculate_perimeter()
            height = self.ceiling_height or 0.0
            wall_area = (perimeter * height) if (perimeter and height) else 0.0
        self.total_surface_area = floor_area + ceiling_area + wall_area
        return self.total_surface_area
    
    def calculate_volume(self):
        """Calculate volume from floor area and ceiling height"""
        if self.floor_area and self.ceiling_height:
            self.volume = self.floor_area * self.ceiling_height
    
    def calculate_wall_area(self, perimeter):
        """Calculate wall area from perimeter and ceiling height"""
        if perimeter and self.ceiling_height:
            self.wall_area = perimeter * self.ceiling_height
    
    def get_latest_rt60_result(self):
        """Get the most recent RT60 calculation result"""
        if self.rt60_results:
            return max(self.rt60_results, key=lambda r: r.calculation_date)
        return None

    def get_latest_receiver_result(self):
        """Get the most recent HVAC receiver background noise result"""
        if getattr(self, 'receiver_results', None):
            return max(self.receiver_results, key=lambda r: r.calculation_date)
        return None
    
    def get_total_surface_area(self):
        """Get total surface area as floor + ceiling + walls (square feet)."""
        return self.calculate_total_surface_area()
    
    def get_surfaces_by_category(self, category_name):
        """Get surface instances filtered by category"""
        return [instance for instance in self.surface_instances 
                if instance.surface_type and instance.surface_type.category 
                and instance.surface_type.category.name == category_name]
    
    def calculate_perimeter(self):
        """Calculate perimeter from room boundaries (assumes rectangular room)"""
        if not self.room_boundaries:
            return 0.0
        
        # Use the first boundary to estimate perimeter
        boundary = self.room_boundaries[0]
        # Convert pixel dimensions to real dimensions using boundary's calculated area
        if boundary.calculated_area and boundary.width and boundary.height:
            # Assuming rectangular: area = width * height, perimeter = 2 * (width + height)
            aspect_ratio = boundary.width / boundary.height
            width_real = (boundary.calculated_area * aspect_ratio) ** 0.5
            height_real = boundary.calculated_area / width_real
            return 2 * (width_real + height_real)
        
        return 0.0
    
    def get_surface_materials(self, surface_type):
        """Get all materials for a specific surface type"""
        if isinstance(surface_type, str):
            surface_type = SurfaceType(surface_type)
        
        return [sm.material_key for sm in self.surface_materials 
                if sm.surface_type == surface_type]
    
    def set_surface_materials(self, surface_type, material_keys, session=None):
        """Set materials for a specific surface type"""
        if isinstance(surface_type, str):
            surface_type = SurfaceType(surface_type)
        
        # Remove existing materials for this surface type
        existing_materials = [sm for sm in self.surface_materials 
                            if sm.surface_type == surface_type]
        for sm in existing_materials:
            if session:
                session.delete(sm)
            else:
                self.surface_materials.remove(sm)
        
        # Add new materials
        for i, material_key in enumerate(material_keys):
            new_material = SpaceSurfaceMaterial(
                space_id=self.id,
                surface_type=surface_type,
                material_key=material_key,
                order_index=i
            )
            self.surface_materials.append(new_material)
    
    def get_ceiling_materials(self):
        """Get ceiling materials (convenience method)"""
        return self.get_surface_materials(SurfaceType.CEILING)
    
    def get_wall_materials(self):
        """Get wall materials (convenience method)"""
        return self.get_surface_materials(SurfaceType.WALL)
    
    def get_floor_materials(self):
        """Get floor materials (convenience method)"""
        return self.get_surface_materials(SurfaceType.FLOOR)

    def get_primary_ceiling_material(self):
        """Get the primary ceiling material, preferring new system with legacy fallback.

        Returns the first material from the new surface_materials system, or falls back
        to the legacy ceiling_material field if no new materials exist.
        """
        materials = self.get_ceiling_materials()
        if materials:
            return materials[0]
        return self.ceiling_material

    def get_primary_wall_material(self):
        """Get the primary wall material, preferring new system with legacy fallback.

        Returns the first material from the new surface_materials system, or falls back
        to the legacy wall_material field if no new materials exist.
        """
        materials = self.get_wall_materials()
        if materials:
            return materials[0]
        return self.wall_material

    def get_primary_floor_material(self):
        """Get the primary floor material, preferring new system with legacy fallback.

        Returns the first material from the new surface_materials system, or falls back
        to the legacy floor_material field if no new materials exist.
        """
        materials = self.get_floor_materials()
        if materials:
            return materials[0]
        return self.floor_material

    def get_all_ceiling_materials(self):
        """Get all ceiling materials as a list, preferring new system with legacy fallback."""
        materials = self.get_ceiling_materials()
        if materials:
            return materials
        return [self.ceiling_material] if self.ceiling_material else []

    def get_all_wall_materials(self):
        """Get all wall materials as a list, preferring new system with legacy fallback."""
        materials = self.get_wall_materials()
        if materials:
            return materials
        return [self.wall_material] if self.wall_material else []

    def get_all_floor_materials(self):
        """Get all floor materials as a list, preferring new system with legacy fallback."""
        materials = self.get_floor_materials()
        if materials:
            return materials
        return [self.floor_material] if self.floor_material else []

    def migrate_legacy_materials(self, session=None):
        """Migrate legacy single materials to new multiple materials system"""
        # Only migrate if we have legacy materials and no new materials
        if not self.surface_materials:
            migrations = []
            
            if self.ceiling_material:
                migrations.append((SurfaceType.CEILING, [self.ceiling_material]))
            if self.wall_material:
                migrations.append((SurfaceType.WALL, [self.wall_material]))
            if self.floor_material:
                migrations.append((SurfaceType.FLOOR, [self.floor_material]))
            
            for surface_type, materials in migrations:
                self.set_surface_materials(surface_type, materials, session)
    
    def get_average_absorption_coefficient(self, surface_type, materials_db=None):
        """Get average absorption coefficient for a surface type with multiple materials"""
        from data.materials import STANDARD_MATERIALS
        if materials_db is None:
            materials_db = STANDARD_MATERIALS
            
        materials = self.get_surface_materials(surface_type)
        if not materials:
            return 0.0
            
        total_coeff = 0.0
        valid_materials = 0
        
        for material_key in materials:
            if material_key in materials_db:
                material = materials_db[material_key]
                coeff = material.get('nrc', material['absorption_coeff'])
                total_coeff += coeff
                valid_materials += 1
                
        return total_coeff / valid_materials if valid_materials > 0 else 0.0
    
    def get_drawing_name(self):
        """Get the name of the associated drawing"""
        return self.drawing.name if self.drawing else "No Drawing"
    
    def get_primary_room_boundary(self):
        """Get the primary room boundary (first one) for this space"""
        return self.room_boundaries[0] if self.room_boundaries else None
        
    def get_room_boundaries_on_drawing(self, drawing_id):
        """Get room boundaries for this space on a specific drawing"""
        return [rb for rb in self.room_boundaries if rb.drawing_id == drawing_id]
        
    def set_drawing_from_boundaries(self, session=None):
        """Set drawing_id based on the most common drawing in room boundaries"""
        if not self.room_boundaries:
            return
            
        # Count boundaries per drawing
        drawing_counts = {}
        for boundary in self.room_boundaries:
            drawing_id = boundary.drawing_id
            drawing_counts[drawing_id] = drawing_counts.get(drawing_id, 0) + 1
        
        # Set to the drawing with the most boundaries
        if drawing_counts:
            most_common_drawing = max(drawing_counts.items(), key=lambda x: x[1])[0]
            self.drawing_id = most_common_drawing
    
    def get_hvac_paths(self):
        """Get all HVAC paths that serve this space"""
        return [path for path in self.hvac_paths]

    def get_ceiling_attenuation(self):
        """Get ceiling attenuation values for radiated noise calculations.

        Returns a list of 6 dB values for octave bands [125, 250, 500, 1000, 2000, 4000] Hz.
        Uses AHRI 885 Appendix E data for standard ceiling types, or custom values if defined.
        """
        # AHRI 885 Appendix E ceiling attenuation (dB) [125, 250, 500, 1k, 2k, 4k Hz]
        CEILING_ATTENUATION = {
            'mineral_fiber_lay_in': [18, 19, 20, 26, 31, 36],
            'glass_fiber_lay_in': [16, 17, 18, 24, 29, 34],
            'gypsum_board': [22, 24, 26, 30, 35, 40],
            'exposed_structure': [0, 0, 0, 0, 0, 0],
            'roof_deck': None,  # Use STC-to-TL conversion
        }

        ceiling_type = self.ceiling_assembly_type or 'mineral_fiber_lay_in'

        if ceiling_type == 'custom':
            # Use user-defined custom attenuation values
            return [
                self.ceiling_attn_125 or 0.0,
                self.ceiling_attn_250 or 0.0,
                self.ceiling_attn_500 or 0.0,
                self.ceiling_attn_1000 or 0.0,
                self.ceiling_attn_2000 or 0.0,
                self.ceiling_attn_4000 or 0.0,
            ]
        elif ceiling_type == 'roof_deck':
            # Return None to signal that STC-to-TL conversion is needed
            return None
        elif ceiling_type in CEILING_ATTENUATION:
            return CEILING_ATTENUATION[ceiling_type]
        else:
            # Fallback to mineral fiber
            return CEILING_ATTENUATION['mineral_fiber_lay_in']

    def is_exposed_ceiling(self):
        """Check if the space has an exposed structure ceiling (no acoustic attenuation)."""
        return self.ceiling_assembly_type == 'exposed_structure'

    def is_roof_deck_ceiling(self):
        """Check if the space is below a roof deck (for rooftop unit calculations)."""
        return self.ceiling_assembly_type == 'roof_deck'
    
    def calculate_mechanical_background_noise(self):
        """Calculate mechanical background noise from HVAC paths serving this space.

        This method delegates to SpaceNoiseService for improved testability
        and separation of concerns.

        Returns:
            dict: Contains nc_rating, sound_pressure_levels, paths_analyzed, success, and optionally error
        """
        from calculations.space_noise_service import calculate_space_mechanical_noise
        return calculate_space_mechanical_noise(self)
    
    def get_mechanical_noise_status(self):
        """Get a summary of mechanical background noise status.

        ``sources_excluded`` counts sources (duct paths, in-space sources,
        radiated equipment) left out of the NC because no room sound pressure
        could be calculated; ``warnings`` says why. When any are excluded the
        message says so, since the real NC may be higher.
        """
        noise_results = self.calculate_mechanical_background_noise()
        excluded = int(noise_results.get('sources_excluded') or 0)
        source_notes = list(noise_results.get('warnings') or [])
        excluded_note = f"{excluded} source(s) left out: receiver room data missing" if excluded else ""

        if not noise_results.get('success'):
            if excluded:
                # Sources exist, but none could be converted to room Lp
                return {
                    'status': 'uncorrected',
                    'message': f'No NC: {excluded_note}',
                    'nc_rating': None,
                    'sources_excluded': excluded,
                    'warnings': source_notes,
                    'color': '#f39c12'  # Orange
                }
            return {
                'status': 'no_hvac',
                'message': 'No HVAC systems serving this space',
                'nc_rating': None,
                'sources_excluded': 0,
                'warnings': source_notes,
                'color': '#95a5a6'  # Gray
            }
        
        nc_rating = noise_results.get('nc_rating')
        paths_count = noise_results.get('paths_analyzed', 0)
        
        if nc_rating is None:
            return {
                'status': 'calculation_error',
                'message': f'Error calculating noise from {paths_count} HVAC paths',
                'nc_rating': None,
                'sources_excluded': excluded,
                'warnings': source_notes,
                'color': '#e74c3c'  # Red
            }
        
        # Determine status based on typical space requirements
        if nc_rating <= 25:
            status = 'excellent'
            color = '#27ae60'  # Green
            message = f'NC {nc_rating} - Excellent for quiet spaces'
        elif nc_rating <= 35:
            status = 'good'  
            color = '#2ecc71'  # Light green
            message = f'NC {nc_rating} - Good for most spaces'
        elif nc_rating <= 45:
            status = 'acceptable'
            color = '#f39c12'  # Orange
            message = f'NC {nc_rating} - Acceptable for general use'
        else:
            status = 'loud'
            color = '#e74c3c'  # Red
            message = f'NC {nc_rating} - May be too loud for quiet activities'

        if excluded:
            message += f' ({excluded_note}; actual NC may be higher)'
        
        return {
            'status': status,
            'message': message,
            'nc_rating': nc_rating,
            'paths_analyzed': paths_count,
            'sources_excluded': excluded,
            'warnings': source_notes,
            'color': color
        }

    def to_dict(self):
        """Convert space to dictionary"""
        # Get materials using new system, fallback to legacy fields
        ceiling_materials = self.get_ceiling_materials() or ([self.ceiling_material] if self.ceiling_material else [])
        wall_materials = self.get_wall_materials() or ([self.wall_material] if self.wall_material else [])
        floor_materials = self.get_floor_materials() or ([self.floor_material] if self.floor_material else [])
        
        # Get mechanical noise status
        noise_status = self.get_mechanical_noise_status()
        
        return {
            'id': self.id,
            'project_id': self.project_id,
            'drawing_id': self.drawing_id,
            'drawing_name': self.get_drawing_name(),
            'name': self.name,
            'description': self.description,
            'room_type': self.room_type,
            'floor_area': self.floor_area,
            'ceiling_area': self.get_ceiling_area(),  # Use getter to default to floor_area
            'ceiling_height': self.ceiling_height,
            'volume': self.volume,
            'wall_area': self.wall_area,
            'target_rt60': self.target_rt60,
            'calculated_rt60': self.calculated_rt60,
            # Legacy single material fields for backward compatibility
            'ceiling_material': self.ceiling_material,
            'wall_material': self.wall_material,
            'floor_material': self.floor_material,
            # New multiple materials fields
            'ceiling_materials': ceiling_materials,
            'wall_materials': wall_materials,
            'floor_materials': floor_materials,
            'calculated_nc': self.calculated_nc,
            # Ceiling assembly for radiated noise
            'ceiling_assembly_type': self.ceiling_assembly_type,
            'ceiling_attn_125': self.ceiling_attn_125,
            'ceiling_attn_250': self.ceiling_attn_250,
            'ceiling_attn_500': self.ceiling_attn_500,
            'ceiling_attn_1000': self.ceiling_attn_1000,
            'ceiling_attn_2000': self.ceiling_attn_2000,
            'ceiling_attn_4000': self.ceiling_attn_4000,
            'roof_assembly_stc': self.roof_assembly_stc,
            'ceiling_attenuation': self.get_ceiling_attenuation(),
            # Mechanical background noise
            'mechanical_noise_status': noise_status,
            'mechanical_nc_rating': noise_status.get('nc_rating'),
            'hvac_paths_count': len(self.get_hvac_paths()),
            # Other properties
            'total_surface_area': self.calculate_total_surface_area(),
            'perimeter': self.calculate_perimeter(),
            'latest_rt60_result': self.get_latest_rt60_result().to_dict() if self.get_latest_rt60_result() else None
        }


class RoomBoundary(Base):
    """Room boundary model for storing rectangle boundaries on drawings"""
    __tablename__ = 'room_boundaries'
    
    id = Column(Integer, primary_key=True)
    space_id = Column(Integer, ForeignKey('spaces.id'), nullable=False)
    drawing_id = Column(Integer, ForeignKey('drawings.id'), nullable=False)
    page_number = Column(Integer, default=1)  # PDF page number where boundary exists
    
    # Rectangle coordinates in drawing pixels (legacy, base-zoom)
    x_position = Column(Float, nullable=False)  # Top-left X
    y_position = Column(Float, nullable=False)  # Top-left Y
    width = Column(Float, nullable=False)       # Width in pixels
    height = Column(Float, nullable=False)      # Height in pixels
    
    # PDF-native coordinates (zoom-independent, 1pt = 1/72 inch)
    pdf_x = Column(Float)
    pdf_y = Column(Float)
    pdf_width = Column(Float)
    pdf_height = Column(Float)
    pdf_polygon_pts = Column(Text)  # JSON [{x,y},...] in PDF points
    pdf_page_width = Column(Float)
    pdf_page_height = Column(Float)
    floor_label = Column(String(100))
    
    # Link to noise source (for boundary-type sources)
    noise_source_id = Column(Integer, ForeignKey('noise_sources.id'), nullable=True)
    
    # Calculated real-world dimensions
    calculated_area = Column(Float)  # Square feet based on scale
    # Optional polygon support (JSON-serialized points)
    polygon_points = Column(Text)
    
    # Relationships
    space = relationship("Space", back_populates="room_boundaries")
    drawing = relationship("Drawing", back_populates="room_boundaries")
    
    def __repr__(self):
        return f"<RoomBoundary(id={self.id}, space_id={self.space_id}, drawing_id={self.drawing_id})>"
    
    def to_dict(self):
        """Convert room boundary to dictionary for JSON serialization"""
        return {
            'id': self.id,
            'space_id': self.space_id,
            'drawing_id': self.drawing_id,
            'page_number': self.page_number,
            'x_position': self.x_position,
            'y_position': self.y_position,
            'width': self.width,
            'height': self.height,
            'calculated_area': self.calculated_area,
            'polygon_points': self.polygon_points,
        }