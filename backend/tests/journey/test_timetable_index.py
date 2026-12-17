"""Unit tests for Person 2 timetable index."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.journey.station_index import DEFAULT_TIMETABLE_CSV  # noqa: E402
from raahi.journey.timetable_index import (  # noqa: E402
    TimetableIndex,
    get_timetable_index,
)


class TimetableIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [
            {
                "stnSerialNumber": "1",
                "trainNumber": "13009",
                "trainName": "Doon Express",
                "station_code": "HWH",
                "station_name": "Howrah",
                "distance": "0",
                "arrivalTime": "08:25 PM",
                "departureTime": "08:25 PM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "13009",
                "trainName": "Doon Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "1200",
                "arrivalTime": "10:18 PM",
                "departureTime": "10:20 PM",
            },
            {
                "stnSerialNumber": "3",
                "trainNumber": "13009",
                "trainName": "Doon Express",
                "station_code": "YNRK",
                "station_name": "Yog Nagari Rishikesh",
                "distance": "1528",
                "arrivalTime": "05:25 AM",
                "departureTime": "05:25 AM",
            },
            {
                "stnSerialNumber": "1",
                "trainNumber": "22968",
                "trainName": "Placeholder Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "04:05 AM",
                "departureTime": "04:05 AM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "22968",
                "trainName": "Placeholder Express",
                "station_code": "LKO",
                "station_name": "Lucknow",
                "distance": "235",
                "arrivalTime": "04:05 AM",
                "departureTime": "04:05 AM",
            },
            {
                "stnSerialNumber": "3",
                "trainNumber": "22968",
                "trainName": "Placeholder Express",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "450",
                "arrivalTime": "04:05 AM",
                "departureTime": "04:05 AM",
            },
        ]
        self.index = TimetableIndex.from_rows(self.rows)

    def test_train_and_station_lookups(self) -> None:
        self.assertEqual(self.index.train_count, 2)
        doon = self.index.get_train("13009")
        self.assertIsNotNone(doon)
        assert doon is not None
        self.assertFalse(doon.is_placeholder)
        self.assertTrue(doon.has_segment("HWH", "BE"))
        self.assertFalse(doon.has_segment("BE", "HWH"))
        self.assertEqual(doon.stops[1].arr_day_offset, 0)
        self.assertEqual(doon.stops[2].arr_day_offset, 1)

        # Terminus YNRK should have no onward departures.
        self.assertEqual(self.index.departures_from_station("YNRK"), [])
        # Placeholder trains excluded by default from departures.
        be_deps = self.index.departures_from_station("BE")
        self.assertEqual([d.train_number for d in be_deps], ["13009"])
        self.assertEqual(
            [d.train_number for d in self.index.departures_from_station("BE", include_placeholders=True)],
            ["22968", "13009"],
        )

    def test_compiled_json_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / "compiled.json"
            self.index.save_compiled_json(out)
            reloaded = TimetableIndex.from_compiled_json(out)
            self.assertEqual(reloaded.train_count, 2)
            self.assertEqual(
                reloaded.get_train("13009").stops[2].arr_min_from_origin_day0,  # type: ignore[union-attr]
                self.index.get_train("13009").stops[2].arr_min_from_origin_day0,  # type: ignore[union-attr]
            )

    def test_real_dataset_corridor_trains_if_present(self) -> None:
        if not DEFAULT_TIMETABLE_CSV.exists():
            self.skipTest("Raw dataset not present locally")
        tt = get_timetable_index()
        self.assertEqual(tt.train_count, 3892)
        doon = tt.get_train("13009")
        ayodhya = tt.get_train("14205")
        self.assertIsNotNone(doon)
        self.assertIsNotNone(ayodhya)
        assert doon is not None and ayodhya is not None
        self.assertFalse(doon.is_placeholder)
        self.assertFalse(ayodhya.is_placeholder)
        be_arr = doon.get_stop("BE")
        be_dep = ayodhya.get_stop("BE")
        assert be_arr is not None and be_dep is not None
        self.assertEqual(be_arr.arrival_time, "10:18 PM")
        self.assertEqual(be_arr.arr_day_offset, 1)
        self.assertEqual(be_dep.departure_time, "11:36 PM")

        # Verify anomalous train 17029 and 17030 day rollovers are repaired without false +1 day.
        t17029 = tt.get_train("17029")
        t17030 = tt.get_train("17030")
        assert t17029 is not None and t17030 is not None
        self.assertEqual(t17029.stops[-1].arr_day_offset, 1)
        self.assertEqual(t17030.stops[-1].arr_day_offset, 1)
        hg_17029 = t17029.get_stop("HG")
        sur_17029 = t17029.get_stop("SUR")
        assert hg_17029 is not None and sur_17029 is not None
        self.assertGreater(hg_17029.stop_seq, sur_17029.stop_seq)
        self.assertEqual(hg_17029.arr_day_offset, 0)


if __name__ == "__main__":
    unittest.main()
