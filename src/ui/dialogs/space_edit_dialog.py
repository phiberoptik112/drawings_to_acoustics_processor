"""
Space Edit Dialog - Edit properties of existing spaces
"""

import json
import math

from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
                             QGridLayout, QLabel, QLineEdit, QTextEdit, QComboBox,
                             QPushButton, QGroupBox, QDoubleSpinBox,
                             QMessageBox, QTabWidget, QWidget, QListWidget,
                             QListWidgetItem, QScrollArea, QSizePolicy, QSplitter,
                             QTableWidget, QTableWidgetItem, QHeaderView)
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtGui import QColor

from models import get_session
from models.database import get_hvac_session
from models.space import Space, SpaceNoiseSource, SurfaceType, RoomBoundary
from models.drawing import Drawing
from models.hvac import HVACPath
from models.partition import PartitionType, SpacePartition
from data.materials import STANDARD_MATERIALS, ROOM_TYPE_DEFAULTS, get_materials_by_category
from data.partition_stc_standards import (
    SPACE_TYPES, BUILDING_LOCATIONS, ASSEMBLY_LOCATIONS,
    get_minimum_stc, validate_stc_compliance
)
from calculations.rt60_calculator import RT60Calculator
from calculations.receiver_correction import format_nc
from ui.rt60_plot_widget import RT60PlotContainer
from ui.dialogs.material_search_dialog import MaterialSearchDialog
from ui.dialogs.space_noise_source_dialog import SpaceNoiseSourceDialog
from data.materials_database import get_all_materials
from help import HelpMixin
from utils.settings_manager import get_settings_manager


class MaterialSearchWidget(QWidget):
    """Widget for searching and selecting materials"""
    
    material_selected = Signal(str)  # Emits material key when selected
    
    def __init__(self, category, parent=None):
        super().__init__(parent)
        self.category = category
        self.filtered_materials = {}
        self.all_materials = get_all_materials()
        self.init_ui()
        self.resize(500, 400)
        
    def init_ui(self):
        """Initialize the search interface"""
        layout = QVBoxLayout()
        
        # Search bar
        search_layout = QHBoxLayout()
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search materials...")
        self.search_edit.textChanged.connect(self.filter_materials)
        search_layout.addWidget(self.search_edit)
        
        # Add button
        self.add_btn = QPushButton("Add")
        self.add_btn.setEnabled(False)
        self.add_btn.clicked.connect(self.add_selected_material)
        search_layout.addWidget(self.add_btn)
        
        layout.addLayout(search_layout)
        
        # Materials list with expandable height
        self.materials_list = QListWidget()
        self.materials_list.setMinimumHeight(150)
        self.materials_list.setMaximumHeight(300)  # Increased from 150
        self.materials_list.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.materials_list.itemDoubleClicked.connect(self.add_selected_material)
        layout.addWidget(self.materials_list)
        
        # Status and expand controls
        expand_layout = QHBoxLayout()
        
        # Status label
        self.status_label = QLabel("Ready to search")
        self.status_label.setStyleSheet("color: #7f8c8d; font-size: 10px;")
        expand_layout.addWidget(self.status_label)
        
        expand_layout.addStretch()
        
        # Expand/Collapse button
        self.expand_btn = QPushButton("Expand List")
        self.expand_btn.setMaximumWidth(100)
        self.expand_btn.clicked.connect(self.toggle_expand)
        expand_layout.addWidget(self.expand_btn)
        layout.addLayout(expand_layout)
        
        self.setLayout(layout)
        self.populate_materials()
        
        # Track expansion state
        self.is_expanded = False
        
    def populate_materials(self):
        """Populate the materials list"""
        # Get all materials from the unified database (no surface filtering)
        sorted_materials = sorted(self.all_materials.items(), key=lambda x: x[1]['name'])
        
        for key, material in sorted_materials:
            coeff_display = material.get('nrc', material.get('absorption_coeff', 0))
            display_name = f"{material['name']} (α={coeff_display:.2f})"
            
            item = QListWidgetItem(display_name)
            item.setData(Qt.UserRole, key)
            item.setData(Qt.UserRole + 1, material)
            self.materials_list.addItem(item)
            
        self.filtered_materials = dict(sorted_materials)
        
        # Set initial status
        self.status_label.setText(f"Showing all {len(sorted_materials)} materials")
        
    def filter_materials(self, search_text):
        """Filter materials based on search text"""
        search_lower = search_text.lower()
        visible_count = 0
        
        for i in range(self.materials_list.count()):
            item = self.materials_list.item(i)
            material = item.data(Qt.UserRole + 1)
            
            # Check if material name or description contains search text
            name_match = search_lower in material['name'].lower()
            desc_match = search_lower in material.get('description', '').lower()
            
            is_visible = name_match or desc_match
            item.setHidden(not is_visible)
            
            if is_visible:
                visible_count += 1
        
        # Update status label
        if search_text:
            self.status_label.setText(f"Found {visible_count} materials matching '{search_text}'")
        else:
            total_count = self.materials_list.count()
            self.status_label.setText(f"Showing all {total_count} materials")
            
        # Enable/disable add button based on selection
        self.add_btn.setEnabled(self.materials_list.currentItem() is not None)
        
    def add_selected_material(self):
        """Add the currently selected material"""
        current_item = self.materials_list.currentItem()
        if current_item:
            material_key = current_item.data(Qt.UserRole)
            print(f"DEBUG: MaterialSearchWidget.add_selected_material({self.category}): '{material_key}'")
            self.material_selected.emit(material_key)
            self.search_edit.clear()
            self.materials_list.clearSelection()
        else:
            print(f"DEBUG: MaterialSearchWidget.add_selected_material({self.category}): No item selected")
            
    def toggle_expand(self):
        """Toggle between expanded and collapsed view of the materials list"""
        if self.is_expanded:
            # Collapse
            self.materials_list.setMaximumHeight(300)
            self.expand_btn.setText("Expand List")
            self.is_expanded = False
        else:
            # Expand
            self.materials_list.setMaximumHeight(600)  # Much larger for better visibility
            self.expand_btn.setText("Collapse List")
            self.is_expanded = True


