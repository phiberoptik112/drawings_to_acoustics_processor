"""Where a duct riser goes and how long it is."""

from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout, QLabel, QPushButton,
    QVBoxLayout,
)

from utils import floors


class RiserDialog(QDialog):
    """Choose the other page of a new riser, or edit the length of ``link``.

    The length starts as the difference between the two floor elevations and
    follows them until a different length is typed in.
    """

    def __init__(self, parent, session, project_id, here, waiting=(), link=None):
        super().__init__(parent)
        self.session = session
        self.here = here
        self.link = link
        self.go_to_other_end = False
        self.setWindowTitle(f"Riser {link.name}" if link else "Riser to another page")
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        layout.addLayout(form)

        self.target = QComboBox()
        if link:
            far = link.other_end(*here)
            form.addRow("Goes to:", QLabel(floors.page_label(session, *far, from_drawing_id=here[0])))
            go_button = QPushButton("Go to other end")
            go_button.clicked.connect(self._go_to_other_end)
            form.addRow("", go_button)
        else:
            for w in waiting:
                start = floors.page_label(session, *w.other_end(*here), from_drawing_id=here[0])
                self.target.addItem(f"Finish {w.name} from {start}", w)
            for row in floors.project_pages(session, project_id):
                key = row['drawing_id'], row['page_number']
                if key != here:
                    text = f"Page {row['page_number']}"
                    if row['floor_label']:
                        text += f" \u00b7 {row['floor_label']}"
                    if row['drawing_id'] != here[0]:
                        text += f" ({row['drawing_name']})"
                    self.target.addItem(text, key)
            form.addRow("Goes to:", self.target)

        self.length = QDoubleSpinBox()
        self.length.setRange(0, 5000)
        self.length.setDecimals(1)
        self.length.setSuffix(" ft")
        form.addRow("Length of duct between:", self.length)
        self.length_note = QLabel()
        self.length_note.setWordWrap(True)
        form.addRow("", self.length_note)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        self.target.currentIndexChanged.connect(self._target_changed)
        self.length.valueChanged.connect(self._update_state)
        self._target_changed()

    @property
    def waiting_link(self):
        """The half-placed riser chosen to be finished here, if any."""
        data = self.target.currentData()
        return data if hasattr(data, 'length_ft') else None

    @property
    def other_page(self):
        link = self.link or self.waiting_link
        return link.other_end(*self.here) if link else self.target.currentData()

    @property
    def length_ft(self):
        return self.length.value()

    @property
    def length_from_floors(self):
        return self._drop is not None and abs(self._drop - self.length_ft) < 0.05

    def apply_length(self, link):
        """Store the length on ``link``; returns the ids of the paths it changes."""
        return floors.set_link_length(self.session, link, self.length_ft, self.length_from_floors)

    def _target_changed(self):
        link = self.link or self.waiting_link
        self._drop = (floors.floor_drop(self.session, self.here, self.other_page)
                      if self.other_page else None)
        self.length.setValue(link.length_ft if link else self._drop or 0)
        self._update_state()

    def _update_state(self):
        if self._drop is None:
            note = ("Set both floor elevations under All floors\u2026 to have this filled in.")
        elif self.length_from_floors:
            note = "From the two floor elevations."
        else:
            note = f"The floor elevations are {self._drop:g} ft apart."
        self.length_note.setText(note)
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(
            self.other_page is not None and self.length_ft > 0)

    def _go_to_other_end(self):
        self.go_to_other_end = True
        self.accept()
