"""
Drawing Tools - Rectangle and component drawing tools for the overlay system
"""

import logging
from enum import Enum
from PySide6.QtCore import Qt, QRect, QPoint, Signal, QObject
from PySide6.QtGui import QPen, QBrush, QColor, QPainter
from PySide6.QtWidgets import QWidget
import math

from drawing.component_glyphs import (
    draw_component_glyph, draw_snap_ring, draw_loose_end, component_label,
)

logger = logging.getLogger(__name__)


class ToolType(Enum):
    """Available drawing tools"""
    SELECT = "select"
    RECTANGLE = "rectangle"
    COMPONENT = "component"
    SEGMENT = "segment"
    MEASURE = "measure"
    POLYGON = "polygon"


class DrawingTool(QObject):
    """Base class for drawing tools"""
    
    finished = Signal(dict)  # Emitted when tool operation is complete
    updated = Signal()  # Emitted when tool state changes
    
    def __init__(self):
        super().__init__()
        self.active = False
        self.start_point = None
        self.current_point = None
        # Last cursor position while no mouse button is held (None = cursor off canvas)
        self.hover_point = None
        # Optional ScaleManager so previews can show real-world lengths
        self.scale_manager = None

    def hover(self, point):
        """Track the cursor while no button is held (for ghost/snap previews)."""
        self.hover_point = point

    def draw_hover(self, painter):
        """Draw feedback for the hovered cursor position (tool idle)."""
        pass

    def format_length(self, length_pixels):
        """Format a pixel length in real units when a scale is known."""
        sm = self.scale_manager
        if sm is not None:
            try:
                return sm.format_distance(sm.pixels_to_real(length_pixels))
            except Exception:
                pass
        return f"{length_pixels:.0f}px"

    def start(self, point):
        """Start tool operation at given point"""
        self.active = True
        self.start_point = point
        self.current_point = point
        
    def update(self, point):
        """Update tool operation with current point"""
        if self.active:
            self.current_point = point
            self.updated.emit()
            
    def finish(self, point):
        """Finish tool operation at given point"""
        if self.active:
            self.current_point = point
            self.active = False
            result = self.get_result()
            if result:
                self.finished.emit(result)
                
    def cancel(self):
        """Cancel current tool operation"""
        self.active = False
        self.start_point = None
        self.current_point = None
        
    def rescale(self, factor):
        """Keep a half-finished shape on the same page position after a zoom."""
        self.start_point = self._scaled(self.start_point, factor)
        self.current_point = self._scaled(self.current_point, factor)

    @staticmethod
    def _scaled(point, factor):
        if point is None:
            return None
        return QPoint(round(point.x() * factor), round(point.y() * factor))

    def get_result(self):
        """Get the result of the tool operation"""
        return {}
        
    def draw_preview(self, painter):
        """Draw preview of current tool operation"""
        pass

    def _draw_tag(self, painter, x, y, text, color):
        """Small pill label next to the cursor."""
        painter.save()
        try:
            from PySide6.QtGui import QFont
            font = QFont("Arial", 8)
            font.setBold(True)
            painter.setFont(font)
            m = painter.fontMetrics()
            w = m.horizontalAdvance(text) + 10
            h = m.height() + 4
            rect = QRect(int(x) + 14, int(y) - h - 6, w, h)
            # Keep the tag on the visible drawing: flip left/down at the edges
            device = painter.device()
            if device is not None:
                if rect.right() > device.width() - 2:
                    rect.moveRight(int(x) - 14)
                if rect.top() < 2:
                    rect.moveTop(int(y) + 14)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(color))
            painter.drawRoundedRect(rect, 4, 4)
            painter.setPen(QPen(QColor(255, 255, 255)))
            painter.drawText(rect, Qt.AlignCenter, text)
        finally:
            painter.restore()


class RectangleTool(DrawingTool):
    """Tool for drawing rectangles (room boundaries)"""
    
    def __init__(self):
        super().__init__()
        self.pen = QPen(QColor(0, 120, 215), 2, Qt.SolidLine)
        self.brush = QBrush(QColor(0, 120, 215, 30))
        
    def get_result(self):
        """Get rectangle coordinates and dimensions"""
        if not self.start_point or not self.current_point:
            return None
            
        # Calculate rectangle bounds
        x1, y1 = self.start_point.x(), self.start_point.y()
        x2, y2 = self.current_point.x(), self.current_point.y()
        
        x = min(x1, x2)
        y = min(y1, y2)
        width = abs(x2 - x1)
        height = abs(y2 - y1)
        
        # Only return if rectangle has minimum size
        if width > 10 and height > 10:
            return {
                'type': 'rectangle',
                'x': x,
                'y': y,
                'width': width,
                'height': height,
                'bounds': QRect(x, y, width, height)
            }
        return None
        
    def draw_preview(self, painter):
        """Draw rectangle preview"""
        if self.active and self.start_point and self.current_point:
            painter.setPen(self.pen)
            painter.setBrush(self.brush)
            
            x1, y1 = self.start_point.x(), self.start_point.y()
            x2, y2 = self.current_point.x(), self.current_point.y()
            
            rect = QRect(QPoint(x1, y1), QPoint(x2, y2))
            painter.drawRect(rect.normalized())


