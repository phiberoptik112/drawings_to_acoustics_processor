import logging
import math
import os
from typing import Union, Optional
from PySide6.QtWidgets import QWidget
from PySide6.QtCore import Qt, QPoint, Signal, QRect, QTimer
from PySide6.QtGui import QPainter, QPen, QBrush, QColor, QFont
from drawing.drawing_tools import DrawingToolManager, ToolType
from drawing.scale_manager import ScaleManager
from drawing.component_glyphs import draw_component_glyph, draw_loose_end, component_label

logger = logging.getLogger(__name__)


# Cursor per tool; SELECT switches to hand cursors over elements
_TOOL_CURSORS = {
    ToolType.SELECT: Qt.ArrowCursor,
    ToolType.RECTANGLE: Qt.CrossCursor,
    ToolType.POLYGON: Qt.CrossCursor,
    ToolType.COMPONENT: Qt.CrossCursor,
    ToolType.SEGMENT: Qt.CrossCursor,
    ToolType.MEASURE: Qt.CrossCursor,
}


class DrawingOverlay(QWidget):
    """Transparent overlay widget for drawing on top of PDF"""
    
    # Signals
    element_created = Signal(dict)            # New drawing element created
    coordinates_clicked = Signal(float, float)  # Raw coordinates clicked
    measurement_taken = Signal(float, str)    # Measurement in real units
    element_double_clicked = Signal(dict)     # Emitted on double-click of an element
    space_clicked = Signal(dict)              # Emitted when a saved space is clicked
    element_hovered = Signal(object, str)     # Emitted when hovering over an element (id, type)
    element_unhovered = Signal()              # Emitted when leaving an element
    point_pick_cancelled = Signal()           # Escape pressed while waiting for pick_point()
    placement_blocked = Signal(dict)          # Emitted when placement is blocked (duplicate near visible path)

    # Silencer placement mode signals
    silencer_position_changed = Signal(dict)  # Emitted during drag (debounced) with position data
    silencer_placement_finished = Signal(dict)  # Emitted on release with final position
    silencer_placement_cancelled = Signal()   # Emitted on Esc or mode exit without save
    
    def __init__(self, parent=None):
        super().__init__(parent)
        
        # Make overlay transparent
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self.setStyleSheet("background-color: transparent;")
        # Receive mouse moves without a button held (hover previews) and
        # keyboard focus on click (Escape to cancel)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        
        # Managers
        self.tool_manager = DrawingToolManager()
        self.scale_manager = ScaleManager()
        self.tool_manager.set_scale_manager(self.scale_manager)
        # Hover bookkeeping
        self._last_hover_key = None
        self._snap_lists_page = None
        # While set, the next left click is reported here instead of to the tool
        self._point_pick_callback = None

        # Zoom/base caches
        self._current_zoom_factor = 1.0
        self._base_rectangles: list[dict] = []
        self._base_polygons: list[dict] = []
        self._base_components: list[dict] = []
        self._base_segments: list[dict] = []
        self._base_measurements: list[dict] = []
        self._base_dirty = True
        
        # Elements
        self.rectangles: list[dict] = []
        self.polygons: list[dict] = []
        self.components: list[dict] = []
        self.segments: list[dict] = []
        self.measurements: list[dict] = []
        self.noise_source_markers: list[dict] = []
        self.visible_paths: dict[int, bool] = {}
        self.hidden_paths: set[int] = set()  # Paths explicitly hidden by user
        self.path_element_mapping: dict[int, dict] = {}
        
        # Protection flag to prevent clearing during save operations
        self._clearing_disabled = False
        
        # UI state
        self.show_measurements = True
        self.show_grid = False
        self.path_only_mode = False
        self._highlighted_path_id: Optional[int] = None
        
        # Page tracking for multi-page PDF support
        self.current_page = 1
        self._warned_pageless = set()  # ids of page-less elements already reported
        
        # Element highlighting for analysis panel integration
        self._highlighted_element_id: Optional[object] = None
        self._highlighted_element_type: Optional[str] = None
        self._selected_analysis_element_id: Optional[object] = None
        self._selected_analysis_element_type: Optional[str] = None

        # Selection/drag state
        self._selection_rect: Optional[QRect] = None
        self._selected_components: list[dict] = []
        self._selected_segments: list[dict] = []
        self._drag_active = False
        self._drag_last_point: Optional[QPoint] = None
        # {'type': 'segment'|'component', 'ref': dict, 'endpoint': 'start'|'end'|None}
        self._hit_target: Optional[dict] = None
        self._select_modifiers = Qt.NoModifier
        # Snapping threshold in pixels
        self._snap_threshold_px: int = 20

        # Silencer placement mode state
        self._silencer_placement_mode = False
        self._silencer_placement_data: Optional[dict] = None  # Silencer component dict
        self._silencer_locked_path_id: Optional[int] = None   # Path ID being edited
        self._silencer_drag_position = 0.0                     # Current position (0.0-1.0)
        self._silencer_snapped_elbow_id: Optional[int] = None  # Snapped elbow component ID
        self._silencer_original_position: Optional[float] = None  # For revert on cancel
        self._silencer_original_elbow_id: Optional[int] = None    # For elbow revert
        self._silencer_recalc_timer = None                     # QTimer for 150ms debounce
        self._silencer_is_elbow_type = False                   # True if elbow silencer

        # Element ID counter for unique identification
        self._element_id_counter: int = 0
        
        # Connect signals
        self.tool_manager.element_created.connect(self.handle_element_created)
    
    def _generate_element_id(self) -> str:
        """Generate a unique element ID for components and segments."""
        self._element_id_counter += 1
        return f"elem_{self._element_id_counter}"
        
    def set_scale_manager(self, scale_manager):
        self.scale_manager = scale_manager
        self.tool_manager.set_scale_manager(scale_manager)
        
    def set_tool(self, tool_type):
        self.tool_manager.set_tool(tool_type)
        self._point_pick_callback = None
        if tool_type in (ToolType.SEGMENT, ToolType.COMPONENT):
            self.update_segment_tool_components()
        if tool_type == ToolType.COMPONENT:
            self.setup_component_tool_duplicate_checker()
        if tool_type != ToolType.SELECT:
            self._clear_selection()
        self.setCursor(_TOOL_CURSORS.get(tool_type, Qt.ArrowCursor))
        self.update()
        
    def pick_point(self, callback):
        """Send the next left click to ``callback(x, y)`` instead of the tool.

        Pass None to stop. Choosing a tool or pressing Escape also stops it.
        """
        self._point_pick_callback = callback
        self.tool_manager.hover_tool(None)
        self.setCursor(Qt.PointingHandCursor if callback else
                       _TOOL_CURSORS.get(self.tool_manager.current_tool_type, Qt.ArrowCursor))
        self.update()

    def set_component_type(self, component_type):
        self.tool_manager.set_component_type(component_type)
    
    def update_segment_tool_components(self):
        """Provide the components/segments the user can actually see to the
        snapping logic, so ducts never snap to elements on another page or in
        a hidden path."""
        self.tool_manager.set_available_components(
            [c for c in self.components if self._is_component_drawn(c)])
        self.tool_manager.set_available_segments(
            [sg for sg in self.segments if self._is_segment_drawn(sg)])
        self._snap_lists_page = self.current_page

    def _on_current_page(self, element) -> bool:
        """True when the element belongs to the page being viewed.

        Fails closed: an element with no page is hidden rather than drawn on
        every page. Every way into the overlay stamps a page, so a page-less
        element means a bug upstream; it is reported once so it can be found.
        """
        page = element.get('page_number')
        if page is None:
            key = id(element)
            if key not in self._warned_pageless:
                self._warned_pageless.add(key)
                logger.warning("Hiding overlay %s with no page_number (db ids: comp=%s, seg=%s, path=%s)", element.get('type', 'element'), element.get('db_component_id'), element.get('db_segment_id'), element.get('hvac_path_id'))
            return False
        return page == self.current_page

    def _stamp_page(self, elements) -> None:
        """Give page-less elements the page being viewed. Use only for elements
        that were created on, or loaded for, the current page."""
        for el in elements:
            if isinstance(el, dict) and el.get('page_number') is None:
                el['page_number'] = self.current_page

    def _is_component_drawn(self, comp) -> bool:
        """True when draw_components would draw this component."""
        if not self._on_current_page(comp):
            return False
        if self.path_only_mode:
            return self._is_component_in_visible_path(comp)
        if self.hidden_paths:
            # Hide only components explicitly registered to a hidden path;
            # new, unregistered ones always render even if near one.
            path_id = comp.get('hvac_path_id') or comp.get('db_path_id')
            return not (path_id and path_id in self.hidden_paths)
        return True

    def _is_segment_drawn(self, seg) -> bool:
        """True when draw_segments would draw this segment."""
        if not self._on_current_page(seg):
            return False
        if self.path_only_mode:
            return self._is_segment_in_visible_path(seg)
        if self.hidden_paths:
            # Same rule as components: explicit path registration only
            path_id = seg.get('hvac_path_id') or seg.get('db_path_id')
            return not (path_id and path_id in self.hidden_paths)
        return True

    
    def setup_component_tool_duplicate_checker(self):
        """Set up the component tool with duplicate detection callback.
        
        This enables real-time visual feedback (red/yellow preview) when the user
        hovers over locations near existing components.
        """
        try:
            if hasattr(self.tool_manager, 'tools'):
                from drawing.drawing_tools import ToolType
                if ToolType.COMPONENT in self.tool_manager.tools:
                    comp_tool = self.tool_manager.tools[ToolType.COMPONENT]
                    comp_tool.set_duplicate_checker(
                        self.check_component_placement_status,
                        self.current_page
                    )
        except Exception as e:
            logger.warning("Error setting up component tool duplicate checker: %s", e)

    def set_zoom_factor(self, zoom_factor: float):
        """Recompute on-screen coordinates from base geometry at given zoom."""
        try:
            if zoom_factor <= 0:
                return
            z = zoom_factor

            # Build base caches when dirty/empty
            if self._base_dirty or not (self._base_rectangles or self._base_polygons or self._base_components or self._base_segments or self._base_measurements):
                cur_z = self._current_zoom_factor or 1.0
                self._base_rectangles = []
                self._base_polygons = []
                self._base_components = []
                self._base_segments = []
                self._base_measurements = []

                # Rectangles - FIX: Use round() instead of int() to minimize cumulative truncation drift
                for r in self.rectangles:
                    b = r.get('bounds')
                    if isinstance(b, dict):
                        base_bounds = {
                            'x': round(b.get('x', 0) / cur_z),
                            'y': round(b.get('y', 0) / cur_z),
                            'width': round(b.get('width', 0) / cur_z),
                            'height': round(b.get('height', 0) / cur_z),
                        }
                    elif isinstance(b, QRect):
                        base_bounds = {
                            'x': round(b.x() / cur_z),
                            'y': round(b.y() / cur_z),
                            'width': round(b.width() / cur_z),
                            'height': round(b.height() / cur_z),
                        }
                    else:
                        base_bounds = None

                    self._base_rectangles.append({
                        **r,
                        'x': round(r.get('x', 0) / cur_z),
                        'y': round(r.get('y', 0) / cur_z),
                        'width': round(r.get('width', 0) / cur_z),
                        'height': round(r.get('height', 0) / cur_z),
                        'bounds': base_bounds or r.get('bounds')
                    })

                # Components - use saved_zoom if available, else cur_z
                for c in self.components:
                    elem_z = c.get('saved_zoom') or cur_z
                    if elem_z <= 0:
                        elem_z = 1.0  # Prevent division by zero or negative
                    bc = c.copy()
                    # FIX: Use round() instead of int() to minimize cumulative truncation drift
                    bc['x'] = round(c.get('x', 0) / elem_z)
                    bc['y'] = round(c.get('y', 0) / elem_z)
                    if isinstance(c.get('position'), dict):
                        bc['position'] = {
                            'x': round(c['position'].get('x', 0) / elem_z),
                            'y': round(c['position'].get('y', 0) / elem_z),
                        }
                    self._base_components.append(bc)

                # Segments - use saved_zoom if available, else cur_z
                for s in self.segments:
                    elem_z = s.get('saved_zoom') or cur_z
                    bs = s.copy()
                    # FIX: Use round() instead of int() to minimize cumulative truncation drift
                    bs['start_x'] = round(s.get('start_x', 0) / elem_z)
                    bs['start_y'] = round(s.get('start_y', 0) / elem_z)
                    bs['end_x'] = round(s.get('end_x', 0) / elem_z)
                    bs['end_y'] = round(s.get('end_y', 0) / elem_z)
                    lp = s.get('length_pixels', None)
                    bs['length_pixels'] = (lp if lp is not None else 0) / elem_z
                    self._base_segments.append(bs)

                # Measurements - FIX: Use round() instead of int() to minimize cumulative truncation drift
                for m in self.measurements:
                    bm = m.copy()
                    bm['start_x'] = round(m.get('start_x', 0) / cur_z)
                    bm['start_y'] = round(m.get('start_y', 0) / cur_z)
                    bm['end_x'] = round(m.get('end_x', 0) / cur_z)
                    bm['end_y'] = round(m.get('end_y', 0) / cur_z)
                    lp = m.get('length_pixels', None)
                    bm['length_pixels'] = (lp if lp is not None else 0) / cur_z
                    self._base_measurements.append(bm)

                # Polygons - FIX: Use round() instead of int() to minimize cumulative truncation drift
                for poly in self.polygons:
                    bp = poly.copy()
                    pts = []
                    for p in poly.get('points', []) or []:
                        pts.append({'x': round(p.get('x', 0) / cur_z), 'y': round(p.get('y', 0) / cur_z)})
                    bp['points'] = pts
                    b = poly.get('bounds')
                    if isinstance(b, dict):
                        bp['bounds'] = {
                            'x': round(b.get('x', 0) / cur_z),
                            'y': round(b.get('y', 0) / cur_z),
                            'width': round(b.get('width', 0) / cur_z),
                            'height': round(b.get('height', 0) / cur_z),
                        }
                    self._base_polygons.append(bp)

            # Helper distance
            def _len_px(x1, y1, x2, y2) -> float:
                dx, dy = x2 - x1, y2 - y1
                return (dx * dx + dy * dy) ** 0.5

            # Project base → current - FIX: Use round() instead of int() to minimize cumulative truncation drift
            for i, br in enumerate(self._base_rectangles):
                if i < len(self.rectangles):
                    r = self.rectangles[i]
                    r['x'] = round(br.get('x', 0) * z)
                    r['y'] = round(br.get('y', 0) * z)
                    r['width'] = round(br.get('width', 0) * z)
                    r['height'] = round(br.get('height', 0) * z)
                    b = br.get('bounds')
                    if isinstance(b, dict):
                        from PySide6.QtCore import QRect as _QRect
                        r['bounds'] = _QRect(
                            round(b.get('x', 0) * z),
                            round(b.get('y', 0) * z),
                            round(b.get('width', 0) * z),
                            round(b.get('height', 0) * z),
                        )

            for i, bc in enumerate(self._base_components):
                if i < len(self.components):
                    c = self.components[i]
                    # Use round() instead of int() to minimize cumulative truncation drift
                    c['x'] = round(bc.get('x', 0) * z)
                    c['y'] = round(bc.get('y', 0) * z)
                    # Update saved_zoom to match current zoom after scaling
                    # This ensures base cache rebuilds use correct divisor
                    c['saved_zoom'] = z
                    if isinstance(c.get('position'), dict) and isinstance(bc.get('position'), dict):
                        c['position']['x'] = round(bc['position'].get('x', 0) * z)
                        c['position']['y'] = round(bc['position'].get('y', 0) * z)

            for i, bs in enumerate(self._base_segments):
                if i < len(self.segments):
                    s = self.segments[i]
                    # FIX: Use round() instead of int() to minimize cumulative truncation drift
                    s['start_x'] = round(bs.get('start_x', 0) * z)
                    s['start_y'] = round(bs.get('start_y', 0) * z)
                    s['end_x'] = round(bs.get('end_x', 0) * z)
                    s['end_y'] = round(bs.get('end_y', 0) * z)
                    # FIX H4: Update saved_zoom to match current zoom after scaling
                    s['saved_zoom'] = z
                    lp = _len_px(s['start_x'], s['start_y'], s['end_x'], s['end_y'])
                    s['length_pixels'] = lp
                    try:
                        lr = self.scale_manager.pixels_to_real(lp)
                        s['length_real'] = lr
                        s['length_formatted'] = self.scale_manager.format_distance(lr)
                    except Exception:
                        pass

            for i, bm in enumerate(self._base_measurements):
                if i < len(self.measurements):
                    m = self.measurements[i]
                    # FIX: Use round() instead of int() to minimize cumulative truncation drift
                    m['start_x'] = round(bm.get('start_x', 0) * z)
                    m['start_y'] = round(bm.get('start_y', 0) * z)
                    m['end_x'] = round(bm.get('end_x', 0) * z)
                    m['end_y'] = round(bm.get('end_y', 0) * z)
                    # FIX H4: Update saved_zoom to match current zoom after scaling
                    m['saved_zoom'] = z
                    lp = _len_px(m['start_x'], m['start_y'], m['end_x'], m['end_y'])
                    m['length_pixels'] = lp
                    try:
                        lr = self.scale_manager.pixels_to_real(lp)
                        m['length_real'] = lr
                        m['length_formatted'] = self.scale_manager.format_distance(lr)
                    except Exception:
                        pass

            # Polygons - FIX: Use round() instead of int() to minimize cumulative truncation drift
            for i, bp in enumerate(self._base_polygons):
                if i < len(self.polygons):
                    p = self.polygons[i]
                    b = bp.get('bounds')
                    if isinstance(b, dict):
                        from PySide6.QtCore import QRect as _QRect
                        p['bounds'] = _QRect(
                            round(b.get('x', 0) * z),
                            round(b.get('y', 0) * z),
                            round(b.get('width', 0) * z),
                            round(b.get('height', 0) * z),
                        )
                    scaled_pts = []
                    for pt in bp.get('points', []) or []:
                        scaled_pts.append({'x': round(pt.get('x', 0) * z), 'y': round(pt.get('y', 0) * z)})
                    p['points'] = scaled_pts

            self._current_zoom_factor = zoom_factor
            # Pass zoom factor to tools for coordinate tracking (e.g., ComponentTool saved_zoom)
            if hasattr(self, 'tool_manager') and self.tool_manager:
                self.tool_manager.set_zoom_factor(zoom_factor)
            self.update_segment_tool_components()
            self.update()
        except Exception as e:
            logger.warning("set_zoom_factor error: %s", e)
    
    def compute_path_bounding_rect(self, path_id: int):
        try:
            mapping = self.path_element_mapping.get(path_id)
            if not mapping:
                return None
            xs, ys, xe, ye = [], [], [], []
            for comp in mapping.get('components', []):
                xs.append(int(comp.get('x', 0)))
                ys.append(int(comp.get('y', 0)))
            for seg in mapping.get('segments', []):
                xs.append(int(seg.get('start_x', 0)))
                ys.append(int(seg.get('start_y', 0)))
                xe.append(int(seg.get('end_x', 0)))
                ye.append(int(seg.get('end_y', 0)))
            all_x = xs + xe
            all_y = ys + ye
            if not all_x or not all_y:
                return None
            min_x, max_x = min(all_x), max(all_x)
            min_y, max_y = min(all_y), max(all_y)
            from PySide6.QtCore import QRect as _QRect
            return _QRect(min_x, min_y, max(1, max_x - min_x), max(1, max_y - min_y))
        except Exception:
            return None
    
    def set_highlighted_path(self, path_id: Optional[int]) -> None:
        self._highlighted_path_id = path_id
        self.update()
    
    # ---------------------- Element Highlighting (Analysis Panel) ----------------------
    
    def set_highlighted_element(self, element_id: object, element_type: str) -> None:
        """Highlight a specific element for analysis panel integration.
        
        Args:
            element_id: The database ID of the element (can be int or None)
            element_type: Type of element ('segment', 'component', 'source', 'receiver', etc.)
        """
        self._highlighted_element_id = element_id
        self._highlighted_element_type = element_type
        self.update()
    
    def clear_highlighted_element(self) -> None:
        """Clear the highlighted element."""
        self._highlighted_element_id = None
        self._highlighted_element_type = None
        self.update()
    
    def set_selected_element(self, element_id: object, element_type: str) -> None:
        """Select a specific element for analysis panel integration.
        
        Args:
            element_id: The database ID of the element
            element_type: Type of element
        """
        self._selected_analysis_element_id = element_id
        self._selected_analysis_element_type = element_type
        self.update()
    
    def clear_selected_element(self) -> None:
        """Clear the selected analysis element."""
        self._selected_analysis_element_id = None
        self._selected_analysis_element_type = None
        self.update()
    
    def _is_element_highlighted(self, element: dict, element_type: str) -> bool:
        """Check if an element should be drawn with highlight styling."""
        if self._highlighted_element_id is None:
            return False
        
        # Get element ID (could be 'id', 'db_id', or other)
        elem_id = element.get('id') or element.get('db_id')
        if elem_id is None:
            return False
        
        return elem_id == self._highlighted_element_id
    
    def _is_element_selected(self, element: dict, element_type: str) -> bool:
        """Check if an element should be drawn with selection styling."""
        if self._selected_analysis_element_id is None:
            return False
        
        elem_id = element.get('id') or element.get('db_id')
        if elem_id is None:
            return False
        
        return elem_id == self._selected_analysis_element_id
        
    # ---------------------- Mouse/keyboard events ----------------------
    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            point = QPoint(event.x(), event.y())
            self.setFocus(Qt.MouseFocusReason)
            self.tool_manager.hover_tool(None)

            # Intercept for silencer placement mode
            if self._silencer_placement_mode:
                self._handle_silencer_press(point)
                self.update()
                return

            if self._point_pick_callback is not None:
                callback = self._point_pick_callback
                self.pick_point(None)
                # Deferred: the callback may open a dialog, and Qt should finish
                # delivering this click first
                QTimer.singleShot(0, lambda: callback(point.x(), point.y()))
                return

            if self.tool_manager.current_tool_type in (ToolType.SEGMENT, ToolType.COMPONENT):
                # Element visibility/page may have changed since the tool was armed
                self.update_segment_tool_components()
            self.coordinates_clicked.emit(event.x(), event.y())

            # Check for space click first when in SELECT mode
            if self.tool_manager.current_tool_type == ToolType.SELECT:
                space_hit = self._hit_test_space(point)
                if space_hit:
                    # Emit signal for space selection
                    self.space_clicked.emit(space_hit['data'])
                    self.update()
                    return
                
                self._select_modifiers = event.modifiers()
                self._handle_select_press(point)
            else:
                if self.tool_manager.current_tool_type == ToolType.POLYGON:
                    tool = self.tool_manager.get_current_tool()
                    if not getattr(tool, 'active', False) or not getattr(tool, 'vertices', []):
                        self.tool_manager.start_tool(point)
                    else:
                        try:
                            tool.add_vertex(point)
                        except Exception:
                            pass
                else:
                    self.tool_manager.start_tool(point)
            self.update()
            
    def mouseMoveEvent(self, event):
        point = QPoint(event.x(), event.y())

        # Intercept for silencer placement mode
        if self._silencer_placement_mode:
            if event.buttons() & Qt.LeftButton:
                self._handle_silencer_drag(point)
            self.update()
            return

        if self._point_pick_callback is not None:
            return

        tool_type = self.tool_manager.current_tool_type

        if event.buttons() & Qt.LeftButton:
            if tool_type == ToolType.SELECT:
                self._handle_select_move(point)
            else:
                self.tool_manager.update_tool(point)
            self.update()
            return

        # ---- No button held: hover feedback ----
        hovered = self._handle_hover_detection(point)
        tool = self.tool_manager.get_current_tool()

        if tool_type == ToolType.SELECT:
            self.setCursor(Qt.OpenHandCursor if hovered else Qt.ArrowCursor)
            return

        if tool_type == ToolType.SEGMENT and self._snap_lists_page != self.current_page:
            self.update_segment_tool_components()

        if tool_type == ToolType.POLYGON and getattr(tool, 'active', False):
            # Rubber-band edge to the cursor between vertex clicks
            self.tool_manager.update_tool(point)

        self.tool_manager.hover_tool(point)
        if tool_type == ToolType.SEGMENT:
            on_target = getattr(tool, 'hover_target', None) is not None
            self.setCursor(Qt.PointingHandCursor if on_target else Qt.CrossCursor)
        if tool_type in (ToolType.COMPONENT, ToolType.SEGMENT) or getattr(tool, 'active', False):
            # Only these tools draw anything while idle; skip repaints otherwise
            self.update()

    def leaveEvent(self, event):
        """Drop hover previews when the cursor leaves the drawing."""
        self.tool_manager.hover_tool(None)
        if self._last_hover_key is not None:
            self._last_hover_key = None
            self.element_unhovered.emit()
        self.update()
        super().leaveEvent(event)
    
    def _handle_hover_detection(self, point: QPoint) -> bool:
        """Detect which element is being hovered and emit signals for the
        analysis panel (only when the hovered element changes).

        Returns True when the cursor is over any component or segment.
        """
        key = None
        over_element = False
        comp = self._hit_test_component(point)
        if comp is not None and isinstance(comp, dict):
            over_element = True
            elem_id = comp.get('id') or comp.get('db_id')
            if elem_id:
                key = (elem_id, 'component')
        else:
            hit = self._hit_test_segment(point)
            if hit is not None:
                over_element = True
                seg = hit.get('segment')
                if isinstance(seg, dict):
                    elem_id = seg.get('id') or seg.get('db_id')
                    if elem_id:
                        key = (elem_id, 'segment')

        if key != self._last_hover_key:
            self._last_hover_key = key
            if key is None:
                self.element_unhovered.emit()
            else:
                self.element_hovered.emit(*key)
        return over_element
            
    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            point = QPoint(event.x(), event.y())

            # Intercept for silencer placement mode
            if self._silencer_placement_mode:
                self._handle_silencer_release(point)
                self.update()
                return

            if self.tool_manager.current_tool_type == ToolType.SELECT:
                self._handle_select_release(point)
                self._select_modifiers = Qt.NoModifier
            elif self.tool_manager.current_tool_type == ToolType.POLYGON:
                # Do not finish polygon on simple release
                pass
            else:
                self.tool_manager.finish_tool(point)
            if self.tool_manager.current_tool_type != ToolType.POLYGON:
                self.tool_manager.cancel_tool()
            self.update()

    def mouseDoubleClickEvent(self, event):
        try:
            if event.button() == Qt.LeftButton:
                point = QPoint(event.x(), event.y())
                if self.tool_manager.current_tool_type == ToolType.POLYGON:
                    self.tool_manager.finish_tool(point)
                    self.tool_manager.cancel_tool()
                    return
                # Prefer component first; if none, then segment
                comp = self._hit_test_component(point)
                if comp is not None and isinstance(comp, dict):
                    comp.setdefault('type', 'component')
                    self.element_double_clicked.emit(comp)
                    return
                hit = self._hit_test_segment(point)
                if hit is not None:
                    seg = hit.get('segment')
                    if isinstance(seg, dict):
                        seg.setdefault('type', 'segment')
                        self.element_double_clicked.emit(seg)
                        return
        finally:
            super().mouseDoubleClickEvent(event)
            
    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            # Intercept for silencer placement mode
            if self._silencer_placement_mode:
                self.exit_silencer_placement_mode(save=False)
                self.update()
                return

            if self._point_pick_callback is not None:
                self.pick_point(None)
                self.point_pick_cancelled.emit()
                return

            self.tool_manager.cancel_tool()
            if self.tool_manager.current_tool_type == ToolType.SELECT:
                self._clear_selection()
            self.update()
            return
        super().keyPressEvent(event)
            
    # ---------------------- Element lifecycle ----------------------
    def _warn_if_scale_uncalibrated(self):
        """Warn when the scale_ratio is still a default/placeholder value.

        A scale_ratio of 1.0 (raw default) or the architectural-scale placeholder
        of 10.0 means no real calibration has been performed.  Areas calculated
        against these values will be wildly inaccurate.
        """
        ratio = getattr(self.scale_manager, 'scale_ratio', 1.0)
        needs_cal = getattr(self.scale_manager, '_needs_calibration', False)
        if needs_cal or ratio in (1.0, 10.0):
            logger.warning("scale_ratio=%s is a placeholder (_needs_calibration=%s). Areas calculated now will be inaccurate until the drawing scale is properly calibrated via the Scale dialog.", ratio, needs_cal)

    def handle_element_created(self, element_data):
        element_type = element_data.get('type')
        if element_type == 'rectangle':
            self._warn_if_scale_uncalibrated()
            width_real = self.scale_manager.pixels_to_real(element_data['width'])
            height_real = self.scale_manager.pixels_to_real(element_data['height'])
            area_real = width_real * height_real
            element_data.update({
                'width_real': width_real,
                'height_real': height_real,
                'area_real': area_real,
                'area_formatted': self.scale_manager.format_area(area_real)
            })
            self.rectangles.append(element_data)
            self._base_dirty = True

        elif element_type == 'polygon':
            self._warn_if_scale_uncalibrated()
            try:
                from calculations.geometry import compute_polygon_metrics
                points = element_data.get('points') or []
                scale_ratio = getattr(self.scale_manager, 'scale_ratio', 1.0)
                metrics = compute_polygon_metrics(points, scale_ratio)
                area_real = metrics.get('area_real', 0.0)
                perim_real = metrics.get('perimeter_real', 0.0)
                element_data.update({
                    'area_real': area_real,
                    'perimeter_real': perim_real,
                    'area_formatted': self.scale_manager.format_area(area_real),
                    'saved_zoom': self._current_zoom_factor
                })
            except Exception as e:
                logger.warning("Polygon metrics error: %s", e)
            self.polygons.append(element_data)
            self._base_dirty = True
            
        elif element_type == 'component':
            # ===== PLACEMENT VALIDATION: Check for duplicates near visible/hidden paths =====
            x = element_data.get('x', 0)
            y = element_data.get('y', 0)
            comp_type = element_data.get('component_type', '')
            current_page = element_data.get('page_number', self.current_page)
            
            placement_status = self.check_component_placement_status(x, y, comp_type, current_page)
            
            if placement_status['near_visible']:
                # BLOCK placement - too close to component in visible path
                logger.debug("DEBUG: BLOCKED component placement at (%s, %s) - too close to visible path component", x, y)
                self.placement_blocked.emit({
                    'type': 'component',
                    'reason': 'near_visible_path',
                    'component_type': comp_type,
                    'location': (x, y),
                    'existing_component': placement_status['existing_component'],
                    'path_id': placement_status['path_id']
                })
                return  # Don't add component to list
            
            if placement_status['near_hidden']:
                # ALLOW placement but mark for potential future linking
                logger.debug("DEBUG: ALLOWED component at (%s, %s) - near hidden path component (marked for linking)", x, y)
                element_data['_near_hidden_path_id'] = placement_status['path_id']
                existing_comp = placement_status['existing_component']
                if existing_comp:
                    element_data['_near_hidden_comp_id'] = existing_comp.get('db_component_id') or existing_comp.get('hvac_component_id')
            # ===== END PLACEMENT VALIDATION =====
            
            # Assign unique element ID if not already present
            if '_element_id' not in element_data:
                element_data['_element_id'] = self._generate_element_id()
            # Assign page_number for multi-page PDF support (also when the
            # key is present but None, which used to slip through)
            if element_data.get('page_number') is None:
                element_data['page_number'] = self.current_page
            # Ensure saved_zoom is set for coordinate normalization during path matching
            if 'saved_zoom' not in element_data or element_data.get('saved_zoom') is None:
                element_data['saved_zoom'] = self._current_zoom_factor
            self.components.append(element_data)
            self.update_segment_tool_components()
            try:
                self.attach_component_to_nearby_segments(element_data, threshold_px=20)
            except Exception as e:
                logger.warning("attach_component_to_nearby_segments error: %s", e)
            self._base_dirty = True
            logger.debug("DEBUG: Created component with ID %s at (%s, %s)", element_data['_element_id'], element_data.get('x'), element_data.get('y'))
            
        elif element_type == 'segment':
            # Assign unique element ID if not already present
            if '_element_id' not in element_data:
                element_data['_element_id'] = self._generate_element_id()
            # Assign page_number for multi-page PDF support (also when the
            # key is present but None, which used to slip through)
            if element_data.get('page_number') is None:
                element_data['page_number'] = self.current_page

            # Capture stable endpoint identifiers for robust relinking after reload.
            try:
                from_comp = element_data.get('from_component')
                if isinstance(from_comp, dict):
                    element_data.setdefault('from_element_id', from_comp.get('_element_id'))
                    element_data.setdefault('from_db_component_id', from_comp.get('db_component_id') or from_comp.get('hvac_component_id'))
                to_comp = element_data.get('to_component')
                if isinstance(to_comp, dict):
                    element_data.setdefault('to_element_id', to_comp.get('_element_id'))
                    element_data.setdefault('to_db_component_id', to_comp.get('db_component_id') or to_comp.get('hvac_component_id'))
            except Exception:
                pass

            length_pixels = element_data.get('length_pixels', 0)
            try:
                length_real = self.scale_manager.pixels_to_real(length_pixels)
                element_data['length_real'] = length_real
                element_data['length_formatted'] = self.scale_manager.format_distance(length_real)
            except Exception:
                pass
            self.segments.append(element_data)
            self._base_dirty = True
            logger.debug("DEBUG: Created segment with ID %s from (%s, %s) to (%s, %s)", element_data['_element_id'], element_data.get('start_x'), element_data.get('start_y'), element_data.get('end_x'), element_data.get('end_y'))
            
        elif element_type == 'measurement':
            length_pixels = element_data.get('length_pixels', 0)
            try:
                length_real = self.scale_manager.pixels_to_real(length_pixels)
                element_data['length_real'] = length_real
                element_data['length_formatted'] = self.scale_manager.format_distance(length_real)
            except Exception:
                length_real = 0
            self.measurements.append(element_data)
            try:
                self.measurement_taken.emit(length_real, self.scale_manager.format_distance(length_real))
            except Exception:
                pass
            
        self.element_created.emit(element_data)
        self.update()
        
    # ---------------------- Painting ----------------------
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        try:
            self.draw_rectangles(painter)
            self.draw_polygons(painter)
            # Ducts first so component glyphs and labels sit on top of them
            self.draw_segments(painter)
            self.draw_components(painter)
            self._draw_noise_source_markers(painter)
            if self.show_measurements:
                self.draw_measurements(painter)
            if self.show_grid:
                self.draw_grid(painter)
            # Draw silencer placement mode elements
            if self._silencer_placement_mode:
                self._draw_silencer_placement(painter)
                self._draw_silencer_status(painter)
            current_tool = self.tool_manager.get_current_tool()
            if current_tool and current_tool.active:
                current_tool.draw_preview(painter)
            elif current_tool:
                current_tool.draw_hover(painter)
            self._draw_selection(painter)
            if self._highlighted_path_id is not None and self._highlighted_path_id in self.path_element_mapping:
                try:
                    mapping = self.path_element_mapping[self._highlighted_path_id]
                    pen = QPen(QColor(255, 215, 0))
                    pen.setWidth(3)
                    painter.setPen(pen)
                    for seg in mapping.get('segments', []):
                        if not self._on_current_page(seg):
                            continue
                        painter.drawLine(int(seg.get('start_x', 0)), int(seg.get('start_y', 0)), int(seg.get('end_x', 0)), int(seg.get('end_y', 0)))
                    # Do not draw components here to avoid intercepting double-click hit tests visually
                except Exception:
                    pass
        except Exception as e:
            logger.error("Error drawing overlay: %s", e)
            
    def draw_rectangles(self, painter):
        for rect_data in self.rectangles:
            bounds = rect_data['bounds']
            if isinstance(bounds, dict):
                rect = QRect(bounds['x'], bounds['y'], bounds['width'], bounds['height'])
            else:
                rect = bounds
            is_space = rect_data.get('converted_to_space', False)
            if is_space:
                pen = QPen(QColor(34, 139, 34), 3, Qt.SolidLine)
                brush = QBrush(QColor(34, 139, 34, 40))
            else:
                pen = QPen(QColor(0, 120, 215), 2, Qt.SolidLine)
                brush = QBrush(QColor(0, 120, 215, 30))
            painter.setPen(pen)
            painter.setBrush(brush)
            painter.drawRect(rect)
            center_x = rect.center().x()
            center_y = rect.center().y()
            if is_space:
                space_name = rect_data.get('space_name', 'Space')
                area_text = rect_data.get('area_formatted', f"{rect_data.get('area_real', 0):.0f} sf")
                painter.setPen(QPen(Qt.black))
                painter.setFont(QFont("Arial", 9, QFont.Bold))
                painter.drawText(center_x - 40, center_y - 8, space_name)
                painter.setFont(QFont("Arial", 8))
                painter.drawText(center_x - 30, center_y + 8, area_text)

    def draw_polygons(self, painter):
        from PySide6.QtGui import QPolygon
        for poly in self.polygons:
            pts = poly.get('points') or []
            if len(pts) < 3:
                continue
            qpts = [QPoint(int(p.get('x', 0)), int(p.get('y', 0))) for p in pts]
            polygon = QPolygon(qpts)
            is_space = poly.get('converted_to_space', False)
            if is_space:
                pen = QPen(QColor(34, 139, 34), 3, Qt.SolidLine)
                brush = QBrush(QColor(34, 139, 34, 40))
            else:
                pen = QPen(QColor(0, 120, 215), 2, Qt.SolidLine)
                brush = QBrush(QColor(0, 120, 215, 30))
            painter.setPen(pen)
            painter.setBrush(brush)
            painter.drawPolygon(polygon)
            try:
                cx = sum(p.x() for p in polygon) // polygon.count()
                cy = sum(p.y() for p in polygon) // polygon.count()
            except Exception:
                b = poly.get('bounds')
                if isinstance(b, QRect):
                    cx, cy = b.center().x(), b.center().y()
                else:
                    cx, cy = qpts[0].x(), qpts[0].y()
            area_text = poly.get('area_formatted', f"{int(poly.get('area_real', 0) or 0)} sf")
            if is_space:
                space_name = poly.get('space_name', 'Space')
                painter.setPen(QPen(Qt.black))
                painter.setFont(QFont("Arial", 9, QFont.Bold))
                painter.drawText(cx - 40, cy - 8, space_name)
                painter.setFont(QFont("Arial", 8))
                painter.drawText(cx - 30, cy + 8, area_text)
            else:
                painter.setPen(QPen(Qt.black))
                painter.setFont(QFont("Arial", 8))
                painter.drawText(cx - 30, cy + 8, area_text)
        
    def get_elements_summary(self):
        return {
            'rectangles': len(self.rectangles),
            'polygons': len(self.polygons),
            'components': len(self.components),
            'segments': len(self.segments),
            'measurements': len(self.measurements),
            'total_area': sum(r.get('area_real', 0) for r in self.rectangles) + sum(p.get('area_real', 0) for p in self.polygons),
            'total_duct_length': sum(seg.get('length_real', 0) for seg in self.segments),
        }
    
    def get_elements_data(self):
        for lst in (self.rectangles, self.polygons, self.components, self.segments, self.measurements):
            for item in lst:
                item['saved_zoom'] = self._current_zoom_factor
        for item in self.noise_source_markers:
            item['saved_zoom'] = self._current_zoom_factor
        return {
            'rectangles': self.rectangles.copy(),
            'polygons': self.polygons.copy(),
            'components': self.components.copy(),
            'segments': self.segments.copy(),
            'measurements': self.measurements.copy(),
            'noise_source_markers': [m.copy() for m in self.noise_source_markers],
        }
        
    def load_elements_data(self, data):
        # Reset base caches
        self._base_rectangles = []
        self._base_polygons = []
        self._base_components = []
        self._base_segments = []
        self._base_measurements = []
        
        # Mark base cache as dirty so coordinates are properly recalculated
        # when elements are loaded at a different zoom than they were saved at
        self._base_dirty = True

        # Rectangles
        rectangles = data.get('rectangles', [])
        for rect_data in rectangles:
            bounds = rect_data.get('bounds')
            if isinstance(bounds, dict):
                rect_data['bounds'] = QRect(bounds['x'], bounds['y'], bounds['width'], bounds['height'])
            try:
                z = rect_data.get('saved_zoom') or 1.0
                self._base_rectangles.append({
                    **rect_data,
                    'x': int(rect_data.get('x', 0) / z),
                    'y': int(rect_data.get('y', 0) / z),
                    'width': int(rect_data.get('width', 0) / z),
                    'height': int(rect_data.get('height', 0) / z),
                })
            except Exception:
                pass
        self.rectangles = rectangles

        # Polygons
        self.polygons = data.get('polygons', [])
        try:
            for poly in self.polygons:
                z = poly.get('saved_zoom') or 1.0
                bp = poly.copy()
                pts = []
                for p in poly.get('points', []) or []:
                    pts.append({'x': int(p.get('x', 0) / z), 'y': int(p.get('y', 0) / z)})
                bp['points'] = pts
                b = poly.get('bounds')
                if isinstance(b, dict):
                    bp['bounds'] = {
                        'x': int(b.get('x', 0) / z),
                        'y': int(b.get('y', 0) / z),
                        'width': int(b.get('width', 0) / z),
                        'height': int(b.get('height', 0) / z),
                    }
                self._base_polygons.append(bp)
        except Exception:
            pass

        # Components/segments/measurements
        self.components = data.get('components', [])
        self.segments = data.get('segments', [])
        self.measurements = data.get('measurements', [])
        # Loads are always for the page being viewed
        self._stamp_page(self.components)
        self._stamp_page(self.segments)

        # Ensure components have a usable/stable element id for in-memory linking
        # and relink segment endpoint component references to canonical component dicts.
        try:
            import time
            start_time = time.time()
            logger.debug("\n=== ELEMENT MATCHING DEBUG: Starting Element ID Assignment ===")
            logger.debug("DEBUG: Processing %s components for element ID assignment", len(self.components or []))

            # Assign deterministic element IDs when possible (DB-backed), else generate.
            for i, comp in enumerate(self.components or []):
                if not isinstance(comp, dict):
                    logger.debug("DEBUG: Component %s is not a dict, skipping: %s", i, type(comp))
                    continue

                existing_elem_id = comp.get('_element_id')
                db_id = comp.get('db_component_id') or comp.get('hvac_component_id')
                comp_id = comp.get('id')
                comp_type = comp.get('component_type', 'unknown')
                comp_pos = f"({comp.get('x', 0)}, {comp.get('y', 0)})"

                logger.debug("DEBUG: Component %s [%s] at %s:", i, comp_type, comp_pos)
                logger.debug("  - Existing element_id: %s", existing_elem_id)
                logger.debug("  - DB ID: %s", db_id)
                logger.debug("  - Component ID: %s", comp_id)

                # Ensure saved_zoom is set BEFORE any continue statements
                if 'saved_zoom' not in comp or comp.get('saved_zoom') is None:
                    comp['saved_zoom'] = self._current_zoom_factor
                    logger.debug("  -> ASSIGNED saved_zoom: %s", self._current_zoom_factor)

                if existing_elem_id:
                    logger.debug("  -> SKIPPED element_id: Already has '%s'", existing_elem_id)
                    continue

                if db_id is not None:
                    new_elem_id = f"dbcomp_{db_id}"
                    comp['_element_id'] = new_elem_id
                    logger.debug("  -> ASSIGNED DB-based element_id: '%s'", new_elem_id)
                elif comp_id is not None:
                    new_elem_id = f"de_{comp_id}"
                    comp['_element_id'] = new_elem_id
                    logger.debug("  -> ASSIGNED component-based element_id: '%s'", new_elem_id)
                else:
                    new_elem_id = self._generate_element_id()
                    comp['_element_id'] = new_elem_id
                    logger.debug("  -> ASSIGNED generated element_id: '%s'", new_elem_id)

            # Index components for fast lookup
            logger.debug("\n=== ELEMENT MATCHING DEBUG: Building Component Indexes ===")
            index_by_elem_id: dict[str, dict] = {}
            index_by_db_id: dict[object, dict] = {}

            for i, comp in enumerate(self.components or []):
                if not isinstance(comp, dict):
                    logger.debug("DEBUG: Index - Component %s not dict, skipping", i)
                    continue

                eid = comp.get('_element_id')
                db_id = comp.get('db_component_id') or comp.get('hvac_component_id')
                comp_type = comp.get('component_type', 'unknown')

                if eid:
                    index_by_elem_id[str(eid)] = comp
                    logger.debug("DEBUG: Index - Added to elem_id index: '%s' -> %s", eid, comp_type)

                if db_id is not None:
                    index_by_db_id[db_id] = comp
                    logger.debug("DEBUG: Index - Added to db_id index: '%s' -> %s", db_id, comp_type)

                if not eid and db_id is None:
                    logger.debug("DEBUG: Index - WARNING: Component %s [%s] has no indexable IDs", i, comp_type)

            logger.debug("DEBUG: Index - Built elem_id index with %s entries", len(index_by_elem_id))
            logger.debug("DEBUG: Index - Built db_id index with %s entries", len(index_by_db_id))
            logger.debug("DEBUG: Index - elem_id keys: %s", list(index_by_elem_id.keys()))
            logger.debug("DEBUG: Index - db_id keys: %s", list(index_by_db_id.keys()))

            indexing_time = time.time()
            logger.debug("DEBUG: PERFORMANCE - Element ID assignment and indexing took %.1fms", (indexing_time - start_time) * 1000)

            def _extract_endpoint_ids(seg: dict, key_prefix: str) -> tuple[Optional[str], Optional[object]]:
                """Return (element_id, db_component_id) for endpoint."""
                seg_desc = f"{seg.get('start_x', 0)},{seg.get('start_y', 0)} -> {seg.get('end_x', 0)},{seg.get('end_y', 0)}"
                logger.debug("DEBUG: Extracting %s endpoint IDs for segment [%s]", key_prefix, seg_desc)

                elem_id = seg.get(f"{key_prefix}_element_id")
                db_id = seg.get(f"{key_prefix}_db_component_id")
                logger.debug("  - Direct %s_element_id: %s", key_prefix, elem_id)
                logger.debug("  - Direct %s_db_component_id: %s", key_prefix, db_id)

                # Back-compat: pull from embedded component dict if present
                embedded = seg.get(f"{key_prefix}_component")
                if isinstance(embedded, dict):
                    logger.debug("  - Found embedded %s_component: %s", key_prefix, embedded.get('component_type', 'unknown'))
                    if elem_id is None:
                        elem_id = embedded.get('_element_id')
                        logger.debug("  - Extracted element_id from embedded: %s", elem_id)
                    if db_id is None:
                        db_id = embedded.get('db_component_id') or embedded.get('hvac_component_id')
                        logger.debug("  - Extracted db_id from embedded: %s", db_id)
                else:
                    logger.debug("  - No embedded %s_component found", key_prefix)

                # Normalize element id to string to match index
                elem_id_str = str(elem_id) if elem_id is not None else None
                logger.debug("  -> Final normalized IDs: elem_id='%s', db_id='%s'", elem_id_str, db_id)
                return elem_id_str, db_id

            def _resolve_component_for_endpoint(seg: dict, key_prefix: str) -> Optional[dict]:
                seg_desc = f"{seg.get('start_x', 0)},{seg.get('start_y', 0)} -> {seg.get('end_x', 0)},{seg.get('end_y', 0)}"
                logger.debug("\nDEBUG: Resolving %s endpoint for segment [%s]", key_prefix, seg_desc)

                elem_id_str, db_id = _extract_endpoint_ids(seg, key_prefix)

                # Strategy 1: Element ID lookup
                if elem_id_str and elem_id_str in index_by_elem_id:
                    resolved = index_by_elem_id[elem_id_str]
                    comp_type = resolved.get('component_type', 'unknown')
                    comp_pos = f"({resolved.get('x', 0)}, {resolved.get('y', 0)})"
                    logger.debug("  -> STRATEGY 1 SUCCESS: Element ID lookup '%s' -> %s at %s", elem_id_str, comp_type, comp_pos)
                    return resolved
                elif elem_id_str:
                    logger.debug("  -> STRATEGY 1 FAILED: Element ID '%s' not found in index", elem_id_str)
                else:
                    logger.debug("  -> STRATEGY 1 SKIPPED: No element ID available")

                # Strategy 2: DB ID lookup
                if db_id is not None and db_id in index_by_db_id:
                    resolved = index_by_db_id[db_id]
                    comp_type = resolved.get('component_type', 'unknown')
                    comp_pos = f"({resolved.get('x', 0)}, {resolved.get('y', 0)})"
                    logger.debug("  -> STRATEGY 2 SUCCESS: DB ID lookup '%s' -> %s at %s", db_id, comp_type, comp_pos)
                    return resolved
                elif db_id is not None:
                    logger.debug("  -> STRATEGY 2 FAILED: DB ID '%s' not found in index", db_id)
                else:
                    logger.debug("  -> STRATEGY 2 SKIPPED: No DB ID available")

                # Strategy 3: Coordinate/type matching (last resort)
                embedded = seg.get(f"{key_prefix}_component")
                if isinstance(embedded, dict):
                    emb_type = embedded.get('component_type', 'unknown')
                    emb_pos = f"({embedded.get('x', 0)}, {embedded.get('y', 0)})"
                    logger.debug("  -> STRATEGY 3: Coordinate matching for embedded %s at %s", emb_type, emb_pos)

                    match_attempts = 0
                    for c in (self.components or []):
                        if isinstance(c, dict):
                            match_attempts += 1
                            if self._components_match(c, embedded):
                                comp_type = c.get('component_type', 'unknown')
                                comp_pos = f"({c.get('x', 0)}, {c.get('y', 0)})"
                                logger.debug("    -> STRATEGY 3 SUCCESS: Coordinate match after %s attempts -> %s at %s", match_attempts, comp_type, comp_pos)
                                return c
                    logger.debug("    -> STRATEGY 3 FAILED: No coordinate match after %s attempts", match_attempts)
                else:
                    logger.debug("  -> STRATEGY 3 SKIPPED: No embedded component for coordinate matching")

                logger.debug("  -> ALL STRATEGIES FAILED: No component found for %s endpoint", key_prefix)
                return None

            logger.debug("\n=== ELEMENT MATCHING DEBUG: Processing %s segments ===\n", len(self.segments or []))

            for seg_idx, seg in enumerate(self.segments or []):
                if not isinstance(seg, dict):
                    logger.debug("DEBUG: Segment %s is not a dict, skipping", seg_idx)
                    continue

                seg_desc = f"{seg.get('start_x', 0)},{seg.get('start_y', 0)} -> {seg.get('end_x', 0)},{seg.get('end_y', 0)}"
                logger.debug("\n--- Processing Segment %s [%s] ---", seg_idx, seg_desc)

                # Resolve canonical endpoint components
                logger.debug("\n** Resolving FROM endpoint **")
                from_canon = _resolve_component_for_endpoint(seg, 'from')
                if from_canon is not None:
                    logger.debug("DEBUG: FROM endpoint resolved successfully")
                    seg['from_component'] = from_canon
                    seg['from_element_id'] = from_canon.get('_element_id')
                    seg['from_db_component_id'] = from_canon.get('db_component_id') or from_canon.get('hvac_component_id')

                    # Keep coordinates consistent with the linked component
                    try:
                        old_start_x = seg.get('start_x', 0)
                        old_start_y = seg.get('start_y', 0)
                        new_start_x = int(from_canon.get('x', seg.get('start_x', 0)))
                        new_start_y = int(from_canon.get('y', seg.get('start_y', 0)))

                        seg['start_x'] = new_start_x
                        seg['start_y'] = new_start_y

                        if old_start_x != new_start_x or old_start_y != new_start_y:
                            logger.debug("  -> COORDINATE SYNC: start (%s, %s) -> (%s, %s)", old_start_x, old_start_y, new_start_x, new_start_y)
                        else:
                            logger.debug("  -> COORDINATE SYNC: start coordinates unchanged (%s, %s)", new_start_x, new_start_y)
                    except Exception as e:
                        logger.debug("  -> COORDINATE SYNC ERROR: Failed to sync start coordinates: %s", e)
                else:
                    logger.debug("DEBUG: FROM endpoint resolution failed")

                logger.debug("\n** Resolving TO endpoint **")
                to_canon = _resolve_component_for_endpoint(seg, 'to')
                if to_canon is not None:
                    logger.debug("DEBUG: TO endpoint resolved successfully")
                    seg['to_component'] = to_canon
                    seg['to_element_id'] = to_canon.get('_element_id')
                    seg['to_db_component_id'] = to_canon.get('db_component_id') or to_canon.get('hvac_component_id')

                    try:
                        old_end_x = seg.get('end_x', 0)
                        old_end_y = seg.get('end_y', 0)
                        new_end_x = int(to_canon.get('x', seg.get('end_x', 0)))
                        new_end_y = int(to_canon.get('y', seg.get('end_y', 0)))

                        seg['end_x'] = new_end_x
                        seg['end_y'] = new_end_y

                        if old_end_x != new_end_x or old_end_y != new_end_y:
                            logger.debug("  -> COORDINATE SYNC: end (%s, %s) -> (%s, %s)", old_end_x, old_end_y, new_end_x, new_end_y)
                        else:
                            logger.debug("  -> COORDINATE SYNC: end coordinates unchanged (%s, %s)", new_end_x, new_end_y)
                    except Exception as e:
                        logger.debug("  -> COORDINATE SYNC ERROR: Failed to sync end coordinates: %s", e)
                else:
                    logger.debug("DEBUG: TO endpoint resolution failed")

                # Summary for this segment
                final_desc = f"{seg.get('start_x', 0)},{seg.get('start_y', 0)} -> {seg.get('end_x', 0)},{seg.get('end_y', 0)}"
                from_status = "LINKED" if from_canon else "UNLINKED"
                to_status = "LINKED" if to_canon else "UNLINKED"
                logger.debug("DEBUG: Segment %s final state: [%s] FROM:%s TO:%s", seg_idx, final_desc, from_status, to_status)

            segment_processing_time = time.time()
            logger.debug("DEBUG: PERFORMANCE - Segment processing took %.1fms", (segment_processing_time - indexing_time) * 1000)
        except Exception as e:
            logger.exception("CRITICAL ERROR - Segment/component relink on load failed: %s", e)
            logger.debug("DEBUG: Attempting to continue with partial element matching...")

            # Try to provide partial state information for debugging
            try:
                logger.debug("DEBUG: Current state - Components: %s, Segments: %s", len(self.components or []), len(self.segments or []))
                if hasattr(self, 'components') and self.components:
                    comp_types = [c.get('component_type', 'unknown') if isinstance(c, dict) else str(type(c)) for c in self.components[:3]]
                    logger.debug("DEBUG: Sample component types: %s", comp_types)
            except Exception as debug_e:
                logger.debug("DEBUG: Could not gather state information: %s", debug_e)

        logger.debug("\n=== ELEMENT MATCHING DEBUG: Building Base Element Cache ===\n")
        try:
            # Build base components cache with zoom normalization
            logger.debug("DEBUG: Processing %s components for base cache", len(self.components))
            for i, comp in enumerate(self.components):
                if not isinstance(comp, dict):
                    logger.debug("DEBUG: Base cache - Component %s not dict, skipping", i)
                    continue

                z = comp.get('saved_zoom') or 1.0
                bc = comp.copy()
                orig_x, orig_y = comp.get('x', 0), comp.get('y', 0)
                bc['x'] = int(orig_x / z)
                bc['y'] = int(orig_y / z)
                self._base_components.append(bc)

                comp_type = comp.get('component_type', 'unknown')
                elem_id = comp.get('_element_id', 'none')
                logger.debug("DEBUG: Base cache - Component %s [%s] elem_id:%s zoom:%s coords:(%s,%s)->(%s,%s)", i, comp_type, elem_id, z, orig_x, orig_y, bc['x'], bc['y'])

            # Build base segments cache with zoom normalization
            logger.debug("DEBUG: Processing %s segments for base cache", len(self.segments))
            for i, seg in enumerate(self.segments):
                if not isinstance(seg, dict):
                    logger.debug("DEBUG: Base cache - Segment %s not dict, skipping", i)
                    continue

                z = seg.get('saved_zoom') or 1.0
                bs = seg.copy()
                orig_coords = (seg.get('start_x', 0), seg.get('start_y', 0), seg.get('end_x', 0), seg.get('end_y', 0))
                bs['start_x'] = int(orig_coords[0] / z)
                bs['start_y'] = int(orig_coords[1] / z)
                bs['end_x'] = int(orig_coords[2] / z)
                bs['end_y'] = int(orig_coords[3] / z)
                self._base_segments.append(bs)

                elem_id = seg.get('_element_id', 'none')
                new_coords = (bs['start_x'], bs['start_y'], bs['end_x'], bs['end_y'])
                logger.debug("DEBUG: Base cache - Segment %s elem_id:%s zoom:%s coords:%s->%s", i, elem_id, z, orig_coords, new_coords)

            # Build base measurements cache with zoom normalization
            logger.debug("DEBUG: Processing %s measurements for base cache", len(self.measurements))
            for i, meas in enumerate(self.measurements):
                if not isinstance(meas, dict):
                    logger.debug("DEBUG: Base cache - Measurement %s not dict, skipping", i)
                    continue

                z = meas.get('saved_zoom') or 1.0
                bm = meas.copy()
                orig_coords = (meas.get('start_x', 0), meas.get('start_y', 0), meas.get('end_x', 0), meas.get('end_y', 0))
                bm['start_x'] = int(orig_coords[0] / z)
                bm['start_y'] = int(orig_coords[1] / z)
                bm['end_x'] = int(orig_coords[2] / z)
                bm['end_y'] = int(orig_coords[3] / z)
                self._base_measurements.append(bm)

                elem_id = meas.get('_element_id', 'none')
                new_coords = (bm['start_x'], bm['start_y'], bm['end_x'], bm['end_y'])
                logger.debug("DEBUG: Base cache - Measurement %s elem_id:%s zoom:%s coords:%s->%s", i, elem_id, z, orig_coords, new_coords)

            logger.debug("DEBUG: Base cache built - %s components, %s segments, %s measurements", len(self._base_components), len(self._base_segments), len(self._base_measurements))

            base_cache_time = time.time()
            logger.debug("DEBUG: PERFORMANCE - Base cache construction took %.1fms", (base_cache_time - segment_processing_time) * 1000)
        except Exception as e:
            logger.exception("CRITICAL ERROR - Base cache construction failed: %s", e)

        # Load noise source markers
        self.noise_source_markers = data.get('noise_source_markers', [])

        try:
            logger.debug("\nDEBUG: Setting zoom factor to %s", self._current_zoom_factor)
            self._base_dirty = False
            self.set_zoom_factor(self._current_zoom_factor)
            total_time = time.time()
            logger.debug("DEBUG: PERFORMANCE - Total element matching time: %.1fms", (total_time - start_time) * 1000)
            logger.debug("DEBUG: Element matching and initialization completed successfully")
        except Exception as e:
            logger.exception("CRITICAL ERROR - Zoom factor setting failed: %s", e)
            logger.debug("DEBUG: Attempting to continue with default zoom...")

        # State consistency validation
        self._validate_element_state_consistency()

        # Generate comprehensive debug report
        self.generate_element_matching_debug_report()

        logger.debug("\n=== ELEMENT MATCHING DEBUG: Element Matching Process Complete ===\n")

        # Relink any segment endpoints that lost their component references during reload
        logger.debug("DEBUG: Starting post-load segment endpoint relinking...")
        try:
            self.relink_all_segment_endpoints(threshold_px=20)
        except Exception:
            pass
        
        self.update()
    
    # ---------------------- Mutations/clears ----------------------
    def clear_all_elements(self):
        self.rectangles.clear()
        self.polygons.clear()
        self.components.clear()
        self.segments.clear()
        self.measurements.clear()
        self.noise_source_markers.clear()
        self._base_rectangles.clear()
        self._base_polygons.clear()
        self._base_components.clear()
        self._base_segments.clear()
        self._base_measurements.clear()
        # Clear path element mapping to avoid stale references after page changes.
        # Callers (page change, orphan cleanup) re-register paths after reloading elements.
        self.path_element_mapping.clear()
        self._base_dirty = True
        self.update()
    
    def clear_unsaved_elements(self):
        try:
            # Skip clearing if temporarily disabled (e.g., during save operations)
            if self._clearing_disabled:
                logger.debug("DEBUG: Clearing disabled, skipping clear_unsaved_elements")
                return
            
            # Preserve elements registered to any saved path; clear only transient ones
            # NOTE: Use registration matching (IDs/coords) instead of object identity,
            # because overlay elements can be reloaded into new dict instances.
            keep_components = set()
            keep_segments = set()
            
            logger.debug("DEBUG: clear_unsaved_elements - Current paths in mapping: %s", list(self.path_element_mapping.keys()))
            
            for path_id, mapping in self.path_element_mapping.items():
                path_components = mapping.get('components', []) or []
                path_segments = mapping.get('segments', []) or []
                
                logger.debug("DEBUG: Path %s has %s components and %s segments", path_id, len(path_components), len(path_segments))
                
                for c in path_components:
                    keep_components.add(id(c))
                    logger.debug("DEBUG: Keeping component %s for path %s", id(c), path_id)
                for s in path_segments:
                    keep_segments.add(id(s))
                    logger.debug("DEBUG: Keeping segment %s for path %s", id(s), path_id)

            logger.debug("DEBUG: Before clearing - %s components, %s segments", len(self.components), len(self.segments))
            logger.debug("DEBUG: Keeping %s components, %s segments", len(keep_components), len(keep_segments))
            
            # Filter out unsaved elements using registration matching
            original_components_count = len(self.components)
            original_segments_count = len(self.segments)
            
            # IMPORTANT: Filter segments FIRST, then components.
            # This ensures _matches_any_segment_endpoint only checks against segments
            # that will actually be kept, avoiding orphaned components.
            self.segments = [s for s in self.segments if self._is_segment_registered_any_path(s)]
            
            def _matches_any_segment_endpoint(comp: dict, tol: float = 8.0) -> bool:
                """Check if component is near any endpoint of a KEPT segment."""
                try:
                    cx = float(comp.get("x") or 0)
                    cy = float(comp.get("y") or 0)
                except Exception:
                    return False
                # Use self.segments (already filtered) to avoid keeping components
                # attached to segments that will be removed
                for seg in self.segments:
                    try:
                        sx = float(seg.get("start_x") or 0)
                        sy = float(seg.get("start_y") or 0)
                        ex = float(seg.get("end_x") or 0)
                        ey = float(seg.get("end_y") or 0)
                    except Exception:
                        continue
                    if (abs(cx - sx) <= tol and abs(cy - sy) <= tol) or (abs(cx - ex) <= tol and abs(cy - ey) <= tol):
                        return True
                return False

            self.components = [
                c for c in self.components
                if self._is_component_registered_any_path(c) or _matches_any_segment_endpoint(c)
            ]
            
            # Recompute keep counts based on matching (for logging)
            keep_components = {id(c) for c in self.components}
            keep_segments = {id(s) for s in self.segments}
            
            logger.debug("DEBUG: After clearing - %s components (%s removed)", len(self.components), original_components_count - len(self.components))
            logger.debug("DEBUG: After clearing - %s segments (%s removed)", len(self.segments), original_segments_count - len(self.segments))

            # NOTE: Rectangles and polygons are intentionally NOT cleared here.
            # Rectangles represent room boundaries associated with Space objects (not HVAC paths).
            # Polygons are similarly used for acoustic spaces. These elements have separate
            # lifecycle management through the Space/Room system.
            # Use clear_all_elements() or clear individual element types if full clearing is needed.
            # Measurements also have their own dedicated clear_measurements() method.
            self._base_components.clear()
            self._base_segments.clear()
            self._base_dirty = True
            self.update_segment_tool_components()
            self.update()
        except Exception as e:
            logger.error("Error in clear_unsaved_elements: %s", e)
            # Fallback: keep state as-is to avoid losing data on error
            self.update()

    def _clear_selection(self):
        self._selected_components.clear()
        self._selected_segments.clear()
        self._selection_rect = None
        self._drag_active = False
        self._drag_last_point = None
        self._hit_target = None
        self.update()
    
    # ---------------------- Drawing primitives ----------------------
    def draw_components(self, painter):
        for comp in self.components:
            # Same page/visibility rules as hit-testing and snapping
            if not self._is_component_drawn(comp):
                continue
            x = comp.get('x', 0)
            y = comp.get('y', 0)
            comp_type = comp.get('component_type', 'unknown')

            # Check for highlighting from analysis panel
            is_highlighted = self._is_element_highlighted(comp, 'component')
            is_selected = self._is_element_selected(comp, 'component')

            if is_selected:
                outline, width, radius = QColor(0, 188, 212), 4, 12
            elif is_highlighted:
                outline, width, radius = QColor(33, 150, 243), 3, 11
            else:
                outline, width, radius = None, 2, 9

            draw_component_glyph(
                painter, x, y, comp_type,
                radius=radius, outline=outline, outline_width=width,
                label=component_label(comp),
            )

            # Draw highlight ring for selected elements
            if is_selected:
                painter.setPen(QPen(QColor(0, 188, 212, 128), 2, Qt.DashLine))
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(x - radius - 5, y - radius - 5, (radius + 5) * 2, (radius + 5) * 2)

    def _connection_points_on_page(self):
        """Centres of drawn components (duct ends attach to these). Duct-to-duct
        junctions are handled separately in draw_segments."""
        comp_pts = [(int(c.get('x', 0)), int(c.get('y', 0)))
                    for c in self.components if self._is_component_drawn(c)]
        return comp_pts

    def draw_segments(self, painter):
        drawn = [seg for seg in self.segments if self._is_segment_drawn(seg)]
        comp_pts = self._connection_points_on_page()
        end_pts = []
        for seg in drawn:
            end_pts.append((id(seg), int(seg.get('start_x', 0)), int(seg.get('start_y', 0))))
            end_pts.append((id(seg), int(seg.get('end_x', 0)), int(seg.get('end_y', 0))))
        tol2 = 6 * 6

        def _is_loose(seg, x, y) -> bool:
            for cx, cy in comp_pts:
                if (cx - x) ** 2 + (cy - y) ** 2 <= tol2:
                    return False
            for sid, ex, ey in end_pts:
                if sid != id(seg) and (ex - x) ** 2 + (ey - y) ** 2 <= tol2:
                    return False
            return True

        loose_ends = []
        for seg in drawn:
            start_x = seg.get('start_x', 0)
            start_y = seg.get('start_y', 0)
            end_x = seg.get('end_x', 0)
            end_y = seg.get('end_y', 0)
            
            # Check for highlighting from analysis panel
            is_highlighted = self._is_element_highlighted(seg, 'segment')
            is_selected = self._is_element_selected(seg, 'segment')
            start_loose = _is_loose(seg, start_x, start_y)
            end_loose = _is_loose(seg, end_x, end_y)
            
            # Apply styling based on state
            if is_selected:
                # Selected: thick cyan line
                pen = QPen(QColor(0, 188, 212), 6)
            elif is_highlighted:
                # Highlighted: bright blue, slightly thicker
                pen = QPen(QColor(33, 150, 243), 5)
            elif start_loose or end_loose:
                # Not connected at one or both ends: dashed orange-red
                pen = QPen(QColor(230, 90, 40), 3, Qt.DashLine)
            else:
                # Default orange
                pen = QPen(QColor(255, 165, 0), 3)
            
            painter.setPen(pen)
            painter.drawLine(start_x, start_y, end_x, end_y)
            if start_loose:
                loose_ends.append((start_x, start_y))
            if end_loose:
                loose_ends.append((end_x, end_y))
            
            # Draw midpoint marker for highlighted/selected segments
            mid_x = (start_x + end_x) // 2
            mid_y = (start_y + end_y) // 2
            
            if is_highlighted or is_selected:
                marker_color = QColor(0, 188, 212) if is_selected else QColor(33, 150, 243)
                painter.setPen(QPen(marker_color, 2))
                painter.setBrush(QBrush(marker_color))
                painter.drawEllipse(mid_x - 4, mid_y - 4, 8, 8)
            
            # Draw length text
            length_text = seg.get('length_formatted', f"{seg.get('length_real', 0):.1f} ft")
            painter.setPen(QPen(Qt.black))
            painter.setFont(QFont("Arial", 8))
            painter.drawText(mid_x - 15, mid_y - 5, length_text)

        # Loose-end markers on top of all lines
        for x, y in loose_ends:
            draw_loose_end(painter, x, y)

    def _draw_noise_source_markers(self, painter):
        """Draw noise source marker icons on the overlay."""
        z = self._current_zoom_factor or 1.0
        for marker in self.noise_source_markers:
            pdf_x = marker.get('pdf_x', 0)
            pdf_y = marker.get('pdf_y', 0)
            sx = int(pdf_x * z)
            sy = int(pdf_y * z)

            # Speaker icon (triangle + arc)
            icon_size = max(10, int(14 * z))
            pen = QPen(QColor(156, 39, 176), 2)
            painter.setPen(pen)
            brush = QBrush(QColor(243, 229, 245))
            painter.setBrush(brush)
            painter.drawEllipse(sx - icon_size, sy - icon_size, icon_size * 2, icon_size * 2)

            # Inner speaker shape
            painter.setPen(QPen(QColor(123, 31, 162), 2))
            painter.setBrush(QBrush(QColor(123, 31, 162)))
            half = icon_size // 2
            painter.drawRect(sx - half // 2, sy - half // 3, half, half * 2 // 3)

            # Name label
            name = marker.get('name', '')
            if name:
                painter.setPen(QPen(QColor(74, 20, 140)))
                painter.setFont(QFont("Arial", max(7, int(8 * min(z, 2.0)))))
                painter.drawText(sx + icon_size + 3, sy + 4, name)

            # Store screen coords back for hit testing
            marker['x'] = sx
            marker['y'] = sy

    def draw_measurements(self, painter):
        for meas in self.measurements:
            start_x = meas.get('start_x', 0)
            start_y = meas.get('start_y', 0)
            end_x = meas.get('end_x', 0)
            end_y = meas.get('end_y', 0)
            pen = QPen(QColor(255, 0, 255), 2)
            painter.setPen(pen)
            painter.drawLine(start_x, start_y, end_x, end_y)
            mid_x = (start_x + end_x) // 2
            mid_y = (start_y + end_y) // 2
            length_text = meas.get('length_formatted', f"{meas.get('length_real', 0):.1f} ft")
            painter.setPen(QPen(Qt.black))
            painter.setFont(QFont("Arial", 8))
            painter.drawText(mid_x - 15, mid_y - 5, length_text)

    def _is_component_in_visible_path(self, comp):
        """Check if component is in a visible path using ID or coordinate matching.
        
        Uses a priority-based matching approach:
        1. DB component ID (most reliable for saved paths)
        2. Element ID (reliable for session-created elements)
        3. Coordinate/type matching (fallback for reloaded elements)
        """
        comp_db_id = comp.get('db_component_id') or comp.get('hvac_component_id')
        comp_elem_id = comp.get('_element_id')
        
        for path_id in self.visible_paths:
            mapping = self.path_element_mapping.get(path_id, {})
            for registered_comp in mapping.get('components', []):
                # Priority 1: DB component ID match (survives reload)
                reg_db_id = registered_comp.get('db_component_id') or registered_comp.get('hvac_component_id')
                if comp_db_id and reg_db_id and comp_db_id == reg_db_id:
                    return True
                
                # Priority 2: Element ID match (session-stable)
                if comp_elem_id and registered_comp.get('_element_id') == comp_elem_id:
                    return True
                
                # Priority 3: Coordinate/type matching (works after reload)
                if self._components_match(comp, registered_comp):
                    return True
        return False
    
    def _is_segment_in_visible_path(self, seg):
        """Check if segment is in a visible path using ID or coordinate matching.
        
        Uses a priority-based matching approach:
        1. DB segment ID (most reliable for saved paths)
        2. Element ID (reliable for session-created elements)
        3. Coordinate matching (fallback for reloaded elements)
        """
        seg_db_id = seg.get('db_segment_id') or seg.get('hvac_segment_id')
        seg_elem_id = seg.get('_element_id')
        
        for path_id in self.visible_paths:
            mapping = self.path_element_mapping.get(path_id, {})
            for registered_seg in mapping.get('segments', []):
                # Priority 1: DB segment ID match (survives reload)
                reg_db_id = registered_seg.get('db_segment_id') or registered_seg.get('hvac_segment_id')
                if seg_db_id and reg_db_id and seg_db_id == reg_db_id:
                    return True
                
                # Priority 2: Element ID match (session-stable)
                if seg_elem_id and registered_seg.get('_element_id') == seg_elem_id:
                    return True
                
                # Priority 3: Coordinate matching (works after reload)
                if self._segments_match(seg, registered_seg):
                    return True
        return False

    def _is_component_in_hidden_path(self, comp):
        """Check if component should be hidden due to hidden paths.

        Rule: hide only if the component is registered to at least one hidden path
        AND is not registered to any non-hidden path. This prevents shared
        components from disappearing when a different path is hidden.

        Uses priority-based matching:
        1. DB component ID (survives reload)
        2. Element ID (session-stable)
        3. Coordinate/type matching (fallback)
        """
        comp_db_id = comp.get('db_component_id') or comp.get('hvac_component_id')
        comp_elem_id = comp.get('_element_id')
        hidden_match = False
        visible_match = False

        for path_id, mapping in self.path_element_mapping.items():
            for registered_comp in mapping.get('components', []):
                matched = False
                
                # Priority 1: DB component ID match (survives reload)
                reg_db_id = registered_comp.get('db_component_id') or registered_comp.get('hvac_component_id')
                if comp_db_id and reg_db_id and comp_db_id == reg_db_id:
                    matched = True
                
                # Priority 2: Element ID match (session-stable)
                elif comp_elem_id and registered_comp.get('_element_id') == comp_elem_id:
                    matched = True
                
                # Priority 3: Coordinate/type matching (works after reload)
                elif self._components_match(comp, registered_comp):
                    matched = True
                
                if matched:
                    if path_id in self.hidden_paths:
                        hidden_match = True
                    else:
                        visible_match = True

        should_hide = hidden_match and not visible_match
        return should_hide

    def _is_segment_in_hidden_path(self, seg):
        """Check if segment should be hidden due to hidden paths.

        Rule: hide only if the segment is registered to at least one hidden path
        AND is not registered to any non-hidden path. This prevents shared
        segments from disappearing when a different path is hidden.

        Uses priority-based matching:
        1. DB segment ID (survives reload)
        2. Element ID (session-stable)
        3. Coordinate matching (fallback)
        """
        seg_db_id = seg.get('db_segment_id') or seg.get('hvac_segment_id')
        seg_elem_id = seg.get('_element_id')
        hidden_match = False
        visible_match = False

        for path_id, mapping in self.path_element_mapping.items():
            for registered_seg in mapping.get('segments', []):
                matched = False
                
                # Priority 1: DB segment ID match (survives reload)
                reg_db_id = registered_seg.get('db_segment_id') or registered_seg.get('hvac_segment_id')
                if seg_db_id and reg_db_id and seg_db_id == reg_db_id:
                    matched = True
                
                # Priority 2: Element ID match (session-stable)
                elif seg_elem_id and registered_seg.get('_element_id') == seg_elem_id:
                    matched = True
                
                # Priority 3: Coordinate matching (works after reload)
                elif self._segments_match(seg, registered_seg):
                    matched = True
                
                if matched:
                    if path_id in self.hidden_paths:
                        hidden_match = True
                    else:
                        visible_match = True

        return hidden_match and not visible_match

    def check_component_placement_status(self, x: float, y: float, 
                                          comp_type: str, 
                                          current_page: int,
                                          tolerance: float = 5.0) -> dict:
        """
        Check if placing a component at this location would be near existing components.
        Used for real-time visual feedback and placement validation.
        
        Args:
            x: X coordinate at current zoom
            y: Y coordinate at current zoom
            comp_type: Component type (ahu, diffuser, etc.)
            current_page: Current page number
            tolerance: Distance threshold in base pixels (default 5.0)
            
        Returns:
            dict with:
            - 'near_visible': bool - True if near a visible path component (should block)
            - 'near_hidden': bool - True if near a hidden path component (show warning)
            - 'existing_component': dict | None - The existing component if any
            - 'path_id': int | None - Path ID of existing component
        """
        # Normalize coordinates to base zoom
        base_x = x / self._current_zoom_factor if self._current_zoom_factor > 0 else x
        base_y = y / self._current_zoom_factor if self._current_zoom_factor > 0 else y
        
        for comp in self.components:
            # Skip different pages
            comp_page = comp.get('page_number')
            if comp_page is not None and comp_page != current_page:
                continue
            # Skip different types
            if comp.get('component_type') != comp_type:
                continue
            
            # Normalize and check distance
            comp_zoom = comp.get('saved_zoom') or 1.0
            if comp_zoom <= 0:
                comp_zoom = 1.0
            comp_x = comp.get('x', 0) / comp_zoom
            comp_y = comp.get('y', 0) / comp_zoom
            
            dx = abs(base_x - comp_x)
            dy = abs(base_y - comp_y)
            
            if dx <= tolerance and dy <= tolerance:
                # Found nearby component - check its path visibility
                path_id = comp.get('hvac_path_id') or comp.get('db_path_id')
                
                if path_id:
                    is_hidden = path_id in self.hidden_paths
                    return {
                        'near_visible': not is_hidden,
                        'near_hidden': is_hidden,
                        'existing_component': comp,
                        'path_id': path_id
                    }
                else:
                    # Component not registered to path - treat as blocking (visible)
                    return {
                        'near_visible': True,
                        'near_hidden': False,
                        'existing_component': comp,
                        'path_id': None
                    }
        
        # No nearby component found
        return {
            'near_visible': False,
            'near_hidden': False,
            'existing_component': None,
            'path_id': None
        }

    def _is_component_registered_any_path(self, comp):
        """Check if component is registered to any path using priority-based matching.
        
        Uses:
        1. DB component ID (survives reload)
        2. Element ID (session-stable)
        3. Coordinate/type matching (fallback)
        """
        comp_db_id = comp.get('db_component_id') or comp.get('hvac_component_id')
        comp_elem_id = comp.get('_element_id')
        
        for mapping in self.path_element_mapping.values():
            for registered_comp in mapping.get('components', []):
                # Priority 1: DB component ID match
                reg_db_id = registered_comp.get('db_component_id') or registered_comp.get('hvac_component_id')
                if comp_db_id and reg_db_id and comp_db_id == reg_db_id:
                    return True
                
                # Priority 2: Element ID match
                if comp_elem_id and registered_comp.get('_element_id') == comp_elem_id:
                    return True
                
                # Priority 3: Coordinate/type matching
                if self._components_match(comp, registered_comp):
                    return True
        return False

    def _is_segment_registered_any_path(self, seg):
        """Check if segment is registered to any path using priority-based matching.
        
        Uses:
        1. DB segment ID (survives reload)
        2. Element ID (session-stable)
        3. Coordinate matching (fallback)
        """
        seg_db_id = seg.get('db_segment_id') or seg.get('hvac_segment_id')
        seg_elem_id = seg.get('_element_id')
        
        for mapping in self.path_element_mapping.values():
            for registered_seg in mapping.get('segments', []):
                # Priority 1: DB segment ID match
                reg_db_id = registered_seg.get('db_segment_id') or registered_seg.get('hvac_segment_id')
                if seg_db_id and reg_db_id and seg_db_id == reg_db_id:
                    return True
                
                # Priority 2: Element ID match
                if seg_elem_id and registered_seg.get('_element_id') == seg_elem_id:
                    return True
                
                # Priority 3: Coordinate matching
                if self._segments_match(seg, registered_seg):
                    return True
        return False

    def _draw_selection(self, painter):
        if self._selection_rect:
            pen = QPen(QColor(100, 100, 255), 1, Qt.DashLine)
            brush = QBrush(QColor(100, 100, 255, 30))
            painter.setPen(pen)
            painter.setBrush(brush)
            painter.drawRect(self._selection_rect)
        for comp in self._selected_components:
            x = comp.get('x', 0)
            y = comp.get('y', 0)
            pen = QPen(QColor(255, 255, 0), 3)
            painter.setPen(pen)
            painter.setBrush(QBrush(Qt.NoBrush))
            painter.drawEllipse(x - 12, y - 12, 24, 24)
        for seg in self._selected_segments:
            start_x = seg.get('start_x', 0)
            start_y = seg.get('start_y', 0)
            end_x = seg.get('end_x', 0)
            end_y = seg.get('end_y', 0)
            pen = QPen(QColor(255, 255, 0), 5)
            painter.setPen(pen)
            painter.drawLine(start_x, start_y, end_x, end_y)

    # ---------------------- Select/drag handlers ----------------------
    def _handle_select_press(self, point):
        hit_comp = self._hit_test_component(point)
        hit_seg = self._hit_test_segment(point)
        if hit_comp or hit_seg:
            self.setCursor(Qt.ClosedHandCursor)
        if hit_comp:
            self._drag_active = True
            self._drag_last_point = point
            self._hit_target = {'type': 'component', 'ref': hit_comp}
            if self._select_modifiers & Qt.ControlModifier:
                if hit_comp in self._selected_components:
                    self._selected_components.remove(hit_comp)
                else:
                    self._selected_components.append(hit_comp)
            else:
                self._selected_components = [hit_comp]
                self._selected_segments.clear()
        elif hit_seg:
            self._drag_active = True
            self._drag_last_point = point
            # Extract the raw segment dict from hit result
            raw_seg = hit_seg.get('segment')
            self._hit_target = {'type': 'segment', 'ref': raw_seg, 'endpoint': hit_seg.get('endpoint')}
            if self._select_modifiers & Qt.ControlModifier:
                # Use raw segment dict for selection (consistent format)
                if raw_seg in self._selected_segments:
                    self._selected_segments.remove(raw_seg)
                else:
                    self._selected_segments.append(raw_seg)
            else:
                # Store raw segment dict (consistent format)
                self._selected_segments = [raw_seg]
                self._selected_components.clear()
        else:
            if not (self._select_modifiers & Qt.ControlModifier):
                self._selected_components.clear()
                self._selected_segments.clear()
            self._selection_rect = QRect(point, point)

    def _handle_select_move(self, point):
        if self._selection_rect:
            self._selection_rect.setBottomRight(point)
            return
        if self._drag_active and self._drag_last_point is not None:
            dx = point.x() - self._drag_last_point.x()
            dy = point.y() - self._drag_last_point.y()
            self._drag_last_point = point
            if self._hit_target and self._hit_target.get('type') == 'component':
                for comp in (self._selected_components or [self._hit_target.get('ref')]):
                    if not isinstance(comp, dict):
                        continue
                    comp['x'] = int(comp.get('x', 0)) + dx
                    comp['y'] = int(comp.get('y', 0)) + dy
                    pos = comp.get('position')
                    if isinstance(pos, dict):
                        pos['x'] = int(pos.get('x', 0)) + dx
                        pos['y'] = int(pos.get('y', 0)) + dy
                    self._update_segments_for_component_move(comp)
                    # Immediately update base coordinates for moved component
                    self._update_component_base_coordinates(comp)
            elif self._hit_target and self._hit_target.get('type') == 'segment':
                seg = self._hit_target.get('ref')
                endpoint = self._hit_target.get('endpoint')
                if isinstance(seg, dict):
                    if endpoint == 'start' or endpoint is None:
                        seg['start_x'] = int(seg.get('start_x', 0)) + dx
                        seg['start_y'] = int(seg.get('start_y', 0)) + dy
                        # Snap start endpoint to nearest component if within threshold
                        self._snap_segment_endpoint_to_component(seg, 'start', self._snap_threshold_px)
                    if endpoint == 'end' or endpoint is None:
                        seg['end_x'] = int(seg.get('end_x', 0)) + dx
                        seg['end_y'] = int(seg.get('end_y', 0)) + dy
                        # Snap end endpoint to nearest component if within threshold
                        self._snap_segment_endpoint_to_component(seg, 'end', self._snap_threshold_px)
                    try:
                        self._recompute_segment_length(seg)
                    except Exception:
                        pass
                    # Update base coordinates for moved segment
                    self._update_segment_base_coordinates(seg)
            self.update()

    def _handle_select_release(self, point):
        if self._selection_rect:
            rect = self._selection_rect.normalized()
            for comp in self.components:
                comp_point = QPoint(comp.get('x', 0), comp.get('y', 0))
                if rect.contains(comp_point):
                    if comp not in self._selected_components:
                        self._selected_components.append(comp)
            for seg in self.segments:
                start_point = QPoint(seg.get('start_x', 0), seg.get('start_y', 0))
                end_point = QPoint(seg.get('end_x', 0), seg.get('end_y', 0))
                if rect.contains(start_point) or rect.contains(end_point):
                    if seg not in self._selected_segments:
                        self._selected_segments.append(seg)
            self._selection_rect = None
        self._drag_active = False
        self._drag_last_point = None
        self._hit_target = None
        self._base_dirty = True
        self.setCursor(Qt.OpenHandCursor if self._hit_test_component(point) or self._hit_test_segment(point) else Qt.ArrowCursor)
        self.update()

    def _hit_test_component(self, point):
        """Nearest drawn component within 16 px of point."""
        best = None
        best_d2 = 16 * 16
        for comp in self.components:
            dx = point.x() - comp.get('x', 0)
            dy = point.y() - comp.get('y', 0)
            d2 = dx * dx + dy * dy
            if d2 <= best_d2 and self._is_component_drawn(comp):
                best, best_d2 = comp, d2
        return best

    @staticmethod
    def _point_to_segment_distance(px, py, x1, y1, x2, y2) -> float:
        dx, dy = x2 - x1, y2 - y1
        length_sq = dx * dx + dy * dy
        if length_sq == 0:
            return math.hypot(px - x1, py - y1)
        t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / length_sq))
        return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))

    def _hit_test_segment(self, point):
        """Nearest drawn segment to point. Endpoints (within 8 px) win over the
        line body (within 6 px of the line itself, not its bounding box)."""
        endpoint_tol = 8
        line_tol = 6
        px, py = point.x(), point.y()
        best_end = None  # (distance, result)
        best_line = None
        for seg in self.segments:
            x1, y1 = seg.get('start_x', 0), seg.get('start_y', 0)
            x2, y2 = seg.get('end_x', 0), seg.get('end_y', 0)
            d_start = math.hypot(px - x1, py - y1)
            d_end = math.hypot(px - x2, py - y2)
            d_line = self._point_to_segment_distance(px, py, x1, y1, x2, y2)
            if min(d_start, d_end) > endpoint_tol and d_line > line_tol:
                continue
            if not self._is_segment_drawn(seg):
                continue
            if d_start <= endpoint_tol and (best_end is None or d_start < best_end[0]):
                best_end = (d_start, {'segment': seg, 'endpoint': 'start'})
            if d_end <= endpoint_tol and (best_end is None or d_end < best_end[0]):
                best_end = (d_end, {'segment': seg, 'endpoint': 'end'})
            if d_line <= line_tol and (best_line is None or d_line < best_line[0]):
                best_line = (d_line, {'segment': seg, 'endpoint': None})
        if best_end is not None:
            return best_end[1]
        if best_line is not None:
            return best_line[1]
        return None

    def _hit_test_space(self, point):
        """Test if point hits a saved space (rectangle or polygon with converted_to_space=True)"""
        # Check rectangles first
        for rect in self.rectangles:
            if rect.get('converted_to_space'):
                bounds = rect.get('bounds')
                if isinstance(bounds, QRect) and bounds.contains(point):
                    return {'type': 'rectangle', 'data': rect}
                elif isinstance(bounds, dict):
                    # Handle dict bounds
                    x = bounds.get('x', 0)
                    y = bounds.get('y', 0)
                    w = bounds.get('width', 0)
                    h = bounds.get('height', 0)
                    if x <= point.x() <= x + w and y <= point.y() <= y + h:
                        return {'type': 'rectangle', 'data': rect}
        
        # Check polygons
        for poly in self.polygons:
            if poly.get('converted_to_space'):
                points = poly.get('points', [])
                if self._point_in_polygon(point, points):
                    return {'type': 'polygon', 'data': poly}
        
        return None

    def _point_in_polygon(self, point, polygon_points):
        """Check if a point is inside a polygon using ray casting algorithm"""
        if not polygon_points or len(polygon_points) < 3:
            return False
        
        px, py = point.x(), point.y()
        n = len(polygon_points)
        inside = False
        
        j = n - 1
        for i in range(n):
            xi = polygon_points[i].get('x', 0)
            yi = polygon_points[i].get('y', 0)
            xj = polygon_points[j].get('x', 0)
            yj = polygon_points[j].get('y', 0)
            
            if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / (yj - yi) + xi):
                inside = not inside
            j = i
        
        return inside

    def _update_segments_for_component_move(self, component):
        """Update all segments connected to a component when it moves.
        
        Uses ID-based matching for robust reference tracking, falling back to
        identity comparison and coordinate matching.
        """
        try:
            cx, cy = int(component.get('x', 0)), int(component.get('y', 0))
            comp_id = component.get('_element_id')
            comp_db_id = component.get('db_component_id') or component.get('hvac_component_id')

            updated_count = 0
            
            for seg in self.segments:
                from_comp = seg.get('from_component')
                to_comp = seg.get('to_component')
                changed = False

                # NOTE: During component drag, we must only move endpoints that are already
                # connected to the dragged component. Do NOT opportunistically attach new
                # segment endpoints, and do NOT use coordinate-based matching here (too
                # permissive and can cause unrelated segments to "snap" to the dragged component).

                # Prefer segment endpoint IDs if present (most stable across reloads).
                seg_from_elem_id = seg.get('from_element_id')
                seg_to_elem_id = seg.get('to_element_id')
                seg_from_db_id = seg.get('from_db_component_id')
                seg_to_db_id = seg.get('to_db_component_id')
                
                # Check if segment start is connected to this component
                is_from_connected = False
                if comp_id and seg_from_elem_id == comp_id:
                    is_from_connected = True
                elif comp_db_id and seg_from_db_id == comp_db_id:
                    is_from_connected = True
                elif from_comp is not None:
                    # Try element ID match first
                    if comp_id and from_comp.get('_element_id') == comp_id:
                        is_from_connected = True
                    # Try DB component ID match
                    else:
                        from_db_id = from_comp.get('db_component_id') or from_comp.get('hvac_component_id')
                        if comp_db_id and from_db_id and from_db_id == comp_db_id:
                            is_from_connected = True
                    # Fall back to identity check (only if objects are canonical)
                    if not is_from_connected and from_comp is component:
                        is_from_connected = True
                
                if is_from_connected:
                    seg['from_component'] = component
                    if comp_id:
                        seg['from_element_id'] = comp_id
                    if comp_db_id:
                        seg['from_db_component_id'] = comp_db_id
                    seg['start_x'] = cx
                    seg['start_y'] = cy
                    logger.debug("DEBUG: Updated segment start to component (%s, %s)", cx, cy)
                    changed = True
                
                # Check if segment end is connected to this component
                is_to_connected = False
                if comp_id and seg_to_elem_id == comp_id:
                    is_to_connected = True
                elif comp_db_id and seg_to_db_id == comp_db_id:
                    is_to_connected = True
                elif to_comp is not None:
                    # Try element ID match first
                    if comp_id and to_comp.get('_element_id') == comp_id:
                        is_to_connected = True
                    # Try DB component ID match
                    else:
                        to_db_id = to_comp.get('db_component_id') or to_comp.get('hvac_component_id')
                        if comp_db_id and to_db_id and to_db_id == comp_db_id:
                            is_to_connected = True
                    # Fall back to identity check (only if objects are canonical)
                    if not is_to_connected and to_comp is component:
                        is_to_connected = True
                
                if is_to_connected:
                    seg['to_component'] = component
                    if comp_id:
                        seg['to_element_id'] = comp_id
                    if comp_db_id:
                        seg['to_db_component_id'] = comp_db_id
                    seg['end_x'] = cx
                    seg['end_y'] = cy
                    logger.debug("DEBUG: Updated segment end to component (%s, %s)", cx, cy)
                    changed = True
                
                try:
                    if changed:
                        self._recompute_segment_length(seg)
                except Exception:
                    pass
                if changed:
                    updated_count += 1
            logger.debug("DEBUG: _update_segments_for_component_move updated %s segment(s) for component move", updated_count)
        except Exception as e:
            logger.warning("Error in _update_segments_for_component_move: %s", e)

    def _is_near_point(self, x1: int, y1: int, x2: int, y2: int, threshold: int) -> bool:
        dx, dy = int(x1) - int(x2), int(y1) - int(y2)
        return (dx * dx + dy * dy) <= (threshold * threshold)

    def _find_nearest_component(self, x: int, y: int, threshold: int) -> dict | None:
        best = None
        best_d2 = threshold * threshold
        for comp in self.components:
            cx, cy = int(comp.get('x', 0)), int(comp.get('y', 0))
            dx, dy = cx - int(x), cy - int(y)
            d2 = dx * dx + dy * dy
            if d2 <= best_d2:
                best_d2 = d2
                best = comp
        return best

    def _snap_segment_endpoint_to_component(self, seg: dict, endpoint: str, threshold: int) -> None:
        """Snap a segment endpoint to a nearby component.
        
        Args:
            seg: Segment dict to modify
            endpoint: 'start' or 'end'
            threshold: Maximum distance in pixels to snap
        """
        try:
            if endpoint == 'start':
                px, py = int(seg.get('start_x', 0)), int(seg.get('start_y', 0))
                comp = self._find_nearest_component(px, py, threshold)
                if comp is not None:
                    old_x, old_y = seg.get('start_x', 0), seg.get('start_y', 0)
                    seg['from_component'] = comp
                    seg['start_x'] = int(comp.get('x', 0))
                    seg['start_y'] = int(comp.get('y', 0))
                    logger.debug("DEBUG: Snapped segment start from (%s, %s) to component at (%s, %s)", old_x, old_y, seg['start_x'], seg['start_y'])
            elif endpoint == 'end':
                px, py = int(seg.get('end_x', 0)), int(seg.get('end_y', 0))
                comp = self._find_nearest_component(px, py, threshold)
                if comp is not None:
                    old_x, old_y = seg.get('end_x', 0), seg.get('end_y', 0)
                    seg['to_component'] = comp
                    seg['end_x'] = int(comp.get('x', 0))
                    seg['end_y'] = int(comp.get('y', 0))
                    logger.debug("DEBUG: Snapped segment end from (%s, %s) to component at (%s, %s)", old_x, old_y, seg['end_x'], seg['end_y'])
        except Exception as e:
            logger.warning("Error in _snap_segment_endpoint_to_component: %s", e)

    def _recompute_segment_length(self, seg: dict) -> None:
        from math import sqrt
        lp = sqrt((int(seg.get('end_x', 0)) - int(seg.get('start_x', 0))) ** 2 + (int(seg.get('end_y', 0)) - int(seg.get('start_y', 0))) ** 2)
        seg['length_pixels'] = lp
        lr = self.scale_manager.pixels_to_real(lp)
        seg['length_real'] = lr
        seg['length_formatted'] = self.scale_manager.format_distance(lr)

    def _update_component_base_coordinates(self, component: dict) -> None:
        """Update base coordinates for a specific component to maintain zoom consistency.
        
        Uses element ID for matching when available, falling back to object identity
        and coordinate-based matching.
        """
        try:
            cur_z = self._current_zoom_factor or 1.0
            elem_id = component.get('_element_id')  # Use element ID if available
            obj_id = id(component)  # Fallback to object identity
            
            # Find and update the component in base cache
            for i, bc in enumerate(self._base_components):
                matched = False
                # Try element ID match first
                if elem_id and bc.get('_element_id') == elem_id:
                    matched = True
                # Fall back to object identity
                elif id(bc) == obj_id:
                    matched = True
                # Fall back to coordinate/type match
                elif self._components_match(bc, component):
                    matched = True
                
                if matched:
                    # FIX: Use round() instead of int() to minimize cumulative truncation drift
                    self._base_components[i]['x'] = round(component.get('x', 0) / cur_z)
                    self._base_components[i]['y'] = round(component.get('y', 0) / cur_z)
                    # Propagate element ID to base cache if not already present
                    if elem_id and '_element_id' not in self._base_components[i]:
                        self._base_components[i]['_element_id'] = elem_id
                    if isinstance(component.get('position'), dict):
                        self._base_components[i]['position'] = {
                            'x': round(component['position'].get('x', 0) / cur_z),
                            'y': round(component['position'].get('y', 0) / cur_z),
                        }
                    break
        except Exception as e:
            logger.warning("Failed to update component base coordinates: %s", e)

    def _update_segment_base_coordinates(self, segment: dict) -> None:
        """Update base coordinates for a specific segment to maintain zoom consistency.
        
        Uses element ID for matching when available, falling back to object identity
        and coordinate-based matching.
        """
        try:
            cur_z = self._current_zoom_factor or 1.0
            elem_id = segment.get('_element_id')  # Use element ID if available
            obj_id = id(segment)  # Fallback to object identity
            
            # Find and update the segment in base cache
            for i, bs in enumerate(self._base_segments):
                matched = False
                # Try element ID match first
                if elem_id and bs.get('_element_id') == elem_id:
                    matched = True
                # Fall back to object identity
                elif id(bs) == obj_id:
                    matched = True
                # Fall back to coordinate match
                elif self._segments_match(bs, segment):
                    matched = True
                
                if matched:
                    # FIX: Use round() instead of int() to minimize cumulative truncation drift
                    self._base_segments[i]['start_x'] = round(segment.get('start_x', 0) / cur_z)
                    self._base_segments[i]['start_y'] = round(segment.get('start_y', 0) / cur_z)
                    self._base_segments[i]['end_x'] = round(segment.get('end_x', 0) / cur_z)
                    self._base_segments[i]['end_y'] = round(segment.get('end_y', 0) / cur_z)
                    lp = segment.get('length_pixels', 0)
                    self._base_segments[i]['length_pixels'] = lp / cur_z if lp else 0
                    # Propagate element ID to base cache if not already present
                    if elem_id and '_element_id' not in self._base_segments[i]:
                        self._base_segments[i]['_element_id'] = elem_id
                    break
        except Exception as e:
            logger.warning("Failed to update segment base coordinates: %s", e)

    def _components_match(self, comp1: dict, comp2: dict) -> bool:
        """Check if two components represent the same element.
        Normalizes coordinates to base (zoom=1.0) before comparison.
        """
        # Extract basic info for debugging
        type1 = comp1.get('component_type', 'unknown')
        type2 = comp2.get('component_type', 'unknown')
        elem_id1 = comp1.get('_element_id', 'none')
        elem_id2 = comp2.get('_element_id', 'none')

        logger.debug("    DEBUG: _components_match - Comparing %s[%s] vs %s[%s]", type1, elem_id1, type2, elem_id2)

        # Strategy 1: Component type check
        if type1 != type2:
            logger.debug("      -> MATCH FAILED: Different component types (%s != %s)", type1, type2)
            return False
        logger.debug("      -> Component types match: %s", type1)

        # Strategy 2: DB component ID matching
        db_id1 = comp1.get('db_component_id') or comp1.get('hvac_component_id')
        db_id2 = comp2.get('db_component_id') or comp2.get('hvac_component_id')
        logger.debug("      -> DB IDs: %s vs %s", db_id1, db_id2)

        if db_id1 and db_id2 and db_id1 == db_id2:
            logger.debug("      -> MATCH SUCCESS: DB ID match (%s)", db_id1)
            return True
        elif db_id1 and db_id2:
            logger.debug("      -> DB ID mismatch, continuing to coordinate check")
        else:
            logger.debug("      -> Missing DB IDs, using coordinate matching")

        # Strategy 3: Coordinate matching with normalization
        z1 = comp1.get('saved_zoom') or 1.0
        z2 = comp2.get('saved_zoom') or 1.0
        x1, y1 = comp1.get('x', 0), comp1.get('y', 0)
        x2, y2 = comp2.get('x', 0), comp2.get('y', 0)
        base_x1 = x1 / z1
        base_y1 = y1 / z1
        base_x2 = x2 / z2
        base_y2 = y2 / z2

        logger.debug("      -> Coordinate normalization:")
        logger.debug("         comp1: (%s, %s) / %s = (%.1f, %.1f)", x1, y1, z1, base_x1, base_y1)
        logger.debug("         comp2: (%s, %s) / %s = (%.1f, %.1f)", x2, y2, z2, base_x2, base_y2)

        dx = abs(base_x1 - base_x2)
        dy = abs(base_y1 - base_y2)
        logger.debug("      -> Distance: dx=%.1f, dy=%.1f (threshold=5.0)", dx, dy)

        coord_match = dx < 5 and dy < 5
        if coord_match:
            logger.debug("      -> MATCH SUCCESS: Coordinate match within tolerance")
        else:
            logger.debug("      -> MATCH FAILED: Coordinates too far apart")

        return coord_match

    def _validate_element_state_consistency(self):
        """Validate the consistency of element state after matching operations."""
        logger.debug("\n=== ELEMENT STATE CONSISTENCY VALIDATION ===")

        # Check component consistency
        logger.debug("DEBUG: Validating %s components...", len(self.components))
        component_issues = []

        for i, comp in enumerate(self.components):
            if not isinstance(comp, dict):
                component_issues.append(f"Component {i}: Not a dict ({type(comp)})")
                continue

            # Check required fields
            if not comp.get('component_type'):
                component_issues.append(f"Component {i}: Missing component_type")
            if comp.get('x') is None or comp.get('y') is None:
                component_issues.append(f"Component {i}: Missing coordinates")
            if not comp.get('_element_id'):
                component_issues.append(f"Component {i}: Missing _element_id")

            # Check coordinate consistency
            try:
                x, y = float(comp.get('x', 0)), float(comp.get('y', 0))
                if abs(x) > 50000 or abs(y) > 50000:  # Sanity check for extreme coordinates
                    component_issues.append(f"Component {i}: Extreme coordinates ({x}, {y})")
            except (ValueError, TypeError):
                component_issues.append(f"Component {i}: Invalid coordinate types")

        # Check segment consistency
        logger.debug("DEBUG: Validating %s segments...", len(self.segments))
        segment_issues = []

        for i, seg in enumerate(self.segments):
            if not isinstance(seg, dict):
                segment_issues.append(f"Segment {i}: Not a dict ({type(seg)})")
                continue

            # Check coordinates
            coord_keys = ['start_x', 'start_y', 'end_x', 'end_y']
            missing_coords = [key for key in coord_keys if seg.get(key) is None]
            if missing_coords:
                segment_issues.append(f"Segment {i}: Missing coordinates: {missing_coords}")

            # Check endpoint linking consistency
            from_comp = seg.get('from_component')
            to_comp = seg.get('to_component')

            if from_comp and from_comp not in self.components:
                segment_issues.append(f"Segment {i}: from_component not in overlay components list")
            if to_comp and to_comp not in self.components:
                segment_issues.append(f"Segment {i}: to_component not in overlay components list")

        # Check base cache consistency
        logger.debug("DEBUG: Validating base cache consistency...")
        cache_issues = []

        if len(self._base_components) != len(self.components):
            cache_issues.append(f"Base components cache size mismatch: {len(self._base_components)} vs {len(self.components)}")
        if len(self._base_segments) != len(self.segments):
            cache_issues.append(f"Base segments cache size mismatch: {len(self._base_segments)} vs {len(self.segments)}")

        # Check path mapping consistency
        logger.debug("DEBUG: Validating path element mappings...")
        mapping_issues = []

        for path_id, mapping in self.path_element_mapping.items():
            registered_comps = mapping.get('components', [])
            registered_segs = mapping.get('segments', [])

            # Check if registered elements are still in overlay
            for comp in registered_comps:
                if comp not in self.components:
                    mapping_issues.append(f"Path {path_id}: Registered component not in overlay")
            for seg in registered_segs:
                if seg not in self.segments:
                    mapping_issues.append(f"Path {path_id}: Registered segment not in overlay")

        # Report validation results
        total_issues = len(component_issues) + len(segment_issues) + len(cache_issues) + len(mapping_issues)

        if total_issues == 0:
            logger.debug("DEBUG: STATE VALIDATION PASSED - All elements consistent")
        else:
            logger.debug("\n!!! STATE VALIDATION FAILED - %s issues found !!!", total_issues)

            if component_issues:
                logger.debug("\nComponent Issues:")
                for issue in component_issues[:5]:  # Limit output
                    logger.debug("  - %s", issue)
                if len(component_issues) > 5:
                    logger.debug("  ... and %s more", len(component_issues) - 5)

            if segment_issues:
                logger.debug("\nSegment Issues:")
                for issue in segment_issues[:5]:
                    logger.debug("  - %s", issue)
                if len(segment_issues) > 5:
                    logger.debug("  ... and %s more", len(segment_issues) - 5)

            if cache_issues:
                logger.debug("\nCache Issues:")
                for issue in cache_issues:
                    logger.debug("  - %s", issue)

            if mapping_issues:
                logger.debug("\nMapping Issues:")
                for issue in mapping_issues:
                    logger.debug("  - %s", issue)

        logger.debug("=== STATE CONSISTENCY VALIDATION COMPLETE ===\n")

    def _analyze_error_isolation_issues(self):
        """Analyze potential error isolation issues in element matching strategies."""
        logger.debug("\n=== ERROR ISOLATION ANALYSIS ===")

        # Analyze component matching strategy failures
        logger.debug("\nAnalyzing Component Matching Strategy Isolation:")

        strategy_failures = {
            'db_id_matches': 0,
            'element_id_matches': 0,
            'coordinate_matches': 0,
            'total_failures': 0
        }

        # Check how many components have each type of identifier
        db_id_components = 0
        elem_id_components = 0
        coord_only_components = 0

        for comp in self.components:
            if isinstance(comp, dict):
                has_db_id = bool(comp.get('db_component_id') or comp.get('hvac_component_id'))
                has_elem_id = bool(comp.get('_element_id'))
                has_coords = bool(comp.get('x') is not None and comp.get('y') is not None)

                if has_db_id:
                    db_id_components += 1
                if has_elem_id:
                    elem_id_components += 1
                if has_coords and not has_db_id and not has_elem_id:
                    coord_only_components += 1

        logger.debug("  Components with DB IDs: %s/%s", db_id_components, len(self.components))
        logger.debug("  Components with Element IDs: %s/%s", elem_id_components, len(self.components))
        logger.debug("  Components with coordinates only: %s/%s", coord_only_components, len(self.components))

        # Analyze segment matching strategies
        logger.debug("\nAnalyzing Segment Matching Strategy Isolation:")

        db_id_segments = 0
        elem_id_segments = 0
        coord_only_segments = 0
        linked_segments = 0

        for seg in self.segments:
            if isinstance(seg, dict):
                has_db_id = bool(seg.get('db_segment_id') or seg.get('hvac_segment_id'))
                has_elem_id = bool(seg.get('_element_id'))
                has_coords = all(seg.get(k) is not None for k in ['start_x', 'start_y', 'end_x', 'end_y'])
                has_endpoints = bool(seg.get('from_component') or seg.get('to_component'))

                if has_db_id:
                    db_id_segments += 1
                if has_elem_id:
                    elem_id_segments += 1
                if has_coords and not has_db_id and not has_elem_id:
                    coord_only_segments += 1
                if has_endpoints:
                    linked_segments += 1

        logger.debug("  Segments with DB IDs: %s/%s", db_id_segments, len(self.segments))
        logger.debug("  Segments with Element IDs: %s/%s", elem_id_segments, len(self.segments))
        logger.debug("  Segments with coordinates only: %s/%s", coord_only_segments, len(self.segments))
        logger.debug("  Segments with endpoint links: %s/%s", linked_segments, len(self.segments))

        # Identify potential error cascade scenarios
        logger.debug("\nPotential Error Cascade Scenarios:")

        error_scenarios = []

        if coord_only_components > 0:
            error_scenarios.append(f"Risk: {coord_only_components} components rely solely on coordinate matching")
        if coord_only_segments > 0:
            error_scenarios.append(f"Risk: {coord_only_segments} segments rely solely on coordinate matching")
        if linked_segments < len(self.segments) * 0.8:  # Less than 80% linked
            unlinked_pct = (len(self.segments) - linked_segments) / len(self.segments) * 100
            error_scenarios.append(f"Risk: {unlinked_pct:.1f}% of segments are not linked to endpoint components")

        # Check for missing critical identifiers
        missing_elem_ids = len([c for c in self.components if isinstance(c, dict) and not c.get('_element_id')])
        if missing_elem_ids > 0:
            error_scenarios.append(f"Risk: {missing_elem_ids} components missing element IDs")

        missing_seg_elem_ids = len([s for s in self.segments if isinstance(s, dict) and not s.get('_element_id')])
        if missing_seg_elem_ids > 0:
            error_scenarios.append(f"Risk: {missing_seg_elem_ids} segments missing element IDs")

        # Check for coordinate normalization issues
        extreme_coords = 0
        for comp in self.components:
            if isinstance(comp, dict):
                x, y = comp.get('x', 0), comp.get('y', 0)
                zoom = comp.get('saved_zoom', 1.0)
                if abs(x) > 10000 or abs(y) > 10000 or zoom <= 0 or zoom > 10:
                    extreme_coords += 1
        if extreme_coords > 0:
            error_scenarios.append(f"Risk: {extreme_coords} components have extreme coordinates or zoom values")

        if error_scenarios:
            logger.debug("\n!!! POTENTIAL ERROR ISOLATION ISSUES FOUND !!!")
            for i, scenario in enumerate(error_scenarios, 1):
                logger.debug("  %s. %s", i, scenario)
        else:
            logger.debug("\n✓ No major error isolation issues detected")

        logger.debug("\n=== ERROR ISOLATION ANALYSIS COMPLETE ===\n")

    def generate_element_matching_debug_report(self):
        """Generate a comprehensive debug report for element matching."""
        logger.debug("%s", '\n' + '=' * 80)
        logger.debug("COMPREHENSIVE ELEMENT MATCHING DEBUG REPORT")
        logger.debug("%s", '=' * 80)

        logger.debug("\nOVERVIEW:")
        logger.debug("  Components: %s", len(self.components))
        logger.debug("  Segments: %s", len(self.segments))
        logger.debug("  Measurements: %s", len(self.measurements))
        logger.debug("  Path Mappings: %s", len(self.path_element_mapping))
        logger.debug("  Current Zoom: %s", self._current_zoom_factor)

        # Run all validation and analysis
        self._validate_element_state_consistency()
        self._analyze_error_isolation_issues()

        logger.debug("%s", '\n' + '=' * 80)
        logger.debug("END OF ELEMENT MATCHING DEBUG REPORT")
        logger.debug("%s", '=' * 80 + '\n')

    def _segments_match(self, seg1: dict, seg2: dict) -> bool:
        """Check if two segments represent the same element.
        Normalizes coordinates to base (zoom=1.0) before comparison.
        """
        # First try matching by DB segment ID
        db_id1 = seg1.get('db_segment_id') or seg1.get('hvac_segment_id')
        db_id2 = seg2.get('db_segment_id') or seg2.get('hvac_segment_id')
        if db_id1 and db_id2 and db_id1 == db_id2:
            return True
        
        # Normalize to base coordinates for comparison
        z1 = seg1.get('saved_zoom') or 1.0
        z2 = seg2.get('saved_zoom') or 1.0
        
        base_sx1 = seg1.get('start_x', 0) / z1
        base_sy1 = seg1.get('start_y', 0) / z1
        base_ex1 = seg1.get('end_x', 0) / z1
        base_ey1 = seg1.get('end_y', 0) / z1
        
        base_sx2 = seg2.get('start_x', 0) / z2
        base_sy2 = seg2.get('start_y', 0) / z2
        base_ex2 = seg2.get('end_x', 0) / z2
        base_ey2 = seg2.get('end_y', 0) / z2
        
        return (abs(base_sx1 - base_sx2) < 5 and
                abs(base_sy1 - base_sy2) < 5 and
                abs(base_ex1 - base_ex2) < 5 and
                abs(base_ey1 - base_ey2) < 5)

    # ---------------------- Utilities ----------------------
    def relink_all_segment_endpoints(self, threshold_px: int = 20) -> int:
        """Relink all segment endpoints to nearby components.
        
        This should be called after loading elements from database to ensure
        segment endpoints are properly connected to components even if
        coordinates drifted slightly during save/reload cycles.
        
        Args:
            threshold_px: Maximum distance in pixels to snap endpoints to components
            
        Returns:
            Number of endpoints relinked
        """
        relinked_count = 0
        
        for seg in self.segments:
            # Check start endpoint
            if seg.get('from_component') is None:
                start_x = seg.get('start_x', 0)
                start_y = seg.get('start_y', 0)
                nearest_comp = self._find_nearest_component(start_x, start_y, threshold_px)
                if nearest_comp is not None:
                    seg['from_component'] = nearest_comp
                    seg['from_element_id'] = nearest_comp.get('_element_id')
                    seg['from_db_component_id'] = nearest_comp.get('db_component_id') or nearest_comp.get('hvac_component_id')
                    # Snap endpoint to component center
                    seg['start_x'] = int(nearest_comp.get('x', start_x))
                    seg['start_y'] = int(nearest_comp.get('y', start_y))
                    relinked_count += 1
            
            # Check end endpoint
            if seg.get('to_component') is None:
                end_x = seg.get('end_x', 0)
                end_y = seg.get('end_y', 0)
                nearest_comp = self._find_nearest_component(end_x, end_y, threshold_px)
                if nearest_comp is not None:
                    seg['to_component'] = nearest_comp
                    seg['to_element_id'] = nearest_comp.get('_element_id')
                    seg['to_db_component_id'] = nearest_comp.get('db_component_id') or nearest_comp.get('hvac_component_id')
                    # Snap endpoint to component center
                    seg['end_x'] = int(nearest_comp.get('x', end_x))
                    seg['end_y'] = int(nearest_comp.get('y', end_y))
                    relinked_count += 1
            
            # Recompute length if any endpoint was relinked
            if relinked_count > 0:
                try:
                    self._recompute_segment_length(seg)
                except Exception:
                    pass
        
        return relinked_count

    def attach_component_to_nearby_segments(self, component, threshold_px=20):
        """Attach a newly placed component to any nearby segment endpoints.
        
        This allows placing components after segments have been drawn, and the
        segments will automatically connect to the new component.
        """
        comp_x = component.get('x', 0)
        comp_y = component.get('y', 0)
        comp_id = component.get('_element_id', 'unknown')
        comp_db_id = component.get('db_component_id') or component.get('hvac_component_id')
        attached_count = 0
        
        for seg in self.segments:
            start_x = seg.get('start_x', 0)
            start_y = seg.get('start_y', 0)
            end_x = seg.get('end_x', 0)
            end_y = seg.get('end_y', 0)
            
            start_dist = ((comp_x - start_x) ** 2 + (comp_y - start_y) ** 2) ** 0.5
            if start_dist <= threshold_px and seg.get('from_component') is None:
                seg['from_component'] = component
                seg['from_element_id'] = comp_id
                if comp_db_id:
                    seg['from_db_component_id'] = comp_db_id
                # Also snap the segment endpoint to the component center
                seg['start_x'] = comp_x
                seg['start_y'] = comp_y
                attached_count += 1
                try:
                    self._recompute_segment_length(seg)
                except Exception:
                    pass
                continue
            
            end_dist = ((comp_x - end_x) ** 2 + (comp_y - end_y) ** 2) ** 0.5
            if end_dist <= threshold_px and seg.get('to_component') is None:
                seg['to_component'] = component
                seg['to_element_id'] = comp_id
                if comp_db_id:
                    seg['to_db_component_id'] = comp_db_id
                # Also snap the segment endpoint to the component center
                seg['end_x'] = comp_x
                seg['end_y'] = comp_y
                attached_count += 1
                try:
                    self._recompute_segment_length(seg)
                except Exception:
                    pass

    def draw_grid(self, painter):
        pen = QPen(QColor(200, 200, 200), 1, Qt.DotLine)
        painter.setPen(pen)
        for x in range(0, self.width(), 50):
            painter.drawLine(x, 0, x, self.height())
        for y in range(0, self.height(), 50):
            painter.drawLine(0, y, self.width(), y)

    def register_path_elements(self, path_id, components, segments):
        """Register components and segments as belonging to a saved path.

        This prevents them from being cleared by clear_unsaved_elements().
        Uses element IDs for reliable matching, falling back to coordinate matching.
        """
        import time
        registration_start_time = time.time()

        def _same_page(a: dict, b: dict) -> bool:
            """Only match elements on the same page when both are known."""
            try:
                a_page = a.get('page_number')
                b_page = b.get('page_number')
            except Exception:
                return True
            if a_page is None or b_page is None:
                return True
            return a_page == b_page
        

        logger.debug("\n=== PATH ELEMENT REGISTRATION DEBUG: Path %s ===\n", path_id)
        logger.debug("DEBUG: Registering %s components and %s segments", len(components or []), len(segments or []))

        if path_id not in self.path_element_mapping:
            self.path_element_mapping[path_id] = {'components': [], 'segments': []}
            logger.debug("DEBUG: Created new path mapping for %s", path_id)
        else:
            logger.debug("DEBUG: Using existing path mapping for %s", path_id)

        # Store references to the actual overlay element objects
        registered_components = []
        registered_segments = []

        logger.debug("\n--- Registering Components ---")
        # Register components by finding matching objects in our overlay
        for comp_idx, comp in enumerate(components or []):
            comp_type = comp.get('component_type', 'unknown')
            comp_pos = f"({comp.get('x', 0)}, {comp.get('y', 0)})"
            comp_elem_id = comp.get('_element_id')
            comp_db_id = comp.get('db_component_id') or comp.get('hvac_component_id')

            logger.debug("\nDEBUG: Component %s - %s at %s", comp_idx, comp_type, comp_pos)
            logger.debug("  Element ID: %s", comp_elem_id)
            logger.debug("  DB ID: %s", comp_db_id)

            # Strategy 1: Direct reference check
            if comp in self.components:
                registered_components.append(comp)
                logger.debug("  -> STRATEGY 1 SUCCESS: Direct reference match")
                continue
            else:
                logger.debug("  -> STRATEGY 1 FAILED: Not in direct references")

            # Strategy 2: Element ID matching
            found = False
            if comp_elem_id:
                logger.debug("  -> STRATEGY 2: Searching by element ID '%s'", comp_elem_id)
                for overlay_idx, overlay_comp in enumerate(self.components):
                    if not _same_page(overlay_comp, comp):
                        continue
                    if overlay_comp.get('_element_id') == comp_elem_id:
                        registered_components.append(overlay_comp)
                        found = True
                        overlay_type = overlay_comp.get('component_type', 'unknown')
                        overlay_pos = f"({overlay_comp.get('x', 0)}, {overlay_comp.get('y', 0)})"
                        logger.debug("    -> STRATEGY 2 SUCCESS: Found overlay component %s [%s] at %s", overlay_idx, overlay_type, overlay_pos)
                        break
                if not found:
                    logger.debug("    -> STRATEGY 2 FAILED: No element ID match found")
            else:
                logger.debug("  -> STRATEGY 2 SKIPPED: No element ID available")

            # Strategy 3: Coordinate/type matching
            if not found:
                logger.debug("  -> STRATEGY 3: Coordinate/type matching")
                match_attempts = 0
                for overlay_idx, overlay_comp in enumerate(self.components):
                    if not _same_page(overlay_comp, comp):
                        continue
                    match_attempts += 1
                    if self._components_match(overlay_comp, comp):
                        registered_components.append(overlay_comp)
                        found = True
                        overlay_type = overlay_comp.get('component_type', 'unknown')
                        overlay_pos = f"({overlay_comp.get('x', 0)}, {overlay_comp.get('y', 0)})"
                        logger.debug("    -> STRATEGY 3 SUCCESS: Coordinate match after %s attempts -> overlay %s [%s] at %s", match_attempts, overlay_idx, overlay_type, overlay_pos)
                        break
                if not found:
                    logger.debug("    -> STRATEGY 3 FAILED: No coordinate match after %s attempts", match_attempts)

            if not found:
                logger.debug("  -> ALL STRATEGIES FAILED: Could not find overlay match for %s at %s", comp_type, comp_pos)
                logger.debug("     Available overlay components: %s total", len(self.components))
                if len(self.components) <= 5:
                    for i, oc in enumerate(self.components):
                        oc_type = oc.get('component_type', 'unknown') if isinstance(oc, dict) else str(type(oc))
                        oc_pos = f"({oc.get('x', 0)}, {oc.get('y', 0)})" if isinstance(oc, dict) else "N/A"
                        oc_elem_id = oc.get('_element_id', 'none') if isinstance(oc, dict) else "N/A"
                        logger.debug("       [%s] %s at %s elem_id:%s", i, oc_type, oc_pos, oc_elem_id)

        logger.debug("\n--- Registering Segments ---")
        # Register segments by finding matching objects in our overlay
        for seg_idx, seg in enumerate(segments or []):
            seg_coords = f"{seg.get('start_x', 0)},{seg.get('start_y', 0)} -> {seg.get('end_x', 0)},{seg.get('end_y', 0)}"
            seg_elem_id = seg.get('_element_id')
            seg_db_id = seg.get('db_segment_id') or seg.get('hvac_segment_id')

            logger.debug("\nDEBUG: Segment %s - [%s]", seg_idx, seg_coords)
            logger.debug("  Element ID: %s", seg_elem_id)
            logger.debug("  DB ID: %s", seg_db_id)

            # Strategy 1: Direct reference check
            if seg in self.segments:
                registered_segments.append(seg)
                logger.debug("  -> STRATEGY 1 SUCCESS: Direct reference match")
                continue
            else:
                logger.debug("  -> STRATEGY 1 FAILED: Not in direct references")

            # Strategy 2: Element ID matching
            found = False
            if seg_elem_id:
                logger.debug("  -> STRATEGY 2: Searching by element ID '%s'", seg_elem_id)
                for overlay_idx, overlay_seg in enumerate(self.segments):
                    if not _same_page(overlay_seg, seg):
                        continue
                    if overlay_seg.get('_element_id') == seg_elem_id:
                        registered_segments.append(overlay_seg)
                        found = True
                        overlay_coords = f"{overlay_seg.get('start_x', 0)},{overlay_seg.get('start_y', 0)} -> {overlay_seg.get('end_x', 0)},{overlay_seg.get('end_y', 0)}"
                        logger.debug("    -> STRATEGY 2 SUCCESS: Found overlay segment %s [%s]", overlay_idx, overlay_coords)
                        break
                if not found:
                    logger.debug("    -> STRATEGY 2 FAILED: No element ID match found")
            else:
                logger.debug("  -> STRATEGY 2 SKIPPED: No element ID available")

            # Strategy 3: Coordinate matching
            if not found:
                logger.debug("  -> STRATEGY 3: Coordinate matching")
                match_attempts = 0
                for overlay_idx, overlay_seg in enumerate(self.segments):
                    if not _same_page(overlay_seg, seg):
                        continue
                    match_attempts += 1
                    if self._segments_match(overlay_seg, seg):
                        registered_segments.append(overlay_seg)
                        found = True
                        overlay_coords = f"{overlay_seg.get('start_x', 0)},{overlay_seg.get('start_y', 0)} -> {overlay_seg.get('end_x', 0)},{overlay_seg.get('end_y', 0)}"
                        logger.debug("    -> STRATEGY 3 SUCCESS: Coordinate match after %s attempts -> overlay %s [%s]", match_attempts, overlay_idx, overlay_coords)
                        break
                if not found:
                    logger.debug("    -> STRATEGY 3 FAILED: No coordinate match after %s attempts", match_attempts)

            if not found:
                logger.debug("  -> ALL STRATEGIES FAILED: Could not find overlay match for segment [%s]", seg_coords)
                logger.debug("     Available overlay segments: %s total", len(self.segments))
                if len(self.segments) <= 5:
                    for i, os in enumerate(self.segments):
                        if isinstance(os, dict):
                            os_coords = f"{os.get('start_x', 0)},{os.get('start_y', 0)} -> {os.get('end_x', 0)},{os.get('end_y', 0)}"
                            os_elem_id = os.get('_element_id', 'none')
                            logger.debug("       [%s] %s elem_id:%s", i, os_coords, os_elem_id)
                        else:
                            logger.debug("       [%s] %s (not dict)", i, type(os))

        # Store the registered elements
        self.path_element_mapping[path_id]['components'] = registered_components
        self.path_element_mapping[path_id]['segments'] = registered_segments

        logger.debug("\n--- Registration Summary ---")
        logger.debug("DEBUG: Path %s registration complete:", path_id)
        logger.debug("  Components: %s requested -> %s registered", len(components or []), len(registered_components))
        logger.debug("  Segments: %s requested -> %s registered", len(segments or []), len(registered_segments))

        # Detailed element ID logging
        if registered_components:
            comp_details = []
            for i, c in enumerate(registered_components):
                elem_id = c.get('_element_id', f'obj_{id(c)}')
                comp_type = c.get('component_type', 'unknown')
                comp_details.append(f"{comp_type}[{elem_id}]")
            logger.debug("  Registered component details: %s", ', '.join(comp_details))

        if registered_segments:
            seg_details = []
            for i, s in enumerate(registered_segments):
                elem_id = s.get('_element_id', f'obj_{id(s)}')
                coords = f"{s.get('start_x', 0)},{s.get('start_y', 0)}->{s.get('end_x', 0)},{s.get('end_y', 0)}"
                seg_details.append(f"[{coords}][{elem_id}]")
            logger.debug("  Registered segment details: %s", ', '.join(seg_details))

        # Check for registration failures
        comp_failures = len(components or []) - len(registered_components)
        seg_failures = len(segments or []) - len(registered_segments)
        if comp_failures > 0 or seg_failures > 0:
            logger.warning(
                "Path %s registration failures: %s component(s), %s segment(s); "
                "these elements may be cleared incorrectly later",
                path_id, comp_failures, seg_failures)

        # Add performance timing for registration
        registration_end_time = time.time()
        logger.debug("DEBUG: PERFORMANCE - Path %s registration took %.1fms", path_id, (registration_end_time - registration_start_time) * 1000)

        logger.debug("\n=== PATH ELEMENT REGISTRATION DEBUG: Complete ===\n")
        self.update()
    
    def disable_clearing_temporarily(self):
        """Disable clearing of unsaved elements temporarily (e.g., during save operations)"""
        self._clearing_disabled = True
        logger.debug("DEBUG: Clearing disabled")
    
    def enable_clearing(self):
        """Re-enable clearing of unsaved elements"""
        self._clearing_disabled = False
        logger.debug("DEBUG: Clearing re-enabled")

    def set_visible_paths(self, visible_path_ids):
        self.visible_paths = {pid: True for pid in visible_path_ids}
        self.update()

    def clear_path_registrations(self):
        self.path_element_mapping.clear()
        self.visible_paths.clear()
        self.update()

    def toggle_grid(self):
        self.show_grid = not self.show_grid
        self.update()

    def toggle_measurements(self):
        self.show_measurements = not self.show_measurements
        self.update()

    def clear_measurements(self):
        self.measurements.clear()
        self._base_measurements.clear()
        self._base_dirty = True
        self.update()

    # ---------------------- Silencer Placement Mode ----------------------

    def enter_silencer_placement_mode(self, path_id: int, silencer_data: dict):
        """
        Enter silencer placement mode for dragging a silencer along a path.

        Args:
            path_id: The HVAC path ID to place the silencer on
            silencer_data: Dict containing:
                - component_id: HVACComponent ID of the silencer
                - product_id: SilencerProduct ID (optional)
                - product_length: Physical length in inches (for rendering)
                - is_elbow: True for elbow silencer, False for straight
                - position_on_path: Current position (0.0-1.0) for straight
                - elbow_component_id: Current elbow ID for elbow silencers
                - insertion_loss_500: For display label
                - model_number: For display label
        """
        self._silencer_placement_mode = True
        self._silencer_placement_data = silencer_data
        self._silencer_locked_path_id = path_id
        self._silencer_is_elbow_type = silencer_data.get('is_elbow', False)

        # Store original position for revert
        if self._silencer_is_elbow_type:
            self._silencer_original_elbow_id = silencer_data.get('elbow_component_id')
            self._silencer_snapped_elbow_id = self._silencer_original_elbow_id
            self._silencer_original_position = None
        else:
            self._silencer_original_position = silencer_data.get('position_on_path', 0.5)
            self._silencer_drag_position = self._silencer_original_position
            self._silencer_original_elbow_id = None

        # Initialize debounce timer
        self._silencer_recalc_timer = QTimer()
        self._silencer_recalc_timer.setSingleShot(True)
        self._silencer_recalc_timer.setInterval(150)  # 150ms debounce
        self._silencer_recalc_timer.timeout.connect(self._emit_silencer_recalculate)

        self.update()

    def exit_silencer_placement_mode(self, save: bool = True):
        """
        Exit silencer placement mode.

        Args:
            save: If True, emit placement_finished with final position.
                  If False, emit placement_cancelled (revert to original).
        """
        if not self._silencer_placement_mode:
            return

        # Stop and clean up timer
        if self._silencer_recalc_timer:
            self._silencer_recalc_timer.stop()
            self._silencer_recalc_timer = None

        if save:
            # Emit final position for database persistence
            position_data = {
                'component_id': self._silencer_placement_data.get('component_id'),
                'path_id': self._silencer_locked_path_id,
            }
            if self._silencer_is_elbow_type:
                position_data['elbow_component_id'] = self._silencer_snapped_elbow_id
                position_data['position_on_path'] = None
            else:
                position_data['position_on_path'] = self._silencer_drag_position
                position_data['elbow_component_id'] = None

            self.silencer_placement_finished.emit(position_data)
        else:
            self.silencer_placement_cancelled.emit()

        # Reset state
        self._silencer_placement_mode = False
        self._silencer_placement_data = None
        self._silencer_locked_path_id = None
        self._silencer_drag_position = 0.0
        self._silencer_snapped_elbow_id = None
        self._silencer_original_position = None
        self._silencer_original_elbow_id = None
        self._silencer_is_elbow_type = False

        self.update()

    def is_silencer_placement_mode(self) -> bool:
        """Check if silencer placement mode is active"""
        return self._silencer_placement_mode

    def _emit_silencer_recalculate(self):
        """Emit signal for recalculation (called by debounce timer)"""
        if not self._silencer_placement_mode:
            return

        position_data = {
            'component_id': self._silencer_placement_data.get('component_id'),
            'path_id': self._silencer_locked_path_id,
        }
        if self._silencer_is_elbow_type:
            position_data['elbow_component_id'] = self._silencer_snapped_elbow_id
            position_data['position_on_path'] = None
        else:
            position_data['position_on_path'] = self._silencer_drag_position
            position_data['elbow_component_id'] = None

        self.silencer_position_changed.emit(position_data)

    def _handle_silencer_press(self, point: QPoint):
        """Handle mouse press during silencer placement mode"""
        # Start drag tracking
        self._drag_active = True
        self._drag_last_point = point

    def _handle_silencer_drag(self, point: QPoint):
        """Handle mouse drag during silencer placement mode"""
        if not self._drag_active:
            return

        if self._silencer_is_elbow_type:
            # Elbow silencer: snap to nearby elbows
            self._silencer_snapped_elbow_id = self._find_snap_elbow(point)
        else:
            # Straight silencer: calculate position along path
            self._silencer_drag_position = self._calculate_position_on_path(point)

        # Start debounce timer for recalculation
        if self._silencer_recalc_timer:
            self._silencer_recalc_timer.start()

        self.update()

    def _handle_silencer_release(self, point: QPoint):
        """Handle mouse release during silencer placement mode"""
        self._drag_active = False
        self._drag_last_point = None

        # Validate elbow placement
        if self._silencer_is_elbow_type and self._silencer_snapped_elbow_id is None:
            # Invalid placement - emit blocked signal
            self.placement_blocked.emit({
                'reason': 'Elbow silencer must be placed on an elbow component',
                'type': 'elbow_silencer_invalid'
            })
            return

        # Valid placement - exit mode with save
        self.exit_silencer_placement_mode(save=True)

    def _calculate_position_on_path(self, point: QPoint) -> float:
        """
        Calculate normalized position (0.0-1.0) along path for a given screen point.

        Projects the mouse position onto the path segments and returns the
        cumulative position as a fraction of total path length.
        """
        if self._silencer_locked_path_id is None:
            return 0.5

        mapping = self.path_element_mapping.get(self._silencer_locked_path_id, {})
        segments = mapping.get('segments', [])

        if not segments:
            return 0.5

        # Calculate total path length and find closest point
        total_length = 0.0
        segment_lengths = []

        for seg in segments:
            start_x = seg.get('start_x', 0)
            start_y = seg.get('start_y', 0)
            end_x = seg.get('end_x', 0)
            end_y = seg.get('end_y', 0)

            length = ((end_x - start_x) ** 2 + (end_y - start_y) ** 2) ** 0.5
            segment_lengths.append(length)
            total_length += length

        if total_length == 0:
            return 0.5

        # Find closest point on any segment
        best_position = 0.5
        min_distance = float('inf')
        cumulative_length = 0.0

        for i, seg in enumerate(segments):
            start_x = seg.get('start_x', 0)
            start_y = seg.get('start_y', 0)
            end_x = seg.get('end_x', 0)
            end_y = seg.get('end_y', 0)

            # Project point onto segment
            seg_len = segment_lengths[i]
            if seg_len == 0:
                continue

            # Vector from start to end
            dx = end_x - start_x
            dy = end_y - start_y

            # Vector from start to point
            px = point.x() - start_x
            py = point.y() - start_y

            # Project point onto line (0.0 to 1.0 along segment)
            t = max(0.0, min(1.0, (px * dx + py * dy) / (seg_len * seg_len)))

            # Closest point on segment
            closest_x = start_x + t * dx
            closest_y = start_y + t * dy

            # Distance to closest point
            dist = ((point.x() - closest_x) ** 2 + (point.y() - closest_y) ** 2) ** 0.5

            if dist < min_distance:
                min_distance = dist
                # Calculate cumulative position
                position_on_segment = t * seg_len
                best_position = (cumulative_length + position_on_segment) / total_length

            cumulative_length += seg_len

        return max(0.0, min(1.0, best_position))

    def _find_snap_elbow(self, point: QPoint) -> Optional[int]:
        """
        Find elbow component within snap radius of point.

        Args:
            point: Screen coordinates to check

        Returns:
            Component ID of snapped elbow, or None if no elbow within range
        """
        if self._silencer_locked_path_id is None:
            return None

        mapping = self.path_element_mapping.get(self._silencer_locked_path_id, {})
        path_components = mapping.get('components', [])

        # 30px screen-space snap radius
        snap_radius = 30

        for comp in path_components:
            # Only snap to elbow components
            comp_type = comp.get('component_type', '')
            if 'elbow' not in comp_type.lower():
                continue

            comp_x = comp.get('x', 0)
            comp_y = comp.get('y', 0)

            distance = ((point.x() - comp_x) ** 2 + (point.y() - comp_y) ** 2) ** 0.5

            if distance <= snap_radius:
                # Return the component's database ID
                return comp.get('db_component_id') or comp.get('hvac_component_id') or comp.get('id')

        return None

    def _get_silencer_position_on_segments(self) -> Optional[dict]:
        """
        Get the screen coordinates and rotation for rendering the silencer.

        Returns dict with:
            - x, y: Center position
            - angle: Rotation angle in degrees
            - spans_boundary: True if silencer spans segment boundary
            - segments: List of segment data if spanning boundary
        """
        if not self._silencer_placement_mode or self._silencer_locked_path_id is None:
            return None

        if self._silencer_is_elbow_type:
            # For elbow silencers, return the elbow component position
            if self._silencer_snapped_elbow_id is None:
                return None

            mapping = self.path_element_mapping.get(self._silencer_locked_path_id, {})
            for comp in mapping.get('components', []):
                comp_id = comp.get('db_component_id') or comp.get('hvac_component_id') or comp.get('id')
                if comp_id == self._silencer_snapped_elbow_id:
                    return {
                        'x': comp.get('x', 0),
                        'y': comp.get('y', 0),
                        'is_elbow': True,
                        'elbow_component': comp
                    }
            return None

        # For straight silencers, calculate position along path
        mapping = self.path_element_mapping.get(self._silencer_locked_path_id, {})
        segments = mapping.get('segments', [])

        if not segments:
            return None

        # Calculate total path length
        total_length = 0.0
        segment_data = []

        for seg in segments:
            start_x = seg.get('start_x', 0)
            start_y = seg.get('start_y', 0)
            end_x = seg.get('end_x', 0)
            end_y = seg.get('end_y', 0)

            length = ((end_x - start_x) ** 2 + (end_y - start_y) ** 2) ** 0.5
            segment_data.append({
                'start_x': start_x, 'start_y': start_y,
                'end_x': end_x, 'end_y': end_y,
                'length': length,
                'cumulative_start': total_length
            })
            total_length += length

        if total_length == 0:
            return None

        # Find position along path
        target_distance = self._silencer_drag_position * total_length

        for i, seg in enumerate(segment_data):
            seg_end = seg['cumulative_start'] + seg['length']

            if target_distance <= seg_end or i == len(segment_data) - 1:
                # Position is on this segment
                distance_into_seg = target_distance - seg['cumulative_start']
                t = distance_into_seg / seg['length'] if seg['length'] > 0 else 0

                x = seg['start_x'] + t * (seg['end_x'] - seg['start_x'])
                y = seg['start_y'] + t * (seg['end_y'] - seg['start_y'])

                # Calculate angle
                import math
                angle = math.degrees(math.atan2(
                    seg['end_y'] - seg['start_y'],
                    seg['end_x'] - seg['start_x']
                ))

                return {
                    'x': x,
                    'y': y,
                    'angle': angle,
                    'is_elbow': False,
                    'segment_index': i,
                    'spans_boundary': False,  # TODO: implement boundary spanning
                }

        return None

    def _draw_silencer_placement(self, painter: QPainter):
        """Draw the silencer being placed on the path"""
        import math

        pos_data = self._get_silencer_position_on_segments()
        if pos_data is None:
            # If elbow type with no snap, still draw invalid indicator
            if self._silencer_is_elbow_type:
                return
            return

        # Get silencer dimensions from placement data
        product_length = self._silencer_placement_data.get('product_length', 36)  # inches
        product_width = self._silencer_placement_data.get('product_width', 12)  # inches

        # Convert to pixels using scale manager
        try:
            length_pixels = self.scale_manager.real_to_pixels(product_length / 12.0)  # convert to feet
            width_pixels = self.scale_manager.real_to_pixels(product_width / 12.0)
        except Exception:
            length_pixels = 60
            width_pixels = 20

        # Minimum size for visibility
        length_pixels = max(40, length_pixels)
        width_pixels = max(15, width_pixels)

        if pos_data.get('is_elbow'):
            self._draw_elbow_silencer(painter, pos_data, length_pixels, width_pixels)
        else:
            self._draw_straight_silencer(painter, pos_data, length_pixels, width_pixels)

    def _draw_straight_silencer(self, painter: QPainter, pos_data: dict,
                                 length_pixels: float, width_pixels: float):
        """Draw a straight silencer as a rotated red rectangle"""
        from PySide6.QtCore import QRectF

        x = pos_data['x']
        y = pos_data['y']
        angle = pos_data.get('angle', 0)

        # Save painter state
        painter.save()

        # Translate to center and rotate
        painter.translate(x, y)
        painter.rotate(angle)

        # Draw filled red rectangle centered at origin
        half_length = length_pixels / 2
        half_width = width_pixels / 2

        # Set silencer colors (red theme)
        pen = QPen(QColor(139, 0, 0), 2)  # Dark red outline
        brush = QBrush(QColor(220, 60, 60, 180))  # Semi-transparent red fill
        painter.setPen(pen)
        painter.setBrush(brush)

        # Draw rectangle
        rect = QRectF(-half_length, -half_width, length_pixels, width_pixels)
        painter.drawRect(rect)

        # Draw label
        painter.rotate(-angle)  # Rotate back for text
        model_number = self._silencer_placement_data.get('model_number', 'Silencer')
        insertion_loss = self._silencer_placement_data.get('insertion_loss_500', 0)
        label = f"{model_number}"
        if insertion_loss:
            label += f" ({insertion_loss:.0f}dB)"

        painter.setPen(QPen(Qt.black))
        painter.setFont(QFont("Arial", 8))
        painter.drawText(-30, int(half_width) + 15, label)

        # Restore painter state
        painter.restore()

    def _draw_elbow_silencer(self, painter: QPainter, pos_data: dict,
                              length_pixels: float, width_pixels: float):
        """Draw an elbow silencer as an L-shaped polygon"""
        from PySide6.QtGui import QPolygonF
        from PySide6.QtCore import QPointF

        x = pos_data['x']
        y = pos_data['y']

        # If no valid snap, draw invalid indicator
        if self._silencer_snapped_elbow_id is None:
            # Draw dashed circle indicating invalid position
            pen = QPen(QColor(220, 20, 60), 2, Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(int(x) - 25, int(y) - 25, 50, 50)

            # Draw X indicator
            painter.setPen(QPen(QColor(220, 20, 60), 3))
            painter.drawLine(int(x) - 15, int(y) - 15, int(x) + 15, int(y) + 15)
            painter.drawLine(int(x) - 15, int(y) + 15, int(x) + 15, int(y) - 15)
            return

        # Save painter state
        painter.save()

        # Translate to elbow position
        painter.translate(x, y)

        # Draw L-shaped polygon
        arm_length = length_pixels * 0.6
        arm_width = width_pixels

        # Set silencer colors (red theme)
        pen = QPen(QColor(139, 0, 0), 2)  # Dark red outline
        brush = QBrush(QColor(220, 60, 60, 180))  # Semi-transparent red fill
        painter.setPen(pen)
        painter.setBrush(brush)

        # Create L-shape polygon
        polygon = QPolygonF([
            QPointF(-arm_width/2, -arm_length),          # Top-left of vertical arm
            QPointF(arm_width/2, -arm_length),           # Top-right of vertical arm
            QPointF(arm_width/2, -arm_width/2),          # Inner corner right
            QPointF(arm_length, -arm_width/2),           # Right end top
            QPointF(arm_length, arm_width/2),            # Right end bottom
            QPointF(-arm_width/2, arm_width/2),          # Bottom-left corner
        ])

        painter.drawPolygon(polygon)

        # Draw label
        model_number = self._silencer_placement_data.get('model_number', 'Elbow Silencer')
        insertion_loss = self._silencer_placement_data.get('insertion_loss_500', 0)
        label = f"{model_number} (elbow)"
        if insertion_loss:
            label = f"{model_number} ({insertion_loss:.0f}dB)"

        painter.setPen(QPen(Qt.black))
        painter.setFont(QFont("Arial", 8))
        painter.drawText(-30, int(arm_length) + 15, label)

        # Restore painter state
        painter.restore()

    def _draw_silencer_status(self, painter: QPainter):
        """Draw status indicator bar for silencer placement mode"""
        # Get widget dimensions
        width = self.width()

        # Draw semi-transparent status bar at top
        bar_height = 30
        painter.fillRect(0, 0, width, bar_height, QColor(50, 50, 50, 200))

        # Draw status text
        painter.setPen(QPen(Qt.white))
        painter.setFont(QFont("Arial", 10))

        if self._silencer_is_elbow_type:
            if self._silencer_snapped_elbow_id:
                status_text = "Elbow Silencer Placement - Snapped to elbow. Release to place, Esc to cancel"
            else:
                status_text = "Elbow Silencer Placement - Drag to an elbow (30px snap), Esc to cancel"
        else:
            pos_percent = int(self._silencer_drag_position * 100)
            status_text = f"Silencer Placement Mode - Position: {pos_percent}% along path. Release to place, Esc to cancel"

        painter.drawText(10, 20, status_text)