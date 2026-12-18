#!/usr/bin/env python3
"""
Test script to verify project structure and imports
Run this to test the foundation without requiring PyQt5 installation
"""

import os
import sys

# Add src to path
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'src'))

def test_database_models():
    """Test database model imports and structure"""
    print("Testing database models...")
    
    try:
        from models.database import Base, initialize_database
        from models.project import Project
        from models.drawing import Drawing
        from models.space import Space, RoomBoundary
        from models.hvac import HVACComponent, HVACPath, HVACSegment, SegmentFitting
        print("✅ Database models imported successfully")
        
        # Test model attributes
        project = Project(name="Test Project", description="Test")
        print(f"✅ Project model: {project}")
        
        return True
    except Exception as e:
        print(f"❌ Database models failed: {e}")
        return False

def test_data_libraries():
    """Test standard data libraries"""
    print("\nTesting data libraries...")
    
    try:
        from data import STANDARD_COMPONENTS, STANDARD_MATERIALS, ROOM_TYPE_DEFAULTS
        
        print(f"✅ Standard components: {len(STANDARD_COMPONENTS)} items")
        print(f"✅ Standard materials: {len(STANDARD_MATERIALS)} items")
        print(f"✅ Room type defaults: {len(ROOM_TYPE_DEFAULTS)} types")
        
        # Test a few items
        ahu = STANDARD_COMPONENTS['ahu']
        print(f"   Example component: {ahu['name']} - {ahu['noise_level']} dB(A)")
        
        # Material keys depend on whether materials/acoustic_materials.db is present,
        # so don't rely on a specific key.
        assert len(STANDARD_MATERIALS) > 0, "No materials loaded"
        material_key, material = next(iter(STANDARD_MATERIALS.items()))
        print(f"   Example material: {material['name']} - {material['absorption_coeff']} absorption")
        
        return True
    except Exception as e:
        print(f"❌ Data libraries failed: {e}")
        return False

def test_calculations():
    """Test calculation engines"""
    print("\nTesting calculation engines...")
    
    try:
        from calculations import RT60Calculator, calculate_simple_rt60
        
        # Test RT60 calculator
        calculator = RT60Calculator()
        
        # Test simple calculation
        space_data = {
            'volume': 3000,  # cubic feet
            'floor_area': 300,  # square feet
            'wall_area': 800,   # square feet
            'ceiling_material': 'act_standard',
            'wall_material': 'drywall_painted', 
            'floor_material': 'carpet_medium'
        }
        
        results = calculator.calculate_space_rt60(space_data)
        
        if results and 'rt60' in results:
            print(f"✅ RT60 Calculator working: {results['rt60']:.2f} seconds")
            print(f"   Total absorption: {results.get('total_absorption', 0):.1f} sabins")
            return True
        else:
            print(f"❌ RT60 Calculator failed: {results}")
            return False
            
    except Exception as e:
        print(f"❌ Calculation engines failed: {e}")
        return False

def test_file_structure():
    """Test that all expected files exist"""
    print("\nTesting file structure...")
    
    expected_files = [
        'src/main.py',
        'src/models/__init__.py',
        'src/models/database.py',
        'src/models/project.py',
        'src/models/drawing.py',
        'src/models/space.py',
        'src/models/hvac.py',
        'src/models/drawing_elements.py',
        'src/ui/__init__.py',
        'src/ui/splash_screen.py',
        'src/ui/project_dashboard.py',
        'src/ui/drawing_interface.py',
        'src/ui/dialogs/__init__.py',
        'src/ui/dialogs/project_dialog.py',
        'src/ui/dialogs/scale_dialog.py',
        'src/ui/dialogs/room_properties.py',
        'src/data/__init__.py',
        'src/data/components.py',
        'src/data/materials.py',
        'src/drawing/__init__.py',
        'src/drawing/pdf_viewer.py',
        'src/drawing/scale_manager.py',
        'src/drawing/drawing_tools.py',
        'src/drawing/drawing_overlay.py',
        'src/calculations/__init__.py',
        'src/calculations/rt60_calculator.py',
        'requirements.txt',
        'setup.py'
    ]
    
    missing_files = []
    for file_path in expected_files:
        if not os.path.exists(file_path):
            missing_files.append(file_path)
    
    if missing_files:
        print(f"❌ Missing files: {missing_files}")
        return False
    else:
        print(f"✅ All {len(expected_files)} expected files exist")
        return True

def main():
    """Run all tests"""
    print("🔍 Testing Acoustic Analysis Tool Project Structure\n")
    
    tests = [
        test_file_structure,
        test_database_models,
        test_data_libraries,
        test_calculations
    ]
    
    results = []
    for test in tests:
        results.append(test())
    
    print(f"\n📊 Test Results: {sum(results)}/{len(results)} passed")
    
    if all(results):
        print("🎉 All tests passed! Project structure is ready.")
        print("\n📝 Next steps:")
        print("1. Install dependencies: pip install -r requirements.txt")
        print("2. Run application: cd src && python main.py")
        print("3. Continue with Phase 2 implementation")
    else:
        print("⚠️  Some tests failed. Check the errors above.")
    
    return all(results)

if __name__ == '__main__':
    success = main()
    sys.exit(0 if success else 1)