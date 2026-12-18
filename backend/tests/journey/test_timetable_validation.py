"""Tests for broken timetable detection, same_times_as grouping, and corridor verification."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.journey.recovery import find_next_services  # noqa: E402
from raahi.journey.station_index import (  # noqa: E402
    DEFAULT_TIMETABLE_CSV,
    StationIndex,
    get_station_index,
)
from raahi.journey.timetable_index import (  # noqa: E402
    TimetableIndex,
    TimetableStop,
    TrainSchedule,
    get_timetable_index,
)
from raahi.journey.timetable_validation import (  # noqa: E402
    inspect_raw_timetable_rows,
    inspect_timetable_index,
    inspect_train_schedule,
)
from raahi.journey.validation import (  # noqa: E402
    JourneyValidationError,
    validate_two_leg_journey,
)


class TimetableValidationTests(unittest.TestCase):
    def test_flags_missing_invalid_sequence_and_day_offset_issues(self) -> None:
        raw_rows = [
            {
                "stnSerialNumber": "1",
                "trainNumber": "99001",
                "trainName": "Broken Time Train",
                "station_code": "HWH",
                "station_name": "Howrah",
                "distance": "0",
                "arrivalTime": "08:00 AM",
                "departureTime": "25:99 PM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "99001",
                "trainName": "Broken Time Train",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "100",
                "arrivalTime": "",
                "departureTime": "10:00 AM",
            },
        ]
        raw_issues = inspect_raw_timetable_rows(raw_rows)
        self.assertIn("99001", raw_issues)
        codes = {i.code for i in raw_issues["99001"]}
        self.assertIn("INVALID_TIME_FORMAT", codes)
        self.assertIn("MISSING_STOP_TIME", codes)

        tt = TimetableIndex.from_rows(raw_rows)
        broken_sched = tt.get_train("99001")
        self.assertIsNotNone(broken_sched)
        assert broken_sched is not None
        report = inspect_train_schedule(broken_sched)
        self.assertFalse(report.safe_for_journey)
        self.assertTrue(any(i.code in ("INVALID_TIME_FORMAT", "BROKEN_TIMETABLE_RECORD") for i in report.issues))

        # Construct schedule with impossible chronological order & negative day offset
        bad_seq_sched = TrainSchedule(
            train_number="99002",
            train_name="Backwards Express",
            is_placeholder=False,
            stops=(
                TimetableStop("A", "Alpha", 1, 0.0, "10:00 AM", "10:00 AM", 600, 600, 0, 0)
                if False
                else TimetableStop(
                    stop_seq=1,
                    station_code="HWH",
                    station_name="Howrah",
                    distance_km=0.0,
                    arrival_time="10:00 AM",
                    departure_time="09:00 AM",
                    arr_min_from_origin_day0=600,
                    dep_min_from_origin_day0=540,
                    arr_day_offset=0,
                    dep_day_offset=0,
                ),
                TimetableStop(
                    stop_seq=2,
                    station_code="BE",
                    station_name="Bareilly",
                    distance_km=100.0,
                    arrival_time="08:00 AM",
                    departure_time="08:05 AM",
                    arr_min_from_origin_day0=480,
                    dep_min_from_origin_day0=485,
                    arr_day_offset=-1,
                    dep_day_offset=0,
                ),
            ),
        )
        seq_report = inspect_train_schedule(bad_seq_sched)
        self.assertFalse(seq_report.safe_for_journey)
        seq_codes = {i.code for i in seq_report.issues}
        self.assertIn("DEPARTURE_BEFORE_ARRIVAL", seq_codes)
        self.assertIn("NON_MONOTONIC_STOP_TIME", seq_codes)
        self.assertIn("INVALID_DAY_OFFSET", seq_codes)

    def test_validation_blocks_broken_timetable_and_same_times_as_groups(self) -> None:
        rows = [
            # Broken train 99100 (invalid format at origin)
            {
                "stnSerialNumber": "1",
                "trainNumber": "99100",
                "trainName": "Corrupt Express",
                "station_code": "HWH",
                "station_name": "Howrah",
                "distance": "0",
                "arrivalTime": "99:99 PM",
                "departureTime": "99:99 PM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "99100",
                "trainName": "Corrupt Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "500",
                "arrivalTime": "10:00 PM",
                "departureTime": "10:00 PM",
            },
            # Clean Train A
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
            # Clean Train B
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
            # Two recovery trains sharing exact departure + arrival times (same_times_as)
            {
                "stnSerialNumber": "1",
                "trainNumber": "19408",
                "trainName": "Bsb Sbib Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "01:15 AM",
                "departureTime": "01:15 AM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "19408",
                "trainName": "Bsb Sbib Express",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "244",
                "arrivalTime": "06:05 AM",
                "departureTime": "06:05 AM",
            },
            {
                "stnSerialNumber": "1",
                "trainNumber": "20940",
                "trainName": "Sln Sbib Sf Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "01:15 AM",
                "departureTime": "01:15 AM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "20940",
                "trainName": "Sln Sbib Sf Express",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "244",
                "arrivalTime": "06:05 AM",
                "departureTime": "06:05 AM",
            },
            # Third recovery train at distinct later time
            {
                "stnSerialNumber": "1",
                "trainNumber": "14207",
                "trainName": "Padmavat Express",
                "station_code": "BE",
                "station_name": "Bareilly",
                "distance": "0",
                "arrivalTime": "01:33 AM",
                "departureTime": "01:33 AM",
            },
            {
                "stnSerialNumber": "2",
                "trainNumber": "14207",
                "trainName": "Padmavat Express",
                "station_code": "DLI",
                "station_name": "Delhi",
                "distance": "244",
                "arrivalTime": "06:30 AM",
                "departureTime": "06:30 AM",
            },
        ]
        tt = TimetableIndex.from_rows(rows)
        si = StationIndex.from_rows(rows)

        summary = inspect_timetable_index(tt)
        self.assertEqual(summary.broken_trains, 1)
        self.assertTrue(summary.sample_warnings)

        with self.assertRaises(JourneyValidationError) as ctx:
            validate_two_leg_journey(
                tt,
                si,
                train_a="99100",
                origin_station="HWH",
                transfer_station="BE",
                train_b="14205",
                destination_station="DLI",
                travel_date="2026-12-18",
            )
        self.assertEqual(ctx.exception.code, "BROKEN_TIMETABLE_RECORD")

        rec = find_next_services(
            tt,
            transfer_station="BE",
            destination_station="DLI",
            expected_arrival="2026-12-19T22:18:00+05:30",
            min_buffer_min=15,
            exclude_trains={"13009", "14205"},
            lookahead_hours=12,
            limit=2,
        )
        self.assertEqual([s.train_number for s in rec.next_services], ["19408", "14207"])
        self.assertEqual(rec.next_services[0].same_times_as, ("20940",))
        contract = rec.next_services[0].to_alert_contract_dict()
        self.assertEqual(
            contract,
            {
                "train_number": "19408",
                "train_name": "Bsb Sbib Express",
                "departure": "2026-12-20T01:15:00+05:30",
                "arrival": "2026-12-20T06:05:00+05:30",
                "same_times_as": ["20940"],
            },
        )

    def test_real_dataset_three_corridors_if_present(self) -> None:
        if not DEFAULT_TIMETABLE_CSV.exists():
            self.skipTest("Raw dataset not present locally")
        tt = get_timetable_index()
        si = get_station_index()

        # 1. 13009 -> 14205 at Bareilly (BE)
        c1 = validate_two_leg_journey(
            tt,
            si,
            train_a="13009",
            origin_station="HWH",
            transfer_station="BE",
            train_b="14205",
            destination_station="DLI",
            travel_date="2026-12-18",
        )
        self.assertEqual(c1.transfer.transfer_duration_min, 78)
        self.assertEqual(c1.leg_a.scheduled_arrival, "2026-12-19T22:18:00+05:30")
        self.assertEqual(c1.leg_b.scheduled_departure, "2026-12-19T23:36:00+05:30")

        # 2. 13152 -> 20402 at Lucknow (LKO)
        c2 = validate_two_leg_journey(
            tt,
            si,
            train_a="13152",
            origin_station="JAT",
            transfer_station="LKO",
            train_b="20402",
            destination_station="BSB",
            travel_date="2026-12-18",
        )
        self.assertEqual(c2.transfer.transfer_duration_min, 60)
        self.assertEqual(c2.leg_a.scheduled_arrival, "2026-12-19T17:00:00+05:30")
        self.assertEqual(c2.leg_b.scheduled_departure, "2026-12-19T18:00:00+05:30")

        # 3. 14521 -> 12561 at Ghaziabad (GZB)
        c3 = validate_two_leg_journey(
            tt,
            si,
            train_a="14521",
            origin_station="DLI",
            transfer_station="GZB",
            train_b="12561",
            destination_station="NDLS",
            travel_date="2026-12-18",
        )
        self.assertEqual(c3.transfer.transfer_duration_min, 55)
        self.assertEqual(c3.leg_a.scheduled_arrival, "2026-12-18T13:55:00+05:30")
        self.assertEqual(c3.leg_b.scheduled_departure, "2026-12-18T14:50:00+05:30")
        self.assertEqual(c3.leg_b.origin_travel_date, "2026-12-17")


if __name__ == "__main__":
    unittest.main()
