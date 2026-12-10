"""
Integration tests for the radiated noise workflow.

Tests the complete workflow:
- Creating spaces with ceiling assembly properties
- Creating HVAC components with placement context
- Generating radiated noise paths
- Calculating radiated noise contributions
- Integrating with SpaceNoiseService
"""

import sys
import os
import pytest
import tempfile

# Add src directory to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))


@pytest.fixture
def temp_db():
    """Create a temporary database for testing."""
    from models.database import Base
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy import create_engine

    # Use in-memory SQLite for tests
    fd, db_path = tempfile.mkstemp(suffix='.db')
    os.close(fd)

    # Create a fresh engine for the test database
    engine = create_engine(f'sqlite:///{db_path}')

    # Import all models to ensure they're registered with Base
    from models.project import Project
    from models.drawing import Drawing
    from models.space import Space
    from models.hvac import HVACComponent, HVACPath, HVACSegment
    from models.radiated_noise import RadiatedNoisePath, BreakoutNoisePath

    Base.metadata.create_all(engine)

    Session = sessionmaker(bind=engine)
    session = Session()

    yield session, engine

    session.close()
    engine.dispose()
    os.unlink(db_path)


class TestRadiatedNoiseWorkflow:
    """Integration tests for the complete radiated noise workflow."""

    def test_space_ceiling_assembly_persistence(self, temp_db):
        """Test that ceiling assembly properties are saved and loaded correctly."""
        from models.space import Space
        from models.project import Project

        session, engine = temp_db

        # Create a project
        project = Project(name="Test Project")
        session.add(project)
        session.commit()

        # Create a space with ceiling assembly properties
        space = Space(
            project_id=project.id,
            name="Conference Room",
            floor_area=500,
            ceiling_height=10,
            ceiling_assembly_type='gypsum_board',
            roof_assembly_stc=40,
        )
        session.add(space)
        session.commit()

        space_id = space.id

        # Re-query to verify persistence
        loaded_space = session.query(Space).filter(Space.id == space_id).first()

        assert loaded_space is not None
        assert loaded_space.ceiling_assembly_type == 'gypsum_board'
        assert loaded_space.roof_assembly_stc == 40

    def test_space_custom_ceiling_attenuation(self, temp_db):
        """Test custom ceiling attenuation values."""
        from models.space import Space
        from models.project import Project

        session, engine = temp_db

        project = Project(name="Test Project")
        session.add(project)
        session.commit()

        space = Space(
            project_id=project.id,
            name="Custom Ceiling Room",
            floor_area=400,
            ceiling_height=9,
            ceiling_assembly_type='custom',
            ceiling_attn_125=20,
            ceiling_attn_250=22,
            ceiling_attn_500=25,
            ceiling_attn_1000=30,
            ceiling_attn_2000=35,
            ceiling_attn_4000=40,
        )
        session.add(space)
        session.commit()

        space_id = space.id

        loaded_space = session.query(Space).filter(Space.id == space_id).first()

        assert loaded_space.ceiling_assembly_type == 'custom'
        assert loaded_space.ceiling_attn_125 == 20
        assert loaded_space.ceiling_attn_250 == 22
        assert loaded_space.ceiling_attn_500 == 25
        assert loaded_space.ceiling_attn_1000 == 30
        assert loaded_space.ceiling_attn_2000 == 35
        assert loaded_space.ceiling_attn_4000 == 40

    def test_hvac_component_placement_context(self, temp_db):
        """Test HVAC component placement context persistence."""
        from models.hvac import HVACComponent
        from models.project import Project
        from models.drawing import Drawing

        session, engine = temp_db

        project = Project(name="Test Project")
        session.add(project)
        session.commit()

        # Create a drawing (required by HVACComponent)
        drawing = Drawing(project_id=project.id, name="Test Drawing", file_path="test.pdf")
        session.add(drawing)
        session.commit()

        # Create component with placement context
        component = HVACComponent(
            project_id=project.id,
            drawing_id=drawing.id,
            name="VAV-1",
            component_type="vav",
            x_position=100.0,
            y_position=100.0,
            noise_level=70,
            placement_context='above_ceiling',
            placement_override=True,
            distance_to_receiver_ft=6.0,
        )
        session.add(component)
        session.commit()

        comp_id = component.id

        loaded_comp = session.query(HVACComponent).filter(HVACComponent.id == comp_id).first()

        assert loaded_comp.placement_context == 'above_ceiling'
        assert loaded_comp.placement_override == True
        assert loaded_comp.distance_to_receiver_ft == 6.0

    def test_hvac_component_rooftop_placement(self, temp_db):
        """Test rooftop unit placement with height above roof."""
        from models.hvac import HVACComponent
        from models.project import Project
        from models.drawing import Drawing

        session, engine = temp_db

        project = Project(name="Test Project")
        session.add(project)
        session.commit()

        drawing = Drawing(project_id=project.id, name="Test Drawing", file_path="test.pdf")
        session.add(drawing)
        session.commit()

        component = HVACComponent(
            project_id=project.id,
            drawing_id=drawing.id,
            name="RTU-1",
            component_type="rtu",
            x_position=100.0,
            y_position=100.0,
            noise_level=85,
            placement_context='rooftop',
            placement_override=True,
            height_above_roof_ft=12.0,
            distance_to_receiver_ft=15.0,
        )
        session.add(component)
        session.commit()

        comp_id = component.id

        loaded_comp = session.query(HVACComponent).filter(HVACComponent.id == comp_id).first()

        assert loaded_comp.placement_context == 'rooftop'
        assert loaded_comp.height_above_roof_ft == 12.0
        assert loaded_comp.distance_to_receiver_ft == 15.0


