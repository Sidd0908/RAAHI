"""Unit tests for Person 2 timetable dataset inspection utility."""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.journey.timetable_inspection import (  # noqa: E402
    inspect_timetable_csv,
    parse_clock_time_12h,
    reconstruct_train_route,
)


def _write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    fieldnames = [
        "stnSerialNumber",
        "trainNumber",
        "trainName",
        "station_code",
        "station_name",
        "distance",
        "arrivalTime",
        "departureTime",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


class TimetableInspectionTests(unittest.TestCase):
    def test_parse_clock_time_12h(self) -> None:
        self.assertEqual(parse_clock_time_12h("12:00 AM"), 0)
        self.assertEqual(parse_clock_time_12h("08:00 AM"), 8 * 60)
        self.assertEqual(parse_clock_time_12h("12:00 PM"), 12 * 60)
        self.assertEqual(parse_clock_time_12h("11:55 PM"), 23 * 60 + 55)
        self.assertIsNone(parse_clock_time_12h("25:00 PM"))
        self.assertIsNone(parse_clock_time_12h("14:30"))

    def test_reconstruct_route_overnight_and_serial_repair(self) -> None:
        rows = [
            {
                "stnSerialNumber": "1",
                "trainNumber": "04718",
                "trainName": "Test Overnight",
                "station_code": "AAA",
                "station_name": "Alpha",
                "distance": "0",
                "arrivalTime": "11:30 PM",
                "departureTime": "11:30 PM",
            },
            {
                "stnSerialNumber": "9",  # intentional serial typo
                "trainNumber": "04718",
                "trainName": "Test Overnight",
                "station_code": "BBB",
                "station_name": "Beta",
                "distance": "45",
                "arrivalTime": "11:55 PM",
                "departureTime": "12:05 AM",
            },
            {
                "stnSerialNumber": "3",
                "trainNumber": "04718",
                "trainName": "Test Overnight",
                "station_code": "CCC",
                "station_name": "Gamma",
                "distance": "120",
                "arrivalTime": "01:30 AM",
                "departureTime": "01:30 AM",
            },
        ]
        stops, notes = reconstruct_train_route(rows)
        self.assertEqual([s.station_code for s in stops], ["AAA", "BBB", "CCC"])
        self.assertEqual(stops[0].arr_day_offset, 0)
        self.assertEqual(stops[1].arr_day_offset, 0)
        self.assertEqual(stops[1].dep_day_offset, 1)
        self.assertEqual(stops[2].arr_day_offset, 1)
        self.assertIn("serial_out_of_order", notes)

    def test_inspect_detects_duplicates_missing_placeholders_and_mismatches(self) -> None:
        rows = [
            # Train 04718: doubled route + missing station_name + spelling conflict
            {
                "stnSerialNumber": "1",
                "trainNumber": "04718",
                "trainName": "Sample Express",
                "station_code": "AAA",
                "station_name": "Alpha",
                "distance": "0",
                "arrivalTime": "08:00 AM",
                "departureTime": "08:00 AM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "04718",
                "trainName": "Sample Express",
                "station_code": "BBB",
                "station_name": "",
                "distance": "50",
                "arrivalTime": "09:00 AM",
                "departureTime": "09:05 AM",
            },
            {
                "stnSerialNumber": "3",
                "trainNumber": "04718",
                "trainName": "Sample Express",
                "station_code": "AAA",
                "station_name": "Alpha Jn",
                "distance": "0",
                "arrivalTime": "08:00 AM",
                "departureTime": "08:00 AM",
            },
            # Train 22968: placeholder times across >2 stops + shared station_name
            {
                "stnSerialNumber": "1",
                "trainNumber": "22968",
                "trainName": "Placeholder Express",
                "station_code": "CCC",
                "station_name": "SameCity",
                "distance": "0",
                "arrivalTime": "04:05 AM",
                "departureTime": "04:05 AM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "22968",
                "trainName": "Placeholder Express",
                "station_code": "DDD",
                "station_name": "SameCity",
                "distance": "20",
                "arrivalTime": "04:05 AM",
                "departureTime": "04:05 AM",
            },
            {
                "stnSerialNumber": "3",
                "trainNumber": "22968",
                "trainName": "Placeholder Express",
                "station_code": "EEE",
                "station_name": "Epsilon",
                "distance": "40",
                "arrivalTime": "04:05 AM",
                "departureTime": "04:05 AM",
            },
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            csv_path = tmp / "timetable.csv"
            zones_path = tmp / "zones.json"
            _write_csv(csv_path, rows)
            zones_path.write_text(
                json.dumps({"AAA": "NR", "BBB": "NR", "CCC": "WR", "DDD": "WR", "EEE": "WR"}),
                encoding="utf-8",
            )

            report = inspect_timetable_csv(csv_path, zones_path=zones_path)

            self.assertEqual(report.total_rows, 6)
            self.assertEqual(report.unique_trains, 2)
            self.assertEqual(report.leading_zero_train_count, 1)
            self.assertEqual(report.missing_values["station_name"], 1)
            self.assertEqual(report.duplicate_train_station_pairs, {"04718": ["AAA"]})
            self.assertEqual(report.placeholder_time_trains, ["22968"])
            self.assertIn("AAA", report.codes_with_multiple_names)
            self.assertIn("SameCity", report.names_with_multiple_codes)
            self.assertEqual(report.stations_missing_in_zones_mapping, [])
            self.assertEqual(report.reconstructable_clean_trains, 1)
            self.assertIn("04718", report.trains_needing_route_repair)

    def test_malformed_serial_and_distance_do_not_crash(self) -> None:
        rows = [
            {
                "stnSerialNumber": "bad",
                "trainNumber": "99999",
                "trainName": "Malformed Row",
                "station_code": "AAA",
                "station_name": "Alpha",
                "distance": "",
                "arrivalTime": "08:00 AM",
                "departureTime": "08:00 AM",
            }
        ]
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "malformed.csv"
            _write_csv(csv_path, rows)
            report = inspect_timetable_csv(csv_path)
            self.assertEqual(report.total_rows, 1)
            self.assertEqual(report.non_1_start_serial_trains, ["99999"])

    def test_duplicate_station_with_time_inversion_avoids_false_rollover(self) -> None:
        # Modeled on 17029: duplicate HG row at 94km carries 10:58 PM before 09:49 PM TKWD.
        rows = [
            {
                "stnSerialNumber": "10",
                "trainNumber": "17029",
                "trainName": "Test Loop",
                "station_code": "SLGE",
                "station_name": "Sulerjavalge",
                "distance": "81",
                "arrivalTime": "09:03 PM",
                "departureTime": "09:04 PM",
            },
            {
                "stnSerialNumber": "11",
                "trainNumber": "17029",
                "trainName": "Test Loop",
                "station_code": "HG",
                "station_name": "Hotgi",
                "distance": "94",
                "arrivalTime": "10:58 PM",
                "departureTime": "11:00 PM",
            },
            {
                "stnSerialNumber": "12",
                "trainNumber": "17029",
                "trainName": "Test Loop",
                "station_code": "TKWD",
                "station_name": "Tikekarwadi",
                "distance": "102",
                "arrivalTime": "09:49 PM",
                "departureTime": "09:50 PM",
            },
            {
                "stnSerialNumber": "13",
                "trainNumber": "17029",
                "trainName": "Test Loop",
                "station_code": "SUR",
                "station_name": "Solapur",
                "distance": "109",
                "arrivalTime": "10:10 PM",
                "departureTime": "10:25 PM",
            },
            {
                "stnSerialNumber": "14",
                "trainNumber": "17029",
                "trainName": "Test Loop",
                "station_code": "HG",
                "station_name": "Hotgi",
                "distance": "124",
                "arrivalTime": "10:58 PM",
                "departureTime": "11:00 PM",
            },
            {
                "stnSerialNumber": "15",
                "trainNumber": "17029",
                "trainName": "Test Loop",
                "station_code": "GDGN",
                "station_name": "Gangapur",
                "distance": "189",
                "arrivalTime": "12:01 AM",
                "departureTime": "12:02 AM",
            },
        ]
        stops, notes = reconstruct_train_route(rows)
        self.assertEqual([s.station_code for s in stops], ["SLGE", "TKWD", "SUR", "HG", "GDGN"])
        self.assertEqual([s.arr_day_offset for s in stops], [0, 0, 0, 0, 1])
        self.assertEqual(notes, ["deduplicated_stations:1"])


if __name__ == "__main__":
    unittest.main()
