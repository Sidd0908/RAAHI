"""Unit tests for Person 2 canonical station index."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.journey.station_index import (  # noqa: E402
    DEFAULT_TIMETABLE_CSV,
    AmbiguousStationError,
    StationIndex,
    StationNotFoundError,
    get_station_index,
    normalize_station_name,
)


class StationIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [
            {
                "trainNumber": "12303",
                "station_code": "BWN",
                "station_name": "Bardhaman",
            },
            {
                "trainNumber": "13009",
                "station_code": "BWN",
                "station_name": "Bardhaman",
            },
            {
                "trainNumber": "13010",
                "station_code": "BWN",
                "station_name": "Barddhaman",
            },
            {
                "trainNumber": "12303",
                "station_code": "LKO",
                "station_name": "Lucknow",
            },
            {
                "trainNumber": "12533",
                "station_code": "LJN",
                "station_name": "Lucknow",
            },
            {
                "trainNumber": "18422",
                "station_code": "SNPU",
                "station_name": "",
            },
        ]
        self.zones = {"BWN": "ER", "LKO": "NR", "LJN": "NER", "SNPU": "ECoR"}
        self.index = StationIndex.from_rows(self.rows, zones_mapping=self.zones)

    def test_normalize_station_name(self) -> None:
        self.assertEqual(normalize_station_name("  New-Delhi  Jn. "), "new delhi jn")

    def test_valid_code_and_alias_lookup(self) -> None:
        bwn = self.index.lookup_by_code("bwn")
        self.assertIsNotNone(bwn)
        assert bwn is not None
        self.assertEqual(bwn.station_code, "BWN")
        self.assertEqual(bwn.station_name, "Bardhaman")
        self.assertEqual(bwn.alternate_names, ("Barddhaman",))
        self.assertEqual(bwn.zone, "ER")
        self.assertEqual(bwn.train_count, 3)

        # Both spellings resolve to canonical BWN without merging unrelated stations.
        self.assertEqual(self.index.lookup_by_name("Barddhaman").station_code, "BWN")
        self.assertEqual(self.index.resolve("bardhaman").station_code, "BWN")

    def test_ambiguous_name_not_merged(self) -> None:
        candidates = self.index.lookup_candidates_by_name("Lucknow")
        self.assertEqual([c.station_code for c in candidates], ["LJN", "LKO"])
        self.assertTrue(all(c.ambiguous_name for c in candidates))

        with self.assertRaises(AmbiguousStationError) as ctx:
            self.index.lookup_by_name("Lucknow")
        self.assertEqual({c.station_code for c in ctx.exception.candidates}, {"LJN", "LKO"})

        # Exact code still resolves unambiguously.
        self.assertEqual(self.index.resolve("LKO").station_code, "LKO")
        self.assertEqual(self.index.resolve("LJN").station_code, "LJN")

    def test_missing_station_name_and_invalid_lookup(self) -> None:
        snpu = self.index.lookup_by_code("SNPU")
        self.assertIsNotNone(snpu)
        assert snpu is not None
        self.assertEqual(snpu.station_name, "")
        self.assertEqual(snpu.zone, "ECoR")

        self.assertIsNone(self.index.lookup_by_code("XXXX"))
        with self.assertRaises(StationNotFoundError):
            self.index.lookup_by_name("Does Not Exist")

    def test_real_dataset_station_index_if_present(self) -> None:
        if not DEFAULT_TIMETABLE_CSV.exists():
            self.skipTest("Raw dataset not present locally")
        idx = get_station_index()
        self.assertEqual(idx.count, 4735)
        be = idx.lookup_by_code("BE")
        self.assertIsNotNone(be)
        assert be is not None
        self.assertEqual(be.zone, "NR")
        lucknow_matches = idx.lookup_candidates_by_name("Lucknow")
        self.assertEqual({m.station_code for m in lucknow_matches}, {"LKO", "LJN"})


if __name__ == "__main__":
    unittest.main()
