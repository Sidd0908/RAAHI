"""Trains with broken (placeholder) timetable times: Person 1 and Person 2 must agree on the list.

The delay ingestion (Person 1, ``load_route_order``) and the timetable index (Person 2,
``TrainSchedule.is_placeholder``) detect them with different rules. The trip validator rejects such
trains (PLACEHOLDER_SCHEDULE) and next-service lookup skips them, so no risk is ever computed on a
broken schedule, but only while both rules flag the same trains. This test fails if they drift apart.
Needs the raw timetable (gitignored); skipped without it.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "backend"))

TIMETABLE = REPO_ROOT / "data/raw/Indian-Railway-Network-and-Delays/train_routes_Sep2024.csv"


@unittest.skipUnless(TIMETABLE.exists(), "raw timetable not present")
class PlaceholderTrainsTests(unittest.TestCase):
    def test_both_rules_flag_the_same_trains(self):
        from raahi.intelligence.delay_ingestion import load_route_order
        from raahi.journey.timetable_index import TimetableIndex
        _, ours = load_route_order(TIMETABLE)
        theirs = {t.train_number for t in TimetableIndex.from_csv(TIMETABLE).all_trains() if t.is_placeholder}
        self.assertEqual(ours, theirs)
        self.assertEqual(len(ours), 341)                     # docs/DATA_DICTIONARY.md, R1


if __name__ == "__main__":
    unittest.main()
