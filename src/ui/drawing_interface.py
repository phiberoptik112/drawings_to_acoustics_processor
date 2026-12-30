"""
Drawing Interface - PDF viewer with drawing overlay tools
"""

import os
import logging
from typing import Optional

logger = logging.getLogger(__name__)
from PySide6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, 
                             QToolBar, QButtonGroup, QPushButton, 
                             QLabel, QComboBox, QLineEdit, QGroupBox, 
                             QListWidget, QListWidgetItem, QMessageBox, QFileDialog, QSplitter,
                             QFrame, QSpinBox, QDialog, QCheckBox, QMenu, QToolButton)
from PySide6.QtCore import Qt, QSize, Signal, QTimer
from PySide6.QtGui import QIcon, QFont, QAction, QActionGroup, QPainter, QPixmap

from models import get_session, Drawing, Project, Space, RoomBoundary, DrawingElementManager
from drawing import PDFViewer, DrawingOverlay, ScaleManager, ToolType
from drawing.component_glyphs import draw_component_glyph
from ui.dialogs.scale_dialog import ScaleDialog
from ui.dialogs.room_properties import RoomPropertiesDialog
from ui.dialogs.hvac_path_dialog import HVACPathDialog
from ui.dialogs.hvac_component_dialog import HVACComponentDialog
from ui.dialogs.hvac_segment_dialog import HVACSegmentDialog
from ui.dialogs.space_edit_dialog import SpaceEditDialog
from data.components import STANDARD_COMPONENTS
from data.excel_exporter import ExcelExporter, ExportOptions, EXCEL_EXPORT_AVAILABLE
from calculations import RT60Calculator, NoiseCalculator, HVACPathCalculator
from help import HelpMixin
from utils.settings_manager import get_settings_manager
from ui.widgets.path_analysis_panel import PathAnalysisPanel
from ui.widgets.drawing_spaces_panel import DrawingSpacesPanel


# Not a ToolType: the marker is one picked point, handled by this window
NOISE_SOURCE_TOOL = "noise_source"

# Display name, on-canvas hint and badge colour for each drawing tool
TOOL_DISPLAY = {
    ToolType.SELECT: ("Select / Edit",
                      "Click to select \u00b7 drag to move \u00b7 double-click to edit \u00b7 drag empty space to box-select",
                      "#455A64"),
    ToolType.RECTANGLE: ("Rectangle (Space)", "Drag to outline a room", "#1565C0"),
    ToolType.POLYGON: ("Polygon (Space)",
                       "Click each corner \u00b7 click the first point or double-click to close \u00b7 Esc cancels",
                       "#1565C0"),
    ToolType.COMPONENT: ("Component", "Click once to place equipment \u00b7 change the type from the toolbar arrow \u00b7 D draws ducts", "#E65100"),
    ToolType.SEGMENT: ("Duct",
                       "Press on a component and drag to another \u00b7 green = will connect, red = loose end \u00b7 C places equipment",
                       "#2E7D32"),
    ToolType.MEASURE: ("Measure", "Drag between two points", "#AD1457"),
    NOISE_SOURCE_TOOL: ("Noise Source", "Click once to place a noise source marker \u00b7 Esc cancels", "#6A1B9A"),
}


