"""
Catch-all schema migration: add any model column an older database is missing.

The other ensure_* migrations each list the columns they know about. Several
columns (spaces.drawing_id, spaces.room_type, room_boundaries.page_number,
hvac_segments.flow_rate, ...) were only ever added by scripts run by hand, so a
database last opened by an old version failed with "no such column". This step
compares every mapped table with the database and adds what is missing.
"""

import logging
from typing import List

from sqlalchemy import text

from .database import get_session, Base

logger = logging.getLogger(__name__)


def _default_clause(column) -> str:
    """SQL DEFAULT for a plain int/float/bool/str model default, else ''."""
    default = getattr(column.default, "arg", None)
    if isinstance(default, (bool, int, float)):
        return f" DEFAULT {int(default) if isinstance(default, bool) else default}"
    if isinstance(default, str):
        escaped = default.replace("'", "''")
        return f" DEFAULT '{escaped}'"
    return ""


def ensure_model_columns() -> List[str]:
    """Add missing columns; returns them as 'table.column'. Idempotent."""
    session = get_session()
    added = []
    try:
        dialect = session.get_bind().dialect
        for table in Base.metadata.sorted_tables:
            rows = session.execute(text(f'PRAGMA table_info("{table.name}")')).fetchall()
            if not rows:
                continue  # table itself is created by Base.metadata.create_all
            existing = {row[1] for row in rows}
            for column in table.columns:
                if column.name in existing:
                    continue
                # Added without NOT NULL: SQLite refuses it on a table that has
                # rows unless there is a default.
                session.execute(text(
                    f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" '
                    f"{column.type.compile(dialect=dialect)}{_default_clause(column)}"
                ))
                added.append(f"{table.name}.{column.name}")

        if "spaces.drawing_id" in added:
            # Older versions linked a space to its drawing only through its
            # boundaries. Use the drawing that holds most of them.
            session.execute(text(
                """
                UPDATE spaces SET drawing_id = (
                    SELECT rb.drawing_id FROM room_boundaries rb
                    WHERE rb.space_id = spaces.id
                    GROUP BY rb.drawing_id
                    ORDER BY COUNT(*) DESC, rb.drawing_id
                    LIMIT 1
                )
                WHERE drawing_id IS NULL
                """
            ))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    if added:
        logger.info("Added missing columns: %s", ", ".join(added))
    return added
