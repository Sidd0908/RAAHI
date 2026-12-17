"""Unit tests for P0 next-service recovery lookup and decision deadline."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.journey.recovery import (  # noqa: E402
    calculate_decision_deadline,
    find_next_services,
)
from raahi.journey.station_index import DEFAULT_TIMETABLE_CSV  # noqa: E402
from raahi.journey.timetable_index import TimetableIndex, get_timetable_index  # noqa: E402


class RecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [
            # Too early (22:25) vs min buffer 15 after 22:18 arrival -> earliest 22:33
            {
                "stnSerialNumber": "1",
                "trainNumber": "15010",
                "trainName": "Too Tight Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "10:25 PM",
                "departureTime": "10:25 PM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "15010",
                "trainName": "Too Tight Express",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "244",
                "arrivalTime": "03:00 AM",
                "departureTime": "03:00 AM",
            },
            # Feasible same night: 23:36 -> 04:20
            {
                "stnSerialNumber": "1",
                "trainNumber": "14205",
                "trainName": "Ayodhya Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "11:36 PM",
                "departureTime": "11:36 PM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "14205",
                "trainName": "Ayodhya Express",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "244",
                "arrivalTime": "04:20 AM",
                "departureTime": "04:20 AM",
            },
            # Feasible overnight: 00:45 -> 05:30
            {
                "stnSerialNumber": "1",
                "trainNumber": "15011",
                "trainName": "Overnight Mail",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "12:45 AM",
                "departureTime": "12:45 AM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "15011",
                "trainName": "Overnight Mail",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "244",
                "arrivalTime": "05:30 AM",
                "departureTime": "05:30 AM",
            },
            # Third feasible: 02:10 -> 07:00
            {
                "stnSerialNumber": "1",
                "trainNumber": "15012",
                "trainName": "Morning Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "02:10 AM",
                "departureTime": "02:10 AM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "15012",
                "trainName": "Morning Express",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "244",
                "arrivalTime": "07:00 AM",
                "departureTime": "07:00 AM",
            },
            # Goes to wrong destination (LKO, not DLI)
            {
                "stnSerialNumber": "1",
                "trainNumber": "15013",
                "trainName": "Eastbound Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "11:00 PM",
                "departureTime": "11:00 PM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "15013",
                "trainName": "Eastbound Express",
                "station_code": "LKO",
                "station_name": "Lucknow",
                "distance": "235",
                "arrivalTime": "03:00 AM",
                "departureTime": "03:00 AM",
            },
        ]
        self.tt = TimetableIndex.from_rows(self.rows)

    def test_multiple_feasible_services_ordered_with_overnight_and_buffer(self) -> None:
        res = find_next_services(
            self.tt,
            transfer_station="BE",
            destination_station="DLI",
            expected_arrival="2026-12-19T22:18:00+05:30",
            min_buffer_min=15,
            lookahead_hours=12,
        )
        self.assertEqual([s.train_number for s in res.next_services], ["14205", "15011"])
        self.assertEqual(res.next_services[0].departure, "2026-12-19T23:36:00+05:30")
        self.assertEqual(res.next_services[1].departure, "2026-12-20T00:45:00+05:30")
        self.assertEqual(res.decision_deadline, "2026-12-19T23:21:00+05:30")

    def test_no_feasible_services_and_missing_timetable(self) -> None:
        res = find_next_services(
            self.tt,
            transfer_station="BE",
            destination_station="MUM",
            expected_arrival="2026-12-19T22:18:00+05:30",
            min_buffer_min=15,
        )
        self.assertEqual(res.next_services, ())
        self.assertIsNone(res.decision_deadline)
        self.assertIn("None found", res.message)

        unavail = find_next_services(
            None,
            transfer_station="BE",
            destination_station="DLI",
            expected_arrival="2026-12-19T22:18:00+05:30",
            min_buffer_min=15,
        )
        self.assertEqual(unavail.next_services, ())
        self.assertIsNone(unavail.decision_deadline)
        self.assertIn("unavailable", unavail.message.lower())

    def test_decision_deadline_helper(self) -> None:
        deadline, assumption = calculate_decision_deadline(
            "2026-12-20T00:10:00+05:30", 20, train_number="15011"
        )
        self.assertEqual(deadline, "2026-12-19T23:50:00+05:30")
        self.assertIn("15011", assumption)

    def test_real_dataset_bareilly_alternatives_if_present(self) -> None:
        if not DEFAULT_TIMETABLE_CSV.exists():
            self.skipTest("Raw dataset not present locally")
        res = find_next_services(
            get_timetable_index(),
            transfer_station="BE",
            expected_arrival="2026-12-19T22:18:00+05:30",
            min_buffer_min=15,
            exclude_trains={"13009", "14205"},
            lookahead_hours=6,
        )
        self.assertEqual(len(res.next_services), 2)
        self.assertIsNotNone(res.decision_deadline)


if __name__ == "__main__":
    unittest.main()