class SelectionTool(DrawingTool):
    """Selection/edit tool. This tool itself does not create elements; it
    exists so that the overlay can detect SELECT mode via the tool manager.

    The overlay owns the selection logic and uses mouse events to perform
    hit-testing, box selection, and dragging. This class only provides an
    optional rubber-band preview rectangle when active in box-select mode.
    """

    def __init__(self):
        super().__init__()
        self.pen = QPen(QColor(255, 200, 0), 1, Qt.DashLine)
        self._box_select_mode = False

    def start(self, point):
        self.active = True
        self.start_point = point
        self.current_point = point
        # Overlay will decide whether this is a drag or a box; default to box
        self._box_select_mode = True

    def update(self, point):
        if self.active:
            self.current_point = point
            self.updated.emit()

    def finish(self, point):
        # Selection tool does not emit new elements; overlay will handle
        self.active = False
        self._box_select_mode = False

    def cancel(self):
        super().cancel()
        self._box_select_mode = False

    def draw_preview(self, painter):
        if self.active and self._box_select_mode and self.start_point and self.current_point:
            painter.setPen(self.pen)
            rect = QRect(self.start_point, self.current_point).normalized()
            painter.drawRect(rect)

class ComponentTool(DrawingTool):
    """Tool for placing HVAC components with duplicate detection visual feedback"""

    # Emitted instead of placing when the gesture looks like drawing a duct
    wrong_tool = Signal(str)
    
    def __init__(self, component_type="ahu"):
        super().__init__()
        self.component_type = component_type
        self.component_size = 24  # Size in pixels
        self.pen = QPen(QColor(220, 100, 50), 2, Qt.SolidLine)
        self.brush = QBrush(QColor(220, 100, 50, 100))
        self.current_zoom_factor = 1.0  # Track zoom for saved_zoom field
        
        self.available_components = []  # drawn components, to spot a duct gesture

        # Duplicate checking state for visual feedback
        self.duplicate_check_callback = None  # Set by drawing_overlay
        self.current_page = 1
        self.is_near_visible_path_component = False  # Red - will be blocked
        self.is_near_hidden_path_component = False   # Yellow - allowed but warning
        
    def set_component_type(self, component_type):
        """Set the type of component to place"""
        self.component_type = component_type
    
    def set_zoom_factor(self, zoom_factor):
        """Set the current zoom factor for coordinate tracking"""
        self.current_zoom_factor = zoom_factor if zoom_factor and zoom_factor > 0 else 1.0
    
    def set_duplicate_checker(self, callback, current_page):
        """Set the callback for real-time duplicate detection.
        
        Args:
            callback: Function(x, y, comp_type, page) -> dict with 'near_visible', 'near_hidden'
            current_page: Current page number for page-aware duplicate checking
        """
        self.duplicate_check_callback = callback
        self.current_page = current_page
    
    def update(self, point):
        """Update tool state on mouse move - includes duplicate checking"""
        super().update(point)
        self._check_duplicates(self.current_point)

    def _check_duplicates(self, point):
        """Set the near-visible/near-hidden flags for a cursor position."""
        if point and self.duplicate_check_callback:
            try:
                result = self.duplicate_check_callback(
                    point.x(),
                    point.y(),
                    self.component_type,
                    self.current_page
                )
                self.is_near_visible_path_component = result.get('near_visible', False)
                self.is_near_hidden_path_component = result.get('near_hidden', False)
            except Exception as e:
                logger.warning("ComponentTool duplicate check error: %s", e)
                self.is_near_visible_path_component = False
                self.is_near_hidden_path_component = False
        else:
            self.is_near_visible_path_component = False
            self.is_near_hidden_path_component = False
        
    def start(self, point):
        """Place component immediately on click"""
        self.start_point = point
        self.current_point = point
        self.active = True
        
    def finish(self, point):
        """Complete component placement"""
        if self.active:
            self.active = False
            if self._is_duct_gesture(point):
                self.wrong_tool.emit("That looks like a duct, so nothing was placed. "
                                     "Press D for the Duct tool, then drag again.")
                return
            result = {
                'type': 'component',
                'component_type': self.component_type,
                'x': point.x(),
                'y': point.y(),
                'position': {
                    'x': point.x(),
                    'y': point.y()
                },
                'saved_zoom': self.current_zoom_factor  # Track zoom level for coordinate normalization
            }
            self.finished.emit(result)
            
    def _is_duct_gesture(self, point):
        """True for a drag that starts on an existing component and leaves it."""
        start = self.start_point
        if start is None or math.hypot(point.x() - start.x(), point.y() - start.y()) < 30:
            return False
        return any(math.hypot(c.get('x', 0) - start.x(), c.get('y', 0) - start.y()) <= 15
                   for c in self.available_components)

    def _draw_ghost(self, painter, point, alpha):
        outline = None
        if self.is_near_visible_path_component:
            outline = QColor(255, 0, 0)      # blocked
        elif self.is_near_hidden_path_component:
            outline = QColor(255, 200, 0)    # allowed, but warn
        draw_component_glyph(
            painter, point.x(), point.y(), self.component_type,
            radius=10, alpha=alpha, label=component_label(self.component_type),
            outline=outline, outline_width=3 if outline is not None else 2,
        )
        if self.is_near_visible_path_component:
            painter.save()
            painter.setPen(QPen(QColor(255, 0, 0)))
            painter.drawText(int(point.x()) + 12, int(point.y()) - 8, "\u26a0")
            painter.restore()

    def draw_preview(self, painter):
        """Draw component preview while the mouse button is down.

        The ghost's outline shows the duplicate check: red (with a warning
        mark) near a visible path component, where placement is blocked;
        yellow near a hidden path component, where it is allowed.
        """
        if self.current_point:
            self._draw_ghost(painter, self.current_point, 200)

    def hover(self, point):
        """Track the cursor and re-run the duplicate check for the ghost."""
        super().hover(point)
        self._check_duplicates(point)

    def draw_hover(self, painter):
        """Ghost of the component that a click will place"""
        if self.hover_point is not None:
            self._draw_ghost(painter, self.hover_point, 130)
            if not self.is_near_visible_path_component:
                self._draw_tag(painter, self.hover_point.x(), self.hover_point.y(),
                               f"Place {component_label(self.component_type)}", QColor(230, 81, 0))


