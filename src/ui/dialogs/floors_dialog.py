"""Every drawing page in the project with the floor it shows."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QHeaderView, QLabel, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from models import get_session
from utils import floors

COLUMNS = ["Drawing", "Page", "Floor", "Elevation (ft)", "Spaces", "HVAC components", "Paths"]
FLOOR, ELEVATION = 2, 3


class FloorsDialog(QDialog):
    """Assign floors and elevations to pages, and pick a page to go to."""

    def __init__(self, parent, project_id, current_page=None):
        super().__init__(parent)
        self.changed_paths = set()  # paths whose riser length changed on save
        self.go_to = None           # (drawing_id, page_number) to open
        self.setWindowTitle("Pages and floors")
        self.resize(760, 420)

        session = get_session()
        try:
            self.rows = floors.project_pages(session, project_id)
        finally:
            session.close()

        layout = QVBoxLayout(self)
        intro = QLabel("Name the floor each page shows. Elevations can be measured from any level, "
                       "as long as every page uses the same one: a roof at 88 and a basement at 0 "
                       "gives risers between them 88 ft of duct.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.table = QTableWidget(len(self.rows), len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        for index, row in enumerate(self.rows):
            elevation = row['elevation_ft']
            values = [row['drawing_name'], row['page_number'], row['floor_label'] or "",
                      "" if elevation is None else f"{elevation:g}",
                      row['spaces'] or "", row['components'] or "", row['paths'] or ""]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column not in (FLOOR, ELEVATION):
                    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
                self.table.setItem(index, column, item)
            if (row['drawing_id'], row['page_number']) == current_page:
                self.table.setCurrentCell(index, FLOOR)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setSectionResizeMode(FLOOR, QHeaderView.Stretch)
        layout.addWidget(self.table)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        go_button = QPushButton("Save and go to page")
        buttons.addButton(go_button, QDialogButtonBox.ActionRole)
        go_button.clicked.connect(self._save_and_go)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _entries(self):
        """[(row, label, elevation)], or None after pointing out a bad elevation."""
        entries = []
        for index, row in enumerate(self.rows):
            text = self.table.item(index, ELEVATION).text().strip()
            try:
                elevation = float(text) if text else None
            except ValueError:
                self.table.setCurrentCell(index, ELEVATION)
                QMessageBox.warning(self, "Elevation", f"\u201c{text}\u201d is not a number of feet.")
                return None
            entries.append((row, self.table.item(index, FLOOR).text().strip() or None, elevation))
        return entries

    def _save(self):
        # Take an elevation that is still being typed
        self.table.setCurrentItem(None)
        entries = self._entries()
        if entries is None:
            return
        session = get_session()
        try:
            for row, label, elevation in entries:
                if (label, elevation) != (row['floor_label'], row['elevation_ft']):
                    self.changed_paths |= floors.set_page_floor(
                        session, row['drawing_id'], row['page_number'], label, elevation)
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
        self.accept()

    def _save_and_go(self):
        index = self.table.currentRow()
        if index >= 0:
            self.go_to = self.rows[index]['drawing_id'], self.rows[index]['page_number']
        self._save()