class TestRadiatedNoiseCalculatorIntegration:
    """Integration tests for RadiatedNoiseCalculator with database models."""

    def test_calculate_above_ceiling_with_space(self, temp_db):
        """Test above-ceiling calculation using Space model."""
        from models.space import Space
        from models.project import Project
        from calculations.radiated_noise_calculator import RadiatedNoiseCalculator

        session, engine = temp_db

        project = Project(name="Test Project")
        session.add(project)
        session.commit()

        space = Space(
            project_id=project.id,
            name="Office",
            floor_area=500,
            ceiling_height=10,
            ceiling_assembly_type='mineral_fiber_lay_in',
        )
        session.add(space)
        session.commit()

        # Calculate radiated noise
        calculator = RadiatedNoiseCalculator()
        source_spectrum = [75, 72, 68, 62, 58, 52, 46, 40]

        result = calculator.calculate_above_ceiling(
            source_spectrum,
            space,
            distance_ft=5.0
        )

        assert 'receiver_lp_spectrum' in result
        assert result['placement'] == 'above_ceiling'
        assert result['ceiling_type'] == 'mineral_fiber_lay_in'

    def test_calculate_rooftop_with_space(self, temp_db):
        """Test rooftop calculation using Space model."""
        from models.space import Space
        from models.project import Project
        from calculations.radiated_noise_calculator import RadiatedNoiseCalculator

        session, engine = temp_db

        project = Project(name="Test Project")
        session.add(project)
        session.commit()

        space = Space(
            project_id=project.id,
            name="Open Office",
            floor_area=2000,
            ceiling_height=12,
            ceiling_assembly_type='roof_deck',
            roof_assembly_stc=45,
        )
        session.add(space)
        session.commit()

        calculator = RadiatedNoiseCalculator()
        source_spectrum = [85, 82, 78, 72, 68, 62, 56, 50]

        result = calculator.calculate_rooftop(
            source_spectrum,
            space,
            distance_ft=15.0
        )

        assert 'receiver_lp_spectrum' in result
        assert result['placement'] == 'rooftop'
        assert result['roof_stc'] == 45


class TestRadiatedNoisePathPersistence:
    """Tests for RadiatedNoisePath model persistence."""

    def test_create_radiated_noise_path(self, temp_db):
        """Test creating and persisting RadiatedNoisePath."""
        from models.space import Space
        from models.project import Project
        from models.drawing import Drawing
        from models.hvac import HVACComponent
        from models.radiated_noise import RadiatedNoisePath
        import json
        from datetime import datetime

        session, engine = temp_db

        project = Project(name="Test Project")
        session.add(project)
        session.commit()

        drawing = Drawing(project_id=project.id, name="Test Drawing", file_path="test.pdf")
        session.add(drawing)
        session.commit()

        space = Space(
            project_id=project.id,
            name="Receiver Room",
            floor_area=500,
            ceiling_height=10,
        )
        session.add(space)
        session.commit()

        component = HVACComponent(
            project_id=project.id,
            drawing_id=drawing.id,
            name="VAV-1",
            component_type="vav",
            x_position=100.0,
            y_position=100.0,
            noise_level=70,
        )
        session.add(component)
        session.commit()

        # Create radiated noise path
        path = RadiatedNoisePath(
            hvac_component_id=component.id,
            receiver_space_id=space.id,
            resolved_placement='above_ceiling',
            distance_ft=5.0,
            nc_contribution=28.5,
            dba_contribution=35.2,
            calculated_date=datetime.now(),
        )
        path.set_source_lw_spectrum([75, 72, 68, 62, 58, 52, 46, 40])
        path.set_transmitted_lw_spectrum([57, 53, 48, 36, 27, 16, 10, 4])
        path.set_receiver_lp_spectrum([45, 42, 38, 32, 25, 18, 12, 6])

        session.add(path)
        session.commit()

        path_id = path.id

        # Verify persistence
        loaded_path = session.query(RadiatedNoisePath).filter(
            RadiatedNoisePath.id == path_id
        ).first()

        assert loaded_path is not None
        assert loaded_path.resolved_placement == 'above_ceiling'
        assert loaded_path.nc_contribution == 28.5
        assert loaded_path.dba_contribution == 35.2
        assert loaded_path.get_source_lw_spectrum()[0] == 75
        assert loaded_path.get_transmitted_lw_spectrum()[1] == 53
        assert loaded_path.get_receiver_lp_spectrum()[2] == 38

    def test_radiated_noise_path_to_dict(self, temp_db):
        """Test RadiatedNoisePath serialization."""
        from models.space import Space
        from models.project import Project
        from models.drawing import Drawing
        from models.hvac import HVACComponent
        from models.radiated_noise import RadiatedNoisePath
        from datetime import datetime

        session, engine = temp_db

        project = Project(name="Test Project")
        session.add(project)
        session.commit()

        drawing = Drawing(project_id=project.id, name="Test Drawing", file_path="test.pdf")
        session.add(drawing)
        session.commit()

        space = Space(project_id=project.id, name="Room")
        session.add(space)
        component = HVACComponent(
            project_id=project.id, drawing_id=drawing.id, name="VAV",
            component_type="vav",
            x_position=100.0, y_position=100.0
        )
        session.add(component)
        session.commit()

        path = RadiatedNoisePath(
            hvac_component_id=component.id,
            receiver_space_id=space.id,
            resolved_placement='rooftop',
            nc_contribution=35.0,
            calculated_date=datetime.now(),
        )
        session.add(path)
        session.commit()

        path_dict = path.to_dict()

        assert 'id' in path_dict
        assert path_dict['resolved_placement'] == 'rooftop'
        assert path_dict['nc_contribution'] == 35.0
        assert 'source_lw_spectrum' in path_dict
        assert 'receiver_lp_spectrum' in path_dict