class SegmentTool(DrawingTool):
    """Tool for drawing duct segments between components"""
    
    # Signal emitted when segment validation fails (e.g., not connected to components)
    validation_error = Signal(str)
    # Emitted for a plain click, which draws no duct
    wrong_tool = Signal(str)
    
    def __init__(self):
        super().__init__()
        self.pen = QPen(QColor(50, 150, 50), 3, Qt.SolidLine)
        self.from_component = None
        self.to_component = None
        self.from_segment = None
        self.to_segment = None
        self.available_components = []  # List of components to connect to
        self.available_segments = []  # List of existing segments to connect to
        self.snap_radius = 20  # px; same radius used for start, finish and previews
        self.hover_target = None  # snap target under the idle cursor
        self.drag_target = None   # snap target under the cursor while dragging
        
    def set_available_components(self, components):
        """Set the list of available components to connect to"""
        self.available_components = components
        
    def set_available_segments(self, segments):
        """Set the list of available segments to connect to"""
        self.available_segments = segments
        
    def set_from_component(self, component):
        """Set the starting component for the segment"""
        self.from_component = component
        
    def find_nearby_component(self, point, max_distance=None, verbose=True):
        """Find the nearest component within max_distance of the given point"""
        if max_distance is None:
            max_distance = self.snap_radius
        if not self.available_components:
            if verbose:
                logger.debug("DEBUG: No available components to connect to")
            return None

        best = None
        best_distance = max_distance
        for component in self.available_components:
            comp_x = component.get('x', 0)
            comp_y = component.get('y', 0)
            distance = math.sqrt((point.x() - comp_x)**2 + (point.y() - comp_y)**2)
            if distance <= best_distance:
                best = component
                best_distance = distance

        if verbose:
            if best is not None:
                logger.debug("DEBUG: Found component %s at distance %.1f", best.get('component_type', '?'), best_distance)
            else:
                logger.debug("DEBUG: No component found within %s pixels of (%s, %s)", max_distance, point.x(), point.y())
        return best
        
    def find_nearby_segment(self, point, max_distance=None, verbose=True):
        """Find the nearest segment endpoint near the given point and infer any
        component at that endpoint.

        Returns a dictionary with:
        - 'segment': the segment dict
        - 'endpoint': 'start' | 'end'
        - 'distance': float
        - 'component': component dict at that endpoint if known
        - 'snap_x'/'snap_y': coordinates to snap the cursor to the endpoint
        """
        if max_distance is None:
            max_distance = self.snap_radius
        if not self.available_segments:
            if verbose:
                logger.debug("DEBUG: No available segments to connect to")
            return None

        best = None
        for segment in self.available_segments:
            for endpoint, key_x, key_y, comp_key in (
                ('start', 'start_x', 'start_y', 'from_component'),
                ('end', 'end_x', 'end_y', 'to_component'),
            ):
                ex = segment.get(key_x, 0)
                ey = segment.get(key_y, 0)
                distance = math.sqrt((point.x() - ex) ** 2 + (point.y() - ey) ** 2)
                if distance <= max_distance and (best is None or distance < best['distance']):
                    best = {
                        'segment': segment,
                        'endpoint': endpoint,
                        'distance': distance,
                        'component': segment.get(comp_key),
                        'snap_x': ex,
                        'snap_y': ey,
                    }

        if verbose:
            if best is not None:
                logger.debug("DEBUG: Found segment %s point at distance %.1f; has_component=%s", best['endpoint'], best['distance'], best['component'] is not None)
            else:
                logger.debug("DEBUG: No segment endpoint found within %s pixels", max_distance)
        return best

    def resolve_snap_target(self, point):
        """What a click/release at `point` would connect to, without side effects.

        Returns None, or a dict with 'x', 'y', 'kind' ('component' | 'endpoint'),
        'component' (dict or None) and 'label' (short text for the UI).
        """
        if point is None:
            return None
        comp = self.find_nearby_component(point, verbose=False)
        if comp is not None:
            return {
                'x': int(comp.get('x', 0)), 'y': int(comp.get('y', 0)),
                'kind': 'component', 'component': comp,
                'label': component_label(comp),
            }
        seg_hit = self.find_nearby_segment(point, verbose=False)
        if seg_hit is not None:
            comp = seg_hit.get('component')
            if comp is None:
                comp = self.find_nearby_component(
                    QPoint(int(seg_hit['snap_x']), int(seg_hit['snap_y'])), verbose=False)
            if comp is not None:
                return {
                    'x': int(comp.get('x', 0)), 'y': int(comp.get('y', 0)),
                    'kind': 'component', 'component': comp,
                    'label': component_label(comp),
                }
            return {
                'x': int(seg_hit['snap_x']), 'y': int(seg_hit['snap_y']),
                'kind': 'endpoint', 'component': None, 'label': 'duct end',
            }
        return None

    def hover(self, point):
        super().hover(point)
        self.hover_target = self.resolve_snap_target(point) if point is not None else None

    def update(self, point):
        if self.active:
            self.current_point = point
            self.drag_target = self.resolve_snap_target(point)
            self.updated.emit()

    def cancel(self):
        super().cancel()
        self.drag_target = None
        self.from_component = None
        self.to_component = None
        self.from_segment = None
        self.to_segment = None

    def start(self, point):
        """Start segment drawing - try to connect to nearby component or segment"""
        super().start(point)
        self._press_point = point
        self.from_segment = None
        self.to_segment = None
        self.to_component = None
        self.drag_target = None

        # Try to find a component at the start point
        self.from_component = self.find_nearby_component(point)
        
        # If found a component, SNAP start_point to the component center
        if self.from_component:
            comp_x = int(self.from_component.get('x', 0))
            comp_y = int(self.from_component.get('y', 0))
            self.start_point = QPoint(comp_x, comp_y)
            logger.debug("DEBUG: Snapped start_point to component center (%s, %s)", comp_x, comp_y)

        # If no component found, try to find a segment endpoint; snap and infer component
        if not self.from_component:
            nearby_segment = self.find_nearby_segment(point)
            if nearby_segment:
                logger.debug("DEBUG: Starting segment from existing segment endpoint")
                self.from_segment = nearby_segment
                # Snap start point for clean geometry
                try:
                    snap_x = int(nearby_segment['snap_x'])
                    snap_y = int(nearby_segment['snap_y'])
                    self.start_point = QPoint(snap_x, snap_y)
                except Exception:
                    pass
                # If that endpoint is attached to a component, use it
                if nearby_segment.get('component') is not None:
                    self.from_component = nearby_segment['component']
                    # Snap to component center
                    comp_x = int(self.from_component.get('x', 0))
                    comp_y = int(self.from_component.get('y', 0))
                    self.start_point = QPoint(comp_x, comp_y)
                else:
                    # Re-check for a component at the snapped point
                    try:
                        snapped = QPoint(int(nearby_segment['snap_x']), int(nearby_segment['snap_y']))
                        alt_component = self.find_nearby_component(snapped)
                        if alt_component is not None:
                            logger.debug("DEBUG: Found component at snapped start point; using as from_component")
                            self.from_component = alt_component
                            # Snap to component center
                            comp_x = int(alt_component.get('x', 0))
                            comp_y = int(alt_component.get('y', 0))
                            self.start_point = QPoint(comp_x, comp_y)
                    except Exception:
                        pass
        
    def finish(self, point):
        """Finish segment drawing - try to connect to nearby component or segment"""
        logger.debug("DEBUG: SegmentTool.finish - method called, active: %s", self.active)
        if self.active:
            logger.debug("DEBUG: SegmentTool.finish - tool is active, processing")
            pressed = getattr(self, '_press_point', None)
            if pressed is not None and math.hypot(point.x() - pressed.x(), point.y() - pressed.y()) < 10:
                self.cancel()
                self.wrong_tool.emit("Ducts are drawn by dragging from one component to another. "
                                     "To place equipment, press C for the Component tool.")
                return
            self.current_point = point

            # Try to find a component at the end point
            self.to_component = self.find_nearby_component(point)
            
            # If found a component, SNAP current_point to the component center
            if self.to_component:
                comp_x = int(self.to_component.get('x', 0))
                comp_y = int(self.to_component.get('y', 0))
                self.current_point = QPoint(comp_x, comp_y)
                logger.debug("DEBUG: Snapped current_point to component center (%s, %s)", comp_x, comp_y)

            # If no component found, try to find a segment endpoint; snap and infer component
            if not self.to_component:
                nearby_segment = self.find_nearby_segment(point)
                if nearby_segment:
                    logger.debug("DEBUG: Ending segment at existing segment endpoint")
                    self.to_segment = nearby_segment
                    # Snap end point for clean geometry
                    try:
                        snap_x = int(nearby_segment['snap_x'])
                        snap_y = int(nearby_segment['snap_y'])
                        self.current_point = QPoint(snap_x, snap_y)
                    except Exception:
                        pass
                    # If that endpoint is attached to a component, use it
                    if nearby_segment.get('component') is not None:
                        self.to_component = nearby_segment['component']
                        # Snap to component center
                        comp_x = int(self.to_component.get('x', 0))
                        comp_y = int(self.to_component.get('y', 0))
                        self.current_point = QPoint(comp_x, comp_y)
                    else:
                        # Re-check for a component at the snapped point
                        try:
                            snapped = QPoint(int(nearby_segment['snap_x']), int(nearby_segment['snap_y']))
                            alt_component = self.find_nearby_component(snapped)
                            if alt_component is not None:
                                logger.debug("DEBUG: Found component at snapped end point; using as to_component")
                                self.to_component = alt_component
                                # Snap to component center
                                comp_x = int(alt_component.get('x', 0))
                                comp_y = int(alt_component.get('y', 0))
                                self.current_point = QPoint(comp_x, comp_y)
                        except Exception:
                            pass

            # VALIDATION: Only allow segments connected at both ends
            if not self.from_component or not self.to_component:
                missing = []
                if not self.from_component:
                    missing.append("start point")
                if not self.to_component:
                    missing.append("end point")
                
                error_msg = (
                    f"A duct must connect to HVAC components at both ends.\n\n"
                    f"Missing connection at: {', '.join(missing)}\n\n"
                    f"Tip: Draw ducts between placed HVAC components (AHU, VAV, Diffuser, etc.)"
                )
                logger.debug("DEBUG: Segment rejected - must connect to components at both endpoints. Missing: %s", ', '.join(missing))
                self.validation_error.emit(error_msg)
                
                # Reset tool state
                self.active = False
                self.start_point = None
                self.current_point = None
                self.from_component = None
                self.to_component = None
                self.from_segment = None
                self.to_segment = None
                return

            self.active = False
            logger.debug("DEBUG: SegmentTool.finish - calling get_result()")
            result = self.get_result()
            logger.debug("DEBUG: SegmentTool.finish - result: %s", result is not None)
            if result:
                logger.debug("DEBUG: SegmentTool.finish - emitting finished signal")
                self.finished.emit(result)
            else:
                logger.debug("DEBUG: SegmentTool.finish - no result to emit")
        else:
            logger.debug("DEBUG: SegmentTool.finish - tool is NOT active, skipping")
                
    def get_result(self):
        """Get segment information"""
        logger.debug("DEBUG: get_result - method called")
        if not self.start_point or not self.current_point:
            logger.debug("DEBUG: get_result - no start or current point")
            return None
        
        # Get base coordinates from points (already snapped to component centers if connected)
        x1, y1 = self.start_point.x(), self.start_point.y()
        x2, y2 = self.current_point.x(), self.current_point.y()
        
        # If connected to components, use component coordinates directly (highest priority)
        if self.from_component:
            x1 = int(self.from_component.get('x', x1))
            y1 = int(self.from_component.get('y', y1))
            logger.debug("DEBUG: Using from_component coordinates: (%s, %s)", x1, y1)
        
        if self.to_component:
            x2 = int(self.to_component.get('x', x2))
            y2 = int(self.to_component.get('y', y2))
            logger.debug("DEBUG: Using to_component coordinates: (%s, %s)", x2, y2)
        
        # Only apply axis snapping if NOT connected to components
        # This preserves the exact component positions
        if not self.from_component and not self.to_component:
            dx = x2 - x1
            dy = y2 - y1
            # Snap to axis if nearly horizontal/vertical (10px tolerance)
            if abs(dx) < 10 and abs(dy) >= 10:
                x2 = x1
            elif abs(dy) < 10 and abs(dx) >= 10:
                y2 = y1
        
        length_pixels = math.sqrt((x2 - x1)**2 + (y2 - y1)**2)
        
        logger.debug("DEBUG: get_result - length_pixels: %s", length_pixels)
        
        if length_pixels > 10:  # Minimum segment length (reduced for precise connections)
            # Prevent self-connections
            if self.from_component and self.to_component:
                # Use element IDs if available, otherwise fall back to position-based ID
                from_comp_id = self.from_component.get('_element_id') or f"{self.from_component.get('x', 0)}_{self.from_component.get('y', 0)}_{self.from_component.get('component_type', 'unknown')}"
                to_comp_id = self.to_component.get('_element_id') or f"{self.to_component.get('x', 0)}_{self.to_component.get('y', 0)}_{self.to_component.get('component_type', 'unknown')}"
                
                if from_comp_id == to_comp_id:
                    logger.debug("DEBUG: get_result - preventing self-connection")
                    return None
                else:
                    logger.debug("DEBUG: get_result - components are different, allowing connection")
            
            result = {
                'type': 'segment',
                'start_x': x1,
                'start_y': y1,
                'end_x': x2,
                'end_y': y2,
                'length_pixels': length_pixels,
                'from_component': self.from_component,
                'to_component': self.to_component
            }
            
            logger.debug("DEBUG: Segment result - from_component: %s, to_component: %s", self.from_component is not None, self.to_component is not None)
            if self.from_component:
                logger.debug("DEBUG: From component: %s at (%s, %s)", self.from_component.get('component_type', 'unknown'), self.from_component.get('x', 0), self.from_component.get('y', 0))
            if self.to_component:
                logger.debug("DEBUG: To component: %s at (%s, %s)", self.to_component.get('component_type', 'unknown'), self.to_component.get('x', 0), self.to_component.get('y', 0))
            
            logger.debug("DEBUG: get_result - returning valid segment result")
            return result
        else:
            logger.debug("DEBUG: get_result - segment too short (%s pixels)", length_pixels)
        return None
        
    def draw_hover(self, painter):
        """Before pressing: show what the duct would start from."""
        if self.hover_point is None:
            return
        target = self.hover_target
        if target is not None:
            draw_snap_ring(painter, target['x'], target['y'])
            self._draw_tag(painter, target['x'], target['y'],
                           f"Start from {target['label']}", QColor(46, 160, 67))
        else:
            self._draw_tag(painter, self.hover_point.x(), self.hover_point.y(),
                           "Press on a component to start a duct", QColor(90, 90, 90, 200))

    def draw_preview(self, painter):
        """Draw segment preview while dragging"""
        if not (self.active and self.start_point and self.current_point):
            return

        target = self.drag_target
        end_pt = QPoint(target['x'], target['y']) if target is not None else self.current_point
        connected = target is not None

        # Duct line: solid green when it will connect, dashed red when it won't
        if connected:
            painter.setPen(QPen(QColor(46, 160, 67), 3, Qt.SolidLine))
        else:
            painter.setPen(QPen(QColor(229, 57, 53), 3, Qt.DashLine))
        painter.drawLine(self.start_point, end_pt)

        # Start end
        if self.from_component:
            draw_snap_ring(painter, self.from_component.get('x', 0), self.from_component.get('y', 0), radius=10)
        else:
            draw_loose_end(painter, self.start_point.x(), self.start_point.y())

        # Finish end
        if connected:
            draw_snap_ring(painter, end_pt.x(), end_pt.y())
        else:
            draw_loose_end(painter, end_pt.x(), end_pt.y())
            # Snap radius hint around the cursor
            painter.setPen(QPen(QColor(229, 57, 53, 110), 1, Qt.DashLine))
            painter.setBrush(Qt.NoBrush)
            r = self.snap_radius
            painter.drawEllipse(end_pt.x() - r, end_pt.y() - r, 2 * r, 2 * r)

        # Length + connection status next to the cursor
        length_pixels = math.hypot(end_pt.x() - self.start_point.x(), end_pt.y() - self.start_point.y())
        length_text = self.format_length(length_pixels)
        if connected:
            self._draw_tag(painter, end_pt.x(), end_pt.y(),
                           f"{length_text}  → {target['label']}", QColor(46, 160, 67))
        else:
            self._draw_tag(painter, end_pt.x(), end_pt.y(),
                           f"{length_text}  ⚠ not connected", QColor(229, 57, 53))


