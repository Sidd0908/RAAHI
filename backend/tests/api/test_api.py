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
from raahi.intelligence.distributions import DelayDistributions  # noqa: E402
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


if __name__ == "__main__":
    unittest.main()
