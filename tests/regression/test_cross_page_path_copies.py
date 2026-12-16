#!/usr/bin/env python3
"""
Regression: saving a page must not stamp elements from other pages onto it.

The overlay can hold path segments that belong to another page (hidden at draw
time). Page changes used to save the whole overlay under the page being left,
so a path drawn on page 17 gained a permanent copy on every page flipped
through, and those copies then drew on those pages.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from models.database import Base  # noqa: E402
import models  # noqa: E402,F401  (registers all tables on Base)
from models.drawing_elements import DrawingElement, DrawingElementManager  # noqa: E402


def _segment(page, seg_id, path_id=None):
    return {
        'type': 'segment', 'start_x': 10, 'start_y': 10, 'end_x': 50, 'end_y': 10,
        'length_real': 4.0, 'page_number': page, 'db_segment_id': seg_id,
        'hvac_path_id': path_id,
    }


class CrossPageSaveTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine)
        self.manager = DrawingElementManager(self.Session)

    def _pages_with_segment(self, seg_id):
        s = self.Session()
        try:
            return sorted(p for (p,) in s.query(DrawingElement.page_number).filter(
                DrawingElement.hvac_segment_id == seg_id))
        finally:
            s.close()

    def test_off_page_path_segment_not_saved_to_current_page(self):
        overlay = {'segments': [_segment(page=17, seg_id=39, path_id=16)]}
        for page in (1, 2, 3):
            self.manager.save_elements(drawing_id=24, project_id=1,
                                       overlay_data=overlay, page_number=page)
        self.assertEqual(self._pages_with_segment(39), [])

    def test_on_page_and_unpaged_elements_still_saved(self):
        overlay = {'segments': [_segment(page=2, seg_id=40, path_id=16),
                                _segment(page=None, seg_id=41)]}
        self.manager.save_elements(drawing_id=24, project_id=1,
                                   overlay_data=overlay, page_number=2)
        self.assertEqual(self._pages_with_segment(40), [2])
        self.assertEqual(self._pages_with_segment(41), [2])


if __name__ == "__main__":
    unittest.main()