class MeasureTool(DrawingTool):
    """Tool for measuring distances"""
    
    def __init__(self):
        super().__init__()
        self.pen = QPen(QColor(255, 0, 0), 2, Qt.DashLine)
        
    def get_result(self):
        """Get measurement result"""
        if not self.start_point or not self.current_point:
            return None
            
        x1, y1 = self.start_point.x(), self.start_point.y()
        x2, y2 = self.current_point.x(), self.current_point.y()
        length_pixels = math.sqrt((x2 - x1)**2 + (y2 - y1)**2)
        
        return {
            'type': 'measurement',
            'start_x': x1,
            'start_y': y1,
            'end_x': x2,
            'end_y': y2,
            'length_pixels': length_pixels
        }
        
    def draw_preview(self, painter):
        """Draw measurement preview"""
        if self.active and self.start_point and self.current_point:
            painter.setPen(self.pen)
            painter.drawLine(self.start_point, self.current_point)
            
            # Draw measurement points
            painter.setBrush(QBrush(QColor(255, 0, 0)))
            painter.drawEllipse(self.start_point.x() - 3, self.start_point.y() - 3, 6, 6)
            painter.drawEllipse(self.current_point.x() - 3, self.current_point.y() - 3, 6, 6)
            
            # Draw distance label
            mid_x = (self.start_point.x() + self.current_point.x()) // 2
            mid_y = (self.start_point.y() + self.current_point.y()) // 2
            
            length_pixels = math.sqrt(
                (self.current_point.x() - self.start_point.x())**2 + 
                (self.current_point.y() - self.start_point.y())**2
            )
            
            painter.setPen(QPen(Qt.red))
            painter.drawText(mid_x + 5, mid_y - 5, f"📏 {length_pixels:.0f}px")


