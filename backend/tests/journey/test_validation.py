"""Unit tests for Mode A manual two-leg journey validation."""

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
    StationIndex,
    get_station_index,
)
from raahi.journey.timetable_index import (  # noqa: E402
    TimetableIndex,
    get_timetable_index,
)
from raahi.journey.validation import (  # noqa: E402
    JourneyValidationError,
    validate_two_leg_journey,
)


class ValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rows = [
            # Train 13009: HWH (20:25 d0) -> DHN (01:20 d1) -> BE (22:18 d1)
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
                "station_code": "DHN",
                "station_name": "Dhanbad",
                "distance": "260",
                "arrivalTime": "01:15 AM",
                "departureTime": "01:20 AM",
            },
            {
                "stnSerialNumber": "3",
                "trainNumber": "13009",
                "trainName": "Doon Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "1200",
                "arrivalTime": "10:18 PM",
                "departureTime": "10:20 PM",
            },
            # Train 14205: AYC (17:25 d0) -> BE (23:36 d0) -> DLI (04:20 d1)
            {
                "stnSerialNumber": "1",
                "trainNumber": "14205",
                "trainName": "Ayodhya Express",
                "station_code": "AYC",
                "station_name": "Ayodhya Cantt",
                "distance": "0",
                "arrivalTime": "05:25 PM",
                "departureTime": "05:25 PM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "14205",
                "trainName": "Ayodhya Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "370",
                "arrivalTime": "11:34 PM",
                "departureTime": "11:36 PM",
            },
            {
                "stnSerialNumber": "3",
                "trainNumber": "14205",
                "trainName": "Ayodhya Express",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "614",
                "arrivalTime": "04:20 AM",
                "departureTime": "04:20 AM",
            },
            # Train 15001: tight buffer 22:25 PM at BE -> DLI
            {
                "stnSerialNumber": "1",
                "trainNumber": "15001",
                "trainName": "Tight Connection Exp",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "10:25 PM",
                "departureTime": "10:25 PM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "15001",
                "trainName": "Tight Connection Exp",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "244",
                "arrivalTime": "03:00 AM",
                "departureTime": "03:00 AM",
            },
            # Train 15002: earlier departure 09:00 PM at BE (invalid chronology) and midnight train 15003
            {
                "stnSerialNumber": "1",
                "trainNumber": "15002",
                "trainName": "Early Exp",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "09:00 PM",
                "departureTime": "09:00 PM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "15002",
                "trainName": "Early Exp",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "244",
                "arrivalTime": "02:00 AM",
                "departureTime": "02:00 AM",
            },
            {
                "stnSerialNumber": "1",
                "trainNumber": "15003",
                "trainName": "Midnight Connector",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "12:15 AM",
                "departureTime": "12:15 AM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "15003",
                "trainName": "Midnight Connector",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "244",
                "arrivalTime": "05:00 AM",
                "departureTime": "05:00 AM",
            },
        ]
        self.tt = TimetableIndex.from_rows(self.rows)
        self.stations = StationIndex.from_rows(self.rows)

    def test_valid_two_leg_connection_with_overnight(self) -> None:
        itinerary = validate_two_leg_journey(
            self.tt,
            self.stations,
            train_a="13009",
            origin_station="HWH",
            transfer_station="BE",
            train_b="14205",
            destination_station="DLI",
            travel_date="2026-12-18",
            transfer_type="different_platform",
        )
        self.assertEqual(itinerary.leg_a.scheduled_departure, "2026-12-18T20:25:00+05:30")
        self.assertEqual(itinerary.leg_a.scheduled_arrival, "2026-12-19T22:18:00+05:30")
        self.assertEqual(itinerary.leg_b.scheduled_departure, "2026-12-19T23:36:00+05:30")
        self.assertEqual(itinerary.leg_b.scheduled_arrival, "2026-12-20T04:20:00+05:30")
        self.assertEqual(itinerary.transfer.transfer_duration_min, 78)
        self.assertEqual(itinerary.leg_a.series_key, "13009#2026-12-18")
        self.assertEqual(itinerary.leg_b.series_key, "14205#2026-12-19")
        # Compatible with Person 1 Transfer dataclass.
        p1_transfer = itinerary.transfer.to_intelligence_transfer()
        self.assertEqual(p1_transfer.buffer_profile.typical, 25)

    def test_wrong_transfer_station(self) -> None:
        with self.assertRaises(JourneyValidationError) as ctx:
            validate_two_leg_journey(
                self.tt,
                self.stations,
                train_a="13009",
                origin_station="HWH",
                transfer_station="AYC",
                train_b="14205",
                destination_station="DLI",
                travel_date="2026-12-18",
            )
        self.assertEqual(ctx.exception.code, "STOP_NOT_ON_ROUTE")

    def test_nonexistent_train(self) -> None:
        with self.assertRaises(JourneyValidationError) as ctx:
            validate_two_leg_journey(
                self.tt,
                self.stations,
                train_a="99999",
                origin_station="HWH",
                transfer_station="BE",
                train_b="14205",
                destination_station="DLI",
                travel_date="2026-12-18",
            )
        self.assertEqual(ctx.exception.code, "TRAIN_NOT_FOUND")

    def test_invalid_chronology(self) -> None:
        with self.assertRaises(JourneyValidationError) as ctx:
            validate_two_leg_journey(
                self.tt,
                self.stations,
                train_a="13009",
                origin_station="HWH",
                transfer_station="BE",
                train_b="15002",
                destination_station="DLI",
                travel_date="2026-12-18",
            )
        self.assertEqual(ctx.exception.code, "INVALID_CHRONOLOGY")

    def test_insufficient_transfer_buffer(self) -> None:
        with self.assertRaises(JourneyValidationError) as ctx:
            validate_two_leg_journey(
                self.tt,
                self.stations,
                train_a="13009",
                origin_station="HWH",
                transfer_station="BE",
                train_b="15001",
                destination_station="DLI",
                travel_date="2026-12-18",
                transfer_type="different_platform",  # min 15 vs 7 min gap
            )
        self.assertEqual(ctx.exception.code, "INSUFFICIENT_BUFFER")

    def test_midnight_crossing_transfer_when_allowed(self) -> None:
        itinerary = validate_two_leg_journey(
            self.tt,
            self.stations,
            train_a="13009",
            origin_station="HWH",
            transfer_station="BE",
            train_b="15003",
            destination_station="DLI",
            travel_date="2026-12-18",
            allow_next_day_transfer=True,
        )
        self.assertEqual(itinerary.leg_b.scheduled_departure, "2026-12-20T00:15:00+05:30")
        self.assertEqual(itinerary.transfer.transfer_duration_min, 117)

    def test_real_dataset_proposed_corridor_if_present(self) -> None:
        if not DEFAULT_TIMETABLE_CSV.exists():
            self.skipTest("Raw dataset not present locally")
        itinerary = validate_two_leg_journey(
            get_timetable_index(),
            get_station_index(),
            train_a="13009",
            origin_station="HWH",
            transfer_station="BE",
            train_b="14205",
            destination_station="DLI",
            travel_date="2026-12-18",
        )
        self.assertEqual(itinerary.leg_a.scheduled_arrival, "2026-12-19T22:18:00+05:30")
        self.assertEqual(itinerary.leg_b.scheduled_departure, "2026-12-19T23:36:00+05:30")
        self.assertEqual(itinerary.transfer.transfer_duration_min, 78)

    def test_custom_transfer_type_requires_custom_buffer(self) -> None:
        with self.assertRaises(JourneyValidationError) as ctx:
            validate_two_leg_journey(
                self.tt,
                self.stations,
                train_a="13009",
                origin_station="HWH",
                transfer_station="BE",
                train_b="14205",
                destination_station="DLI",
                travel_date="2026-12-18",
                transfer_type="custom",
                custom_buffer=None,
            )
        self.assertEqual(ctx.exception.code, "MISSING_CUSTOM_BUFFER")

        valid_custom = validate_two_leg_journey(
            self.tt,
            self.stations,
            train_a="13009",
            origin_station="HWH",
            transfer_station="BE",
            train_b="14205",
            destination_station="DLI",
            travel_date="2026-12-18",
            transfer_type="custom",
            custom_buffer={"min": 10, "typical": 20, "max": 30},
        )
        self.assertEqual(valid_custom.transfer.transfer_type, "custom")
        self.assertEqual(valid_custom.transfer.buffer_profile, {"min": 10, "typical": 20, "max": 30})

        with self.assertRaises(JourneyValidationError) as bad_ctx:
            validate_two_leg_journey(
                self.tt,
                self.stations,
                train_a="13009",
                origin_station="HWH",
                transfer_station="BE",
                train_b="14205",
                destination_station="DLI",
                travel_date="2026-12-18",
                transfer_type="custom",
                custom_buffer={"min": 30, "typical": 20, "max": 40},
            )
        self.assertEqual(bad_ctx.exception.code, "INVALID_BUFFER_PROFILE")


if __name__ == "__main__":
    unittest.main()
