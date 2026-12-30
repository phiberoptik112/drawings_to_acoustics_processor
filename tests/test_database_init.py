"""First-run and upgrade behaviour of initialize_database, including on Windows."""

import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from models import database as db
from models import get_session
from models.space import Space, RoomBoundary
from models.hvac import HVACSegment
from utils import general_utils
from utils import settings_manager


class _StatWithoutBlocks:
    """os.stat_result as it looks on Windows, where st_blocks does not exist."""

    def __init__(self, real):
        self._real = real

    def __getattr__(self, name):
        if name == "st_blocks":
            raise AttributeError(name)
        return getattr(self._real, name)


@pytest.fixture(autouse=True)
def _restore_engine():
    saved = db.engine, db.SessionLocal
    db.engine = db.SessionLocal = None
    yield
    db.close_database()
    db.engine, db.SessionLocal = saved


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    return tmp_path


def _use_custom_path(monkeypatch, path):
    class Settings:
        def get_database_path(self):
            return path

    monkeypatch.setattr(settings_manager, "get_settings_manager", lambda: Settings())


def _make_old_database(path):
    """Tables as an early version created them, with one space on a drawing."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE projects (id INTEGER PRIMARY KEY, name VARCHAR(255) NOT NULL);
        CREATE TABLE drawings (
            id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL,
            name VARCHAR(255) NOT NULL, file_path VARCHAR(1000) NOT NULL);
        CREATE TABLE spaces (
            id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL,
            name VARCHAR(255) NOT NULL, floor_area FLOAT);
        CREATE TABLE room_boundaries (
            id INTEGER PRIMARY KEY, space_id INTEGER NOT NULL, drawing_id INTEGER NOT NULL,
            x_position FLOAT NOT NULL, y_position FLOAT NOT NULL,
            width FLOAT NOT NULL, height FLOAT NOT NULL);
        CREATE TABLE hvac_segments (
            id INTEGER PRIMARY KEY, hvac_path_id INTEGER NOT NULL,
            length FLOAT NOT NULL, segment_order INTEGER NOT NULL);
        INSERT INTO projects VALUES (1, 'P');
        INSERT INTO drawings VALUES (1, 1, 'M-1', 'a.pdf'), (2, 1, 'M-2', 'b.pdf');
        INSERT INTO spaces VALUES (1, 1, 'Room 101', 200.0), (2, 1, 'No boundary', 50.0);
        INSERT INTO room_boundaries VALUES
            (1, 1, 1, 0, 0, 5, 5), (2, 1, 2, 0, 0, 5, 5), (3, 1, 2, 9, 0, 5, 5);
        """
    )
    conn.commit()
    conn.close()


def test_existing_database_opens_without_st_blocks(tmp_path, monkeypatch):
    path = str(tmp_path / "a.db")
    db.initialize_database(path)
    db.close_database()

    real_stat = os.stat
    monkeypatch.setattr(db.os, "stat", lambda *a, **k: _StatWithoutBlocks(real_stat(*a, **k)))
    assert db.initialize_database(path) == path


def test_custom_path_from_settings(tmp_path, monkeypatch):
    path = str(tmp_path / "custom.db")
    _use_custom_path(monkeypatch, path)
    assert db.initialize_database() == path
    assert os.path.exists(path)
    assert not (tmp_path / "README.txt").exists()


def test_first_run_creates_documents_database_on_windows(home, monkeypatch):
    _use_custom_path(monkeypatch, None)
    monkeypatch.setattr(general_utils.sys, "platform", "win32")
    path = db.initialize_database()
    assert os.path.samefile(path, home / "Documents" / "AcousticAnalysis" / "acoustic_analysis.db")
    assert not (home / "Library").exists()


def test_windows_keeps_using_database_in_the_old_location(home, monkeypatch):
    monkeypatch.setattr(general_utils.sys, "platform", "win32")
    old = home / "Library" / "Application Support" / "AcousticAnalysis"
    old.mkdir(parents=True)
    (old / "acoustic_analysis.db").touch()
    assert os.path.samefile(general_utils.ensure_user_data_directory(), old)


def test_old_database_gains_every_model_column(tmp_path):
    path = str(tmp_path / "old.db")
    _make_old_database(path)
    db.initialize_database(path)

    conn = sqlite3.connect(path)
    for table in db.Base.metadata.sorted_tables:
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table.name})")}
        assert {c.name for c in table.columns} <= have, table.name
    conn.close()

    session = get_session()
    try:
        # Linked to the drawing holding most of its boundaries
        assert session.get(Space, 1).drawing_id == 2
        assert session.get(Space, 2).drawing_id is None
        assert {b.page_number for b in session.query(RoomBoundary)} == {1}
        assert session.query(HVACSegment).count() == 0
    finally:
        session.close()


def test_failed_init_does_not_look_initialized(tmp_path):
    path = tmp_path / "not_a_db.db"
    path.write_bytes(b"this is not a sqlite database file" * 50)
    for _ in range(2):
        with pytest.raises(Exception):
            db.initialize_database(str(path))
        assert db.engine is None
