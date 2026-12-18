"""Unit tests for the Mode B RAPTOR journey planner (Person 2)."""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.journey.planner import plan_journeys_raptor
from raahi.journey.station_index import DEFAULT_TIMETABLE_CSV, StationIndex, get_station_index
from raahi.journey.timetable_index import TimetableIndex, get_timetable_index
from raahi.journey.validation import JourneyValidationError, validate_two_leg_journey


def _row(
    train_no: str,
    name: str,
    seq: int,
    code: str,
    station_name: str,
    dist: int,
    arr: str,
    dep: str,
) -> dict[str, str]:
    return {
        "stnSerialNumber": str(seq),
        "trainNumber": train_no,
        "trainName": name,
        "station_code": code,
        "station_name": station_name,
        "distance": str(dist),
        "arrivalTime": arr,
        "departureTime": dep,
    }


class PlannerRaptorTests(unittest.TestCase):
    def setUp(self) -> None:
        # Synthetic corridor network covering 0, 1, and 2 transfers + overnight + broken/placeholder:
        #   - Direct (0-transfer): 12301 Slow Direct (HWH 06:00 -> DLI 23:30)
        #   - 1-transfer reliable: 13009 (HWH 08:00 -> BE 12:00) + 14205 (BE 12:40 -> DLI 16:00)
        #   - 1-transfer tight:    13009 (HWH 08:00 -> BE 12:00) + 14207 (BE 12:10 -> DLI 15:10) [10m gap]
        #   - 1-transfer overnight: 15001 (HWH 19:00 -> LKO 23:45) + 15002 (LKO 00:15 -> DLI 05:00)
        #   - 2-transfer (3-leg):  16001 (HWH 07:00 -> PNBE 10:00) + 16002 (PNBE 10:30 -> CNB 13:00)
        #                          + 16003 (CNB 13:30 -> MTC 17:00) -> only path to MTC!
        #   - Broken & placeholder trains (must be ignored by planner)
        self.rows = [
            _row("12301", "Direct Slow", 1, "HWH", "Howrah", 0, "06:00 AM", "06:00 AM"),
            _row("12301", "Direct Slow", 2, "DLI", "Delhi", 1450, "11:30 PM", "11:30 PM"),
            _row("13009", "Doon Express", 1, "HWH", "Howrah", 0, "08:00 AM", "08:00 AM"),
            _row("13009", "Doon Express", 2, "BE", "Bareilly", 1200, "12:00 PM", "12:05 PM"),
            _row("13009", "Doon Express", 3, "DDN", "Dehradun", 1500, "06:00 PM", "06:00 PM"),
            _row("14205", "Ayodhya Express", 1, "BE", "Bareilly", 0, "12:40 PM", "12:40 PM"),
            _row("14205", "Ayodhya Express", 2, "DLI", "Delhi", 250, "04:00 PM", "04:00 PM"),
            _row("14207", "Tight Express", 1, "BE", "Bareilly", 0, "12:10 PM", "12:10 PM"),
            _row("14207", "Tight Express", 2, "DLI", "Delhi", 250, "03:10 PM", "03:10 PM"),
            _row("15001", "Evening Mail", 1, "HWH", "Howrah", 0, "07:00 PM", "07:00 PM"),
            _row("15001", "Evening Mail", 2, "LKO", "Lucknow", 980, "11:45 PM", "11:50 PM"),
            _row("15002", "Midnight Express", 1, "LKO", "Lucknow", 0, "12:15 AM", "12:15 AM"),
            _row("15002", "Midnight Express", 2, "DLI", "Delhi", 480, "05:00 AM", "05:00 AM"),
            _row("16001", "Leg One", 1, "HWH", "Howrah", 0, "07:00 AM", "07:00 AM"),
            _row("16001", "Leg One", 2, "PNBE", "Patna", 530, "10:00 AM", "10:05 AM"),
            _row("16002", "Leg Two", 1, "PNBE", "Patna", 0, "10:30 AM", "10:30 AM"),
            _row("16002", "Leg Two", 2, "CNB", "Kanpur", 450, "01:00 PM", "01:05 PM"),
            _row("16003", "Leg Three", 1, "CNB", "Kanpur", 0, "01:30 PM", "01:30 PM"),
            _row("16003", "Leg Three", 2, "MTC", "Meerut", 420, "05:00 PM", "05:00 PM"),
            # Placeholder train with constant 00:00:00 times
            _row("99901", "Placeholder", 1, "HWH", "Howrah", 0, "00:00:00", "00:00:00"),
            _row("99901", "Placeholder", 2, "DLI", "Delhi", 1000, "00:00:00", "00:00:00"),
            _row("99901", "Placeholder", 3, "MTC", "Meerut", 1200, "00:00:00", "00:00:00"),
            # Broken train missing arrival time at DLI
            _row("99902", "Broken Train", 1, "HWH", "Howrah", 0, "07:30 AM", "07:30 AM"),
            _row("99902", "Broken Train", 2, "DLI", "Delhi", 1450, "--", "--"),
        ]
        self.timetable = TimetableIndex.from_rows(self.rows)
        self.stations = StationIndex.from_rows(self.rows)

    def test_finds_0_1_and_2_transfer_journeys_and_excludes_invalid_trains(self) -> None:
        res_dli = plan_journeys_raptor(
            self.timetable,
            self.stations,
            origin_station="HWH",
            destination_station="DLI",
            travel_date="2026-12-18",
            transfer_type="different_platform",  # min 15 min -> excludes 14207 (10 min gap)
            max_transfers=2,
        )
        chains = [tuple(leg.train_number for leg in c.legs) for c in res_dli.candidates]
        self.assertIn(("12301",), chains)  # 0-transfer direct
        self.assertIn(("13009", "14205"), chains)  # 1-transfer daytime
        self.assertIn(("15001", "15002"), chains)  # 1-transfer cross-midnight
        # Tight 10-min connection excluded when min buffer is 15 min
        self.assertNotIn(("13009", "14207"), chains)
        # Placeholder & broken trains excluded
        for chain in chains:
            self.assertNotIn("99901", chain)
            self.assertNotIn("99902", chain)

        # Two-transfer journey to MTC is discovered in round 3
        res_mtc = plan_journeys_raptor(
            self.timetable,
            self.stations,
            origin_station="HWH",
            destination_station="MTC",
            travel_date="2026-12-18",
            max_transfers=2,
        )
        self.assertEqual(len(res_mtc.candidates), 1)
        three_leg = res_mtc.candidates[0]
        self.assertEqual(three_leg.transfer_count, 2)
        self.assertEqual([leg.train_number for leg in three_leg.legs], ["16001", "16002", "16003"])
        self.assertFalse(three_leg.monitoring_eligible)
        self.assertIsNone(three_leg.handoff_payload)

    def test_minimum_buffer_controls_tight_transfer_and_handoff_validates_against_mode_a(self) -> None:
        # With same_platform (min 8 min), 10-minute connection 13009 -> 14207 becomes feasible
        res = plan_journeys_raptor(
            self.timetable,
            self.stations,
            origin_station="HWH",
            destination_station="DLI",
            travel_date="2026-12-18",
            transfer_type="same_platform",
            max_transfers=1,
        )
        two_leg = [c for c in res.candidates if c.transfer_count == 1]
        self.assertTrue(two_leg)
        for cand in two_leg:
            self.assertTrue(cand.monitoring_eligible)
            self.assertIsNotNone(cand.handoff_payload)
            assert cand.handoff_payload is not None
            validated = validate_two_leg_journey(
                self.timetable,
                self.stations,
                train_a=cand.handoff_payload["train_a"],
                origin_station=cand.handoff_payload["origin_station"],
                transfer_station=cand.handoff_payload["transfer_station"],
                train_b=cand.handoff_payload["train_b"],
                destination_station=cand.handoff_payload["destination_station"],
                travel_date=cand.handoff_payload["travel_date"],
                transfer_type=cand.handoff_payload["transfer_type"],
                allow_next_day_transfer=cand.handoff_payload["allow_next_day_transfer"],
                b_departure_date=cand.handoff_payload["b_departure_date"],
            )
            self.assertEqual(validated.leg_a.train_number, cand.legs[0].train_number)
            self.assertEqual(validated.leg_b.train_number, cand.legs[1].train_number)

        direct = [c for c in res.candidates if c.transfer_count == 0]
        self.assertTrue(direct)
        self.assertFalse(direct[0].monitoring_eligible)
        self.assertIsNone(direct[0].handoff_payload)

    def test_deterministic_ranking_prefers_earlier_arrival_fewer_transfers_and_safer_buffer(self) -> None:
        # Dedicated tie/trade-off fixtures verifying strict priority order:
        #   1) Earliest arrival (even with 1 transfer) beats slower direct
        #   2) Same arrival -> fewer transfers beats more transfers
        #   3) Same arrival & transfers -> better buffer reliability beats tight buffer
        rows = [
            # Option A: 1 transfer, arrives 03:00 PM (earliest arrival)
            _row("20001", "Early A1", 1, "ORG", "Origin", 0, "08:00 AM", "08:00 AM"),
            _row("20001", "Early A1", 2, "HUB", "Hub", 200, "10:00 AM", "10:05 AM"),
            _row("20002", "Early A2", 1, "HUB", "Hub", 0, "10:40 AM", "10:40 AM"),
            _row("20002", "Early A2", 2, "DST", "Dest", 300, "03:00 PM", "03:00 PM"),
            # Option B: 0 transfers (direct), arrives 04:00 PM
            _row("20003", "Direct Mid", 1, "ORG", "Origin", 0, "09:00 AM", "09:00 AM"),
            _row("20003", "Direct Mid", 2, "DST", "Dest", 500, "04:00 PM", "04:00 PM"),
            # Option C: 1 transfer comfortable (40m wait), arrives 04:00 PM
            _row("20004", "Tie Comfort 1", 1, "ORG", "Origin", 0, "09:00 AM", "09:00 AM"),
            _row("20004", "Tie Comfort 1", 2, "HUB3", "Hub Three", 200, "11:00 AM", "11:05 AM"),
            _row("20005", "Tie Comfort 2", 1, "HUB3", "Hub Three", 0, "11:40 AM", "11:40 AM"),
            _row("20005", "Tie Comfort 2", 2, "DST", "Dest", 300, "04:00 PM", "04:00 PM"),
            # Option D: 1 transfer tight (20m wait), arrives 04:00 PM
            _row("20006", "Tie Tight 1", 1, "ORG", "Origin", 0, "09:15 AM", "09:15 AM"),
            _row("20006", "Tie Tight 1", 2, "HUB2", "Hub Two", 200, "11:40 AM", "11:45 AM"),
            _row("20007", "Tie Tight 2", 1, "HUB2", "Hub Two", 0, "12:00 PM", "12:00 PM"),
            _row("20007", "Tie Tight 2", 2, "DST", "Dest", 300, "04:00 PM", "04:00 PM"),
            # Option E: 2 transfers, arrives 04:00 PM (loses to 0- & 1-transfer at 04:00 PM)
            _row("20008", "ThreeLeg 1", 1, "ORG", "Origin", 0, "07:00 AM", "07:00 AM"),
            _row("20008", "ThreeLeg 1", 2, "H1", "Stop 1", 150, "09:00 AM", "09:05 AM"),
            _row("20009", "ThreeLeg 2", 1, "H1", "Stop 1", 0, "09:40 AM", "09:40 AM"),
            _row("20009", "ThreeLeg 2", 2, "H2", "Stop 2", 150, "12:00 PM", "12:05 PM"),
            _row("20010", "ThreeLeg 3", 1, "H2", "Stop 2", 0, "12:40 PM", "12:40 PM"),
            _row("20010", "ThreeLeg 3", 2, "DST", "Dest", 200, "04:00 PM", "04:00 PM"),
        ]
        tt = TimetableIndex.from_rows(rows)
        si = StationIndex.from_rows(rows)
        r1 = plan_journeys_raptor(
            tt,
            si,
            origin_station="ORG",
            destination_station="DST",
            travel_date="2026-12-18",
            transfer_type="different_platform",  # min 15, typ 25, max 35
            max_transfers=2,
        )
        r2 = plan_journeys_raptor(
            tt,
            si,
            origin_station="ORG",
            destination_station="DST",
            travel_date="2026-12-18",
            transfer_type="different_platform",
            max_transfers=2,
        )
        self.assertEqual(
            [c.candidate_id for c in r1.candidates],
            [c.candidate_id for c in r2.candidates],
        )
        ordered_chains = [tuple(leg.train_number for leg in c.legs) for c in r1.candidates]
        self.assertEqual(
            ordered_chains[:5],
            [
                ("20001", "20002"),  # 15:00 earliest arrival beats direct 16:00
                ("20003",),          # 16:00, 0 transfers
                ("20004", "20005"),  # 16:00, 1 transfer, comfortable (40m)
                ("20006", "20007"),  # 16:00, 1 transfer, tight (20m)
                ("20008", "20009", "20010"),  # 16:00, 2 transfers
            ],
        )
        self.assertEqual([c.rank for c in r1.candidates[:5]], [1, 2, 3, 4, 5])

    def test_multiday_first_leg_preserves_origin_travel_date_series_key(self) -> None:
        # 17010 starts day 0 at S1 (10:00 PM), stops at HWH on day+1 at 06:00 AM -> BE day+1 08:00 PM
        rows = [
            *self.rows,
            _row("17010", "Origin Shift Exp", 1, "S1", "Start", 0, "10:00 PM", "10:00 PM"),
            _row("17010", "Origin Shift Exp", 2, "HWH", "Howrah", 400, "05:55 AM", "06:00 AM"),
            _row("17010", "Origin Shift Exp", 3, "BE", "Bareilly", 1600, "08:00 PM", "08:05 PM"),
        ]
        tt = TimetableIndex.from_rows(rows)
        si = StationIndex.from_rows(rows)
        res = plan_journeys_raptor(
            tt,
            si,
            origin_station="HWH",
            destination_station="BE",
            travel_date="2026-12-18",
            max_transfers=0,
        )
        exp = [c for c in res.candidates if c.legs[0].train_number == "17010"]
        self.assertEqual(len(exp), 1)
        self.assertEqual(exp[0].legs[0].origin_travel_date, "2026-12-17")
        self.assertEqual(exp[0].legs[0].series_key, "17010#2026-12-17")
        self.assertEqual(exp[0].legs[0].scheduled_departure, "2026-12-18T06:00:00+05:30")

    def test_input_validation_errors(self) -> None:
        with self.assertRaises(JourneyValidationError) as ctx_same:
            plan_journeys_raptor(
                self.timetable,
                self.stations,
                origin_station="HWH",
                destination_station="HWH",
                travel_date="2026-12-18",
            )
        self.assertEqual(ctx_same.exception.code, "INVALID_STATIONS")

        with self.assertRaises(JourneyValidationError) as ctx_max:
            plan_journeys_raptor(
                self.timetable,
                self.stations,
                origin_station="HWH",
                destination_station="DLI",
                travel_date="2026-12-18",
                max_transfers=3,
            )
        self.assertEqual(ctx_max.exception.code, "INVALID_MAX_TRANSFERS")

        with self.assertRaises(JourneyValidationError) as ctx_time:
            plan_journeys_raptor(
                self.timetable,
                self.stations,
                origin_station="HWH",
                destination_station="DLI",
                travel_date="2026-12-18",
                departure_after="25:99",
            )
        self.assertEqual(ctx_time.exception.code, "INVALID_DEPARTURE_TIME")

    def test_real_dataset_corridor_and_performance_if_present(self) -> None:
        if not DEFAULT_TIMETABLE_CSV.exists():
            self.skipTest("Raw dataset not present locally")
        tt = get_timetable_index()
        si = get_station_index()
        t0 = time.perf_counter()
        res = plan_journeys_raptor(
            tt,
            si,
            origin_station="HWH",
            destination_station="DLI",
            travel_date="2026-12-18",
            max_transfers=2,
            max_results=8,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000
        self.assertGreater(len(res.candidates), 0)
        self.assertLess(elapsed_ms, 5000.0)

    def test_deduplicates_redundant_transfer_stops_between_same_trains(self) -> None:
        rows = [
            _row("18001", "Corridor A", 1, "ORG", "Origin", 0, "08:00 AM", "08:00 AM"),
            _row("18001", "Corridor A", 2, "H1", "Hub One", 200, "10:00 AM", "10:05 AM"),
            _row("18001", "Corridor A", 3, "H2", "Hub Two", 300, "11:00 AM", "11:05 AM"),
            _row("18002", "Corridor B", 1, "H1", "Hub One", 0, "10:25 AM", "10:25 AM"),
            _row("18002", "Corridor B", 2, "H2", "Hub Two", 100, "11:45 AM", "11:45 AM"),
            _row("18002", "Corridor B", 3, "DST", "Dest", 400, "03:00 PM", "03:00 PM"),
        ]
        tt = TimetableIndex.from_rows(rows)
        si = StationIndex.from_rows(rows)
        res = plan_journeys_raptor(
            tt,
            si,
            origin_station="ORG",
            destination_station="DST",
            travel_date="2026-12-18",
            max_transfers=1,
        )
        self.assertEqual(len(res.candidates), 1)
        # Prefers H2 (40 min wait) over H1 (20 min wait) for the same train pair
        self.assertEqual(res.candidates[0].transfers[0].station_code, "H2")
        self.assertIn("-H2-", res.candidates[0].transfers[0].transfer_id)

    def test_no_route_returns_empty_candidates_and_honest_message(self) -> None:
        # Reverse direction MTC -> HWH has no scheduled path in the synthetic network
        res = plan_journeys_raptor(
            self.timetable,
            self.stations,
            origin_station="MTC",
            destination_station="HWH",
            travel_date="2026-12-18",
            max_transfers=2,
        )
        self.assertEqual(res.candidates, ())
        self.assertIn("No feasible journeys found", res.message)


if __name__ == "__main__":
    unittest.main()
