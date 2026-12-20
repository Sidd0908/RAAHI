"""Unit and integration tests for Person 2 API endpoints and Lambda handler."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.api.lambda_handler import handler as lambda_handler  # noqa: E402
from raahi.api.router import dispatch_request  # noqa: E402
from raahi.api.service import RaahiApiService  # noqa: E402
from raahi.api.storage import InMemoryTripRepository  # noqa: E402
from raahi.intelligence.distributions import DelayDistributions  # noqa: E402
from raahi.journey.simulator import SimulatedStatusRecord  # noqa: E402
from raahi.journey.station_index import StationIndex  # noqa: E402
from raahi.journey.timetable_index import TimetableIndex  # noqa: E402


def _make_sample_service(
    *, with_distributions: bool = False
) -> RaahiApiService:
    rows = [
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
            "station_code": "LKO",
            "station_name": "Lucknow",
            "distance": "980",
            "arrivalTime": "05:45 PM",
            "departureTime": "05:55 PM",
        },
        {
            "stnSerialNumber": "3",
            "trainNumber": "13009",
            "trainName": "Doon Express",
            "station_code": "BE",
            "station_name": "Bareilly",
            "distance": "1215",
            "arrivalTime": "10:18 PM",
            "departureTime": "10:20 PM",
        },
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
        {
            "stnSerialNumber": "1",
            "trainNumber": "14315",
            "trainName": "Intercity Express",
            "station_code": "BE",
            "station_name": "Bareilly",
            "distance": "0",
            "arrivalTime": "04:55 AM",
            "departureTime": "04:55 AM",
        },
        {
            "stnSerialNumber": "2",
            "trainNumber": "14315",
            "trainName": "Intercity Express",
            "station_code": "DLI",
            "station_name": "Delhi",
            "distance": "244",
            "arrivalTime": "10:15 AM",
            "departureTime": "10:15 AM",
        },
        {
            "stnSerialNumber": "1",
            "trainNumber": "12533",
            "trainName": "Pushpak Express",
            "station_code": "LJN",
            "station_name": "Lucknow",
            "distance": "0",
            "arrivalTime": "09:25 PM",
            "departureTime": "09:25 PM",
        },
        {
            "stnSerialNumber": "2",
            "trainNumber": "12533",
            "trainName": "Pushpak Express",
            "station_code": "DLI",
            "station_name": "Delhi",
            "distance": "500",
            "arrivalTime": "06:00 AM",
            "departureTime": "06:00 AM",
        },
    ]
    zones = {"HWH": "ER", "LKO": "NR", "LJN": "NER", "BE": "NR", "AYC": "NR", "DLI": "NR"}
    tt = TimetableIndex.from_rows(rows)
    si = StationIndex.from_rows(rows, zones_mapping=zones)
    dist = None
    if with_distributions:
        meta = {"min_n": 1}
        quantiles = {
            "meta": meta,
            "train_station": {},
            "station": {},
            "zone": {},
            "all": {"n": 1, "p50": 0, "p80": 0, "p90": 0, "p95": 0},
            "station_zone": zones,
        }
        increments = {
            "station_horizon": {},
            "station": {},
            "zone_horizon": {},
            "all_horizon": {},
            "station_horizon_delay": {},
            "station_delay": {},
            "zone_horizon_delay": {},
            "all_horizon_delay": {},
        }
        trains = {
            "trains": {
                "13009": {
                    "stations": ["HWH", "LKO", "BE"],
                    "sch_arr_min": [1225, 2505, 2778],
                    "sch_dep_min": [1225, 2515, 2780],
                    "runs": {
                        "2024-09-01": [0, 10, 20],
                        "2024-09-02": [5, 15, 35],
                    },
                }
            }
        }
        dist = DelayDistributions(quantiles, increments, trains, min_n=1)
    return RaahiApiService(
        timetable=tt,
        station_index=si,
        distributions=dist,
        compiled_dir=None,
    )


class ApiTests(unittest.TestCase):
    def test_health_endpoint(self) -> None:
        svc = _make_sample_service()
        resp = dispatch_request("GET", "/api/health", service=svc)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.body["status"], "ok")
        self.assertTrue(resp.body["timetable"]["available"])
        self.assertEqual(resp.body["timetable"]["train_count"], 4)
        self.assertFalse(resp.body["intelligence"]["compiled_distributions_available"])

    def test_station_lookup_including_ambiguous_name(self) -> None:
        svc = _make_sample_service()
        resp = dispatch_request(
            "GET", "/api/stations", query_params={"q": "Lucknow"}, service=svc
        )
        self.assertEqual(resp.status_code, 200)
        codes = {s["station_code"] for s in resp.body["stations"]}
        self.assertEqual(codes, {"LKO", "LJN"})
        self.assertTrue(all(s["ambiguous_name"] for s in resp.body["stations"]))

    def test_create_trip_valid_and_invalid(self) -> None:
        svc = _make_sample_service()
        bad = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps({"train_a": "13009"}),
            service=svc,
        )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.body["error"], "MISSING_FIELDS")

        bad_train = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "99999",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                }
            ),
            service=svc,
        )
        self.assertEqual(bad_train.status_code, 422)
        self.assertEqual(bad_train.body["error"], "TRAIN_NOT_FOUND")

        created = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                    "transfer_type": "different_platform",
                }
            ),
            service=svc,
        )
        self.assertEqual(created.status_code, 201)
        trip_id = created.body["trip_id"]
        self.assertEqual(created.body["risk_status"], "unavailable")
        self.assertIsNone(created.body["risk_assessment"])
        self.assertEqual(
            [s["train_number"] for s in created.body["next_services"]],
            ["14315"],
        )
        self.assertNotIn(
            "14205", [s["train_number"] for s in created.body["next_services"]]
        )
        self.assertIsNotNone(created.body["decision_deadline"])

        fetched = dispatch_request("GET", f"/api/trips/{trip_id}", service=svc)
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.body["itinerary"]["transfer"]["transfer_duration_min"], 78)

    def test_simulator_and_intelligence_integration(self) -> None:
        svc = _make_sample_service(with_distributions=True)
        created = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                }
            ),
            service=svc,
        )
        trip_id = created.body["trip_id"]

        # Normal update at LKO
        sim1 = dispatch_request(
            "POST",
            f"/api/trips/{trip_id}/simulate",
            body=json.dumps(
                {
                    "mode": "normal",
                    "last_station": "LKO",
                    "drift_min": 10,
                    "now": "2026-12-19T18:00:00+05:30",
                }
            ),
            service=svc,
        )
        self.assertEqual(sim1.status_code, 200)
        self.assertEqual(sim1.body["simulation"]["status_event"]["delay_min"], 10)
        self.assertEqual(sim1.body["trip"]["risk_status"], "available")
        self.assertEqual(sim1.body["trip"]["risk_assessment"]["is_simulated"], True)

        # Jump adds injected delay onto existing 10 min delay (10 + 70 = 80 min)
        # Arrival becomes 22:18 + 80 = 23:38, missing 14205 (23:36)! Only 14315 remains.
        sim2 = dispatch_request(
            "POST",
            f"/api/trips/{trip_id}/simulate",
            body=json.dumps(
                {
                    "mode": "jump",
                    "injected_delay_min": 70,
                    "now": "2026-12-19T19:00:00+05:30",
                }
            ),
            service=svc,
        )
        self.assertEqual(sim2.status_code, 200)
        self.assertEqual(sim2.body["simulation"]["status_event"]["delay_min"], 80)
        self.assertEqual(
            sim2.body["simulation"]["disruption_event"]["detail_type"],
            "DisruptionInjected",
        )
        self.assertEqual(
            [s["train_number"] for s in sim2.body["trip"]["next_services"]],
            ["14315"],
        )
        self.assertEqual(
            sim2.body["trip"]["evaluation_meta"]["evaluation_count"], 1
        )

        # Blackout 35 min later increases data_age_min to 35.0
        sim3 = dispatch_request(
            "POST",
            f"/api/trips/{trip_id}/simulate",
            body=json.dumps(
                {
                    "mode": "blackout",
                    "now": "2026-12-19T19:35:00+05:30",
                }
            ),
            service=svc,
        )
        self.assertEqual(sim3.status_code, 200)
        self.assertFalse(sim3.body["simulation"]["emitted"])
        self.assertEqual(sim3.body["trip"]["data_age_min"], 35.0)
        self.assertEqual(sim3.body["trip"]["risk_assessment"]["staleness_state"], "stale")

    def test_lambda_handler_apigw_v2(self) -> None:
        svc = _make_sample_service()
        res = lambda_handler(
            {
                "rawPath": "/api/health",
                "requestContext": {"http": {"method": "GET", "path": "/api/health"}},
            },
            service=svc,
        )
        self.assertEqual(res["statusCode"], 200)
        parsed = json.loads(res["body"])
        self.assertEqual(parsed["status"], "ok")

    def test_invalid_drift_min_returns_400_and_missing_custom_buffer_422(self) -> None:
        svc = _make_sample_service()
        missing_buf = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                    "transfer_type": "custom",
                }
            ),
            service=svc,
        )
        self.assertEqual(missing_buf.status_code, 422)
        self.assertEqual(missing_buf.body["error"], "MISSING_CUSTOM_BUFFER")

        created = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                }
            ),
            service=svc,
        )
        trip_id = created.body["trip_id"]
        for bad_drift in ("abc", None, True):
            resp = dispatch_request(
                "POST",
                f"/api/trips/{trip_id}/simulate",
                body=json.dumps({"mode": "normal", "drift_min": bad_drift}),
                service=svc,
            )
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(resp.body["error"], "INVALID_DRIFT")

    def test_get_trip_preserves_synthetic_clock_after_simulation(self) -> None:
        svc = _make_sample_service()
        created = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                }
            ),
            service=svc,
        )
        trip_id = created.body["trip_id"]
        dispatch_request(
            "POST",
            f"/api/trips/{trip_id}/simulate",
            body=json.dumps(
                {
                    "mode": "normal",
                    "drift_min": 5,
                    "now": "2026-12-19T18:00:00+05:30",
                }
            ),
            service=svc,
        )
        sim_blackout = dispatch_request(
            "POST",
            f"/api/trips/{trip_id}/simulate",
            body=json.dumps(
                {
                    "mode": "blackout",
                    "now": "2026-12-19T18:45:00+05:30",
                }
            ),
            service=svc,
        )
        fetched = dispatch_request("GET", f"/api/trips/{trip_id}", service=svc)
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(
            fetched.body["evaluated_at"], sim_blackout.body["trip"]["evaluated_at"]
        )
        self.assertEqual(fetched.body["data_age_min"], 45.0)
        self.assertEqual(
            fetched.body["next_services"], sim_blackout.body["trip"]["next_services"]
        )
        self.assertEqual(
            fetched.body["decision_deadline"],
            sim_blackout.body["trip"]["decision_deadline"],
        )

    def test_trip_creation_validation_matrix_and_local_event_store(self) -> None:
        svc = _make_sample_service()

        # Invalid station
        bad_station = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "ZZZZ",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                }
            ),
            service=svc,
        )
        self.assertEqual(bad_station.status_code, 422)
        self.assertEqual(bad_station.body["error"], "STATION_NOT_FOUND")

        # Invalid buffer profile (min > typical)
        bad_buf = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                    "transfer_type": "custom",
                    "custom_buffer": {"min": 40, "typical": 20, "max": 50},
                }
            ),
            service=svc,
        )
        self.assertEqual(bad_buf.status_code, 422)
        self.assertEqual(bad_buf.body["error"], "INVALID_BUFFER_PROFILE")

        # Invalid chronology (13009 arrives BE 22:18 vs 14315 departs BE 04:55 same day)
        bad_chrono = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14315",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                }
            ),
            service=svc,
        )
        self.assertEqual(bad_chrono.status_code, 422)
        self.assertEqual(bad_chrono.body["error"], "INVALID_CHRONOLOGY")

        # Valid creation + simulator events recorded in local repository + /events endpoint
        created = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                }
            ),
            service=svc,
        )
        self.assertEqual(created.status_code, 201)
        trip_id = created.body["trip_id"]
        self.assertEqual(created.body["simulator"]["storage_mode"], "in_memory")

        dispatch_request(
            "POST",
            f"/api/trips/{trip_id}/simulate",
            body=json.dumps(
                {"mode": "normal", "drift_min": 5, "now": "2026-12-19T18:00:00+05:30"}
            ),
            service=svc,
        )
        dispatch_request(
            "POST",
            f"/api/trips/{trip_id}/simulate",
            body=json.dumps({"mode": "blackout", "now": "2026-12-19T18:20:00+05:30"}),
            service=svc,
        )

        events_resp = dispatch_request("GET", f"/api/trips/{trip_id}/events", service=svc)
        self.assertEqual(events_resp.status_code, 200)
        self.assertEqual(events_resp.body["storage_mode"], "in_memory")
        self.assertEqual(events_resp.body["series_key"], "13009#2026-12-18")
        self.assertEqual(events_resp.body["count"], 1)
        self.assertEqual(events_resp.body["status_events"][0]["source"], "simulated")

    def test_trip_repository_isolates_events_between_trips_sharing_series_key(self) -> None:
        svc1 = _make_sample_service()
        svc2 = _make_sample_service()
        payload = json.dumps(
            {
                "train_a": "13009",
                "origin_station": "HWH",
                "transfer_station": "BE",
                "train_b": "14205",
                "destination_station": "DLI",
                "travel_date": "2026-12-18",
            }
        )
        t1 = dispatch_request("POST", "/api/trips", body=payload, service=svc1).body["trip_id"]
        dispatch_request(
            "POST",
            f"/api/trips/{t1}/simulate",
            body=json.dumps(
                {"mode": "jump", "injected_delay_min": 35, "now": "2026-12-19T18:00:00+05:30"}
            ),
            service=svc1,
        )

        # Second trip on the exact same train & date inside the same service must NOT see t1 events.
        t2_resp = dispatch_request("POST", "/api/trips", body=payload, service=svc1)
        t2 = t2_resp.body["trip_id"]
        self.assertEqual(t2_resp.body["simulator"]["status_events"], [])
        t2_events = dispatch_request("GET", f"/api/trips/{t2}/events", service=svc1)
        self.assertEqual(t2_events.body["count"], 0)
        self.assertEqual(t2_events.body["status_events"], [])

        # Separate service instances do not share trips or events.
        self.assertEqual(dispatch_request("GET", f"/api/trips/{t1}", service=svc2).status_code, 404)

        # Direct repository validation prevents unknown trip or mismatched series_key writes.
        repo = InMemoryTripRepository()
        bad_evt = SimulatedStatusRecord(
            series_key="99999#2026-12-18",
            delay_min=10,
            last_station="HWH",
            reported_at="2026-12-19T18:00:00+05:30",
            received_at="2026-12-19T18:00:01+05:30",
            source="simulated",
        )
        with self.assertRaises(KeyError):
            repo.append_status_event("missing-trip", bad_evt)
        repo.save_trip(svc1.repository.get_trip(t1))  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            repo.append_status_event(t1, bad_evt)

    def test_malformed_types_and_invalid_timestamps_return_400_not_500(self) -> None:
        svc = _make_sample_service()

        none_field = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": None,
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                }
            ),
            service=svc,
        )
        self.assertEqual(none_field.status_code, 400)
        self.assertEqual(none_field.body["error"], "MISSING_FIELDS")

        list_field = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": ["HWH"],
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                }
            ),
            service=svc,
        )
        self.assertEqual(list_field.status_code, 400)
        self.assertEqual(list_field.body["error"], "INVALID_FIELD_TYPE")

        str_bool = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                    "allow_next_day_transfer": "false",
                }
            ),
            service=svc,
        )
        self.assertEqual(str_bool.status_code, 400)
        self.assertEqual(str_bool.body["error"], "INVALID_FIELD_TYPE")

        bool_buf = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                    "transfer_type": "custom",
                    "custom_buffer": {"min": True, "typical": 20, "max": 30},
                }
            ),
            service=svc,
        )
        self.assertEqual(bool_buf.status_code, 422)
        self.assertEqual(bool_buf.body["error"], "INVALID_BUFFER_PROFILE")

        created = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(
                {
                    "train_a": "13009",
                    "origin_station": "HWH",
                    "transfer_station": "BE",
                    "train_b": "14205",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                }
            ),
            service=svc,
        )
        tid = created.body["trip_id"]

        bad_now_sim = dispatch_request(
            "POST",
            f"/api/trips/{tid}/simulate",
            body=json.dumps({"mode": "normal", "now": 123}),
            service=svc,
        )
        self.assertEqual(bad_now_sim.status_code, 400)
        self.assertEqual(bad_now_sim.body["error"], "INVALID_SIMULATION_REQUEST")

        bad_now_get = dispatch_request(
            "GET", f"/api/trips/{tid}", query_params={"now": "not-a-date"}, service=svc
        )
        self.assertEqual(bad_now_get.status_code, 400)
        self.assertEqual(bad_now_get.body["error"], "INVALID_TIMESTAMP")

    def test_post_journeys_plan_mode_b_and_validation(self) -> None:
        svc = _make_sample_service()

        bad_missing = dispatch_request(
            "POST",
            "/api/journeys/plan",
            body=json.dumps({"origin_station": "HWH"}),
            service=svc,
        )
        self.assertEqual(bad_missing.status_code, 400)
        self.assertEqual(bad_missing.body["error"], "MISSING_FIELDS")

        bad_type = dispatch_request(
            "POST",
            "/api/journeys/plan",
            body=json.dumps(
                {
                    "origin_station": "HWH",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                    "max_transfers": "2",
                }
            ),
            service=svc,
        )
        self.assertEqual(bad_type.status_code, 400)
        self.assertEqual(bad_type.body["error"], "INVALID_FIELD_TYPE")

        bad_transfers = dispatch_request(
            "POST",
            "/api/journeys/plan",
            body=json.dumps(
                {
                    "origin_station": "HWH",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                    "max_transfers": 3,
                }
            ),
            service=svc,
        )
        self.assertEqual(bad_transfers.status_code, 422)
        self.assertEqual(bad_transfers.body["error"], "INVALID_MAX_TRANSFERS")

        planned = dispatch_request(
            "POST",
            "/api/journeys/plan",
            body=json.dumps(
                {
                    "origin_station": "HWH",
                    "destination_station": "DLI",
                    "travel_date": "2026-12-18",
                    "max_transfers": 2,
                    "transfer_type": "different_platform",
                }
            ),
            service=svc,
        )
        self.assertEqual(planned.status_code, 200)
        self.assertGreaterEqual(planned.body["count"], 1)
        cand = planned.body["candidates"][0]
        self.assertTrue(cand["monitoring_eligible"])
        self.assertEqual(cand["transfer_count"], 1)
        self.assertIsNotNone(cand["handoff_payload"])

        # Candidate two-leg handoff creates a valid tracked trip via existing POST /api/trips
        created = dispatch_request(
            "POST",
            "/api/trips",
            body=json.dumps(cand["handoff_payload"]),
            service=svc,
        )
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.body["itinerary"]["leg_a"]["train_number"], "13009")
        self.assertEqual(created.body["itinerary"]["leg_b"]["train_number"], "14205")

        # Planning must remain read-only; no trips created unless explicitly posted to /api/trips
        listed = dispatch_request("GET", "/api/trips", service=svc)
        self.assertEqual(listed.body["count"], 1)


if __name__ == "__main__":
    unittest.main()
