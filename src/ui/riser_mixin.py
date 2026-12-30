"""Floors and duct risers for the drawing window.

A riser joins a duct route on one page to its continuation on another. Placing
one takes two clicks: where the duct leaves this page, then where it arrives on
the other page. Each click leaves a 'riser' component that ducts connect to like
any other equipment.
"""

import logging

from PySide6.QtWidgets import QApplication, QDialog

from drawing import ToolType
from models import RouteLink, get_session
from ui.dialogs.floors_dialog import FloorsDialog
from ui.dialogs.riser_dialog import RiserDialog
from utils import floors
from utils.duct_routes import base_position, collect_route

logger = logging.getLogger(__name__)

# Not a ToolType: each end is one picked point, handled by the window
RISER_TOOL = "riser"


class RiserMixin:
    """Used by DrawingInterface, which provides the viewer, overlay and badge."""

    @property
    def _page_key(self):
        return self.drawing.id, self.current_page_number

    # ---- floors ----

    def show_floors(self):
        """List every page in the project with its floor, and jump to one."""
        self._save_open_drawings()
        dialog = FloorsDialog(self, self.project_id, self._page_key)
        if dialog.exec() != QDialog.Accepted:
            return
        self._recalculate_paths(dialog.changed_paths)
        self._refresh_open_drawings()
        if dialog.go_to:
            self.navigate_to_location(*dialog.go_to)

    def _open_drawing_windows(self):
        return [w for w in QApplication.topLevelWidgets()
                if isinstance(w, RiserMixin) and w.drawing and w.project_id == self.project_id]

    def _save_open_drawings(self):
        """Write each open window's page, so other pages can be read from the database."""
        for window in self._open_drawing_windows():
            data = window.drawing_overlay.get_elements_data()
            if any(data.values()):
                window.element_manager.save_elements(
                    window.drawing.id, window.project_id, data, window.current_page_number)

    def _refresh_open_drawings(self):
        for window in self._open_drawing_windows():
            window.update_floor_label_display()
            window.label_risers()

    def _recalculate_paths(self, path_ids):
        if not path_ids:
            return
        for path_id in path_ids:
            self.hvac_path_calculator.calculate_path_noise(path_id)
        self.load_saved_paths()
        self.paths_updated.emit()

    # ---- placing a riser ----

    def start_riser(self):
        """Wait for a click where the duct leaves this page."""
        self._wait_for_riser_click(self._riser_start_clicked)

    def _wait_for_riser_click(self, callback, hint=None):
        self.set_drawing_tool(ToolType.SELECT)
        self._current_tool_type = RISER_TOOL
        self._riser_action.setChecked(True)
        self.mode_label.setText("Current Tool: Riser")
        self._update_tool_badge(hint=hint)
        self.drawing_overlay.pick_point(callback)

    def _riser_start_clicked(self, x, y):
        self.set_drawing_tool(ToolType.SELECT)
        here = self._page_key
        self._save_open_drawings()
        on_page = {c.get('route_link_id') for c in self.drawing_overlay.components}
        session = get_session()
        try:
            waiting = floors.waiting_links(session, self.project_id, *here, on_page)
            dialog = RiserDialog(self, session, self.project_id, here, waiting=waiting)
            if dialog.exec() != QDialog.Accepted:
                return
            link = dialog.waiting_link
            if link is not None:
                self._recalculate_paths(dialog.apply_length(link))
                session.commit()
                if self._place_riser_marker(link.id, x, y):
                    self._show_riser_joined(link.id)
                return
            drawing_id, page = dialog.other_page
            link = RouteLink(
                project_id=self.project_id, name=floors.next_link_name(session, self.project_id),
                from_drawing_id=here[0], from_page=here[1],
                to_drawing_id=drawing_id, to_page=page,
                length_ft=dialog.length_ft, length_from_floors=dialog.length_from_floors)
            session.add(link)
            session.commit()
            link_id = link.id
        finally:
            session.close()

        if self._place_riser_marker(link_id, x, y):
            self._save_open_drawings()
            self.navigate_to_location(drawing_id, page, then=lambda w: w.finish_riser(link_id))

    def finish_riser(self, link_id):
        """Wait for a click where the riser arrives on this page."""
        session = get_session()
        try:
            link = session.get(RouteLink, link_id)
            start = floors.page_label(session, *link.other_end(*self._page_key))
            hint = (f"Click where {link.name} from {start} arrives on this page"
                    " \u00b7 Esc leaves it for later")
        finally:
            session.close()
        self._wait_for_riser_click(lambda x, y: self._riser_end_clicked(link_id, x, y), hint)

    def _riser_end_clicked(self, link_id, x, y):
        self.set_drawing_tool(ToolType.SELECT)
        session = get_session()
        try:
            link = session.get(RouteLink, link_id)
            on_planned_page = self._page_key in link.ends
            already_here = any(c.get('route_link_id') == link_id
                               for c in self.drawing_overlay.components)
        finally:
            session.close()
        if not on_planned_page or already_here:
            self._show_tool_hint("That riser ends on another page. Choose Riser there to place it.")
            return
        if self._place_riser_marker(link_id, x, y):
            self._show_riser_joined(link_id)

    def _place_riser_marker(self, link_id, x, y):
        """Add a riser marker to this page. Returns False if the spot is taken."""
        overlay = self.drawing_overlay
        overlay.handle_element_created({
            'type': 'component', 'component_type': floors.RISER, 'x': x, 'y': y,
            'position': {'x': x, 'y': y}, 'route_link_id': link_id,
        })
        placed = any(c.get('route_link_id') == link_id for c in overlay.components)
        self.label_risers()
        return placed

    def _show_riser_joined(self, link_id):
        session = get_session()
        try:
            link = session.get(RouteLink, link_id)
            start, finish = (floors.page_label(session, *end) for end in link.ends)
            message = (f"{link.name} joins {start} to {finish}, {link.length_ft:g} ft. "
                       "Connect ducts to it with the Duct tool (D).")
        finally:
            session.close()
        self.status_bar.showMessage(message, 8000)
        self._update_tool_badge(hint=message)
        self._tool_hint_timer.start(8000)

    # ---- existing risers ----

    def label_risers(self):
        """Name each riser marker on the page after where it goes."""
        markers = [c for c in self.drawing_overlay.components if c.get('route_link_id')]
        if not markers:
            return
        session = get_session()
        try:
            placed = floors.placed_link_ends(session, self.project_id)
            for marker in markers:
                link = session.get(RouteLink, marker['route_link_id'])
                if link is None:
                    continue
                far = link.other_end(*self._page_key)
                target = floors.page_label(session, *far, from_drawing_id=self.drawing.id)
                state = f"{link.length_ft:g} ft" if (link.id, *far) in placed else "not placed there yet"
                marker['name'] = f"{link.name} \u2192 {target}, {state}"
        finally:
            session.close()
        self.drawing_overlay._base_dirty = True  # zooming redraws from a copy of the labels
        self.drawing_overlay.update()

    def edit_riser(self, marker):
        """Change a riser's length, or go to its other end."""
        session = get_session()
        try:
            link = session.get(RouteLink, marker.get('route_link_id'))
            if link is None:
                self._show_tool_hint("This riser has lost its link. Delete it and place it again.")
                return
            dialog = RiserDialog(self, session, self.project_id, self._page_key, link=link)
            if dialog.exec() != QDialog.Accepted:
                return
            changed = dialog.apply_length(link)
            session.commit()
            far = link.other_end(*self._page_key)
        finally:
            session.close()
        self._recalculate_paths(changed)
        self._refresh_open_drawings()
        if dialog.go_to_other_end:
            self.go_to_riser_end(marker['route_link_id'], far)

    def go_to_riser_end(self, link_id, page_key):
        def show(window):
            marker = next((c for c in window.drawing_overlay.components
                           if c.get('route_link_id') == link_id), None)
            if marker is not None:
                window.pdf_viewer.center_on_point(*base_position(marker))
            else:
                window.finish_riser(link_id)
        self._save_open_drawings()
        self.navigate_to_location(*page_key, then=show)

    # ---- routes ----

    def _collect_route(self):
        """This page's components and ducts, plus those its risers lead to."""
        self._save_open_drawings()
        data = self.drawing_overlay.get_elements_data()
        session = get_session()
        try:
            return collect_route(session, *self._page_key, data['components'], data['segments'])
        finally:
            session.close()