class DrawingInterface(HelpMixin, QMainWindow):
    """Drawing interface for PDF viewing and drawing tools"""
    
    # Signals
    finished = Signal()
    paths_updated = Signal()
    
    def __init__(self, drawing_id, project_id):
        super().__init__()
        self.drawing_id = drawing_id
        self.project_id = project_id
        self.drawing = None
        self.project = None
        
        # Components
        self.pdf_viewer = None
        self.drawing_overlay = None
        self.scale_manager = ScaleManager()
        self.rt60_calculator = RT60Calculator()
        self.noise_calculator = NoiseCalculator()
        self.hvac_path_calculator = HVACPathCalculator()
        self.element_manager = DrawingElementManager(get_session)
        
        # Calibration mode flag
        self._calibration_mode = False
        
        # Selected element for context operations
        self.selected_rectangle = None
        self.selected_hvac_element = None
        
        # Current page tracking
        self.current_page_number = 1
        
        # Path visibility tracking
        self.visible_paths = set()  # Set of path IDs that are currently visible
        
        # Space visibility tracking
        self.visible_spaces = set()  # Set of space IDs that are currently visible
        self.space_edit_dialogs = []  # Track open space edit dialogs
        
        # Path editing mode tracking
        # None = creating new path, int = editing existing path with that ID
        self.editing_path_id = None
        self.editing_path_name = None  # Cache the name for display
        
        # Initialize base scale ratio for zoom adjustments
        self._base_scale_ratio = 1.0
        
        # Noise source marker placement mode
        self._noise_source_marker_mode = False
        # Puts the usual badge text back after a hint
        self._tool_hint_timer = QTimer(self)
        self._tool_hint_timer.setSingleShot(True)
        self._tool_hint_timer.timeout.connect(self._update_tool_badge)
        
        # Adjacency engine (lazy-init on first use)
        self._adjacency_engine = None
        
        self.load_drawing_data()
        self.init_ui()
        self.setup_connections()
        
        if self.drawing and self.drawing.file_path:
            self.load_pdf()
            
        # Load saved paths and spaces
        self.load_saved_paths()
        self.load_saved_spaces()
            
    def load_drawing_data(self):
        """Load drawing and project data from database"""
        try:
            session = get_session()
            self.drawing = session.query(Drawing).filter(Drawing.id == self.drawing_id).first()
            self.project = session.query(Project).filter(Project.id == self.project_id).first()
            session.close()
            
            if not self.drawing:
                raise Exception(f"Drawing with ID {self.drawing_id} not found")
                
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to load drawing:\n{str(e)}")
            self.close()
            
    def init_ui(self):
        """Initialize the user interface"""
        title = f"Drawing: {self.drawing.name}" if self.drawing else "Drawing Interface"
        self.setWindowTitle(title)
        self.setGeometry(100, 100, 1400, 900)
        
        # Create menu bar
        self.create_menu_bar()
        
        # Create toolbar
        self.create_toolbar()
        
        # Create central widget with splitter
        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        
        main_layout = QHBoxLayout()
        
        # Create splitter
        self.main_splitter = QSplitter(Qt.Horizontal)
        
        # Left panel - tools and properties
        left_panel = self.create_left_panel()
        self.main_splitter.addWidget(left_panel)
        
        # Center panel - PDF viewer with overlay
        center_panel = self.create_center_panel()
        self.main_splitter.addWidget(center_panel)
        
        # Analysis panel - path calculation view (collapsible)
        self.analysis_panel = PathAnalysisPanel(project_id=self.project_id)
        self.main_splitter.addWidget(self.analysis_panel)

        # Drawing spaces panel - spaces on current drawing by page (collapsible)
        self.spaces_panel = DrawingSpacesPanel(drawing_id=self.drawing_id)
        self.main_splitter.addWidget(self.spaces_panel)
        
        # Help panel - collapsible right side
        self.help_panel = self.setup_help_panel("drawing_interface")
        self.main_splitter.addWidget(self.help_panel)
        
        # Apply auto-hide setting for help panel
        if get_settings_manager().get_help_panel_auto_hide():
            self.help_panel.collapse()
        
        # Set splitter proportions: tools, drawing, analysis, spaces, help
        self.main_splitter.setSizes([280, 600, 320, 260, 280])

        if hasattr(self, 'spaces_panel') and self.spaces_panel:
            self.spaces_panel.set_current_page(self.current_page_number)
        
        main_layout.addWidget(self.main_splitter)
        central_widget.setLayout(main_layout)
        
        # Create status bar
        self.status_bar = self.statusBar()
        self.update_status_bar()

        self._sync_component_action()
        # Open in Select mode so a stray drag never starts drawing a room
        self.set_drawing_tool(ToolType.SELECT)
        
    def create_menu_bar(self):
        """Create the menu bar"""
        menubar = self.menuBar()
        
        # File menu
        file_menu = menubar.addMenu('File')
        file_menu.addAction('Open PDF', self.open_pdf)
        file_menu.addAction('Save Drawing', self.save_drawing)
        file_menu.addSeparator()
        file_menu.addAction('Export Elements', self.export_elements)
        if EXCEL_EXPORT_AVAILABLE:
            file_menu.addAction('Export to Excel', self.export_to_excel)
        file_menu.addSeparator()
        file_menu.addAction('Close', self.close)
        
        # Edit menu
        edit_menu = menubar.addMenu('Edit')
        edit_menu.addAction('Clear Unsaved', self.clear_unsaved_elements)
        edit_menu.addAction('Clear Measurements', self.clear_measurements)
        edit_menu.addSeparator()
        edit_menu.addAction('🧹 Clean Up Orphaned Polygons', self.cleanup_orphaned_polygons_manual)
        
        # View menu
        view_menu = menubar.addMenu('View')
        view_menu.addAction('Fit Width', self.fit_width)
        view_menu.addAction('Fit Page', self.fit_page)
        view_menu.addAction('Zoom 100%', lambda: self.pdf_viewer.set_zoom(1.0) if self.pdf_viewer else None)
        view_menu.addSeparator()
        view_menu.addAction('Toggle Grid', self.toggle_grid)
        view_menu.addAction('Toggle Measurements', self.toggle_measurements)
        view_menu.addSeparator()
        view_menu.addAction('📊 Toggle Analysis Panel', self.toggle_analysis_panel)
        view_menu.addAction('📍 Toggle Spaces Panel', self.toggle_spaces_panel)
        
        # Tools menu
        tools_menu = menubar.addMenu('Tools')
        tools_menu.addAction('📏 Calibrate Scale...', self.calibrate_scale)
        tools_menu.addAction('Set Scale from Ratio...', self.set_scale)
        tools_menu.addSeparator()
        tools_menu.addAction('Create Path from All Elements...', self.create_hvac_path_from_drawing)
        tools_menu.addAction('Analyze HVAC Path', self.analyze_hvac_path)
        tools_menu.addAction('Calculate All Paths', self.calculate_all_hvac_paths)
        tools_menu.addSeparator()
        tools_menu.addAction('NC Compliance Analysis', self.analyze_nc_compliance)
        
        # Help menu
        help_menu = menubar.addMenu('Help')
        help_menu.addAction('Toggle Help Panel (F1)', self._toggle_help_panel)
        
    def create_toolbar(self):
        """Create the main toolbar"""
        toolbar = QToolBar()
        toolbar.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.addToolBar(toolbar)
        
        # Tool selection buttons
        # Exclusive action group: exactly one tool is checked, and checking an
        # action from code does not emit `triggered` (no feedback loops)
        self.tool_group = QActionGroup(self)
        self.tool_group.setExclusive(True)
        
        def add_tool(tool_type, text, shortcut, tip, slot=None):
            action = QAction(text, self)
            action.setCheckable(True)
            action.setShortcut(shortcut)
            action.setToolTip(f"{tip}  [{shortcut}]")
            action.triggered.connect(slot or (lambda: self.set_drawing_tool(tool_type)))
            toolbar.addAction(action)
            self.tool_group.addAction(action)
            # The checked button takes the color of the on-canvas badge
            color = TOOL_DISPLAY[tool_type][2]
            toolbar.widgetForAction(action).setStyleSheet(
                f"QToolButton:checked {{ background-color: {color}; color: white;"
                f" border-radius: 4px; }}"
                "QToolButton { padding: 4px 6px; }"
                "QToolButton[popupMode=\"1\"] { padding-right: 20px; }"  # room for the arrow
                "QToolButton::menu-button { width: 16px; }")
            return action

        edit_action = add_tool(ToolType.SELECT, '✏️ Select/Edit', 'V',
                               "Select, move and edit existing elements (double-click to edit)")
        edit_action.setChecked(True)
        toolbar.addSeparator()

        # HVAC: equipment first, then the ducts that connect it
        comp_action = add_tool(ToolType.COMPONENT, 'Component', 'C',
                               "Place equipment such as an AHU, VAV or diffuser with one click. "
                               "The arrow picks the type.")
        self.component_menu = QMenu(self)
        self.component_type_group = QActionGroup(self)
        for index, (key, comp) in enumerate(STANDARD_COMPONENTS.items()):
            type_action = self.component_menu.addAction(self._component_icon(key), comp['name'])
            type_action.setCheckable(True)
            type_action.setData(key)
            type_action.triggered.connect(lambda _=False, i=index: self._arm_component(i))
            self.component_type_group.addAction(type_action)
        comp_button = toolbar.widgetForAction(comp_action)
        comp_button.setMenu(self.component_menu)
        comp_button.setPopupMode(QToolButton.MenuButtonPopup)
        seg_action = add_tool(ToolType.SEGMENT, '━ Duct', 'D',
                              "Draw a duct run: drag from one component to another")
        toolbar.addSeparator()

        rect_action = add_tool(ToolType.RECTANGLE, '🔲 Room', 'R',
                               "Drag to outline a room (opens Space properties)")
        poly_action = add_tool(ToolType.POLYGON, '🔷 Room (polygon)', 'P',
                               "Click corners to outline an irregular room")
        toolbar.addSeparator()

        measure_action = add_tool(ToolType.MEASURE, '📏 Measure', 'M',
                                  "Measure a distance on the drawing")
        self._noise_source_action = add_tool(
            NOISE_SOURCE_TOOL, '🔊 Noise Src', 'N', "Click to place a noise source marker",
            slot=lambda: self.set_noise_source_marker_mode(True))

        # Keep references so programmatic tool changes update the toolbar
        self.tool_actions = {
            ToolType.RECTANGLE: rect_action,
            ToolType.COMPONENT: comp_action,
            ToolType.SEGMENT: seg_action,
            ToolType.POLYGON: poly_action,
            ToolType.SELECT: edit_action,
            ToolType.MEASURE: measure_action,
        }

        toolbar.addSeparator()
        
        # Quick actions
        toolbar.addAction('💾 Save', self.save_drawing)
        # Clear only unsaved/transient elements so saved path visuals persist
        toolbar.addAction('🗑️ Clear', self.clear_unsaved_elements)
        
    def create_left_panel(self):
        """Create the left panel with tools and properties"""
        panel = QWidget()
        panel.setMaximumWidth(300)
        layout = QVBoxLayout()
        
        # Drawing mode group
        mode_group = QGroupBox("Drawing Mode")
        mode_layout = QVBoxLayout()
        
        self.mode_label = QLabel("Current Tool: Select / Edit")
        self.mode_label.setFont(QFont("Arial", 10, QFont.Bold))
        mode_layout.addWidget(self.mode_label)
        
        mode_group.setLayout(mode_layout)
        layout.addWidget(mode_group)
        
        # Component selection (for component tool)
        self.component_group = QGroupBox("Component Type")
        comp_layout = QVBoxLayout()
        
        self.component_combo = QComboBox()
        for key, comp in STANDARD_COMPONENTS.items():
            self.component_combo.addItem(f"{comp['name']} ({key})", key)
        self.component_combo.currentIndexChanged.connect(self.component_index_changed)
        comp_layout.addWidget(self.component_combo)
        
        self.component_group.setLayout(comp_layout)
        self.component_group.setVisible(False)  # shown only for the Component tool
        layout.addWidget(self.component_group)
        
        # Scale information
        scale_group = QGroupBox("Scale Information")
        scale_layout = QVBoxLayout()
        
        self.scale_label = QLabel("Scale: Not set")
        scale_layout.addWidget(self.scale_label)
        
        scale_btn_layout = QHBoxLayout()
        
        # Primary action - calibrate by drawing a reference line
        self.calibrate_btn = QPushButton("📏 Calibrate Scale")
        self.calibrate_btn.clicked.connect(self.calibrate_scale)
        self.calibrate_btn.setToolTip("Draw a reference line and enter its real-world length")
        
        # Secondary action - set from known scale string
        self.set_scale_btn = QPushButton("Set Scale...")
        self.set_scale_btn.clicked.connect(self.set_scale)
        self.set_scale_btn.setToolTip("Set scale from a known scale ratio (e.g., 1/4\"=1'0\")")

        scale_btn_layout.addWidget(self.calibrate_btn)
        scale_btn_layout.addWidget(self.set_scale_btn)
        scale_layout.addLayout(scale_btn_layout)
        
        scale_group.setLayout(scale_layout)
        layout.addWidget(scale_group)
        
        # Saved Spaces section
        spaces_group = QGroupBox("Saved Spaces")
        spaces_layout = QVBoxLayout()
        
        # Spaces summary
        self.spaces_summary_label = QLabel("No spaces saved")
        spaces_layout.addWidget(self.spaces_summary_label)
        
        # Spaces list
        self.spaces_list = QListWidget()
        self.spaces_list.setMaximumHeight(120)  # Limit height to save space
        self.spaces_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.spaces_list.customContextMenuRequested.connect(self.show_space_context_menu)
        self.spaces_list.itemDoubleClicked.connect(self.open_space_editor_from_item)
        spaces_layout.addWidget(self.spaces_list)
        
        # Space actions
        space_actions_layout = QHBoxLayout()
        
        self.refresh_spaces_btn = QPushButton("🔄 Refresh")
        self.refresh_spaces_btn.clicked.connect(self.load_saved_spaces)
        self.refresh_spaces_btn.setToolTip("Refresh saved spaces list")
        
        space_actions_layout.addWidget(self.refresh_spaces_btn)
        space_actions_layout.addStretch()
        
        spaces_layout.addLayout(space_actions_layout)
        spaces_group.setLayout(spaces_layout)
        layout.addWidget(spaces_group)
        
        # Path Element list
        elements_group = QGroupBox("Path Element List")
        elements_layout = QVBoxLayout()
        
        # Mode indicator label
        self.path_mode_label = QLabel("Mode: Creating New Path")
        self.path_mode_label.setStyleSheet("font-weight: bold; color: #2196F3; padding: 2px;")
        elements_layout.addWidget(self.path_mode_label)
        
        self.elements_list = QListWidget()
        self.elements_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.elements_list.customContextMenuRequested.connect(self.show_element_context_menu)
        elements_layout.addWidget(self.elements_list)
        
        # Element actions
        element_actions_layout = QHBoxLayout()
        
        self.create_room_btn = QPushButton("🏠 New Space")
        self.create_room_btn.clicked.connect(self.create_room_from_selected)
        self.create_room_btn.setEnabled(False)
        self.create_room_btn.setToolTip("Convert selected rectangle to a space with acoustic properties")
        
        self.create_path_btn = QPushButton("🔀 Path from Selected…")
        self.create_path_btn.clicked.connect(self.create_path_from_selected)
        self.create_path_btn.setEnabled(False)
        self.create_path_btn.setToolTip(
            "Select a component or segment in this list, then save the run it is connected to as an HVAC path")
        
        self.delete_element_btn = QPushButton("Delete")
        self.delete_element_btn.clicked.connect(self.delete_selected_element)
        self.delete_element_btn.setEnabled(False)
        
        element_actions_layout.addWidget(self.create_room_btn)
        element_actions_layout.addWidget(self.create_path_btn)
        element_actions_layout.addWidget(self.delete_element_btn)
        
        elements_layout.addLayout(element_actions_layout)
        elements_group.setLayout(elements_layout)
        self.elements_group = elements_group  # Store reference for dynamic title updates
        layout.addWidget(elements_group)
        
        # Saved Paths section
        paths_group = QGroupBox("Saved Paths")
        paths_layout = QVBoxLayout()
        
        # Paths summary
        self.paths_summary_label = QLabel("No paths saved")
        paths_layout.addWidget(self.paths_summary_label)
        
        # Paths list with checkboxes
        self.paths_list = QListWidget()
        self.paths_list.setMaximumHeight(120)  # Limit height to save space
        self.paths_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.paths_list.customContextMenuRequested.connect(self.show_path_context_menu)
        paths_layout.addWidget(self.paths_list)
        
        # Path mode toggle
        self.path_only_mode = QCheckBox("Show only visible paths")
        self.path_only_mode.setToolTip("Hide all drawing elements except those belonging to visible paths")
        self.path_only_mode.stateChanged.connect(self.toggle_path_only_mode)
        paths_layout.addWidget(self.path_only_mode)
        
        # Path actions
        path_actions_layout = QHBoxLayout()
        
        self.refresh_paths_btn = QPushButton("🔄 Refresh")
        self.refresh_paths_btn.clicked.connect(self.load_saved_paths)
        self.refresh_paths_btn.setToolTip("Refresh saved paths list")
        
        self.show_all_paths_btn = QPushButton("👁️ Show All")
        self.show_all_paths_btn.clicked.connect(self.show_all_paths)
        self.show_all_paths_btn.setToolTip("Show all paths on drawing")
        
        self.hide_all_paths_btn = QPushButton("👁️‍🗨️ Hide All")
        self.hide_all_paths_btn.clicked.connect(self.hide_all_paths)
        self.hide_all_paths_btn.setToolTip("Hide all paths from drawing")
        
        path_actions_layout.addWidget(self.refresh_paths_btn)
        path_actions_layout.addWidget(self.show_all_paths_btn)
        path_actions_layout.addWidget(self.hide_all_paths_btn)
        
        # New Path button - clears selection and enters new path creation mode
        path_actions_layout2 = QHBoxLayout()
        
        self.new_path_btn = QPushButton("➕ Start New Path")
        self.new_path_btn.clicked.connect(self.enter_new_path_mode)
        self.new_path_btn.setToolTip(
            "Stop editing any saved path and start a fresh one (clears unsaved drawing elements)")
        self.new_path_btn.setStyleSheet("font-weight: bold;")
        
        path_actions_layout2.addWidget(self.new_path_btn)
        path_actions_layout2.addStretch()
        
        paths_layout.addLayout(path_actions_layout)
        paths_layout.addLayout(path_actions_layout2)
        paths_group.setLayout(paths_layout)
        layout.addWidget(paths_group)
        
        layout.addStretch()
        panel.setLayout(layout)
        
        return panel
        
    def create_center_panel(self):
        """Create the center panel with PDF viewer and overlay"""
        panel = QWidget()
        layout = QVBoxLayout()

        # Floor label banner at the top of the drawing canvas
        self.floor_label_banner = QWidget()
        banner_layout = QHBoxLayout()
        banner_layout.setContentsMargins(8, 4, 8, 4)
        self.floor_label_icon = QLabel("Floor:")
        self.floor_label_icon.setStyleSheet("font-weight: bold; color: #1565c0;")
        banner_layout.addWidget(self.floor_label_icon)
        self.floor_label_display = QPushButton("No floor assigned")
        self.floor_label_display.setFlat(True)
        self.floor_label_display.setStyleSheet("""
            QPushButton { color: #1565c0; text-decoration: underline; border: none; padding: 2px 4px; }
            QPushButton:hover { background-color: #e3f2fd; border-radius: 3px; }
        """)
        self.floor_label_display.setToolTip("Click to assign floor level for this page")
        self.floor_label_display.clicked.connect(self.assign_floor_label)
        banner_layout.addWidget(self.floor_label_display)
        banner_layout.addStretch()
        self.floor_label_banner.setLayout(banner_layout)
        self.floor_label_banner.setStyleSheet("background-color: #fff9c4; border-bottom: 1px solid #f9a825;")
        layout.addWidget(self.floor_label_banner)

        # PDF viewer
        self.pdf_viewer = PDFViewer()

        # Drawing overlay
        self.drawing_overlay = DrawingOverlay()
        self.drawing_overlay.set_scale_manager(self.scale_manager)
        self.drawing_overlay.current_page = self.current_page_number  # Initialize page

        # Stack overlay on top of PDF viewer
        # Create a container widget
        viewer_container = QWidget()
        viewer_layout = QVBoxLayout()
        viewer_layout.setContentsMargins(0, 0, 0, 0)

        viewer_layout.addWidget(self.pdf_viewer)
        viewer_container.setLayout(viewer_layout)

        # Position overlay on top
        self.drawing_overlay.setParent(self.pdf_viewer.pdf_label)
        self.pdf_viewer.add_navigation_source(self.drawing_overlay)

        # Active-tool badge pinned to the top-left of the visible drawing area.
        # It is a child of the scroll viewport (not the page), so it stays put
        # while the drawing scrolls, and it ignores the mouse.
        self.tool_badge = QLabel(self.pdf_viewer.scroll_area.viewport())
        self.tool_badge.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.tool_badge.setTextFormat(Qt.RichText)
        self.tool_badge.move(10, 10)
        self.tool_badge.raise_()
        
        layout.addWidget(viewer_container)
        panel.setLayout(layout)

        return panel
        
    def setup_connections(self):
        """Setup signal connections"""
        if self.pdf_viewer:
            self.pdf_viewer.coordinates_clicked.connect(self.pdf_coordinates_clicked)
            self.pdf_viewer.screen_coordinates_clicked.connect(self.screen_coordinates_clicked)
            self.pdf_viewer.scale_changed.connect(self.pdf_zoom_changed)
            self.pdf_viewer.page_changed.connect(self.page_changed)
            
        if self.drawing_overlay:
            self.drawing_overlay.element_created.connect(self.element_created)
            self.drawing_overlay.measurement_taken.connect(self.measurement_taken)
            # Open edit dialogs on double-clicks in overlay
            self.drawing_overlay.element_double_clicked.connect(self.overlay_element_double_clicked)
            # Handle space clicks for selection/editing
            self.drawing_overlay.space_clicked.connect(self.on_space_clicked)
            # Connect hover signals for analysis panel integration
            self.drawing_overlay.element_hovered.connect(self.on_drawing_element_hovered)
            self.drawing_overlay.element_unhovered.connect(self.on_drawing_element_unhovered)
            # Handle placement blocked signal (duplicate near visible path)
            self.drawing_overlay.placement_blocked.connect(self.handle_placement_blocked)
            self.drawing_overlay.point_pick_cancelled.connect(
                lambda: self.set_drawing_tool(ToolType.SELECT))
            # Gestures that belong to the other HVAC tool
            for tool_type in (ToolType.COMPONENT, ToolType.SEGMENT):
                self.drawing_overlay.tool_manager.tools[tool_type].wrong_tool.connect(self._show_tool_hint)
            # Connect segment validation error signal to show popup
            self._connect_segment_validation_error()
            
        self.scale_manager.scale_changed.connect(self.scale_updated)
        
        # Element list selection
        self.elements_list.itemSelectionChanged.connect(self.element_selected)
        # Saved paths list - single click to select path for editing, double-click to open editor
        self.paths_list.itemClicked.connect(self.on_path_selected)
        self.paths_list.itemDoubleClicked.connect(self.open_path_editor_from_item)
        
        # Analysis panel connections - bidirectional linking with drawing
        if hasattr(self, 'analysis_panel') and self.analysis_panel:
            # When hovering cards in analysis panel, highlight on drawing
            self.analysis_panel.element_hover_requested.connect(self.highlight_element_on_drawing)
            self.analysis_panel.element_unhover_requested.connect(self.clear_element_highlight_on_drawing)
            # When clicking cards, select and pan to element on drawing
            self.analysis_panel.element_select_requested.connect(self.select_element_on_drawing)
            self.analysis_panel.pan_to_element_requested.connect(self.pan_to_element_on_drawing)
            # When path selection changes in analysis panel
            self.analysis_panel.path_changed.connect(self.on_analysis_path_changed)
            # When edit is requested from analysis panel
            self.analysis_panel.edit_element_requested.connect(self.edit_element_from_analysis)
            # When silencer placement is requested from analysis panel
            self.analysis_panel.silencer_placement_requested.connect(self._on_silencer_placement_from_panel)

        if hasattr(self, 'spaces_panel') and self.spaces_panel:
            self.spaces_panel.page_navigate_requested.connect(
                lambda page: self._jump_to_page_and_center(page)
            )
            self.spaces_panel.space_navigate_requested.connect(
                lambda page, x, y: self._jump_to_page_and_center(page, x, y)
            )
    
    def _connect_segment_validation_error(self):
        """Connect the SegmentTool's validation_error signal to show error popup."""
        try:
            from drawing.drawing_tools import ToolType
            if (self.drawing_overlay and 
                hasattr(self.drawing_overlay, 'tool_manager') and 
                self.drawing_overlay.tool_manager):
                tools = getattr(self.drawing_overlay.tool_manager, 'tools', {})
                if ToolType.SEGMENT in tools:
                    segment_tool = tools[ToolType.SEGMENT]
                    if hasattr(segment_tool, 'validation_error'):
                        segment_tool.validation_error.connect(self._on_segment_validation_error)
                        logger.debug("DEBUG: Connected segment validation_error signal")
        except Exception as e:
            logger.warning("Failed to connect segment validation_error signal: %s", e)
    
    def _on_segment_validation_error(self, error_msg: str):
        """Show error popup when segment validation fails."""
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.warning(
            self,
            "Duct Not Connected",
            error_msg,
            QMessageBox.Ok
        )
        
    def load_pdf(self):
        """Load the PDF file with path resolution for portability"""
        if not self.drawing or not self.drawing.file_path:
            return
        
        # Use the path resolution method for portability
        abs_path = self.drawing.get_absolute_file_path()
        
        if abs_path and os.path.exists(abs_path):
            success = self.pdf_viewer.load_pdf(abs_path)
            if success:
                self.update_overlay_size()
                self.load_scale_from_drawing()
                self.load_saved_elements()
        else:
            # Try to locate the file in common locations
            found_path, found = self.drawing.try_locate_file()
            
            if found and found_path:
                # Ask user if they want to update the path
                from PySide6.QtWidgets import QMessageBox
                reply = QMessageBox.question(
                    self, 
                    "PDF Located",
                    f"PDF file was found at a different location:\n{found_path}\n\n"
                    f"Update the stored path to this location?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.Yes
                )
                
                if reply == QMessageBox.Yes:
                    # Update the path in the database
                    self.drawing.update_file_path(found_path, make_relative=True)
                    self.save_drawing_to_db()
                
                # Load the PDF
                success = self.pdf_viewer.load_pdf(found_path)
                if success:
                    self.update_overlay_size()
                    self.load_scale_from_drawing()
                    self.load_saved_elements()
            else:
                # Offer to browse for the file
                from PySide6.QtWidgets import QMessageBox, QFileDialog
                reply = QMessageBox.question(
                    self,
                    "PDF Not Found",
                    f"PDF file not found:\n{self.drawing.file_path}\n\n"
                    f"Would you like to browse for the file?",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.Yes
                )
                
                if reply == QMessageBox.Yes:
                    file_path, _ = QFileDialog.getOpenFileName(
                        self,
                        "Locate PDF File",
                        os.path.expanduser("~/Documents"),
                        "PDF Files (*.pdf)"
                    )
                    
                    if file_path and os.path.exists(file_path):
                        # Update the path in the database
                        self.drawing.update_file_path(file_path, make_relative=True)
                        self.save_drawing_to_db()
                        
                        # Load the PDF
                        success = self.pdf_viewer.load_pdf(file_path)
                        if success:
                            self.update_overlay_size()
                            self.load_scale_from_drawing()
                            self.load_saved_elements()
                
    def update_overlay_size(self):
        """Update overlay size to match PDF display"""
        if self.pdf_viewer and self.pdf_viewer.pixmap and self.drawing_overlay:
            # Get PDF display size
            pdf_size = self.pdf_viewer.pixmap.size()
            self.drawing_overlay.resize(pdf_size)

            # Align overlay origin with the pixmap content origin inside the centered QLabel
            try:
                label = self.pdf_viewer.pdf_label
                pixmap = self.pdf_viewer.pixmap
                if label and pixmap:
                    offset_x = max((label.width() - pixmap.width()) // 2, 0)
                    offset_y = max((label.height() - pixmap.height()) // 2, 0)
                    self.drawing_overlay.move(offset_x, offset_y)
                else:
                    self.drawing_overlay.move(0, 0)
            except Exception:
                # Fallback to (0,0) if anything unexpected
                self.drawing_overlay.move(0, 0)
            
            # Update scale manager with page dimensions
            pdf_width, pdf_height = self.pdf_viewer.get_page_dimensions()
            self.scale_manager.set_page_dimensions(pdf_width, pdf_height)
            
    def load_scale_from_drawing(self):
        """Load scale information from drawing record"""
        if self.drawing and self.drawing.scale_string:
            self.scale_manager.set_scale_from_string(self.drawing.scale_string)
            # Prefer persisted calibrated ratio if present; it represents 100% zoom.
            # ScaleManager.set_scale_from_string() may produce a placeholder value
            # (e.g. architectural scales defaulting to 10.0 until calibrated).
            persisted_base = None
            try:
                persisted_base = float(getattr(self.drawing, "scale_ratio", None))
            except Exception:
                persisted_base = None

            # Apply current zoom factor
            current_zoom = self.pdf_viewer.zoom_factor if self.pdf_viewer else 1.0
            try:
                current_zoom = float(current_zoom or 1.0)
            except Exception:
                current_zoom = 1.0
            if current_zoom <= 0:
                current_zoom = 1.0

            if persisted_base is not None and persisted_base > 0:
                self._base_scale_ratio = persisted_base
                self.scale_manager.scale_ratio = self._base_scale_ratio * current_zoom
                # If ScaleManager was in "needs calibration" mode, this overrides it.
                try:
                    self.scale_manager._needs_calibration = False
                except Exception:
                    pass
                # Force downstream consumers (overlay, UI) to pick up the calibrated ratio.
                # Important: do NOT re-parse the scale string; just broadcast the current values.
                try:
                    self.scale_manager.scale_changed.emit(self.scale_manager.scale_ratio, self.scale_manager.scale_string)
                except Exception:
                    pass
            else:
                # Store base scale ratio derived from string
                self._base_scale_ratio = self.scale_manager.scale_ratio
                self.scale_manager.scale_ratio = self._base_scale_ratio * current_zoom
            
    def set_drawing_tool(self, tool_type):
        """Set the active drawing tool"""
        if self.drawing_overlay:
            self.drawing_overlay.set_tool(tool_type)
            self._current_tool_type = tool_type
            self._noise_source_marker_mode = False
            name = TOOL_DISPLAY.get(tool_type, (tool_type.value.title(),))[0]
            self.mode_label.setText(f"Current Tool: {name}")

            # Keep the toolbar in sync when the tool is changed from code
            action = getattr(self, 'tool_actions', {}).get(tool_type)
            if action is not None and not action.isChecked():
                action.setChecked(True)
            
            # Show/hide component selection
            self.component_group.setVisible(tool_type == ToolType.COMPONENT)
            
            # Update Path Element List context based on tool type. The list is
            # NOT cleared here: stopping to draw a room must not lose track of
            # the path elements drawn so far.
            if tool_type in (ToolType.RECTANGLE, ToolType.POLYGON):
                self.elements_group.setTitle("Drawing Elements")
                self.path_mode_label.setText("Mode: Drawing Spaces (path elements are kept)")
                self.path_mode_label.setStyleSheet("font-weight: bold; color: #228B22; padding: 2px;")
                self.create_room_btn.setVisible(True)
                self.create_path_btn.setVisible(False)
            else:
                self.elements_group.setTitle("Path Element List")
                self._refresh_path_mode_label()
                self.create_room_btn.setVisible(False)
                self.create_path_btn.setVisible(True)

            self._update_tool_badge()

    def _refresh_path_mode_label(self):
        """Show whether new HVAC elements go to a new path or a path being edited."""
        if self.editing_path_id is not None:
            self.path_mode_label.setText(f"Editing: {self.editing_path_name}")
            self.path_mode_label.setStyleSheet("font-weight: bold; color: #4CAF50; padding: 2px;")
        else:
            self.path_mode_label.setText("Mode: Creating New Path")
            self.path_mode_label.setStyleSheet("font-weight: bold; color: #2196F3; padding: 2px;")

    @staticmethod
    def _component_icon(component_key):
        """The glyph used on the drawing, as a toolbar/menu icon."""
        pixmap = QPixmap(48, 48)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        draw_component_glyph(painter, 24, 24, component_key, radius=16)
        painter.end()
        return QIcon(pixmap)

    def _arm_component(self, combo_index):
        """Pick a component type and switch to placing it."""
        self.component_combo.setCurrentIndex(combo_index)
        self.set_drawing_tool(ToolType.COMPONENT)

    def _sync_component_action(self):
        """Show the armed component type on the toolbar button and menu."""
        key = self.component_combo.currentData()
        name = STANDARD_COMPONENTS.get(key, {}).get('name', key or '')
        action = self.tool_actions[ToolType.COMPONENT]
        action.setIcon(self._component_icon(key))
        action.setText(f"Component: {name}")
        for type_action in self.component_type_group.actions():
            type_action.setChecked(type_action.data() == key)

    def _show_tool_hint(self, message):
        """Explain a gesture that did nothing, on the badge where the user is looking."""
        self.status_bar.showMessage(message, 6000)
        self._update_tool_badge(hint=f"\u26a0 {message}")
        self._tool_hint_timer.start(6000)

    def _update_tool_badge(self, hint=None):
        """Refresh the on-canvas badge naming the active tool and how to use it.

        ``hint`` replaces the usual usage line until the next refresh.
        """
        badge = getattr(self, 'tool_badge', None)
        tool_type = getattr(self, '_current_tool_type', None)
        if badge is None or tool_type is None:
            return
        name, usage, color = TOOL_DISPLAY[tool_type]
        hint = hint or usage
        if tool_type == ToolType.COMPONENT:
            key = self.component_combo.currentData()
            comp_name = STANDARD_COMPONENTS.get(key, {}).get('name', key or '')
            name = f"Component: {comp_name}"
        context = ""
        if tool_type in (ToolType.COMPONENT, ToolType.SEGMENT) and self.editing_path_id is not None:
            context = f" &nbsp;\u00b7&nbsp; adding to <i>{self.editing_path_name}</i>"
        badge.setText(
            f"<b>{name.upper()}</b>{context}<br>"
            f"<span style='font-size:10px;'>{hint}</span>"
        )
        badge.setStyleSheet(
            f"QLabel {{ background-color: {color}; color: white; border-radius: 6px;"
            f" padding: 5px 9px; font-size: 12px; }}"
        )
        badge.adjustSize()
        badge.raise_()
        badge.show()
            
    def set_noise_source_marker_mode(self, active):
        """Wait for one click that places a noise source marker, or stop waiting."""
        self.set_drawing_tool(ToolType.SELECT)
        if active and self.drawing_overlay:
            self._noise_source_marker_mode = True
            self._current_tool_type = NOISE_SOURCE_TOOL
            self._noise_source_action.setChecked(True)
            self.mode_label.setText("Current Tool: Noise Source Marker")
            self._update_tool_badge()
            self.drawing_overlay.pick_point(self._place_noise_source)

    def _place_noise_source(self, x, y):
        self._handle_noise_source_click(x, y)
        self.set_drawing_tool(ToolType.SELECT)

    def _handle_noise_source_click(self, x, y):
        """Handle a click in noise source marker placement mode."""
        if not getattr(self, '_noise_source_marker_mode', False):
            return False

        from ui.dialogs.noise_source_placement_dialog import NoiseSourcePlacementDialog
        from models.mechanical import NoiseSource
        from models.drawing import DrawingPage

        dialog = NoiseSourcePlacementDialog(self, project_id=self.project_id)
        if dialog.exec() != QDialog.Accepted:
            return True

        source_id = dialog.get_selected_source_id()
        if not source_id:
            return True

        # Compute PDF-native coords
        zoom = getattr(self.pdf_viewer, 'zoom_factor', 1.0) or 1.0
        pdf_x = x / zoom
        pdf_y = y / zoom
        page_dims = self._get_current_pdf_page_dims()

        session = get_session()
        try:
            dp = self._get_or_create_drawing_page(session)
            floor_label = dp.floor_label if dp else None

            source = session.query(NoiseSource).get(source_id)
            if source:
                source.drawing_id = self.drawing.id
                source.page_number = self.current_page_number
                source.pdf_x = pdf_x
                source.pdf_y = pdf_y
                source.pdf_page_width = page_dims[0] if page_dims else None
                source.pdf_page_height = page_dims[1] if page_dims else None
                source.floor_label = floor_label
                source.placement_type = 'point'
                session.commit()

            # Add marker to overlay
            if self.drawing_overlay:
                marker = {
                    'noise_source_id': source_id,
                    'name': source.name if source else '',
                    'placement_type': 'point',
                    'x': x,
                    'y': y,
                    'pdf_x': pdf_x,
                    'pdf_y': pdf_y,
                }
                if not hasattr(self.drawing_overlay, 'noise_source_markers'):
                    self.drawing_overlay.noise_source_markers = []
                self.drawing_overlay.noise_source_markers.append(marker)
                self.drawing_overlay.update()

            self.status_bar.showMessage(f"Placed noise source: {source.name}", 3000)
            QTimer.singleShot(200, self._trigger_adjacency_engine)
        except Exception as e:
            session.rollback()
            QMessageBox.warning(self, "Error", f"Failed to place noise source: {e}")
        finally:
            session.close()

        self._noise_source_marker_mode = False
        return True

    def component_index_changed(self, index):
        """Handle component combo box index change"""
        if index >= 0:
            component_key = self.component_combo.itemData(index)
            self.component_type_changed(component_key)
    
    def component_type_changed(self, component_key):
        """Handle component type change"""
        if self.drawing_overlay and component_key:
            self.drawing_overlay.set_component_type(component_key)
            self._sync_component_action()
            self._update_tool_badge()
            
    def pdf_coordinates_clicked(self, x, y):
        """Handle PDF coordinates clicked"""
        # This receives PDF coordinates (normalized to 100% zoom)
        # Use for display purposes only
        pass
        
    def screen_coordinates_clicked(self, x, y):
        """Handle screen pixel coordinates clicked"""
        # Check noise source marker placement mode first
        if self._handle_noise_source_click(x, y):
            return

        # Update status bar with coordinates using screen pixels for scale calculation
        real_x = self.scale_manager.pixels_to_real(x)
        real_y = self.scale_manager.pixels_to_real(y)
        
        coord_text = f"Clicked: ({x:.0f}, {y:.0f}) px = ({real_x:.1f}, {real_y:.1f}) {self.scale_manager.units}"
        self.status_bar.showMessage(coord_text, 3000)
        
    def pdf_zoom_changed(self, zoom_factor):
        """Handle PDF zoom change"""
        self.update_overlay_size()
        
        # Update scale manager to account for zoom factor
        # The scale ratio needs to be adjusted because pixel distances on screen change with zoom
        # but the real-world scale relationship remains constant
        if hasattr(self, '_base_scale_ratio'):
            # Adjust the scale ratio: more zoom = more pixels per real unit
            self.scale_manager.scale_ratio = self._base_scale_ratio * zoom_factor
            # Emit the scale change to update the UI
            self.scale_manager.scale_changed.emit(self.scale_manager.scale_ratio, self.scale_manager.scale_string)

        # Re-scale overlay geometry so items remain anchored while background zooms
        if self.drawing_overlay:
            try:
                self.drawing_overlay.set_zoom_factor(zoom_factor)
            except Exception as e:
                logger.warning("Overlay zoom update failed: %s", e)
        
    def page_changed(self, page_number):
        """Handle PDF page change - save current page elements and load new page elements"""
        # Save current page elements before changing
        if self.drawing_overlay and hasattr(self, 'current_page_number'):
            try:
                overlay_data = self.drawing_overlay.get_elements_data()
                if any(overlay_data.values()):  # If there are any elements to save
                    self.element_manager.save_elements(
                        self.drawing.id, self.project_id, overlay_data, self.current_page_number
                    )
            except Exception as e:
                print(f"Warning: Could not save elements for page {self.current_page_number}: {e}")
        
        # Update current page number (page_number is 0-indexed, we store 1-indexed)
        self.current_page_number = page_number + 1
        
        # Clear overlay elements for new page
        if self.drawing_overlay:
            # Update overlay's current page for proper filtering
            self.drawing_overlay.current_page = self.current_page_number
            # Update component tool duplicate checker with new page number
            self.drawing_overlay.setup_component_tool_duplicate_checker()
            self.drawing_overlay.clear_all_elements()
            self.elements_list.clear()
            self.update_elements_display()
            
        # Update overlay size for new page
        self.update_overlay_size()
        
        # Load elements for the new page
        self.load_saved_elements()
        
        # Re-register HVAC paths for the new page
        # This ensures path-linked elements are loaded after page change
        self._register_hvac_paths_for_current_page()
        
        # Update status bar
        self.status_bar.showMessage(f"Page {self.current_page_number} - Loaded page-specific elements", 3000)

        if hasattr(self, 'spaces_panel') and self.spaces_panel:
            self.spaces_panel.set_current_page(self.current_page_number)

        self.update_floor_label_display()

    def update_floor_label_display(self):
        """Update the floor label banner to reflect the current page's DrawingPage record."""
        if not self.drawing:
            return
        try:
            from models.drawing import DrawingPage
            session = get_session()
            dp = session.query(DrawingPage).filter_by(
                drawing_id=self.drawing.id,
                page_number=self.current_page_number
            ).first()
            session.close()
            if dp and dp.floor_label:
                self.floor_label_display.setText(dp.floor_label)
                self.floor_label_banner.setStyleSheet("background-color: #e8f5e9; border-bottom: 1px solid #66bb6a;")
            else:
                self.floor_label_display.setText("No floor assigned")
                self.floor_label_banner.setStyleSheet("background-color: #fff9c4; border-bottom: 1px solid #f9a825;")
        except Exception:
            pass

    def assign_floor_label(self):
        """Open a dialog to assign or edit the floor label for the current page."""
        from PySide6.QtWidgets import QDialog, QVBoxLayout, QFormLayout, QLineEdit, QCheckBox, QDialogButtonBox
        from models.drawing import DrawingPage

        session = get_session()
        dp = session.query(DrawingPage).filter_by(
            drawing_id=self.drawing.id,
            page_number=self.current_page_number
        ).first()

        dlg = QDialog(self)
        dlg.setWindowTitle("Assign Floor Label")
        dlg.setMinimumWidth(350)
        lay = QVBoxLayout()
        form = QFormLayout()

        label_edit = QLineEdit(dp.floor_label if dp else "")
        label_edit.setPlaceholderText("e.g. Level 1, Basement, Roof")
        form.addRow("Floor Label:", label_edit)

        typical_cb = QCheckBox("This page represents a typical floor")
        typical_cb.setChecked(dp.is_typical if dp else False)
        form.addRow(typical_cb)

        typical_floors_edit = QLineEdit(dp.typical_for_floors if dp else "")
        typical_floors_edit.setPlaceholderText("e.g. 3,4,5,6,7,8")
        typical_floors_edit.setEnabled(typical_cb.isChecked())
        typical_cb.toggled.connect(typical_floors_edit.setEnabled)
        form.addRow("Floors represented:", typical_floors_edit)

        lay.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        lay.addWidget(buttons)
        dlg.setLayout(lay)

        if dlg.exec() == QDialog.Accepted:
            floor_label = label_edit.text().strip() or None
            is_typical = typical_cb.isChecked()
            typical_for = typical_floors_edit.text().strip() or None

            if not dp:
                page_dims = self._get_current_pdf_page_dims()
                dp = DrawingPage(
                    drawing_id=self.drawing.id,
                    page_number=self.current_page_number,
                    pdf_page_width=page_dims[0] if page_dims else None,
                    pdf_page_height=page_dims[1] if page_dims else None,
                )
                session.add(dp)

            dp.floor_label = floor_label
            dp.is_typical = is_typical
            dp.typical_for_floors = typical_for
            session.commit()
            session.close()
            self.update_floor_label_display()
        else:
            session.close()

    def _get_current_pdf_page_dims(self):
        """Get the PDF page dimensions in points for the current page."""
        try:
            if self.pdf_viewer and self.pdf_viewer.pdf_document:
                page = self.pdf_viewer.pdf_document[self.current_page_number - 1]
                return (page.rect.width, page.rect.height)
        except Exception:
            pass
        return None

    def _trigger_adjacency_engine(self):
        """Run the adjacency engine for the current page (non-blocking)."""
        if not self.drawing:
            return
        try:
            if self._adjacency_engine is None:
                from calculations.adjacency_engine import AdjacencyEngine
                self._adjacency_engine = AdjacencyEngine(self.project_id)
            self._adjacency_engine.run_for_page(self.drawing.id, self.current_page_number)
        except Exception as e:
            logger.debug(f"Adjacency engine trigger failed: {e}")

    def _get_or_create_drawing_page(self, session):
        """Get or create a DrawingPage record for the current page."""
        from models.drawing import DrawingPage
        dp = session.query(DrawingPage).filter_by(
            drawing_id=self.drawing.id,
            page_number=self.current_page_number
        ).first()
        if not dp:
            page_dims = self._get_current_pdf_page_dims()
            dp = DrawingPage(
                drawing_id=self.drawing.id,
                page_number=self.current_page_number,
                pdf_page_width=page_dims[0] if page_dims else None,
                pdf_page_height=page_dims[1] if page_dims else None,
            )
            session.add(dp)
            session.flush()
        return dp

    def element_created(self, element_data):
        """Handle new drawing element creation"""
        self.update_elements_display()
        self.update_status_bar()
        
        element_type = element_data.get('type', 'unknown')

        if element_type == 'segment':
            self._warn_if_segment_unconnected(element_data)
        
        # Auto-open Space Properties dialog for rectangle/polygon
        if element_type == 'rectangle':
            self._add_element_to_list(element_data)
            # Use QTimer to allow the UI to update before opening dialog
            QTimer.singleShot(100, lambda: self.create_room_from_rectangle(element_data))
            return
        elif element_type == 'polygon':
            self._add_element_to_list(element_data)
            # Use QTimer to allow the UI to update before opening dialog
            QTimer.singleShot(100, lambda: self.create_room_from_polygon(element_data))
            return
        
        # Check if we're in edit mode for an existing path and this is a path-related element
        if self.editing_path_id is not None and element_type in ['component', 'segment']:
            # Prompt user to add to existing path or start new path
            reply = QMessageBox.question(
                self,
                "Add to Existing Path?",
                f"You are currently editing '{self.editing_path_name}'.\n\n"
                f"Would you like to add this {element_type} to '{self.editing_path_name}'?\n\n"
                f"Click 'Yes' to add to the existing path.\n"
                f"Click 'No' to start creating a new path.",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes
            )
            
            if reply == QMessageBox.Yes:
                # Add element to the existing path
                self._add_element_to_existing_path(element_data)
                return
            else:
                # Enter new path mode with this element
                self._start_new_path_with_element(element_data)
                return
        
        # Standard behavior for new path mode - add to elements list
        self._add_element_to_list(element_data)
    
    def _warn_if_segment_unconnected(self, element_data):
        """Tell the user right away when a new duct missed a component."""
        has_from = element_data.get('from_component') is not None
        has_to = element_data.get('to_component') is not None
        if has_from and has_to:
            return
        if not has_from and not has_to:
            msg = ("⚠ Duct isn't connected to any component, so it will be skipped when "
                   "the path is created. Use Select/Edit to drag its ends onto components.")
        else:
            msg = ("⚠ One end of this duct isn't connected to a component (marked red). "
                   "Use Select/Edit to drag it onto a component.")
        self.status_bar.showMessage(msg, 8000)

    def _add_element_to_list(self, element_data):
        """Add an element to the Path Element List"""
        element_type = element_data.get('type', 'unknown')
        item = None
        
        if element_type == 'rectangle':
            area_text = element_data.get('area_formatted', '')
            item = QListWidgetItem(f"🔲 Rectangle - {area_text}")
            item.setData(Qt.UserRole, element_data)
        elif element_type == 'polygon':
            area_text = element_data.get('area_formatted', '')
            item = QListWidgetItem(f"🔷 Polygon - {area_text}")
            item.setData(Qt.UserRole, element_data)
        elif element_type == 'component':
            comp_type = element_data.get('component_type', 'unknown')
            item = QListWidgetItem(f"🔧 {comp_type.upper()}")
            item.setData(Qt.UserRole, element_data)
        elif element_type == 'segment':
            length_text = element_data.get('length_formatted', '')
            item = QListWidgetItem(f"━ Duct - {length_text}")
            item.setData(Qt.UserRole, element_data)
        elif element_type == 'measurement':
            length_text = element_data.get('length_formatted', '')
            item = QListWidgetItem(f"📏 Measurement - {length_text}")
            item.setData(Qt.UserRole, element_data)
            
        if item:
            self.elements_list.addItem(item)
    
    def _add_element_to_existing_path(self, element_data):
        """Add a new element to the currently selected existing path"""
        try:
            element_type = element_data.get('type', 'unknown')
            
            # For now, add to the list and show message
            # Full database integration would require creating HVACComponent/Segment records
            self._add_element_to_list(element_data)
            
            self.status_bar.showMessage(
                f"Added {element_type} to '{self.editing_path_name}'. "
                f"Open the path editor to save changes.", 5000
            )
            
            logger.debug("DEBUG: Added %s to existing path %s", element_type, self.editing_path_id)
            
        except Exception as e:
            print(f"ERROR: _add_element_to_existing_path failed: {e}")
            QMessageBox.warning(self, "Error", f"Failed to add element to path:\n{str(e)}")
    
    def _start_new_path_with_element(self, element_data):
        """Start a new path with the given element"""
        # Reset to new path mode
        self.editing_path_id = None
        self.editing_path_name = None
        
        # Update mode indicator
        self.path_mode_label.setText("Mode: Creating New Path")
        self.path_mode_label.setStyleSheet("font-weight: bold; color: #2196F3; padding: 2px;")
        self._update_tool_badge()
        
        # Clear path selection
        self.paths_list.clearSelection()
        
        # Clear the element list and add just this element
        self.elements_list.clear()
        self._add_element_to_list(element_data)
        
        self.status_bar.showMessage("Started new path - continue adding components and segments", 3000)
        
        logger.debug("DEBUG: Started new path with %s", element_data.get('type', 'unknown'))
    
    def handle_placement_blocked(self, block_info):
        """Handle when component placement is blocked due to proximity to visible path component.
        
        Shows a warning dialog explaining why placement was blocked and how to proceed.
        """
        comp_type = block_info.get('component_type', 'component')
        path_id = block_info.get('path_id')
        location = block_info.get('location', (0, 0))
        
        # Get path name for the message
        path_name = "an existing path"
        if path_id:
            from models.database import get_session
            from models.hvac import HVACPath
            session = get_session()
            try:
                hvac_path = session.query(HVACPath).filter(HVACPath.id == path_id).first()
                if hvac_path:
                    path_name = f"'{hvac_path.name}'" if hvac_path.name else f"Path {path_id}"
            except Exception as e:
                logger.warning("Error getting path name: %s", e)
            finally:
                session.close()
        
        # Show informative warning dialog
        msg = QMessageBox(self)
        msg.setIcon(QMessageBox.Warning)
        msg.setWindowTitle("Cannot Place Component")
        msg.setText(f"A {comp_type.upper()} component cannot be placed at this location.")
        msg.setInformativeText(
            f"This location is too close to an existing component in {path_name}, "
            f"which is currently visible.\n\n"
            f"To place a component here:\n"
            f"• Move to a different location (at least 5 pixels away), or\n"
            f"• Hide {path_name} using the eye icon (👁️) in the paths list, then try again\n\n"
            f"Location: ({location[0]:.0f}, {location[1]:.0f})"
        )
        msg.setStandardButtons(QMessageBox.Ok)
        msg.exec()
        
        logger.debug("DEBUG: Showed placement blocked dialog for %s near path %s", comp_type, path_id)
            
    def measurement_taken(self, length_real, length_formatted):
        """Handle measurement taken"""
        # If in calibration mode, complete calibration instead of showing measurement popup
        if getattr(self, '_calibration_mode', False):
            self._complete_calibration_from_measurement()
            return
        
        # Normal measurement - show result
        QMessageBox.information(self, "Measurement", f"Distance measured: {length_formatted}")
        
    def scale_updated(self, scale_ratio, scale_string):
        """Handle scale update"""
        self.scale_label.setText(f"Scale: {scale_string}")
        
        # Store the base scale ratio (normalize to 100% zoom)
        current_zoom = self.pdf_viewer.zoom_factor if self.pdf_viewer else 1.0
        self._base_scale_ratio = scale_ratio / current_zoom
        
        self.update_elements_display()
        
    def update_elements_display(self):
        """Update the elements summary display (updates status bar only)"""
        # Note: Elements Summary section was replaced with Saved Spaces list
        # Element counts are now shown in the status bar instead
        pass
            
    def update_status_bar(self):
        """Update the status bar"""
        if self.drawing:
            status_text = f"Drawing: {self.drawing.name}"
            if self.drawing_overlay:
                summary = self.drawing_overlay.get_elements_summary()
                status_text += f" | Elements: {summary['rectangles']}R {summary['components']}C {summary['segments']}S"
            self.status_bar.showMessage(status_text)
            
    # Menu and toolbar actions
    def open_pdf(self):
        """Open a PDF file"""
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Open PDF", "", "PDF Files (*.pdf);;All Files (*)"
        )
        if file_path:
            success = self.pdf_viewer.load_pdf(file_path)
            if success:
                # Update drawing record with relative path for portability
                self.drawing.update_file_path(file_path, make_relative=True)
                self.save_drawing_to_db()
                self.update_overlay_size()
                
    def save_drawing(self):
        """Save current drawing state"""
        self.save_drawing_to_db()
        QMessageBox.information(self, "Saved", "Drawing saved successfully.")
        
    def save_drawing_to_db(self):
        """Save drawing data and elements to database"""
        if not self.drawing:
            return
            
        try:
            session = get_session()
            
            # Update drawing record
            if self.scale_manager.scale_string:
                self.drawing.scale_string = self.scale_manager.scale_string
                # Persist base (100% zoom) scale ratio so reload is consistent.
                base = getattr(self, "_base_scale_ratio", None)
                if base is None:
                    try:
                        z = float(getattr(getattr(self, "pdf_viewer", None), "zoom_factor", None) or 1.0)
                    except Exception:
                        z = 1.0
                    if z <= 0:
                        z = 1.0
                    base = float(getattr(self.scale_manager, "scale_ratio", 1.0)) / z
                try:
                    self.drawing.scale_ratio = float(base)
                except Exception:
                    self.drawing.scale_ratio = self.scale_manager.scale_ratio
                
            if self.pdf_viewer and self.pdf_viewer.page_width:
                self.drawing.width_pixels = self.pdf_viewer.page_width
                self.drawing.height_pixels = self.pdf_viewer.page_height
                
            session.merge(self.drawing)
            session.commit()
            session.close()
            
            # Save drawing elements
            if self.drawing_overlay:
                overlay_data = self.drawing_overlay.get_elements_data()
                elements_saved = self.element_manager.save_elements(
                    self.drawing.id, self.project_id, overlay_data, self.current_page_number
                )
                
                if elements_saved > 0:
                    self.status_bar.showMessage(f"Saved {elements_saved} drawing elements", 2000)
            
        except Exception as e:
            QMessageBox.warning(self, "Warning", f"Could not save drawing:\n{str(e)}")
            
    def load_saved_elements(self):
        """Load saved drawing elements from database for current page"""
        if not self.drawing or not self.drawing_overlay:
            return
            
        try:
            overlay_data = self.element_manager.load_elements(self.drawing.id, self.current_page_number)
            
            # Clean up orphaned elements - those marked converted_to_space but Space no longer exists
            overlay_data = self._cleanup_orphaned_space_elements(overlay_data)
            
            # Clean up orphaned segments - those without any valid endpoint connections
            overlay_data = self._cleanup_orphaned_segments(overlay_data)
            
            # Filter out components/segments that duplicate positions of already-existing overlay elements
            # This prevents loading old elements that were saved without proper hvac_path_id linkage
            overlay_data = self._filter_duplicate_hvac_elements(overlay_data)
            
            if any(overlay_data.values()):  # If there are any elements
                self.drawing_overlay.load_elements_data(overlay_data)
                
                # Recalculate coordinates at current zoom level after loading
                # This ensures elements saved at different zoom levels display correctly
                self.drawing_overlay.set_zoom_factor(self.drawing_overlay._current_zoom_factor)
                
                # Rebuild elements list
                self.rebuild_elements_list(overlay_data)
                
                elements_count = sum(len(elements) for elements in overlay_data.values())
                self.status_bar.showMessage(f"Loaded {elements_count} saved elements", 2000)
            
            # Also load space rectangles from RoomBoundary records
            self.load_space_rectangles()
                
        except Exception as e:
            QMessageBox.warning(self, "Warning", f"Could not load saved elements:\n{str(e)}")
            
    def _cleanup_orphaned_space_elements(self, overlay_data):
        """Clean up DrawingElements that reference spaces that no longer exist OR
        that are duplicates of RoomBoundary positions (legacy elements).
        
        This handles:
        1. Elements with converted_to_space=True and a space_id that doesn't exist
        2. Legacy elements that match the position of a RoomBoundary (deduplication)
        """
        try:
            session = get_session()
            from models.space import Space, RoomBoundary
            from models.drawing_elements import DrawingElement
            
            # Get all valid space IDs for this project
            valid_space_ids = set(
                s.id for s in session.query(Space.id).filter(Space.project_id == self.project_id).all()
            )
            
            # Get all RoomBoundary positions for this drawing and page (these are authoritative)
            # Store as (x, y) tuples with tolerance matching
            room_boundary_positions = []
            if self.drawing:
                boundaries = session.query(RoomBoundary).filter(
                    RoomBoundary.drawing_id == self.drawing.id,
                    RoomBoundary.page_number == self.current_page_number
                ).all()
                for b in boundaries:
                    room_boundary_positions.append({
                        'x': float(b.x_position or 0),
                        'y': float(b.y_position or 0),
                        'space_id': b.space_id,
                        'boundary_id': b.id
                    })
            
            orphaned_element_ids = []
            cleaned_rectangles = []
            cleaned_polygons = []
            tolerance = 10.0  # pixels for position matching
            
            def position_matches_boundary(elem_x, elem_y):
                """Check if element position matches any RoomBoundary position"""
                for rb in room_boundary_positions:
                    if abs(elem_x - rb['x']) <= tolerance and abs(elem_y - rb['y']) <= tolerance:
                        return True
                return False
            
            # Check rectangles for orphaned space references OR position duplicates
            for rect in overlay_data.get('rectangles', []):
                space_id = rect.get('space_id')
                is_converted = rect.get('converted_to_space', False)
                elem_x = float(rect.get('x', 0) or 0)
                elem_y = float(rect.get('y', 0) or 0)
                
                should_remove = False
                
                # Case 1: Has space_id but space no longer exists
                if is_converted and space_id is not None and space_id not in valid_space_ids:
                    should_remove = True
                
                # Case 2: Legacy element at same position as a RoomBoundary (duplicate)
                # Only remove if it doesn't have a valid space_id (to avoid removing the authoritative one)
                elif space_id is None and position_matches_boundary(elem_x, elem_y):
                    should_remove = True
                
                if should_remove:
                    elem_id = rect.get('id')
                    if elem_id:
                        orphaned_element_ids.append(elem_id)
                else:
                    cleaned_rectangles.append(rect)
            
            # Check polygons for orphaned space references OR position duplicates
            for poly in overlay_data.get('polygons', []):
                space_id = poly.get('space_id')
                is_converted = poly.get('converted_to_space', False)
                elem_x = float(poly.get('x', 0) or 0)
                elem_y = float(poly.get('y', 0) or 0)
                
                should_remove = False
                
                # Case 1: Has space_id but space no longer exists
                if is_converted and space_id is not None and space_id not in valid_space_ids:
                    should_remove = True
                
                # Case 2: Legacy element at same position as a RoomBoundary (duplicate)
                elif space_id is None and position_matches_boundary(elem_x, elem_y):
                    should_remove = True
                
                if should_remove:
                    elem_id = poly.get('id')
                    if elem_id:
                        orphaned_element_ids.append(elem_id)
                else:
                    cleaned_polygons.append(poly)
            
            # Delete orphaned/duplicate elements from database
            if orphaned_element_ids:
                deleted_count = session.query(DrawingElement).filter(
                    DrawingElement.id.in_(orphaned_element_ids)
                ).delete(synchronize_session=False)
                session.commit()
            
            session.close()
            
            # Return cleaned overlay data
            overlay_data['rectangles'] = cleaned_rectangles
            overlay_data['polygons'] = cleaned_polygons
            return overlay_data
            
        except Exception as e:
            print(f"Error cleaning up orphaned space elements: {e}")
            return overlay_data  # Return original data on error

    def _cleanup_orphaned_segments(self, overlay_data):
        """Remove segments that have no valid endpoint connections from overlay data and database.
        
        Orphaned segments occur when:
        1. Segments were drawn without snapping to components
        2. Segments were saved before being linked to a path
        3. The components they were connected to have been deleted
        
        This method cleans up these orphaned segments to prevent them from cluttering the overlay.
        """
        try:
            cleaned_segments = []
            deleted_count = 0
            
            for seg in overlay_data.get('segments', []):
                # Check for any form of endpoint linkage
                has_from = (
                    seg.get('from_element_id') or 
                    seg.get('from_db_component_id') or
                    (isinstance(seg.get('from_component'), dict) and seg['from_component'])
                )
                has_to = (
                    seg.get('to_element_id') or 
                    seg.get('to_db_component_id') or
                    (isinstance(seg.get('to_component'), dict) and seg['to_component'])
                )
                
                # Keep segment if it has at least one valid endpoint connection
                if has_from or has_to:
                    cleaned_segments.append(seg)
                else:
                    # Delete orphaned segment from database
                    seg_id = seg.get('id')
                    if seg_id:
                        try:
                            self.element_manager.delete_element(seg_id)
                            deleted_count += 1
                        except Exception as e:
                            logger.warning("Failed to delete orphaned segment %s: %s", seg_id, e)
            
            if deleted_count > 0:
                logger.debug("DEBUG: Cleaned up %s orphaned segments from database", deleted_count)
            
            overlay_data['segments'] = cleaned_segments
            return overlay_data
            
        except Exception as e:
            print(f"Error cleaning up orphaned segments: {e}")
            return overlay_data  # Return original data on error

    def _filter_duplicate_hvac_elements(self, overlay_data):
        """Filter out components and segments that duplicate HVAC path elements.
        
        This handles legacy data where DrawingElements were saved without proper
        hvac_path_id linkage. It compares positions with existing overlay components
        (which come from HVAC path registration) and removes duplicates.
        """
        try:
            if not self.drawing_overlay:
                return overlay_data
            
            existing_overlay_comps = self.drawing_overlay.components or []
            existing_overlay_segs = self.drawing_overlay.segments or []
            
            # Get positions of existing overlay components (from path registration)
            existing_positions = set()
            tolerance = 15.0  # pixels
            
            for comp in existing_overlay_comps:
                # Normalize to base zoom for comparison
                z = comp.get('saved_zoom') or 1.0
                if z <= 0:
                    z = 1.0
                x = comp.get('x', 0) / z
                y = comp.get('y', 0) / z
                comp_type = comp.get('component_type', 'unknown')
                existing_positions.add((round(x), round(y), comp_type))
            
            # Filter components - remove those at same position as existing
            filtered_components = []
            for comp in overlay_data.get('components', []):
                z = comp.get('saved_zoom') or 1.0
                if z <= 0:
                    z = 1.0
                x = comp.get('x', 0) / z
                y = comp.get('y', 0) / z
                comp_type = comp.get('component_type', 'unknown')
                
                # Check if this position matches any existing component
                is_duplicate = False
                for ex_x, ex_y, ex_type in existing_positions:
                    if abs(x - ex_x) <= tolerance and abs(y - ex_y) <= tolerance and comp_type == ex_type:
                        is_duplicate = True
                        logger.debug("DEBUG: Filtering duplicate component at (%.0f, %.0f) type=%s", x, y, comp_type)
                        break
                
                if not is_duplicate:
                    filtered_components.append(comp)
            
            # Similarly filter segments
            existing_seg_positions = set()
            for seg in existing_overlay_segs:
                z = seg.get('saved_zoom') or 1.0
                if z <= 0:
                    z = 1.0
                sx = seg.get('start_x', 0) / z
                sy = seg.get('start_y', 0) / z
                ex = seg.get('end_x', 0) / z
                ey = seg.get('end_y', 0) / z
                existing_seg_positions.add((round(sx), round(sy), round(ex), round(ey)))
            
            filtered_segments = []
            for seg in overlay_data.get('segments', []):
                z = seg.get('saved_zoom') or 1.0
                if z <= 0:
                    z = 1.0
                sx = seg.get('start_x', 0) / z
                sy = seg.get('start_y', 0) / z
                ex = seg.get('end_x', 0) / z
                ey = seg.get('end_y', 0) / z
                
                is_duplicate = False
                for e_sx, e_sy, e_ex, e_ey in existing_seg_positions:
                    if (abs(sx - e_sx) <= tolerance and abs(sy - e_sy) <= tolerance and
                        abs(ex - e_ex) <= tolerance and abs(ey - e_ey) <= tolerance):
                        is_duplicate = True
                        logger.debug("DEBUG: Filtering duplicate segment (%.0f,%.0f)->(%.0f,%.0f)", sx, sy, ex, ey)
                        break
                
                if not is_duplicate:
                    filtered_segments.append(seg)
            
            overlay_data['components'] = filtered_components
            overlay_data['segments'] = filtered_segments
            
            return overlay_data
            
        except Exception as e:
            print(f"Error filtering duplicate HVAC elements: {e}")
            return overlay_data

    def load_space_rectangles(self):
        """Load space rectangles from RoomBoundary records in the database for current page"""
        if not self.drawing:
            return
            
        try:
            session = get_session()
            
            # Get all room boundaries for this drawing and page
            from models.space import RoomBoundary, Space
            boundaries = session.query(RoomBoundary).filter(
                RoomBoundary.drawing_id == self.drawing.id,
                RoomBoundary.page_number == self.current_page_number
            ).all()
            
            # Current on-screen zoom factor; we store RoomBoundary coords in "base" (100%) PDF pixels.
            # When rendering, we scale base coords by current zoom.
            try:
                current_zoom = float(getattr(getattr(self, "pdf_viewer", None), "zoom_factor", None) or 1.0)
            except Exception:
                current_zoom = float(getattr(getattr(self, "drawing_overlay", None), "_current_zoom_factor", None) or 1.0)
            if current_zoom <= 0:
                current_zoom = 1.0

            boundary_ids = {getattr(b, "id", None) for b in boundaries}
            boundary_ids.discard(None)

            # Remove any previously injected boundaries for this page to prevent duplicates
            if self.drawing_overlay:
                try:
                    self.drawing_overlay.rectangles = [
                        r for r in (self.drawing_overlay.rectangles or [])
                        if r.get("boundary_id") not in boundary_ids
                    ]
                except Exception:
                    pass
                try:
                    self.drawing_overlay.polygons = [
                        p for p in (self.drawing_overlay.polygons or [])
                        if p.get("boundary_id") not in boundary_ids
                    ]
                except Exception:
                    pass

            # Also remove from the elements list (UI) if present
            try:
                for i in range(self.elements_list.count() - 1, -1, -1):
                    item = self.elements_list.item(i)
                    data = item.data(Qt.UserRole)
                    if isinstance(data, dict) and data.get("boundary_id") in boundary_ids:
                        self.elements_list.takeItem(i)
            except Exception:
                pass

            space_rectangles = []
            space_polygons = []
            for boundary in boundaries:
                # Get the associated space name
                space_name = boundary.space.name if boundary.space else f"Space {boundary.space_id}"

                # If polygon_points exist, restore as polygon (not as a bounding rectangle).
                polygon_points_raw = getattr(boundary, "polygon_points", None)
                if polygon_points_raw:
                    import json
                    pts_base = []
                    try:
                        loaded = json.loads(polygon_points_raw)
                        if isinstance(loaded, list):
                            pts_base = loaded
                    except Exception:
                        pts_base = []

                    pts_scaled = []
                    for p in (pts_base or []):
                        try:
                            px = float(p.get("x", 0))
                            py = float(p.get("y", 0))
                        except Exception:
                            px, py = 0.0, 0.0
                        pts_scaled.append({
                            "x": int(px * current_zoom),
                            "y": int(py * current_zoom),
                        })

                    # Bounds from points
                    if pts_scaled:
                        xs = [pt["x"] for pt in pts_scaled]
                        ys = [pt["y"] for pt in pts_scaled]
                        bx, by = int(min(xs)), int(min(ys))
                        bw = int(max(1, max(xs) - bx))
                        bh = int(max(1, max(ys) - by))
                    else:
                        bx = int(float(boundary.x_position) * current_zoom)
                        by = int(float(boundary.y_position) * current_zoom)
                        bw = int(max(1, float(boundary.width) * current_zoom))
                        bh = int(max(1, float(boundary.height) * current_zoom))

                    poly_data = {
                        "type": "polygon",
                        "points": pts_scaled,
                        "bounds": {"x": bx, "y": by, "width": bw, "height": bh},
                        "x": bx,
                        "y": by,
                        "width": bw,
                        "height": bh,
                        "area_real": boundary.calculated_area or 0,
                        "area_formatted": f"{boundary.calculated_area:.0f} sf" if boundary.calculated_area else "0 sf",
                        "space_id": boundary.space_id,
                        "space_name": space_name,
                        "boundary_id": boundary.id,
                        "converted_to_space": True,
                        "saved_zoom": current_zoom,
                        # real dims from bbox only (used rarely; polygon perimeter is preferred)
                        "width_real": self.scale_manager.pixels_to_real(bw) if self.scale_manager else bw / 50,
                        "height_real": self.scale_manager.pixels_to_real(bh) if self.scale_manager else bh / 50,
                    }
                    space_polygons.append(poly_data)
                    continue

                # Otherwise, treat as rectangle boundary (stored in base coords)
                x = int(float(boundary.x_position) * current_zoom)
                y = int(float(boundary.y_position) * current_zoom)
                w = int(float(boundary.width) * current_zoom)
                h = int(float(boundary.height) * current_zoom)

                rect_data = {
                    "type": "rectangle",
                    "bounds": {"x": x, "y": y, "width": w, "height": h},
                    "x": x,
                    "y": y,
                    "width": w,
                    "height": h,
                    "area_real": boundary.calculated_area or 0,
                    "area_formatted": f"{boundary.calculated_area:.0f} sf" if boundary.calculated_area else "0 sf",
                    "space_id": boundary.space_id,
                    "space_name": space_name,
                    "boundary_id": boundary.id,
                    "converted_to_space": True,
                    "saved_zoom": current_zoom,
                    "width_real": self.scale_manager.pixels_to_real(w) if self.scale_manager else w / 50,
                    "height_real": self.scale_manager.pixels_to_real(h) if self.scale_manager else h / 50,
                }
                space_rectangles.append(rect_data)
                
            session.close()
            
            if space_rectangles or space_polygons:
                # Add shapes to the overlay
                if self.drawing_overlay:
                    self.drawing_overlay.rectangles.extend(space_rectangles)
                    self.drawing_overlay.polygons.extend(space_polygons)

                    # Ensure zoom transforms include newly injected shapes
                    try:
                        self.drawing_overlay._base_dirty = True
                    except Exception:
                        pass
                    try:
                        self.drawing_overlay.set_zoom_factor(current_zoom)
                    except Exception:
                        pass
                
                # Add to elements list
                for shape_data in (space_rectangles + space_polygons):
                    area_formatted = shape_data.get("area_formatted", "0 sf")
                    space_name = shape_data.get("space_name", "Unknown Space")
                    item = QListWidgetItem(f"🏠 {space_name} - {area_formatted}")
                    item.setData(Qt.UserRole, shape_data)
                    self.elements_list.addItem(item)
                
                # Trigger repaint
                self.drawing_overlay.update()
                
                self.status_bar.showMessage(
                    f"Loaded {len(space_rectangles)} space rectangles and {len(space_polygons)} space polygons", 2000
                )
                
        except Exception as e:
            print(f"Error loading space rectangles: {e}")
            # Don't show error to user as this is optional functionality
            
    def rebuild_elements_list(self, overlay_data):
        """Rebuild elements list from loaded data"""
        self.elements_list.clear()
        
        # Add rectangles
        for rect_data in overlay_data.get('rectangles', []):
            area_formatted = rect_data.get('area_formatted', f"{rect_data.get('area_real', 0):.0f} sf")
            item = QListWidgetItem(f"🔲 Rectangle - {area_formatted}")
            item.setData(Qt.UserRole, rect_data)
            self.elements_list.addItem(item)
            
        # Add components
        for comp_data in overlay_data.get('components', []):
            comp_type = comp_data.get('component_type', 'unknown')
            item = QListWidgetItem(f"🔧 {comp_type.upper()}")
            item.setData(Qt.UserRole, comp_data)
            self.elements_list.addItem(item)
            
        # Add segments
        for seg_data in overlay_data.get('segments', []):
            length_formatted = seg_data.get('length_formatted', f"{seg_data.get('length_real', 0):.1f} ft")
            item = QListWidgetItem(f"━ Duct - {length_formatted}")
            item.setData(Qt.UserRole, seg_data)
            self.elements_list.addItem(item)
            
        # Add measurements (if persistent)
        for meas_data in overlay_data.get('measurements', []):
            if meas_data.get('persistent', True):
                length_formatted = meas_data.get('length_formatted', f"{meas_data.get('length_real', 0):.1f} ft")
                item = QListWidgetItem(f"📏 Measurement - {length_formatted}")
                item.setData(Qt.UserRole, meas_data)
                self.elements_list.addItem(item)
                
        # Update displays
        self.update_elements_display()
            
    def export_elements(self):
        """Export drawing elements"""
        if self.drawing_overlay:
            data = self.drawing_overlay.get_elements_data()
            QMessageBox.information(self, "Export", f"Export functionality will save:\n{len(data['rectangles'])} rectangles\n{len(data['components'])} components\n{len(data['segments'])} segments")
            
    def clear_all_elements(self):
        """Clear all drawing elements"""
        if self.drawing_overlay:
            self.drawing_overlay.clear_all_elements()
            self.elements_list.clear()
            self.update_elements_display()

    def clear_unsaved_elements(self):
        """Clear only elements not registered to saved HVAC paths.

        Preserves the visuals for saved paths by delegating to the overlay's
        `clear_unsaved_elements` method. Also refreshes the elements list.
        """
        if self.drawing_overlay:
            self.drawing_overlay.clear_unsaved_elements()
            self.elements_list.clear()
            # Rebuild list from remaining overlay data
            overlay_data = self.drawing_overlay.get_elements_data()
            self.rebuild_elements_list(overlay_data)
            
    def clear_measurements(self):
        """Clear measurement lines"""
        if self.drawing_overlay:
            self.drawing_overlay.clear_measurements()
            self.update_elements_display()
    
    def cleanup_orphaned_polygons_manual(self):
        """Manually clean up orphaned polygon/rectangle DrawingElements on the current page.
        
        This removes all polygon and rectangle DrawingElements that don't have a 
        corresponding RoomBoundary at the same position. Use this to clean up 
        legacy orphaned elements from spaces that were deleted before the fix.
        """
        if not self.drawing:
            QMessageBox.warning(self, "Cleanup", "No drawing loaded.")
            return
        
        try:
            session = get_session()
            from models.space import RoomBoundary
            from models.drawing_elements import DrawingElement
            
            # Get all RoomBoundary positions for this drawing and page
            boundaries = session.query(RoomBoundary).filter(
                RoomBoundary.drawing_id == self.drawing.id,
                RoomBoundary.page_number == self.current_page_number
            ).all()
            
            boundary_positions = []
            for b in boundaries:
                boundary_positions.append({
                    'x': float(b.x_position or 0),
                    'y': float(b.y_position or 0),
                })
            
            # Get all polygon/rectangle DrawingElements on this page
            elements = session.query(DrawingElement).filter(
                DrawingElement.drawing_id == self.drawing.id,
                DrawingElement.page_number == self.current_page_number,
                DrawingElement.element_type.in_(['rectangle', 'polygon'])
            ).all()
            
            # Find orphaned elements (those not matching any RoomBoundary position)
            tolerance = 10.0
            orphaned_ids = []
            for elem in elements:
                elem_x = float(elem.x_position or 0)
                elem_y = float(elem.y_position or 0)
                
                has_matching_boundary = False
                for bp in boundary_positions:
                    if abs(elem_x - bp['x']) <= tolerance and abs(elem_y - bp['y']) <= tolerance:
                        has_matching_boundary = True
                        break
                
                if not has_matching_boundary:
                    orphaned_ids.append(elem.id)
            
            if not orphaned_ids:
                QMessageBox.information(self, "Cleanup Complete", 
                    f"No orphaned polygons found on page {self.current_page_number}.\n\n"
                    f"Found {len(boundary_positions)} spaces with matching RoomBoundaries.")
                session.close()
                return
            
            # Confirm with user
            reply = QMessageBox.question(
                self,
                "Confirm Cleanup",
                f"Found {len(orphaned_ids)} orphaned polygon(s) on page {self.current_page_number}.\n\n"
                f"These are polygons that don't have a corresponding saved space (RoomBoundary).\n"
                f"They may be from spaces that were deleted before the fix was applied.\n\n"
                f"Delete these orphaned elements?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No
            )
            
            if reply != QMessageBox.Yes:
                session.close()
                return
            
            # Delete orphaned elements
            deleted_count = session.query(DrawingElement).filter(
                DrawingElement.id.in_(orphaned_ids)
            ).delete(synchronize_session=False)
            session.commit()
            session.close()
            
            # Refresh the drawing to show the cleanup
            if self.drawing_overlay:
                self.drawing_overlay.clear_all_elements()
            self.load_saved_elements()
            self.load_space_rectangles()
            
            QMessageBox.information(self, "Cleanup Complete", 
                f"Deleted {deleted_count} orphaned polygon(s) from page {self.current_page_number}.\n\n"
                f"The drawing has been refreshed.")
            
        except Exception as e:
            QMessageBox.critical(self, "Cleanup Error", f"Failed to clean up orphaned elements:\n{str(e)}")
            
    def fit_width(self):
        """Fit PDF to width"""
        if self.pdf_viewer:
            self.pdf_viewer.fit_width()
            
    def fit_page(self):
        """Fit PDF to page"""
        if self.pdf_viewer:
            self.pdf_viewer.fit_page()
            
    def toggle_grid(self):
        """Toggle grid display"""
        if self.drawing_overlay:
            self.drawing_overlay.toggle_grid()
            
    def toggle_measurements(self):
        """Toggle measurement display"""
        if self.drawing_overlay:
            self.drawing_overlay.toggle_measurements()
            
    def set_scale(self):
        """Open scale setting dialog"""
        dialog = ScaleDialog(self, self.scale_manager)
        dialog.exec()
        
    def calibrate_scale(self):
        """Start scale calibration wizard - guided flow to draw reference line and enter length"""
        if not self.drawing_overlay:
            QMessageBox.warning(self, "Error", "Please open a drawing first.")
            return
        
        # Enter calibration mode
        self._calibration_mode = True
        
        # Store the current measurement count so we know when a new one is added
        self._calibration_start_measurement_count = len(self.drawing_overlay.measurements)
        
        # Switch to measure tool
        self.set_drawing_tool(ToolType.MEASURE)
        
        # Update status to guide user
        self.status_bar.showMessage("📏 CALIBRATION: Draw a line along a known dimension on the drawing", 0)
        
        # Show instruction dialog
        QMessageBox.information(
            self, 
            "Scale Calibration - Step 1 of 2",
            "Draw a reference line on a known dimension:\n\n"
            "1. Click and drag to draw a line along a dimension\n"
            "   you know the real-world length of\n"
            "   (e.g., a wall, door, or dimension line)\n\n"
            "2. After drawing, you'll enter the actual length.\n\n"
            "Click OK to begin drawing."
        )
    
    def _complete_calibration_from_measurement(self):
        """Complete calibration after user draws a reference line"""
        if not self.drawing_overlay or not self.drawing_overlay.measurements:
            self._calibration_mode = False
            QMessageBox.warning(self, "Error", "No measurement found. Please try again.")
            return
        
        # Get the most recent measurement (the one just drawn)
        last_measurement = self.drawing_overlay.measurements[-1]
        pixel_distance = last_measurement.get('length_pixels', 0)
        
        # Ask user for the real-world distance
        from PySide6.QtWidgets import QInputDialog
        real_distance, ok = QInputDialog.getDouble(
            self, 
            "Scale Calibration - Step 2 of 2",
            "Enter the real-world length of the line you just drew:\n\n"
            "(This should match a known dimension on the drawing)",
            25.0, 0.1, 10000.0, 2
        )
        
        if ok and real_distance > 0:
            # Calibrate the scale
            success = self.scale_manager.calibrate_from_known_measurement(
                pixel_distance, real_distance, self.scale_manager.scale_string)
            
            if success:
                QMessageBox.information(
                    self, 
                    "Calibration Complete ✓",
                    f"Scale calibrated successfully!\n\n"
                    f"Reference: {pixel_distance:.0f} pixels = {real_distance:.1f} feet\n"
                    f"Scale ratio: {self.scale_manager.scale_ratio:.2f} pixels/foot\n\n"
                    f"All measurements will now use this scale."
                )
                
                # Remove the calibration measurement line (it was just for calibration)
                if self.drawing_overlay.measurements:
                    self.drawing_overlay.measurements.pop()
                    self.drawing_overlay.update()
                
                # Update the display and save
                self.update_elements_display()
                self.save_drawing_to_db()
                
                self.status_bar.showMessage("Scale calibrated successfully!", 5000)
            else:
                QMessageBox.warning(self, "Error", "Failed to calibrate scale. Please try again.")
        else:
            self.status_bar.showMessage("Calibration cancelled", 3000)
        
        # Exit calibration mode
        self._calibration_mode = False
        
    def element_selected(self):
        """Handle element list selection change"""
        current_item = self.elements_list.currentItem()
        
        if current_item:
            element_data = current_item.data(Qt.UserRole)
            element_type = element_data.get('type') if element_data else None
            
            # Enable appropriate buttons
            self.create_room_btn.setEnabled(element_type in ['rectangle', 'polygon'])
            self.create_path_btn.setEnabled(element_type in ['component', 'segment'])
            self.delete_element_btn.setEnabled(True)
            
            if element_type in ['rectangle', 'polygon']:
                self.selected_rectangle = element_data
            elif element_type in ['component', 'segment']:
                self.selected_hvac_element = element_data
        else:
            self.create_room_btn.setEnabled(False)
            self.create_path_btn.setEnabled(False)
            self.delete_element_btn.setEnabled(False)
            self.selected_rectangle = None
            self.selected_hvac_element = None
            
    def show_element_context_menu(self, position):
        """Show context menu for element list"""
        item = self.elements_list.itemAt(position)
        if not item:
            return
        
        element_data = item.data(Qt.UserRole)
        element_type = element_data.get('type') if element_data else None
        
        from PySide6.QtWidgets import QMenu
        
        menu = QMenu(self)
        
        if element_type in ['rectangle', 'polygon']:
            create_room_action = menu.addAction("🏠 Create Room/Space")
            if element_type == 'rectangle':
                create_room_action.triggered.connect(lambda: self.create_room_from_rectangle(element_data))
            else:
                create_room_action.triggered.connect(lambda: self.create_room_from_polygon(element_data))
        elif element_type in ['component', 'segment']:
            create_path_action = menu.addAction("🔀 Create HVAC Path")
            create_path_action.triggered.connect(lambda: self.create_path_from_element(element_data))
        
        menu.addSeparator()
        delete_action = menu.addAction("🗑️ Delete Element")
        delete_action.triggered.connect(lambda: self.delete_element(item))
        
        menu.exec_(self.elements_list.mapToGlobal(position))
        
    def create_room_from_selected(self):
        """Create room from selected rectangle"""
        if self.selected_rectangle:
            if self.selected_rectangle.get('type') == 'polygon':
                self.create_room_from_polygon(self.selected_rectangle)
            else:
                self.create_room_from_rectangle(self.selected_rectangle)
    
    def create_path_from_selected(self):
        """Create HVAC path from selected component or segment"""
        if self.selected_hvac_element:
            self.create_path_from_element(self.selected_hvac_element)
            
    def create_path_from_element(self, element_data):
        """Create HVAC path from a selected component or segment"""
        if not element_data:
            QMessageBox.warning(self, "Error", "No HVAC element data available.")
            return
            
        element_type = element_data.get('type')
        
        if element_type == 'component':
            self.create_path_from_component(element_data)
        elif element_type == 'segment':
            self.create_path_from_segment(element_data)
        else:
            QMessageBox.warning(self, "Error", "Selected element is not a valid HVAC component or segment.")
            
    def create_path_from_component(self, component_data):
        """Create HVAC path starting from a selected component"""
        try:
            # Get all components and segments from drawing
            overlay_data = self.drawing_overlay.get_elements_data() if self.drawing_overlay else {}
            components = overlay_data.get('components', [])
            segments = overlay_data.get('segments', [])
            
            if len(components) < 2:
                QMessageBox.information(self, "Create HVAC Path", 
                                       "Need at least 2 HVAC components to create a path.\n"
                                       "Use the Component tool to place more HVAC equipment.")
                return
            
            # Find connected components through segments
            connected_components = self.find_connected_components(component_data, components, segments)
            
            if len(connected_components) < 2:
                QMessageBox.information(self, "Create HVAC Path",
                                       "Selected component is not connected to other components.\n"
                                       "Use the Segment tool to connect HVAC components.")
                return
            
            # Create path from connected components
            self.create_hvac_path_from_components(connected_components, segments)
            
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to create HVAC path from component:\n{str(e)}")
    
    def create_path_from_segment(self, segment_data):
        """Create HVAC path from a selected segment"""
        try:
            # Get all components and segments from drawing
            overlay_data = self.drawing_overlay.get_elements_data() if self.drawing_overlay else {}
            components = overlay_data.get('components', [])
            segments = overlay_data.get('segments', [])
            
            if len(components) < 2:
                QMessageBox.information(self, "Create HVAC Path", 
                                       "Need at least 2 HVAC components to create a path.\n"
                                       "Use the Component tool to place HVAC equipment.")
                return
            
            # Find the path that includes this segment
            path_components = self.find_path_from_segment(segment_data, components, segments)
            
            if len(path_components) < 2:
                QMessageBox.information(self, "Create HVAC Path",
                                       "Selected segment is not part of a complete path.\n"
                                       "Ensure components are properly connected.")
                return
            
            # Create path from found components
            self.create_hvac_path_from_components(path_components, segments)
            
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to create HVAC path from segment:\n{str(e)}")
    
    def find_connected_components(self, start_component, all_components, all_segments):
        """Find all components connected to the start component through segments"""
        logger.debug("DEBUG: Finding connected components for %s", start_component.get('component_type', 'unknown'))
        logger.debug("DEBUG: Total segments: %s", len(all_segments))
        
        connected = [start_component]
        visited_ids = set()
        to_visit = [start_component]
        
        # Get unique identifier for component (use position as fallback)
        def get_component_id(comp):
            return comp.get('id', f"{comp.get('x', 0)}_{comp.get('y', 0)}")
        
        while to_visit:
            current = to_visit.pop(0)
            current_id = get_component_id(current)
            
            if current_id in visited_ids:
                continue
                
            visited_ids.add(current_id)
            
            # Find segments connected to this component
            for i, segment in enumerate(all_segments):
                logger.debug("DEBUG: Checking segment %s: from_component=%s, to_component=%s", i, segment.get('from_component') is not None, segment.get('to_component') is not None)
                
                # Check if segment connects to current component
                if (segment.get('from_component') == current or 
                    segment.get('to_component') == current):
                    
                    logger.debug("DEBUG: Found connected segment %s", i)
                    
                    # Find the other component in this segment
                    other_component = None
                    if segment.get('from_component') == current:
                        other_component = segment.get('to_component')
                    else:
                        other_component = segment.get('from_component')
                    
                    if other_component:
                        other_id = get_component_id(other_component)
                        if other_id not in visited_ids:
                            logger.debug("DEBUG: Adding connected component: %s", other_component.get('component_type', 'unknown'))
                            connected.append(other_component)
                            to_visit.append(other_component)
        
        logger.debug("DEBUG: Found %s connected components", len(connected))
        return connected
    
    def find_path_from_segment(self, start_segment, all_components, all_segments):
        """Find all components in the path that includes the start segment"""
        # Start with components connected by this segment
        path_components = []
        
        from_comp = start_segment.get('from_component')
        to_comp = start_segment.get('to_component')
        
        if from_comp:
            path_components.append(from_comp)
        if to_comp:
            path_components.append(to_comp)
        
        # Get unique identifier for component (use position as fallback)
        def get_component_id(comp):
            return comp.get('id', f"{comp.get('x', 0)}_{comp.get('y', 0)}")
        
        # Get unique identifier for segment (use start/end points as fallback)
        def get_segment_id(seg):
            from_comp = seg.get('from_component', {})
            to_comp = seg.get('to_component', {})
            from_id = get_component_id(from_comp) if from_comp else 'none'
            to_id = get_component_id(to_comp) if to_comp else 'none'
            return f"{from_id}_{to_id}"
        
        # Expand the path by finding connected segments
        visited_segment_ids = {get_segment_id(start_segment)}
        to_visit_segments = [start_segment]
        
        while to_visit_segments:
            current_segment = to_visit_segments.pop(0)
            
            # Find segments that connect to components in this segment
            for segment in all_segments:
                segment_id = get_segment_id(segment)
                if segment_id in visited_segment_ids:
                    continue
                    
                # Check if this segment connects to any component in our path
                segment_from = segment.get('from_component')
                segment_to = segment.get('to_component')
                
                # Check if any component in this segment is in our path
                path_component_ids = {get_component_id(comp) for comp in path_components}
                segment_from_id = get_component_id(segment_from) if segment_from else None
                segment_to_id = get_component_id(segment_to) if segment_to else None
                
                if (segment_from_id in path_component_ids or segment_to_id in path_component_ids):
                    visited_segment_ids.add(segment_id)
                    to_visit_segments.append(segment)
                    
                    # Add new components to path
                    if segment_from and segment_from_id not in path_component_ids:
                        path_components.append(segment_from)
                    if segment_to and segment_to_id not in path_component_ids:
                        path_components.append(segment_to)
        
        return path_components

    def order_segments_by_connectivity(self, segments, components):
        """
        Order segments by connectivity, traversing from source to terminal.
        Returns segments in traversal order for proper path sequence.
        """
        if not segments:
            return []
        
        # Get unique identifier for component
        def get_component_id(comp):
            if not comp:
                return None
            return comp.get('id', f"{comp.get('x', 0)}_{comp.get('y', 0)}")
        
        # Build adjacency: from_component_id -> segment
        from_map = {}
        to_set = set()
        
        for seg in segments:
            from_comp = seg.get('from_component')
            to_comp = seg.get('to_component')
            from_id = get_component_id(from_comp)
            to_id = get_component_id(to_comp)
            
            if from_id:
                from_map[from_id] = seg
            if to_id:
                to_set.add(to_id)
        
        # Find start component (a 'from' that is never a 'to')
        start_id = None
        for seg in segments:
            from_comp = seg.get('from_component')
            from_id = get_component_id(from_comp)
            if from_id and from_id not in to_set:
                start_id = from_id
                break
        
        # Fall back to first segment's from_component if no clear start
        if not start_id and segments:
            from_comp = segments[0].get('from_component')
            start_id = get_component_id(from_comp)
        
        if not start_id:
            return segments  # Can't determine order, return as-is
        
        # Traverse chain from start
        ordered = []
        visited = set()
        current_id = start_id
        
        max_iterations = len(segments) + 2
        iterations = 0
        
        while current_id and iterations < max_iterations:
            iterations += 1
            
            seg = from_map.get(current_id)
            if not seg:
                break
            
            # Prevent loops
            seg_id = id(seg)
            if seg_id in visited:
                break
            visited.add(seg_id)
            
            ordered.append(seg)
            
            # Move to next component
            to_comp = seg.get('to_component')
            current_id = get_component_id(to_comp)
        
        # Add any remaining segments not yet in ordered list
        for seg in segments:
            if seg not in ordered:
                ordered.append(seg)
        
        return ordered
    
    def create_hvac_path_from_components(self, components, segments):
        """Create HVAC path from a list of connected components"""
        try:
            # Add drawing ID and page number to components
            for comp in components:
                comp['drawing_id'] = self.drawing.id
                comp['page_number'] = self.current_page_number
            
            # Filter segments that connect to any components in our path
            # Be permissive: include a segment if EITHER endpoint is in the path's component set.
            # The calculator later validates and creates DB segments only when at least one
            # endpoint is resolvable, so over-including here is safe and avoids false negatives
            # due to identity/equality nuances in dicts.
            path_segments = []
            logger.debug("DEBUG: Preparing path from %s components and %s segments (pre-filter)", len(components), len(segments))
            for i, segment in enumerate(segments):
                from_comp = segment.get('from_component')
                to_comp = segment.get('to_component')
                include = False
                if from_comp and from_comp in components:
                    include = True
                if to_comp and to_comp in components:
                    include = True
                if include:
                    path_segments.append(segment)
                else:
                    # Extra permissive fallback: include if either endpoint matches by position/type
                    def comp_matches(c):
                        if not c:
                            return False
                        for cmp in components:
                            if (cmp.get('x') == c.get('x') and cmp.get('y') == c.get('y') and 
                                cmp.get('component_type') == c.get('component_type')):
                                return True
                        return False
                    if comp_matches(from_comp) or comp_matches(to_comp):
                        path_segments.append(segment)
                        include = True
                logger.debug("DEBUG: Segment %s filter include=%s", i, include)
            logger.debug("DEBUG: path_segments after filter: %s", len(path_segments))
            
            # Order segments by connectivity for proper path sequence
            ordered_segments = self.order_segments_by_connectivity(path_segments, components)
            logger.debug("DEBUG: Ordered %s segments by connectivity", len(ordered_segments))
            
            # Open HVAC path dialog with drawing data
            from ui.dialogs.hvac_path_dialog import HVACPathDialog
            dialog = HVACPathDialog(self, self.project_id)
            
            # Connect to path_saved signal to handle registration
            def on_path_saved(saved_path):
                """Handle newly saved path by registering elements with drawing overlay and persisting them"""
                try:
                    if self.drawing_overlay and saved_path:
                        # Temporarily disable clearing to prevent race conditions
                        self.drawing_overlay.disable_clearing_temporarily()
                        
                        logger.debug("DEBUG: Registering saved path %s with drawing overlay", saved_path.id)
                        
                        # Save drawing elements linked to the path for persistent storage
                        try:
                            self.save_path_drawing_elements(
                                saved_path.id,
                                dialog.drawing_components or [],
                                dialog.drawing_segments or []
                            )
                        except Exception as save_e:
                            logger.debug("DEBUG: Could not save path drawing elements: %s", save_e)
                        
                        # Use the robust registration method
                        self.register_existing_path_elements(saved_path)
                        
                        # Ensure the path is visible
                        self.drawing_overlay.set_visible_paths([saved_path.id])
                        self.drawing_overlay.update()
                        
                        self.drawing_overlay.enable_clearing()

                    # Trigger adjacency engine after path save
                    QTimer.singleShot(200, self._trigger_adjacency_engine)
                except Exception as e:
                    print(f"ERROR: Failed to register saved path with overlay: {e}")
                    if hasattr(self, 'drawing_overlay') and self.drawing_overlay:
                        self.drawing_overlay.enable_clearing()
            
            dialog.path_saved.connect(on_path_saved)
            dialog.set_drawing_data(components, ordered_segments, self.drawing.id, self.current_page_number)

            def on_dialog_finished(result, _dialog=dialog, _components=components, _segments=ordered_segments):
                if result == QDialog.Accepted:
                    hvac_path = _dialog.path

                    path_info = f"Successfully created HVAC path: {hvac_path.name}\n\n"
                    path_info += f"Components: {len(_components)}\n"
                    path_info += f"Segments: {len(_segments)}\n"

                    if hvac_path.calculated_noise:
                        path_info += f"Noise Level: {hvac_path.noise_display()}\n"
                        path_info += f"NC Rating: {hvac_path.nc_display()}\n\n"
                    else:
                        path_info += "Noise calculation pending\n\n"

                    path_info += "Path elements will remain visible on the drawing."

                    QMessageBox.information(self, "HVAC Path Created", path_info)

                    self.status_bar.showMessage(
                        f"Created HVAC path '{hvac_path.name}' with {len(_components)} components", 5000
                    )
                    self.add_single_path_to_ui(hvac_path)
                    try:
                        self.paths_updated.emit()
                    except Exception:
                        pass

                if hasattr(self, '_open_hvac_dialogs'):
                    self._open_hvac_dialogs.discard(_dialog)

            dialog.finished.connect(on_dialog_finished)
            if not hasattr(self, '_open_hvac_dialogs'):
                self._open_hvac_dialogs = set()
            self._open_hvac_dialogs.add(dialog)
            dialog.show()

        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to create HVAC path:\n{str(e)}")
    
    def clear_used_elements_from_overlay(self, used_components, used_segments):
        """Remove components and segments that were used in path creation from the overlay.
        
        This now uses clear_unsaved_elements() which respects registered path elements,
        ensuring that elements belonging to saved paths are not removed.
        """
        try:
            if not self.drawing_overlay:
                return
            
            logger.debug("DEBUG: Clearing %s components and %s segments from overlay", len(used_components), len(used_segments))
            
            # Count elements before clearing
            components_before = len(self.drawing_overlay.components)
            segments_before = len(self.drawing_overlay.segments)
            
            # Use the enhanced clear_unsaved_elements method that respects registered paths
            # This will only remove elements that are NOT registered to any saved path
            self.drawing_overlay.clear_unsaved_elements()
            
            # Count elements after clearing
            components_after = len(self.drawing_overlay.components)
            segments_after = len(self.drawing_overlay.segments)
            
            components_removed = components_before - components_after
            segments_removed = segments_before - segments_after
            
            logger.debug("DEBUG: Actually removed %s components and %s segments", components_removed, segments_removed)
            
            # Refresh the elements list display
            overlay_data = self.drawing_overlay.get_elements_data()
            self.rebuild_elements_list(overlay_data)
            self.update_elements_display()
            
            # Update status
            if components_removed > 0 or segments_removed > 0:
                self.status_bar.showMessage(f"Removed {components_removed} components and {segments_removed} segments from drawing", 3000)
            else:
                self.status_bar.showMessage("All elements preserved as part of saved path", 3000)
            
        except Exception as e:
            print(f"Warning: Failed to clear used elements: {e}")
            QMessageBox.warning(self, "Cleanup Warning", f"Path created successfully, but failed to clean up drawing elements:\n{str(e)}")
            
    def create_room_from_rectangle(self, rectangle_data):
        """Create a room/space from rectangle data"""
        if not rectangle_data:
            QMessageBox.warning(self, "Error", "No rectangle data available.")
            return
            
        try:
            # Open room properties dialog
            dialog = RoomPropertiesDialog(self, rectangle_data, self.scale_manager)
            dialog.space_created.connect(self.handle_space_created)
            dialog.exec()
            
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to create room properties dialog:\n{str(e)}")
            
    def handle_space_created(self, space_data):
        """Handle space creation from room properties dialog"""
        session = None
        try:
            session = get_session()
            
            # Create space record with drawing and drawing set association
            space = Space(
                project_id=self.project_id,
                drawing_id=self.drawing.id if self.drawing else None,  # Set drawing_id directly
                drawing_set_id=self.drawing.drawing_set_id if self.drawing else None,  # Also set drawing_set_id
                name=space_data['name'],
                description=space_data['description'],
                floor_area=space_data['floor_area'],
                ceiling_height=space_data['ceiling_height'],
                volume=space_data.get('volume', 0),
                wall_area=space_data.get('wall_area', 0),
                target_rt60=space_data['target_rt60'],
                ceiling_material=space_data['ceiling_material'],
                wall_material=space_data['wall_material'],
                floor_material=space_data['floor_material']
            )
            
            session.add(space)
            session.flush()
            
            # Set up multiple materials if available
            from models.space import SurfaceType
            if hasattr(space_data, 'ceiling_materials'):
                space.set_surface_materials(SurfaceType.CEILING, space_data['ceiling_materials'], session)
            if hasattr(space_data, 'wall_materials'):
                space.set_surface_materials(SurfaceType.WALL, space_data['wall_materials'], session)
            if hasattr(space_data, 'floor_materials'):
                space.set_surface_materials(SurfaceType.FLOOR, space_data['floor_materials'], session)
            
            # Calculate RT60
            rt60_results = self.rt60_calculator.calculate_space_rt60(space_data)
            calculated_rt60 = None
            if rt60_results and 'rt60' in rt60_results:
                space.calculated_rt60 = rt60_results['rt60']
                calculated_rt60 = rt60_results['rt60']
                
            # Create room boundary record (rectangle or polygon)
            shape_data = space_data.get('rectangle_data', {})
            if shape_data and self.drawing:
                # Get PDF page dims and floor label for adjacency detection
                page_dims = self._get_current_pdf_page_dims()
                dp = self._get_or_create_drawing_page(session)
                current_floor_label = dp.floor_label if dp else None

                if shape_data.get('type') == 'polygon':
                    import json
                    try:
                        z = float(shape_data.get('saved_zoom') or getattr(getattr(self, 'pdf_viewer', None), 'zoom_factor', None) or 1.0)
                    except Exception:
                        z = 1.0
                    if z <= 0:
                        z = 1.0
                    x = int((shape_data.get('x', 0) or 0) / z)
                    y = int((shape_data.get('y', 0) or 0) / z)
                    w = int(max(1, (shape_data.get('width', 1) or 1) / z))
                    h = int(max(1, (shape_data.get('height', 1) or 1) / z))
                    pts = []
                    for p in (shape_data.get('points', []) or []):
                        try:
                            pts.append({
                                "x": float(p.get("x", 0)) / z,
                                "y": float(p.get("y", 0)) / z,
                            })
                        except Exception:
                            pts.append({"x": 0, "y": 0})
                    boundary = RoomBoundary(
                        space_id=space.id,
                        drawing_id=self.drawing.id,
                        page_number=self.current_page_number,
                        x_position=x,
                        y_position=y,
                        width=w,
                        height=h,
                        pdf_x=float(x),
                        pdf_y=float(y),
                        pdf_width=float(w),
                        pdf_height=float(h),
                        pdf_polygon_pts=json.dumps(pts),
                        pdf_page_width=page_dims[0] if page_dims else None,
                        pdf_page_height=page_dims[1] if page_dims else None,
                        floor_label=current_floor_label,
                        calculated_area=shape_data.get('area_real', 0),
                        polygon_points=json.dumps(pts)
                    )
                else:
                    # Rectangle boundary: persist in base PDF pixels (= PDF points at zoom=1)
                    try:
                        z = float(shape_data.get('saved_zoom') or getattr(getattr(self, 'pdf_viewer', None), 'zoom_factor', None) or 1.0)
                    except Exception:
                        z = 1.0
                    if z <= 0:
                        z = 1.0
                    bx = float(shape_data.get('x', 0) or 0) / z
                    by = float(shape_data.get('y', 0) or 0) / z
                    bw = float(shape_data.get('width', 0) or 0) / z
                    bh = float(shape_data.get('height', 0) or 0) / z
                    boundary = RoomBoundary(
                        space_id=space.id,
                        drawing_id=self.drawing.id,
                        page_number=self.current_page_number,
                        x_position=bx,
                        y_position=by,
                        width=bw,
                        height=bh,
                        pdf_x=bx,
                        pdf_y=by,
                        pdf_width=bw,
                        pdf_height=bh,
                        pdf_page_width=page_dims[0] if page_dims else None,
                        pdf_page_height=page_dims[1] if page_dims else None,
                        floor_label=current_floor_label,
                        calculated_area=shape_data.get('area_real', 0)
                    )
                
                session.add(boundary)
            
            session.commit()
            session.close()

            # Trigger adjacency engine after space creation
            QTimer.singleShot(200, self._trigger_adjacency_engine)

            # Update UI with enhanced feedback
            rt60_display = f"{calculated_rt60:.2f} seconds" if calculated_rt60 else "Not calculated"
            
            # Show detailed success message with next steps
            next_steps = (
                "\n💡 Next Steps:\n"
                "• Edit space properties to set materials\n"
                "• Add HVAC components and connect with ducts\n"
                "• View results in the main project dashboard"
            )
            
            # Build drawing info string
            drawing_info = f"📋 Drawing: {self.drawing.name if self.drawing else 'None'}"
            if self.drawing:
                try:
                    if getattr(self.drawing, "drawing_set", None):
                        drawing_info += f"\n📁 Drawing Set: {self.drawing.drawing_set.name}"
                except Exception:
                    # Avoid crashing the success dialog due to detached session
                    pass
            
            QMessageBox.information(
                self, 
                "✅ Space Created Successfully!", 
                f"Space '{space_data['name']}' has been created and linked to this drawing.\n\n"
                f"📏 Dimensions:\n"
                f"  • Area: {space_data['floor_area']:.1f} sf\n"
                f"  • Volume: {space_data.get('volume', 0):.1f} cf\n"
                f"  • Height: {space_data['ceiling_height']:.1f} ft\n\n"
                f"🔊 Acoustics:\n"
                f"  • Target RT60: {space_data['target_rt60']:.1f} seconds\n"
                f"  • Calculated RT60: {rt60_display}\n\n"
                f"{drawing_info}"
                f"{next_steps}"
            )
            
            # Update status bar
            self.status_bar.showMessage(f"Created space '{space_data['name']}' with {space_data['floor_area']:.0f} sf", 5000)
            
            # Update rectangle to show it's now a space
            self.update_elements_after_space_creation(space_data['name'])
            
            # Refresh the saved spaces list to show the new space
            self.load_saved_spaces()
            if hasattr(self, 'spaces_panel') and self.spaces_panel:
                self.spaces_panel.refresh()
        
        except Exception as e:
            if session is not None:
                session.rollback()
                session.close()
            QMessageBox.critical(self, "Error", f"Failed to create space:\n{str(e)}")
            
    def update_elements_after_space_creation(self, space_name):
        """Update elements list and drawing overlay after space creation"""
        # Find and update the rectangle item in the elements list
        for i in range(self.elements_list.count()):
            item = self.elements_list.item(i)
            element_data = item.data(Qt.UserRole)
            
            if element_data and element_data.get('type') in ['rectangle', 'polygon']:
                # Check if this is the rectangle we just converted
                if element_data == self.selected_rectangle:
                    # Update item text to show it's now a space
                    area_text = element_data.get('area_formatted', '')
                    item.setText(f"🏠 {space_name} - {area_text}")
                    
                    # Update element data to mark as converted
                    element_data['converted_to_space'] = True
                    element_data['space_name'] = space_name
                    item.setData(Qt.UserRole, element_data)
                    break
        
        # Update drawing overlay to show visual changes
        if self.drawing_overlay and self.selected_rectangle:
            if self.selected_rectangle.get('type') == 'polygon':
                for poly in self.drawing_overlay.polygons:
                    if poly == self.selected_rectangle:
                        poly['converted_to_space'] = True
                        poly['space_name'] = space_name
                        break
            else:
                for rect_data in self.drawing_overlay.rectangles:
                    if rect_data == self.selected_rectangle:
                        rect_data['converted_to_space'] = True
                        rect_data['space_name'] = space_name
                        break
            
            # Trigger repaint to show the rectangle in green with space name
            self.drawing_overlay.update()
                    
        # Clear selection
        self.elements_list.clearSelection()
        self.selected_rectangle = None
        
    def delete_selected_element(self):
        """Delete the selected element"""
        current_item = self.elements_list.currentItem()
        if current_item:
            self.delete_element(current_item)
            
    def delete_element(self, item):
        """Delete an element from the list and overlay"""
        element_data = item.data(Qt.UserRole)
        element_type = element_data.get('type') if element_data else None
        
        # Confirm deletion
        reply = QMessageBox.question(self, "Confirm Deletion", 
                                   f"Delete this {element_type}?",
                                   QMessageBox.Yes | QMessageBox.No,
                                   QMessageBox.No)
        
        if reply == QMessageBox.Yes:
            # Remove from overlay (simplified - would need element ID tracking)
            if self.drawing_overlay and element_type:
                if element_type == 'rectangle':
                    # Find and remove from rectangles list
                    rectangles = self.drawing_overlay.rectangles
                    for i, rect in enumerate(rectangles):
                        if rect == element_data:
                            rectangles.pop(i)
                            break
                elif element_type == 'component':
                    # Find and remove from components list
                    components = self.drawing_overlay.components
                    for i, comp in enumerate(components):
                        if comp == element_data:
                            components.pop(i)
                            break
                elif element_type == 'segment':
                    # Find and remove from segments list
                    segments = self.drawing_overlay.segments
                    for i, seg in enumerate(segments):
                        if seg == element_data:
                            segments.pop(i)
                            break
                elif element_type == 'measurement':
                    # Find and remove from measurements list
                    measurements = self.drawing_overlay.measurements
                    for i, meas in enumerate(measurements):
                        if meas == element_data:
                            measurements.pop(i)
                            break
                            
                self.drawing_overlay.update()
                
            # Remove from list
            row = self.elements_list.row(item)
            self.elements_list.takeItem(row)
            
            # Update displays
            self.update_elements_display()
            
    def create_hvac_path_from_drawing(self):
        """Create HVAC path from drawing elements using the dialog"""
        try:
            # Get HVAC components and segments from drawing elements
            overlay_data = self.drawing_overlay.get_elements_data() if self.drawing_overlay else {}
            components = overlay_data.get('components', [])
            segments = overlay_data.get('segments', [])
            
            logger.debug("DEBUG: create_hvac_path_from_drawing - Found %s components and %s segments", len(components), len(segments))
            
            # Debug: Print component details
            for i, comp in enumerate(components):
                logger.debug("DEBUG: Component %s: %s at (%s, %s)", i, comp.get('component_type', 'unknown'), comp.get('x', 0), comp.get('y', 0))
            
            # Debug: Print segment details
            for i, seg in enumerate(segments):
                logger.debug("DEBUG: Segment %s: from_component=%s, to_component=%s", i, seg.get('from_component') is not None, seg.get('to_component') is not None)
                if seg.get('from_component'):
                    logger.debug("DEBUG:   From: %s at (%s, %s)", seg['from_component'].get('component_type', 'unknown'), seg['from_component'].get('x', 0), seg['from_component'].get('y', 0))
                if seg.get('to_component'):
                    logger.debug("DEBUG:   To: %s at (%s, %s)", seg['to_component'].get('component_type', 'unknown'), seg['to_component'].get('x', 0), seg['to_component'].get('y', 0))
            
            if len(components) < 2:
                QMessageBox.information(self, "Create HVAC Path", 
                                       "Need at least 2 HVAC components to create a path.\n"
                                       "Use the Component tool to place HVAC equipment.")
                return
            
            if len(segments) == 0:
                QMessageBox.information(self, "Create HVAC Path",
                                       "Need at least 1 segment connection between components.\n"
                                       "Use the Segment tool to connect HVAC components.")
                return
            
            # Open HVAC path dialog with drawing data
            from ui.dialogs.hvac_path_dialog import HVACPathDialog
            dialog = HVACPathDialog(self, self.project_id)
            
            # Connect to path_saved signal to handle registration
            def on_path_saved(saved_path):
                """Handle newly saved path by registering elements with drawing overlay"""
                try:
                    # Re-register the ORIGINAL drawing elements with the saved path ID
                    # This ensures the visual segments remain visible and clickable
                    if self.drawing_overlay and saved_path:
                        # Temporarily disable clearing to prevent race conditions
                        self.drawing_overlay.disable_clearing_temporarily()
                        
                        logger.debug("DEBUG: Registering saved path %s with drawing overlay", saved_path.id)
                        
                        # Find the actual overlay segments that match our drawing segments
                        # to ensure we register the correct object instances
                        overlay_components = []
                        overlay_segments = []
                        
                        # Match components by position and type
                        for comp_data in components:
                            for overlay_comp in self.drawing_overlay.components:
                                if (overlay_comp.get('x') == comp_data.get('x') and 
                                    overlay_comp.get('y') == comp_data.get('y') and
                                    overlay_comp.get('component_type') == comp_data.get('component_type')):
                                    overlay_components.append(overlay_comp)
                                    break
                        
                        # Match segments by start/end positions
                        for seg_data in segments:
                            for overlay_seg in self.drawing_overlay.segments:
                                if (abs(overlay_seg.get('start_x', 0) - seg_data.get('start_x', 0)) < 5 and
                                    abs(overlay_seg.get('start_y', 0) - seg_data.get('start_y', 0)) < 5 and
                                    abs(overlay_seg.get('end_x', 0) - seg_data.get('end_x', 0)) < 5 and
                                    abs(overlay_seg.get('end_y', 0) - seg_data.get('end_y', 0)) < 5):
                                    overlay_segments.append(overlay_seg)
                                    break
                        
                        # Register the actual overlay elements, not copies
                        self.drawing_overlay.register_path_elements(saved_path.id, overlay_components, overlay_segments)
                        
                        # Ensure the path is visible
                        self.drawing_overlay.set_visible_paths([saved_path.id])
                        
                        logger.debug("DEBUG: Successfully registered path %s with %s components and %s segments", saved_path.id, len(overlay_components), len(overlay_segments))
                        
                        # Update overlay to reflect the registered path
                        self.drawing_overlay.update()
                        
                        # Re-enable clearing now that registration is complete
                        self.drawing_overlay.enable_clearing()
                        
                except Exception as e:
                    print(f"ERROR: Failed to register saved path with overlay: {e}")
                    # Make sure to re-enable clearing even if there was an error
                    if hasattr(self, 'drawing_overlay') and self.drawing_overlay:
                        self.drawing_overlay.enable_clearing()
            
            # Connect the signal before opening dialog
            dialog.path_saved.connect(on_path_saved)

            # Pass drawing data to the dialog
            dialog.set_drawing_data(components, segments, self.drawing.id, self.current_page_number)

            def on_dialog_finished_2(result, _dialog=dialog):
                if result == QDialog.Accepted:
                    QMessageBox.information(
                        self, "HVAC Path Created",
                        f"Successfully created HVAC path: {_dialog.path.name if _dialog.path else 'Unknown'}"
                    )
                    self.load_saved_paths()
                    self.paths_updated.emit()

                if hasattr(self, '_open_hvac_dialogs'):
                    self._open_hvac_dialogs.discard(_dialog)

            dialog.finished.connect(on_dialog_finished_2)
            if not hasattr(self, '_open_hvac_dialogs'):
                self._open_hvac_dialogs = set()
            self._open_hvac_dialogs.add(dialog)
            dialog.show()

        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to create HVAC path:\n{str(e)}")
    
    def analyze_hvac_path(self):
        """Analyze HVAC noise path from selected components"""
        try:
            # Get HVAC components and segments from drawing elements
            overlay_data = self.drawing_overlay.get_elements_data() if self.drawing_overlay else {}
            components = overlay_data.get('components', [])
            segments = overlay_data.get('segments', [])
            
            if len(components) < 2:
                QMessageBox.information(self, "HVAC Analysis", 
                                       "Need at least 2 HVAC components to create a path.\n"
                                       "Use the Component tool to place HVAC equipment.")
                return
            
            if len(segments) == 0:
                QMessageBox.information(self, "HVAC Analysis",
                                       "Need at least 1 segment connection between components.\n"
                                       "Use the Segment tool to connect HVAC components.")
                return
            
            # Create a simple path from first to last component
            source_component = components[0]
            terminal_component = components[-1]
            
            # Build path data structure
            path_data = {
                'source_component': source_component,
                'terminal_component': terminal_component,
                'segments': []
            }
            
            # Convert segments to calculation format
            for i, segment in enumerate(segments):
                segment_calc_data = {
                    'length': segment.get('length_real', 0),
                    'duct_width': 12,  # Default 12 inches
                    'duct_height': 8,  # Default 8 inches
                    'duct_shape': 'rectangular',
                    'duct_type': 'sheet_metal',
                    'insulation': None,
                    'fittings': []  # No fittings data from segments yet
                }
                path_data['segments'].append(segment_calc_data)
            
            # Perform noise calculation
            results = self.noise_calculator.calculate_hvac_path_noise(path_data)
            
            # Display results
            self.display_hvac_analysis_results(results, source_component, terminal_component)
            
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to analyze HVAC path:\n{str(e)}")
    
    def calculate_all_hvac_paths(self):
        """Calculate noise for all HVAC paths in the project"""
        try:
            session = get_session()
            
            # Get all HVAC paths for this project
            from models.hvac import HVACPath
            hvac_paths = session.query(HVACPath).filter(
                HVACPath.project_id == self.project_id
            ).all()
            
            if not hvac_paths:
                QMessageBox.information(self, "HVAC Calculation",
                                       "No HVAC paths found in this project.\n"
                                       "Create HVAC paths using the drawing tools first.")
                session.close()
                return
            
            calculated_paths = 0
            results_summary = []
            
            for hvac_path in hvac_paths:
                # Build path data from database
                print("--------------------------------")
                logger.debug("DEBUG_UI: Building path data from database - inside drawing interface and proceeding to build path data from db")
                print("--------------------------------")
                path_data = self.build_path_data_from_db(hvac_path)
                
                if path_data:
                    # Calculate noise (room NC from receiver Lp when room data is available)
                    from calculations.hvac_path_calculator import build_receiver_params
                    from calculations.receiver_correction import saved_noise_dba, format_noise, format_nc
                    results = self.noise_calculator.calculate_hvac_path_noise(
                        path_data, receiver=build_receiver_params(hvac_path, session))
                    
                    if results['calculation_valid']:
                        # Update database with results
                        hvac_path.calculated_noise = saved_noise_dba(results)
                        hvac_path.calculated_nc = results['nc_rating']
                        hvac_path.nc_basis = results.get('nc_basis', 'Lw')
                        hvac_path.terminal_lw_nc = results.get('terminal_lw_nc')
                        
                        calculated_paths += 1
                        results_summary.append({
                            'name': hvac_path.name,
                            'noise': saved_noise_dba(results),
                            'basis': results.get('nc_basis', 'Lw'),
                            'nc': results['nc_rating']
                        })
            
            session.commit()
            session.close()
            
            # Display summary
            if calculated_paths > 0:
                summary_text = f"Calculated {calculated_paths} HVAC paths:\n\n"
                for result in results_summary:
                    summary_text += (f"• {result['name']}: {format_noise(result['noise'], result['basis'])}, "
                                     f"{format_nc(result['nc'], result['basis'])}\n")
                
                QMessageBox.information(self, "HVAC Calculation Complete", summary_text)
            else:
                QMessageBox.warning(self, "Calculation Warning", "No valid HVAC paths could be calculated.")
                
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to calculate HVAC paths:\n{str(e)}")
    
    def display_hvac_analysis_results(self, results: dict, source_comp: dict, terminal_comp: dict):
        """Display HVAC noise analysis results"""
        if not results['calculation_valid']:
            error_msg = results.get('error', 'Unknown calculation error')
            QMessageBox.warning(self, "Calculation Error", f"HVAC calculation failed:\n{error_msg}")
            return
        
        # Build results message
        source_type = source_comp.get('component_type', 'unknown').upper()
        terminal_type = terminal_comp.get('component_type', 'unknown').upper()
        
        message = f"HVAC Path Analysis Results\n"
        message += f"{'=' * 40}\n\n"
        message += f"Path: {source_type} → {terminal_type}\n\n"
        message += f"Source Noise Level: {results['source_noise']:.1f} dB(A)\n"
        message += f"Terminal Noise Level: {results['terminal_noise']:.1f} dB(A)\n"
        # Be tolerant of key name differences
        total_att = results.get('total_attenuation')
        if total_att is None:
            total_att = results.get('total_attenuation_dba')
        if total_att is None:
            # Fallback: derive from last segment if present
            try:
                segs = results.get('path_segments', [])
                if segs:
                    last = segs[-1]
                    total_att = last.get('total_attenuation')
                    if total_att is None:
                        total_att = last.get('attenuation_dba')
            except Exception:
                total_att = 0.0
        message += f"Total Attenuation: {float(total_att or 0):.1f} dB\n"
        message += f"NC Rating: NC-{results['nc_rating']}\n\n"
        
        # Add NC criteria description
        nc_description = self.noise_calculator.get_nc_criteria_description(results['nc_rating'])
        message += f"NC Criteria: {nc_description}\n\n"
        
        # Add detailed NC analysis if available
        detailed_nc = results.get('detailed_nc_analysis')
        if detailed_nc:
            message += f"Enhanced Analysis:\n"
            message += f"  Overall dB(A): {detailed_nc['overall_dba']:.1f}\n"
            message += f"  Description: {detailed_nc['nc_description']}\n"
            
            if detailed_nc.get('warnings'):
                message += f"  Warnings: {', '.join(detailed_nc['warnings'])}\n"
            message += "\n"
        
        # Add segment details
        if results['path_segments']:
            message += "Segment Analysis:\n"
            for segment in results['path_segments']:
                seg_num = segment['segment_number']
                message += f"  Segment {seg_num}: {segment['noise_before']:.1f} → {segment['noise_after']:.1f} dB(A)\n"
                message += f"    Distance Loss: {segment['distance_loss']:.1f} dB\n"
                message += f"    Duct Loss: {segment['duct_loss']:.1f} dB\n"
                if segment['fitting_additions'] > 0:
                    message += f"    Fitting Additions: +{segment['fitting_additions']:.1f} dB\n"
        
        # Add warnings
        if results.get('warnings'):
            message += f"\nWarnings:\n"
            for warning in results['warnings']:
                message += f"• {warning}\n"
        
        # Show results dialog
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("HVAC Path Analysis")
        msg_box.setText(message)
        msg_box.setIcon(QMessageBox.Information)
        msg_box.setStandardButtons(QMessageBox.Ok)
        
        # Make the dialog wider to show all text
        msg_box.setStyleSheet("QLabel { min-width: 500px; }")
        msg_box.exec()
    
    def build_path_data_from_db(self, hvac_path) -> dict:
        """DEPRECATED UI helper.
        Delegates to HVACPathCalculator.build_path_data_from_db to avoid duplication.
        """
        try:
            # Single source of truth lives in HVACPathCalculator
            return self.hvac_path_calculator.build_path_data_from_db(hvac_path)
        except Exception as e:
            print(f"Error building path data (delegated): {e}")
            return None
    
    def analyze_nc_compliance(self):
        """Analyze NC compliance for spaces in the project"""
        try:
            from PySide6.QtWidgets import QInputDialog
            
            # Get available spaces for analysis
            session = get_session()
            spaces = session.query(Space).filter(Space.project_id == self.project_id).all()
            
            if not spaces:
                QMessageBox.information(self, "NC Analysis", 
                                       "No spaces found in this project.\n"
                                       "Create spaces from rectangles first.")
                session.close()
                return
            
            # Let user select a space
            space_names = [f"{space.name} (RT60: {space.calculated_rt60:.2f}s)" for space in spaces]
            space_name, ok = QInputDialog.getItem(
                self, "Select Space", "Choose space for NC analysis:", space_names, 0, False
            )
            
            if not ok:
                session.close()
                return
            
            # Find selected space
            selected_space = None
            for space in spaces:
                if space_name.startswith(space.name):
                    selected_space = space
                    break
            
            if not selected_space:
                session.close()
                return
            
            # Get space type for analysis
            space_types = [
                "Private Office", "Open Office", "Conference Room", "Classroom", 
                "Library", "Hospital Room", "Restaurant", "Retail", 
                "Gymnasium", "Lobby", "Corridor"
            ]
            
            space_type, ok = QInputDialog.getItem(
                self, "Space Type", "Select space type for standards comparison:", 
                space_types, 0, False
            )
            
            if not ok:
                session.close()
                return
            
            # Get target NC if desired
            target_nc, ok = QInputDialog.getInt(
                self, "Target NC", "Enter target NC rating (or 0 for standards-based):", 
                0, 0, 65, 1
            )
            
            target_nc = target_nc if target_nc > 0 else None
            
            # Find HVAC paths targeting this space
            from models.hvac import HVACPath
            hvac_paths = session.query(HVACPath).filter(
                HVACPath.project_id == self.project_id,
                HVACPath.target_space_id == selected_space.id
            ).all()
            
            if not hvac_paths:
                # Use a default noise level for analysis
                noise_level = 35.0  # Default typical office noise
                QMessageBox.information(self, "No HVAC Data", 
                                       f"No HVAC paths found for this space.\n"
                                       f"Using default noise level of {noise_level} dB(A) for analysis.")
            else:
                # Use average noise from HVAC paths
                valid_paths = [p for p in hvac_paths if p.calculated_noise]
                if valid_paths:
                    noise_level = sum(p.calculated_noise for p in valid_paths) / len(valid_paths)
                else:
                    noise_level = 35.0
            
            session.close()
            
            # Perform NC compliance analysis
            compliance_result = self.noise_calculator.analyze_space_nc_compliance(
                noise_level, space_type.lower().replace(" ", "_"), target_nc
            )
            
            # Display results
            self.display_nc_compliance_results(compliance_result, selected_space.name)
            
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to analyze NC compliance:\n{str(e)}")
    
    def display_nc_compliance_results(self, compliance_result: dict, space_name: str):
        """Display NC compliance analysis results"""
        if compliance_result.get('analysis_failed'):
            error_msg = compliance_result.get('error', 'Unknown analysis error')
            QMessageBox.warning(self, "Analysis Error", f"NC compliance analysis failed:\n{error_msg}")
            return
        
        # Build results message
        message = f"NC Compliance Analysis: {space_name}\n"
        message += f"{'=' * 50}\n\n"
        
        # Basic results
        message += f"Measured Noise Level: {compliance_result['measured_noise_dba']:.1f} dB(A)\n"
        message += f"NC Rating: NC-{compliance_result['nc_rating']}\n"
        message += f"Space Type: {compliance_result['space_type'].replace('_', ' ').title()}\n\n"
        
        # Standards comparison
        standards = compliance_result['standards_comparison']
        message += f"Standards Comparison:\n"
        message += f"  Recommended NC: NC-{standards['recommended_nc']}\n"
        message += f"  Maximum NC: NC-{standards['maximum_nc']}\n"
        message += f"  Compliance: {standards['compliance']}\n"
        message += f"  Status: {standards['status']}\n\n"
        
        # NC description
        message += f"NC Criteria: {compliance_result['nc_description']}\n\n"
        
        # Exceedances
        if compliance_result['exceedances']:
            message += f"Frequency Exceedances:\n"
            for freq, exceedance in compliance_result['exceedances']:
                message += f"  {freq} Hz: +{exceedance:.1f} dB over limit\n"
            message += "\n"
        
        # Recommendations
        if compliance_result['recommendations']:
            message += f"Recommendations:\n"
            for i, rec in enumerate(compliance_result['recommendations'], 1):
                message += f"  {i}. {rec}\n"
            message += "\n"
        
        # Warnings
        if compliance_result['warnings']:
            message += f"Warnings:\n"
            for warning in compliance_result['warnings']:
                message += f"• {warning}\n"
        
        # Show results dialog
        msg_box = QMessageBox(self)
        msg_box.setWindowTitle("NC Compliance Analysis")
        msg_box.setText(message)
        msg_box.setIcon(QMessageBox.Information)
        msg_box.setStandardButtons(QMessageBox.Ok)
        
        # Make the dialog wider to show all text
        msg_box.setStyleSheet("QLabel { min-width: 600px; font-family: 'Courier New', monospace; }")
        msg_box.exec()
    
    def export_to_excel(self):
        """Export project analysis to Excel"""
        try:
            if not EXCEL_EXPORT_AVAILABLE:
                QMessageBox.warning(self, "Export Not Available", 
                                   "Excel export requires the openpyxl library.\n"
                                   "Please install it using: pip install openpyxl")
                return
            
            # Get export file path
            from PySide6.QtWidgets import QFileDialog
            
            default_name = f"{self.project.name.replace(' ', '_')}_acoustic_analysis.xlsx"
            file_path, _ = QFileDialog.getSaveFileName(
                self, "Export to Excel", default_name, 
                "Excel Files (*.xlsx);;All Files (*)"
            )
            
            if not file_path:
                return
            
            # Create export options dialog
            export_options = self.get_export_options()
            if not export_options:
                return
            
            # Create exporter and get summary
            exporter = ExcelExporter()
            summary = exporter.get_export_summary(self.project_id)
            
            if "error" in summary:
                QMessageBox.critical(self, "Export Error", f"Failed to prepare export:\n{summary['error']}")
                return
            
            # Confirm export
            confirm_msg = f"Export Summary for '{summary['project_name']}':\n\n"
            confirm_msg += f"• {summary['total_spaces']} spaces ({summary['spaces_with_rt60']} with RT60)\n"
            confirm_msg += f"• {summary['total_hvac_paths']} HVAC paths ({summary['paths_with_noise']} with noise calc)\n"
            confirm_msg += f"• {summary['total_components']} HVAC components\n\n"
            confirm_msg += f"Sheets to export: {', '.join(summary['sheets_to_export'])}\n\n"
            confirm_msg += f"Export to: {file_path}"
            
            reply = QMessageBox.question(self, "Confirm Export", confirm_msg,
                                       QMessageBox.Yes | QMessageBox.No,
                                       QMessageBox.Yes)
            
            if reply != QMessageBox.Yes:
                return
            
            # Perform export
            success = exporter.export_project_analysis(self.project_id, file_path, export_options)
            
            if success:
                reply = QMessageBox.information(self, "Export Complete", 
                                              f"Successfully exported project analysis to:\n{file_path}\n\n"
                                              f"Would you like to open the file?",
                                              QMessageBox.Yes | QMessageBox.No,
                                              QMessageBox.No)
                
                if reply == QMessageBox.Yes:
                    import os
                    import subprocess
                    import platform
                    
                    try:
                        if platform.system() == 'Darwin':  # macOS
                            subprocess.call(['open', file_path])
                        elif platform.system() == 'Windows':  # Windows
                            os.startfile(file_path)
                        else:  # Linux
                            subprocess.call(['xdg-open', file_path])
                    except Exception as e:
                        QMessageBox.information(self, "File Exported", 
                                              f"Export completed but couldn't open file automatically:\n{file_path}")
            else:
                QMessageBox.critical(self, "Export Failed", "Failed to export project analysis to Excel.")
                
        except Exception as e:
            QMessageBox.critical(self, "Export Error", f"Failed to export to Excel:\n{str(e)}")
    
    def get_export_options(self) -> Optional[ExportOptions]:
        """Get export options from user"""
        try:
            from PySide6.QtWidgets import QDialog, QVBoxLayout, QHBoxLayout, QCheckBox, QPushButton, QLabel
            
            class ExportOptionsDialog(QDialog):
                def __init__(self, parent=None):
                    super().__init__(parent)
                    self.setWindowTitle("Excel Export Options")
                    self.setModal(True)
                    self.setFixedSize(400, 350)
                    
                    layout = QVBoxLayout()
                    
                    # Instructions
                    instructions = QLabel("Select what to include in the Excel export:")
                    instructions.setWordWrap(True)
                    layout.addWidget(instructions)
                    
                    # Checkboxes
                    self.spaces_cb = QCheckBox("Spaces Analysis (RT60, materials)")
                    self.spaces_cb.setChecked(True)
                    layout.addWidget(self.spaces_cb)
                    
                    self.hvac_paths_cb = QCheckBox("HVAC Paths (noise calculations)")
                    self.hvac_paths_cb.setChecked(True)
                    layout.addWidget(self.hvac_paths_cb)
                    
                    self.components_cb = QCheckBox("HVAC Components (equipment list)")
                    self.components_cb.setChecked(True)
                    layout.addWidget(self.components_cb)
                    
                    self.rt60_details_cb = QCheckBox("RT60 Compliance Details")
                    self.rt60_details_cb.setChecked(True)
                    layout.addWidget(self.rt60_details_cb)
                    
                    self.nc_analysis_cb = QCheckBox("NC Analysis and Standards")
                    self.nc_analysis_cb.setChecked(True)
                    layout.addWidget(self.nc_analysis_cb)
                    
                    self.recommendations_cb = QCheckBox("Recommendations and Issues")
                    self.recommendations_cb.setChecked(True)
                    layout.addWidget(self.recommendations_cb)
                    
                    self.charts_cb = QCheckBox("Charts and Graphs (future)")
                    self.charts_cb.setChecked(False)
                    self.charts_cb.setEnabled(False)  # Not implemented yet
                    layout.addWidget(self.charts_cb)
                    
                    # Buttons
                    button_layout = QHBoxLayout()
                    
                    select_all_btn = QPushButton("Select All")
                    select_all_btn.clicked.connect(self.select_all)
                    
                    select_none_btn = QPushButton("Select None")
                    select_none_btn.clicked.connect(self.select_none)
                    
                    ok_btn = QPushButton("Export")
                    ok_btn.clicked.connect(self.accept)
                    ok_btn.setDefault(True)
                    
                    cancel_btn = QPushButton("Cancel")
                    cancel_btn.clicked.connect(self.reject)
                    
                    button_layout.addWidget(select_all_btn)
                    button_layout.addWidget(select_none_btn)
                    button_layout.addStretch()
                    button_layout.addWidget(ok_btn)
                    button_layout.addWidget(cancel_btn)
                    
                    layout.addLayout(button_layout)
                    self.setLayout(layout)
                
                def select_all(self):
                    for cb in [self.spaces_cb, self.hvac_paths_cb, self.components_cb, 
                              self.rt60_details_cb, self.nc_analysis_cb, self.recommendations_cb]:
                        cb.setChecked(True)
                
                def select_none(self):
                    for cb in [self.spaces_cb, self.hvac_paths_cb, self.components_cb, 
                              self.rt60_details_cb, self.nc_analysis_cb, self.recommendations_cb]:
                        cb.setChecked(False)
                
                def get_options(self):
                    return ExportOptions(
                        include_spaces=self.spaces_cb.isChecked(),
                        include_hvac_paths=self.hvac_paths_cb.isChecked(),
                        include_components=self.components_cb.isChecked(),
                        include_rt60_details=self.rt60_details_cb.isChecked(),
                        include_nc_analysis=self.nc_analysis_cb.isChecked(),
                        include_recommendations=self.recommendations_cb.isChecked(),
                        include_charts=self.charts_cb.isChecked()
                    )
            
            dialog = ExportOptionsDialog(self)
            if dialog.exec() == QDialog.Accepted:
                return dialog.get_options()
            else:
                return None
                
        except Exception as e:
            QMessageBox.warning(self, "Options Error", f"Error getting export options:\n{str(e)}")
            return ExportOptions()  # Default options

    # Path visibility methods
    def load_saved_paths(self):
        """Load saved HVAC paths from database and populate the paths list"""
        session = None
        try:
            session = get_session()
            
            # Import HVACPath model
            from models.hvac import HVACPath
            
            # Query HVAC paths for this project
            hvac_paths = session.query(HVACPath).filter(
                HVACPath.project_id == self.project_id
            ).all()
            
            # Clear the current list and visibility state
            self.paths_list.clear()
            self.visible_paths.clear()
            
            # Also clear overlay's path-related state to reset to clean state
            if self.drawing_overlay:
                self.drawing_overlay.visible_paths.clear()
                self.drawing_overlay.hidden_paths.clear()
                self.drawing_overlay.path_element_mapping.clear()
                
                # Remove path-linked elements from overlay to prevent duplicates on refresh
                # Keep elements that don't have path associations (user-drawn elements)

                # Collect all path component positions WITH page numbers for proximity-based filtering
                # This prevents cross-page contamination where components on different pages
                # with similar positions are incorrectly matched
                path_component_positions = set()
                for hvac_path in hvac_paths:
                    for seg in hvac_path.segments:
                        if seg.from_component:
                            path_component_positions.add((
                                seg.from_component.x_position or 0,
                                seg.from_component.y_position or 0,
                                seg.from_component.page_number or 1  # Include page number
                            ))
                        if seg.to_component:
                            path_component_positions.add((
                                seg.to_component.x_position or 0,
                                seg.to_component.y_position or 0,
                                seg.to_component.page_number or 1  # Include page number
                            ))

                def is_near_path_position(comp):
                    """Check if component is near any path component position ON THE SAME PAGE."""
                    comp_zoom = comp.get('saved_zoom') or 1.0
                    if comp_zoom <= 0:
                        comp_zoom = 1.0
                    comp_x = comp.get('x', 0) / comp_zoom
                    comp_y = comp.get('y', 0) / comp_zoom
                    comp_page = comp.get('page_number') or self.current_page_number
                    tol = 15.0  # pixels tolerance
                    for px, py, p_page in path_component_positions:
                        # Only match positions on the SAME page to avoid cross-page contamination
                        if p_page != comp_page:
                            continue
                        if abs(comp_x - (px or 0)) < tol and abs(comp_y - (py or 0)) < tol:
                            return True
                    return False

                # Remove components that either have path IDs OR are near path positions
                self.drawing_overlay.components = [
                    c for c in self.drawing_overlay.components
                    if not (c.get('hvac_path_id') or c.get('db_path_id') or is_near_path_position(c))
                ]
                self.drawing_overlay.segments = [
                    s for s in self.drawing_overlay.segments
                    if not s.get('hvac_path_id') and not s.get('db_path_id')
                ]
                
                # Mark base cache as dirty since we modified component/segment lists
                self.drawing_overlay._base_dirty = True
                self.drawing_overlay.update()
            
            if not hvac_paths:
                self.paths_summary_label.setText("No paths saved")
                session.close()
                return
                
            # Update summary
            path_count = len(hvac_paths)
            calculated_count = sum(1 for p in hvac_paths if p.calculated_noise)
            self.paths_summary_label.setText(f"{path_count} paths ({calculated_count} calculated)")
            
            # Add paths to list with checkboxes
            for hvac_path in hvac_paths:
                # Register path elements for show/hide functionality
                if self.drawing_overlay:
                    self.register_existing_path_elements(hvac_path)
                
                # Create list item with checkbox
                item = QListWidgetItem()
                
                # Create a widget container for path controls
                widget = QWidget()
                layout = QHBoxLayout(widget)
                layout.setContentsMargins(5, 2, 5, 2)
                
                # Path name label
                path_label = QLabel(self.format_path_display_name(hvac_path))
                path_label.setToolTip(self.format_path_tooltip(hvac_path))
                # Let double-clicks pass through label to the list item row
                path_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                
                # Toggle button for show/hide
                toggle_btn = QPushButton("👁️")  # Open eye - visible by default
                toggle_btn.setMaximumWidth(35)
                toggle_btn.setMaximumHeight(25)
                toggle_btn.setToolTip("Click to hide/show this path on drawing")
                toggle_btn.setCheckable(True)  # Make it a toggle button
                toggle_btn.setChecked(True)  # Default to visible (checked = visible)
                
                # Style the toggle button
                toggle_btn.setStyleSheet("""
                    QPushButton {
                        border: 1px solid #888;
                        border-radius: 3px;
                        padding: 2px;
                    }
                    QPushButton:checked {
                        background-color: #4CAF50;
                        border: 1px solid #45a049;
                    }
                """)
                
                # Connect toggle button
                toggle_btn.clicked.connect(lambda checked, pid=hvac_path.id, btn=toggle_btn: self.toggle_path_visibility(pid, checked, btn))
                
                layout.addWidget(path_label)
                layout.addStretch()  # Push toggle button to the right
                layout.addWidget(toggle_btn)
                
                # Store path data in the item
                item.setData(Qt.UserRole, hvac_path)
                
                # Set the widget as the item widget
                self.paths_list.addItem(item)
                self.paths_list.setItemWidget(item, widget)
                # Also allow double-clicking the row to open the editor directly
                def _row_dbl_click(event, p=hvac_path):
                    try:
                        if event.button() == Qt.LeftButton:
                            self.open_path_editor(p)
                            event.accept()
                            return
                    except Exception:
                        pass
                    QWidget.mouseDoubleClickEvent(widget, event)
                widget.mouseDoubleClickEvent = _row_dbl_click
            
            session.close()
            
            # Refresh analysis panel path list
            if hasattr(self, 'analysis_panel') and self.analysis_panel:
                self.analysis_panel.refresh_paths()
            
        except Exception as e:
            if session is not None:
                session.close()
            QMessageBox.warning(self, "Error", f"Failed to load saved paths:\n{str(e)}")
    
    def add_single_path_to_ui(self, hvac_path):
        """Add a single newly-created path to the UI list without clearing existing registrations.
        
        This is used after path creation to avoid the destructive reload behavior of load_saved_paths().
        The path elements should already be registered via on_path_saved signal handler.
        """
        try:
            # Update summary label
            current_count = self.paths_list.count()
            calculated = 0
            for i in range(current_count):
                item = self.paths_list.item(i)
                if item:
                    path_data = item.data(Qt.UserRole)
                    if path_data and getattr(path_data, 'calculated_noise', None):
                        calculated += 1
            if hvac_path.calculated_noise:
                calculated += 1
            self.paths_summary_label.setText(f"{current_count + 1} paths ({calculated} calculated)")
            
            # Add to visible_paths set
            self.visible_paths.add(hvac_path.id)
            
            # Create list item widget (same code as in load_saved_paths)
            item = QListWidgetItem()
            widget = QWidget()
            layout = QHBoxLayout(widget)
            layout.setContentsMargins(5, 2, 5, 2)
            
            path_label = QLabel(self.format_path_display_name(hvac_path))
            path_label.setToolTip(self.format_path_tooltip(hvac_path))
            path_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            
            toggle_btn = QPushButton("👁️")
            toggle_btn.setMaximumWidth(35)
            toggle_btn.setMaximumHeight(25)
            toggle_btn.setToolTip("Click to hide/show this path on drawing")
            toggle_btn.setCheckable(True)
            toggle_btn.setChecked(True)
            toggle_btn.setStyleSheet("""
                QPushButton { border: 1px solid #888; border-radius: 3px; padding: 2px; }
                QPushButton:checked { background-color: #4CAF50; border: 1px solid #45a049; }
            """)
            toggle_btn.clicked.connect(lambda checked, pid=hvac_path.id, btn=toggle_btn: 
                                       self.toggle_path_visibility(pid, checked, btn))
            
            layout.addWidget(path_label)
            layout.addStretch()
            layout.addWidget(toggle_btn)
            
            # Allow double-clicking the row to open the editor
            def _row_dbl_click(event, p=hvac_path):
                try:
                    if event.button() == Qt.LeftButton:
                        self.open_path_editor(p)
                        event.accept()
                        return
                except Exception:
                    pass
                QWidget.mouseDoubleClickEvent(widget, event)
            widget.mouseDoubleClickEvent = _row_dbl_click
            
            item.setData(Qt.UserRole, hvac_path)
            self.paths_list.addItem(item)
            self.paths_list.setItemWidget(item, widget)
            
            # Refresh analysis panel
            if hasattr(self, 'analysis_panel') and self.analysis_panel:
                self.analysis_panel.refresh_paths()
                
            logger.debug("DEBUG: Added path %s to UI list without clearing registrations", hvac_path.id)
            
        except Exception as e:
            print(f"ERROR: Failed to add single path to UI: {e}")
            # Fall back to full reload if something goes wrong
            self.load_saved_paths()
    
    def format_path_display_name(self, hvac_path):
        """Format the display name for a path in the list"""
        path_type = hvac_path.path_type or "supply"
        space_name = hvac_path.target_space.name if hvac_path.target_space else "No Space"
        
        # Add noise info if available
        noise_info = ""
        if hvac_path.calculated_noise:
            noise_info = f" [{hvac_path.noise_display()}]"
            
        return f"{hvac_path.name} ({path_type}) → {space_name}{noise_info}"
    
    def format_path_tooltip(self, hvac_path):
        """Format tooltip information for a path"""
        tooltip = f"Path: {hvac_path.name}\n"
        tooltip += f"Type: {hvac_path.path_type or 'supply'}\n"
        tooltip += f"Target Space: {hvac_path.target_space.name if hvac_path.target_space else 'None'}\n"
        tooltip += f"Components: {len(hvac_path.segments) + 1 if hvac_path.segments else 0}\n"
        
        if hvac_path.calculated_noise:
            tooltip += f"Noise Level: {hvac_path.noise_display()}\n"
            tooltip += f"NC Rating: {hvac_path.nc_display()}" if hvac_path.calculated_nc else "NC Rating: Not calculated"
        else:
            tooltip += "Noise: Not calculated"
            
        return tooltip
    
    def handle_path_visibility_changed(self, path_id: int, visible: bool):
        """Handle path visibility checkbox change"""
        if visible:
            self.visible_paths.add(path_id)
            self.show_path_on_drawing(path_id)
        else:
            self.visible_paths.discard(path_id)
            self.hide_path_on_drawing(path_id)
    
    def show_path_on_drawing(self, path_id: int):
        """Show a specific path on the drawing overlay.
        
        This method ensures the path is visible by:
        1. Removing it from hidden_paths (if it was hidden)
        2. Adding it to visible_paths
        3. Only re-registering elements if not already registered AND not just hidden
        """
        if self.drawing_overlay:
            # First, remove from hidden paths if present (this handles show after hide)
            self.drawing_overlay.hidden_paths.discard(path_id)
            
            # Only register path elements if not already registered
            # AND path elements don't already exist in the overlay
            if path_id not in self.drawing_overlay.path_element_mapping:
                try:
                    from models import get_session
                    from models.hvac import HVACPath
                    session = get_session()
                    hvac_path = session.query(HVACPath).filter(HVACPath.id == path_id).first()
                    if hvac_path:
                        self.register_existing_path_elements(hvac_path)
                    session.close()
                except Exception as e:
                    logger.warning("Failed to register path %s: %s", path_id, e)
            
            # Add path to visible paths (this will make path elements visible)
            self.drawing_overlay.visible_paths[path_id] = True
            self.drawing_overlay.update()
        
    def hide_path_on_drawing(self, path_id: int):
        """Hide a specific path from the drawing overlay"""
        if self.drawing_overlay:
            # Mark hidden for normal mode and remove from visible for path-only mode
            self.drawing_overlay.hidden_paths.add(path_id)
            self.drawing_overlay.visible_paths.pop(path_id, None)
            self.drawing_overlay.update()
    
    def show_all_paths(self):
        """Show all paths on the drawing"""
        for i in range(self.paths_list.count()):
            item = self.paths_list.item(i)
            widget = self.paths_list.itemWidget(item)
            if widget:
                toggle_btn = widget.findChild(QPushButton)
                hvac_path = item.data(Qt.UserRole)
                if toggle_btn and not toggle_btn.isChecked():
                    toggle_btn.setChecked(True)
                    # Directly call toggle_path_visibility instead of emitting
                    if hvac_path:
                        self.toggle_path_visibility(hvac_path.id, True, toggle_btn)
    
    def hide_all_paths(self):
        """Hide all paths from the drawing"""
        for i in range(self.paths_list.count()):
            item = self.paths_list.item(i)
            widget = self.paths_list.itemWidget(item)
            if widget:
                toggle_btn = widget.findChild(QPushButton)
                hvac_path = item.data(Qt.UserRole)
                if toggle_btn and toggle_btn.isChecked():
                    toggle_btn.setChecked(False)
                    # Directly call toggle_path_visibility instead of emitting
                    if hvac_path:
                        self.toggle_path_visibility(hvac_path.id, False, toggle_btn)
    
    def show_path_context_menu(self, position):
        """Show context menu for paths list"""
        item = self.paths_list.itemAt(position)
        if not item:
            return
            
        hvac_path = item.data(Qt.UserRole)
        if not hvac_path:
            return
        
        from PySide6.QtWidgets import QMenu
        
        menu = QMenu(self)
        
        # Toggle visibility action
        checkbox = self.paths_list.itemWidget(item)
        if checkbox:
            if checkbox.isChecked():
                hide_action = menu.addAction("👁️‍🗨️ Hide Path")
                hide_action.triggered.connect(lambda: checkbox.setChecked(False))
            else:
                show_action = menu.addAction("👁️ Show Path")
                show_action.triggered.connect(lambda: checkbox.setChecked(True))
        
        menu.addSeparator()
        
        # Path information action
        info_action = menu.addAction("ℹ️ Path Information")
        info_action.triggered.connect(lambda: self.show_path_information(hvac_path))
        
        # Register all elements action
        register_all_action = menu.addAction("🔗 Register All Drawing Elements")
        register_all_action.triggered.connect(lambda: self.register_all_elements_to_path(hvac_path.id))
        register_all_action.setToolTip("Register all currently drawn components and segments to this path")
        
        # Calculate noise action (if not calculated)
        if not hvac_path.calculated_noise:
            calc_action = menu.addAction("🔊 Calculate Noise")
            calc_action.triggered.connect(lambda: self.calculate_path_noise(hvac_path.id))
        
        menu.exec_(self.paths_list.mapToGlobal(position))

    def open_path_editor_from_item(self, item: QListWidgetItem):
        """Open the Edit HVAC Path dialog when a saved path list item is double-clicked."""
        try:
            hvac_path = item.data(Qt.UserRole)
            if not hvac_path:
                return
            # Open in edit mode
            dlg = HVACPathDialog(self, project_id=self.project_id, path=hvac_path)
            
            # Connect to path_saved signal to handle registration after edit
            def on_path_edited_from_item(edited_path):
                """Handle edited path by re-registering elements with drawing overlay"""
                try:
                    # Re-register the path elements after editing
                    if self.drawing_overlay and edited_path:
                        logger.debug("DEBUG: Re-registering edited path %s from list item with drawing overlay", edited_path.id)
                        self.register_path_elements_for_path(edited_path)
                        logger.debug("DEBUG: Successfully re-registered edited path %s from list item", edited_path.id)
                        
                        # Update overlay to reflect changes
                        self.drawing_overlay.update()
                        
                except Exception as e:
                    print(f"ERROR: Failed to re-register edited path from list item with overlay: {e}")
            
            # Connect the signal before opening dialog
            dlg.path_saved.connect(on_path_edited_from_item)

            def on_dlg_finished_item(result, _dlg=dlg):
                if result == QDialog.Accepted:
                    self.load_saved_paths()
                    try:
                        self.paths_updated.emit()
                    except Exception:
                        pass
                if hasattr(self, '_open_hvac_dialogs'):
                    self._open_hvac_dialogs.discard(_dlg)

            dlg.finished.connect(on_dlg_finished_item)
            if not hasattr(self, '_open_hvac_dialogs'):
                self._open_hvac_dialogs = set()
            self._open_hvac_dialogs.add(dlg)
            dlg.show()
        except Exception as e:
            QMessageBox.warning(self, "Path Editor", f"Failed to open path editor:\n{e}")

    # ========== Saved Spaces Methods ==========
    
    def load_saved_spaces(self):
        """Load saved spaces from database and populate the spaces list"""
        session = None
        try:
            session = get_session()
            
            # Query spaces for this project
            spaces = session.query(Space).filter(
                Space.project_id == self.project_id
            ).all()
            
            # Clear the current list
            self.spaces_list.clear()
            self.visible_spaces.clear()
            
            if not spaces:
                self.spaces_summary_label.setText("No spaces saved")
                session.close()
                return
                
            # Update summary
            space_count = len(spaces)
            calculated_count = sum(1 for s in spaces if s.calculated_rt60)
            self.spaces_summary_label.setText(f"{space_count} spaces ({calculated_count} calculated)")
            
            # Add spaces to list
            for space in spaces:
                # Create list item
                item = QListWidgetItem()
                
                # Create a widget container for space controls
                widget = QWidget()
                layout = QHBoxLayout(widget)
                layout.setContentsMargins(5, 2, 5, 2)
                
                # Space name label
                space_label = QLabel(self.format_space_display_name(space))
                space_label.setToolTip(self.format_space_tooltip(space))
                # Let double-clicks pass through label to the list item row
                space_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
                
                layout.addWidget(space_label)
                layout.addStretch()
                
                # Store space data in the item
                item.setData(Qt.UserRole, space)
                
                # Set the widget as the item widget
                self.spaces_list.addItem(item)
                self.spaces_list.setItemWidget(item, widget)
                
                # Also allow double-clicking the row to open the editor directly
                def _row_dbl_click(event, s=space):
                    try:
                        if event.button() == Qt.LeftButton:
                            self.open_space_editor(s)
                            event.accept()
                            return
                    except Exception:
                        pass
                    QWidget.mouseDoubleClickEvent(widget, event)
                widget.mouseDoubleClickEvent = _row_dbl_click
            
            session.close()
            
        except Exception as e:
            if session is not None:
                session.close()
            QMessageBox.warning(self, "Error", f"Failed to load saved spaces:\n{str(e)}")
    
    def format_space_display_name(self, space):
        """Format the display name for a space in the list"""
        name = space.name or "Unnamed Space"
        
        # Add area info if available
        area_info = ""
        if space.floor_area:
            area_info = f" [{space.floor_area:.0f} sf]"
        
        # Add RT60 info if calculated
        rt60_info = ""
        if space.calculated_rt60:
            rt60_info = f" (RT60: {space.calculated_rt60:.2f}s)"
            
        return f"🏠 {name}{area_info}{rt60_info}"
    
    def format_space_tooltip(self, space):
        """Format tooltip information for a space"""
        tooltip = f"Space: {space.name or 'Unnamed'}\n"
        
        if space.floor_area:
            tooltip += f"Floor Area: {space.floor_area:.0f} sf\n"
        if space.ceiling_height:
            tooltip += f"Ceiling Height: {space.ceiling_height:.1f} ft\n"
        if space.wall_area:
            tooltip += f"Wall Area: {space.wall_area:.0f} sf\n"
        
        if space.calculated_rt60:
            tooltip += f"Calculated RT60: {space.calculated_rt60:.2f} seconds\n"
            tooltip += f"Target RT60: {space.target_rt60:.2f} seconds\n" if space.target_rt60 else "Target RT60: Not set\n"
        else:
            tooltip += "RT60: Not calculated\n"
        
        # Add drawing and drawing set info
        if space.drawing:
            tooltip += f"Drawing: {space.drawing.name}\n"
        if space.drawing_set:
            tooltip += f"Drawing Set: {space.drawing_set.name}"
            
        return tooltip.rstrip()
    
    def open_space_editor_from_item(self, item: QListWidgetItem):
        """Open the Edit Space dialog when a saved space list item is double-clicked."""
        try:
            space = item.data(Qt.UserRole)
            if not space:
                return
            self.open_space_editor(space)
        except Exception as e:
            QMessageBox.warning(self, "Space Editor", f"Failed to open space editor:\n{e}")
    
    def open_space_editor(self, space):
        """Open the SpaceEditDialog for the given space"""
        try:
            # Re-query space to get fresh data
            session = get_session()
            fresh_space = session.query(Space).filter(Space.id == space.id).first()
            
            if not fresh_space:
                QMessageBox.warning(self, "Error", "Space not found in database.")
                session.close()
                return
            
            # Create non-modal dialog
            dialog = SpaceEditDialog(self, fresh_space)
            
            # Connect signals for updates and cleanup
            dialog.space_updated.connect(self.on_space_updated)
            dialog.finished.connect(lambda: self.on_space_dialog_closed(dialog))
            
            # Store reference to prevent garbage collection
            self.space_edit_dialogs.append(dialog)
            
            # Show as non-modal window
            dialog.show()
            
            session.close()
            
        except Exception as e:
            QMessageBox.warning(self, "Space Editor", f"Failed to open space editor:\n{e}")
    
    def on_space_updated(self):
        """Handle space update signal from SpaceEditDialog"""
        # Refresh the spaces list to show updated data
        self.load_saved_spaces()
        if hasattr(self, 'spaces_panel') and self.spaces_panel:
            self.spaces_panel.refresh()
    
    def on_space_clicked(self, space_data):
        """Handle space clicked on drawing - open edit dialog for the space"""
        try:
            space_id = space_data.get('space_id')
            if not space_id:
                # No space_id means this is an unsaved rectangle/polygon
                return
            
            # Find space in database and open editor
            session = get_session()
            space = session.query(Space).filter(Space.id == space_id).first()
            session.close()
            
            if space:
                self.open_space_editor(space)
            else:
                self.status_bar.showMessage(f"Space not found in database (ID: {space_id})", 3000)
        except Exception as e:
            print(f"ERROR: on_space_clicked failed: {e}")
            QMessageBox.warning(self, "Error", f"Failed to open space editor:\n{str(e)}")
    
    def on_space_dialog_closed(self, dialog):
        """Handle space dialog closed - clean up reference"""
        try:
            if dialog in self.space_edit_dialogs:
                self.space_edit_dialogs.remove(dialog)
        except Exception:
            pass
    
    def show_space_context_menu(self, position):
        """Show context menu for spaces list"""
        item = self.spaces_list.itemAt(position)
        if not item:
            return
            
        space = item.data(Qt.UserRole)
        if not space:
            return
        
        from PySide6.QtWidgets import QMenu
        
        menu = QMenu(self)
        
        # Edit action
        edit_action = menu.addAction("✏️ Edit Space")
        edit_action.triggered.connect(lambda: self.open_space_editor(space))
        
        menu.addSeparator()
        
        # Space information action
        info_action = menu.addAction("ℹ️ Space Information")
        info_action.triggered.connect(lambda: self.show_space_information(space))
        
        menu.exec_(self.spaces_list.mapToGlobal(position))
    
    def show_space_information(self, space):
        """Show detailed information about a space"""
        info_text = f"<h3>{space.name or 'Unnamed Space'}</h3>"
        info_text += f"<p><b>Floor Area:</b> {space.floor_area:.0f} sf</p>" if space.floor_area else ""
        info_text += f"<p><b>Ceiling Height:</b> {space.ceiling_height:.1f} ft</p>" if space.ceiling_height else ""
        info_text += f"<p><b>Wall Area:</b> {space.wall_area:.0f} sf</p>" if space.wall_area else ""
        
        if space.calculated_rt60:
            info_text += f"<p><b>Calculated RT60:</b> {space.calculated_rt60:.2f} seconds</p>"
        if space.target_rt60:
            info_text += f"<p><b>Target RT60:</b> {space.target_rt60:.2f} seconds</p>"
        if space.calculated_nc:
            info_text += f"<p><b>Calculated NC:</b> NC-{space.calculated_nc:.0f}</p>"
        
        if space.description:
            info_text += f"<p><b>Description:</b> {space.description}</p>"
        
        QMessageBox.information(self, "Space Information", info_text)

    def overlay_element_double_clicked(self, element: dict):
        """Open component or segment editor when double-clicked on the drawing overlay."""
        try:
            etype = (element or {}).get('type')
            if etype == 'component':
                # Prefer DB component id embedded via registration; else try to match by position/type
                db_id = element.get('db_component_id')
                session = None
                try:
                    from models.hvac import HVACComponent
                    if db_id:
                        session = get_session()
                        comp = session.query(HVACComponent).filter(HVACComponent.id == db_id).first()
                        session.close()
                    else:
                        # Fallback lookup by position/type within this drawing; if not found,
                        # relax matching to nearest component within a small pixel tolerance.
                        session = get_session()
                        from models.hvac import HVACComponent as _HC
                        try:
                            comp = (
                                session.query(_HC)
                                .filter(
                                    _HC.project_id == self.project_id,
                                    _HC.drawing_id == (self.drawing.id if self.drawing else None),
                                    _HC.x_position == element.get('x'),
                                    _HC.y_position == element.get('y'),
                                    _HC.component_type == element.get('component_type')
                                )
                                .first()
                            )
                            if comp is None:
                                # Relax: search by proximity (<= 12 px) on same drawing and project
                                ex = float(element.get('x') or 0)
                                ey = float(element.get('y') or 0)
                                candidates = (
                                    session.query(_HC)
                                    .filter(
                                        _HC.project_id == self.project_id,
                                        _HC.drawing_id == (self.drawing.id if self.drawing else None)
                                    )
                                    .all()
                                )
                                best = None
                                best_dist = 999999.0
                                for c in candidates:
                                    dx = float(getattr(c, 'x_position', 0.0) or 0.0) - ex
                                    dy = float(getattr(c, 'y_position', 0.0) or 0.0) - ey
                                    d = abs(dx) + abs(dy)
                                    if d < best_dist:
                                        best = c
                                        best_dist = d
                                # Accept if within tolerance (12 px manhattan)
                                if best is not None and best_dist <= 12.0:
                                    comp = best
                        finally:
                            session.close()
                    if comp is None:
                        QMessageBox.information(self, "Edit Component", "No saved component found at this location.")
                        return
                finally:
                    try:
                        if session is not None:
                            session.close()
                    except Exception:
                        pass
                logger.debug("DEBUG[DrawingInterface]: Opening HVACComponentDialog for component id= %s  name= %s", getattr(comp, 'id', None), getattr(comp, 'name', None))
                dlg = HVACComponentDialog(self, self.project_id, self.drawing.id if self.drawing else None, self.current_page_number, comp)
                try:
                    # Keep the drawing overlay in sync when a component is saved from the dialog
                    dlg.component_saved.connect(self._on_component_saved)
                except Exception:
                    pass
                dlg.exec()
                return
            if etype == 'segment':
                # Eager-load relationships to avoid detached lazy-loads when dialog accesses them
                seg_id = element.get('db_segment_id')
                session = None
                seg = None
                try:
                    from sqlalchemy.orm import selectinload
                    from models.hvac import HVACSegment
                    session = get_session()
                    if seg_id:
                        seg = (
                            session.query(HVACSegment)
                            .options(
                                selectinload(HVACSegment.from_component),
                                selectinload(HVACSegment.to_component),
                                selectinload(HVACSegment.fittings),
                            )
                            .filter(HVACSegment.id == int(seg_id))
                            .first()
                        )
                    else:
                        # Fallback: find segment on this path whose endpoints are nearest to the clicked overlay endpoints
                        from models.hvac import HVACSegment as _HS
                        segments = (
                            session.query(_HS)
                            .options(
                                selectinload(_HS.from_component),
                                selectinload(_HS.to_component),
                                selectinload(_HS.fittings),
                            )
                            .filter(_HS.hvac_path_id == element.get('db_path_id'))
                            .all()
                        )
                        best = None
                        best_dist = 999999.0
                        tol = 12.0
                        ex_f = element.get('from_component') or {}
                        ex_t = element.get('to_component') or {}
                        fx = float(ex_f.get('x') or 0)
                        fy = float(ex_f.get('y') or 0)
                        tx = float(ex_t.get('x') or 0)
                        ty = float(ex_t.get('y') or 0)
                        for s in segments:
                            if not (s.from_component and s.to_component):
                                continue
                            d1 = abs(float(getattr(s.from_component, 'x_position', 0.0)) - fx) + abs(float(getattr(s.from_component, 'y_position', 0.0)) - fy)
                            d2 = abs(float(getattr(s.to_component, 'x_position', 0.0)) - tx) + abs(float(getattr(s.to_component, 'y_position', 0.0)) - ty)
                            d = d1 + d2
                            if d < best_dist:
                                best = s
                                best_dist = d
                        if best is not None and best_dist <= (2 * tol):
                            seg = best
                    if seg is None:
                        QMessageBox.information(self, "Edit Segment", "No saved segment found here.")
                        return
                    # Access relationships while session is open
                    _ = seg.from_component, seg.to_component
                    try:
                        _ = list(seg.fittings)
                    except Exception:
                        pass
                    # Sync in-memory segment length with the current overlay length so the dialog reflects on-canvas edits
                    try:
                        overlay_len = float(element.get('length_real', 0) or 0)
                        if overlay_len > 0:
                            seg.length = overlay_len
                    except Exception:
                        pass
                    # Optionally detach to be safe
                    try:
                        session.expunge(seg)
                        if seg.from_component:
                            session.expunge(seg.from_component)
                        if seg.to_component:
                            session.expunge(seg.to_component)
                    except Exception:
                        pass
                finally:
                    try:
                        if session is not None:
                            session.close()
                    except Exception:
                        pass
                dlg = HVACSegmentDialog(
                    self,
                    hvac_path_id=getattr(seg, 'hvac_path_id', None),
                    from_component=getattr(seg, 'from_component', None),
                    to_component=getattr(seg, 'to_component', None),
                    segment=seg,
                )
                try:
                    # Keep the drawing overlay in sync when a segment is saved from the dialog
                    dlg.segment_saved.connect(self._on_segment_saved)
                except Exception:
                    pass
                dlg.exec()
        except Exception as e:
            QMessageBox.warning(self, "Edit Element", f"Failed to open editor:\n{e}")
    
    def show_path_information(self, hvac_path):
        """Show detailed information about a path"""
        info = f"HVAC Path Information\n"
        info += f"{'=' * 30}\n\n"
        info += f"Name: {hvac_path.name}\n"
        info += f"Type: {hvac_path.path_type or 'supply'}\n"
        info += f"Description: {hvac_path.description or 'None'}\n"
        info += f"Target Space: {hvac_path.target_space.name if hvac_path.target_space else 'None'}\n"
        info += f"Components: {len(hvac_path.segments) + 1 if hvac_path.segments else 0}\n"
        info += f"Segments: {len(hvac_path.segments) if hvac_path.segments else 0}\n\n"
        
        if hvac_path.calculated_noise:
            info += f"Calculated Noise: {hvac_path.noise_display()}\n"
            info += f"NC Rating: {hvac_path.nc_display()}" if hvac_path.calculated_nc else "NC Rating: Not calculated"
        else:
            info += "Noise: Not calculated"
        
        QMessageBox.information(self, "Path Information", info)

    def open_path_editor(self, hvac_path):
        """Open the Edit HVAC Path dialog for a given HVACPath instance."""
        try:
            if not hvac_path:
                return
            dlg = HVACPathDialog(self, project_id=self.project_id, path=hvac_path)
            
            # Connect to path_saved signal to handle registration after edit
            def on_path_edited(edited_path):
                """Handle edited path by re-registering elements with drawing overlay"""
                try:
                    # Re-register the path elements after editing
                    if self.drawing_overlay and edited_path:
                        logger.debug("DEBUG: Re-registering edited path %s with drawing overlay", edited_path.id)
                        self.register_path_elements_for_path(edited_path)
                        logger.debug("DEBUG: Successfully re-registered edited path %s", edited_path.id)
                        
                        # Update overlay to reflect changes
                        self.drawing_overlay.update()
                        
                except Exception as e:
                    print(f"ERROR: Failed to re-register edited path with overlay: {e}")
            
            # Connect the signal before opening dialog
            dlg.path_saved.connect(on_path_edited)

            def on_dlg_finished(result, _dlg=dlg):
                if result == QDialog.Accepted:
                    self.load_saved_paths()
                    try:
                        self.paths_updated.emit()
                    except Exception:
                        pass
                if hasattr(self, '_open_hvac_dialogs'):
                    self._open_hvac_dialogs.discard(_dlg)

            dlg.finished.connect(on_dlg_finished)
            if not hasattr(self, '_open_hvac_dialogs'):
                self._open_hvac_dialogs = set()
            self._open_hvac_dialogs.add(dlg)
            dlg.show()
        except Exception as e:
            QMessageBox.warning(self, "Path Editor", f"Failed to open path editor:\n{e}")
    
    def calculate_path_noise(self, path_id: int):
        """Calculate noise for a specific path"""
        try:
            # Use the existing HVAC path calculator
            result = self.hvac_path_calculator.analyze_hvac_path(path_id)
            
            if result and result.calculation_valid:
                QMessageBox.information(self, "Calculation Complete", 
                                      f"Path '{result.path_name}' calculated:\n"
                                      f"Terminal Noise: {result.terminal_noise:.1f} dB(A)\n"
                                      f"NC Rating: NC-{result.nc_rating:.0f}")
                
                # Refresh the paths list to show updated values
                self.load_saved_paths()
            else:
                QMessageBox.warning(self, "Calculation Failed", 
                                  "Unable to calculate noise for this path.\n"
                                  "Check that all components and segments are properly defined.")
                
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to calculate path noise:\n{str(e)}")
    
    def _register_hvac_paths_for_current_page(self):
        """Re-register HVAC paths after page change to load path-linked elements.
        
        This is called after changing pages to ensure path elements are loaded
        for the new page.
        """
        if not self.project_id or not self.drawing_overlay:
            return
            
        try:
            from models.hvac import HVACPath
            session = get_session()
            
            # Query HVAC paths for this project
            hvac_paths = session.query(HVACPath).filter(
                HVACPath.project_id == self.project_id
            ).all()
            
            # Register each path's elements
            for hvac_path in hvac_paths:
                self.register_existing_path_elements(hvac_path)
                
            session.close()
            logger.debug("DEBUG: Registered %s HVAC paths for page %s", len(hvac_paths), self.current_page_number)
            
        except Exception as e:
            logger.warning("Error registering HVAC paths for page: %s", e)
    
    def register_existing_path_elements(self, hvac_path):
        """Register existing path elements in the drawing overlay for show/hide functionality.
        
        This method first attempts to load linked drawing elements from the database,
        filtered to only include elements on the current drawing and page.
        If linked elements exist, they are added to the overlay and registered.
        If no linked elements are found, it falls back to position-based matching.
        """
        if not self.drawing_overlay:
            return
            
        try:
            path_id = hvac_path.id
            path_components = []
            path_segments = []
            
            # Get current drawing context for filtering
            current_drawing_id = self.drawing.id if self.drawing else None
            current_page = self.current_page_number
            
            # First, try to load linked elements from the database
            # Filter to only elements on the current drawing/page
            linked_elements_loaded = False
            try:
                linked_data = self.element_manager.load_elements_for_path(
                    path_id,
                    drawing_id=current_drawing_id,
                    page_number=current_page
                )
                db_components = linked_data.get('components', [])
                db_segments = linked_data.get('segments', [])
                
                if db_components or db_segments:
                    logger.debug("DEBUG: Found %s linked components and %s linked segments for path %s", len(db_components), len(db_segments), path_id)
                    
                    # Add linked elements to overlay if not already present
                    for comp in db_components:
                        # Ensure component has required fields for overlay rendering
                        if 'x' not in comp and 'x_position' in comp:
                            comp['x'] = comp['x_position']
                        if 'y' not in comp and 'y_position' in comp:
                            comp['y'] = comp['y_position']
                        if 'component_type' not in comp and comp.get('properties'):
                            comp['component_type'] = comp['properties'].get('component_type', 'unknown')
                        
                        # Normalize coordinates to base (zoom=1.0) for comparison
                        comp_z = comp.get('saved_zoom') or 1.0
                        comp_base_x = comp.get('x', 0) / comp_z
                        comp_base_y = comp.get('y', 0) / comp_z
                        
                        # Add to overlay components if not already there
                        # First try matching by DB ID, then by normalized base coordinates
                        existing = False
                        comp_db_id = comp.get('db_component_id') or comp.get('hvac_component_id')
                        for existing_comp in self.drawing_overlay.components:
                            # Match by DB component ID first (most reliable)
                            existing_db_id = existing_comp.get('db_component_id') or existing_comp.get('hvac_component_id')
                            if comp_db_id and existing_db_id and comp_db_id == existing_db_id:
                                # Ensure the existing component has all necessary IDs
                                existing_comp['db_component_id'] = comp_db_id
                                existing_comp['hvac_component_id'] = comp_db_id
                                existing_comp['db_path_id'] = hvac_path.id
                                existing_comp['hvac_path_id'] = hvac_path.id
                                if existing_comp.get('page_number') is None:
                                    existing_comp['page_number'] = comp.get('page_number') or current_page
                                path_components.append(existing_comp)
                                existing = True
                                break

                            # Fall back to normalized coordinate comparison
                            exist_z = existing_comp.get('saved_zoom') or 1.0
                            exist_base_x = existing_comp.get('x', 0) / exist_z
                            exist_base_y = existing_comp.get('y', 0) / exist_z

                            # Use tolerance of 5 pixels at base zoom for comparison
                            if (abs(exist_base_x - comp_base_x) < 5 and
                                abs(exist_base_y - comp_base_y) < 5 and
                                existing_comp.get('component_type') == comp.get('component_type')):
                                # Ensure the existing component has all necessary IDs
                                existing_comp['db_component_id'] = comp_db_id
                                existing_comp['hvac_component_id'] = comp_db_id
                                existing_comp['db_path_id'] = hvac_path.id
                                existing_comp['hvac_path_id'] = hvac_path.id
                                if existing_comp.get('page_number') is None:
                                    existing_comp['page_number'] = comp.get('page_number') or current_page
                                path_components.append(existing_comp)
                                existing = True
                                break
                        
                        if not existing:
                            # Scale coordinates to current overlay zoom before adding
                            current_z = self.drawing_overlay._current_zoom_factor or 1.0
                            comp['x'] = int(comp_base_x * current_z)
                            comp['y'] = int(comp_base_y * current_z)
                            comp['saved_zoom'] = current_z
                            if comp.get('page_number') is None:
                                comp['page_number'] = current_page
                            # Note: page_number should come from DrawingElement.to_dict() if available
                            # Don't override with current_page as that would be wrong for multi-page
                            self.drawing_overlay.components.append(comp)
                            path_components.append(comp)
                    
                    for seg in db_segments:
                        # Ensure segment has required fields for overlay rendering
                        if seg.get('properties'):
                            props = seg['properties']
                            if 'start_x' not in seg:
                                seg['start_x'] = props.get('start_x')
                            if 'start_y' not in seg:
                                seg['start_y'] = props.get('start_y')
                            if 'end_x' not in seg:
                                seg['end_x'] = props.get('end_x')
                            if 'end_y' not in seg:
                                seg['end_y'] = props.get('end_y')
                            if 'from_component' not in seg:
                                seg['from_component'] = props.get('from_component')
                            if 'to_component' not in seg:
                                seg['to_component'] = props.get('to_component')
                        
                        # Normalize segment coordinates to base (zoom=1.0) for comparison
                        seg_z = seg.get('saved_zoom') or 1.0
                        seg_base_sx = seg.get('start_x', 0) / seg_z
                        seg_base_sy = seg.get('start_y', 0) / seg_z
                        seg_base_ex = seg.get('end_x', 0) / seg_z
                        seg_base_ey = seg.get('end_y', 0) / seg_z
                        
                        # Add to overlay segments if not already there
                        existing = False
                        seg_db_id = seg.get('db_segment_id') or seg.get('hvac_segment_id')
                        for existing_seg in self.drawing_overlay.segments:
                            # Match by DB segment ID first
                            existing_db_id = existing_seg.get('db_segment_id') or existing_seg.get('hvac_segment_id')
                            if seg_db_id and existing_db_id and seg_db_id == existing_db_id:
                                if existing_seg.get('page_number') is None:
                                    existing_seg['page_number'] = seg.get('page_number') or current_page
                                path_segments.append(existing_seg)
                                existing = True
                                break
                            
                            # Fall back to normalized coordinate comparison
                            exist_z = existing_seg.get('saved_zoom') or 1.0
                            exist_base_sx = existing_seg.get('start_x', 0) / exist_z
                            exist_base_sy = existing_seg.get('start_y', 0) / exist_z
                            exist_base_ex = existing_seg.get('end_x', 0) / exist_z
                            exist_base_ey = existing_seg.get('end_y', 0) / exist_z
                            
                            if (abs(exist_base_sx - seg_base_sx) < 5 and
                                abs(exist_base_sy - seg_base_sy) < 5 and
                                abs(exist_base_ex - seg_base_ex) < 5 and
                                abs(exist_base_ey - seg_base_ey) < 5):
                                if existing_seg.get('page_number') is None:
                                    existing_seg['page_number'] = seg.get('page_number') or current_page
                                path_segments.append(existing_seg)
                                existing = True
                                break
                        
                        if not existing:
                            # Scale coordinates to current overlay zoom before adding
                            current_z = self.drawing_overlay._current_zoom_factor or 1.0
                            seg['start_x'] = int(seg_base_sx * current_z)
                            seg['start_y'] = int(seg_base_sy * current_z)
                            seg['end_x'] = int(seg_base_ex * current_z)
                            seg['end_y'] = int(seg_base_ey * current_z)
                            seg['saved_zoom'] = current_z
                            if seg.get('page_number') is None:
                                seg['page_number'] = current_page
                            # Note: page_number should come from DrawingElement.to_dict() if available
                            # Don't override with current_page as that would be wrong for multi-page
                            self.drawing_overlay.segments.append(seg)
                            path_segments.append(seg)
                    
                    if path_components or path_segments:
                        linked_elements_loaded = True
                        logger.debug("DEBUG: Loaded %s components and %s segments from database for path %s", len(path_components), len(path_segments), path_id)
                        # Mark base cache as dirty so coordinates are recalculated with saved_zoom
                        self.drawing_overlay._base_dirty = True
                        self.drawing_overlay.set_zoom_factor(self.drawing_overlay._current_zoom_factor)
                        
            except Exception as load_e:
                logger.debug("DEBUG: Could not load linked elements for path %s: %s", path_id, load_e)
            
            # Fall back to position-based matching if no linked elements found
            if not linked_elements_loaded:
                logger.debug("DEBUG: No linked elements found, using position-based matching for path %s", path_id)
                
                # Find drawing elements that match the path's components and segments
                overlay_data = self.drawing_overlay.get_elements_data()
                drawing_components = overlay_data.get('components', [])
                drawing_segments = overlay_data.get('segments', [])
                
                # Match path components to drawing components
                for i, segment in enumerate(hvac_path.segments):
                    if segment.from_component:
                        db_comp = segment.from_component

                        # Look for matching component in drawing elements with fuzzy tolerance
                        found = False
                        tol = 12.0  # pixels tolerance (matching segment logic)
                        db_x = db_comp.x_position or 0
                        db_y = db_comp.y_position or 0
                        db_page = db_comp.page_number or 1  # Get page from database

                        for comp in drawing_components:
                            # Skip components on different pages to avoid cross-page contamination
                            comp_page = comp.get('page_number')
                            if comp_page is not None and comp_page != db_page:
                                continue
                            
                            # Normalize overlay component to base coordinates
                            comp_zoom = comp.get('saved_zoom') or 1.0
                            if comp_zoom <= 0:
                                comp_zoom = 1.0
                            comp_base_x = comp.get('x', 0) / comp_zoom
                            comp_base_y = comp.get('y', 0) / comp_zoom

                            if (abs(comp_base_x - db_x) <= tol and
                                abs(comp_base_y - db_y) <= tol and
                                comp.get('component_type') == db_comp.component_type):
                                if comp not in path_components:
                                    path_components.append(comp)
                                    # Add ALL required IDs for visibility matching and filtering
                                    comp['db_component_id'] = db_comp.id
                                    comp['hvac_component_id'] = db_comp.id
                                    comp['db_path_id'] = hvac_path.id
                                    comp['hvac_path_id'] = hvac_path.id
                                    # Use database page_number, not current_page
                                    if comp.get('page_number') is None:
                                        comp['page_number'] = db_page
                                found = True
                                break
                    
                    if segment.to_component:
                        db_comp = segment.to_component

                        # Look for matching component in drawing elements with fuzzy tolerance
                        found = False
                        tol = 12.0  # pixels tolerance (matching segment logic)
                        db_x = db_comp.x_position or 0
                        db_y = db_comp.y_position or 0
                        db_page = db_comp.page_number or 1  # Get page from database

                        for comp in drawing_components:
                            # Skip components on different pages to avoid cross-page contamination
                            comp_page = comp.get('page_number')
                            if comp_page is not None and comp_page != db_page:
                                continue
                            
                            # Normalize overlay component to base coordinates
                            comp_zoom = comp.get('saved_zoom') or 1.0
                            if comp_zoom <= 0:
                                comp_zoom = 1.0
                            comp_base_x = comp.get('x', 0) / comp_zoom
                            comp_base_y = comp.get('y', 0) / comp_zoom

                            if (abs(comp_base_x - db_x) <= tol and
                                abs(comp_base_y - db_y) <= tol and
                                comp.get('component_type') == db_comp.component_type):
                                if comp not in path_components:
                                    path_components.append(comp)
                                    # Add ALL required IDs for visibility matching and filtering
                                    comp['db_component_id'] = db_comp.id
                                    comp['hvac_component_id'] = db_comp.id
                                    comp['db_path_id'] = hvac_path.id
                                    comp['hvac_path_id'] = hvac_path.id
                                    # Use database page_number, not current_page
                                    if comp.get('page_number') is None:
                                        comp['page_number'] = db_page
                                found = True
                                break
                    
                    # Match segments (robust: allow small pixel tolerance on endpoints)
                    if segment.from_component and segment.to_component:
                        found = False
                        tol = 12.0  # pixels
                        fx = float(segment.from_component.x_position or 0.0)
                        fy = float(segment.from_component.y_position or 0.0)
                        tx = float(segment.to_component.x_position or 0.0)
                        ty = float(segment.to_component.y_position or 0.0)
                        # Get page from the segment's components (use from_component's page)
                        seg_db_page = segment.from_component.page_number or 1
                        
                        for seg in drawing_segments:
                            # Skip segments on different pages to avoid cross-page contamination
                            seg_page = seg.get('page_number')
                            if seg_page is not None and seg_page != seg_db_page:
                                continue
                            
                            # Check if this segment connects the same components (within tolerance)
                            from_comp = seg.get('from_component')
                            to_comp = seg.get('to_component')
                            if not (from_comp and to_comp):
                                continue
                            d1 = abs(float(from_comp.get('x') or 0) - fx) + abs(float(from_comp.get('y') or 0) - fy)
                            d2 = abs(float(to_comp.get('x') or 0) - tx) + abs(float(to_comp.get('y') or 0) - ty)
                            if d1 <= tol and d2 <= tol:
                                if seg not in path_segments:
                                    path_segments.append(seg)
                                    # Attach DB ids for edit lookups
                                    seg['db_segment_id'] = segment.id
                                    seg['db_path_id'] = hvac_path.id
                                    # Use database page_number, not current_page
                                    if seg.get('page_number') is None:
                                        seg['page_number'] = seg_db_page
                                    # Also synchronize overlay label length with DB value
                                    try:
                                        seg['length_real'] = float(getattr(segment, 'length', 0) or 0)
                                        fmtr = self.drawing_overlay.scale_manager.format_distance
                                        seg['length_formatted'] = fmtr(seg['length_real'])
                                    except Exception:
                                        pass
                                found = True
                                break
                
                # If position-matching found elements but no linked DB elements exist,
                # try to create visual elements from HVAC component positions as fallback
                if not path_components and not path_segments and hvac_path.segments:
                    logger.debug("DEBUG: Reconstructing visual elements from HVAC component positions for path %s", path_id)
                    path_components, path_segments = self._reconstruct_path_visuals_from_db(hvac_path)

            # If we have segments but no components (e.g. only segments were linked/saved),
            # reconstruct component visuals so the path renders with circles.
            if not path_components and hvac_path.segments:
                logger.debug("DEBUG: Reconstructing missing components for path %s", path_id)
                recon_components, recon_segments = self._reconstruct_path_visuals_from_db(hvac_path)
                if recon_components:
                    path_components = recon_components
                if not path_segments and recon_segments:
                    path_segments = recon_segments
            
            # Register the found elements
            if path_components or path_segments:
                self.drawing_overlay.register_path_elements(path_id, path_components, path_segments)
                logger.debug("DEBUG: Registered path %s with %s components and %s segments", path_id, len(path_components), len(path_segments))
                
                # If elements were reconstructed from DB (not linked elements), update zoom coordinates
                # This ensures elements with base zoom coordinates (saved_zoom=1.0) are properly scaled
                if not linked_elements_loaded:
                    self.drawing_overlay._base_dirty = True
                    self.drawing_overlay.set_zoom_factor(self.drawing_overlay._current_zoom_factor)
            
        except Exception as e:
            print(f"Error registering path elements for path {hvac_path.id}: {e}")
    
    def _reconstruct_path_visuals_from_db(self, hvac_path):
        """Reconstruct visual overlay elements from HVAC database records.
        
        This is a fallback method used when no linked DrawingElements exist and
        position-based matching fails. It creates new overlay elements from the
        HVACComponent and HVACSegment positions stored in the database.
        
        Only reconstructs elements for components on the current drawing AND page.
        Since HVACComponent doesn't store page_number, we use DrawingElement records
        to determine which page each component belongs to.
        
        Args:
            hvac_path: HVACPath object with segments and components
            
        Returns:
            Tuple of (components_list, segments_list) for overlay
        """
        path_components = []
        path_segments = []
        seen_comp_ids = set()
        
        # Get current drawing context
        current_drawing_id = self.drawing.id if self.drawing else None
        current_page = self.current_page_number
        
        # Build a set of hvac_component_ids that have DrawingElements on the current page
        # This is the source of truth for which components belong to which page
        components_on_current_page = set()
        # Also build a set of hvac_segment_ids that have DrawingElements on the current page
        segments_on_current_page = set()
        try:
            from models.drawing_elements import DrawingElement
            session = get_session()
            # Query DrawingElements for components on the current drawing/page
            comp_elements = session.query(DrawingElement.hvac_component_id).filter(
                DrawingElement.hvac_path_id == hvac_path.id,
                DrawingElement.drawing_id == current_drawing_id,
                DrawingElement.page_number == current_page,
                DrawingElement.hvac_component_id.isnot(None)
            ).all()
            components_on_current_page = {e[0] for e in comp_elements if e[0] is not None}
            
            # Query DrawingElements for segments on the current drawing/page
            seg_elements = session.query(DrawingElement.hvac_segment_id).filter(
                DrawingElement.hvac_path_id == hvac_path.id,
                DrawingElement.drawing_id == current_drawing_id,
                DrawingElement.page_number == current_page,
                DrawingElement.hvac_segment_id.isnot(None)
            ).all()
            segments_on_current_page = {e[0] for e in seg_elements if e[0] is not None}
            
            session.close()
            logger.debug("DEBUG: Found %s component IDs and %s segment IDs on page %s for path %s", len(components_on_current_page), len(segments_on_current_page), current_page, hvac_path.id)
                
        except Exception as e:
            logger.debug("DEBUG: Could not query DrawingElements for page filtering: %s", e)
        
        try:
            for segment in hvac_path.segments:
                # Reconstruct component visuals - only for components on this drawing AND page
                for db_comp in [segment.from_component, segment.to_component]:
                    if db_comp and db_comp.id not in seen_comp_ids:
                        # Skip components that are not on the current drawing
                        if current_drawing_id and db_comp.drawing_id != current_drawing_id:
                            continue
                        
                        # Skip components that are not on the current page
                        # First check if HVACComponent has page_number set (newer data)
                        comp_page = getattr(db_comp, 'page_number', None)
                        if comp_page is not None and comp_page != current_page:
                            logger.debug("DEBUG: Skipping component %s - page_number %s != current page %s", db_comp.id, comp_page, current_page)
                            continue
                        
                        # Fallback: check DrawingElement records for page info (older data)
                        if comp_page is None and components_on_current_page and db_comp.id not in components_on_current_page:
                            logger.debug("DEBUG: Skipping component %s - not in DrawingElements on page %s", db_comp.id, current_page)
                            continue
                            
                        # Check if this component already exists in overlay by DB ID
                        existing_comp = None
                        for overlay_comp in self.drawing_overlay.components:
                            existing_db_id = overlay_comp.get('db_component_id') or overlay_comp.get('hvac_component_id')
                            if existing_db_id and existing_db_id == db_comp.id:
                                existing_comp = overlay_comp
                                break
                        
                        if existing_comp:
                            # Use existing component, but ensure it has all DB IDs
                            existing_comp['db_component_id'] = db_comp.id
                            existing_comp['hvac_component_id'] = db_comp.id
                            existing_comp['db_path_id'] = hvac_path.id
                            existing_comp['hvac_path_id'] = hvac_path.id
                            path_components.append(existing_comp)
                        else:
                            # Create new visual element
                            # Get page_number from HVACComponent if available, otherwise from DrawingElement check
                            comp_page = getattr(db_comp, 'page_number', None)
                            comp_visual = {
                                'type': 'component',
                                'x': db_comp.x_position,
                                'y': db_comp.y_position,
                                'component_type': db_comp.component_type,
                                'custom_type_label': getattr(db_comp, 'custom_type_label', None),
                                'db_component_id': db_comp.id,
                                'hvac_component_id': db_comp.id,
                                'db_path_id': hvac_path.id,
                                'hvac_path_id': hvac_path.id,
                                'saved_zoom': 1.0,  # DB coordinates are at base zoom
                                # Always set page_number - use DB value if available, else current_page
                                # This prevents elements from appearing on all pages
                                'page_number': comp_page if comp_page is not None else current_page,
                            }
                            
                            # DEFENSIVE: Check for existing component at same position before appending
                            # This prevents duplicate components when matching fails due to coordinate mismatch
                            is_duplicate = False
                            for existing in self.drawing_overlay.components:
                                # Normalize both to base coordinates for comparison
                                exist_zoom = existing.get('saved_zoom') or 1.0
                                exist_x = existing.get('x', 0) / exist_zoom if exist_zoom > 0 else existing.get('x', 0)
                                exist_y = existing.get('y', 0) / exist_zoom if exist_zoom > 0 else existing.get('y', 0)
                                comp_x = db_comp.x_position
                                comp_y = db_comp.y_position
                                
                                if (abs(exist_x - comp_x) < 15 and 
                                    abs(exist_y - comp_y) < 15 and 
                                    existing.get('component_type') == db_comp.component_type):
                                    # Update existing component with DB IDs instead of creating duplicate
                                    existing['db_component_id'] = db_comp.id
                                    existing['hvac_component_id'] = db_comp.id
                                    existing['db_path_id'] = hvac_path.id
                                    existing['hvac_path_id'] = hvac_path.id
                                    path_components.append(existing)
                                    is_duplicate = True
                                    logger.debug("DEBUG: Found existing component at similar position, updated with DB IDs instead of creating duplicate")
                                    break
                            
                            if not is_duplicate:
                                path_components.append(comp_visual)
                                self.drawing_overlay.components.append(comp_visual)
                        seen_comp_ids.add(db_comp.id)
                
                # Reconstruct segment visual - only if BOTH endpoints are on this drawing AND page
                if segment.from_component and segment.to_component:
                    from_comp = segment.from_component
                    to_comp = segment.to_component
                    
                    # Skip segments where either endpoint is not on the current drawing
                    if current_drawing_id:
                        if from_comp.drawing_id != current_drawing_id or to_comp.drawing_id != current_drawing_id:
                            continue

                    # Skip segments whose endpoints live on another page. The two
                    # DrawingElement-based checks below are skipped when this page
                    # has no rows for the path (the usual case off its own page),
                    # so this check must not depend on them.
                    from_page = getattr(from_comp, 'page_number', None)
                    to_page = getattr(to_comp, 'page_number', None)
                    if ((from_page is not None and from_page != current_page) or
                            (to_page is not None and to_page != current_page)):
                        continue

                    # CRITICAL: If we have DrawingElement records for some components but NOT for
                    # the segment endpoints, skip this segment - it belongs to a different page
                    if components_on_current_page:
                        if from_comp.id not in components_on_current_page or to_comp.id not in components_on_current_page:
                            logger.debug("DEBUG: Skipping segment %s - endpoints not on page %s", segment.id, current_page)
                            continue
                    
                    # Also skip if segment's DrawingElement is not on the current page
                    if segments_on_current_page and segment.id not in segments_on_current_page:
                        logger.debug("DEBUG: Skipping segment %s - not in DrawingElements on page %s", segment.id, current_page)
                        continue
                    
                    # Check if this segment already exists in overlay by DB ID
                    existing_seg = None
                    for overlay_seg in self.drawing_overlay.segments:
                        existing_db_id = overlay_seg.get('db_segment_id') or overlay_seg.get('hvac_segment_id')
                        if existing_db_id and existing_db_id == segment.id:
                            existing_seg = overlay_seg
                            break
                    
                    if existing_seg:
                        # Use existing segment
                        path_segments.append(existing_seg)
                    else:
                        # Create new visual element
                        # Get page_number from endpoint components if available
                        seg_page = getattr(from_comp, 'page_number', None) or getattr(to_comp, 'page_number', None)
                        seg_visual = {
                            'type': 'segment',
                            'start_x': from_comp.x_position,
                            'start_y': from_comp.y_position,
                            'end_x': to_comp.x_position,
                            'end_y': to_comp.y_position,
                            'from_component': {
                                'x': from_comp.x_position,
                                'y': from_comp.y_position,
                                'component_type': from_comp.component_type,
                            },
                            'to_component': {
                                'x': to_comp.x_position,
                                'y': to_comp.y_position,
                                'component_type': to_comp.component_type,
                            },
                            'db_segment_id': segment.id,
                            'hvac_segment_id': segment.id,
                            'db_path_id': hvac_path.id,
                            'hvac_path_id': hvac_path.id,
                            'length_real': segment.length,
                            'saved_zoom': 1.0,  # DB coordinates are at base zoom
                            # Always set page_number - use endpoint value if available, else current_page
                            # This prevents segments from appearing on all pages
                            'page_number': seg_page if seg_page is not None else current_page,
                        }
                        
                        # Format length for display
                        try:
                            fmtr = self.drawing_overlay.scale_manager.format_distance
                            seg_visual['length_formatted'] = fmtr(segment.length or 0)
                        except Exception:
                            seg_visual['length_formatted'] = f"{segment.length:.1f} ft" if segment.length else "0 ft"

                        # DEFENSIVE: Check for existing segment at same position before appending
                        is_seg_duplicate = False
                        for existing_seg in self.drawing_overlay.segments:
                            # Normalize both to base coordinates for comparison
                            exist_zoom = existing_seg.get('saved_zoom') or 1.0
                            if exist_zoom <= 0:
                                exist_zoom = 1.0
                            exist_sx = existing_seg.get('start_x', 0) / exist_zoom
                            exist_sy = existing_seg.get('start_y', 0) / exist_zoom
                            exist_ex = existing_seg.get('end_x', 0) / exist_zoom
                            exist_ey = existing_seg.get('end_y', 0) / exist_zoom
                            
                            seg_sx = seg_visual['start_x']
                            seg_sy = seg_visual['start_y']
                            seg_ex = seg_visual['end_x']
                            seg_ey = seg_visual['end_y']
                            
                            if (abs(exist_sx - seg_sx) < 15 and abs(exist_sy - seg_sy) < 15 and
                                abs(exist_ex - seg_ex) < 15 and abs(exist_ey - seg_ey) < 15):
                                # Update existing segment with DB IDs instead of creating duplicate
                                existing_seg['db_segment_id'] = segment.id
                                existing_seg['hvac_segment_id'] = segment.id
                                existing_seg['db_path_id'] = hvac_path.id
                                existing_seg['hvac_path_id'] = hvac_path.id
                                path_segments.append(existing_seg)
                                is_seg_duplicate = True
                                logger.debug("DEBUG: Found existing segment at similar position, updated with DB IDs instead of creating duplicate")
                                break
                        
                        if not is_seg_duplicate:
                            path_segments.append(seg_visual)
                            self.drawing_overlay.segments.append(seg_visual)
            
            logger.debug("DEBUG: Reconstructed %s components and %s segments from DB for path %s", len(path_components), len(path_segments), hvac_path.id)
            
        except Exception as e:
            print(f"Error reconstructing path visuals from DB: {e}")
        
        return path_components, path_segments
    
    def register_path_elements_for_path(self, hvac_path):
        """Register path elements for a given HVAC path (alias for register_existing_path_elements)"""
        self.register_existing_path_elements(hvac_path)

    def save_path_drawing_elements(self, hvac_path_id, components, segments):
        """Save drawing elements linked to an HVAC path for persistent storage.
        
        This ensures that visual overlay elements (components and segments) are
        stored in the database linked to their HVAC path, enabling reliable
        reconstruction when the project is reloaded.
        
        Args:
            hvac_path_id: ID of the HVACPath to link elements to
            components: List of component element dicts from overlay
            segments: List of segment element dicts from overlay
        """
        if not self.drawing or not hvac_path_id:
            return
            
        try:
            # Mark components and segments with HVAC path ID before saving
            for comp in (components or []):
                comp['hvac_path_id'] = hvac_path_id
                comp['db_path_id'] = hvac_path_id
                if comp.get('page_number') is None:
                    comp['page_number'] = self.current_page_number
                # Also try to link to specific component ID if available
                db_comp_id = comp.get('db_component_id')
                if db_comp_id:
                    comp['hvac_component_id'] = db_comp_id
            
            for seg in (segments or []):
                seg['hvac_path_id'] = hvac_path_id
                seg['db_path_id'] = hvac_path_id
                if seg.get('page_number') is None:
                    seg['page_number'] = self.current_page_number
                # Also try to link to specific segment ID if available
                db_seg_id = seg.get('db_segment_id')
                if db_seg_id:
                    seg['hvac_segment_id'] = db_seg_id
            
            # Normalize components to base zoom before saving
            normalized_components = []
            for comp in (components or []):
                comp_z = comp.get('saved_zoom') or 1.0
                if comp_z <= 0:
                    comp_z = 1.0
                normalized = comp.copy()
                # Convert to base coordinates
                if comp.get('x') is not None:
                    normalized['x'] = comp.get('x', 0) / comp_z
                if comp.get('y') is not None:
                    normalized['y'] = comp.get('y', 0) / comp_z
                normalized['saved_zoom'] = 1.0  # Store at base zoom
                normalized_components.append(normalized)
            
            # Normalize segments to base zoom before saving
            normalized_segments = []
            for seg in (segments or []):
                seg_z = seg.get('saved_zoom') or 1.0
                if seg_z <= 0:
                    seg_z = 1.0
                normalized = seg.copy()
                # Convert to base coordinates
                if seg.get('start_x') is not None:
                    normalized['start_x'] = seg.get('start_x', 0) / seg_z
                if seg.get('start_y') is not None:
                    normalized['start_y'] = seg.get('start_y', 0) / seg_z
                if seg.get('end_x') is not None:
                    normalized['end_x'] = seg.get('end_x', 0) / seg_z
                if seg.get('end_y') is not None:
                    normalized['end_y'] = seg.get('end_y', 0) / seg_z
                normalized['saved_zoom'] = 1.0  # Store at base zoom
                normalized_segments.append(normalized)
            
            # Use the element manager to save path-linked elements
            elements_saved = self.element_manager.save_path_elements(
                self.drawing.id,
                self.project_id,
                hvac_path_id,
                normalized_components,
                normalized_segments,
                self.current_page_number
            )
            
            logger.debug("DEBUG: Saved %s drawing elements linked to path %s", elements_saved, hvac_path_id)
            
        except Exception as e:
            print(f"Error saving path drawing elements: {e}")

    def _on_segment_saved(self, segment) -> None:
        """After editing a segment in the dialog, update any registered overlay
        segment to reflect the new length so UI values stay linked.
        """
        try:
            # Refresh from database to ensure we have the latest state
            self.refresh_segment_from_database(segment.id)
            
            if not self.drawing_overlay:
                return
            seg_id = getattr(segment, 'id', None)
            if seg_id is None:
                return
            updated = False
            for seg in self.drawing_overlay.segments:
                try:
                    if int(seg.get('db_segment_id')) == int(seg_id):
                        new_len = float(getattr(segment, 'length', 0) or 0)
                        seg['length_real'] = new_len
                        fmtr = self.drawing_overlay.scale_manager.format_distance
                        seg['length_formatted'] = fmtr(new_len)
                        updated = True
                        break
                except Exception:
                    continue
            if updated:
                # Ensure tools see the latest geometry/meta
                try:
                    self.drawing_overlay.update_segment_tool_components()
                except Exception:
                    pass
                self.drawing_overlay.update()
        except Exception:
            pass
    
    def register_all_elements_to_path(self, path_id: int):
        """Register all currently drawn elements to the specified path"""
        if not self.drawing_overlay:
            return
            
        try:
            # Get all current drawing elements
            overlay_data = self.drawing_overlay.get_elements_data()
            all_components = overlay_data.get('components', [])
            all_segments = overlay_data.get('segments', [])
            
            # Register all elements to this path
            self.drawing_overlay.register_path_elements(path_id, all_components, all_segments)
            
            # Show confirmation
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.information(self, "Elements Registered", 
                                  f"Registered {len(all_components)} components and {len(all_segments)} segments to path {path_id}.\n\n"
                                  "Now when you hide this path, all drawing elements will be hidden.")
            
        except Exception as e:
            from PySide6.QtWidgets import QMessageBox
            QMessageBox.critical(self, "Registration Error", f"Failed to register elements:\n{str(e)}")
    
    def on_path_selected(self, item: QListWidgetItem):
        """Handle path selection in the Saved Paths list - enters edit mode for that path"""
        try:
            hvac_path = item.data(Qt.UserRole)
            if not hvac_path:
                return
            
            # Set editing mode
            self.editing_path_id = hvac_path.id
            self.editing_path_name = hvac_path.name
            
            # Update mode indicator
            self.path_mode_label.setText(f"Editing: {hvac_path.name}")
            self.path_mode_label.setStyleSheet("font-weight: bold; color: #4CAF50; padding: 2px;")
            self._update_tool_badge()
            
            # Populate the Path Element List with this path's elements
            self.populate_path_element_list(hvac_path)
            
            # Also make sure the path is visible on drawing
            self.show_path_on_drawing(hvac_path.id)
            
            # Update analysis panel to show this path's calculations
            if hasattr(self, 'analysis_panel') and self.analysis_panel:
                self.analysis_panel.set_path(hvac_path.id)
            
            logger.debug("DEBUG: Selected path %s (%s) for editing", hvac_path.id, hvac_path.name)
            
        except Exception as e:
            print(f"ERROR: on_path_selected failed: {e}")
    
    def enter_new_path_mode(self):
        """Enter new path creation mode - clears selection and resets element list"""
        # Reset editing state
        self.editing_path_id = None
        self.editing_path_name = None
        
        # Update mode indicator
        self.path_mode_label.setText("Mode: Creating New Path")
        self.path_mode_label.setStyleSheet("font-weight: bold; color: #2196F3; padding: 2px;")
        self._update_tool_badge()
        
        # Clear path selection in the Saved Paths list
        self.paths_list.clearSelection()
        
        # Clear the Path Element List
        self.elements_list.clear()
        
        # Clear the drawing overlay of any temporary elements (but keep path-registered elements)
        if self.drawing_overlay:
            self.drawing_overlay.clear_unsaved_elements()
        
        # Update the elements display summary
        self.update_elements_display()
        
        # Update status bar
        self.status_bar.showMessage("Entered new path creation mode - draw components and segments", 3000)
        
        logger.debug("DEBUG: Entered new path creation mode")
    
    def populate_path_element_list(self, hvac_path):
        """Populate the Path Element List with a path's components and segments"""
        try:
            # Clear the current list
            self.elements_list.clear()
            
            if not hvac_path or not hvac_path.segments:
                return
            
            # Track unique components (segments reference from/to components)
            seen_component_ids = set()
            component_count = 0
            segment_count = 0
            
            # Process each segment to extract components
            for segment in hvac_path.segments:
                # Add from_component if not already added
                if segment.from_component and segment.from_component.id not in seen_component_ids:
                    seen_component_ids.add(segment.from_component.id)
                    comp = segment.from_component
                    comp_type = comp.component_type or 'unknown'
                    comp_name = comp.name or comp_type.upper()
                    
                    item = QListWidgetItem(f"🔧 {comp_name} ({comp_type})")
                    item.setData(Qt.UserRole, {
                        'type': 'component',
                        'component_type': comp_type,
                        'x': comp.x_position,
                        'y': comp.y_position,
                        'db_component_id': comp.id,
                        'db_path_id': hvac_path.id
                    })
                    self.elements_list.addItem(item)
                    component_count += 1
                
                # Add to_component if not already added
                if segment.to_component and segment.to_component.id not in seen_component_ids:
                    seen_component_ids.add(segment.to_component.id)
                    comp = segment.to_component
                    comp_type = comp.component_type or 'unknown'
                    comp_name = comp.name or comp_type.upper()
                    
                    item = QListWidgetItem(f"🔧 {comp_name} ({comp_type})")
                    item.setData(Qt.UserRole, {
                        'type': 'component',
                        'component_type': comp_type,
                        'x': comp.x_position,
                        'y': comp.y_position,
                        'db_component_id': comp.id,
                        'db_path_id': hvac_path.id
                    })
                    self.elements_list.addItem(item)
                    component_count += 1
                
                # Add the segment itself
                length = segment.length or 0
                length_formatted = self.scale_manager.format_distance(length) if self.scale_manager else f"{length:.1f} ft"
                
                from_name = segment.from_component.name if segment.from_component else "?"
                to_name = segment.to_component.name if segment.to_component else "?"
                
                item = QListWidgetItem(f"━ Duct: {from_name} → {to_name} ({length_formatted})")
                item.setData(Qt.UserRole, {
                    'type': 'segment',
                    'length_real': length,
                    'length_formatted': length_formatted,
                    'db_segment_id': segment.id,
                    'db_path_id': hvac_path.id
                })
                self.elements_list.addItem(item)
                segment_count += 1
            
            logger.debug("DEBUG: Populated path element list with %s components and %s segments", component_count, segment_count)
            
        except Exception as e:
            print(f"ERROR: populate_path_element_list failed: {e}")
    
    def toggle_path_visibility(self, path_id: int, visible: bool, button: QPushButton):
        """Toggle a path's visibility using the eye button.

        visible=True (checked) means path should be shown
        visible=False (unchecked) means path should be hidden
        """
        # Update button appearance
        if visible:
            button.setText("👁️")  # Open eye for visible
        else:
            button.setText("👁️‍🗨️")  # Closed eye for hidden
            
        # Route through standard helpers to keep hidden/visible
        # state consistent for normal and path-only modes.
        if visible:
            self.show_path_on_drawing(path_id)
        else:
            self.hide_path_on_drawing(path_id)
    
    def force_show_path(self, path_id: int):
        """Force show a path (debug method)"""
        logger.debug("DEBUG: Force showing path %s", path_id)
        
        # Find and activate the toggle button
        for i in range(self.paths_list.count()):
            item = self.paths_list.item(i)
            hvac_path = item.data(Qt.UserRole)
            if hvac_path and hvac_path.id == path_id:
                widget = self.paths_list.itemWidget(item)
                if widget:
                    toggle_btn = widget.findChild(QPushButton)
                    if toggle_btn and not toggle_btn.isChecked():
                        toggle_btn.setChecked(True)
                        toggle_btn.clicked.emit(True)
                        logger.debug("DEBUG: Force-activated toggle button for path %s", path_id)
                break
    
    def toggle_path_only_mode(self, checked: bool):
        """Toggle path-only display mode"""
        if self.drawing_overlay:
            self.drawing_overlay.path_only_mode = checked
            self.drawing_overlay.update()
            logger.debug("DEBUG: Path-only mode set to %s", checked)
    
    def _on_component_saved(self, component) -> None:
        """After editing a component in the dialog, refresh component data from database"""
        try:
            # Refresh from database to ensure we have the latest state
            self.refresh_component_from_database(component.id)
            
        except Exception as e:
            logger.warning("_on_component_saved failed: %s", e)

    def refresh_segment_from_database(self, segment_id):
        """Refresh segment data from database to ensure UI displays latest values"""
        try:
            from models import get_session
            from models.hvac import HVACSegment
            session = get_session()
            segment = session.query(HVACSegment).filter(HVACSegment.id == segment_id).first()
            if segment:
                # Update any cached segment data or UI elements
                self.update_cached_segment_data(segment)
            session.close()
        except Exception as e:
            logger.warning("refresh_segment_from_database failed: %s", e)
    
    def refresh_component_from_database(self, component_id):
        """Refresh component data from database to ensure UI displays latest values"""
        try:
            from models import get_session
            from models.hvac import HVACComponent
            session = get_session()
            component = session.query(HVACComponent).filter(HVACComponent.id == component_id).first()
            if component:
                # Update any cached component data or UI elements
                self.update_cached_component_data(component)
            session.close()
        except Exception as e:
            logger.warning("refresh_component_from_database failed: %s", e)
    
    def refresh_space_from_database(self, space_id):
        """Refresh space data from database to ensure UI displays latest values"""
        try:
            from models import get_session
            from models.space import Space
            session = get_session()
            space = session.query(Space).filter(Space.id == space_id).first()
            if space:
                # Update any cached space data or UI elements
                self.update_cached_space_data(space)
            session.close()
        except Exception as e:
            logger.warning("refresh_space_from_database failed: %s", e)
    
    def update_cached_segment_data(self, segment):
        """Update any cached segment data with fresh database values"""
        # This method can be extended to update specific UI elements
        # For now, just refresh the overlay display
        if self.drawing_overlay:
            self.drawing_overlay.update()
    
    def update_cached_component_data(self, component):
        """Update any cached component data with fresh database values"""
        # This method can be extended to update specific UI elements
        # For now, just refresh the overlay display
        if self.drawing_overlay:
            self.drawing_overlay.update()
    
    def update_cached_space_data(self, space):
        """Update any cached space data with fresh database values"""
        # This method can be extended to update specific UI elements
        pass

    # ========== Analysis Panel Integration Methods ==========
    
    def on_drawing_element_hovered(self, element_id: object, element_type: str):
        """Handle element hover on drawing - highlight in analysis panel"""
        if hasattr(self, 'analysis_panel') and self.analysis_panel:
            self.analysis_panel.highlight_element_card(element_id, element_type)
    
    def on_drawing_element_unhovered(self):
        """Handle element unhover on drawing - clear highlight in analysis panel"""
        if hasattr(self, 'analysis_panel') and self.analysis_panel:
            self.analysis_panel.clear_highlight()
    
    def toggle_analysis_panel(self):
        """Toggle the analysis panel visibility"""
        if hasattr(self, 'analysis_panel') and self.analysis_panel:
            if self.analysis_panel.content_widget.isVisible():
                self.analysis_panel.collapse()
            else:
                self.analysis_panel.expand()

    def toggle_spaces_panel(self):
        """Toggle the drawing spaces panel visibility"""
        if hasattr(self, 'spaces_panel') and self.spaces_panel:
            if self.spaces_panel.content_widget.isVisible():
                self.spaces_panel.collapse()
            else:
                self.spaces_panel.expand()
    
    def show_path_in_analysis_panel(self, path_id: int):
        """Show a specific path in the analysis panel"""
        if hasattr(self, 'analysis_panel') and self.analysis_panel:
            self.analysis_panel.expand()
            self.analysis_panel.set_path(path_id)
    
    def highlight_element_on_drawing(self, element_id: object, element_type: str):
        """Highlight a specific element on the drawing overlay (called from analysis panel hover)"""
        if not self.drawing_overlay:
            return
        
        try:
            # Set highlighted element in overlay
            self.drawing_overlay.set_highlighted_element(element_id, element_type)
            self.drawing_overlay.update()
        except AttributeError:
            # If method doesn't exist yet, just log
            logger.debug("DEBUG: highlight_element_on_drawing - overlay doesn't support highlighting yet")
    
    def clear_element_highlight_on_drawing(self):
        """Clear element highlight on drawing (called from analysis panel unhover)"""
        if not self.drawing_overlay:
            return
        
        try:
            self.drawing_overlay.clear_highlighted_element()
            self.drawing_overlay.update()
        except AttributeError:
            pass
    
    def select_element_on_drawing(self, element_id: object, element_type: str):
        """Select an element on the drawing (called from analysis panel click)"""
        if not self.drawing_overlay:
            return
        
        try:
            self.drawing_overlay.set_selected_element(element_id, element_type)
            self.drawing_overlay.update()
        except AttributeError:
            logger.debug("DEBUG: select_element_on_drawing - overlay doesn't support selection yet")
    
    def pan_to_element_on_drawing(self, element_id: object, element_type: str):
        """Pan the drawing view to show a specific element"""
        if not self.drawing_overlay or not self.pdf_viewer:
            return
        
        try:
            # Find element position on drawing
            pos = self._find_element_position(element_id, element_type)
            if pos:
                # Pan viewer to center on position
                self.pdf_viewer.center_on_point(pos[0], pos[1])
        except Exception as e:
            logger.warning("pan_to_element_on_drawing error: %s", e)
    
    def navigate_to_location(self, drawing_id: int, page_number: int,
                             center_x: float = None, center_y: float = None):
        """Navigate the viewer to a specific drawing page and optional position.

        If drawing_id matches this window's drawing, jumps to the page directly.
        Otherwise, looks for an existing DrawingInterface for that drawing or opens
        a new one, then navigates to the requested page.
        """
        from PySide6.QtWidgets import QApplication

        if self.drawing and self.drawing.id == drawing_id:
            self._jump_to_page_and_center(page_number, center_x, center_y)
            self.show()
            self.raise_()
            self.activateWindow()
            return

        # Find an already-open DrawingInterface for the target drawing
        for widget in QApplication.topLevelWidgets():
            if (isinstance(widget, DrawingInterface)
                    and widget.drawing
                    and widget.drawing.id == drawing_id):
                widget.navigate_to_location(drawing_id, page_number, center_x, center_y)
                widget.raise_()
                widget.activateWindow()
                return

        # Open a new DrawingInterface for the target drawing and navigate after load
        new_iface = DrawingInterface(drawing_id, self.project_id)

        def _on_loaded():
            new_iface._jump_to_page_and_center(page_number, center_x, center_y)

        QTimer.singleShot(300, _on_loaded)
        new_iface.show()

    def _jump_to_page_and_center(self, page_number: int,
                                 center_x: float = None, center_y: float = None):
        """Jump the PDF viewer to page_number (1-indexed) and optionally center."""
        if not self.pdf_viewer:
            return
        if page_number:
            self.pdf_viewer.go_to_page(page_number)
        if center_x is not None and center_y is not None:
            self.pdf_viewer.center_on_point(center_x, center_y)

    def _find_element_position(self, element_id: object, element_type: str):
        """Find the position of an element on the drawing"""
        if not element_id:
            return None
        
        # Check components
        for comp in self.drawing_overlay.components:
            comp_id = comp.get('id') or comp.get('db_id')
            if comp_id == element_id:
                return (comp.get('x', 0), comp.get('y', 0))
        
        # Check segments (return midpoint)
        for seg in self.drawing_overlay.segments:
            seg_id = seg.get('id') or seg.get('db_id')
            if seg_id == element_id:
                x1, y1 = seg.get('start_x', 0), seg.get('start_y', 0)
                x2, y2 = seg.get('end_x', 0), seg.get('end_y', 0)
                return ((x1 + x2) / 2, (y1 + y2) / 2)
        
        # Check if it's a space/receiver
        if element_type in ('receiver', 'space'):
            for space_data in self.drawing_overlay.saved_spaces:
                if space_data.get('id') == element_id:
                    # Return center of space polygon
                    coords = space_data.get('coordinates', [])
                    if coords:
                        xs = [c[0] for c in coords]
                        ys = [c[1] for c in coords]
                        return (sum(xs) / len(xs), sum(ys) / len(ys))
        
        return None
    
    def on_analysis_path_changed(self, path_id: int):
        """Handle when the analysis panel selects a different path"""
        # Update the visible paths to show this path on the drawing
        if path_id and self.drawing_overlay:
            # Add to visible paths
            self.visible_paths.add(path_id)
            # Use set_visible_paths which takes a list of path IDs
            self.drawing_overlay.set_visible_paths(list(self.visible_paths))
            self.drawing_overlay.update()
            
            # Also update the paths list selection
            for i in range(self.paths_list.count()):
                item = self.paths_list.item(i)
                if item:
                    item_path = item.data(Qt.UserRole)
                    if item_path and getattr(item_path, 'id', None) == path_id:
                        self.paths_list.setCurrentItem(item)
                        break
    
    def edit_element_from_analysis(self, element_id: object, element_type: str):
        """Open edit dialog for an element (called from analysis panel double-click)"""
        if not element_id:
            return
        
        try:
            from models.hvac import HVACSegment, HVACComponent

            if element_type in ('segment', 'duct'):
                session = get_session()
                segment = session.query(HVACSegment).filter(HVACSegment.id == element_id).first()
                if segment:
                    dialog = HVACSegmentDialog(
                        self,
                        hvac_path_id=segment.hvac_path_id,
                        from_component=segment.from_component,
                        to_component=segment.to_component,
                        segment=segment
                    )
                    dialog.segment_saved.connect(self._on_segment_saved)
                    if dialog.exec() == QDialog.Accepted:
                        if hasattr(self, 'analysis_panel'):
                            self.analysis_panel._recalculate_path()
                session.close()

            elif element_type in ('receiver', 'space', 'terminal'):
                session = get_session()
                space = session.query(Space).filter(Space.id == element_id).first()
                if space:
                    dialog = SpaceEditDialog(self, space)
                    dialog.show()
                session.close()

            elif element_type in ('source', 'component', 'ahu', 'fan', 'mechanical_unit',
                                  'elbow', 'silencer', 'diffuser', 'damper',
                                  'branch_takeoff_90', 'junction_t'):
                session = get_session()
                component = session.query(HVACComponent).filter(HVACComponent.id == element_id).first()
                if component:
                    dialog = HVACComponentDialog(
                        self,
                        project_id=self.project_id,
                        drawing_id=self.drawing_id,
                        page_number=self.current_page_number,
                        component=component
                    )
                    if dialog.exec() == QDialog.Accepted:
                        if hasattr(self, 'analysis_panel'):
                            self.analysis_panel._recalculate_path()
                session.close()
                
        except Exception as e:
            logger.exception("edit_element_from_analysis error: %s", e)
    
    def refresh_analysis_panel(self):
        """Refresh the analysis panel data"""
        if hasattr(self, 'analysis_panel') and self.analysis_panel:
            self.analysis_panel.refresh_paths()

    def _on_silencer_placement_from_panel(self, path_id: int, component_id: int, silencer_data: dict):
        """Handle silencer placement request from the analysis panel"""
        if not self.drawing_overlay:
            QMessageBox.warning(self, "Error", "Drawing overlay not available.")
            return

        # Connect signals from overlay for this placement session
        try:
            self.drawing_overlay.silencer_position_changed.disconnect(self._on_silencer_position_changed)
        except Exception:
            pass
        try:
            self.drawing_overlay.silencer_placement_finished.disconnect(self._on_silencer_placement_finished)
        except Exception:
            pass
        try:
            self.drawing_overlay.silencer_placement_cancelled.disconnect(self._on_silencer_placement_cancelled)
        except Exception:
            pass

        self.drawing_overlay.silencer_position_changed.connect(self._on_silencer_position_changed)
        self.drawing_overlay.silencer_placement_finished.connect(self._on_silencer_placement_finished)
        self.drawing_overlay.silencer_placement_cancelled.connect(self._on_silencer_placement_cancelled)

        # Store for later
        self._placing_silencer_path_id = path_id
        self._placing_silencer_component_id = component_id

        # Enter placement mode on overlay
        self.drawing_overlay.enter_silencer_placement_mode(path_id, silencer_data)

        # Show status message
        self.status_bar.showMessage(
            "📍 SILENCER PLACEMENT: Drag along path to position. Press Esc to cancel.", 0
        )

    def _on_silencer_position_changed(self, position_data: dict):
        """Handle real-time silencer position updates during drag"""
        # Update analysis panel NC table with live preview
        if hasattr(self, 'analysis_panel') and self.analysis_panel:
            self.analysis_panel.update_for_silencer_position(position_data, is_live=True)

    def _on_silencer_placement_finished(self, position_data: dict):
        """Handle silencer placement completion"""
        from models import get_session
        from models.hvac import HVACComponent, HVACSegment

        component_id = position_data.get('component_id')
        position_on_path = position_data.get('position_on_path')
        elbow_component_id = position_data.get('elbow_component_id')
        segment_id = position_data.get('segment_id')

        try:
            session = get_session()
            silencer = session.query(HVACComponent).filter(HVACComponent.id == component_id).first()
            if silencer:
                silencer.position_on_path = position_on_path
                silencer.elbow_component_id = elbow_component_id

                # Update position coordinates based on segment if available
                if segment_id and position_on_path is not None:
                    seg = session.query(HVACSegment).filter(HVACSegment.id == segment_id).first()
                    if seg and seg.from_component and seg.to_component:
                        t = position_on_path
                        silencer.x_position = seg.from_component.x_position + t * (
                            seg.to_component.x_position - seg.from_component.x_position)
                        silencer.y_position = seg.from_component.y_position + t * (
                            seg.to_component.y_position - seg.from_component.y_position)

                session.commit()
            session.close()
        except Exception as e:
            print(f"Error saving silencer position: {e}")

        # Update analysis panel
        if hasattr(self, 'analysis_panel') and self.analysis_panel:
            self.analysis_panel.update_for_silencer_position(position_data, is_live=False)
            # Recalculate path
            self.analysis_panel._recalculate_path()

        # Clear status
        self.status_bar.showMessage("Silencer position saved", 3000)

        # Cleanup
        if hasattr(self, '_placing_silencer_path_id'):
            del self._placing_silencer_path_id
        if hasattr(self, '_placing_silencer_component_id'):
            del self._placing_silencer_component_id

    def _on_silencer_placement_cancelled(self):
        """Handle silencer placement cancellation"""
        # Revert analysis panel NC table
        if hasattr(self, 'analysis_panel') and self.analysis_panel:
            self.analysis_panel.revert_nc_table()

        # Clear status
        self.status_bar.showMessage("Silencer placement cancelled", 3000)

        # Cleanup
        if hasattr(self, '_placing_silencer_path_id'):
            del self._placing_silencer_path_id
        if hasattr(self, '_placing_silencer_component_id'):
            del self._placing_silencer_component_id

    def closeEvent(self, event):
        """Handle window close event"""
        self.save_drawing_to_db()
        self.finished.emit()
        event.accept()

    def create_room_from_polygon(self, polygon_data):
        """Create a room/space from polygon data"""
        if not polygon_data:
            QMessageBox.warning(self, "Error", "No polygon data available.")
            return
        try:
            # Reuse RoomPropertiesDialog; it reads area/perimeter generically
            dialog = RoomPropertiesDialog(self, polygon_data, self.scale_manager)
            dialog.space_created.connect(self.handle_space_created)
            dialog.exec()
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Failed to create room properties dialog:\n{str(e)}")