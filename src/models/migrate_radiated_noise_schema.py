"""
Database migrations for radiated noise and breakout noise schema changes.

Ensures that legacy databases gain newly added columns required by
Space (ceiling assembly fields), HVACComponent (placement context),
and the new RadiatedNoisePath/BreakoutNoisePath tables.
"""

from typing import List, Tuple
from sqlalchemy import text

from .database import get_session, Base


def _get_existing_tables(session) -> List[str]:
    result = session.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
    return [row[0] for row in result.fetchall()]


def _get_existing_columns(session, table_name: str) -> List[str]:
    result = session.execute(text(f"PRAGMA table_info({table_name})"))
    return [row[1] for row in result.fetchall()]  # column name is at index 1


def _ensure_columns(session, table: str, columns: List[Tuple[str, str]]):
    """
    Ensure the given columns exist on the table.

    Args:
        session: SQLAlchemy session
        table: table name
        columns: list of (column_name, column_sql_type_default_clause)
                 e.g., ("ceiling_assembly_type", "TEXT DEFAULT 'mineral_fiber_lay_in'")
    """
    existing_tables = set(_get_existing_tables(session))
    if table not in existing_tables:
        return

    existing = set(_get_existing_columns(session, table))
    for name, type_clause in columns:
        if name not in existing:
            session.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {type_clause}"))


def ensure_radiated_noise_schema():
    """Run idempotent schema updates for radiated noise tables if needed."""
    session = get_session()
    try:
        # Space model additions - ceiling assembly for radiated noise
        _ensure_columns(
            session,
            "spaces",
            [
                # Ceiling assembly type
                ("ceiling_assembly_type", "TEXT DEFAULT 'mineral_fiber_lay_in'"),
                # Custom ceiling attenuation values (dB) for 6 octave bands
                ("ceiling_attn_125", "REAL"),
                ("ceiling_attn_250", "REAL"),
                ("ceiling_attn_500", "REAL"),
                ("ceiling_attn_1000", "REAL"),
                ("ceiling_attn_2000", "REAL"),
                ("ceiling_attn_4000", "REAL"),
                # Roof assembly STC rating for rooftop units
                ("roof_assembly_stc", "INTEGER"),
            ],
        )

        # HVACComponent model additions - placement context for radiated noise
        _ensure_columns(
            session,
            "hvac_components",
            [
                # Equipment placement context
                ("placement_context", "TEXT"),
                ("placement_override", "INTEGER DEFAULT 0"),
                ("distance_to_receiver_ft", "REAL"),
                ("height_above_roof_ft", "REAL"),
            ],
        )

        # Create new tables if they don't exist
        existing_tables = set(_get_existing_tables(session))

        # RadiatedNoisePath table
        if "radiated_noise_paths" not in existing_tables:
            from . import radiated_noise  # noqa: F401
            Base.metadata.create_all(
                bind=session.get_bind(),
                tables=[radiated_noise.RadiatedNoisePath.__table__]
            )

        # BreakoutNoisePath table
        if "breakout_noise_paths" not in existing_tables:
            from . import radiated_noise  # noqa: F401
            Base.metadata.create_all(
                bind=session.get_bind(),
                tables=[radiated_noise.BreakoutNoisePath.__table__]
            )

        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