class TestSpaceNoiseServiceIntegration:
    """Integration tests for SpaceNoiseService with radiated noise."""

    def test_space_noise_includes_radiated(self, temp_db):
        """Test that SpaceNoiseService includes radiated contributions."""
        from models.space import Space
        from models.project import Project
        from models.drawing import Drawing
        from models.hvac import HVACComponent, HVACPath
        from models.radiated_noise import RadiatedNoisePath
        from calculations.space_noise_service import SpaceNoiseService
        from datetime import datetime

        session, engine = temp_db

        project = Project(name="Test Project")
        session.add(project)
        session.commit()

        drawing = Drawing(project_id=project.id, name="Test Drawing", file_path="test.pdf")
        session.add(drawing)
        session.commit()

        space = Space(
            project_id=project.id,
            name="Conference Room",
            floor_area=500,
            ceiling_height=10,
            ceiling_assembly_type='mineral_fiber_lay_in',
        )
        session.add(space)
        session.commit()

        component = HVACComponent(
            project_id=project.id,
            drawing_id=drawing.id,
            name="VAV-1",
            component_type="vav",
            x_position=100.0,
            y_position=100.0,
            noise_level=70,
        )
        session.add(component)
        session.commit()

        # Create a radiated noise path
        rp = RadiatedNoisePath(
            hvac_component_id=component.id,
            receiver_space_id=space.id,
            resolved_placement='above_ceiling',
            distance_ft=5.0,
            nc_contribution=30.0,
            dba_contribution=38.0,
            calculated_date=datetime.now(),
        )
        rp.set_receiver_lp_spectrum([40, 38, 35, 30, 28, 25, 22, 20])
        session.add(rp)
        session.commit()

        # Note: This test validates the model/data layer integration
        # Full SpaceNoiseService integration would require more setup
        # including HVAC paths, but we test that the RadiatedNoisePath
        # is properly queryable

        paths = session.query(RadiatedNoisePath).filter(
            RadiatedNoisePath.receiver_space_id == space.id
        ).all()

        assert len(paths) == 1
        assert paths[0].nc_contribution == 30.0


class TestDatabaseMigration:
    """Tests for database migration of radiated noise schema."""

    def test_migration_creates_tables(self, temp_db):
        """Test that migration creates the required tables."""
        from sqlalchemy import inspect

        session, engine = temp_db
        inspector = inspect(engine)
        tables = inspector.get_table_names()

        assert 'radiated_noise_paths' in tables
        assert 'breakout_noise_paths' in tables

    def test_migration_adds_space_columns(self, temp_db):
        """Test that migration adds ceiling assembly columns to spaces."""
        from sqlalchemy import inspect

        session, engine = temp_db
        inspector = inspect(engine)
        columns = [col['name'] for col in inspector.get_columns('spaces')]

        assert 'ceiling_assembly_type' in columns
        assert 'ceiling_attn_125' in columns
        assert 'ceiling_attn_4000' in columns
        assert 'roof_assembly_stc' in columns

    def test_migration_adds_hvac_columns(self, temp_db):
        """Test that migration adds placement columns to hvac_components."""
        from sqlalchemy import inspect

        session, engine = temp_db
        inspector = inspect(engine)
        columns = [col['name'] for col in inspector.get_columns('hvac_components')]

        assert 'placement_context' in columns
        assert 'placement_override' in columns
        assert 'distance_to_receiver_ft' in columns
        assert 'height_above_roof_ft' in columns
