"""
HVAC Component Dialog - Add and edit HVAC components with noise properties
"""

from typing import Union, Optional
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
                             QLabel, QLineEdit, QTextEdit, QComboBox, QWidget,
                             QPushButton, QGroupBox, QDoubleSpinBox,
                             QMessageBox, QSpinBox, QCheckBox)
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont

from models import get_session
from models.database import get_hvac_session
from models.mechanical import MechanicalUnit
from models.hvac import HVACComponent, HVACPath, HVACSegment, SilencerProduct
from data.components import STANDARD_COMPONENTS
from calculations.hvac_constants import get_default_cfm_for_component, is_valid_cfm_value


class HVACComponentDialog(QDialog):
    """Dialog for adding and editing HVAC components"""
    
    component_saved = Signal(HVACComponent)  # Emits saved component
    
    def __init__(self, parent=None, project_id=None, drawing_id=None, page_number=1, component=None):
        super().__init__(parent)
        self.project_id = project_id
        self.drawing_id = drawing_id
        self.page_number = page_number  # Page number for multi-page PDFs
        self.component = component  # Existing component for editing
        self.is_editing = component is not None
        # Track a selected Mechanical Unit from the chooser so we can persist on save
        self._selected_mech_unit_id = None
        # Track selected silencer product for silencer components
        self._selected_silencer_product_id = None

        self.init_ui()
        if self.is_editing:
            self.load_component_data()
        # Allow parent to feed HVAC engine context for passive components
        self._passive_context_elem = None
        
    def init_ui(self):
        """Initialize the user interface"""
        title = "Edit HVAC Component" if self.is_editing else "Add HVAC Component"
        self.setWindowTitle(title)
        self.setModal(True)
        self.resize(500, 400)
        
        layout = QVBoxLayout()
        
        # Header
        header_label = QLabel(title)
        header_label.setFont(QFont("Arial", 14, QFont.Bold))
        header_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(header_label)
        
        # Component Information
        info_group = QGroupBox("Component Information")
        info_layout = QFormLayout()
        
        # Component name
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("e.g., AHU-1, VAV-Box-A, Diffuser-101")
        info_layout.addRow("Component Name:", self.name_edit)
        
        # Component type
        self.type_combo = QComboBox()
        component_types = list(STANDARD_COMPONENTS.keys())
        self.type_combo.addItems(component_types)
        self.type_combo.currentTextChanged.connect(self.on_component_type_changed)
        info_layout.addRow("Component Type:", self.type_combo)
        
        # Custom type label (shown when type is 'custom')
        self.custom_label_edit = QLineEdit()
        self.custom_label_edit.setPlaceholderText("e.g., Unit Heater, Linear Slot Diffuser")
        self.custom_label_row_widget = QWidget()
        custom_label_row_layout = QHBoxLayout(self.custom_label_row_widget)
        custom_label_row_layout.setContentsMargins(0, 0, 0, 0)
        custom_label_row_layout.addWidget(QLabel("Custom Type Label:"))
        custom_label_row_layout.addWidget(self.custom_label_edit)
        info_layout.addRow(self.custom_label_row_widget)
        self.custom_label_row_widget.setVisible(False)
        
        # Import from Library button row (mechanical units)
        import_row = QHBoxLayout()
        self.import_from_library_btn = QPushButton("Import from Library Mech. Units")
        self.import_from_library_btn.setToolTip("Load name/type (and standard noise) from project Mechanical Units library")
        self.import_from_library_btn.clicked.connect(self.import_from_library_mechanical_units)
        import_row.addWidget(self.import_from_library_btn)
        import_row.addStretch()
        info_layout.addRow("", self.import_from_library_btn)

        info_group.setLayout(info_layout)
        layout.addWidget(info_group)
        
        # Position Information
        position_group = QGroupBox("Position on Drawing")
        position_layout = QFormLayout()
        
        # X position
        self.x_spin = QSpinBox()
        self.x_spin.setRange(0, 10000)
        self.x_spin.setSuffix(" px")
        position_layout.addRow("X Position:", self.x_spin)
        
        # Y position
        self.y_spin = QSpinBox()
        self.y_spin.setRange(0, 10000)
        self.y_spin.setSuffix(" px")
        position_layout.addRow("Y Position:", self.y_spin)
        
        position_group.setLayout(position_layout)
        layout.addWidget(position_group)
        
        # Acoustic Properties
        acoustic_group = QGroupBox("Acoustic Properties")
        acoustic_layout = QFormLayout()
        
        # Noise level
        self.noise_spin = QDoubleSpinBox()
        self.noise_spin.setRange(0, 120)
        self.noise_spin.setSuffix(" dB(A)")
        self.noise_spin.setDecimals(1)
        acoustic_layout.addRow("Base Noise Level:", self.noise_spin)
        
        # CFM (airflow rate)
        self.cfm_spin = QDoubleSpinBox()
        self.cfm_spin.setRange(10, 100000)
        self.cfm_spin.setSuffix(" CFM")
        self.cfm_spin.setDecimals(0)
        acoustic_layout.addRow("Airflow Rate:", self.cfm_spin)
        
        # Use standard checkbox
        self.use_standard_cb = QCheckBox("Use standard values for component type")
        self.use_standard_cb.setChecked(True)
        self.use_standard_cb.toggled.connect(self.on_use_standard_toggled)
        acoustic_layout.addRow("", self.use_standard_cb)

        # Frequency preview (read-only) for imported Mechanical Units
        self.freq_preview_title = QLabel("Frequency Bands (Lp) — imported from Library when available")
        self.freq_preview_title.setStyleSheet("color: #aaa;")
        acoustic_layout.addRow(self.freq_preview_title)
        mono_css = "font-family: Courier New, monospace;"
        self.inlet_label = QLabel("Inlet: —")
        self.inlet_label.setStyleSheet(mono_css)
        self.radiated_label = QLabel("Radiated: —")
        self.radiated_label.setStyleSheet(mono_css)
        self.outlet_label = QLabel("Outlet: —")
        self.outlet_label.setStyleSheet(mono_css)
        acoustic_layout.addRow(self.inlet_label)
        acoustic_layout.addRow(self.radiated_label)
        acoustic_layout.addRow(self.outlet_label)
        self.mechanical_noise_origin_combo = QComboBox()
        self.mechanical_noise_origin_combo.setToolTip(
            "When this component is linked to a Mechanical Unit schedule, which octave-band "
            "set seeds path noise: Auto follows path type (supply/exhaust→outlet, return→inlet); "
            "or force Inlet, Outlet, or Radiated."
        )
        for _label, _val in (
            ("Auto (path-type default)", "auto"),
            ("Inlet", "inlet"),
            ("Outlet", "outlet"),
            ("Radiated", "radiated"),
        ):
            self.mechanical_noise_origin_combo.addItem(_label, _val)
        acoustic_layout.addRow("Path noise spectrum:", self.mechanical_noise_origin_combo)
        
        acoustic_group.setLayout(acoustic_layout)
        layout.addWidget(acoustic_group)

        # Placement Context for radiated noise (only shown for equipment types)
        self.placement_group = QGroupBox("Radiated Noise Placement")
        placement_layout = QFormLayout()

        self.placement_combo = QComboBox()
        self.placement_combo.addItem("Auto-detect from receiver space", "auto")
        self.placement_combo.addItem("Above suspended ceiling", "above_ceiling")
        self.placement_combo.addItem("In plenum space", "in_plenum")
        self.placement_combo.addItem("Exposed in space", "exposed_in_space")
        self.placement_combo.addItem("Rooftop (above roof deck)", "rooftop")
        self.placement_combo.currentIndexChanged.connect(self._on_placement_changed)
        placement_layout.addRow("Equipment Placement:", self.placement_combo)

        self.placement_override_cb = QCheckBox("Override auto-detection")
        self.placement_override_cb.setToolTip(
            "When checked, the selected placement context will be used for all\n"
            "radiated noise calculations instead of auto-detecting from receiver space."
        )
        self.placement_override_cb.toggled.connect(self._on_placement_override_toggled)
        placement_layout.addRow("", self.placement_override_cb)

        self.distance_to_receiver_spin = QDoubleSpinBox()
        self.distance_to_receiver_spin.setRange(1, 100)
        self.distance_to_receiver_spin.setValue(5.0)
        self.distance_to_receiver_spin.setSuffix(" ft")
        self.distance_to_receiver_spin.setToolTip("Distance from equipment/ceiling to receiver point")
        placement_layout.addRow("Distance to Receiver:", self.distance_to_receiver_spin)

        self.height_above_roof_spin = QDoubleSpinBox()
        self.height_above_roof_spin.setRange(0, 50)
        self.height_above_roof_spin.setValue(10.0)
        self.height_above_roof_spin.setSuffix(" ft")
        self.height_above_roof_spin.setToolTip("Height of rooftop unit above roof deck")
        self.height_above_roof_spin.setVisible(False)
        self.height_above_roof_label = QLabel("Height Above Roof:")
        self.height_above_roof_label.setVisible(False)
        placement_layout.addRow(self.height_above_roof_label, self.height_above_roof_spin)

        self.placement_group.setLayout(placement_layout)
        layout.addWidget(self.placement_group)
        self.placement_group.setVisible(False)  # Hidden by default, shown for equipment types

        # Silencer Properties (only shown for silencer component types)
        self.silencer_group = QGroupBox("Silencer Product Selection")
        silencer_layout = QFormLayout()

        self.silencer_product_label = QLabel("No silencer selected")
        self.silencer_product_label.setStyleSheet("color: #666;")
        silencer_layout.addRow("Selected Product:", self.silencer_product_label)

        self.select_silencer_btn = QPushButton("Select Silencer Product...")
        self.select_silencer_btn.setToolTip("Open silencer product database to select a silencer with specific insertion loss")
        self.select_silencer_btn.clicked.connect(self.open_silencer_selection)
        silencer_layout.addRow("", self.select_silencer_btn)

        self.silencer_details_label = QLabel("")
        self.silencer_details_label.setWordWrap(True)
        self.silencer_details_label.setStyleSheet("font-size: 11px; color: #444;")
        silencer_layout.addRow(self.silencer_details_label)

        self.silencer_group.setLayout(silencer_layout)
        layout.addWidget(self.silencer_group)
        self.silencer_group.setVisible(False)  # Hidden by default

        # Elbow Properties (only shown for elbow component types)
        self.elbow_group = QGroupBox("Elbow Properties")
        elbow_layout = QFormLayout()
        
        # Lining checkbox and thickness
        self.has_lining_cb = QCheckBox("Has Lining")
        self.has_lining_cb.toggled.connect(self.on_has_lining_toggled)
        elbow_layout.addRow("", self.has_lining_cb)
        
        self.lining_thickness_spin = QDoubleSpinBox()
        self.lining_thickness_spin.setRange(0, 2.0)
        self.lining_thickness_spin.setSuffix(" in")
        self.lining_thickness_spin.setDecimals(2)
        self.lining_thickness_spin.setSingleStep(0.25)
        self.lining_thickness_spin.setEnabled(False)
        elbow_layout.addRow("  Lining Thickness:", self.lining_thickness_spin)
        
        # Turning vanes checkbox and properties
        self.has_vanes_cb = QCheckBox("Has Turning Vanes")
        self.has_vanes_cb.toggled.connect(self.on_has_vanes_toggled)
        elbow_layout.addRow("", self.has_vanes_cb)
        
        self.vane_chord_spin = QDoubleSpinBox()
        self.vane_chord_spin.setRange(1, 24)
        self.vane_chord_spin.setSuffix(" in")
        self.vane_chord_spin.setDecimals(1)
        self.vane_chord_spin.setValue(6.0)
        self.vane_chord_spin.setEnabled(False)
        elbow_layout.addRow("  Vane Chord Length:", self.vane_chord_spin)
        
        self.num_vanes_spin = QSpinBox()
        self.num_vanes_spin.setRange(1, 20)
        self.num_vanes_spin.setValue(5)
        self.num_vanes_spin.setEnabled(False)
        elbow_layout.addRow("  Number of Vanes:", self.num_vanes_spin)
        
        self.elbow_group.setLayout(elbow_layout)
        layout.addWidget(self.elbow_group)

        # Junction Preferences (only shown for relevant component types)
        self.junction_group = QGroupBox("Junction Preferences")
        junction_outer = QVBoxLayout()

        # Path selection row — which arm this HVAC path follows
        path_row = QHBoxLayout()
        path_row.addWidget(QLabel("This path follows:"))
        self.branch_takeoff_choice_combo = QComboBox()
        self.branch_takeoff_choice_combo.addItems(["auto", "main_duct", "branch_duct"])
        self.branch_takeoff_choice_combo.setToolTip(
            "Select which arm of the branch takeoff this path travels through.\n"
            "'auto' lets the engine decide based on flow rates."
        )
        path_row.addWidget(self.branch_takeoff_choice_combo)
        junction_outer.addLayout(path_row)

        # --- Main Continuation Duct dimensions ---
        self.main_duct_dims_group = QGroupBox("Main Continuation Duct")
        main_dims_layout = QFormLayout()

        self.main_duct_shape_combo = QComboBox()
        self.main_duct_shape_combo.addItems(["rectangular", "circular"])
        self.main_duct_shape_combo.currentTextChanged.connect(self._update_main_duct_shape_visibility)
        main_dims_layout.addRow("Shape:", self.main_duct_shape_combo)

        self.main_duct_width_spin = QDoubleSpinBox()
        self.main_duct_width_spin.setRange(0.0, 120.0)
        self.main_duct_width_spin.setSuffix(" in")
        self.main_duct_width_spin.setDecimals(1)
        main_dims_layout.addRow("Width:", self.main_duct_width_spin)

        self.main_duct_height_spin = QDoubleSpinBox()
        self.main_duct_height_spin.setRange(0.0, 120.0)
        self.main_duct_height_spin.setSuffix(" in")
        self.main_duct_height_spin.setDecimals(1)
        main_dims_layout.addRow("Height:", self.main_duct_height_spin)

        self.main_duct_diameter_spin = QDoubleSpinBox()
        self.main_duct_diameter_spin.setRange(0.0, 120.0)
        self.main_duct_diameter_spin.setSuffix(" in")
        self.main_duct_diameter_spin.setDecimals(1)
        main_dims_layout.addRow("Diameter:", self.main_duct_diameter_spin)

        self.main_cfm_spin = QDoubleSpinBox()
        self.main_cfm_spin.setRange(0.0, 50000.0)
        self.main_cfm_spin.setSuffix(" CFM")
        self.main_cfm_spin.setDecimals(0)
        main_dims_layout.addRow("CFM:", self.main_cfm_spin)

        self.main_duct_dims_group.setLayout(main_dims_layout)
        junction_outer.addWidget(self.main_duct_dims_group)

        # --- Branch (90°) Duct dimensions ---
        self.branch_duct_dims_group = QGroupBox("Branch (90°) Duct")
        branch_dims_layout = QFormLayout()

        self.branch_duct_shape_combo = QComboBox()
        self.branch_duct_shape_combo.addItems(["rectangular", "circular"])
        self.branch_duct_shape_combo.currentTextChanged.connect(self._update_branch_duct_shape_visibility)
        branch_dims_layout.addRow("Shape:", self.branch_duct_shape_combo)

        self.branch_duct_width_spin = QDoubleSpinBox()
        self.branch_duct_width_spin.setRange(0.0, 120.0)
        self.branch_duct_width_spin.setSuffix(" in")
        self.branch_duct_width_spin.setDecimals(1)
        branch_dims_layout.addRow("Width:", self.branch_duct_width_spin)

        self.branch_duct_height_spin = QDoubleSpinBox()
        self.branch_duct_height_spin.setRange(0.0, 120.0)
        self.branch_duct_height_spin.setSuffix(" in")
        self.branch_duct_height_spin.setDecimals(1)
        branch_dims_layout.addRow("Height:", self.branch_duct_height_spin)

        self.branch_duct_diameter_spin = QDoubleSpinBox()
        self.branch_duct_diameter_spin.setRange(0.0, 120.0)
        self.branch_duct_diameter_spin.setSuffix(" in")
        self.branch_duct_diameter_spin.setDecimals(1)
        branch_dims_layout.addRow("Diameter:", self.branch_duct_diameter_spin)

        self.branch_cfm_spin = QDoubleSpinBox()
        self.branch_cfm_spin.setRange(0.0, 50000.0)
        self.branch_cfm_spin.setSuffix(" CFM")
        self.branch_cfm_spin.setDecimals(0)
        branch_dims_layout.addRow("CFM:", self.branch_cfm_spin)

        self.branch_duct_dims_group.setLayout(branch_dims_layout)
        junction_outer.addWidget(self.branch_duct_dims_group)

        self.junction_group.setLayout(junction_outer)
        layout.addWidget(self.junction_group)

        # Initial shape visibility
        self._update_main_duct_shape_visibility(self.main_duct_shape_combo.currentText())
        self._update_branch_duct_shape_visibility(self.branch_duct_shape_combo.currentText())
        
        # Component Details
        details_group = QGroupBox("Component Details")
        details_layout = QVBoxLayout()
        
        self.details_text = QTextEdit()
        self.details_text.setMaximumHeight(100)
        self.details_text.setPlaceholderText("Additional details about this component...")
        details_layout.addWidget(self.details_text)
        
        details_group.setLayout(details_layout)
        layout.addWidget(details_group)
        
        # Buttons
        button_layout = QHBoxLayout()
        
        if self.is_editing:
            self.delete_btn = QPushButton("Delete Component")
            self.delete_btn.setStyleSheet("background-color: #e74c3c; color: white;")
            self.delete_btn.clicked.connect(self.delete_component)
            button_layout.addWidget(self.delete_btn)
        
        button_layout.addStretch()
        
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        button_layout.addWidget(self.cancel_btn)
        
        save_text = "Update Component" if self.is_editing else "Add Component"
        self.save_btn = QPushButton(save_text)
        self.save_btn.clicked.connect(self.save_component)
        button_layout.addWidget(self.save_btn)
        
        layout.addLayout(button_layout)
        self.setLayout(layout)
        
        # Initialize with first component type
        self.on_component_type_changed(self.type_combo.currentText())

    # Public helper so parent dialogs can supply recent element result
    def apply_passive_context_from_element_result(self, element_result: dict) -> None:
        """Pre-load acoustic fields for passive components using the last analysis.

        element_result is expected to contain keys like 'noise_before',
        'noise_after_spectrum', 'attenuation_spectrum', 'generated_spectrum',
        and 'element_type'. We use this to compute a representative base
        noise level shown in the dialog.
        """
        try:
            self._passive_context_elem = dict(element_result or {})
            et = str(self._passive_context_elem.get('element_type', '') or '')
            # Only auto-derive for passive/inline types
            if et in {'duct', 'flex_duct', 'elbow', 'junction'}:
                # Fill preview labels from spectra where available
                def fmt(vals):
                    if not vals:
                        return '—'
                    return ", ".join(f"{float(v):.0f}" for v in vals)
                self.inlet_label.setText(f"Inlet:    —")
                self.radiated_label.setText(f"Radiated: —")
                self.outlet_label.setText(
                    f"Outlet:   {fmt(self._passive_context_elem.get('noise_after_spectrum'))}")
        except Exception:
            pass

    # --- Library import helpers ---
    def import_from_library_mechanical_units(self):
        """Open a simple chooser to select a MechanicalUnit from the project and
        populate component name/type and noise level accordingly."""
        try:
            session = get_session()
            units = (
                session.query(MechanicalUnit)
                .filter(MechanicalUnit.project_id == self.project_id)
                .order_by(MechanicalUnit.name)
                .all()
            )
            session.close()
        except Exception as e:
            QMessageBox.warning(self, "Library", f"Failed to load Mechanical Units:\n{e}")
            return

        if not units:
            QMessageBox.information(self, "Library", "No Mechanical Units found. Use Component Library to import.")
            return

        # Build a lightweight chooser dialog
        from PySide6.QtWidgets import QListWidget, QListWidgetItem
        chooser = QDialog(self)
        chooser.setWindowTitle("Select Mechanical Unit")
        v = QVBoxLayout(chooser)
        listw = QListWidget()
        for u in units:
            label_type = u.unit_type or "unit"
            item = QListWidgetItem(f"{u.name} ({label_type})")
            item.setData(Qt.UserRole, u)
            listw.addItem(item)
        v.addWidget(listw)
        btns = QHBoxLayout()
        select_btn = QPushButton("Select")
        cancel_btn = QPushButton("Cancel")
        btns.addStretch(); btns.addWidget(cancel_btn); btns.addWidget(select_btn)
        v.addLayout(btns)

        def accept_selection():
            item = listw.currentItem()
            if not item:
                QMessageBox.information(chooser, "Select", "Pick a unit from the list.")
                return
            unit = item.data(Qt.UserRole)
            self._apply_mechanical_unit(unit)
            chooser.accept()

        listw.itemDoubleClicked.connect(lambda _i: accept_selection())
        select_btn.clicked.connect(accept_selection)
        cancel_btn.clicked.connect(chooser.reject)

        # Save-on-close behavior: apply currently highlighted item even if user closes the chooser
        # without clicking Select. This ensures the latest visible choice is used.
        def on_close_result(result: int):
            try:
                item = listw.currentItem()
                if item is None:
                    return
                unit = item.data(Qt.UserRole)
                if unit is None:
                    return
                # Apply selection (this also persists immediately when editing)
                self._apply_mechanical_unit(unit)
            except Exception:
                # Non-fatal; user can still explicitly select or update
                pass
        chooser.finished.connect(on_close_result)
        print("DEBUG[HVACComponentDialog]: Opening Mechanical Unit chooser (project_id=",
              self.project_id, ") with count=", len(units))
        chooser.exec()

    def _apply_mechanical_unit(self, unit: MechanicalUnit) -> None:
        try:
            print(f"DEBUG[HVACComponentDialog]: Applying Mechanical Unit id={getattr(unit,'id',None)} name='{getattr(unit,'name',None)}' unit_type='{getattr(unit,'unit_type',None)}'")
        except Exception:
            pass
        # Set name
        self.name_edit.setText(unit.name or "")
        # Map unit_type to internal component types
        mapped_type = self._map_unit_type_to_component_type(unit.unit_type)
        idx = self.type_combo.findText(mapped_type)
        if idx >= 0:
            self.type_combo.setCurrentIndex(idx)
        else:
            # Fallback: append once
            if mapped_type:
                self.type_combo.addItem(mapped_type)
                self.type_combo.setCurrentText(mapped_type)
        # Populate acoustic properties from the unit's octave-band data when available
        try:
            import json
            def parse_row(js):
                if not js:
                    return None
                try:
                    data = json.loads(js)
                except Exception:
                    return None
                order = ["63","125","250","500","1000","2000","4000","8000"]
                vals = []
                for k in order:
                    v = data.get(k)
                    vals.append(float(v) if v is not None and str(v).strip() != '' else None)
                return vals
            inlet = parse_row(getattr(unit, 'inlet_levels_json', None))
            radiated = parse_row(getattr(unit, 'radiated_levels_json', None))
            outlet = parse_row(getattr(unit, 'outlet_levels_json', None))

            def fmt(vals):
                if not vals:
                    return "—"
                return ", ".join("" if v is None else f"{float(v):.0f}" for v in vals)

            self.inlet_label.setText(f"Inlet:    {fmt(inlet)}")
            self.radiated_label.setText(f"Radiated: {fmt(radiated)}")
            self.outlet_label.setText(f"Outlet:   {fmt(outlet)}")
            print("DEBUG[HVACComponentDialog]: Parsed bands inlet=", inlet, "radiated=", radiated, "outlet=", outlet)
            # Remember selection for persistence on save
            try:
                self._selected_mech_unit_id = int(getattr(unit, 'id', 0) or 0) or None
            except Exception:
                self._selected_mech_unit_id = None

            # Set CFM from mechanical unit if available
            if hasattr(unit, 'airflow_cfm') and unit.airflow_cfm:
                self.cfm_spin.setValue(unit.airflow_cfm)
                self.use_standard_cb.setChecked(False)
                self.cfm_spin.setEnabled(True)
            
            # If no band data is available, fall back to standard noise behavior
            if not (inlet or radiated or outlet):
                # Fallback to standard noise when no bands
                self.use_standard_cb.setChecked(True)
                self.on_use_standard_toggled(True)
        except Exception:
            # On any parsing failure, keep previous behavior
            self.use_standard_cb.setChecked(True)
            self.on_use_standard_toggled(True)

    @staticmethod
    def _map_unit_type_to_component_type(unit_type_text: Optional[str]) -> str:
        if not unit_type_text:
            return 'ahu'
        t = unit_type_text.strip().lower()
        # Common schedule abbreviations
        mapping = {
            'ahu': 'ahu',
            'rtu': 'ahu',  # roof-top unit behaves like AHU for noise seed
            'doas': 'ahu',
            'vav': 'vav',
            'ef': 'fan',
            'rf': 'fan',
            'tf': 'fan',
            'fan': 'fan',
            'diffuser': 'diffuser',
            'grille': 'grille',
            'return fan': 'fan',
            'exhaust fan': 'fan',
            'supply fan': 'fan',
            'chiller': 'fan',  # placeholder
        }
        # Try direct and startswith matching (e.g., 'ahu-4-1')
        if t in mapping:
            return mapping[t]
        for key in mapping:
            if t.startswith(key):
                return mapping[key]
        # default
        return 'ahu'
        
    def on_has_lining_toggled(self, checked):
        """Handle lining checkbox toggle"""
        self.lining_thickness_spin.setEnabled(checked)
        if not checked:
            self.lining_thickness_spin.setValue(0)
    
    def on_has_vanes_toggled(self, checked):
        """Handle turning vanes checkbox toggle"""
        self.vane_chord_spin.setEnabled(checked)
        self.num_vanes_spin.setEnabled(checked)
        if not checked:
            self.vane_chord_spin.setValue(6.0)
            self.num_vanes_spin.setValue(5)
    
    def on_component_type_changed(self, component_type):
        """Handle component type change"""
        if component_type in STANDARD_COMPONENTS:
            standard_noise = STANDARD_COMPONENTS[component_type].get('noise_level', 50.0)
            standard_cfm = STANDARD_COMPONENTS[component_type].get('cfm', get_default_cfm_for_component(component_type))
            self.noise_spin.setValue(standard_noise)
            self.cfm_spin.setValue(standard_cfm)
            
            # Update name suggestion
            if not self.name_edit.text():
                if component_type == 'custom':
                    custom_label = self.custom_label_edit.text().strip()
                    base = custom_label or "CUSTOM"
                    self.name_edit.setText(f"{base}-1")
                else:
                    self.name_edit.setText(f"{component_type.upper()}-1")
        
        # Get component type string
        ctype = (component_type or '').lower()

        # Show the elbow properties only for elbow components
        show_elbow = 'elbow' in ctype
        self.elbow_group.setVisible(show_elbow)

        # Show the junction preferences only for branch/junction-like components
        show_junction = ('branch' in ctype) or ('junction' in ctype) or ('tee' in ctype)
        self.junction_group.setVisible(show_junction)

        # Show the detailed dimension sub-sections only for 90° branch takeoff
        show_takeoff_dims = (ctype == 'branch_takeoff_90')
        self.main_duct_dims_group.setVisible(show_takeoff_dims)
        self.branch_duct_dims_group.setVisible(show_takeoff_dims)

        # Show silencer properties only for silencer components
        show_silencer = ('silencer' in ctype)
        self.silencer_group.setVisible(show_silencer)

        # Show custom type label only when type is custom
        show_custom = (ctype == 'custom')
        self.custom_label_row_widget.setVisible(show_custom)

        # Show placement context for equipment types that produce radiated noise
        # (VAVs, AHUs, FCUs, RTUs, etc. - not passive components like ducts, elbows)
        equipment_types = {'vav', 'ahu', 'fcu', 'rtu', 'fan', 'air_handler',
                          'rooftop_unit', 'unit_ventilator', 'custom'}
        show_placement = any(et in ctype for et in equipment_types) or ctype in equipment_types
        self.placement_group.setVisible(show_placement)
    
    def _update_main_duct_shape_visibility(self, shape: str):
        """Show width/height for rectangular, diameter for circular (main duct)."""
        is_rect = (shape == 'rectangular')
        self.main_duct_width_spin.setVisible(is_rect)
        self.main_duct_height_spin.setVisible(is_rect)
        self.main_duct_diameter_spin.setVisible(not is_rect)

    def _update_branch_duct_shape_visibility(self, shape: str):
        """Show width/height for rectangular, diameter for circular (branch duct)."""
        is_rect = (shape == 'rectangular')
        self.branch_duct_width_spin.setVisible(is_rect)
        self.branch_duct_height_spin.setVisible(is_rect)
        self.branch_duct_diameter_spin.setVisible(not is_rect)

    def on_use_standard_toggled(self, checked):
        """Handle use standard checkbox toggle"""
        if checked:
            component_type = self.type_combo.currentText()
            if component_type in STANDARD_COMPONENTS:
                standard_noise = STANDARD_COMPONENTS[component_type].get('noise_level', 50.0)
                standard_cfm = STANDARD_COMPONENTS[component_type].get('cfm', get_default_cfm_for_component(component_type))
                self.noise_spin.setValue(standard_noise)
                self.cfm_spin.setValue(standard_cfm)
            self.noise_spin.setEnabled(False)
            self.cfm_spin.setEnabled(False)
        else:
            self.noise_spin.setEnabled(True)
            self.cfm_spin.setEnabled(True)

    def _on_placement_changed(self, index):
        """Handle placement context combo change"""
        placement = self.placement_combo.currentData()
        # Show height above roof only for rooftop placement
        is_rooftop = (placement == 'rooftop')
        self.height_above_roof_spin.setVisible(is_rooftop)
        self.height_above_roof_label.setVisible(is_rooftop)

    def _on_placement_override_toggled(self, checked):
        """Handle placement override checkbox toggle"""
        # Enable/disable the placement combo based on override state
        # When auto is selected without override, the placement combo shows 'auto'
        # but actual placement is determined at calculation time
        self.placement_combo.setEnabled(checked or self.placement_combo.currentData() == 'auto')

    def _find_path_id_for_component(self, component_id: int) -> Optional[int]:
        """Return the HVACPath id that contains this component, or None."""
        try:
            session = get_session()
            # First check segment endpoints
            seg = session.query(HVACSegment).filter(
                (HVACSegment.from_component_id == component_id) |
                (HVACSegment.to_component_id == component_id)
            ).first()
            if seg:
                session.close()
                return seg.path_id

            # Silencers live in element_sequence JSON — scan all project paths
            paths = session.query(HVACPath).filter(
                HVACPath.project_id == self.project_id
            ).all()
            for path in paths:
                seq = path.get_element_sequence() or []
                for item in seq:
                    if item.get('id') == component_id:
                        session.close()
                        return path.id
            session.close()
        except Exception:
            pass
        return None

    def _build_nc_compliance_data_for_path(self, path_id: int) -> Optional[dict]:
        """Run path noise calculation and return nc_compliance_data dict, or None."""
        try:
            from calculations.hvac_path_calculator import HVACPathCalculator
            from calculations.nc_rating_analyzer import NCRatingAnalyzer
            from sqlalchemy.orm import selectinload

            session = get_session()
            path = (
                session.query(HVACPath)
                .options(selectinload(HVACPath.target_space))
                .filter(HVACPath.id == path_id)
                .first()
            )
            target_nc = None
            if path and path.target_space:
                target_nc = getattr(path.target_space, 'target_nc', None)
            session.close()

            if not target_nc or target_nc not in NCRatingAnalyzer.NC_CURVES:
                return None

            calculator = HVACPathCalculator(self.project_id)
            result = calculator.calculate_path_noise(path_id)
            if not result or not getattr(result, 'calculation_valid', False):
                return None

            path_elements = result.segment_results or []
            terminal_spectrum = None
            for elem in reversed(path_elements):
                if elem.get('element_type') == 'terminal':
                    terminal_spectrum = elem.get('noise_after_spectrum')
                    break
            if terminal_spectrum is None and path_elements:
                terminal_spectrum = path_elements[-1].get('noise_after_spectrum')
            if not terminal_spectrum or len(terminal_spectrum) < 8:
                return None

            nc_limits = NCRatingAnalyzer.NC_CURVES[target_nc]
            required_il = [max(0.0, recv - limit)
                           for recv, limit in zip(terminal_spectrum, nc_limits)]
            return {
                'target_nc': target_nc,
                'receiver_spectrum': list(terminal_spectrum),
                'nc_limits': list(nc_limits),
                'required_il': required_il,
            }
        except Exception:
            return None

    def open_silencer_selection(self):
        """Open the silencer product selection dialog"""
        try:
            from ui.dialogs.silencer_filter_dialog import SilencerFilterDialog

            # Build requirements from current context (CFM if available)
            requirements = {}
            cfm_value = self.cfm_spin.value()
            if cfm_value > 0:
                requirements['flow_rate'] = cfm_value

            # Try to find NC compliance data from the component's path
            nc_data = None
            if self.component and getattr(self.component, 'id', None):
                path_id = self._find_path_id_for_component(self.component.id)
                if path_id:
                    nc_data = self._build_nc_compliance_data_for_path(path_id)

            dialog = SilencerFilterDialog(
                noise_requirements=requirements,
                space_constraints={},
                nc_compliance_data=nc_data,
                parent=self,
            )

            if dialog.exec():
                product = dialog.get_selected_product()
                if product:
                    self._apply_silencer_product(product)

        except Exception as e:
            QMessageBox.warning(self, "Silencer Selection",
                                f"Failed to open silencer selection dialog:\n{e}")

    def _apply_silencer_product(self, product: SilencerProduct):
        """Apply selected silencer product to the component"""
        # Store the product ID for saving
        self._selected_silencer_product_id = product.id

        # Update UI labels
        self.silencer_product_label.setText(f"{product.manufacturer} {product.model_number}")
        self.silencer_product_label.setStyleSheet("color: #2c3e50; font-weight: bold;")

        # Build details text with insertion loss
        details = f"Type: {product.silencer_type.title()}\n"
        details += f"Size: {product.length}\" L × {product.width}\" W × {product.height}\" H\n"
        details += f"Flow: {product.flow_rate_min}-{product.flow_rate_max} CFM\n"
        details += f"Insertion Loss (dB): "
        il_values = [
            f"63Hz:{product.insertion_loss_63}",
            f"125Hz:{product.insertion_loss_125}",
            f"250Hz:{product.insertion_loss_250}",
            f"500Hz:{product.insertion_loss_500}",
            f"1kHz:{product.insertion_loss_1000}",
            f"2kHz:{product.insertion_loss_2000}",
            f"4kHz:{product.insertion_loss_4000}",
            f"8kHz:{product.insertion_loss_8000}"
        ]
        details += "\n  " + ", ".join(il_values[:4])
        details += "\n  " + ", ".join(il_values[4:])

        self.silencer_details_label.setText(details)

        print(f"DEBUG[HVACComponentDialog]: Selected silencer product id={product.id} "
              f"({product.manufacturer} {product.model_number})")

    def load_component_data(self):
        """Load existing component data for editing"""
        if not self.component:
            return
        
        # Refresh component from database to ensure we have latest data
        try:
            session = get_session()
            fresh_component = session.query(HVACComponent).filter(HVACComponent.id == self.component.id).first()
            if fresh_component:
                print(f"DEBUG_COMPONENT_REFRESH: Refreshed component from database")
                print(f"DEBUG_COMPONENT_REFRESH:   Fresh CFM value: {fresh_component.cfm}")
                self.component = fresh_component
            session.close()
        except Exception as e:
            print(f"DEBUG_COMPONENT_REFRESH: Failed to refresh component: {e}")
            
        self.name_edit.setText(self.component.name)
        
        # Set component type
        index = self.type_combo.findText(self.component.component_type)
        if index >= 0:
            self.type_combo.setCurrentIndex(index)
        else:
            # Type might be custom or from older schema; try adding if not in list
            if self.component.component_type and self.type_combo.findText(self.component.component_type) < 0:
                self.type_combo.addItem(self.component.component_type)
                self.type_combo.setCurrentText(self.component.component_type)
        
        # Load custom type label when type is custom
        custom_label = getattr(self.component, 'custom_type_label', None)
        if custom_label:
            self.custom_label_edit.setText(custom_label)
        # Ensure custom label row visibility matches type
        self.on_component_type_changed(self.type_combo.currentText())
        
        # Set position
        self.x_spin.setValue(int(self.component.x_position))
        self.y_spin.setValue(int(self.component.y_position))
        
        # Set noise level
        if self.component.noise_level is not None:
            self.noise_spin.setValue(self.component.noise_level)
            self.use_standard_cb.setChecked(False)
            self.noise_spin.setEnabled(True)
            
        # Set CFM value
        print(f"DEBUG_COMPONENT_LOAD: Loading component {self.component.id} ({self.component.name})")
        print(f"DEBUG_COMPONENT_LOAD:   Has CFM attr: {hasattr(self.component, 'cfm')}")
        print(f"DEBUG_COMPONENT_LOAD:   CFM value: {getattr(self.component, 'cfm', 'None')}")
        print(f"DEBUG_COMPONENT_LOAD:   CFM type: {type(getattr(self.component, 'cfm', None))}")
        
        if hasattr(self.component, 'cfm') and self.component.cfm is not None:
            print(f"DEBUG_COMPONENT_LOAD:   Setting CFM spin to: {self.component.cfm}")
            self.cfm_spin.setValue(self.component.cfm)
            self.use_standard_cb.setChecked(False)
            self.cfm_spin.setEnabled(True)
        else:
            # Use default CFM for component type
            default_cfm = get_default_cfm_for_component(self.component.component_type)
            print(f"DEBUG_COMPONENT_LOAD:   Using default CFM: {default_cfm}")
            self.cfm_spin.setValue(default_cfm)
        # Try to restore frequency preview from a Mechanical Unit association on any path
        try:
            session = get_session()
            db_comp = session.query(HVACComponent).filter(HVACComponent.id == self.component.id).first()
            if db_comp:
                paths = (
                    session.query(HVACPath)
                    .join(HVACSegment, HVACSegment.hvac_path_id == HVACPath.id)
                    .filter((HVACSegment.from_component_id == db_comp.id) | (HVACSegment.to_component_id == db_comp.id))
                    .all()
                )
                for p in paths:
                    if not p.segments:
                        continue
                    first_seg = sorted(p.segments, key=lambda s: getattr(s, 'segment_order', 0))[0]
                    if getattr(first_seg, 'from_component_id', None) != db_comp.id:
                        continue  # only treat this component as a source
                    mu_id = getattr(p, 'primary_source_unit_id', None)
                    if mu_id:
                        try:
                            unit = session.query(MechanicalUnit).filter(MechanicalUnit.id == mu_id).first()
                        except Exception:
                            unit = None
                        if unit is not None:
                            print(f"DEBUG[HVACComponentDialog]: Restoring preview from Mechanical Unit id={mu_id} via path id={p.id}")
                            # Reuse the same rendering helpers
                            import json
                            def parse_row(js):
                                if not js:
                                    return None
                                try:
                                    data = json.loads(js)
                                except Exception:
                                    return None
                                order = ["63","125","250","500","1000","2000","4000","8000"]
                                return [float(data.get(k)) if data.get(k) not in (None, "") else None for k in order]
                            inlet = parse_row(getattr(unit, 'inlet_levels_json', None))
                            radiated = parse_row(getattr(unit, 'radiated_levels_json', None))
                            outlet = parse_row(getattr(unit, 'outlet_levels_json', None))
                            def fmt(vals):
                                if not vals:
                                    return "—"
                                return ", ".join("" if v is None else f"{float(v):.0f}" for v in vals)
                            self.inlet_label.setText(f"Inlet:    {fmt(inlet)}")
                            self.radiated_label.setText(f"Radiated: {fmt(radiated)}")
                            self.outlet_label.setText(f"Outlet:   {fmt(outlet)}")
                            self._selected_mech_unit_id = int(mu_id)
                            break
            session.close()
        except Exception as e:
            try:
                session.close()
            except Exception:
                pass
            print("DEBUG[HVACComponentDialog]: Failed to restore Mechanical Unit preview:", e)

        # Restore BRANCH_TAKEOFF_90 choice and explicit duct dimensions if present
        try:
            value = getattr(self.component, 'branch_takeoff_choice', None)
            if value:
                idx = self.branch_takeoff_choice_combo.findText(str(value))
                if idx >= 0:
                    self.branch_takeoff_choice_combo.setCurrentIndex(idx)
        except Exception:
            pass
        try:
            main_shape = getattr(self.component, 'main_duct_shape', None) or 'rectangular'
            idx = self.main_duct_shape_combo.findText(main_shape)
            if idx >= 0:
                self.main_duct_shape_combo.setCurrentIndex(idx)
            self.main_duct_width_spin.setValue(getattr(self.component, 'main_duct_width', None) or 0.0)
            self.main_duct_height_spin.setValue(getattr(self.component, 'main_duct_height', None) or 0.0)
            self.main_duct_diameter_spin.setValue(getattr(self.component, 'main_duct_diameter', None) or 0.0)
            self.main_cfm_spin.setValue(getattr(self.component, 'main_cfm', None) or 0.0)
            branch_shape = getattr(self.component, 'branch_duct_shape', None) or 'rectangular'
            idx = self.branch_duct_shape_combo.findText(branch_shape)
            if idx >= 0:
                self.branch_duct_shape_combo.setCurrentIndex(idx)
            self.branch_duct_width_spin.setValue(getattr(self.component, 'branch_duct_width', None) or 0.0)
            self.branch_duct_height_spin.setValue(getattr(self.component, 'branch_duct_height', None) or 0.0)
            self.branch_duct_diameter_spin.setValue(getattr(self.component, 'branch_duct_diameter', None) or 0.0)
            self.branch_cfm_spin.setValue(getattr(self.component, 'branch_cfm', None) or 0.0)
        except Exception:
            pass

        try:
            mo = getattr(self.component, 'mechanical_noise_origin', None) or 'auto'
            idx_mo = self.mechanical_noise_origin_combo.findData(mo)
            if idx_mo >= 0:
                self.mechanical_noise_origin_combo.setCurrentIndex(idx_mo)
        except Exception:
            pass
        
        # Load elbow properties if present
        try:
            # Lining
            lining_thickness = getattr(self.component, 'lining_thickness', None)
            if lining_thickness and lining_thickness > 0:
                self.has_lining_cb.setChecked(True)
                self.lining_thickness_spin.setValue(lining_thickness)
            else:
                self.has_lining_cb.setChecked(False)
            
            # Turning vanes
            has_vanes = getattr(self.component, 'has_turning_vanes', False)
            if has_vanes:
                self.has_vanes_cb.setChecked(True)
                vane_chord = getattr(self.component, 'vane_chord_length', 6.0)
                num_vanes = getattr(self.component, 'num_vanes', 5)
                if vane_chord:
                    self.vane_chord_spin.setValue(vane_chord)
                if num_vanes:
                    self.num_vanes_spin.setValue(num_vanes)
            else:
                self.has_vanes_cb.setChecked(False)
        except Exception as e:
            print(f"DEBUG: Failed to load elbow properties: {e}")

        # Load silencer product if this is a silencer component
        try:
            if self.component.selected_product_id:
                session = get_session()
                product = session.query(SilencerProduct).filter(
                    SilencerProduct.id == self.component.selected_product_id
                ).first()
                if product:
                    self._apply_silencer_product(product)
                session.close()
        except Exception as e:
            print(f"DEBUG: Failed to load silencer product: {e}")

        # Load placement context for radiated noise
        try:
            placement = getattr(self.component, 'placement_context', None) or 'auto'
            placement_override = getattr(self.component, 'placement_override', False)
            distance_to_receiver = getattr(self.component, 'distance_to_receiver_ft', None) or 5.0
            height_above_roof = getattr(self.component, 'height_above_roof_ft', None) or 10.0

            # Set placement combo
            if placement and placement != 'auto':
                idx = self.placement_combo.findData(placement)
                if idx >= 0:
                    self.placement_combo.setCurrentIndex(idx)
            else:
                self.placement_combo.setCurrentIndex(0)  # 'auto'

            self.placement_override_cb.setChecked(placement_override)
            self.distance_to_receiver_spin.setValue(distance_to_receiver)
            self.height_above_roof_spin.setValue(height_above_roof)

            # Update visibility of rooftop height field
            self._on_placement_changed(self.placement_combo.currentIndex())
        except Exception as e:
            print(f"DEBUG: Failed to load placement context: {e}")

    def save_component(self):
        """Save the HVAC component using standardized session management"""
        # Validate inputs first
        if not self.validate_component_inputs():
            return
        
        print(f"DEBUG_COMPONENT_SAVE_START: Starting save process")
        print(f"DEBUG_COMPONENT_SAVE_START:   is_editing: {self.is_editing}")
        print(f"DEBUG_COMPONENT_SAVE_START:   component_id: {getattr(self.component, 'id', 'None') if self.component else 'None'}")
        print(f"DEBUG_COMPONENT_SAVE_START:   UI CFM value: {self.cfm_spin.value()}")
        
        try:
            with get_hvac_session() as session:
                if self.is_editing:
                    # Always re-query to get session-attached instance
                    component = session.query(HVACComponent).filter(HVACComponent.id == self.component.id).first()
                    if not component:
                        raise ValueError("Component not found in database")
                    
                    print(f"DEBUG_COMPONENT_SAVE_START: Found component in DB:")
                    print(f"DEBUG_COMPONENT_SAVE_START:   DB CFM before save: {getattr(component, 'cfm', 'None')}")
                    
                    print("DEBUG[HVACComponentDialog]: Updating existing component", {
                        "id": component.id, "prev_name": component.name, 
                        "prev_type": component.component_type, "prev_noise": component.noise_level,
                        "prev_cfm": getattr(component, 'cfm', None)
                    })
                    
                    # Apply changes to session-attached instance
                    self.apply_changes_to_component(component, session)
                    
                    print(f"DEBUG_COMPONENT_SAVE_START: After apply_changes_to_component:")
                    print(f"DEBUG_COMPONENT_SAVE_START:   DB CFM after apply: {getattr(component, 'cfm', 'None')}")
                    
                    # Update our dialog reference to the session-attached instance
                    self.component = component
                    
                    print("DEBUG[HVACComponentDialog]: Saved component", {
                        "id": component.id, "name": component.name, 
                        "type": component.component_type, "noise": component.noise_level,
                        "cfm": getattr(component, 'cfm', None)
                    })
                else:
                    # Create new component
                    component = self.create_new_component()
                    session.add(component)
                    session.flush()  # Get ID before commit
                    self.component = component
                    
                    print("DEBUG[HVACComponentDialog]: Created new component", {
                        "id": component.id, "name": component.name, "type": component.component_type,
                        "cfm": getattr(component, 'cfm', None)
                    })
                
                # Commit handled by context manager
                print(f"DEBUG_COMPONENT_SAVE_START: About to commit changes")
            
            # Verify the save worked by re-querying
            with get_hvac_session() as verify_session:
                if self.is_editing:
                    verify_component = verify_session.query(HVACComponent).filter(HVACComponent.id == self.component.id).first()
                    if verify_component:
                        print(f"DEBUG_COMPONENT_SAVE_VERIFY: Post-save verification:")
                        print(f"DEBUG_COMPONENT_SAVE_VERIFY:   DB CFM after commit: {getattr(verify_component, 'cfm', 'None')}")
                        print(f"DEBUG_COMPONENT_SAVE_VERIFY:   Expected CFM: {self.cfm_spin.value()}")
                        if getattr(verify_component, 'cfm', None) == self.cfm_spin.value():
                            print(f"DEBUG_COMPONENT_SAVE_VERIFY:   SUCCESS: CFM saved correctly")
                        else:
                            print(f"DEBUG_COMPONENT_SAVE_VERIFY:   ERROR: CFM not saved correctly")
            
            self.component_saved.emit(self.component)
            self.accept()
            
        except Exception as e:
            print(f"DEBUG_COMPONENT_SAVE_ERROR: Save failed with error: {e}")
            QMessageBox.critical(self, "Save Error", f"Failed to save component:\n{str(e)}")
    
    def validate_component_inputs(self):
        """Validate component input fields"""
        name = self.name_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "Validation Error", "Please enter a component name.")
            return False
        return True
    
    def apply_changes_to_component(self, component, session):
        """Apply UI changes to the session-attached component instance"""
        name = self.name_edit.text().strip()
        component.name = name
        component.component_type = self.type_combo.currentText()
        if component.component_type == 'custom':
            component.custom_type_label = self.custom_label_edit.text().strip() or None
        else:
            component.custom_type_label = None
        component.x_position = self.x_spin.value()
        component.y_position = self.y_spin.value()
        component.noise_level = self.noise_spin.value()
        # Persist BRANCH_TAKEOFF_90 preference and explicit duct dimensions
        try:
            component.branch_takeoff_choice = self.branch_takeoff_choice_combo.currentText()
        except Exception:
            pass
        try:
            component.main_duct_shape = self.main_duct_shape_combo.currentText()
            component.main_duct_width = self.main_duct_width_spin.value() or None
            component.main_duct_height = self.main_duct_height_spin.value() or None
            component.main_duct_diameter = self.main_duct_diameter_spin.value() or None
            component.main_cfm = self.main_cfm_spin.value() or None
            component.branch_duct_shape = self.branch_duct_shape_combo.currentText()
            component.branch_duct_width = self.branch_duct_width_spin.value() or None
            component.branch_duct_height = self.branch_duct_height_spin.value() or None
            component.branch_duct_diameter = self.branch_duct_diameter_spin.value() or None
            component.branch_cfm = self.branch_cfm_spin.value() or None
        except Exception:
            pass
        try:
            component.mechanical_noise_origin = (
                self.mechanical_noise_origin_combo.currentData() or 'auto'
            )
        except Exception:
            component.mechanical_noise_origin = 'auto'
        
        # Debug CFM save process
        cfm_value = self.cfm_spin.value()
        print(f"DEBUG_COMPONENT_SAVE: Saving component {component.id} ({component.name})")
        print(f"DEBUG_COMPONENT_SAVE:   UI CFM value: {cfm_value}")
        print(f"DEBUG_COMPONENT_SAVE:   Setting component.cfm to: {cfm_value}")
        component.cfm = cfm_value
        
        # Save elbow properties
        try:
            # Lining
            if self.has_lining_cb.isChecked():
                component.lining_thickness = self.lining_thickness_spin.value()
            else:
                component.lining_thickness = None
            
            # Turning vanes
            component.has_turning_vanes = self.has_vanes_cb.isChecked()
            if self.has_vanes_cb.isChecked():
                component.vane_chord_length = self.vane_chord_spin.value()
                component.num_vanes = self.num_vanes_spin.value()
            else:
                component.vane_chord_length = None
                component.num_vanes = None
            
            print(f"DEBUG_COMPONENT_SAVE:   Elbow properties: lining={component.lining_thickness}, "
                  f"has_vanes={component.has_turning_vanes}, chord={component.vane_chord_length}, "
                  f"num_vanes={component.num_vanes}")
        except Exception as e:
            print(f"DEBUG_COMPONENT_SAVE:   Error saving elbow properties: {e}")

        # Save silencer product selection
        try:
            if hasattr(self, '_selected_silencer_product_id') and self._selected_silencer_product_id:
                component.selected_product_id = self._selected_silencer_product_id
                print(f"DEBUG_COMPONENT_SAVE:   Silencer product: id={component.selected_product_id}")
        except Exception as e:
            print(f"DEBUG_COMPONENT_SAVE:   Error saving silencer product: {e}")

        # Save placement context for radiated noise
        try:
            placement = self.placement_combo.currentData()
            if placement == 'auto':
                component.placement_context = None
            else:
                component.placement_context = placement
            component.placement_override = self.placement_override_cb.isChecked()
            component.distance_to_receiver_ft = self.distance_to_receiver_spin.value()
            component.height_above_roof_ft = self.height_above_roof_spin.value()
            print(f"DEBUG_COMPONENT_SAVE:   Placement context: {component.placement_context}, "
                  f"override={component.placement_override}, dist={component.distance_to_receiver_ft}")
        except Exception as e:
            print(f"DEBUG_COMPONENT_SAVE:   Error saving placement context: {e}")

        # Handle mechanical unit association propagation
        self.update_mechanical_unit_associations(component, session)
    
    def create_new_component(self):
        """Create a new component instance from UI values"""
        name = self.name_edit.text().strip()
        cfm_value = self.cfm_spin.value()
        print(f"DEBUG_COMPONENT_CREATE: Creating new component")
        print(f"DEBUG_COMPONENT_CREATE:   UI CFM value: {cfm_value}")
        
        # Prepare elbow properties
        lining_thickness = self.lining_thickness_spin.value() if self.has_lining_cb.isChecked() else None
        has_vanes = self.has_vanes_cb.isChecked()
        vane_chord = self.vane_chord_spin.value() if has_vanes else None
        num_vanes = self.num_vanes_spin.value() if has_vanes else None
        
        comp_type = self.type_combo.currentText()
        custom_label = self.custom_label_edit.text().strip() if comp_type == 'custom' else None

        # Get silencer product ID if selected
        silencer_product_id = getattr(self, '_selected_silencer_product_id', None)

        # x_position/y_position are already in base-zoom pixels (= PDF points)
        x_pos = self.x_spin.value()
        y_pos = self.y_spin.value()

        # Prepare placement context for radiated noise
        placement = self.placement_combo.currentData()
        placement_context = None if placement == 'auto' else placement
        placement_override = self.placement_override_cb.isChecked()
        distance_to_receiver = self.distance_to_receiver_spin.value()
        height_above_roof = self.height_above_roof_spin.value()

        return HVACComponent(
            project_id=self.project_id,
            drawing_id=self.drawing_id,
            page_number=self.page_number,
            name=name,
            component_type=comp_type,
            custom_type_label=custom_label or None,
            x_position=x_pos,
            y_position=y_pos,
            pdf_x=x_pos,
            pdf_y=y_pos,
            noise_level=self.noise_spin.value(),
            cfm=cfm_value,
            branch_takeoff_choice=self.branch_takeoff_choice_combo.currentText(),
            main_duct_shape=self.main_duct_shape_combo.currentText(),
            main_duct_width=self.main_duct_width_spin.value() or None,
            main_duct_height=self.main_duct_height_spin.value() or None,
            main_duct_diameter=self.main_duct_diameter_spin.value() or None,
            main_cfm=self.main_cfm_spin.value() or None,
            branch_duct_shape=self.branch_duct_shape_combo.currentText(),
            branch_duct_width=self.branch_duct_width_spin.value() or None,
            branch_duct_height=self.branch_duct_height_spin.value() or None,
            branch_duct_diameter=self.branch_duct_diameter_spin.value() or None,
            branch_cfm=self.branch_cfm_spin.value() or None,
            mechanical_noise_origin=self.mechanical_noise_origin_combo.currentData() or 'auto',
            has_turning_vanes=has_vanes,
            vane_chord_length=vane_chord,
            num_vanes=num_vanes,
            lining_thickness=lining_thickness,
            selected_product_id=silencer_product_id,
            placement_context=placement_context,
            placement_override=placement_override,
            distance_to_receiver_ft=distance_to_receiver,
            height_above_roof_ft=height_above_roof
        )
    
    def update_mechanical_unit_associations(self, component, session):
        """Update mechanical unit associations for paths containing this component"""
        # If user imported a Mechanical Unit in this edit, propagate association to any paths
        try:
            if self._selected_mech_unit_id:
                print(f"DEBUG[HVACComponentDialog]: Propagating Mechanical Unit id {self._selected_mech_unit_id} to paths for component id {component.id}")
                paths = (
                    session.query(HVACPath)
                    .join(HVACSegment, HVACSegment.hvac_path_id == HVACPath.id)
                    .filter((HVACSegment.from_component_id == component.id) | (HVACSegment.to_component_id == component.id))
                    .all()
                )
                for p in paths:
                    if not p.segments:
                        continue
                    first_seg = sorted(p.segments, key=lambda s: getattr(s, 'segment_order', 0))[0]
                    if getattr(first_seg, 'from_component_id', None) == component.id:
                        p.primary_source_unit_id = self._selected_mech_unit_id
                        print(f"DEBUG[HVACComponentDialog]: Updated path id={p.id} primary_source_unit_id -> MechanicalUnit id {self._selected_mech_unit_id}")
        except Exception as e:
            print("DEBUG[HVACComponentDialog]: Failed to update paths with Mechanical Unit:", e)
    
    def delete_component(self):
        """Delete the HVAC component"""
        if not self.is_editing or not self.component:
            return
            
        reply = QMessageBox.question(
            self, "Delete Component",
            f"Are you sure you want to delete '{self.component.name}'?\n\n"
            "This will also remove any segments connected to this component.",
            QMessageBox.Yes | QMessageBox.No
        )
        
        if reply == QMessageBox.Yes:
            try:
                session = get_session()
                session.delete(self.component)
                session.commit()
                session.close()
                
                self.accept()
                
            except Exception as e:
                session.rollback()
                session.close()
                QMessageBox.critical(self, "Error", f"Failed to delete component:\n{str(e)}")


# Convenience function to show dialog
def show_hvac_component_dialog(parent=None, project_id=None, drawing_id=None, component=None):
    """Show HVAC component dialog"""
    dialog = HVACComponentDialog(parent, project_id, drawing_id, component)
    return dialog.exec() 