"""Columns for floor elevations and duct risers (the route_links table itself
is created by create_all)."""

from .database import get_session
from .migrate_adjacency_schema import _ensure_columns


def ensure_floor_route_schema():
    """Run idempotent schema updates for floors and risers."""
    session = get_session()
    try:
        _ensure_columns(session, "drawing_pages", [("floor_elevation_ft", "REAL")])
        _ensure_columns(session, "hvac_components", [("route_link_id", "INTEGER")])
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
