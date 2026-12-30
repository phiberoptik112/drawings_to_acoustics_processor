"""Which floor each drawing page shows, and the risers that join pages.

``DrawingPage`` is the one record of a page's floor. Everything placed on a page
(rooms, HVAC components, noise sources) carries a copy of the floor label, which
the adjacency engine reads; ``set_page_floor`` keeps those copies current.

All functions take an open session and leave committing to the caller.
"""

from collections import Counter

from models.drawing import Drawing, DrawingPage
from models.drawing_elements import DrawingElement
from models.hvac import HVACComponent, HVACSegment
from models.mechanical import NoiseSource
from models.route_link import RouteLink
from models.space import RoomBoundary

RISER = 'riser'


def get_page(session, drawing_id, page_number, create=False):
    page = (session.query(DrawingPage)
            .filter_by(drawing_id=drawing_id, page_number=page_number).first())
    if page is None and create:
        page = DrawingPage(drawing_id=drawing_id, page_number=page_number)
        session.add(page)
        session.flush()
    return page


def page_label(session, drawing_id, page_number, from_drawing_id=None):
    """The floor name of a page, or "Page 3" when it has none. The drawing's
    name is added when it differs from ``from_drawing_id``."""
    page = get_page(session, drawing_id, page_number)
    label = (page.floor_label if page else None) or f"Page {page_number}"
    if from_drawing_id is not None and from_drawing_id != drawing_id:
        drawing = session.get(Drawing, drawing_id)
        if drawing is not None:
            label = f"{label} ({drawing.name})"
    return label


def set_page_floor(session, drawing_id, page_number, label, elevation_ft):
    """Assign a page's floor and elevation.

    Updates the label on everything already placed on the page and the length of
    risers measured from floor elevations. Returns the ids of HVAC paths whose
    riser length changed, so their noise can be recalculated.
    """
    page = get_page(session, drawing_id, page_number, create=True)
    page.floor_label = label or None
    page.floor_elevation_ft = elevation_ft
    for model in (RoomBoundary, HVACComponent, NoiseSource):
        (session.query(model)
         .filter_by(drawing_id=drawing_id, page_number=page_number)
         .update({'floor_label': page.floor_label}, synchronize_session=False))
    session.flush()

    changed = set()
    for link in session.query(RouteLink).filter_by(length_from_floors=True):
        if (drawing_id, page_number) in link.ends:
            drop = floor_drop(session, *link.ends)
            if drop:
                changed |= set_link_length(session, link, drop, from_floors=True)
    return changed


def floor_drop(session, end_a, end_b):
    """Height between two pages in feet, or None unless both elevations are set."""
    pages = [get_page(session, *end) for end in (end_a, end_b)]
    if any(p is None or p.floor_elevation_ft is None for p in pages):
        return None
    return abs(pages[0].floor_elevation_ft - pages[1].floor_elevation_ft)


def set_link_length(session, link, length_ft, from_floors):
    """Set a riser's length, also in the paths that already run through it.
    Returns the ids of the paths changed."""
    link.length_from_floors = from_floors
    if link.length_ft == length_ft:
        return set()
    link.length_ft = length_ft
    ends = [c.id for c in session.query(HVACComponent).filter_by(route_link_id=link.id)]
    segments = (session.query(HVACSegment)
                .filter(HVACSegment.from_component_id.in_(ends),
                        HVACSegment.to_component_id.in_(ends)).all())
    for segment in segments:
        segment.length = length_ft
    session.flush()
    return {segment.hvac_path_id for segment in segments}


def next_link_name(session, project_id):
    used = {name for (name,) in session.query(RouteLink.name).filter_by(project_id=project_id)}
    n = 1
    while f"R{n}" in used:
        n += 1
    return f"R{n}"


def placed_link_ends(session, project_id):
    """{(route_link_id, drawing_id, page_number)} of the riser markers saved on drawings."""
    rows = (session.query(DrawingElement)
            .filter_by(project_id=project_id, element_type='component').all())
    return {(row.properties['route_link_id'], row.drawing_id, row.page_number)
            for row in rows if (row.properties or {}).get('route_link_id')}


def waiting_links(session, project_id, drawing_id, page_number, links_on_page):
    """Risers whose other end is placed but whose end on this page is not.

    ``links_on_page`` holds the link ids of the markers now on the page, which
    may not have been saved yet.
    """
    placed = placed_link_ends(session, project_id)
    here = (drawing_id, page_number)
    return [link for link in session.query(RouteLink).filter_by(project_id=project_id)
            if here in link.ends and link.id not in links_on_page
            and (link.id, *link.other_end(*here)) in placed]


def project_pages(session, project_id):
    """One dict per PDF page in the project: its floor and what is placed on it."""
    counts = {
        'spaces': Counter(), 'components': Counter(), 'paths': Counter(),
    }
    for drawing_id, page, space_id in (
            session.query(RoomBoundary.drawing_id, RoomBoundary.page_number, RoomBoundary.space_id)
            .distinct()):
        counts['spaces'][drawing_id, page or 1] += 1
    path_ends = set()
    for segment in (session.query(HVACSegment).join(HVACSegment.hvac_path)
                    .filter_by(project_id=project_id)):
        for comp in (segment.from_component, segment.to_component):
            if comp is not None:
                path_ends.add((comp.drawing_id, comp.page_number or 1, segment.hvac_path_id))
    for drawing_id, page, _path in path_ends:
        counts['paths'][drawing_id, page] += 1
    # One marker can have a row per path that uses it, so count positions
    markers = set()
    for e in session.query(DrawingElement).filter_by(project_id=project_id, element_type='component'):
        zoom = (e.properties or {}).get('saved_zoom') or 1.0
        markers.add((e.drawing_id, e.page_number,
                     round((e.x_position or 0) / zoom), round((e.y_position or 0) / zoom)))
    for drawing_id, page, _x, _y in markers:
        counts['components'][drawing_id, page] += 1

    rows = []
    for drawing in session.query(Drawing).filter_by(project_id=project_id).order_by(Drawing.name):
        records = {p.page_number: p for p in
                   session.query(DrawingPage).filter_by(drawing_id=drawing.id)}
        total = _pdf_page_count(drawing)
        used = {page for c in counts.values() for d, page in c if d == drawing.id}
        for number in range(1, max([total, 1, *records, *used]) + 1):
            record = records.get(number)
            rows.append({
                'drawing_id': drawing.id, 'drawing_name': drawing.name, 'page_number': number,
                'floor_label': record.floor_label if record else None,
                'elevation_ft': record.floor_elevation_ft if record else None,
                **{kind: c[drawing.id, number] for kind, c in counts.items()},
            })
    return rows


def _pdf_page_count(drawing):
    """Pages in the drawing's PDF, or 0 when the file cannot be read."""
    try:
        import fitz
        with fitz.open(drawing.get_absolute_file_path()) as pdf:
            return len(pdf)
    except Exception:
        return 0
