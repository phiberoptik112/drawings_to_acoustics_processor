"""
Radiated noise models - tracks equipment radiated noise and duct breakout noise paths
"""

import json
from sqlalchemy import Column, Integer, String, DateTime, Text, ForeignKey, Float, Boolean
from sqlalchemy.orm import relationship
from datetime import datetime
from .database import Base


class RadiatedNoisePath(Base):
    """Links equipment radiated noise to receiver spaces.

    Tracks noise transmitted from HVAC equipment (VAVs, AHUs, etc.) through
    ceiling assemblies, roof structures, or directly to receiver spaces.

    The placement context determines the transmission path:
    - 'above_ceiling': Equipment above suspended ceiling, uses AHRI 885 ceiling attenuation
    - 'in_plenum': Equipment in plenum space, adds distance loss before ceiling attenuation
    - 'exposed_in_space': Equipment exposed in space, direct Shultz calculation
    - 'rooftop': Rooftop unit, uses roof assembly STC-to-TL conversion
    """
    __tablename__ = 'radiated_noise_paths'

    id = Column(Integer, primary_key=True)

    # Source equipment
    hvac_component_id = Column(Integer, ForeignKey('hvac_components.id'), nullable=False)

    # Receiver space
    receiver_space_id = Column(Integer, ForeignKey('spaces.id'), nullable=False)

    # Transmission path (resolved from component + space at calculation time)
    resolved_placement = Column(String(50))  # Final placement after auto-inference

    # Geometry
    distance_ft = Column(Float)  # Distance to receiver point

    # Cached calculation results (JSON for octave band spectra)
    # 8 bands: 63, 125, 250, 500, 1000, 2000, 4000, 8000 Hz
    source_lw_spectrum_json = Column(Text)      # Radiated Lw from component
    transmitted_lw_spectrum_json = Column(Text)  # After ceiling/roof TL
    receiver_lp_spectrum_json = Column(Text)    # At receiver (after Shultz)

    # Summary results
    nc_contribution = Column(Float)  # NC rating contribution
    dba_contribution = Column(Float)  # dB(A) contribution

    # Calculation metadata
    calculated_date = Column(DateTime)
    calculation_notes = Column(Text)  # Any warnings or notes

    # Relationships
    hvac_component = relationship("HVACComponent")
    receiver_space = relationship("Space", back_populates="radiated_noise_paths")

    def __repr__(self):
        return (
            f"<RadiatedNoisePath(id={self.id}, component_id={self.hvac_component_id}, "
            f"space_id={self.receiver_space_id}, nc={self.nc_contribution})>"
        )

    def get_source_lw_spectrum(self):
        """Get source Lw spectrum as a list of 8 floats."""
        if self.source_lw_spectrum_json:
            try:
                return json.loads(self.source_lw_spectrum_json)
            except (json.JSONDecodeError, TypeError):
                pass
        return [0.0] * 8

    def set_source_lw_spectrum(self, spectrum):
        """Set source Lw spectrum from a list of 8 floats."""
        if spectrum:
            self.source_lw_spectrum_json = json.dumps(spectrum)
        else:
            self.source_lw_spectrum_json = None

    def get_transmitted_lw_spectrum(self):
        """Get transmitted Lw spectrum (after TL) as a list of 8 floats."""
        if self.transmitted_lw_spectrum_json:
            try:
                return json.loads(self.transmitted_lw_spectrum_json)
            except (json.JSONDecodeError, TypeError):
                pass
        return [0.0] * 8

    def set_transmitted_lw_spectrum(self, spectrum):
        """Set transmitted Lw spectrum from a list of 8 floats."""
        if spectrum:
            self.transmitted_lw_spectrum_json = json.dumps(spectrum)
        else:
            self.transmitted_lw_spectrum_json = None

    def get_receiver_lp_spectrum(self):
        """Get receiver Lp spectrum as a list of 8 floats."""
        if self.receiver_lp_spectrum_json:
            try:
                return json.loads(self.receiver_lp_spectrum_json)
            except (json.JSONDecodeError, TypeError):
                pass
        return [0.0] * 8

    def set_receiver_lp_spectrum(self, spectrum):
        """Set receiver Lp spectrum from a list of 8 floats."""
        if spectrum:
            self.receiver_lp_spectrum_json = json.dumps(spectrum)
        else:
            self.receiver_lp_spectrum_json = None

    def to_dict(self):
        """Convert to dictionary for JSON serialization."""
        return {
            'id': self.id,
            'hvac_component_id': self.hvac_component_id,
            'receiver_space_id': self.receiver_space_id,
            'resolved_placement': self.resolved_placement,
            'distance_ft': self.distance_ft,
            'source_lw_spectrum': self.get_source_lw_spectrum(),
            'transmitted_lw_spectrum': self.get_transmitted_lw_spectrum(),
            'receiver_lp_spectrum': self.get_receiver_lp_spectrum(),
            'nc_contribution': self.nc_contribution,
            'dba_contribution': self.dba_contribution,
            'calculated_date': self.calculated_date.isoformat() if self.calculated_date else None,
            'calculation_notes': self.calculation_notes,
        }


