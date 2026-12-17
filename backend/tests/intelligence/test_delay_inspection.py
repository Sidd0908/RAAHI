"""Tests for raahi.intelligence.delay_inspection.

The fixtures below are tiny hand-written files that copy the real dataset's layout
(header, time format, JSON shape). They exist only to exercise the checks and are
not used anywhere else. Run from the repository root:

    python -m pytest backend/tests/intelligence
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from raahi.intelligence.delay_inspection import (  # noqa: E402
    DELAY_CSV, DELAY_JSON, TIMETABLE_CSV, ZONES_JSON,
    clock_gap, dmy_to_iso, parse_clock, parse_delay_number, parse_json_delay,
    quantiles, run_inspection,
)

TIMETABLE = (
    "stnSerialNumber,trainNumber,trainName,station_code,station_name,distance,arrivalTime,departureTime\r\n"
    "1,11111,Test Express,AAA,Alpha,0,10:00 PM,10:00 PM\r\n"
    "2,11111,Test Express,BBB,Bravo,50,11:30 PM,11:35 PM\r\n"
    "3,11111,Test Express,CCC,Charlie,120,01:10 AM,01:10 AM\r\n"
)

DELAY_HEADER = "train,date,station,sch_arr,act_arr,arr_delay,sch_dep,act_dep,dep_delay\n"
DELAY_ROWS = [
    "11111,2024-09-01,AAA,10:00 PM,10:00 PM,0.0,10:00 PM,10:00 PM,0.0",
    "11111,2024-09-01,BBB,11:30 PM,11:50 PM,20.0,11:35 PM,11:55 PM,20.0",
    "11111,2024-09-01,CCC,01:10 AM,01:25 AM,15.0,01:10 AM,01:25 AM,15.0",
    "11111,2024-09-02,AAA,10:00 PM,10:01 PM,0.0,10:00 PM,10:01 PM,0.0",
    "11111,2024-09-02,BBB,11:30 PM,11:30 PM,0.0,11:35 PM,11:35 PM,0.0",
    "11111,2024-09-02,CCC,01:10 AM,02:10 PM,780.0,01:10 AM,02:10 PM,780.0",
]

DELAY_JSON_DATA = {
    "11111": {
        "01-09-2024": {
            "AAA": ["10:00 PM", "10:00 PM", "00M", "10:00 PM", "10:00 PM", "00M"],
            "BBB": ["11:30 PM", "11:50 PM", "20M", "11:35 PM", "11:55 PM", "20M"],
            "CCC": ["01:10 AM", "01:25 AM", "15M", "01:10 AM", "01:25 AM", "15M"],
        },
        "02-09-2024": {
            "AAA": ["10:00 PM", "10:01 PM", "00M", "10:00 PM", "10:01 PM", "00M"],
            "BBB": ["11:30 PM", "11:30 PM", "00M", "11:35 PM", "11:35 PM", "00M"],
            "CCC": ["01:10 AM", "02:10 PM", "13H", "01:10 AM", "02:10 PM", "13H"],
        },
        "03-09-2024": {},
    }
}

ZONES = {"AAA": "NR", "BBB": "NR", "CCC": "ECR"}


def write_dataset(folder: Path, delay_rows=DELAY_ROWS, delay_json=DELAY_JSON_DATA) -> None:
    (folder / TIMETABLE_CSV).write_text(TIMETABLE, encoding="utf-8", newline="")
    (folder / DELAY_CSV).write_text(DELAY_HEADER + "\n".join(delay_rows) + "\n", encoding="utf-8")
    (folder / DELAY_JSON).write_text(json.dumps(delay_json), encoding="utf-8")
    (folder / ZONES_JSON).write_text(json.dumps(ZONES), encoding="utf-8")


def check(result: dict, name: str) -> dict:
    return next(c for c in result["checks"] if c["check"] == name)


class ParsingTests(unittest.TestCase):
    def test_parse_clock(self):
        self.assertEqual(parse_clock("12:00 AM"), 0)
        self.assertEqual(parse_clock("12:30 PM"), 750)
        self.assertEqual(parse_clock("08:05 PM"), 1205)
        self.assertIsNone(parse_clock("8:05 PM"))
        self.assertIsNone(parse_clock("20:05"))

    def test_parse_delay_number(self):
        self.assertEqual(parse_delay_number("15.0"), 15)
        self.assertIsNone(parse_delay_number("-3.0"))
        self.assertIsNone(parse_delay_number("2.5"))
        self.assertIsNone(parse_delay_number("x"))

    def test_parse_json_delay(self):
        self.assertEqual(parse_json_delay("00M"), 0)
        self.assertEqual(parse_json_delay("1H 05M"), 65)
        self.assertEqual(parse_json_delay("12H"), 720)
        self.assertEqual(parse_json_delay("10H 7M"), 607)
        self.assertIsNone(parse_json_delay(""))
        self.assertIsNone(parse_json_delay("abc"))

    def test_dates_and_gaps(self):
        self.assertEqual(dmy_to_iso("02-09-2024"), "2024-09-02")
        self.assertIsNone(dmy_to_iso("2024-09-02"))
        self.assertEqual(clock_gap(1430, 5), 15)  # 11:50 PM -> 12:05 AM

    def test_quantiles_nearest_rank(self):
        values = list(range(1, 11))
        self.assertEqual(quantiles(values, (0.5, 0.9)), {"p50": 5, "p90": 9})
        self.assertEqual(quantiles([], (0.5,)), {"p50": None})


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_clean_fixture(self):
        write_dataset(self.folder)
        r = run_inspection(self.folder)
        c = r["delay_csv"]
        self.assertEqual(c["rows"], 6)
        self.assertEqual(c["runs"], 2)
        self.assertEqual(c["duplicate_keys_train_date_station"], 0)
        self.assertEqual(c["gap_vs_delay"]["one_minute_recorded_as_zero"], 2)  # AAA on 09-02, arr and dep
        self.assertEqual(c["delay_over"][">720"], 1)
        self.assertEqual(c["increments"], 4)
        self.assertEqual(c["increment_negative"], 1)  # 20 -> 15
        self.assertEqual(c["runs_on_trains_crossing_midnight"], 2)
        self.assertEqual(r["timetable"]["max_day_offset_distribution"], {1: 1})
        self.assertTrue(r["delay_json"]["identical_to_csv"])
        self.assertEqual(r["delay_json"]["empty_train_dates"], 1)
        self.assertEqual(check(r, "Delay column agrees with clock times")["status"], "WARN")
        self.assertFalse(any(x["status"] == "FAIL" for x in r["checks"]))

    def test_duplicates_and_unknown_station(self):
        rows = DELAY_ROWS + [DELAY_ROWS[0], "11111,2024-09-01,ZZZ,10:00 PM,10:00 PM,0.0,10:00 PM,10:00 PM,0.0"]
        write_dataset(self.folder, delay_rows=rows)
        r = run_inspection(self.folder)
        c = r["delay_csv"]
        self.assertEqual(c["exact_duplicate_rows"], 1)
        self.assertEqual(c["duplicate_keys_train_date_station"], 1)
        self.assertEqual(c["stations_not_in_timetable"], {"ZZZ": 1})
        self.assertEqual(c["stations_not_in_zones"], {"ZZZ": 1})
        self.assertEqual(c["runs_non_contiguous"], 1)
        self.assertEqual(check(r, "No duplicate (train, date, station)")["status"], "FAIL")
        self.assertFalse(r["delay_json"]["identical_to_csv"])

    def test_bad_formats_fail(self):
        rows = list(DELAY_ROWS)
        rows[1] = "11111,2024-09-01,BBB,23:30,11:50 PM,20.0,11:35 PM,11:55 PM,20.0"
        write_dataset(self.folder, delay_rows=rows)
        r = run_inspection(self.folder)
        self.assertEqual(check(r, "Delay CSV field formats")["status"], "FAIL")

    def test_json_mismatch_detected(self):
        changed = json.loads(json.dumps(DELAY_JSON_DATA))
        changed["11111"]["01-09-2024"]["BBB"][2] = "21M"
        write_dataset(self.folder, delay_json=changed)
        r = run_inspection(self.folder)
        self.assertEqual(r["delay_json"]["runs_with_different_records"], 1)

    def test_missing_files(self):
        with self.assertRaises(FileNotFoundError):
            run_inspection(self.folder)


if __name__ == "__main__":
    unittest.main()
