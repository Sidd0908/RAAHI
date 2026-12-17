"""Tests for raahi.intelligence.delay_ingestion.

Uses the same tiny hand-written fixture layout as test_delay_inspection.py.
Run from the repository root:

    python -m pytest backend/tests/intelligence
"""

from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from raahi.intelligence.delay_inspection import TIMETABLE_CSV  # noqa: E402
from raahi.intelligence.delay_ingestion import (  # noqa: E402
    OBSERVATION_COLUMNS, build_observations, load_route_order, observation_checks,
    validate_observations,
)
from test_delay_inspection import DELAY_ROWS, write_dataset  # noqa: E402

# Train 22222: placeholder times on most stops. Train 33333: route listed twice and a wrong serial.
EXTRA_TIMETABLE = (
    "1,22222,Placeholder Exp,AAA,Alpha,0,04:05 AM,04:05 AM\r\n"
    "2,22222,Placeholder Exp,BBB,Bravo,40,04:05 AM,04:05 AM\r\n"
    "3,22222,Placeholder Exp,CCC,Charlie,90,04:05 AM,04:05 AM\r\n"
    "1,33333,Doubled Exp,AAA,Alpha,0,06:00 AM,06:00 AM\r\n"
    "3,33333,Doubled Exp,BBB,Bravo,30,06:40 AM,06:42 AM\r\n"
    "2,33333,Doubled Exp,CCC,Charlie,70,07:30 AM,07:30 AM\r\n"
    "4,33333,Doubled Exp,AAA,Alpha,0,06:00 AM,06:00 AM\r\n"
    "5,33333,Doubled Exp,BBB,Bravo,30,06:40 AM,06:42 AM\r\n"
    "6,33333,Doubled Exp,CCC,Charlie,70,07:30 AM,07:30 AM\r\n"
)

EXTRA_DELAY_ROWS = [
    "33333,2024-09-05,AAA,06:00 AM,06:00 AM,0.0,06:00 AM,06:00 AM,0.0",
    "33333,2024-09-05,BBB,06:40 AM,06:45 AM,5.0,06:42 AM,06:47 AM,5.0",
    "33333,2024-09-05,ZZZ,07:00 AM,07:04 AM,4.0,07:01 AM,07:05 AM,4.0",
    "33333,2024-09-05,CCC,07:30 AM,07:32 AM,2.0,07:30 AM,07:32 AM,2.0",
]


def read_rows(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


class IngestionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        write_dataset(self.folder, delay_rows=DELAY_ROWS + EXTRA_DELAY_ROWS)
        with (self.folder / TIMETABLE_CSV).open("a", encoding="utf-8", newline="") as fh:
            fh.write(EXTRA_TIMETABLE)
        self.out = self.folder / "obs.csv"
        self.summary = build_observations(self.folder, self.out)
        self.rows = read_rows(self.out)

    def tearDown(self):
        self._tmp.cleanup()

    def run_rows(self, train, date):
        return [r for r in self.rows if r["train"] == train and r["run_date"] == date]

    def test_header_and_counts(self):
        self.assertEqual(list(self.rows[0].keys()), OBSERVATION_COLUMNS)
        self.assertEqual(self.summary["rows"], len(DELAY_ROWS) + len(EXTRA_DELAY_ROWS))
        self.assertEqual(self.summary["runs"], 3)

    def test_day_offsets_cross_midnight(self):
        run = self.run_rows("11111", "2024-09-01")
        self.assertEqual([r["sch_arr_min"] for r in run], ["1320", "1410", "1510"])  # 10 PM, 11:30 PM, 1:10 AM +1
        self.assertEqual(run[0]["sch_arr_min"], run[0]["sch_dep_min"])  # R5 origin
        self.assertEqual(run[-1]["sch_dep_min"], run[-1]["sch_arr_min"])  # R5 terminus
        self.assertEqual(run[2]["act_arr_min"], str(1510 + 15))

    def test_increments(self):
        run = self.run_rows("11111", "2024-09-01")
        self.assertEqual([r["delay_increment_min"] for r in run], ["", "20", "-5"])
        self.assertEqual(run[1]["prev_station"], "AAA")

    def test_long_delay_kept(self):
        run = self.run_rows("11111", "2024-09-02")
        self.assertEqual(run[-1]["delay_min"], "780")

    def test_flags(self):
        run = self.run_rows("33333", "2024-09-05")
        zzz = next(r for r in run if r["station"] == "ZZZ")
        self.assertEqual((zzz["station_known"], zzz["on_route"], zzz["zone"]), ("0", "0", ""))
        self.assertEqual(self.summary["unknown_station_rows"], 1)
        self.assertEqual(self.summary["off_route_rows"], 1)

    def test_route_repair_and_placeholder(self):
        order, placeholder = load_route_order(self.folder / TIMETABLE_CSV)
        self.assertEqual(order["33333"], {"AAA": 0, "BBB": 1, "CCC": 2})  # distance order, duplicates dropped
        self.assertIn("22222", placeholder)
        self.assertNotIn("11111", placeholder)

    def test_validation_passes(self):
        order, _ = load_route_order(self.folder / TIMETABLE_CSV)
        v = validate_observations(self.out, order)
        self.assertEqual(v["runs"], 3)
        self.assertTrue(all(c["status"] == "PASS" for c in observation_checks(v)), observation_checks(v))

    def test_validation_catches_bad_order(self):
        order, _ = load_route_order(self.folder / TIMETABLE_CSV)
        order["11111"] = {"AAA": 0, "CCC": 1, "BBB": 2}
        v = validate_observations(self.out, order)
        self.assertEqual(v["runs_out_of_route_order"], 2)


if __name__ == "__main__":
    unittest.main()