class BreakoutNoisePath(Base):
    """Links duct segments to affected receiver spaces for breakout noise.

    Tracks noise transmitted through duct walls to spaces adjacent to or below
    the ductwork. This model supports hybrid detection: auto-detect from
    adjacency engine + user confirmation/adjustment.

    Note: This model is for Phase 2 implementation (duct breakout noise).
    """
    __tablename__ = 'breakout_noise_paths'

    id = Column(Integer, primary_key=True)

    # Source duct segment
    hvac_segment_id = Column(Integer, ForeignKey('hvac_segments.id'), nullable=False)

    # Receiver space
    receiver_space_id = Column(Integer, ForeignKey('spaces.id'), nullable=False)

    # Detection/confirmation state
    auto_detected = Column(Boolean, default=True)  # True if auto-detected by adjacency engine
    user_confirmed = Column(Boolean, default=False)  # True if user has confirmed/approved

    # Geometry
    exposed_duct_length_ft = Column(Float)  # Length of duct exposed to this space
    min_distance_ft = Column(Float)  # Closest approach distance to receiver

    # Cached calculation results (JSON for octave band spectra)
    internal_lw_spectrum_json = Column(Text)  # Sound power inside duct
    breakout_lw_spectrum_json = Column(Text)  # Sound power radiated through duct wall
    receiver_lp_spectrum_json = Column(Text)  # At receiver (after attenuation + Shultz)

    # Summary results
    nc_contribution = Column(Float)
    dba_contribution = Column(Float)

    # Calculation metadata
    calculated_date = Column(DateTime)
    calculation_notes = Column(Text)

    # Relationships
    hvac_segment = relationship("HVACSegment")
    receiver_space = relationship("Space", back_populates="breakout_noise_paths")

    def __repr__(self):
        return (
            f"<BreakoutNoisePath(id={self.id}, segment_id={self.hvac_segment_id}, "
            f"space_id={self.receiver_space_id}, confirmed={self.user_confirmed})>"
        )

    def get_internal_lw_spectrum(self):
        """Get internal Lw spectrum as a list of 8 floats."""
        if self.internal_lw_spectrum_json:
            try:
                return json.loads(self.internal_lw_spectrum_json)
            except (json.JSONDecodeError, TypeError):
                pass
        return [0.0] * 8

    def set_internal_lw_spectrum(self, spectrum):
        """Set internal Lw spectrum from a list of 8 floats."""
        if spectrum:
            self.internal_lw_spectrum_json = json.dumps(spectrum)
        else:
            self.internal_lw_spectrum_json = None

    def get_breakout_lw_spectrum(self):
        """Get breakout Lw spectrum as a list of 8 floats."""
        if self.breakout_lw_spectrum_json:
            try:
                return json.loads(self.breakout_lw_spectrum_json)
            except (json.JSONDecodeError, TypeError):
                pass
        return [0.0] * 8

    def set_breakout_lw_spectrum(self, spectrum):
        """Set breakout Lw spectrum from a list of 8 floats."""
        if spectrum:
            self.breakout_lw_spectrum_json = json.dumps(spectrum)
        else:
            self.breakout_lw_spectrum_json = None

    def get_receiver_lp_spectrum(self):
        """Get receiver Lp spectrum as a list of 8 floats."""
        if self.receiver_lp_spectrum_json:
            try:
                return json.loads(self.receiver_lp_spectrum_json)
            except (json.JSONDecodeError, TypeError):
                pass
        return [0.0] * 8

    def set_receiver_lp_spectrum(self, spectrum):
        """Set receiver Lp spectrum from a list of 8 floats."""
        if spectrum:
            self.receiver_lp_spectrum_json = json.dumps(spectrum)
        else:
            self.receiver_lp_spectrum_json = None

    def to_dict(self):
        """Convert to dictionary for JSON serialization."""
        return {
            'id': self.id,
            'hvac_segment_id': self.hvac_segment_id,
            'receiver_space_id': self.receiver_space_id,
            'auto_detected': self.auto_detected,
            'user_confirmed': self.user_confirmed,
            'exposed_duct_length_ft': self.exposed_duct_length_ft,
            'min_distance_ft': self.min_distance_ft,
            'internal_lw_spectrum': self.get_internal_lw_spectrum(),
            'breakout_lw_spectrum': self.get_breakout_lw_spectrum(),
            'receiver_lp_spectrum': self.get_receiver_lp_spectrum(),
            'nc_contribution': self.nc_contribution,
            'dba_contribution': self.dba_contribution,
            'calculated_date': self.calculated_date.isoformat() if self.calculated_date else None,
            'calculation_notes': self.calculation_notes,
        }
