#!/usr/bin/env python3
"""
Remove HVAC path drawing elements that were copied onto the wrong PDF page.

Before the fix in DrawingElementManager.save_elements, every page change saved
the whole overlay under the page being left, including path segments that
belong to another page (they sit in the overlay hidden). Each page the user
flipped through got a permanent copy of the path, which then drew on that page.

A path-linked DrawingElement is a stray copy when it sits on the same drawing
as its HVAC component(s) but on a page none of them are on. The authoritative
page is HVACComponent.page_number.

Dry run by default. Pass --apply to delete (a timestamped backup of the
database file is written first). Pass --db to point at another database.
"""

import argparse
import shutil
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

DEFAULT_DB = Path.home() / "Documents" / "AcousticAnalysis" / "acoustic_analysis.db"

STRAY_COMPONENTS = """
SELECT de.id, de.drawing_id, de.page_number, de.hvac_path_id, c.page_number
FROM drawing_elements de
JOIN hvac_components c ON c.id = de.hvac_component_id
WHERE de.element_type = 'component'
  AND de.hvac_path_id IS NOT NULL
  AND c.drawing_id = de.drawing_id
  AND c.page_number IS NOT NULL
  AND c.page_number != de.page_number
"""

STRAY_SEGMENTS = """
SELECT de.id, de.drawing_id, de.page_number, de.hvac_path_id,
       fc.page_number || '/' || tc.page_number
FROM drawing_elements de
JOIN hvac_segments s ON s.id = de.hvac_segment_id
JOIN hvac_components fc ON fc.id = s.from_component_id
JOIN hvac_components tc ON tc.id = s.to_component_id
WHERE de.element_type = 'segment'
  AND de.hvac_path_id IS NOT NULL
  AND fc.drawing_id = de.drawing_id
  AND tc.drawing_id = de.drawing_id
  AND fc.page_number IS NOT NULL
  AND tc.page_number IS NOT NULL
  AND de.page_number != fc.page_number
  AND de.page_number != tc.page_number
"""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--apply", action="store_true", help="delete the stray rows")
    args = parser.parse_args()

    if not args.db.exists():
        print(f"Database not found: {args.db}")
        return 1

    conn = sqlite3.connect(args.db)
    try:
        rows = [("component", *r) for r in conn.execute(STRAY_COMPONENTS)]
        rows += [("segment", *r) for r in conn.execute(STRAY_SEGMENTS)]
        if not rows:
            print("No cross-page path copies found.")
            return 0

        summary = {}
        for kind, _id, drawing_id, page, path_id, _true_page in rows:
            summary.setdefault((drawing_id, path_id, kind), set()).add(page)
        print(f"Found {len(rows)} stray path element(s):")
        for (drawing_id, path_id, kind), pages in sorted(summary.items()):
            print(f"  drawing {drawing_id}, path {path_id}: {kind} copies on pages "
                  f"{sorted(pages)}")

        if not args.apply:
            print("\nDry run only. Re-run with --apply to delete them.")
            return 0

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = args.db.with_name(f"{args.db.stem}.backup_{stamp}{args.db.suffix}")
        conn.close()
        shutil.copy2(args.db, backup)
        print(f"\nBackup written: {backup}")

        conn = sqlite3.connect(args.db)
        ids = [r[1] for r in rows]
        conn.executemany("DELETE FROM drawing_elements WHERE id = ?", [(i,) for i in ids])
        conn.commit()
        print(f"Deleted {len(ids)} row(s).")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