class MaterialListWidget(QWidget):
    """Widget for displaying and managing selected materials with square footage"""
    
    material_removed = Signal(str)  # Emits material key when removed
    material_changed = Signal()     # Emits when material square footage changes
    
    def __init__(self, surface_type, parent=None):
        super().__init__(parent)
        self.surface_type = surface_type
        self.materials_data = []  # List of dicts with material_key and square_footage
        self.total_surface_area = 0  # Total available surface area
        self.all_materials = get_all_materials()
        self._cell_changed_connected = False
        self.init_ui()
        
    def init_ui(self):
        """Initialize the materials list interface"""
        layout = QVBoxLayout()
        
        # Header with surface area info
        header_layout = QHBoxLayout()
        header_label = QLabel(f"Selected {self.surface_type.title()} Materials:")
        header_label.setStyleSheet("font-weight: bold;")
        header_layout.addWidget(header_label)
        
        header_layout.addStretch()
        
        # Surface area info
        self.area_info_label = QLabel("Total: 0 sf")
        self.area_info_label.setStyleSheet("color: #7f8c8d; font-size: 10px;")
        header_layout.addWidget(self.area_info_label)
        
        # Remove button
        self.remove_btn = QPushButton("Remove Selected")
        self.remove_btn.setEnabled(False)
        self.remove_btn.clicked.connect(self.remove_selected_material)
        header_layout.addWidget(self.remove_btn)
        
        layout.addLayout(header_layout)
        
        # Materials table (instead of list)
        self.materials_table = QTableWidget()
        self.materials_table.setColumnCount(4)
        self.materials_table.setHorizontalHeaderLabels(["Material Name", "NRC", "Area (sf)", "% Coverage"])
        
        # Configure table
        self.materials_table.setMinimumHeight(80)
        self.materials_table.setMaximumHeight(200)
        self.materials_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.materials_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.materials_table.itemSelectionChanged.connect(self.update_remove_button)
        
        # Set column widths
        header = self.materials_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)  # Material Name
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)    # NRC
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)    # Area
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)    # Coverage
        
        self.materials_table.setColumnWidth(1, 60)   # NRC
        self.materials_table.setColumnWidth(2, 80)   # Area
        self.materials_table.setColumnWidth(3, 80)   # Coverage
        
        layout.addWidget(self.materials_table)
        
        # Usage summary
        self.usage_label = QLabel("No materials selected")
        self.usage_label.setStyleSheet("color: #7f8c8d; font-size: 10px; margin: 5px;")
        layout.addWidget(self.usage_label)
        
        self.setLayout(layout)
        
    def set_total_surface_area(self, area):
        """Set the total available surface area for this surface type"""
        self.total_surface_area = area
        self.area_info_label.setText(f"Total: {area:.0f} sf")
        self.update_display()
        
    def add_material(self, material_key, default_area=None):
        """Add a material to the list with default square footage"""
        print(f"DEBUG: MaterialListWidget.add_material({self.surface_type}): '{material_key}'")
        
        # Check if material already exists
        if any(m['material_key'] == material_key for m in self.materials_data):
            print(f"DEBUG:   Material already exists")
            return
            
        if material_key in self.all_materials:
            # Calculate default area (remaining area or 10% of total, whichever is smaller)
            used_area = sum(m['square_footage'] for m in self.materials_data)
            remaining_area = max(0, self.total_surface_area - used_area)
            
            if default_area is None:
                default_area = min(remaining_area, self.total_surface_area * 0.1) if self.total_surface_area > 0 else 100
                default_area = max(1, default_area)  # Minimum 1 sf
            
            material_data = {
                'material_key': material_key,
                'square_footage': default_area
            }
            
            self.materials_data.append(material_data)
            print(f"DEBUG:   Material added with {default_area:.0f} sf")
            self.update_display()
            self.material_changed.emit()
        else:
            print(f"DEBUG:   Material not found in unified materials database")
            
    def remove_selected_material(self):
        """Remove the selected material from the list"""
        current_row = self.materials_table.currentRow()
        if 0 <= current_row < len(self.materials_data):
            material_data = self.materials_data[current_row]
            material_key = material_data['material_key']
            
            self.materials_data.pop(current_row)
            self.material_removed.emit(material_key)
            self.update_display()
            self.material_changed.emit()
                
    def update_display(self):
        """Update the display of materials"""
        print(f"DEBUG: MaterialListWidget.update_display({self.surface_type}): {len(self.materials_data)} materials")

        # Avoid triggering edits while we repopulate the table
        try:
            if self._cell_changed_connected:
                self.materials_table.cellChanged.disconnect(self.on_cell_changed)
                self._cell_changed_connected = False
        except Exception:
            self._cell_changed_connected = False

        self.materials_table.blockSignals(True)
        self.materials_table.clearContents()
        self.materials_table.setRowCount(len(self.materials_data))
        
        total_used_area = 0
        
        for row, material_data in enumerate(self.materials_data):
            material_key = material_data['material_key']
            square_footage = material_data['square_footage']
            total_used_area += square_footage
            
            if material_key in self.all_materials:
                material = self.all_materials[material_key]
                
                # Material name
                name_item = QTableWidgetItem(material['name'])
                name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                name_item.setData(Qt.UserRole, material_key)
                self.materials_table.setItem(row, 0, name_item)
                
                # NRC
                nrc = material.get('nrc', material.get('absorption_coeff', 0))
                nrc_item = QTableWidgetItem(f"{nrc:.2f}")
                nrc_item.setFlags(nrc_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.materials_table.setItem(row, 1, nrc_item)
                
                # Square footage (editable)
                area_item = QTableWidgetItem(f"{square_footage:.0f}")
                area_item.setData(Qt.UserRole, row)  # Store row index for editing
                self.materials_table.setItem(row, 2, area_item)
                
                # Coverage percentage
                coverage = (square_footage / self.total_surface_area * 100) if self.total_surface_area > 0 else 0
                coverage_item = QTableWidgetItem(f"{coverage:.1f}%")
                coverage_item.setFlags(coverage_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.materials_table.setItem(row, 3, coverage_item)
        
        # Re-enable signals and ensure a single connection for edits
        self.materials_table.blockSignals(False)
        try:
            self.materials_table.cellChanged.connect(self.on_cell_changed)
            self._cell_changed_connected = True
        except Exception:
            self._cell_changed_connected = False
        
        # Update usage summary
        if self.materials_data:
            coverage_total = (total_used_area / self.total_surface_area * 100) if self.total_surface_area > 0 else 0
            remaining = max(0, self.total_surface_area - total_used_area)
            
            if coverage_total > 100:
                self.usage_label.setText(f"⚠️ Over-coverage: {coverage_total:.1f}% ({total_used_area:.0f} sf used, {self.total_surface_area:.0f} sf available)")
                self.usage_label.setStyleSheet("color: #e74c3c; font-size: 10px; margin: 5px; font-weight: bold;")
            else:
                self.usage_label.setText(f"Coverage: {coverage_total:.1f}% ({total_used_area:.0f} sf used, {remaining:.0f} sf remaining)")
                self.usage_label.setStyleSheet("color: #27ae60; font-size: 10px; margin: 5px;")
        else:
            self.usage_label.setText("No materials selected")
            self.usage_label.setStyleSheet("color: #7f8c8d; font-size: 10px; margin: 5px;")

        # Sync remove button enabled state
        self.update_remove_button()
            
    def on_cell_changed(self, row, column):
        """Handle cell value changes (for square footage editing)"""
        if column == 2 and 0 <= row < len(self.materials_data):  # Area column
            try:
                # Temporarily disconnect to avoid recursive calls
                self.materials_table.cellChanged.disconnect(self.on_cell_changed)
                
                item = self.materials_table.item(row, column)
                new_area = float(item.text())
                new_area = max(0, new_area)  # Don't allow negative areas
                
                # Update the data
                self.materials_data[row]['square_footage'] = new_area
                
                # Update the display
                item.setText(f"{new_area:.0f}")
                
                # Update coverage percentage
                coverage = (new_area / self.total_surface_area * 100) if self.total_surface_area > 0 else 0
                coverage_item = self.materials_table.item(row, 3)
                if coverage_item:
                    coverage_item.setText(f"{coverage:.1f}%")
                
                # Update usage summary
                self.update_usage_summary()
                
                # Reconnect and emit change signal
                self.materials_table.cellChanged.connect(self.on_cell_changed)
                self.material_changed.emit()
                
            except ValueError:
                # Restore original value if invalid input
                self.materials_table.cellChanged.disconnect(self.on_cell_changed)
                original_area = self.materials_data[row]['square_footage']
                item.setText(f"{original_area:.0f}")
                self.materials_table.cellChanged.connect(self.on_cell_changed)
                
    def update_usage_summary(self):
        """Update just the usage summary without full display refresh"""
        total_used_area = sum(m['square_footage'] for m in self.materials_data)
        
        if self.materials_data:
            coverage_total = (total_used_area / self.total_surface_area * 100) if self.total_surface_area > 0 else 0
            remaining = max(0, self.total_surface_area - total_used_area)
            
            if coverage_total > 100:
                self.usage_label.setText(f"⚠️ Over-coverage: {coverage_total:.1f}% ({total_used_area:.0f} sf used, {self.total_surface_area:.0f} sf available)")
                self.usage_label.setStyleSheet("color: #e74c3c; font-size: 10px; margin: 5px; font-weight: bold;")
            else:
                self.usage_label.setText(f"Coverage: {coverage_total:.1f}% ({total_used_area:.0f} sf used, {remaining:.0f} sf remaining)")
                self.usage_label.setStyleSheet("color: #27ae60; font-size: 10px; margin: 5px;")
        else:
            self.usage_label.setText("No materials selected")
            self.usage_label.setStyleSheet("color: #7f8c8d; font-size: 10px; margin: 5px;")
                
    def update_remove_button(self):
        """Update the remove button state"""
        self.remove_btn.setEnabled(self.materials_table.currentRow() >= 0)
        
    def get_materials_data(self):
        """Get the list of materials with their square footages"""
        return self.materials_data.copy()
        
    def get_materials(self):
        """Get the list of material keys (for backward compatibility)"""
        return [m['material_key'] for m in self.materials_data]
        
    def set_materials(self, materials):
        """Set the list of materials (backward compatibility)"""
        print(f"DEBUG: MaterialListWidget.set_materials({self.surface_type}): {materials}")
        
        self.materials_data = []
        if materials:
            # Convert old format to new format with default areas
            default_area_per_material = self.total_surface_area / len(materials) if materials and self.total_surface_area > 0 else 100
            
            for material_key in materials:
                if material_key:
                    self.materials_data.append({
                        'material_key': material_key,
                        'square_footage': default_area_per_material
                    })
        
        self.update_display()
        
    def set_materials_data(self, materials_data):
        """Set materials with specific square footages"""
        print(f"DEBUG: MaterialListWidget.set_materials_data({self.surface_type}): {materials_data}")
        self.materials_data = materials_data.copy() if materials_data else []
        self.update_display()


class SpaceEditDialog(HelpMixin, QDialog):
    """Dialog for editing existing space properties"""
    
    # Signal emitted when changes are saved (so parent can refresh)
    space_updated = Signal()
    
    def __init__(self, parent=None, space=None):
        super().__init__(parent)
        self.space = space
        
        # Initialize RT60 calculator
        self.rt60_calculator = RT60Calculator()
        
        # Timer for debouncing plot updates
        self.plot_update_timer = QTimer()
        self.plot_update_timer.setSingleShot(True)
        self.plot_update_timer.timeout.connect(self.update_rt60_plot)
        
        self.init_ui()
        self.load_space_data()
        
    def init_ui(self):
        """Initialize the user interface"""
        self.setWindowTitle(f"Edit Space: {self.space.name if self.space else 'Unknown'}")
        # Make this a non-modal window so users can reference other documents
        self.setModal(False)
        # Set window flags to make it an independent window that can be arranged freely
        self.setWindowFlags(Qt.Window)
        self.resize(1400, 1000)  # Initial size, now resizable
        self.setMinimumSize(800, 600)  # Set minimum size to prevent too small window
        
        layout = QVBoxLayout()
        
        # Create main splitter for tabs and plot
        main_splitter = QSplitter(Qt.Orientation.Horizontal)
        
        # Left side: Create tabs
        tabs = QTabWidget()
        
        # Basic properties tab
        basic_tab = self.create_basic_tab()
        tabs.addTab(basic_tab, "Basic Properties")
        
        # Materials tab
        materials_tab = self.create_materials_tab()
        tabs.addTab(materials_tab, "Surface Materials")
        
        # Partition Isolation tab
        partition_tab = self.create_partition_tab()
        tabs.addTab(partition_tab, "Partition Isolation")
        
        # HVAC Noise tab (in-space noise sources)
        hvac_noise_tab = self.create_hvac_noise_tab()
        tabs.addTab(hvac_noise_tab, "HVAC Noise")
        
        # Calculations tab
        calc_tab = self.create_calculations_tab()
        tabs.addTab(calc_tab, "Calculations")
        
        main_splitter.addWidget(tabs)
        
        # Right side: RT60 Plot
        self.plot_container = RT60PlotContainer()
        self.plot_container.materials_changed.connect(lambda: self.schedule_plot_update())
        main_splitter.addWidget(self.plot_container)
        
        # Help panel - collapsible right side
        self.help_panel = self.setup_help_panel("space_edit")
        main_splitter.addWidget(self.help_panel)
        
        # Apply auto-hide setting
        if get_settings_manager().get_help_panel_auto_hide():
            self.help_panel.collapse()
        
        # Set splitter proportions (55% tabs, 35% plot, 10% help)
        main_splitter.setSizes([770, 490, 140])
        
        layout.addWidget(main_splitter)
        
        # Buttons
        button_layout = QHBoxLayout()
        
        self.save_btn = QPushButton("Save Changes")
        self.save_btn.clicked.connect(self.save_changes)
        
        self.save_close_btn = QPushButton("Save and Close")
        self.save_close_btn.clicked.connect(self.save_and_close)
        self.save_close_btn.setDefault(True)
        
        self.preview_btn = QPushButton("Preview Calculations")
        self.preview_btn.clicked.connect(self.preview_calculations)
        
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        
        button_layout.addStretch()
        button_layout.addWidget(self.preview_btn)
        button_layout.addWidget(self.save_btn)
        button_layout.addWidget(self.save_close_btn)
        button_layout.addWidget(self.cancel_btn)
        
        layout.addLayout(button_layout)
        self.setLayout(layout)
        
    def create_basic_tab(self):
        """Create the basic properties tab"""
        widget = QWidget()
        layout = QVBoxLayout()
        
        # Room type presets
        preset_group = QGroupBox("Room Type Presets")
        preset_layout = QVBoxLayout()
        
        self.room_type_combo = QComboBox()
        self.room_type_combo.addItem("Custom", None)
        
        for key, room_type in ROOM_TYPE_DEFAULTS.items():
            self.room_type_combo.addItem(room_type['name'], key)
            
        self.room_type_combo.currentIndexChanged.connect(self.room_type_index_changed)
        preset_layout.addWidget(self.room_type_combo)
        
        preset_group.setLayout(preset_layout)
        layout.addWidget(preset_group)
        
        # Basic information
        basic_group = QGroupBox("Basic Information")
        basic_layout = QFormLayout()
        
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("Enter room name")
        basic_layout.addRow("Room Name:", self.name_edit)
        
        # Show associated drawing information
        self.drawing_label = QLabel("No drawing assigned")
        self.drawing_label.setStyleSheet("color: #666; font-style: italic;")
        basic_layout.addRow("Associated Drawing:", self.drawing_label)

        # Show location bookmarks — clicking navigates to that page
        self.location_label = QLabel("No location bookmarks")
        self.location_label.setStyleSheet("color: #666; font-style: italic;")
        self.location_label.setWordWrap(True)
        self.location_label.setCursor(Qt.PointingHandCursor)
        self.location_label.mousePressEvent = self._on_location_label_clicked
        basic_layout.addRow("Locations:", self.location_label)

        # Button to view / navigate all locations
        self.view_locations_btn = QPushButton("📍 View All Locations")
        self.view_locations_btn.setMaximumWidth(150)
        self.view_locations_btn.clicked.connect(self.show_all_locations)
        basic_layout.addRow("", self.view_locations_btn)
        
        self.description_edit = QTextEdit()
        self.description_edit.setMaximumHeight(60)
        self.description_edit.setPlaceholderText("Optional description")
        basic_layout.addRow("Description:", self.description_edit)
        
        basic_group.setLayout(basic_layout)
        layout.addWidget(basic_group)
        
        # Space identification for LEED compliance
        id_group = QGroupBox("Space Identification (LEED)")
        id_layout = QFormLayout()
        
        self.room_id_edit = QLineEdit()
        self.room_id_edit.setPlaceholderText("e.g., 105, A-201")
        self.room_id_edit.setMaximumWidth(150)
        id_layout.addRow("Room ID:", self.room_id_edit)
        
        self.location_combo = QComboBox()
        self.location_combo.setEditable(True)
        self.location_combo.addItems([""] + BUILDING_LOCATIONS)
        self.location_combo.setMaximumWidth(200)
        id_layout.addRow("Location:", self.location_combo)
        
        self.space_type_combo = QComboBox()
        self.space_type_combo.setEditable(True)
        self.space_type_combo.addItems([""] + SPACE_TYPES)
        self.space_type_combo.setMaximumWidth(200)
        id_layout.addRow("Space Type:", self.space_type_combo)
        
        id_group.setLayout(id_layout)
        layout.addWidget(id_group)
        
        # Geometry information
        geometry_group = QGroupBox("Geometry")
        geometry_layout = QFormLayout()
        
        self.area_spin = QDoubleSpinBox()
        self.area_spin.setRange(1.0, 100000.0)
        self.area_spin.setSuffix(" sf")
        self.area_spin.valueChanged.connect(self.calculate_volume)
        self.area_spin.valueChanged.connect(lambda: self.schedule_plot_update())
        geometry_layout.addRow("Floor Area:", self.area_spin)
        
        self.ceiling_height_spin = QDoubleSpinBox()
        self.ceiling_height_spin.setRange(6.0, 30.0)
        self.ceiling_height_spin.setValue(9.0)
        self.ceiling_height_spin.setSuffix(" ft")
        self.ceiling_height_spin.valueChanged.connect(self.calculate_volume)
        self.ceiling_height_spin.valueChanged.connect(lambda: self.schedule_plot_update())
        geometry_layout.addRow("Ceiling Height:", self.ceiling_height_spin)
        
        self.volume_label = QLabel("Not calculated")
        geometry_layout.addRow("Volume:", self.volume_label)
        
        self.wall_area_spin = QDoubleSpinBox()
        self.wall_area_spin.setRange(0.0, 100000.0)  # Allow 0 for cases where wall area isn't calculated
        self.wall_area_spin.setSuffix(" sf")
        self.wall_area_spin.valueChanged.connect(lambda: self.schedule_plot_update())
        geometry_layout.addRow("Wall Area:", self.wall_area_spin)
        
        geometry_group.setLayout(geometry_layout)
        layout.addWidget(geometry_group)

        # Ceiling Assembly for radiated noise
        ceiling_group = QGroupBox("Ceiling Assembly (Radiated Noise)")
        ceiling_layout = QFormLayout()

        # Ceiling assembly type dropdown
        self.ceiling_type_combo = QComboBox()
        self.ceiling_type_combo.addItem("Mineral Fiber Lay-in", "mineral_fiber_lay_in")
        self.ceiling_type_combo.addItem("Glass Fiber Lay-in", "glass_fiber_lay_in")
        self.ceiling_type_combo.addItem("Gypsum Board", "gypsum_board")
        self.ceiling_type_combo.addItem("Exposed Structure", "exposed_structure")
        self.ceiling_type_combo.addItem("Roof Deck (for rooftop units)", "roof_deck")
        self.ceiling_type_combo.addItem("Custom Values", "custom")
        self.ceiling_type_combo.currentIndexChanged.connect(self._on_ceiling_type_changed)
        ceiling_layout.addRow("Ceiling Type:", self.ceiling_type_combo)

        # Custom ceiling attenuation values (hidden by default)
        self.custom_ceiling_widget = QWidget()
        custom_layout = QGridLayout()
        custom_layout.setContentsMargins(0, 0, 0, 0)

        # Labels for frequencies
        custom_layout.addWidget(QLabel("125 Hz:"), 0, 0)
        custom_layout.addWidget(QLabel("250 Hz:"), 0, 2)
        custom_layout.addWidget(QLabel("500 Hz:"), 1, 0)
        custom_layout.addWidget(QLabel("1000 Hz:"), 1, 2)
        custom_layout.addWidget(QLabel("2000 Hz:"), 2, 0)
        custom_layout.addWidget(QLabel("4000 Hz:"), 2, 2)

        # Spin boxes for custom attenuation values
        self.ceiling_attn_125 = QDoubleSpinBox()
        self.ceiling_attn_125.setRange(0, 60)
        self.ceiling_attn_125.setSuffix(" dB")
        self.ceiling_attn_125.setValue(18)
        custom_layout.addWidget(self.ceiling_attn_125, 0, 1)

        self.ceiling_attn_250 = QDoubleSpinBox()
        self.ceiling_attn_250.setRange(0, 60)
        self.ceiling_attn_250.setSuffix(" dB")
        self.ceiling_attn_250.setValue(19)
        custom_layout.addWidget(self.ceiling_attn_250, 0, 3)

        self.ceiling_attn_500 = QDoubleSpinBox()
        self.ceiling_attn_500.setRange(0, 60)
        self.ceiling_attn_500.setSuffix(" dB")
        self.ceiling_attn_500.setValue(20)
        custom_layout.addWidget(self.ceiling_attn_500, 1, 1)

        self.ceiling_attn_1000 = QDoubleSpinBox()
        self.ceiling_attn_1000.setRange(0, 60)
        self.ceiling_attn_1000.setSuffix(" dB")
        self.ceiling_attn_1000.setValue(26)
        custom_layout.addWidget(self.ceiling_attn_1000, 1, 3)

        self.ceiling_attn_2000 = QDoubleSpinBox()
        self.ceiling_attn_2000.setRange(0, 60)
        self.ceiling_attn_2000.setSuffix(" dB")
        self.ceiling_attn_2000.setValue(31)
        custom_layout.addWidget(self.ceiling_attn_2000, 2, 1)

        self.ceiling_attn_4000 = QDoubleSpinBox()
        self.ceiling_attn_4000.setRange(0, 60)
        self.ceiling_attn_4000.setSuffix(" dB")
        self.ceiling_attn_4000.setValue(36)
        custom_layout.addWidget(self.ceiling_attn_4000, 2, 3)

        self.custom_ceiling_widget.setLayout(custom_layout)
        self.custom_ceiling_widget.setVisible(False)
        ceiling_layout.addRow("", self.custom_ceiling_widget)

        # Roof assembly STC (for rooftop units, hidden by default)
        self.roof_stc_widget = QWidget()
        roof_stc_layout = QHBoxLayout()
        roof_stc_layout.setContentsMargins(0, 0, 0, 0)

        self.roof_stc_spin = QDoubleSpinBox()
        self.roof_stc_spin.setRange(20, 70)
        self.roof_stc_spin.setDecimals(0)
        self.roof_stc_spin.setValue(35)
        self.roof_stc_spin.setSuffix(" STC")
        roof_stc_layout.addWidget(self.roof_stc_spin)

        roof_stc_help = QLabel("(Sound Transmission Class of roof assembly)")
        roof_stc_help.setStyleSheet("color: #7f8c8d; font-size: 10px;")
        roof_stc_layout.addWidget(roof_stc_help)
        roof_stc_layout.addStretch()

        self.roof_stc_widget.setLayout(roof_stc_layout)
        self.roof_stc_widget.setVisible(False)
        ceiling_layout.addRow("Roof STC:", self.roof_stc_widget)

        ceiling_group.setLayout(ceiling_layout)
        layout.addWidget(ceiling_group)

        # Acoustic targets
        acoustic_group = QGroupBox("Acoustic Targets")
        acoustic_layout = QFormLayout()
        
        self.target_rt60_spin = QDoubleSpinBox()
        self.target_rt60_spin.setRange(0.3, 3.0)
        self.target_rt60_spin.setValue(0.8)
        self.target_rt60_spin.setSuffix(" seconds")
        self.target_rt60_spin.setSingleStep(0.1)
        acoustic_layout.addRow("Target RT60:", self.target_rt60_spin)
        
        # Show calculated values as read-only
        self.calculated_rt60_label = QLabel("Not calculated")
        acoustic_layout.addRow("Calculated RT60:", self.calculated_rt60_label)
        
        self.calculated_nc_label = QLabel("Not calculated")
        acoustic_layout.addRow("Calculated NC:", self.calculated_nc_label)
        
        acoustic_group.setLayout(acoustic_layout)
        layout.addWidget(acoustic_group)
        
        # Advanced Material Search section
        search_group = QGroupBox("Material Analysis")
        search_layout = QVBoxLayout()
        
        # Instructions
        instructions = QLabel("Use advanced material search to analyze acoustic treatment needs and find optimal materials.")
        instructions.setWordWrap(True)
        instructions.setStyleSheet("color: #7f8c8d; font-style: italic; margin-bottom: 10px;")
        search_layout.addWidget(instructions)
        
        # Advanced Material Search button
        self.advanced_search_btn = QPushButton("🔍 Advanced Material Search")
        self.advanced_search_btn.setToolTip("Search materials by frequency response and treatment needs")
        self.advanced_search_btn.setStyleSheet("""
            QPushButton {
                background-color: #3498db;
                color: white;
                border: none;
                padding: 8px 16px;
                border-radius: 4px;
                font-weight: bold;
                font-size: 12px;
                min-height: 35px;
            }
            QPushButton:hover {
                background-color: #2980b9;
            }
            QPushButton:pressed {
                background-color: #21618c;
            }
        """)
        self.advanced_search_btn.clicked.connect(self.show_advanced_material_search)
        search_layout.addWidget(self.advanced_search_btn)
        
        search_group.setLayout(search_layout)
        layout.addWidget(search_group)
        
        layout.addStretch()
        widget.setLayout(layout)
        return widget
        
    def create_materials_tab(self):
        """Create the enhanced materials selection tab"""
        widget = QWidget()
        layout = QVBoxLayout()
        
        # Instructions
        instructions = QLabel("Search and add materials for each surface type. Multiple materials can be selected per surface.")
        instructions.setWordWrap(True)
        instructions.setStyleSheet("color: #7f8c8d; font-style: italic; margin-bottom: 10px;")
        layout.addWidget(instructions)
        
        # Create scroll area for materials sections
        scroll_area = QScrollArea()
        scroll_widget = QWidget()
        scroll_layout = QVBoxLayout()
        
        # Ceiling materials section
        ceiling_group = QGroupBox("Ceiling Materials")
        ceiling_layout = QVBoxLayout()
        
        # Create material list widget first
        self.ceiling_materials = MaterialListWidget('ceiling')
        self.ceiling_materials.material_removed.connect(self.update_calculations_preview)
        self.ceiling_materials.material_removed.connect(lambda: self.schedule_plot_update())
        self.ceiling_materials.material_changed.connect(self.update_calculations_preview)
        self.ceiling_materials.material_changed.connect(lambda: self.schedule_plot_update())
        
        # Search widget for ceiling materials
        self.ceiling_search = MaterialSearchWidget('ceiling')
        self.ceiling_search.material_selected.connect(lambda key: self.ceiling_materials.add_material(key))
        self.ceiling_search.material_selected.connect(self.update_calculations_preview)
        self.ceiling_search.material_selected.connect(lambda: self.schedule_plot_update())
        ceiling_layout.addWidget(self.ceiling_search)
        
        # Add selected ceiling materials
        ceiling_layout.addWidget(self.ceiling_materials)
        
        ceiling_group.setLayout(ceiling_layout)
        scroll_layout.addWidget(ceiling_group)
        
        # Wall materials section
        wall_group = QGroupBox("Wall Materials")
        wall_layout = QVBoxLayout()
        
        # Create material list widget first
        self.wall_materials = MaterialListWidget('wall')
        self.wall_materials.material_removed.connect(self.update_calculations_preview)
        self.wall_materials.material_removed.connect(lambda: self.schedule_plot_update())
        self.wall_materials.material_changed.connect(self.update_calculations_preview)
        self.wall_materials.material_changed.connect(lambda: self.schedule_plot_update())
        
        # Search widget for wall materials
        self.wall_search = MaterialSearchWidget('wall')
        self.wall_search.material_selected.connect(lambda key: self.wall_materials.add_material(key))
        self.wall_search.material_selected.connect(self.update_calculations_preview)
        self.wall_search.material_selected.connect(lambda: self.schedule_plot_update())
        wall_layout.addWidget(self.wall_search)
        
        # Add selected wall materials
        wall_layout.addWidget(self.wall_materials)
        
        wall_group.setLayout(wall_layout)
        scroll_layout.addWidget(wall_group)
        
        # Floor materials section
        floor_group = QGroupBox("Floor Materials")
        floor_layout = QVBoxLayout()
        
        # Create material list widget first
        self.floor_materials = MaterialListWidget('floor')
        self.floor_materials.material_removed.connect(self.update_calculations_preview)
        self.floor_materials.material_removed.connect(lambda: self.schedule_plot_update())
        self.floor_materials.material_changed.connect(self.update_calculations_preview)
        self.floor_materials.material_changed.connect(lambda: self.schedule_plot_update())
        
        # Search widget for floor materials
        self.floor_search = MaterialSearchWidget('floor')
        self.floor_search.material_selected.connect(lambda key: self.floor_materials.add_material(key))
        self.floor_search.material_selected.connect(self.update_calculations_preview)
        self.floor_search.material_selected.connect(lambda: self.schedule_plot_update())
        floor_layout.addWidget(self.floor_search)
        
        # Add selected floor materials
        floor_layout.addWidget(self.floor_materials)
        
        floor_group.setLayout(floor_layout)
        scroll_layout.addWidget(floor_group)
        
        scroll_widget.setLayout(scroll_layout)
        scroll_area.setWidget(scroll_widget)
        scroll_area.setWidgetResizable(True)
        layout.addWidget(scroll_area)
        
        widget.setLayout(layout)
        return widget
        
    def create_calculations_tab(self):
        """Create the calculations preview tab"""
        widget = QWidget()
        layout = QVBoxLayout()
        
        # RT60 calculation preview
        rt60_group = QGroupBox("RT60 Calculation Preview")
        rt60_layout = QVBoxLayout()
        
        self.rt60_preview_label = QLabel("Select materials to see RT60 calculation")
        self.rt60_preview_label.setStyleSheet("font-family: monospace; background-color: #2d2d2d; color: #e0e0e0; padding: 10px; border: 1px solid #3a3a3a;")
        self.rt60_preview_label.setWordWrap(True)
        rt60_layout.addWidget(self.rt60_preview_label)
        
        rt60_group.setLayout(rt60_layout)
        layout.addWidget(rt60_group)
        
        # Surface area breakdown
        areas_group = QGroupBox("Surface Area Breakdown")
        areas_layout = QVBoxLayout()
        
        self.areas_preview_label = QLabel("Surface areas from space geometry")
        self.areas_preview_label.setStyleSheet("font-family: monospace; background-color: #2d2d2d; color: #e0e0e0; padding: 10px; border: 1px solid #3a3a3a;")
        areas_layout.addWidget(self.areas_preview_label)
        
        areas_group.setLayout(areas_layout)
        layout.addWidget(areas_group)
        
        # Materials breakdown
        materials_group = QGroupBox("Materials Breakdown")
        materials_layout = QVBoxLayout()
        
        self.materials_preview_label = QLabel("Selected materials and their absorption coefficients")
        self.materials_preview_label.setStyleSheet("font-family: monospace; background-color: #2d2d2d; color: #e0e0e0; padding: 10px; border: 1px solid #3a3a3a;")
        materials_layout.addWidget(self.materials_preview_label)
        
        materials_group.setLayout(materials_layout)
        layout.addWidget(materials_group)
        
        # Total absorption
        absorption_group = QGroupBox("Total Absorption")
        absorption_layout = QVBoxLayout()
        
        self.absorption_preview_label = QLabel("Total absorption will be calculated from materials and areas")
        self.absorption_preview_label.setStyleSheet("font-family: monospace; background-color: #2d2d2d; color: #e0e0e0; padding: 10px; border: 1px solid #3a3a3a;")
        absorption_layout.addWidget(self.absorption_preview_label)
        
        absorption_group.setLayout(absorption_layout)
        layout.addWidget(absorption_group)
        
        layout.addStretch()
        widget.setLayout(layout)
        return widget
    
    def create_partition_tab(self):
        """Create the partition isolation tab for STC compliance"""
        widget = QWidget()
        layout = QVBoxLayout()
        
        # Instructions
        instructions = QLabel(
            "Assign partition assemblies to this space for LEED Sound Transmission compliance. "
            "Each partition defines the wall, floor, or ceiling assembly separating this space from adjacent spaces."
        )
        instructions.setWordWrap(True)
        instructions.setStyleSheet("color: #7f8c8d; font-style: italic; margin-bottom: 10px;")
        layout.addWidget(instructions)
        
        # Open Partition Library button
        library_layout = QHBoxLayout()
        library_layout.addStretch()
        
        self.open_library_btn = QPushButton("📋 Open Partition Types Library")
        self.open_library_btn.setToolTip("Manage the project's partition types library")
        self.open_library_btn.clicked.connect(self.open_partition_library)
        self.open_library_btn.setStyleSheet("""
            QPushButton {
                background-color: #2196F3;
                color: white;
                border: none;
                padding: 8px 16px;
                border-radius: 4px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #1976D2;
            }
        """)
        library_layout.addWidget(self.open_library_btn)
        
        layout.addLayout(library_layout)
        
        # Partitions table
        partitions_group = QGroupBox("Partition Assignments")
        partitions_layout = QVBoxLayout()
        
        self.partitions_table = QTableWidget()
        self.partitions_table.setColumnCount(7)
        self.partitions_table.setHorizontalHeaderLabels([
            "Location", "Assembly ID", "Description", "Adjacent Type", 
            "Min STC", "STC Rating", "Compliant"
        ])
        self.partitions_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.partitions_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.partitions_table.setMinimumHeight(200)
        
        # Configure columns
        header = self.partitions_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)
        
        self.partitions_table.setColumnWidth(0, 80)   # Location
        self.partitions_table.setColumnWidth(1, 90)   # Assembly ID
        self.partitions_table.setColumnWidth(3, 120)  # Adjacent Type
        self.partitions_table.setColumnWidth(4, 70)   # Min STC
        self.partitions_table.setColumnWidth(5, 80)   # STC Rating
        self.partitions_table.setColumnWidth(6, 80)   # Compliant
        
        partitions_layout.addWidget(self.partitions_table)
        
        # Table buttons
        table_btn_layout = QHBoxLayout()
        
        self.add_partition_btn = QPushButton("➕ Add Partition")
        self.add_partition_btn.clicked.connect(self.add_partition)
        table_btn_layout.addWidget(self.add_partition_btn)
        
        self.remove_partition_btn = QPushButton("🗑️ Remove Selected")
        self.remove_partition_btn.clicked.connect(self.remove_partition)
        self.remove_partition_btn.setEnabled(False)
        table_btn_layout.addWidget(self.remove_partition_btn)
        
        table_btn_layout.addStretch()
        
        self.auto_suggest_btn = QPushButton("✨ Auto-Suggest Min STC")
        self.auto_suggest_btn.setToolTip("Automatically suggest minimum STC based on space types")
        self.auto_suggest_btn.clicked.connect(self.auto_suggest_stc)
        table_btn_layout.addWidget(self.auto_suggest_btn)
        
        partitions_layout.addLayout(table_btn_layout)
        
        partitions_group.setLayout(partitions_layout)
        layout.addWidget(partitions_group, 1)
        
        # Compliance summary
        summary_group = QGroupBox("Compliance Summary")
        summary_layout = QVBoxLayout()
        
        self.compliance_summary_label = QLabel("No partitions assigned")
        self.compliance_summary_label.setStyleSheet("""
            QLabel {
                padding: 10px;
                background-color: #f8f9fa;
                border-radius: 4px;
                font-size: 13px;
            }
        """)
        summary_layout.addWidget(self.compliance_summary_label)
        
        summary_group.setLayout(summary_layout)
        layout.addWidget(summary_group)
        
        # Connect selection change
        self.partitions_table.itemSelectionChanged.connect(self.on_partition_selection_changed)

        # --- Adjacency Detection Results ---
        adj_group = QGroupBox("Adjacency Detection")
        adj_layout = QVBoxLayout()

        # Status bar
        adj_status_row = QHBoxLayout()
        self.adj_status_label = QLabel("Not computed")
        self.adj_status_label.setStyleSheet("color: #757575; font-style: italic;")
        adj_status_row.addWidget(self.adj_status_label)
        adj_status_row.addStretch()
        self.adj_recalculate_btn = QPushButton("Recalculate")
        self.adj_recalculate_btn.setStyleSheet("""
            QPushButton { background-color: #4caf50; color: white; border: none;
                          padding: 4px 10px; border-radius: 3px; font-size: 11px; }
            QPushButton:hover { background-color: #388e3c; }
        """)
        self.adj_recalculate_btn.clicked.connect(self._recalculate_adjacencies)
        adj_status_row.addWidget(self.adj_recalculate_btn)
        adj_layout.addLayout(adj_status_row)

        # Warning banner (hidden by default)
        self.adj_warning_label = QLabel("")
        self.adj_warning_label.setWordWrap(True)
        self.adj_warning_label.setStyleSheet("""
            QLabel { background-color: #fff9c4; color: #f57f17; padding: 6px;
                     border-radius: 3px; border: 1px solid #f9a825; }
        """)
        self.adj_warning_label.setVisible(False)
        adj_layout.addWidget(self.adj_warning_label)

        # Section 1: Same-Floor Space Adjacencies
        self.adj_spaces_table = QTableWidget(0, 5)
        self.adj_spaces_table.setHorizontalHeaderLabels([
            "Adjacent Space", "Floor", "Gap Distance", "Shared Length", "Classification"
        ])
        self.adj_spaces_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.adj_spaces_table.setMaximumHeight(120)
        self.adj_spaces_table.setSelectionBehavior(QTableWidget.SelectRows)
        adj_layout.addWidget(QLabel("Same-Floor Space Adjacencies:"))
        adj_layout.addWidget(self.adj_spaces_table)

        # Section 2: Floor/Ceiling Space Adjacencies
        self.adj_floor_ceiling_table = QTableWidget(0, 4)
        self.adj_floor_ceiling_table.setHorizontalHeaderLabels([
            "Adjacent Space", "Relationship", "Overlap Area (sq ft)", "Floor Label"
        ])
        self.adj_floor_ceiling_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.adj_floor_ceiling_table.setMaximumHeight(100)
        self.adj_floor_ceiling_table.setSelectionBehavior(QTableWidget.SelectRows)
        adj_layout.addWidget(QLabel("Floor/Ceiling Adjacencies:"))
        adj_layout.addWidget(self.adj_floor_ceiling_table)

        # Section 3: HVAC Path Proximity
        self.adj_hvac_table = QTableWidget(0, 6)
        self.adj_hvac_table.setHorizontalHeaderLabels([
            "HVAC Path", "Type", "NC Rating", "Gap Distance", "Classification", "Risk"
        ])
        self.adj_hvac_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.adj_hvac_table.setMaximumHeight(120)
        self.adj_hvac_table.setSelectionBehavior(QTableWidget.SelectRows)
        adj_layout.addWidget(QLabel("HVAC Path Proximity:"))
        adj_layout.addWidget(self.adj_hvac_table)

        # Section 4: Point Source Proximity
        self.adj_source_table = QTableWidget(0, 6)
        self.adj_source_table.setHorizontalHeaderLabels([
            "Source Name", "Type", "Gap Distance", "Lp at Gap", "NC Rating", "Risk"
        ])
        self.adj_source_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.adj_source_table.setMaximumHeight(120)
        self.adj_source_table.setSelectionBehavior(QTableWidget.SelectRows)
        adj_layout.addWidget(QLabel("Point Source Proximity:"))
        adj_layout.addWidget(self.adj_source_table)

        # Empty state
        self.adj_empty_label = QLabel("No adjacency data. Click 'Recalculate' to analyze.")
        self.adj_empty_label.setStyleSheet("color: #9e9e9e; font-style: italic; padding: 10px;")
        self.adj_empty_label.setAlignment(Qt.AlignCenter)
        adj_layout.addWidget(self.adj_empty_label)

        adj_group.setLayout(adj_layout)
        layout.addWidget(adj_group)

        widget.setLayout(layout)
        return widget
    
    def create_hvac_noise_tab(self):
        """Create the HVAC Noise tab with HVAC paths and in-space noise sources"""
        widget = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll_content = QWidget()
        layout = QVBoxLayout()

        instructions = QLabel(
            "HVAC paths targeting this space and in-space noise sources both contribute to the "
            "receiver noise calculation. Edit paths or add in-space sources below."
        )
        instructions.setWordWrap(True)
        instructions.setStyleSheet("color: #7f8c8d; font-style: italic; margin-bottom: 10px;")
        layout.addWidget(instructions)

        # --- HVAC Duct Paths targeting this space ---
        paths_group = QGroupBox("HVAC Noise Sources (Duct Paths)")
        paths_vbox = QVBoxLayout()
        self.space_paths_table = QTableWidget(0, 4)
        self.space_paths_table.setHorizontalHeaderLabels([
            "Path Name", "Type", "Noise dB(A)", "NC Rating"
        ])
        paths_header = self.space_paths_table.horizontalHeader()
        paths_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 4):
            paths_header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.space_paths_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.space_paths_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.space_paths_table.doubleClicked.connect(self._space_edit_hvac_path)
        paths_vbox.addWidget(self.space_paths_table)

        paths_btn_row = QHBoxLayout()
        self.edit_path_btn = QPushButton("Edit Path")
        self.edit_path_btn.clicked.connect(self._space_edit_hvac_path)
        self.refresh_paths_btn = QPushButton("Refresh")
        self.refresh_paths_btn.clicked.connect(self._space_refresh_paths_table)
        paths_btn_row.addWidget(self.edit_path_btn)
        paths_btn_row.addWidget(self.refresh_paths_btn)
        paths_btn_row.addStretch()
        paths_vbox.addLayout(paths_btn_row)
        paths_group.setLayout(paths_vbox)
        layout.addWidget(paths_group)

        # --- In-space noise sources (no duct path) ---
        group = QGroupBox("In-Space Noise Sources (No Duct Path)")
        vbox = QVBoxLayout()
        self.space_insource_table = QTableWidget(0, 5)
        self.space_insource_table.setHorizontalHeaderLabels([
            "Name", "Base dB(A)", "Distance (ft)", "Config", "Num Outlets"
        ])
        header = self.space_insource_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, 5):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        vbox.addWidget(self.space_insource_table)
        btn_row = QHBoxLayout()
        self.add_insource_btn = QPushButton("Add Source")
        self.add_insource_btn.clicked.connect(self._space_add_insource)
        self.edit_insource_btn = QPushButton("Edit")
        self.edit_insource_btn.clicked.connect(self._space_edit_insource)
        self.remove_insource_btn = QPushButton("Remove")
        self.remove_insource_btn.clicked.connect(self._space_remove_insource)
        btn_row.addWidget(self.add_insource_btn)
        btn_row.addWidget(self.edit_insource_btn)
        btn_row.addWidget(self.remove_insource_btn)
        btn_row.addStretch()
        vbox.addLayout(btn_row)
        group.setLayout(vbox)
        layout.addWidget(group)
        
        open_receiver_btn = QPushButton("Open HVAC Receiver Analysis…")
        open_receiver_btn.setToolTip("Open the full receiver dialog to calculate combined noise")
        open_receiver_btn.clicked.connect(self._open_receiver_dialog)
        layout.addWidget(open_receiver_btn)

        layout.addStretch()
        scroll_content.setLayout(layout)
        scroll.setWidget(scroll_content)
        outer = QVBoxLayout()
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        widget.setLayout(outer)
        return widget
    
    def _space_refresh_paths_table(self):
        """Refresh the HVAC duct paths table for this space"""
        if not self.space:
            return
        try:
            session = get_session()
            paths = (
                session.query(HVACPath)
                .filter(HVACPath.target_space_id == self.space.id)
                .order_by(HVACPath.name)
                .all()
            )
            path_data = []
            for p in paths:
                path_data.append({
                    'id': p.id,
                    'name': p.name or "",
                    'path_type': (p.path_type or "supply").capitalize(),
                    'calculated_noise': p.calculated_noise,
                    'calculated_nc': p.calculated_nc,
                    'nc_display': p.nc_display(),
                    'noise_display': p.noise_display(),
                    'project_id': p.project_id,
                })
            session.close()

            self.space_paths_table.setRowCount(len(path_data))
            for row, pd in enumerate(path_data):
                name_item = QTableWidgetItem(pd['name'])
                name_item.setData(Qt.ItemDataRole.UserRole, pd['id'])
                name_item.setData(Qt.ItemDataRole.UserRole + 1, pd['project_id'])
                self.space_paths_table.setItem(row, 0, name_item)
                self.space_paths_table.setItem(row, 1, QTableWidgetItem(pd['path_type']))

                noise_text = pd['noise_display'].replace(" dB(A)", "") if pd['calculated_noise'] is not None else "—"
                self.space_paths_table.setItem(row, 2, QTableWidgetItem(noise_text))

                nc_text = pd['nc_display'] if pd['calculated_nc'] is not None else "—"
                self.space_paths_table.setItem(row, 3, QTableWidgetItem(nc_text))
        except Exception as e:
            QMessageBox.critical(self, "Refresh Error", str(e))

    def _space_edit_hvac_path(self):
        """Open the Edit HVAC Path dialog for the selected path"""
        row = self.space_paths_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Edit Path", "Select a path to edit.")
            return
        path_id = self.space_paths_table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        project_id = self.space_paths_table.item(row, 0).data(Qt.ItemDataRole.UserRole + 1)
        try:
            session = get_session()
            hvac_path = session.query(HVACPath).filter(HVACPath.id == path_id).first()
            session.close()
            if not hvac_path:
                QMessageBox.warning(self, "Edit Path", "Path no longer exists in the database.")
                self._space_refresh_paths_table()
                return
            from ui.dialogs.hvac_path_dialog import HVACPathDialog
            dlg = HVACPathDialog(self, project_id=project_id, path=hvac_path)
            dlg.path_saved.connect(lambda _: self._space_refresh_paths_table())
            dlg.setWindowModality(Qt.WindowModality.NonModal)
            dlg.show()
            if not hasattr(self, '_open_path_dialogs'):
                self._open_path_dialogs = []
            self._open_path_dialogs.append(dlg)
            dlg.finished.connect(lambda: self._open_path_dialogs.remove(dlg) if dlg in self._open_path_dialogs else None)
        except Exception as e:
            QMessageBox.critical(self, "Edit Path Error", str(e))

    def _space_add_insource(self):
        """Add in-space noise source"""
        if not self.space:
            return
        dlg = SpaceNoiseSourceDialog(self, space_id=self.space.id)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.source:
            self._space_refresh_insource_table()
    
    def _space_edit_insource(self):
        """Edit selected in-space noise source"""
        row = self.space_insource_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Edit", "Select a row to edit.")
            return
        src_id = self.space_insource_table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        try:
            session = get_session()
            src = session.query(SpaceNoiseSource).filter(SpaceNoiseSource.id == src_id).first()
            session.close()
            if src:
                dlg = SpaceNoiseSourceDialog(self, space_id=self.space.id, source=src)
                if dlg.exec() == QDialog.DialogCode.Accepted:
                    self._space_refresh_insource_table()
        except Exception as e:
            QMessageBox.critical(self, "Edit Error", str(e))
    
    def _space_remove_insource(self):
        """Remove selected in-space noise source"""
        row = self.space_insource_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Remove", "Select a row to remove.")
            return
        src_id = self.space_insource_table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        try:
            session = get_session()
            db_src = session.query(SpaceNoiseSource).filter(SpaceNoiseSource.id == src_id).first()
            if db_src:
                session.delete(db_src)
                session.commit()
            session.close()
            self._space_refresh_insource_table()
        except Exception as e:
            QMessageBox.critical(self, "Remove Error", str(e))
    
    def _space_refresh_insource_table(self):
        """Refresh the in-space noise sources table"""
        if not self.space:
            return
        try:
            session = get_session()
            sources = session.query(SpaceNoiseSource).filter(
                SpaceNoiseSource.space_id == self.space.id
            ).all()
            session.close()
            self.space_insource_table.setRowCount(len(sources))
            for row, src in enumerate(sources):
                name_item = QTableWidgetItem(src.name or "")
                name_item.setData(Qt.ItemDataRole.UserRole, src.id)
                self.space_insource_table.setItem(row, 0, name_item)
                self.space_insource_table.setItem(row, 1, QTableWidgetItem(f"{float(src.base_noise_dba or 0):.1f}"))
                self.space_insource_table.setItem(row, 2, QTableWidgetItem(f"{float(src.distance_to_receiver_ft or 0):.1f}"))
                cfg = (src.outlet_configuration or "single").lower()
                self.space_insource_table.setItem(row, 3, QTableWidgetItem("Array" if cfg == "array" else "Single"))
                num = src.num_outlets if cfg == "array" else "—"
                self.space_insource_table.setItem(row, 4, QTableWidgetItem(str(num) if num is not None else "—"))
        except Exception as e:
            QMessageBox.critical(self, "Refresh Error", str(e))
    
    def _open_receiver_dialog(self):
        """Open the HVAC Receiver dialog for this space"""
        from ui.dialogs.hvac_receiver_dialog import HVACReceiverDialog
        dlg = HVACReceiverDialog(self, space_id=self.space.id)
        dlg.exec()
    
    def load_partition_types(self):
        """Load partition types for dropdowns"""
        self.partition_types_cache = {}
        if not self.space or not self.space.project_id:
            return
        
        try:
            session = get_session()
            partition_types = session.query(PartitionType).filter(
                PartitionType.project_id == self.space.project_id
            ).order_by(PartitionType.assembly_id).all()
            
            for pt in partition_types:
                self.partition_types_cache[pt.id] = {
                    'id': pt.id,
                    'assembly_id': pt.assembly_id,
                    'description': pt.description,
                    'stc_rating': pt.stc_rating
                }
            session.close()
        except Exception as e:
            print(f"Error loading partition types: {e}")
    
    def load_partitions(self):
        """Load partition assignments for this space"""
        if not self.space:
            return
        
        self.load_partition_types()
        
        try:
            session = get_session()
            # Reload space with partitions
            space = session.query(Space).filter(Space.id == self.space.id).first()
            if not space:
                session.close()
                return
            
            partitions = session.query(SpacePartition).filter(
                SpacePartition.space_id == self.space.id
            ).all()
            
            self.partitions_table.setRowCount(len(partitions))
            
            for row, partition in enumerate(partitions):
                self.populate_partition_row(row, partition)
            
            session.close()
            self.update_compliance_summary()
            
        except Exception as e:
            print(f"Error loading partitions: {e}")
    
    def populate_partition_row(self, row, partition):
        """Populate a row in the partitions table"""
        # Store partition ID
        id_item = QTableWidgetItem(partition.assembly_location or "")
        id_item.setData(Qt.ItemDataRole.UserRole, partition.id)
        self.partitions_table.setItem(row, 0, id_item)
        
        # Assembly ID
        assembly_id = partition.assembly_id or ""
        self.partitions_table.setItem(row, 1, QTableWidgetItem(assembly_id))
        
        # Description
        description = partition.assembly_description or ""
        self.partitions_table.setItem(row, 2, QTableWidgetItem(description))
        
        # Adjacent Type
        self.partitions_table.setItem(row, 3, QTableWidgetItem(partition.adjacent_space_type or ""))
        
        # Min STC
        min_stc = str(partition.minimum_stc_required) if partition.minimum_stc_required else ""
        self.partitions_table.setItem(row, 4, QTableWidgetItem(min_stc))
        
        # STC Rating
        stc = partition.effective_stc_rating
        stc_str = str(stc) if stc else ""
        self.partitions_table.setItem(row, 5, QTableWidgetItem(stc_str))
        
        # Compliance status
        compliant = partition.is_compliant
        if compliant is None:
            status = "N/A"
            color = "#888888"
        elif compliant:
            status = "✅ Yes"
            color = "#4CAF50"
        else:
            status = "❌ No"
            color = "#F44336"
        
        status_item = QTableWidgetItem(status)
        status_item.setForeground(Qt.GlobalColor.white if compliant is not None else Qt.GlobalColor.gray)
        self.partitions_table.setItem(row, 6, status_item)
    
    def add_partition(self):
        """Add a new partition assignment"""
        from ui.dialogs.partition_edit_dialog import PartitionEditDialog
        
        if not self.space:
            return
        
        dialog = PartitionEditDialog(
            space_id=self.space.id,
            project_id=self.space.project_id,
            space_type=self.space_type_combo.currentText(),
            parent=self
        )
        
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.load_partitions()
    
    def remove_partition(self):
        """Remove selected partition"""
        current_row = self.partitions_table.currentRow()
        if current_row < 0:
            return
        
        item = self.partitions_table.item(current_row, 0)
        if not item:
            return
        
        partition_id = item.data(Qt.ItemDataRole.UserRole)
        
        reply = QMessageBox.question(
            self, "Confirm Delete",
            "Remove this partition assignment?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        
        if reply == QMessageBox.StandardButton.Yes:
            try:
                with get_hvac_session() as session:
                    partition = session.query(SpacePartition).filter(
                        SpacePartition.id == partition_id
                    ).first()
                    if partition:
                        session.delete(partition)
                
                self.load_partitions()
                
            except Exception as e:
                print(f"Error removing partition: {e}")
                QMessageBox.critical(self, "Error", f"Failed to remove partition:\n{e}")
    
    def on_partition_selection_changed(self):
        """Handle partition selection change"""
        has_selection = bool(self.partitions_table.selectedItems())
        self.remove_partition_btn.setEnabled(has_selection)
    
    def auto_suggest_stc(self):
        """Auto-suggest minimum STC values based on space types"""
        space_type = self.space_type_combo.currentText()
        if not space_type:
            QMessageBox.warning(
                self, "Space Type Required",
                "Please set the Space Type in the Basic Properties tab first."
            )
            return
        
        # Update min STC for each partition based on adjacent type
        updated = 0
        for row in range(self.partitions_table.rowCount()):
            adjacent_item = self.partitions_table.item(row, 3)
            min_stc_item = self.partitions_table.item(row, 4)
            
            if adjacent_item and min_stc_item:
                adjacent_type = adjacent_item.text()
                if adjacent_type:
                    suggested_stc = get_minimum_stc(space_type, adjacent_type)
                    min_stc_item.setText(str(suggested_stc))
                    updated += 1
        
        if updated > 0:
            QMessageBox.information(
                self, "STC Suggestions Applied",
                f"Updated minimum STC values for {updated} partition(s) based on '{space_type}' space type."
            )
            self.update_compliance_summary()
        else:
            QMessageBox.information(
                self, "No Updates",
                "No partitions with adjacent space types found to update."
            )
    
    def update_compliance_summary(self):
        """Update the compliance summary display"""
        total = self.partitions_table.rowCount()
        
        if total == 0:
            self.compliance_summary_label.setText("No partitions assigned")
            self.compliance_summary_label.setStyleSheet("""
                QLabel {
                    padding: 10px;
                    background-color: #f8f9fa;
                    border-radius: 4px;
                    font-size: 13px;
                    color: #666;
                }
            """)
            return
        
        compliant = 0
        non_compliant = 0
        unknown = 0
        
        for row in range(total):
            status_item = self.partitions_table.item(row, 6)
            if status_item:
                text = status_item.text()
                if "Yes" in text:
                    compliant += 1
                elif "No" in text:
                    non_compliant += 1
                else:
                    unknown += 1
        
        if non_compliant > 0:
            summary = f"⚠️ {non_compliant}/{total} partitions do not meet minimum STC requirements"
            bg_color = "#FFEBEE"
            text_color = "#C62828"
        elif compliant == total:
            summary = f"✅ All {total} partitions meet minimum STC requirements"
            bg_color = "#E8F5E9"
            text_color = "#2E7D32"
        else:
            summary = f"✓ {compliant}/{total} compliant, {unknown} need data"
            bg_color = "#FFF8E1"
            text_color = "#F57F17"
        
        self.compliance_summary_label.setText(summary)
        self.compliance_summary_label.setStyleSheet(f"""
            QLabel {{
                padding: 10px;
                background-color: {bg_color};
                border-radius: 4px;
                font-size: 13px;
                color: {text_color};
                font-weight: bold;
            }}
        """)
    
    def _recalculate_adjacencies(self):
        """Trigger the adjacency engine and populate tables for this space."""
        if not self.space:
            return
        try:
            from calculations.adjacency_engine import AdjacencyEngine
            from models import get_session
            from models.space import RoomBoundary

            session = get_session()
            boundary = session.query(RoomBoundary).filter_by(space_id=self.space.id).first()
            if not boundary:
                self.adj_status_label.setText("No room boundary found for this space.")
                session.close()
                return

            engine = AdjacencyEngine(self.space.project_id)
            results = engine.run_for_page(boundary.drawing_id, boundary.page_number)
            session.close()
            self._populate_adjacency_tables(results)
        except Exception as e:
            self.adj_status_label.setText(f"Error: {str(e)[:80]}")

    def _populate_adjacency_tables(self, results):
        """Populate the adjacency result tables with engine output."""
        from PySide6.QtWidgets import QTableWidgetItem

        space_id = self.space.id
        has_data = False

        # Show warnings
        if results.warnings:
            self.adj_warning_label.setText("\n".join(results.warnings))
            self.adj_warning_label.setVisible(True)
        else:
            self.adj_warning_label.setVisible(False)

        # Section 1: Same-floor space adjacencies
        same_floor = [a for a in results.space_adjacencies
                      if (a.space_a_id == space_id or a.space_b_id == space_id) and
                      a.adjacency_direction == 'same_floor']
        self.adj_spaces_table.setRowCount(len(same_floor))
        for row, adj in enumerate(same_floor):
            other_name = adj.space_b_name if adj.space_a_id == space_id else adj.space_a_name
            self.adj_spaces_table.setItem(row, 0, QTableWidgetItem(other_name))
            self.adj_spaces_table.setItem(row, 1, QTableWidgetItem(adj.floor_label or ""))
            self.adj_spaces_table.setItem(row, 2, QTableWidgetItem(f"{adj.gap_distance_ft:.2f} ft"))
            self.adj_spaces_table.setItem(row, 3, QTableWidgetItem(f"{adj.shared_length_ft:.1f} ft"))
            self.adj_spaces_table.setItem(row, 4, QTableWidgetItem(adj.classification.upper()))
            has_data = True

        # Section 2: Floor/ceiling adjacencies
        floor_ceil = [a for a in results.space_adjacencies
                      if (a.space_a_id == space_id or a.space_b_id == space_id) and
                      a.adjacency_direction == 'floor_ceiling']
        self.adj_floor_ceiling_table.setRowCount(len(floor_ceil))
        for row, adj in enumerate(floor_ceil):
            other_name = adj.space_b_name if adj.space_a_id == space_id else adj.space_a_name
            relationship = "Above" if adj.space_a_id == space_id else "Below"
            self.adj_floor_ceiling_table.setItem(row, 0, QTableWidgetItem(other_name))
            self.adj_floor_ceiling_table.setItem(row, 1, QTableWidgetItem(relationship))
            self.adj_floor_ceiling_table.setItem(row, 2, QTableWidgetItem(f"{adj.shared_length_ft:.1f}"))
            other_floor = adj.closest_edge_b.floor_label if adj.space_a_id == space_id else adj.closest_edge_a.floor_label
            self.adj_floor_ceiling_table.setItem(row, 3, QTableWidgetItem(other_floor or ""))
            has_data = True

        # Section 3: HVAC proximity
        hvac_prox = [h for h in results.hvac_proximities if h.space_id == space_id]
        self.adj_hvac_table.setRowCount(len(hvac_prox))
        for row, hp in enumerate(hvac_prox):
            self.adj_hvac_table.setItem(row, 0, QTableWidgetItem(hp.path_name))
            self.adj_hvac_table.setItem(row, 1, QTableWidgetItem(hp.path_type))
            nc_str = format_nc(hp.calculated_nc, hp.nc_basis) if hp.calculated_nc else "N/A"
            self.adj_hvac_table.setItem(row, 2, QTableWidgetItem(nc_str))
            self.adj_hvac_table.setItem(row, 3, QTableWidgetItem(f"{hp.gap_distance_ft:.2f} ft"))
            self.adj_hvac_table.setItem(row, 4, QTableWidgetItem(hp.classification.upper()))
            risk_str = "RISK" if hp.risk_flag else "OK"
            item = QTableWidgetItem(risk_str)
            if hp.risk_flag:
                item.setForeground(QColor(211, 47, 47))
            self.adj_hvac_table.setItem(row, 5, item)
            has_data = True

        # Section 4: Point source proximity
        src_prox = [p for p in results.point_source_proximities if p.space_id == space_id]
        self.adj_source_table.setRowCount(len(src_prox))
        for row, sp in enumerate(src_prox):
            self.adj_source_table.setItem(row, 0, QTableWidgetItem(sp.source_name))
            self.adj_source_table.setItem(row, 1, QTableWidgetItem(sp.placement_type))
            self.adj_source_table.setItem(row, 2, QTableWidgetItem(f"{sp.gap_distance_ft:.2f} ft"))
            # Compute overall Lp from spectrum
            lp_str = "N/A"
            if sp.calculated_lp_spectrum:
                import math
                total = sum(10 ** (v / 10.0) for v in sp.calculated_lp_spectrum.values())
                if total > 0:
                    lp_str = f"{10 * math.log10(total):.1f} dB"
            self.adj_source_table.setItem(row, 3, QTableWidgetItem(lp_str))
            nc_str = f"NC-{sp.calculated_nc:.0f}" if sp.calculated_nc else "N/A"
            self.adj_source_table.setItem(row, 4, QTableWidgetItem(nc_str))
            risk_str = "RISK" if sp.risk_flag else "OK"
            item = QTableWidgetItem(risk_str)
            if sp.risk_flag:
                item.setForeground(QColor(211, 47, 47))
            self.adj_source_table.setItem(row, 5, item)
            has_data = True

        # Update status and empty state
        self.adj_status_label.setText(f"Last computed: {results.computed_at[:19]}")
        self.adj_empty_label.setVisible(not has_data)

        # Hide tables with no data
        self.adj_spaces_table.setVisible(len(same_floor) > 0)
        self.adj_floor_ceiling_table.setVisible(len(floor_ceil) > 0)
        self.adj_hvac_table.setVisible(len(hvac_prox) > 0)
        self.adj_source_table.setVisible(len(src_prox) > 0)

    def open_partition_library(self):
        """Open the partition types library dialog"""
        if not self.space or not self.space.project_id:
            QMessageBox.warning(self, "Error", "No project associated with this space.")
            return
        
        from ui.dialogs.partition_types_dialog import PartitionTypesDialog
        
        dialog = PartitionTypesDialog(self.space.project_id, self)
        dialog.partition_types_changed.connect(self.load_partitions)
        dialog.exec()
        
    def get_average_absorption_coefficient(self, material_keys):
        """Calculate average absorption coefficient for a list of materials"""
        if not material_keys:
            return 0.0
            
        total_coeff = 0.0
        valid_materials = 0
        
        all_materials = get_all_materials()
        for key in material_keys:
            material = all_materials.get(key)
            if material:
                total_coeff += material.get('absorption_coeff', material.get('nrc', 0.0))
                valid_materials += 1
                
        return total_coeff / valid_materials if valid_materials > 0 else 0.0
        
    def find_material_key_by_name(self, material_name):
        """Find material key by name (for backward compatibility)"""
        if not material_name:
            return None
            
        print(f"DEBUG: find_material_key_by_name called with: '{material_name}'")
            
        # First try exact key match
        all_materials = get_all_materials()
        if material_name in all_materials:
            print(f"DEBUG: Found exact key match: '{material_name}'")
            return material_name
            
        # Then try to find by name
        for key, material in all_materials.items():
            if material['name'].lower() == material_name.lower():
                print(f"DEBUG: Found name match: '{material_name}' -> '{key}'")
                return key
                
        # Try partial name match
        for key, material in all_materials.items():
            if material_name.lower() in material['name'].lower():
                print(f"DEBUG: Found partial name match: '{material_name}' -> '{key}'")
                return key
                
        print(f"DEBUG: No match found for: '{material_name}'")
        return None
            
    def load_space_data(self):
        """Load existing space data into the dialog"""
        if not self.space:
            return
            
        print(f"DEBUG: load_space_data - Loading data for space ID: {self.space.id}")
            
        # Load basic properties
        self.name_edit.setText(self.space.name or "")
        self.description_edit.setPlainText(self.space.description or "")
        
        # Load room type if available
        if self.space.room_type:
            # Find the index of the room type in the combo box
            for i in range(self.room_type_combo.count()):
                if self.room_type_combo.itemData(i) == self.space.room_type:
                    self.room_type_combo.setCurrentIndex(i)
                    break
        
        # Load drawing information
        if self.space.drawing:
            drawing_text = f"{self.space.drawing.name}"
            if self.space.drawing.scale_string:
                drawing_text += f" (Scale: {self.space.drawing.scale_string})"
            self.drawing_label.setText(drawing_text)
            self.drawing_label.setStyleSheet("color: #e0e0e0; font-weight: bold;")
        else:
            self.drawing_label.setText("No drawing assigned")
            self.drawing_label.setStyleSheet("color: #e74c3c; font-style: italic;")

        # Load location information
        self.update_location_display()
        
        # Load geometry — then immediately recalculate from boundary pixels
        # so that a mis-calibrated scale at draw-time doesn't persist.
        if self.space.floor_area:
            self.area_spin.setValue(self.space.floor_area)
        if self.space.ceiling_height:
            self.ceiling_height_spin.setValue(self.space.ceiling_height)
        # Load wall_area - use explicit None check since 0 is a valid (if uncommon) value
        if self.space.wall_area is not None:
            self.wall_area_spin.setValue(self.space.wall_area)
            print(f"DEBUG: Loaded wall_area = {self.space.wall_area} for space '{self.space.name}'")

        # Recalculate floor_area and wall_area from the stored boundary pixel
        # dimensions using the drawing's authoritative calibrated scale_ratio.
        # This corrects values that were stored using a default/placeholder scale.
        self._recalculate_areas_from_boundary()
            
        # Load acoustic targets
        if self.space.target_rt60:
            self.target_rt60_spin.setValue(self.space.target_rt60)
            
        # Load calculated values
        if self.space.calculated_rt60:
            self.calculated_rt60_label.setText(f"{self.space.calculated_rt60:.2f} seconds")
        if self.space.calculated_nc:
            self.calculated_nc_label.setText(f"NC {self.space.calculated_nc:.0f}")
            
        # Load materials using new multiple materials system with fallback to legacy
        print(f"DEBUG: Loading materials for space '{self.space.name}'")
        
        # Try to load from new system first
        ceiling_materials = self.space.get_ceiling_materials()
        wall_materials = self.space.get_wall_materials()
        floor_materials = self.space.get_floor_materials()
        
        print(f"DEBUG: Materials from new system:")
        print(f"  ceiling_materials: {ceiling_materials}")
        print(f"  wall_materials: {wall_materials}")
        print(f"  floor_materials: {floor_materials}")
        
        # If no materials in new system, fall back to legacy single materials
        if not ceiling_materials and self.space.ceiling_material:
            ceiling_key = self.find_material_key_by_name(self.space.ceiling_material)
            ceiling_materials = [ceiling_key] if ceiling_key else []
            print(f"DEBUG: Fallback ceiling material: {ceiling_materials}")
            
        if not wall_materials and self.space.wall_material:
            wall_key = self.find_material_key_by_name(self.space.wall_material)
            wall_materials = [wall_key] if wall_key else []
            print(f"DEBUG: Fallback wall material: {wall_materials}")
            
        if not floor_materials and self.space.floor_material:
            floor_key = self.find_material_key_by_name(self.space.floor_material)
            floor_materials = [floor_key] if floor_key else []
            print(f"DEBUG: Fallback floor material: {floor_materials}")
        
        print(f"DEBUG: Final processed materials:")
        print(f"  ceiling_materials: {ceiling_materials}")
        print(f"  wall_materials: {wall_materials}")
        print(f"  floor_materials: {floor_materials}")
        
        self.ceiling_materials.set_materials(ceiling_materials)
        self.wall_materials.set_materials(wall_materials)
        self.floor_materials.set_materials(floor_materials)
        
        # Load space identification fields
        if hasattr(self, 'room_id_edit'):
            self.room_id_edit.setText(self.space.room_id or "")
        
        if hasattr(self, 'location_combo'):
            location = self.space.location_in_project or ""
            index = self.location_combo.findText(location)
            if index >= 0:
                self.location_combo.setCurrentIndex(index)
            else:
                self.location_combo.setCurrentText(location)
        
        if hasattr(self, 'space_type_combo'):
            space_type = self.space.space_type or ""
            index = self.space_type_combo.findText(space_type)
            if index >= 0:
                self.space_type_combo.setCurrentIndex(index)
            else:
                self.space_type_combo.setCurrentText(space_type)

        # Load ceiling assembly properties for radiated noise
        if hasattr(self, 'ceiling_type_combo'):
            ceiling_type = getattr(self.space, 'ceiling_assembly_type', None) or 'mineral_fiber_lay_in'
            index = self.ceiling_type_combo.findData(ceiling_type)
            if index >= 0:
                self.ceiling_type_combo.setCurrentIndex(index)
            # Update visibility of custom/roof widgets
            self._on_ceiling_type_changed(index)

            # Load custom ceiling attenuation values if applicable
            if ceiling_type == 'custom':
                self.ceiling_attn_125.setValue(getattr(self.space, 'ceiling_attn_125', None) or 18)
                self.ceiling_attn_250.setValue(getattr(self.space, 'ceiling_attn_250', None) or 19)
                self.ceiling_attn_500.setValue(getattr(self.space, 'ceiling_attn_500', None) or 20)
                self.ceiling_attn_1000.setValue(getattr(self.space, 'ceiling_attn_1000', None) or 26)
                self.ceiling_attn_2000.setValue(getattr(self.space, 'ceiling_attn_2000', None) or 31)
                self.ceiling_attn_4000.setValue(getattr(self.space, 'ceiling_attn_4000', None) or 36)

            # Load roof STC if applicable
            if ceiling_type == 'roof_deck':
                roof_stc = getattr(self.space, 'roof_assembly_stc', None) or 35
                self.roof_stc_spin.setValue(roof_stc)

        # Calculate initial volume
        self.calculate_volume()
        self.update_calculations_preview()
        
        # Initialize RT60 plot
        self.schedule_plot_update()
        
        # Load partition assignments
        if hasattr(self, 'partitions_table'):
            self.load_partitions()
        
        # Load HVAC paths targeting this space
        if hasattr(self, 'space_paths_table'):
            self._space_refresh_paths_table()

        # Load in-space noise sources
        if hasattr(self, 'space_insource_table'):
            self._space_refresh_insource_table()
        
    def _recalculate_areas_from_boundary(self):
        """Recalculate floor_area and wall_area from raw boundary pixel data.

        The boundary stores dimensions in base-zoom PDF pixels, and the drawing
        stores the authoritative calibrated scale_ratio (pixels per foot).
        Dividing pixel dimensions by scale_ratio gives accurate real-world feet
        regardless of what scale was active when the space was first drawn.

        Updates area_spin and wall_area_spin (and schedules a DB persist) when
        a meaningful correction is detected (>1% difference from stored values).
        """
        if not self.space:
            return

        try:
            session = get_session()
            try:
                boundary = (
                    session.query(RoomBoundary)
                    .filter(RoomBoundary.space_id == self.space.id)
                    .first()
                )
                if boundary is None:
                    return

                # Fetch the drawing's authoritative scale_ratio
                drawing = session.query(Drawing).filter(Drawing.id == boundary.drawing_id).first()
                if drawing is None or not drawing.scale_ratio or drawing.scale_ratio <= 0:
                    print(
                        f"DEBUG: _recalculate_areas_from_boundary: no valid scale_ratio "
                        f"on drawing for space '{self.space.name}', skipping recalc"
                    )
                    return

                scale_ratio = drawing.scale_ratio  # pixels per foot (base zoom)

                # --- compute correct floor area ---
                polygon_pts_json = boundary.polygon_points
                if polygon_pts_json:
                    # Polygon boundary: use Shoelace formula on stored base-px points
                    try:
                        pts = json.loads(polygon_pts_json)
                        n = len(pts)
                        if n >= 3:
                            area_px2 = 0.0
                            for i in range(n):
                                j = (i + 1) % n
                                area_px2 += float(pts[i].get('x', 0)) * float(pts[j].get('y', 0))
                                area_px2 -= float(pts[j].get('x', 0)) * float(pts[i].get('y', 0))
                            area_px2 = abs(area_px2) / 2.0
                            new_floor_area = area_px2 / (scale_ratio ** 2)
                            # Perimeter from polygon points
                            perim_px = 0.0
                            for i in range(n):
                                j = (i + 1) % n
                                dx = float(pts[j].get('x', 0)) - float(pts[i].get('x', 0))
                                dy = float(pts[j].get('y', 0)) - float(pts[i].get('y', 0))
                                perim_px += math.sqrt(dx * dx + dy * dy)
                            new_perimeter = perim_px / scale_ratio
                        else:
                            return
                    except (json.JSONDecodeError, TypeError, KeyError):
                        return
                else:
                    # Rectangle boundary: simple width × height
                    w_px = boundary.width
                    h_px = boundary.height
                    if not w_px or not h_px or w_px <= 0 or h_px <= 0:
                        return
                    new_floor_area = (w_px / scale_ratio) * (h_px / scale_ratio)
                    new_perimeter = 2.0 * (w_px + h_px) / scale_ratio

                ceiling_height = self.ceiling_height_spin.value()
                new_wall_area = new_perimeter * ceiling_height if ceiling_height > 0 else 0.0

                # --- compare with what is currently displayed ---
                current_floor = self.area_spin.value()
                current_wall = self.wall_area_spin.value()

                floor_diff = (
                    abs(new_floor_area - current_floor) / current_floor
                    if current_floor > 0
                    else 1.0
                )
                wall_diff = (
                    abs(new_wall_area - current_wall) / current_wall
                    if current_wall > 0
                    else 1.0
                )

                if floor_diff > 0.01 or wall_diff > 0.01:
                    print(
                        f"DEBUG: _recalculate_areas_from_boundary: correcting areas for "
                        f"space '{self.space.name}': "
                        f"floor {current_floor:.1f}→{new_floor_area:.1f} sf, "
                        f"wall {current_wall:.1f}→{new_wall_area:.1f} sf "
                        f"(scale_ratio={scale_ratio:.4f})"
                    )
                    self.area_spin.setValue(new_floor_area)
                    self.wall_area_spin.setValue(new_wall_area)

                    # Also update the boundary's cached calculated_area
                    boundary.calculated_area = new_floor_area
                    session.commit()

                    # Persist corrected values to Space record immediately
                    self._persist_corrected_areas(new_floor_area, new_wall_area)
                else:
                    print(
                        f"DEBUG: _recalculate_areas_from_boundary: stored areas are "
                        f"within 1% of recalculated values for space '{self.space.name}', "
                        f"no correction needed"
                    )

            finally:
                session.close()

        except Exception as exc:
            print(f"DEBUG: _recalculate_areas_from_boundary error: {exc}")

    def _persist_corrected_areas(self, floor_area, wall_area):
        """Write corrected floor_area and wall_area back to the Space DB record."""
        try:
            session = get_session()
            try:
                space = session.query(Space).filter(Space.id == self.space.id).first()
                if space:
                    space.floor_area = floor_area
                    space.wall_area = wall_area
                    session.commit()
                    print(
                        f"DEBUG: _persist_corrected_areas: saved floor_area={floor_area:.1f}, "
                        f"wall_area={wall_area:.1f} for space '{self.space.name}'"
                    )
            finally:
                session.close()
        except Exception as exc:
            print(f"DEBUG: _persist_corrected_areas error: {exc}")

    def room_type_index_changed(self, index):
        """Handle room type combo box index change"""
        if index >= 0:
            room_type_key = self.room_type_combo.itemData(index)
            self.room_type_changed(room_type_key)
    
    def room_type_changed(self, room_type_key):
        """Handle room type preset change"""
        if not room_type_key or room_type_key not in ROOM_TYPE_DEFAULTS:
            return
            
        room_type = ROOM_TYPE_DEFAULTS[room_type_key]
        
        # Set target RT60
        self.target_rt60_spin.setValue(room_type['target_rt60'])
        
        # Set materials (convert to lists for new interface)
        # Use find_material_key_by_name to handle potential key mismatches
        ceiling_key = self.find_material_key_by_name(room_type['ceiling_material'])
        wall_key = self.find_material_key_by_name(room_type['wall_material'])
        floor_key = self.find_material_key_by_name(room_type['floor_material'])
        
        ceiling_materials = [ceiling_key] if ceiling_key else []
        wall_materials = [wall_key] if wall_key else []
        floor_materials = [floor_key] if floor_key else []
        
        self.ceiling_materials.set_materials(ceiling_materials)
        self.wall_materials.set_materials(wall_materials)
        self.floor_materials.set_materials(floor_materials)
        
        # Update calculations
        self.update_calculations_preview()
        
    def calculate_volume(self):
        """Calculate room volume and update surface areas"""
        floor_area = self.area_spin.value()
        height = self.ceiling_height_spin.value()
        wall_area = self.wall_area_spin.value()
        
        if floor_area > 0 and height > 0:
            volume = floor_area * height
            self.volume_label.setText(f"{volume:,.0f} cf")
            
            # Update surface areas in material widgets
            self.ceiling_materials.set_total_surface_area(floor_area)  # Ceiling area = floor area
            self.wall_materials.set_total_surface_area(wall_area)
            self.floor_materials.set_total_surface_area(floor_area)
            
            self.update_calculations_preview()
        else:
            self.volume_label.setText("Not calculated")

    def _on_ceiling_type_changed(self, index):
        """Handle ceiling type combo box change"""
        ceiling_type = self.ceiling_type_combo.currentData()

        # Show/hide custom ceiling attenuation widget
        self.custom_ceiling_widget.setVisible(ceiling_type == 'custom')

        # Show/hide roof STC widget
        self.roof_stc_widget.setVisible(ceiling_type == 'roof_deck')

    def update_calculations_preview(self):
        """Update the calculations preview in the calculations tab"""
        floor_area = self.area_spin.value()
        ceiling_area = floor_area
        wall_area = self.wall_area_spin.value()
        height = self.ceiling_height_spin.value()

        # Update areas preview
        areas_text = f"Floor Area: {floor_area:,.0f} sf\n"
        areas_text += f"Ceiling Area: {ceiling_area:,.0f} sf\n"
        areas_text += f"Wall Area: {wall_area:,.0f} sf\n"
        areas_text += f"Total Surface Area: {floor_area + ceiling_area + wall_area:,.0f} sf"
        self.areas_preview_label.setText(areas_text)

        # Use detailed materials with square footages if available
        ceiling_materials_data = self.ceiling_materials.get_materials_data()
        wall_materials_data = self.wall_materials.get_materials_data()
        floor_materials_data = self.floor_materials.get_materials_data()

        # Also keep simple lists for fallback
        ceiling_materials = [m['material_key'] for m in ceiling_materials_data] or self.ceiling_materials.get_materials()
        wall_materials = [m['material_key'] for m in wall_materials_data] or self.wall_materials.get_materials()
        floor_materials = [m['material_key'] for m in floor_materials_data] or self.floor_materials.get_materials()

        all_materials = get_all_materials()

        # Build materials text similar to summary
        materials_text = "Selected Materials:\n"
        if ceiling_materials:
            materials_text += "Ceiling:\n"
            for key in ceiling_materials:
                material = all_materials.get(key)
                if material:
                    coeff = material.get('nrc', material.get('absorption_coeff', 0))
                    materials_text += f"  • {material['name']} (α={coeff:.2f})\n"
        else:
            materials_text += "Ceiling: No materials selected\n"

        if wall_materials:
            materials_text += "Walls:\n"
            for key in wall_materials:
                material = all_materials.get(key)
                if material:
                    coeff = material.get('nrc', material.get('absorption_coeff', 0))
                    materials_text += f"  • {material['name']} (α={coeff:.2f})\n"
        else:
            materials_text += "Walls: No materials selected\n"

        if floor_materials:
            materials_text += "Floor:\n"
            for key in floor_materials:
                material = all_materials.get(key)
                if material:
                    coeff = material.get('nrc', material.get('absorption_coeff', 0))
                    materials_text += f"  • {material['name']} (α={coeff:.2f})\n"
        else:
            materials_text += "Floor: No materials selected\n"
        self.materials_preview_label.setText(materials_text)

        # Compute absorption with detailed areas when provided
        total_absorption = 0.0
        ceiling_absorption = 0.0
        wall_absorption = 0.0
        floor_absorption = 0.0

        if ceiling_materials_data:
            for m in ceiling_materials_data:
                mat = all_materials.get(m['material_key'])
                if mat:
                    coeff = mat.get('nrc', mat.get('absorption_coeff', 0))
                    ceiling_absorption += float(m.get('square_footage', 0)) * coeff
        else:
            coeff = self.get_average_absorption_coefficient(ceiling_materials)
            ceiling_absorption = ceiling_area * coeff

        if wall_materials_data:
            for m in wall_materials_data:
                mat = all_materials.get(m['material_key'])
                if mat:
                    coeff = mat.get('nrc', mat.get('absorption_coeff', 0))
                    wall_absorption += float(m.get('square_footage', 0)) * coeff
        else:
            coeff = self.get_average_absorption_coefficient(wall_materials)
            wall_absorption = wall_area * coeff

        if floor_materials_data:
            for m in floor_materials_data:
                mat = all_materials.get(m['material_key'])
                if mat:
                    coeff = mat.get('nrc', mat.get('absorption_coeff', 0))
                    floor_absorption += float(m.get('square_footage', 0)) * coeff
        else:
            coeff = self.get_average_absorption_coefficient(floor_materials)
            floor_absorption = floor_area * coeff

        total_absorption = ceiling_absorption + wall_absorption + floor_absorption

        if all([floor_area, wall_area, height]) and total_absorption > 0:
            absorption_text = f"Ceiling: {ceiling_absorption:.1f} sabins\n"
            absorption_text += f"Walls: {wall_absorption:.1f} sabins\n"
            absorption_text += f"Floor: {floor_absorption:.1f} sabins\n"
            absorption_text += f"Total Absorption: {total_absorption:.1f} sabins"
            self.absorption_preview_label.setText(absorption_text)

            # Use the engine with detailed materials to compute RT60
            volume = floor_area * height
            doors_windows_data = self.plot_container.get_doors_windows_data()
            space_data = {
                'volume': volume,
                'floor_area': floor_area,
                'ceiling_area': ceiling_area,
                'wall_area': wall_area,
                'ceiling_materials_data': ceiling_materials_data,
                'wall_materials_data': wall_materials_data,
                'floor_materials_data': floor_materials_data,
                'doors_windows': doors_windows_data,
                'include_doors_windows': True
            }
            results = self.rt60_calculator.calculate_space_rt60(space_data)
            rt60_calculated = results.get('rt60', 0)
            target_rt60 = self.target_rt60_spin.value()
            status = "✅ MEETS TARGET" if abs(rt60_calculated - target_rt60) <= 0.2 else "❌ NEEDS ADJUSTMENT"
            rt60_text = f"Volume: {volume:,.0f} cf\n"
            rt60_text += f"Total Absorption: {total_absorption:.1f} sabins\n"
            rt60_text += f"Calculated RT60: {rt60_calculated:.2f} seconds\n"
            rt60_text += f"Target RT60: {target_rt60:.1f} seconds\n"
            rt60_text += f"Status: {status}"
            self.rt60_preview_label.setText(rt60_text)
        else:
            self.rt60_preview_label.setText("Please enter room dimensions and select materials")
            self.absorption_preview_label.setText("No materials selected")
            
    def preview_calculations(self):
        """Preview the acoustic calculations"""
        self.update_calculations_preview()
        
    def save_changes(self):
        """Save changes to the space using standardized session management"""
        # Validate inputs first
        if not self.validate_space_inputs():
            return
            
        try:
            with get_hvac_session() as session:
                # Always re-query to get session-attached instance
                space = session.query(Space).filter(Space.id == self.space.id).first()
                if not space:
                    raise ValueError("Space not found in database")
                
                # Apply changes to session-attached instance
                self.apply_changes_to_space(space, session)
                
                # Update our dialog reference to the session-attached instance
                self.space = space
                
                # Verify save with fresh query
                self.verify_space_save(session, space.id)
                
                # Commit handled by context manager
            
            # Show success message
            name = self.name_edit.text().strip()
            QMessageBox.information(self, "Success", f"Space '{name}' updated successfully!")
            
            # Update calculations preview to reflect saved changes
            self.update_calculations_preview()
            
            # Emit signal to notify parent that space was updated
            self.space_updated.emit()
            
        except Exception as e:
            QMessageBox.critical(self, "Save Error", f"Failed to save changes:\n{str(e)}")
    
    def validate_space_inputs(self):
        """Validate space input fields"""
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Validation Error", "Room name is required.")
            self.name_edit.setFocus()
            return False
            
        # Get material selections
        ceiling_materials = self.ceiling_materials.get_materials()
        wall_materials = self.wall_materials.get_materials()
        floor_materials = self.floor_materials.get_materials()
        
        if not any([ceiling_materials, wall_materials, floor_materials]):
            QMessageBox.warning(self, "Validation Error", "Please select at least one material for surfaces.")
            return False
            
        return True
    
    def apply_changes_to_space(self, space, session):
        """Apply UI changes to the session-attached space instance"""
        # Get material selections
        ceiling_materials = self.ceiling_materials.get_materials()
        wall_materials = self.wall_materials.get_materials()
        floor_materials = self.floor_materials.get_materials()
        
        print(f"DEBUG: apply_changes_to_space - Current materials in widgets:")
        print(f"  ceiling_materials: {ceiling_materials}")
        print(f"  wall_materials: {wall_materials}")
        print(f"  floor_materials: {floor_materials}")
        
        # Update space properties
        space.name = self.name_edit.text().strip()
        space.description = self.description_edit.toPlainText().strip()
        space.floor_area = self.area_spin.value()
        space.ceiling_height = self.ceiling_height_spin.value()
        space.wall_area = self.wall_area_spin.value()
        space.target_rt60 = self.target_rt60_spin.value()
        
        # Save room type
        room_type_key = self.room_type_combo.currentData()
        space.room_type = room_type_key if room_type_key else None
        
        # Save space identification fields
        if hasattr(self, 'room_id_edit'):
            space.room_id = self.room_id_edit.text().strip() or None
        if hasattr(self, 'location_combo'):
            space.location_in_project = self.location_combo.currentText().strip() or None
        if hasattr(self, 'space_type_combo'):
            space.space_type = self.space_type_combo.currentText().strip() or None

        # Save ceiling assembly properties for radiated noise
        if hasattr(self, 'ceiling_type_combo'):
            ceiling_type = self.ceiling_type_combo.currentData()
            space.ceiling_assembly_type = ceiling_type

            # Save custom ceiling attenuation values
            if ceiling_type == 'custom':
                space.ceiling_attn_125 = self.ceiling_attn_125.value()
                space.ceiling_attn_250 = self.ceiling_attn_250.value()
                space.ceiling_attn_500 = self.ceiling_attn_500.value()
                space.ceiling_attn_1000 = self.ceiling_attn_1000.value()
                space.ceiling_attn_2000 = self.ceiling_attn_2000.value()
                space.ceiling_attn_4000 = self.ceiling_attn_4000.value()
            else:
                # Clear custom values when not using custom type
                space.ceiling_attn_125 = None
                space.ceiling_attn_250 = None
                space.ceiling_attn_500 = None
                space.ceiling_attn_1000 = None
                space.ceiling_attn_2000 = None
                space.ceiling_attn_4000 = None

            # Save roof STC if using roof deck type
            if ceiling_type == 'roof_deck':
                space.roof_assembly_stc = int(self.roof_stc_spin.value())
            else:
                space.roof_assembly_stc = None

        # Store multiple materials using new system
        space.set_surface_materials(SurfaceType.CEILING, ceiling_materials, session)
        space.set_surface_materials(SurfaceType.WALL, wall_materials, session)
        space.set_surface_materials(SurfaceType.FLOOR, floor_materials, session)
        
        # Update legacy fields for backward compatibility (use first material)
        space.ceiling_material = ceiling_materials[0] if ceiling_materials else None
        space.wall_material = wall_materials[0] if wall_materials else None
        space.floor_material = floor_materials[0] if floor_materials else None
        
        # Recalculate volume
        space.calculate_volume()
        
        print(f"DEBUG: apply_changes_to_space - Applied changes to space ID: {space.id}")
    
    def verify_space_save(self, session, space_id):
        """Verify that space changes were actually persisted"""
        fresh_space = session.query(Space).filter(Space.id == space_id).first()
        if not fresh_space:
            raise ValueError("Space verification failed: space not found after save")
            
        print(f"DEBUG: verify_space_save - Fresh query verification:")
        print(f"  fresh_space name: {fresh_space.name}")
        print(f"  fresh_space ceiling materials: {fresh_space.get_ceiling_materials()}")
        print(f"  fresh_space wall materials: {fresh_space.get_wall_materials()}")
        print(f"  fresh_space floor materials: {fresh_space.get_floor_materials()}")
        
        return True
            
    def save_and_close(self):
        """Save changes and close the dialog"""
        # First save the changes
        self.save_changes()
        
        # Then close the dialog
        self.accept()
    
    def schedule_plot_update(self):
        """Schedule a plot update with debouncing"""
        self.plot_update_timer.start(300)  # 300ms delay to debounce rapid changes
    
    def update_rt60_plot(self):
        """Update the RT60 plot with current space data"""
        try:
            floor_area = self.area_spin.value()
            height = self.ceiling_height_spin.value()
            volume = floor_area * height
            
            if volume <= 0:
                self.plot_container.clear_rt60_data()
                return
            
            ceiling_materials_data = self.ceiling_materials.get_materials_data()
            wall_materials_data = self.wall_materials.get_materials_data()
            floor_materials_data = self.floor_materials.get_materials_data()
            
            ceiling_materials = [m['material_key'] for m in ceiling_materials_data]
            wall_materials = [m['material_key'] for m in wall_materials_data]  
            floor_materials = [m['material_key'] for m in floor_materials_data]
            
            areas = {
                'ceiling_area': floor_area,
                'wall_area': self.wall_area_spin.value(),
                'floor_area': floor_area
            }
            
            if hasattr(self.plot_container, 'update_materials_data_detailed'):
                self.plot_container.update_materials_data_detailed(
                    ceiling_materials, wall_materials, floor_materials, areas,
                    ceiling_materials_data, wall_materials_data, floor_materials_data
                )
            else:
                self.plot_container.update_materials_data(
                    ceiling_materials, wall_materials, floor_materials, areas
                )
            
            doors_windows_data = self.plot_container.get_doors_windows_data()
            
            if not any([ceiling_materials_data, wall_materials_data, floor_materials_data, doors_windows_data]):
                self.plot_container.update_volume(volume)
                self.plot_container.update_rt60_data({})
                return
            
            space_data = {
                'volume': volume,
                'floor_area': floor_area,
                'ceiling_area': floor_area,
                'wall_area': self.wall_area_spin.value(),
                'ceiling_materials_data': ceiling_materials_data,
                'wall_materials_data': wall_materials_data,
                'floor_materials_data': floor_materials_data,
                'doors_windows': doors_windows_data,
                'include_doors_windows': True,
                'ceiling_materials': ceiling_materials,
                'wall_materials': wall_materials,
                'floor_materials': floor_materials,
            }
            
            results = self.rt60_calculator.calculate_rt60_frequency_response(space_data)
            rt60_by_freq = results.get('rt60_by_frequency', {})
            
            # Use batched update to avoid double-drawing the plot
            self.plot_container.set_volume_and_rt60(volume, rt60_by_freq)
            
        except Exception as e:
            import traceback
            print(f"Error updating RT60 plot: {e}")
            print(traceback.format_exc())
            self.plot_container.clear_rt60_data()
        
                
    def get_updated_space_data(self):
        """Get the updated space data as a dictionary for external use"""
        return {
            'id': self.space.id,
            'name': self.space.name,
            'ceiling_material': self.space.ceiling_material,
            'wall_material': self.space.wall_material,
            'floor_material': self.space.floor_material,
            'description': self.space.description
        }
    
    def show_advanced_material_search(self):
        """Show advanced material search dialog"""
        # Get current space data for analysis
        space_data = self.get_space_data_for_search()
        
        # Show material search dialog
        search_dialog = MaterialSearchDialog(self, space_data)
        search_dialog.material_applied.connect(self.apply_searched_material)
        search_dialog.exec()
    
    def apply_searched_material(self, material, surface_type):
        """Apply material selected from advanced search"""
        material_key = material.get('key', '')
        
        if surface_type == 'ceiling':
            # Add material to ceiling materials list
            self.ceiling_materials.add_material(material_key)
        elif surface_type == 'wall':
            # Add material to wall materials list
            self.wall_materials.add_material(material_key)
        elif surface_type == 'floor':
            # Add material to floor materials list
            self.floor_materials.add_material(material_key)
        
        # Update calculations and plot
        self.update_calculations_preview()
        self.schedule_plot_update()
        
        # Show confirmation message
        QMessageBox.information(
            self, 
            "Material Applied",
            f"Applied {material.get('name', 'Unknown')} to {surface_type} surface."
        )
    
    def get_space_data_for_search(self):
        """Get the current space data for material search analysis"""
        # Calculate volume
        floor_area = self.area_spin.value()
        height = self.ceiling_height_spin.value()
        volume = floor_area * height

        # Calculate wall area
        wall_area = self.wall_area_spin.value()

        # Get current materials data
        ceiling_materials_data = self.ceiling_materials.get_materials_data()
        wall_materials_data = self.wall_materials.get_materials_data()
        floor_materials_data = self.floor_materials.get_materials_data()

        # Extract material keys for backward compatibility
        ceiling_materials = [m['material_key'] for m in ceiling_materials_data]
        wall_materials = [m['material_key'] for m in wall_materials_data]
        floor_materials = [m['material_key'] for m in floor_materials_data]

        return {
            'name': self.name_edit.text().strip(),
            'description': self.description_edit.toPlainText().strip(),
            'floor_area': floor_area,
            'ceiling_height': height,
            'volume': volume,
            'wall_area': wall_area,
            'target_rt60': self.target_rt60_spin.value(),
            'ceiling_materials': ceiling_materials,
            'wall_materials': wall_materials,
            'floor_materials': floor_materials,
            'ceiling_materials_data': ceiling_materials_data,
            'wall_materials_data': wall_materials_data,
            'floor_materials_data': floor_materials_data
        }

    def update_location_display(self):
        """Update the location label with current location bookmarks"""
        if not self.space:
            return

        try:
            locations = self.space.get_drawing_locations()

            if not locations:
                location_text = self.space.get_primary_location_label()
                self.location_label.setText(location_text)
                self.location_label.setStyleSheet("color: #999; font-style: italic;")
                self.location_label.setCursor(Qt.ArrowCursor)
            else:
                first_loc = locations[0]
                location_text = first_loc.get_location_label()

                if len(locations) > 1:
                    location_text += f" (+{len(locations) - 1} more — click to navigate)"
                else:
                    location_text += "  (click to navigate)"

                self.location_label.setText(location_text)
                self.location_label.setStyleSheet(
                    "color: #90CAF9; font-weight: bold; text-decoration: underline;"
                )
                self.location_label.setCursor(Qt.PointingHandCursor)

        except Exception as e:
            print(f"Error updating location display: {e}")
            self.location_label.setText("Error loading locations")
            self.location_label.setStyleSheet("color: #e74c3c; font-style: italic;")

    def _on_location_label_clicked(self, event):
        """Handle click on the location label — navigate directly if single location."""
        if not self.space:
            return
        try:
            locations = self.space.get_drawing_locations()
            if not locations:
                return
            if len(locations) == 1:
                self._navigate_to_location(locations[0])
            else:
                self.show_all_locations()
        except Exception as e:
            print(f"Error handling location click: {e}")

    def _navigate_to_location(self, loc):
        """Call navigate_to_location on the parent DrawingInterface."""
        from ui.drawing_interface import DrawingInterface
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QTimer

        # 1. Try the Qt parent chain first (dialog opened from DrawingInterface)
        parent = self.parent()
        while parent is not None:
            if isinstance(parent, DrawingInterface):
                parent.navigate_to_location(
                    loc.drawing_id, loc.page_number or 1, loc.center_x, loc.center_y,
                )
                return
            parent = parent.parent()

        # 2. Scan all open top-level windows for a matching DrawingInterface
        for widget in QApplication.topLevelWidgets():
            if (isinstance(widget, DrawingInterface)
                    and widget.drawing
                    and widget.drawing.id == loc.drawing_id):
                widget.navigate_to_location(
                    loc.drawing_id, loc.page_number or 1, loc.center_x, loc.center_y,
                )
                return

        # 3. No DrawingInterface open for this drawing — create one
        project_id = self._resolve_project_id()
        if project_id is None or loc.drawing_id is None:
            return
        new_iface = DrawingInterface(loc.drawing_id, project_id)
        _page = loc.page_number or 1
        _cx, _cy = loc.center_x, loc.center_y
        QTimer.singleShot(300, lambda: new_iface._jump_to_page_and_center(_page, _cx, _cy))
        new_iface.show()

    def _resolve_project_id(self):
        """Return the project_id for the current space, checking space.drawing then parent chain."""
        from ui.project_dashboard import ProjectDashboard
        # Prefer getting project_id from the space's drawing relationship
        try:
            if self.space and self.space.drawing and self.space.drawing.project_id:
                return self.space.drawing.project_id
        except Exception:
            pass
        # Fallback: walk parent chain for ProjectDashboard
        p = self.parent()
        while p is not None:
            if isinstance(p, ProjectDashboard):
                return p.project_id
            p = p.parent()
        return None

    def show_all_locations(self):
        """Show a picker dialog listing all location bookmarks with Navigate buttons."""
        if not self.space:
            return

        try:
            locations = self.space.get_drawing_locations()

            if not locations:
                QMessageBox.information(
                    self,
                    "No Locations",
                    f"No location bookmarks found for '{self.space.name}'.\n\n"
                    "Location bookmarks are created automatically when:\n"
                    "• Drawing room boundaries\n"
                    "• Syncing locations from the Locations tab"
                )
                return

            self._show_location_picker(locations)

        except Exception as e:
            QMessageBox.warning(self, "Error", f"Failed to load locations:\n{e}")

    def _show_location_picker(self, locations):
        """Display a compact dialog listing locations with per-row Navigate buttons."""
        picker = QDialog(self)
        picker.setWindowTitle(f"Locations — {self.space.name}")
        picker.setMinimumWidth(480)

        outer_layout = QVBoxLayout(picker)
        outer_layout.setSpacing(8)

        header = QLabel(f"<b>{len(locations)} location(s) for '{self.space.name}'</b>")
        outer_layout.addWidget(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setMaximumHeight(320)
        container = QWidget()
        grid = QGridLayout(container)
        grid.setSpacing(6)
        grid.setContentsMargins(4, 4, 4, 4)

        for row, loc in enumerate(locations):
            label_text = loc.get_location_label()
            if loc.page_number:
                label_text += f"  |  Page {loc.page_number}"
            if loc.center_x is not None and loc.center_y is not None:
                label_text += f"  ({loc.center_x:.0f}, {loc.center_y:.0f})"

            lbl = QLabel(label_text)
            lbl.setStyleSheet("color: #e0e0e0;")
            lbl.setWordWrap(True)
            grid.addWidget(lbl, row, 0)

            nav_btn = QPushButton("Navigate")
            nav_btn.setFixedWidth(80)
            nav_btn.setStyleSheet(
                "QPushButton { background-color: #1565C0; color: white; border-radius: 4px; }"
                "QPushButton:hover { background-color: #1976D2; }"
            )

            def _make_handler(location, dialog):
                def _handler():
                    self._navigate_to_location(location)
                    dialog.accept()
                return _handler

            nav_btn.clicked.connect(_make_handler(loc, picker))
            grid.addWidget(nav_btn, row, 1)

        grid.setColumnStretch(0, 1)
        scroll.setWidget(container)
        outer_layout.addWidget(scroll)

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(picker.reject)
        outer_layout.addWidget(close_btn, alignment=Qt.AlignRight)

        picker.exec()