"""
HVAC Receiver Analysis Dialog - Per-space receiver configuration and background noise calculation
"""

from typing import List
import json
import math

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QDoubleSpinBox, QComboBox,
    QTextEdit, QGroupBox, QWidget, QMessageBox, QSplitter
)
from PySide6.QtCore import Qt

from models import get_session
from models.space import Space, SpaceNoiseSource
from models.hvac import HVACPath, HVACSegment, HVACReceiverResult
from sqlalchemy.orm import selectinload

from ui.dialogs.space_noise_source_dialog import SpaceNoiseSourceDialog

from calculations.hvac_path_calculator import HVACPathCalculator
from calculations.receiver_correction import ReceiverRoomParams, apply_receiver_correction, format_nc
from calculations.hvac_noise_engine import HVACNoiseEngine


class HVACReceiverDialog(QDialog):
    """Dialog to analyze receiver position for a space and combined HVAC noise."""

    def __init__(self, parent: QWidget, space_id: int):
        super().__init__(parent)
        self.space_id = space_id
        self.space = None
        self.paths: List[HVACPath] = []
        self.space_noise_sources: List[SpaceNoiseSource] = []
        self.engine = HVACNoiseEngine()
        self._latest_results = None  # Stored after successful calculation

        self._load_space()
        
        # Initialize path calculator with project_id from the space
        project_id = self.space.project_id if self.space else None
        self.path_calculator = HVACPathCalculator(project_id)
        
        self._init_ui()

    # --- Data loading ---
    def _load_space(self) -> None:
        from models.database import get_hvac_session
        
        with get_hvac_session() as session:
            self.space = (
                session.query(Space)
                .options(
                    selectinload(Space.hvac_paths).selectinload(HVACPath.segments),
                    selectinload(Space.hvac_paths).selectinload(HVACPath.primary_source),
                    selectinload(Space.space_noise_sources)
                )
                .filter(Space.id == self.space_id)
                .first()
            )
            self.paths = list(self.space.hvac_paths) if self.space else []
            self.space_noise_sources = list(self.space.space_noise_sources) if self.space else []

    # --- UI ---
    def _init_ui(self) -> None:
        self.setWindowTitle("Edit Space HVAC Receiver")
        self.resize(900, 700)

        layout = QVBoxLayout()

        # Space summary
        info_group = QGroupBox("Space Summary")
        info_form = QFormLayout()
        info_form.addRow("Space:", QLabel(self.space.name if self.space else ""))
        volume_val = self.space.volume if (self.space and self.space.volume) else 0.0
        info_form.addRow("Volume (ft³):", QLabel(f"{volume_val:,.0f}"))
        self.target_nc_spin = QDoubleSpinBox()
        self.target_nc_spin.setRange(15, 65)
        self.target_nc_spin.setSingleStep(5.0)
        self.target_nc_spin.setValue(35.0)
        info_form.addRow("Target NC:", self.target_nc_spin)
        info_group.setLayout(info_form)
        layout.addWidget(info_group)

        # Paths table
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            "Path Name", "Type", "Terminal dB(A)", "NC", "Distance (ft)", "Method"
        ])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 6):
            header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self._populate_table()
        layout.addWidget(self.table)

        # In-Space Noise Sources (no duct path)
        insource_group = QGroupBox("In-Space Noise Sources (No Duct Path)")
        insource_layout = QVBoxLayout()
        self.insource_table = QTableWidget(0, 5)
        self.insource_table.setHorizontalHeaderLabels([
            "Name", "Base dB(A)", "Distance (ft)", "Config", "Num Outlets"
        ])
        insource_header = self.insource_table.horizontalHeader()
        insource_header.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 5):
            insource_header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        insource_layout.addWidget(self.insource_table)
        insource_btn_row = QHBoxLayout()
        self.add_insource_btn = QPushButton("Add Source")
        self.add_insource_btn.clicked.connect(self._add_space_noise_source)
        self.edit_insource_btn = QPushButton("Edit")
        self.edit_insource_btn.clicked.connect(self._edit_space_noise_source)
        self.remove_insource_btn = QPushButton("Remove")
        self.remove_insource_btn.clicked.connect(self._remove_space_noise_source)
        insource_btn_row.addWidget(self.add_insource_btn)
        insource_btn_row.addWidget(self.edit_insource_btn)
        insource_btn_row.addWidget(self.remove_insource_btn)
        insource_btn_row.addStretch()
        insource_layout.addLayout(insource_btn_row)
        insource_group.setLayout(insource_layout)
        layout.addWidget(insource_group)
        self._populate_insource_table()

        # Distributed array parameters (global defaults)
        da_group = QGroupBox("Distributed Array Parameters (when selected)")
        da_form = QFormLayout()
        self.ceiling_height_spin = QDoubleSpinBox()
        self.ceiling_height_spin.setRange(6.0, 30.0)
        self.ceiling_height_spin.setDecimals(1)
        self.ceiling_height_spin.setValue(float(self.space.ceiling_height or 10.0))
        da_form.addRow("Ceiling Height (ft):", self.ceiling_height_spin)
        self.floor_area_spin = QDoubleSpinBox()
        self.floor_area_spin.setRange(50.0, 1000.0)
        self.floor_area_spin.setDecimals(1)
        self.floor_area_spin.setValue(150.0)
        da_form.addRow("Floor Area per Diffuser (ft²):", self.floor_area_spin)
        da_group.setLayout(da_form)
        layout.addWidget(da_group)

        # Results + History (split view)
        splitter = QSplitter(Qt.Horizontal)

        # Left: current calculation results
        self.results_text = QTextEdit()
        self.results_text.setReadOnly(True)
        splitter.addWidget(self.results_text)

        # Right: saved calculations history
        history_group = QGroupBox("Saved Calculations")
        history_vbox = QVBoxLayout()
        self.history_table = QTableWidget(0, 12)
        self.history_table.setHorizontalHeaderLabels([
            "Date", "dB(A)", "NC", "Target", "Meets",
            "63", "125", "250", "500", "1000", "2000", "4000",
        ])
        h_header = self.history_table.horizontalHeader()
        h_header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        for col in range(1, 12):
            h_header.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        history_vbox.addWidget(self.history_table)
        history_group.setLayout(history_vbox)
        splitter.addWidget(history_group)

        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        layout.addWidget(splitter)

        # Buttons
        btn_row = QHBoxLayout()
        self.calc_btn = QPushButton("Calculate Combined Noise")
        self.calc_btn.clicked.connect(self.calculate_combined_noise)
        btn_row.addWidget(self.calc_btn)
        self.save_btn = QPushButton("Save Calculation Results")
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self.save_calculation_results)
        btn_row.addWidget(self.save_btn)
        btn_row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        btn_row.addWidget(close_btn)
        layout.addLayout(btn_row)

        self.setLayout(layout)
        # Populate saved history table initially
        self._refresh_history_table()

    def _populate_table(self) -> None:
        self.table.setRowCount(len(self.paths))
        for row, path in enumerate(self.paths):
            # Fetch latest noise numbers
            try:
                result = self.path_calculator.calculate_path_noise(path.id)
                term_dba = float(result.terminal_noise)
                nc_text = format_nc(result.nc_rating, getattr(result, 'nc_basis', 'Lw'))
            except Exception:
                term_dba = 0.0
                nc_text = "N/A"

            name_item = QTableWidgetItem(path.name or "")
            name_item.setData(Qt.UserRole, path.id)
            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, QTableWidgetItem(path.path_type or ""))
            self.table.setItem(row, 2, QTableWidgetItem(f"{term_dba:.1f}"))
            self.table.setItem(row, 3, QTableWidgetItem(nc_text))

            # Distance input
            dist_spin = QDoubleSpinBox()
            dist_spin.setRange(1.0, 100.0)
            dist_spin.setDecimals(1)
            # Load persisted distance if available
            try:
                dist_val = float(getattr(path, 'receiver_distance_ft', 0) or 0)
                if dist_val <= 0:
                    dist_val = 10.0
            except Exception:
                dist_val = 10.0
            dist_spin.setValue(dist_val)
            dist_spin.setProperty("path_id", path.id)
            dist_spin.valueChanged.connect(self._on_distance_changed)
            self.table.setCellWidget(row, 4, dist_spin)

            # Method selection
            method_combo = QComboBox()
            method_combo.addItems(["Single Source (Eq27/28 by volume)", "Distributed Array (Eq29)"])
            # Load persisted method if available
            method = (getattr(path, 'receiver_method', '') or '').lower()
            if method.startswith('dist'):
                method_combo.setCurrentIndex(1)
            else:
                method_combo.setCurrentIndex(0)
            method_combo.setProperty("path_id", path.id)
            method_combo.currentIndexChanged.connect(self._on_method_changed)
            self.table.setCellWidget(row, 5, method_combo)

    def _populate_insource_table(self) -> None:
        """Populate the in-space noise sources table"""
        self.insource_table.setRowCount(len(self.space_noise_sources))
        for row, src in enumerate(self.space_noise_sources):
            name_item = QTableWidgetItem(src.name or "")
            name_item.setData(Qt.UserRole, src.id)
            self.insource_table.setItem(row, 0, name_item)
            self.insource_table.setItem(row, 1, QTableWidgetItem(f"{float(src.base_noise_dba or 0):.1f}"))
            self.insource_table.setItem(row, 2, QTableWidgetItem(f"{float(src.distance_to_receiver_ft or 0):.1f}"))
            cfg = (src.outlet_configuration or "single").lower()
            self.insource_table.setItem(row, 3, QTableWidgetItem("Array" if cfg == "array" else "Single"))
            num = src.num_outlets if cfg == "array" else "—"
            self.insource_table.setItem(row, 4, QTableWidgetItem(str(num) if num is not None else "—"))

    def _add_space_noise_source(self) -> None:
        """Open dialog to add new in-space noise source"""
        dlg = SpaceNoiseSourceDialog(self, space_id=self.space_id)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.source:
            self.space_noise_sources.append(dlg.source)
            self._populate_insource_table()

    def _edit_space_noise_source(self) -> None:
        """Open dialog to edit selected in-space noise source"""
        row = self.insource_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Edit", "Select a row to edit.")
            return
        src_id = self.insource_table.item(row, 0).data(Qt.UserRole)
        src = next((s for s in self.space_noise_sources if s.id == src_id), None)
        if not src:
            QMessageBox.warning(self, "Edit", "Source not found.")
            return
        dlg = SpaceNoiseSourceDialog(self, space_id=self.space_id, source=src)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self._populate_insource_table()

    def _remove_space_noise_source(self) -> None:
        """Remove selected in-space noise source"""
        row = self.insource_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Remove", "Select a row to remove.")
            return
        src_id = self.insource_table.item(row, 0).data(Qt.UserRole)
        try:
            session = get_session()
            try:
                db_src = session.query(SpaceNoiseSource).filter(SpaceNoiseSource.id == src_id).first()
                if db_src:
                    session.delete(db_src)
                    session.commit()
                    self.space_noise_sources = [s for s in self.space_noise_sources if s.id != src_id]
                    self._populate_insource_table()
            finally:
                session.close()
        except Exception as e:
            QMessageBox.critical(self, "Remove Error", f"Failed to remove:\n{str(e)}")

    # --- Handlers to persist per-path receiver settings ---
    def _on_distance_changed(self, value: float) -> None:
        try:
            widget = self.sender()
            path_id = int(widget.property("path_id")) if widget else None
            if not path_id:
                return
            session = get_session()
            try:
                db_path = session.query(HVACPath).filter(HVACPath.id == path_id).first()
                if db_path:
                    db_path.receiver_distance_ft = float(value)
                    session.commit()
            finally:
                session.close()
        except Exception:
            pass

    def _on_method_changed(self, idx: int) -> None:
        try:
            widget = self.sender()
            path_id = int(widget.property("path_id")) if widget else None
            if not path_id:
                return
            method_str = 'single' if idx == 0 else 'distributed'
            session = get_session()
            try:
                db_path = session.query(HVACPath).filter(HVACPath.id == path_id).first()
                if db_path:
                    db_path.receiver_method = method_str
                    session.commit()
            finally:
                session.close()
        except Exception:
            pass

    # --- Calculation ---
    def calculate_combined_noise(self) -> None:
        try:
            if not self.paths and not self.space_noise_sources:
                self.results_text.setHtml("<i>No HVAC paths or in-space noise sources assigned to this space.</i>")
                return

            room_volume = float(self.space.volume or 0.0)
            if room_volume <= 0 and self.space.floor_area and self.space.ceiling_height:
                room_volume = float(self.space.floor_area * self.space.ceiling_height)

            # Energy sum per band (8 bands, 63 Hz to 8 kHz)
            combined_energy = [0.0] * 8
            notes: List[str] = []
            contributions = 0

            # Keep track of parameters used per-path and per space-source for saving
            used_path_params = []
            used_space_source_params = []

            def add_lp(label: str, lw_8: List[float], params: ReceiverRoomParams):
                nonlocal contributions
                corr = apply_receiver_correction(lw_8, params)
                for w in corr.warnings:
                    notes.append(f"{label}: {w}")
                if not corr.applied:
                    notes.append(f"{label}: left out of the total")
                    return None
                for i, lp in enumerate(corr.lp_spectrum):
                    combined_energy[i] += 10 ** (lp / 10.0)
                contributions += 1
                return corr

            for row, path in enumerate(self.paths):
                # Terminal Lw spectrum for this path (the dialog applies its own receiver inputs)
                result = self.path_calculator.calculate_path_noise(path.id)
                term_spectrum = list(getattr(result, 'terminal_lw_spectrum', None) or [])
                if not result.calculation_valid or len(term_spectrum) != 8:
                    notes.append(f"{path.name or path.id}: no terminal spectrum, skipped")
                    continue

                # Determine method/parameters
                dist_spin = self.table.cellWidget(row, 4)
                method_combo = self.table.cellWidget(row, 5)
                distance = float(dist_spin.value()) if isinstance(dist_spin, QDoubleSpinBox) else None
                method_text = method_combo.currentText() if isinstance(method_combo, QComboBox) else "Single Source"
                method = 'single' if method_text.startswith("Single") else 'distributed'

                # Persist current choices
                try:
                    session = get_session()
                    try:
                        db_path = session.query(HVACPath).filter(HVACPath.id == getattr(path, 'id', None)).first()
                        if db_path:
                            db_path.receiver_distance_ft = distance
                            db_path.receiver_method = method
                            session.commit()
                    finally:
                        session.close()
                except Exception:
                    pass

                corr = add_lp(path.name or f"Path {path.id}", term_spectrum, ReceiverRoomParams(
                    volume_ft3=room_volume or None,
                    distance_ft=distance,
                    method=method,
                    ceiling_height_ft=float(self.ceiling_height_spin.value()),
                    floor_area_per_diffuser_ft2=float(self.floor_area_spin.value()),
                ))

                used_path_params.append({
                    'path_id': getattr(path, 'id', None),
                    'method': method,
                    'distance_ft': distance,
                    'equation': corr.equation if corr else None,
                })

            # Process in-space noise sources (no duct path)
            ceiling_height = float(self.ceiling_height_spin.value())
            floor_area = float(self.space.floor_area or 0.0)
            for src in self.space_noise_sources:
                dba = float(src.base_noise_dba or 40.0)
                outlet_cfg = (src.outlet_configuration or "single").lower()
                # Estimate Lw spectrum from dB(A) using typical_hvac shape
                lw_8 = [float(x) for x in self.engine.estimate_octave_bands_from_dba(dba, 'typical_hvac').to_list()]
                num_outlets = max(1, int(src.num_outlets or 1))
                corr = add_lp(src.name or "In-space source", lw_8, ReceiverRoomParams(
                    volume_ft3=room_volume or None,
                    distance_ft=src.distance_to_receiver_ft,
                    method='single' if outlet_cfg == 'single' else 'distributed',
                    ceiling_height_ft=ceiling_height,
                    floor_area_per_diffuser_ft2=(floor_area / num_outlets) if floor_area > 0 else None,
                ))
                used_space_source_params.append({
                    'source_id': getattr(src, 'id', None),
                    'name': src.name,
                    'method': outlet_cfg,
                    'distance_ft': src.distance_to_receiver_ft,
                    'num_outlets': getattr(src, 'num_outlets', None),
                    'equation': corr.equation if corr else None,
                })

            notes_html = ""
            if notes:
                notes_html = "<p><b>Notes:</b><br>" + "<br>".join(notes) + "</p>"

            if contributions == 0:
                self.results_text.setHtml(
                    "<h3>Combined Receiver Background Noise</h3>"
                    "<p><i>No source could be converted to room sound pressure.</i></p>" + notes_html)
                self._latest_results = None
                self.save_btn.setEnabled(False)
                return

            # Convert back to dB spectrum
            combined_spectrum_8 = [10 * math.log10(e) if e > 0 else 0.0 for e in combined_energy]
            total_dba = self.engine._calculate_dba_from_spectrum(combined_spectrum_8)
            nc_rating = self.engine._calculate_nc_rating(combined_spectrum_8)

            target_nc = int(self.target_nc_spin.value())
            meets = nc_rating <= target_nc

            html = "<h3>Combined Receiver Background Noise</h3>"
            html += f"<p><b>Total A-weighted Level:</b> {total_dba:.1f} dB(A)<br>"
            html += f"<b>NC Rating:</b> NC-{nc_rating} (Target: NC-{target_nc})<br>"
            html += f"<b>Status:</b> {'✅ Meets target' if meets else '❌ Above target'}</p>"

            # Show band table
            freqs = [63, 125, 250, 500, 1000, 2000, 4000, 8000]
            html += "<table border='1' cellpadding='4'><tr><th>Hz</th>" + ''.join(
                f"<th>{f}</th>" for f in freqs
            ) + "</tr>"
            html += "<tr><td>LP (dB)</td>" + ''.join(
                f"<td>{v:.1f}</td>" for v in combined_spectrum_8
            ) + "</tr></table>"
            html += notes_html

            self.results_text.setHtml(html)

            # Store latest results for saving and enable button
            self._latest_results = {
                'target_nc': target_nc,
                'nc_rating': nc_rating,
                'total_dba': float(total_dba),
                'meets_target': bool(meets),
                'spectrum_7': combined_spectrum_8[:7],  # stored columns cover 63 Hz to 4 kHz
                'spectrum_8': combined_spectrum_8,
                'room_volume': room_volume,
                'distributed_ceiling_height': float(self.ceiling_height_spin.value()),
                'distributed_floor_area_per_diffuser': float(self.floor_area_spin.value()),
                'path_parameters': used_path_params,
                'space_noise_source_parameters': used_space_source_params,
            }
            self.save_btn.setEnabled(True)

        except Exception as e:
            QMessageBox.critical(self, "Calculation Error", f"Failed to calculate combined noise:\n{str(e)}")


    def save_calculation_results(self) -> None:
        """Persist the latest calculation results to the database."""
        try:
            if not self._latest_results:
                QMessageBox.information(self, "Save Results", "Run a calculation first.")
                return

            data = self._latest_results
            spectrum = data.get('spectrum_7') or [0.0] * 7

            session = get_session()
            try:
                rec = HVACReceiverResult(
                    space_id=self.space_id,
                    target_nc=float(data.get('target_nc') or 0.0),
                    nc_rating=float(data.get('nc_rating') or 0.0),
                    total_dba=float(data.get('total_dba') or 0.0),
                    meets_target=bool(data.get('meets_target')),
                    lp_63=float(spectrum[0] if len(spectrum) > 0 else 0.0),
                    lp_125=float(spectrum[1] if len(spectrum) > 1 else 0.0),
                    lp_250=float(spectrum[2] if len(spectrum) > 2 else 0.0),
                    lp_500=float(spectrum[3] if len(spectrum) > 3 else 0.0),
                    lp_1000=float(spectrum[4] if len(spectrum) > 4 else 0.0),
                    lp_2000=float(spectrum[5] if len(spectrum) > 5 else 0.0),
                    lp_4000=float(spectrum[6] if len(spectrum) > 6 else 0.0),
                    room_volume=float(data.get('room_volume') or 0.0),
                    distributed_ceiling_height=float(data.get('distributed_ceiling_height') or 0.0),
                    distributed_floor_area_per_diffuser=float(data.get('distributed_floor_area_per_diffuser') or 0.0),
                    path_parameters_json=json.dumps({
                        'paths': data.get('path_parameters') or [],
                        'space_sources': data.get('space_noise_source_parameters') or [],
                    }),
                )
                session.add(rec)

                # Optionally update space NC summary
                try:
                    space = session.query(Space).filter(Space.id == self.space_id).first()
                    if space:
                        space.calculated_nc = float(data.get('nc_rating') or 0.0)
                except Exception:
                    pass

                session.commit()
            finally:
                session.close()

            QMessageBox.information(self, "Save Results", "HVAC receiver results saved.")
            self._refresh_history_table()
        except Exception as e:
            QMessageBox.critical(self, "Save Error", f"Failed to save results:\n{str(e)}")

    # --- History table ---
    def _refresh_history_table(self) -> None:
        try:
            session = get_session()
            try:
                rows = (
                    session.query(HVACReceiverResult)
                    .filter(HVACReceiverResult.space_id == self.space_id)
                    .order_by(HVACReceiverResult.calculation_date.desc())
                    .all()
                )
            finally:
                session.close()

            self.history_table.setRowCount(len(rows))
            for r, rec in enumerate(rows):
                date_str = str(getattr(rec, 'calculation_date', '') or '')
                items = [
                    QTableWidgetItem(date_str),
                    QTableWidgetItem(f"{float(getattr(rec, 'total_dba', 0.0)):.1f}"),
                    QTableWidgetItem(f"NC-{int(getattr(rec, 'nc_rating', 0) or 0)}"),
                    QTableWidgetItem(f"NC-{int(getattr(rec, 'target_nc', 0) or 0)}"),
                    QTableWidgetItem("Yes" if getattr(rec, 'meets_target', False) else "No"),
                    QTableWidgetItem(f"{float(getattr(rec, 'lp_63', 0.0)):.1f}"),
                    QTableWidgetItem(f"{float(getattr(rec, 'lp_125', 0.0)):.1f}"),
                    QTableWidgetItem(f"{float(getattr(rec, 'lp_250', 0.0)):.1f}"),
                    QTableWidgetItem(f"{float(getattr(rec, 'lp_500', 0.0)):.1f}"),
                    QTableWidgetItem(f"{float(getattr(rec, 'lp_1000', 0.0)):.1f}"),
                    QTableWidgetItem(f"{float(getattr(rec, 'lp_2000', 0.0)):.1f}"),
                    QTableWidgetItem(f"{float(getattr(rec, 'lp_4000', 0.0)):.1f}"),
                ]
                for c, it in enumerate(items):
                    it.setFlags(it.flags() ^ Qt.ItemIsEditable)
                    self.history_table.setItem(r, c, it)
        except Exception:
            # Non-fatal UI helper
            pass