class PolygonTool(DrawingTool):
    """Tool for drawing polygonal spaces by placing vertices"""

    def __init__(self):
        super().__init__()
        self.pen = QPen(QColor(0, 120, 215), 2, Qt.SolidLine)
        self.fill_brush = QBrush(QColor(0, 120, 215, 30))
        self.vertex_pen = QPen(QColor(0, 120, 215), 1, Qt.SolidLine)
        self.vertex_brush = QBrush(QColor(0, 120, 215))
        self.vertices = []  # list[QPoint]
        self._closed = False

    def start(self, point):
        self.active = True
        self.vertices = [QPoint(point.x(), point.y())]
        self.start_point = point
        self.current_point = point
        self._closed = False

    def add_vertex(self, point):
        if not self.active:
            self.start(point)
            return
        # Avoid duplicate consecutive points
        if self.vertices:
            last = self.vertices[-1]
            if last.x() == point.x() and last.y() == point.y():
                return
        self.vertices.append(QPoint(point.x(), point.y()))
        self.current_point = point
        self.updated.emit()

    def update(self, point):
        # For live preview of the last edge
        if self.active:
            self.current_point = point
            self.updated.emit()

    def cancel(self):
        super().cancel()
        self.vertices = []
        self._closed = False

    def rescale(self, factor):
        super().rescale(factor)
        self.vertices = [self._scaled(p, factor) for p in self.vertices]

    def _compute_bounds(self):
        if not self.vertices:
            return None
        xs = [p.x() for p in self.vertices]
        ys = [p.y() for p in self.vertices]
        x = min(xs)
        y = min(ys)
        w = max(1, max(xs) - x)
        h = max(1, max(ys) - y)
        return QRect(x, y, w, h)

    def get_result(self):
        # Only produce a result when we have a closed polygon with >= 3 vertices
        if not self.vertices or len(self.vertices) < 3:
            return None
        bounds = self._compute_bounds()
        # Serialize points
        points = [{'x': int(p.x()), 'y': int(p.y())} for p in self.vertices]
        return {
            'type': 'polygon',
            'points': points,
            'x': int(bounds.x()) if isinstance(bounds, QRect) else 0,
            'y': int(bounds.y()) if isinstance(bounds, QRect) else 0,
            'width': int(bounds.width()) if isinstance(bounds, QRect) else 0,
            'height': int(bounds.height()) if isinstance(bounds, QRect) else 0,
            'bounds': bounds
        }

    def finish(self, point):
        # Close and emit if valid
        if not self.active:
            return
        
        # Add the final point if it's not too close to the last vertex
        if point and self.vertices:
            last = self.vertices[-1]
            dx = point.x() - last.x()
            dy = point.y() - last.y()
            distance = (dx * dx + dy * dy) ** 0.5
            
            # If clicking close to first vertex, close the polygon
            if len(self.vertices) >= 3:
                first = self.vertices[0]
                dx_first = point.x() - first.x()
                dy_first = point.y() - first.y()
                distance_to_first = (dx_first * dx_first + dy_first * dy_first) ** 0.5
                
                if distance_to_first <= 15:  # Close tolerance
                    logger.debug("DEBUG: Closing polygon by snapping to first vertex")
                    self._closed = True
                else:
                    # Add final point if not too close to last
                    if distance > 5:
                        self.vertices.append(QPoint(point.x(), point.y()))
                        logger.debug("DEBUG: Added final vertex, total vertices: %s", len(self.vertices))
        
        self.active = False
        result = self.get_result()
        if result:
            logger.debug("DEBUG: PolygonTool emitting result with %s points", len(result.get('points', [])))
            self.finished.emit(result)
        else:
            logger.debug("DEBUG: PolygonTool - no valid result to emit")

    def draw_preview(self, painter):
        if not self.active:
            return
        pts = self.vertices.copy()
        
        # Add preview line to current mouse position
        if self.current_point and len(pts) > 0:
            last = pts[-1]
            if last.x() != self.current_point.x() or last.y() != self.current_point.y():
                painter.setPen(QPen(QColor(0, 120, 215, 128), 1, Qt.DashLine))
                painter.drawLine(last, self.current_point)
                
                # Show closing line if near first vertex
                if len(pts) >= 3:
                    first = pts[0]
                    dx = self.current_point.x() - first.x()
                    dy = self.current_point.y() - first.y()
                    if (dx * dx + dy * dy) ** 0.5 <= 15:
                        painter.setPen(QPen(QColor(255, 0, 0), 2, Qt.SolidLine))
                        painter.drawLine(self.current_point, first)
        
        # Draw the polygon edges
        if len(pts) >= 2:
            painter.setPen(self.pen)
            for i in range(len(pts) - 1):
                painter.drawLine(pts[i], pts[i + 1])
                
        # If we have enough points, show filled preview
        if len(pts) >= 3:
            from PySide6.QtGui import QPolygon
            polygon = QPolygon(pts)
            painter.setPen(self.pen)
            painter.setBrush(self.fill_brush)
            painter.drawPolygon(polygon)
        
        # Draw vertices as circles
        painter.setPen(self.vertex_pen)
        painter.setBrush(self.vertex_brush)
        for i, p in enumerate(self.vertices):
            # First vertex is larger and red
            if i == 0 and len(self.vertices) >= 3:
                painter.setPen(QPen(QColor(255, 0, 0), 2))
                painter.setBrush(QBrush(QColor(255, 0, 0)))
                painter.drawEllipse(p.x() - 4, p.y() - 4, 8, 8)
            else:
                painter.setPen(self.vertex_pen)
                painter.setBrush(self.vertex_brush)
                painter.drawEllipse(p.x() - 3, p.y() - 3, 6, 6)

