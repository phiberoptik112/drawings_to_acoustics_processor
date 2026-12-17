#!/usr/bin/env python3
"""
Regressions for HVAC paths leaking across PDF pages.

- Saving a page must not stamp elements from other pages onto it. The overlay
  can hold path segments that belong to another page (hidden at draw time).
  Page changes used to save the whole overlay under the page being left, so a
  path drawn on page 17 gained a permanent copy on every page flipped through.
- A page save must not delete or duplicate a path's rows: it updates them in
  place, and only backfills a missing row when the element lives nowhere else.
- Saving a path twice must not leave duplicate rows.
- The overlay hides elements that have no page instead of drawing them on
  every page.
"""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from models.database import Base  # noqa: E402
import models  # noqa: E402,F401  (registers all tables on Base)
from models.hvac import HVACPath  # noqa: E402
from models.drawing_elements import DrawingElement, DrawingElementManager  # noqa: E402

DRAWING, PROJECT, PATH = 24, 1, 16


def _segment(page, seg_id, path_id=None, start_x=10):
    return {
        'type': 'segment', 'start_x': start_x, 'start_y': 10, 'end_x': 50, 'end_y': 10,
        'length_real': 4.0, 'page_number': page, 'db_segment_id': seg_id,
        'hvac_path_id': path_id,
    }


def _component(page, comp_id, path_id=None, x=10):
    return {
        'type': 'component', 'x': x, 'y': 10, 'component_type': 'vav',
        'page_number': page, 'db_component_id': comp_id, 'hvac_path_id': path_id,
    }


class ElementSaveTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine)
        self.manager = DrawingElementManager(self.Session)
        s = self.Session()
        s.add(HVACPath(id=PATH, project_id=PROJECT, name="Supply 1"))
        s.commit()
        s.close()

    def _save(self, overlay, page):
        return self.manager.save_elements(DRAWING, PROJECT, overlay, page)

    def _rows(self, **filters):
        s = self.Session()
        try:
            q = s.query(DrawingElement)
            for k, v in filters.items():
                q = q.filter(getattr(DrawingElement, k) == v)
            return [(r.page_number, r.element_type, r.x_position) for r in q]
        finally:
            s.close()

    def _pages_with_segment(self, seg_id):
        return sorted(p for p, _, _ in self._rows(hvac_segment_id=seg_id))

    # --- cross-page copies -------------------------------------------------

    def test_off_page_path_segment_not_saved_to_current_page(self):
        overlay = {'segments': [_segment(page=17, seg_id=39, path_id=PATH)]}
        for page in (1, 2, 3):
            self._save(overlay, page)
        self.assertEqual(self._pages_with_segment(39), [])

    def test_on_page_and_unpaged_elements_still_saved(self):
        overlay = {'segments': [_segment(page=2, seg_id=40, path_id=PATH),
                                _segment(page=None, seg_id=41, path_id=PATH)]}
        self._save(overlay, 2)
        self.assertEqual(self._pages_with_segment(40), [2])
        self.assertEqual(self._pages_with_segment(41), [2])

    def test_segment_without_path_is_not_saved(self):
        # Loose ducts are work in progress until they join a path
        self._save({'segments': [_segment(page=2, seg_id=42)]}, 2)
        self.assertEqual(self._pages_with_segment(42), [])

    # --- path rows are updated in place ------------------------------------

    def _save_path(self, page=17, x=10):
        self.manager.save_path_elements(
            DRAWING, PROJECT, PATH,
            [_component(page, 376, PATH, x=x)], [_segment(page, 39, PATH, start_x=x)],
            page_number=page)

    def test_page_save_keeps_path_rows_missing_from_overlay(self):
        self._save_path()
        # Path elements not loaded into the overlay (e.g. registration failed)
        self._save({'rectangles': [], 'segments': []}, 17)
        self.assertEqual(len(self._rows(hvac_path_id=PATH)), 2)

    def test_page_save_updates_moved_path_component_in_place(self):
        self._save_path(x=10)
        for _ in range(3):
            self._save({'components': [_component(17, 376, PATH, x=99)]}, 17)
        self.assertEqual(self._rows(hvac_component_id=376), [(17, 'component', 99)])

    def test_page_save_backfills_new_path_element_once(self):
        self._save_path()
        overlay = {'components': [_component(17, 377, PATH)]}
        self._save(overlay, 17)
        self._save(overlay, 17)
        self.assertEqual(len(self._rows(hvac_component_id=377)), 1)

    def test_no_backfill_when_element_lives_on_another_page(self):
        self._save_path(page=17)
        # Same component wrongly tagged for page 3 in memory
        self._save({'components': [_component(3, 376, PATH)]}, 3)
        self.assertEqual([p for p, _, _ in self._rows(hvac_component_id=376)], [17])

    def test_no_backfill_for_deleted_path(self):
        self._save({'components': [_component(17, 500, path_id=999)]}, 17)
        self.assertEqual(self._rows(hvac_component_id=500), [])

    def test_page_save_collapses_duplicate_path_rows(self):
        self._save_path()
        s = self.Session()
        s.add(DrawingElement(drawing_id=DRAWING, project_id=PROJECT, element_type='component',
                             page_number=17, hvac_path_id=PATH, hvac_component_id=376))
        s.commit()
        s.close()
        self._save({'components': [_component(17, 376, PATH, x=42)]}, 17)
        self.assertEqual(self._rows(hvac_component_id=376), [(17, 'component', 42)])

    def test_unlinked_elements_still_replaced_per_page(self):
        self._save({'segments': [_segment(5, None)]}, 5)
        self._save({'segments': []}, 5)
        self.assertEqual(self._rows(page_number=5), [])

    def test_saving_path_twice_does_not_duplicate(self):
        self._save_path()
        self._save_path()
        self.assertEqual(len(self._rows(hvac_path_id=PATH)), 2)


class OverlayPageFilterTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from drawing.drawing_overlay import DrawingOverlay
        self.overlay = DrawingOverlay()
        self.overlay.current_page = 2

    def test_pageless_elements_hidden(self):
        self.assertFalse(self.overlay._is_segment_drawn(_segment(None, 1)))
        self.assertFalse(self.overlay._is_component_drawn(_component(None, 1)))

    def test_current_and_other_page(self):
        self.assertTrue(self.overlay._is_segment_drawn(_segment(2, 1)))
        self.assertFalse(self.overlay._is_segment_drawn(_segment(3, 1)))

    def test_loaded_and_created_elements_get_current_page(self):
        seg = _segment(None, 1)
        self.overlay.load_elements_data({'segments': [seg]})
        self.assertEqual(seg['page_number'], 2)
        comp = _component(None, 2)
        self.overlay.handle_element_created(comp)
        self.assertEqual(comp['page_number'], 2)


if __name__ == "__main__":
    unittest.main()
