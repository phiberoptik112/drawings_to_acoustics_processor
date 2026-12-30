"""Follow a duct route from one drawing page to the next through its risers.

Works on overlay element dicts. The page on screen comes from the overlay; the
other pages are read from the saved drawing elements.
"""

from models.drawing_elements import DrawingElement
from models.route_link import RouteLink
from utils.floors import RISER


def base_position(component):
    """Component position at 100% zoom, where different pages can be compared."""
    zoom = component.get('saved_zoom') or 1.0
    return (component.get('x') or 0) / zoom, (component.get('y') or 0) / zoom


def same_component(a, b, tolerance=1.5):
    """True when two dicts describe the same placed component.

    The overlay copies its dicts when zooming, so identity is not enough.
    Positions alone are not enough either: the two ends of a vertical riser sit
    at the same spot on their two pages.
    """
    if a is b:
        return True
    if not a or not b:
        return False
    for key in ('drawing_id', 'page_number'):
        if a.get(key) is not None and b.get(key) is not None and a[key] != b[key]:
            return False
    if a.get('_element_id') and a.get('_element_id') == b.get('_element_id'):
        return True
    (ax, ay), (bx, by) = base_position(a), base_position(b)
    return (a.get('component_type') == b.get('component_type')
            and abs(ax - bx) <= tolerance and abs(ay - by) <= tolerance)


def find_component(components, wanted):
    return next((c for c in components if same_component(c, wanted)), None)


def collect_route(session, drawing_id, page_number, components, segments):
    """Add everything reachable through risers to one page's elements.

    Returns (components, segments). Each riser placed at both ends adds a
    segment joining its two markers, with the riser's own length. Segment ends
    are pointed at the dicts in the returned component list.
    """
    components = list(components)
    segments = list(segments)
    _tag_page(components + segments, drawing_id, page_number)
    join_segments(segments, components)

    loaded = {(drawing_id, page_number)}
    links = {}
    queue = list(components)
    while queue:
        marker = queue.pop(0)
        link_id = marker.get('route_link_id')
        if marker.get('component_type') != RISER or not link_id or link_id in links:
            continue
        link = session.get(RouteLink, link_id)
        links[link_id] = link
        if link is None:
            continue
        far_page = link.other_end(marker['drawing_id'], marker['page_number'])
        if far_page not in loaded:
            loaded.add(far_page)
            page_components, page_segments = _saved_elements(session, *far_page)
            components += page_components
            segments += page_segments
            queue += page_components

    for link_id, link in links.items():
        ends = [c for c in components if c.get('route_link_id') == link_id]
        if link is not None and len(ends) == 2:
            segments.append(_riser_segment(link, ends, segments))
    return components, segments


def connected_route(start, components, segments):
    """Components joined to ``start`` by segments, nearest first, and those segments."""
    first = find_component(components, start)
    if first is None:
        return [], []
    route, queue = [first], [first]
    used = []
    while queue:
        current = queue.pop(0)
        for segment in segments:
            ends = segment.get('from_component'), segment.get('to_component')
            if current is not ends[0] and current is not ends[1]:
                continue
            if not any(segment is s for s in used):
                used.append(segment)
            for other in ends:
                if other is not None and not any(other is c for c in route):
                    route.append(other)
                    queue.append(other)
    return route, used


def _riser_segment(link, ends, segments):
    """The segment for a riser, running the way air arrives at it."""
    def receives_air(marker):
        return any(s.get('to_component') is marker for s in segments)

    start = next((c for c in ends if (c['drawing_id'], c['page_number']) == link.ends[0]), ends[0])
    finish = ends[1] if start is ends[0] else ends[0]
    if receives_air(finish) and not receives_air(start):
        start, finish = finish, start
    return {
        'type': 'segment', 'is_riser': True, 'route_link_id': link.id,
        'from_component': start, 'to_component': finish,
        'length_real': link.length_ft, 'length_formatted': f"{link.length_ft:.1f} ft",
    }


def _saved_elements(session, drawing_id, page_number):
    """A page's saved components and ducts, each once.

    A component used by several paths has one row per path; ``saved_row_id``
    is kept only for rows that no path owns yet.
    """
    rows = (session.query(DrawingElement)
            .filter_by(drawing_id=drawing_id, page_number=page_number)
            .filter(DrawingElement.element_type.in_(('component', 'segment')))
            .order_by(DrawingElement.id).all())
    components, segments = [], []
    for row in rows:
        data = row.to_dict()
        if row.hvac_path_id is None:
            data['saved_row_id'] = row.id
        _tag_page([data], drawing_id, page_number)
        if row.element_type == 'component':
            existing = find_component(components, data)
            if existing is None:
                components.append(data)
            else:
                # Ducts of either path may name this component by either id
                existing.setdefault('_db_ids', {existing.get('db_component_id')}).add(
                    data.get('db_component_id'))
        else:
            segments.append(data)
    join_segments(segments, components)

    unique = []
    for segment in segments:
        ends = segment.get('from_component'), segment.get('to_component')
        if not any(s.get('from_component') is ends[0] and s.get('to_component') is ends[1]
                   and None not in ends for s in unique):
            unique.append(segment)
    return components, unique


def _tag_page(elements, drawing_id, page_number):
    for element in elements:
        element['drawing_id'] = drawing_id
        if element.get('page_number') is None:
            element['page_number'] = page_number


def join_segments(segments, components):
    """Point segment ends at the matching dicts in ``components``."""
    for segment in segments:
        for end, x, y in (('from', 'start_x', 'start_y'), ('to', 'end_x', 'end_y')):
            segment[f'{end}_component'] = _segment_end(segment, end, x, y, components)


def _segment_end(segment, end, x, y, components):
    element_id = segment.get(f'{end}_element_id')
    db_id = segment.get(f'{end}_db_component_id')
    embedded = segment.get(f'{end}_component')
    if isinstance(embedded, dict):
        found = find_component(components, embedded)
        if found is not None:
            return found
    for comp in components:
        if element_id and comp.get('_element_id') == element_id:
            return comp
    for comp in components:
        if db_id and db_id in comp.get('_db_ids', {comp.get('db_component_id')}):
            return comp
    # Older rows have no usable ids: take the component the duct ends on
    zoom = segment.get('saved_zoom') or 1.0
    px, py = (segment.get(x) or 0) / zoom, (segment.get(y) or 0) / zoom
    for comp in components:
        cx, cy = base_position(comp)
        if abs(cx - px) <= 5 and abs(cy - py) <= 5:
            return comp
    return None
