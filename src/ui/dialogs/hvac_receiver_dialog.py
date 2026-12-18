"""
HVAC Receiver Analysis Dialog - Per-space receiver configuration and background noise calculation
"""

from typing import List
import json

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
from calculations.receiver_correction import format_nc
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
        """Calculate the space total with the shared SpaceNoiseService.

        This is the same total the dashboard shows: duct paths, in-space sources
        and radiated equipment, all as room Lp. The receiver distance and method
        chosen per path are saved first so the service uses them; the distributed
        array inputs on this dialog are passed through.
        """
        try:
            from calculations.space_noise_service import get_space_noise_service

            # Persist current per-path choices so the shared calculation reads them
            path_choices = {}
            for row, path in enumerate(self.paths):
                dist_spin = self.table.cellWidget(row, 4)
                method_combo = self.table.cellWidget(row, 5)
                distance = float(dist_spin.value()) if isinstance(dist_spin, QDoubleSpinBox) else None
                method_text = method_combo.currentText() if isinstance(method_combo, QComboBox) else "Single Source"
                method = 'single' if method_text.startswith("Single") else 'distributed'
                path_choices[getattr(path, 'id', None)] = (distance, method)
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

            ceiling_height = float(self.ceiling_height_spin.value())
            floor_area_per_diffuser = float(self.floor_area_spin.value())
            result = get_space_noise_service().calculate_space_noise(
                self.space,
                distributed_overrides={
                    'ceiling_height_ft': ceiling_height,
                    'floor_area_per_diffuser_ft2': floor_area_per_diffuser,
                },
            )

            notes_html = ""
            if result.warnings:
                notes_html = "<p><b>Notes:</b><br>" + "<br>".join(result.warnings) + "</p>"

            if not result.success or result.nc_rating is None:
                message = result.error or "No source could be converted to room sound pressure."
                self.results_text.setHtml(
                    "<h3>Combined Receiver Background Noise</h3>"
                    f"<p><i>{message}</i></p>" + notes_html)
                self._latest_results = None
                self.save_btn.setEnabled(False)
                return

            freqs = [63, 125, 250, 500, 1000, 2000, 4000, 8000]
            combined_spectrum_8 = [float(result.sound_pressure_levels.get(f, 0.0)) for f in freqs]
            total_dba = result.total_dba if result.total_dba is not None else \
                self.engine._calculate_dba_from_spectrum(combined_spectrum_8)
            nc_rating = int(result.nc_rating)

            target_nc = int(self.target_nc_spin.value())
            meets = nc_rating <= target_nc
            excluded = result.excluded_sources

            html = "<h3>Combined Receiver Background Noise</h3>"
            html += f"<p><b>Total A-weighted Level:</b> {total_dba:.1f} dB(A)<br>"
            html += f"<b>NC Rating:</b> NC-{nc_rating} (Target: NC-{target_nc})<br>"
            html += f"<b>Status:</b> {'✅ Meets target' if meets else '❌ Above target'}</p>"
            if excluded:
                html += (f"<p style='color:#c0392b'><b>⚠ {len(excluded)} source(s) left out of this total</b> "
                         "(no room sound pressure could be calculated; see Notes). "
                         "The real level may be higher.</p>")

            # Show band table
            html += "<table border='1' cellpadding='4'><tr><th>Hz</th>" + ''.join(
                f"<th>{f}</th>" for f in freqs
            ) + "</tr>"
            html += "<tr><td>LP (dB)</td>" + ''.join(
                f"<td>{v:.1f}</td>" for v in combined_spectrum_8
            ) + "</tr></table>"

            # Per-source breakdown
            kind_label = {'path': 'Duct path', 'space_source': 'In-space source', 'radiated': 'Radiated'}
            html += "<p><b>Sources:</b></p><table border='1' cellpadding='4'>"
            html += "<tr><th>Source</th><th>Type</th><th>NC</th><th>In total</th></tr>"
            for s in result.sources:
                nc_cell = f"NC-{int(s.nc_rating)}" if (s.included and s.nc_rating is not None) else "—"
                html += (f"<tr><td>{s.name}</td><td>{kind_label.get(s.kind, s.kind)}</td>"
                         f"<td>{nc_cell}</td><td>{'Yes' if s.included else 'No'}</td></tr>")
            html += "</table>"
            html += notes_html

            self.results_text.setHtml(html)

            used_path_params = []
            used_space_source_params = []
            used_radiated_params = []
            sources_by_id = {s.id: s for s in self.space_noise_sources}
            for s in result.sources:
                if s.kind == 'path':
                    distance, method = path_choices.get(s.source_id, (s.distance_ft, s.method))
                    used_path_params.append({
                        'path_id': s.source_id,
                        'method': s.method or method,
                        'distance_ft': s.distance_ft if s.distance_ft is not None else distance,
                        'equation': s.equation,
                        'included': s.included,
                    })
                elif s.kind == 'space_source':
                    src = sources_by_id.get(s.source_id)
                    used_space_source_params.append({
                        'source_id': s.source_id,
                        'name': s.name,
                        'method': (getattr(src, 'outlet_configuration', None) or s.method),
                        'distance_ft': s.distance_ft,
                        'num_outlets': getattr(src, 'num_outlets', None),
                        'equation': s.equation,
                        'included': s.included,
                    })
                else:
                    used_radiated_params.append({
                        'component_id': s.source_id,
                        'name': s.name,
                        'included': s.included,
                        'nc': s.nc_rating,
                    })

            # Store latest results for saving and enable button
            self._latest_results = {
                'target_nc': target_nc,
                'nc_rating': nc_rating,
                'total_dba': float(total_dba),
                'meets_target': bool(meets),
                'spectrum_7': combined_spectrum_8[:7],  # stored columns cover 63 Hz to 4 kHz
                'spectrum_8': combined_spectrum_8,
                'room_volume': self._space_volume(),
                'distributed_ceiling_height': ceiling_height,
                'distributed_floor_area_per_diffuser': floor_area_per_diffuser,
                'path_parameters': used_path_params,
                'space_noise_source_parameters': used_space_source_params,
                'radiated_parameters': used_radiated_params,
                'sources_excluded': len(excluded),
            }
            self.save_btn.setEnabled(True)

        except Exception as e:
            QMessageBox.critical(self, "Calculation Error", f"Failed to calculate combined noise:\n{str(e)}")

    def _space_volume(self) -> float:
        volume = float(self.space.volume or 0.0) if self.space else 0.0
        if volume <= 0 and self.space and self.space.floor_area and self.space.ceiling_height:
            volume = float(self.space.floor_area * self.space.ceiling_height)
        return volume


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
                        'radiated': data.get('radiated_parameters') or [],
                        'sources_excluded': data.get('sources_excluded') or 0,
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

