"""Unit tests for Person 2 railway time and day-offset utilities."""

from __future__ import annotations

import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.journey.time_utils import (  # noqa: E402
    IST,
    journey_duration_minutes,
    parse_railway_time,
    resolve_route_stop_times,
    to_iso_ist,
    to_journey_datetime,
    transfer_duration_minutes,
)


class TimeUtilsTests(unittest.TestCase):
    def test_parse_railway_time_handles_12h_24h_and_missing(self) -> None:
        self.assertEqual(parse_railway_time("12:00 AM"), 0)
        self.assertEqual(parse_railway_time("08:25 PM"), 20 * 60 + 25)
        self.assertEqual(parse_railway_time("22:18"), 22 * 60 + 18)
        self.assertIsNone(parse_railway_time(None))
        self.assertIsNone(parse_railway_time(""))
        self.assertIsNone(parse_railway_time("  "))
        self.assertIsNone(parse_railway_time("--"))
        with self.assertRaises(ValueError):
            parse_railway_time("not-a-time")

    def test_overnight_and_multiday_day_offsets(self) -> None:
        stops = [
            {"station_code": "HWH", "arrivalTime": "", "departureTime": "08:25 PM"},
            {"station_code": "DHN", "arrivalTime": "01:15 AM", "departureTime": "01:20 AM"},
            {"station_code": "BE", "arrivalTime": "10:18 PM", "departureTime": "10:20 PM"},
            {"station_code": "DDN", "arrivalTime": "06:35 AM", "departureTime": ""},
        ]
        resolved = resolve_route_stop_times(stops)
        self.assertEqual([s.arr_day_offset for s in resolved], [0, 1, 1, 2])
        self.assertEqual([s.dep_day_offset for s in resolved], [0, 1, 1, 2])
        self.assertTrue(resolved[0].arrival_inferred_from_departure)
        self.assertTrue(resolved[3].departure_inferred_from_arrival)

        start_dt = to_journey_datetime("2026-12-18", resolved[0].dep_min_from_origin_day0)
        end_dt = to_journey_datetime("2026-12-18", resolved[3].arr_min_from_origin_day0)
        self.assertEqual(start_dt.isoformat(), "2026-12-18T20:25:00+05:30")
        self.assertEqual(end_dt.isoformat(), "2026-12-20T06:35:00+05:30")
        self.assertEqual(journey_duration_minutes(start_dt, end_dt), 34 * 60 + 10)

    def test_missing_intermediate_time_is_not_treated_as_midnight(self) -> None:
        stops = [
            {"station_code": "AAA", "arrivalTime": "08:00 PM", "departureTime": "08:00 PM"},
            {"station_code": "BBB", "arrivalTime": "", "departureTime": "09:15 PM"},
            {"station_code": "CCC", "arrivalTime": "10:00 PM", "departureTime": "10:00 PM"},
        ]
        resolved = resolve_route_stop_times(stops)
        self.assertIsNone(resolved[1].arr_min_from_origin_day0)
        self.assertIsNone(resolved[1].arr_day_offset)
        self.assertEqual(resolved[1].dep_day_offset, 0)
        self.assertEqual(resolved[2].arr_day_offset, 0)

    def test_transfer_and_timezone_conversions(self) -> None:
        arr = datetime(2026, 12, 19, 22, 18, tzinfo=IST)
        dep = datetime(2026, 12, 19, 23, 36, tzinfo=IST)
        self.assertEqual(transfer_duration_minutes(arr, dep), 78)
        self.assertEqual(transfer_duration_minutes(dep, arr), -78)

        utc_dt = datetime(2026, 12, 19, 16, 48, tzinfo=timezone.utc)
        self.assertEqual(to_iso_ist(utc_dt), "2026-12-19T22:18:00+05:30")
        with self.assertRaises(ValueError):
            journey_duration_minutes(datetime(2026, 12, 19, 10, 0), dep)
        with self.assertRaises(ValueError):
            to_journey_datetime(date(2026, 12, 18), 0)  # sanity check valid
            journey_duration_minutes(dep, arr)


if __name__ == "__main__":
    unittest.main()