class DrawingToolManager(QObject):
    """Manages drawing tools and their state"""
    
    tool_changed = Signal(str)  # Current tool name
    element_created = Signal(dict)  # New element created
    
    def __init__(self):
        super().__init__()
        self.tools = {
            ToolType.SELECT: SelectionTool(),
            ToolType.RECTANGLE: RectangleTool(),
            ToolType.COMPONENT: ComponentTool(),
            ToolType.SEGMENT: SegmentTool(),
            ToolType.MEASURE: MeasureTool(),
            ToolType.POLYGON: PolygonTool()
        }
        
        self.current_tool_type = ToolType.SELECT
        self.current_tool = self.tools[self.current_tool_type]
        self._zoom_factor = 1.0
        
        # Connect tool signals
        for tool in self.tools.values():
            tool.finished.connect(self.element_created.emit)
            
    def set_tool(self, tool_type):
        """Set the active drawing tool"""
        if tool_type in self.tools:
            # Cancel current tool and drop its hover feedback
            self.current_tool.cancel()
            self.current_tool.hover(None)
            
            # Switch tools
            self.current_tool_type = tool_type
            self.current_tool = self.tools[tool_type]
            self.tool_changed.emit(tool_type.value)
            
    def set_component_type(self, component_type):
        """Set component type for component tool"""
        if ToolType.COMPONENT in self.tools:
            self.tools[ToolType.COMPONENT].set_component_type(component_type)
    
    def set_available_components(self, components):
        """Set the drawn components for the duct and component tools"""
        self.tools[ToolType.COMPONENT].available_components = components
        if ToolType.SEGMENT in self.tools:
            self.tools[ToolType.SEGMENT].set_available_components(components)
            
    def set_available_segments(self, segments):
        """Set available segments for segment tool"""
        if ToolType.SEGMENT in self.tools:
            self.tools[ToolType.SEGMENT].set_available_segments(segments)
    
    def set_zoom_factor(self, zoom_factor):
        """Set zoom factor for tools that need coordinate tracking (e.g., ComponentTool)"""
        if zoom_factor and zoom_factor > 0:
            if self.current_tool.active:
                self.current_tool.rescale(zoom_factor / self._zoom_factor)
            self._zoom_factor = zoom_factor
        if ToolType.COMPONENT in self.tools:
            self.tools[ToolType.COMPONENT].set_zoom_factor(zoom_factor)
            
    def set_scale_manager(self, scale_manager):
        """Share the scale manager so tool previews can show real lengths"""
        for tool in self.tools.values():
            tool.scale_manager = scale_manager

    def hover_tool(self, point):
        """Forward an idle cursor position (or None when it leaves) to the current tool"""
        self.current_tool.hover(point)

    def get_current_tool(self):
        """Get the current active tool"""
        return self.current_tool
        
    def start_tool(self, point):
        """Start current tool operation"""
        self.current_tool.start(point)
        
    def update_tool(self, point):
        """Update current tool operation"""
        self.current_tool.update(point)
        
    def finish_tool(self, point):
        """Finish current tool operation"""
        logger.debug("DEBUG: finish_tool - calling current_tool.finish(%s, %s)", point.x(), point.y())
        self.current_tool.finish(point)
        
    def cancel_tool(self):
        """Cancel current tool operation"""
        self.current_tool.cancel()