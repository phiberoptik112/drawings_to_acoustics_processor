"""
Shared HVAC component glyphs.

One place that decides how each component type looks, so that the placement
preview (ComponentTool) and the rendered component (DrawingOverlay) match.

Glyph shape is chosen by category:
    source   -> square        (AHU, fan)
    inline   -> diamond       (VAV, silencer, damper, coil)
    terminal -> circle with x (diffuser, grille)
    fitting  -> L / T / +     (elbows, branches, junctions)
    riser    -> square with a double arrow (duct continues on another page)
    other    -> plain circle
"""

from PySide6.QtCore import Qt, QPoint, QRect
from PySide6.QtGui import QPen, QBrush, QColor, QFont, QPolygon


COMPONENT_CATEGORIES = {
    'ahu': 'source',
    'fan': 'source',
    'vav': 'inline',
    'silencer': 'inline',
    'damper': 'inline',
    'coil': 'inline',
    'diffuser': 'terminal',
    'grille': 'terminal',
    'elbow': 'fitting',
    'elbow_90_no_vanes': 'fitting',
    'branch': 'fitting',
    'branch_takeoff_90': 'fitting',
    'junction_t': 'fitting',
    'junction_x': 'fitting',
    'riser': 'riser',
}

COMPONENT_COLORS = {
    'ahu': (211, 47, 47),
    'fan': (229, 115, 115),
    'vav': (123, 31, 162),
    'silencer': (0, 137, 123),
    'damper': (121, 85, 72),
    'coil': (245, 124, 0),
    'diffuser': (56, 142, 60),
    'grille': (124, 179, 66),
    'elbow': (251, 192, 45),
    'elbow_90_no_vanes': (251, 192, 45),
    'branch': (66, 99, 235),
    'branch_takeoff_90': (66, 99, 235),
    'junction_t': (66, 99, 235),
    'junction_x': (66, 99, 235),
    'riser': (0, 137, 123),
}

COMPONENT_SHORT_LABELS = {
    'ahu': 'AHU',
    'fan': 'FAN',
    'vav': 'VAV',
    'silencer': 'SIL',
    'damper': 'DMPR',
    'coil': 'COIL',
    'diffuser': 'DIFF',
    'grille': 'GRL',
    'elbow': 'ELB',
    'elbow_90_no_vanes': 'ELB',
    'branch': 'BR',
    'branch_takeoff_90': 'TKO',
    'junction_t': 'TEE',
    'junction_x': 'X',
    'riser': 'RISER',
}

_DEFAULT_COLOR = (150, 150, 150)


def component_category(comp_type: str) -> str:
    return COMPONENT_CATEGORIES.get((comp_type or '').lower(), 'other')


def component_color(comp_type: str) -> QColor:
    r, g, b = COMPONENT_COLORS.get((comp_type or '').lower(), _DEFAULT_COLOR)
    return QColor(r, g, b)


def component_label(comp_or_type) -> str:
    """Short on-drawing label. Accepts a component dict or a type string."""
    if isinstance(comp_or_type, dict):
        name = comp_or_type.get('name')
        if name:
            return str(name)
        comp_type = comp_or_type.get('component_type', '')
        if (comp_type or '').lower() == 'custom' and comp_or_type.get('custom_type_label'):
            return str(comp_or_type['custom_type_label'])
    else:
        comp_type = comp_or_type or ''
    return COMPONENT_SHORT_LABELS.get(comp_type.lower(), comp_type.upper() or '?')


def draw_component_glyph(painter, x, y, comp_type, *, radius=9, outline=None,
                         outline_width=2, alpha=255, label=None,
                         label_color=None):
    """Draw a component glyph centred on (x, y).

    Args:
        painter: active QPainter
        comp_type: component type key (e.g. 'ahu', 'diffuser')
        radius: half-size of the glyph in pixels
        outline: QColor for the outline; defaults to a darker fill colour
        outline_width: outline pen width
        alpha: 0-255 opacity applied to fill and outline (for ghosts)
        label: text drawn under the glyph; None draws nothing
        label_color: QColor for the label text
    """
    x, y, r = int(x), int(y), int(radius)
    fill = component_color(comp_type)
    fill.setAlpha(alpha)
    line = QColor(outline) if outline is not None else fill.darker(160)
    line.setAlpha(alpha)
    category = component_category(comp_type)
    key = (comp_type or '').lower()

    painter.save()
    try:
        painter.setPen(QPen(line, outline_width))
        painter.setBrush(QBrush(fill))

        if category == 'source':
            painter.drawRect(QRect(x - r, y - r, 2 * r, 2 * r))
        elif category == 'inline':
            painter.drawPolygon(QPolygon([
                QPoint(x, y - r - 2), QPoint(x + r + 2, y),
                QPoint(x, y + r + 2), QPoint(x - r - 2, y),
            ]))
        elif category == 'terminal':
            painter.drawEllipse(x - r, y - r, 2 * r, 2 * r)
            cross = QColor(255, 255, 255, alpha)
            painter.setPen(QPen(cross, 2))
            d = int(r * 0.6)
            painter.drawLine(x - d, y - d, x + d, y + d)
            painter.drawLine(x - d, y + d, x + d, y - d)
        elif category == 'riser':
            painter.drawRect(QRect(x - r, y - r, 2 * r, 2 * r))
            painter.setPen(QPen(QColor(255, 255, 255, alpha), 2))
            d = max(2, r - 3)
            head = max(2, d // 2)
            painter.drawLine(x, y - d, x, y + d)
            for tip, back in ((y - d, y - d + head), (y + d, y + d - head)):
                painter.drawLine(x, tip, x - head, back)
                painter.drawLine(x, tip, x + head, back)
        elif category == 'fitting':
            # Faint backing disc keeps thin fittings clickable/visible on busy plans
            backing = QColor(fill)
            backing.setAlpha(min(alpha, 70))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(backing))
            painter.drawEllipse(x - r, y - r, 2 * r, 2 * r)
            painter.setPen(QPen(fill.darker(130), 3))
            if key.startswith('elbow'):
                painter.drawLine(x - r, y, x, y)
                painter.drawLine(x, y, x, y - r)
            elif key == 'junction_x':
                painter.drawLine(x - r, y, x + r, y)
                painter.drawLine(x, y - r, x, y + r)
            else:  # branch / tee / takeoff
                painter.drawLine(x - r, y, x + r, y)
                painter.drawLine(x, y, x, y - r)
            if outline is not None:
                painter.setPen(QPen(line, outline_width))
                painter.setBrush(Qt.NoBrush)
                painter.drawEllipse(x - r, y - r, 2 * r, 2 * r)
        else:
            painter.drawEllipse(x - r, y - r, 2 * r, 2 * r)

        if label:
            text_color = QColor(label_color) if label_color is not None else QColor(20, 20, 20)
            text_color.setAlpha(alpha)
            font = QFont("Arial", 8)
            font.setBold(True)
            painter.setFont(font)
            metrics = painter.fontMetrics()
            w = metrics.horizontalAdvance(label)
            tx = x - w // 2
            ty = y + r + 4 + metrics.ascent()
            # Light halo so labels stay readable over linework
            halo = QColor(255, 255, 255, min(alpha, 200))
            painter.setPen(Qt.NoPen)
            painter.setBrush(QBrush(halo))
            painter.drawRect(tx - 2, ty - metrics.ascent(), w + 4, metrics.height())
            painter.setPen(QPen(text_color))
            painter.drawText(tx, ty, label)
    finally:
        painter.restore()


def draw_snap_ring(painter, x, y, radius=13, color=None):
    """Green 'this will connect' ring drawn around a snap target."""
    c = QColor(color) if color is not None else QColor(46, 204, 64)
    painter.save()
    try:
        fill = QColor(c)
        fill.setAlpha(60)
        painter.setPen(QPen(c, 3))
        painter.setBrush(QBrush(fill))
        painter.drawEllipse(int(x) - radius, int(y) - radius, 2 * radius, 2 * radius)
    finally:
        painter.restore()


def draw_loose_end(painter, x, y, radius=6):
    """Red marker for a duct end that isn't connected to anything."""
    painter.save()
    try:
        red = QColor(229, 57, 53)
        painter.setPen(QPen(red, 2))
        painter.setBrush(QBrush(QColor(229, 57, 53, 90)))
        painter.drawEllipse(int(x) - radius, int(y) - radius, 2 * radius, 2 * radius)
        painter.setPen(QPen(QColor(255, 255, 255), 2))
        painter.drawLine(int(x), int(y) - 3, int(x), int(y) + 1)
        painter.drawPoint(int(x), int(y) + 3)
    finally:
        painter.restore()
