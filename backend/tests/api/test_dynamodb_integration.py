"""Mocked AWS DynamoDB and EventBridge integration tests for Person 2 API.

Uses in-memory fake DynamoDB and EventBridge clients (no real AWS calls, no emails,
no credentials) and verifies exact compatibility with Person 1's codecs and
evaluator loop.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
INTELLIGENCE_TEST_DIR = REPO_ROOT / "backend" / "tests" / "intelligence"
for p in (BACKEND_DIR, INTELLIGENCE_TEST_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from raahi.api.router import dispatch_request  # noqa: E402
from raahi.api.service import RaahiApiService  # noqa: E402
from raahi.api.storage import (  # noqa: E402
    DynamoDBTripRepository,
    InMemoryTripRepository,
    create_trip_repository_from_env,
)
from raahi.intelligence.distributions import DelayDistributions  # noqa: E402
from raahi.intelligence.evaluator import evaluate_trips  # noqa: E402
from raahi.intelligence.risk import StatusEvent  # noqa: E402
from raahi.intelligence.trip_store import (  # noqa: E402
    ACTIVE,
    TripStore,
    sort_key_time,
    status_event_to_item,
    trip_to_item,
)
from raahi.journey.station_index import StationIndex  # noqa: E402
from raahi.journey.timetable_index import TimetableIndex  # noqa: E402
from test_alert_loop import AlertFake, Publisher  # noqa: E402
from test_risk import make_distributions  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))


class FakeEventBridge:
    def __init__(self, *, fail_entry: bool = False, raise_exc: Exception | None = None) -> None:
        self.entries: list[dict[str, str]] = []
        self.fail_entry = fail_entry
        self.raise_exc = raise_exc

    def put_events(self, Entries: list[dict[str, str]]) -> dict:
        if self.raise_exc is not None:
            raise self.raise_exc
        if self.fail_entry:
            return {
                "FailedEntryCount": 1,
                "Entries": [
                    {
                        "ErrorCode": "InternalFailure",
                        "ErrorMessage": "Simulated EventBridge throttling",
                    }
                ],
            }
        self.entries.extend(Entries)
        return {
            "FailedEntryCount": 0,
            "Entries": [{"EventId": f"ev-{len(self.entries)}"} for _ in Entries],
        }


def _make_sample_indices() -> tuple[TimetableIndex, StationIndex]:
    rows = [
        # Train A: 13009 HWH -> BE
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
        # Booked Train B: 14205 BE -> DLI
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
        # Recovery candidate 1 & 2 sharing same time (19408 + 20940 at 01:15)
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
        # Recovery candidate 3: cross-midnight 02:45 -> 07:10
        {
            "stnSerialNumber": "1",
            "trainNumber": "14315",
            "trainName": "Intercity Express",
            "station_code": "BE",
            "station_name": "Bareilly",
            "distance": "0",
            "arrivalTime": "02:45 AM",
            "departureTime": "02:45 AM",
        },
        {
            "stnSerialNumber": "2",
            "trainNumber": "14315",
            "trainName": "Intercity Express",
            "station_code": "DLI",
            "station_name": "Delhi",
            "distance": "244",
            "arrivalTime": "07:10 AM",
            "departureTime": "07:10 AM",
        },
        # Recovery candidate 4: 04:30 -> 09:15
        {
            "stnSerialNumber": "1",
            "trainNumber": "12371",
            "trainName": "Hwh Bkn Sf Express",
            "station_code": "BE",
            "station_name": "Bareilly",
            "distance": "0",
            "arrivalTime": "04:30 AM",
            "departureTime": "04:30 AM",
        },
        {
            "stnSerialNumber": "2",
            "trainNumber": "12371",
            "trainName": "Hwh Bkn Sf Express",
            "station_code": "DLI",
            "station_name": "Delhi",
            "distance": "244",
            "arrivalTime": "09:15 AM",
            "departureTime": "09:15 AM",
        },
    ]
    return TimetableIndex.from_rows(rows), StationIndex.from_rows(rows)


def _alert_fake_with_env_names() -> AlertFake:
    fake = AlertFake()
    fake.KEYS = {
        "raahi-dev-FogTrips": ("trip_id", None),
        "raahi-dev-FogStatusEvents": ("series_key", "reported_at"),
        "raahi-dev-FogAlerts": ("trip_id", "sent_at"),
        "trips": ("trip_id", None),
        "status": ("series_key", "reported_at"),
        "alerts": ("trip_id", "sent_at"),
    }
    fake.tables["raahi-dev-FogTrips"] = {}
    fake.tables["raahi-dev-FogStatusEvents"] = {}
    fake.tables["raahi-dev-FogAlerts"] = {}

    orig_query = fake.query

    def patched_query(
        TableName,
        KeyConditionExpression,
        ExpressionAttributeValues,
        IndexName=None,
        ExpressionAttributeNames=None,
        ScanIndexForward=True,
        Limit=None,
        ExclusiveStartKey=None,
    ):
        if TableName == "raahi-dev-FogAlerts":
            items = [
                i
                for i in fake.tables["raahi-dev-FogAlerts"].values()
                if i["trip_id"]["S"] == ExpressionAttributeValues[":t"]["S"]
            ]
            items.sort(key=lambda i: i["sent_at"]["S"], reverse=not ScanIndexForward)
            return {"Items": items[: Limit or len(items)]}
        return orig_query(
            TableName=TableName,
            KeyConditionExpression=KeyConditionExpression,
            ExpressionAttributeValues=ExpressionAttributeValues,
            IndexName=IndexName,
            ExpressionAttributeNames=ExpressionAttributeNames,
            ScanIndexForward=ScanIndexForward,
            Limit=Limit,
            ExclusiveStartKey=ExclusiveStartKey,
        )

    fake.query = patched_query  # type: ignore[method-assign]
    return fake


class DynamoDBIntegrationTests(unittest.TestCase):
    def test_storage_env_configuration_and_fail_loudly(self) -> None:
        with patch.dict(os.environ, {}, clear=True):
            repo = create_trip_repository_from_env()
            self.assertIsInstance(repo, InMemoryTripRepository)

        with patch.dict(os.environ, {"RAAHI_STORAGE": "bogus"}, clear=True):
            with self.assertRaises(ValueError):
                create_trip_repository_from_env()

        with patch.dict(os.environ, {"RAAHI_STORAGE": "dynamodb"}, clear=True):
            with self.assertRaises(RuntimeError):
                create_trip_repository_from_env(dynamodb_client=_alert_fake_with_env_names())

        with patch.dict(
            os.environ,
            {
                "RAAHI_STORAGE": "dynamodb",
                "TRIPS_TABLE": "raahi-dev-FogTrips",
                "STATUS_TABLE": "raahi-dev-FogStatusEvents",
                "ALERTS_TABLE": "raahi-dev-FogAlerts",
            },
            clear=True,
        ):
            repo = create_trip_repository_from_env(dynamodb_client=_alert_fake_with_env_names())
            self.assertIsInstance(repo, DynamoDBTripRepository)

    def test_dynamodb_trip_creation_codecs_recovery_and_eval_loop(self) -> None:
        fake_db = _alert_fake_with_env_names()
        fake_eb = FakeEventBridge()
        tt, si = _make_sample_indices()
        repo = DynamoDBTripRepository(
            trips_table="raahi-dev-FogTrips",
            status_table="raahi-dev-FogStatusEvents",
            alerts_table="raahi-dev-FogAlerts",
            dynamodb_client=fake_db,
        )
        svc = RaahiApiService(
            timetable=tt,
            station_index=si,
            distributions=None,
            repository=repo,
            events_client=fake_eb,
            event_bus_name="default",
            compiled_dir=None,
        )

        # Create trip WITHOUT email so alerts never route to Sidd's inbox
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
        raw_item = fake_db.tables["raahi-dev-FogTrips"][(trip_id, None)]

        # Exact match with trip_to_item output (including initial sim_clock)
        expected_item = trip_to_item(
            trip_id,
            created.body["itinerary"],
            created.body["created_at"],
            email=None,
            status=ACTIVE,
            sim_clock=created.body["evaluated_at"],
            recovery_candidates=created.body["recovery_candidates"],
        )
        self.assertEqual(raw_item, expected_item)
        self.assertIn("sim_clock", raw_item)
        self.assertEqual(raw_item["sim_clock"]["S"], created.body["created_at"])
        self.assertEqual(raw_item["status"]["S"], "ACTIVE")
        self.assertNotIn("email", raw_item)
        self.assertTrue(raw_item["created_at"]["S"].endswith("+05:30"))
        self.assertGreater(len(created.body["recovery_candidates"]), 2)
        self.assertEqual(created.body["recovery_candidates"][0]["train_number"], "19408")
        self.assertEqual(created.body["recovery_candidates"][0]["same_times_as"], ["20940"])

        # Seed evaluator-owned fields directly on FogTrips, then run simulator update.
        # Verify UpdateItem modifies ONLY sim_clock and preserves every evaluator field.
        fake_db.tables["raahi-dev-FogTrips"][(trip_id, None)].update(
            {
                "latest_assessment": {"S": json.dumps({"risk_label": "YELLOW"})},
                "assessed_at": {"S": "2026-12-19T18:00:00+05:30"},
                "evaluated_at": {"S": "2026-12-19T18:00:05+05:30"},
                "evaluation_count": {"N": "2"},
                "alert_state": {"S": json.dumps({"last_level": "GREEN", "version": 2})},
                "alert_version": {"N": "2"},
                "latest_decision": {"S": json.dumps({"level": "YELLOW", "send": False})},
            }
        )

        sim_time = "2026-12-19T21:15:00+05:30"
        sim_resp = dispatch_request(
            "POST",
            f"/api/trips/{trip_id}/simulate",
            body=json.dumps({"mode": "jump", "injected_delay_min": 95, "now": sim_time}),
            service=svc,
        )
        self.assertEqual(sim_resp.status_code, 200)
        after_sim_item = fake_db.tables["raahi-dev-FogTrips"][(trip_id, None)]
        self.assertEqual(after_sim_item["sim_clock"]["S"], sim_time)
        self.assertEqual(after_sim_item["evaluation_count"]["N"], "2")
        self.assertEqual(after_sim_item["alert_version"]["N"], "2")
        self.assertIn("latest_assessment", after_sim_item)
        self.assertIn("alert_state", after_sim_item)
        self.assertIn("latest_decision", after_sim_item)

        # Verify StatusEvent in FogStatusEvents matches status_event_to_item exactly
        series_key = "13009#2026-12-18"
        status_item = fake_db.tables["raahi-dev-FogStatusEvents"][(series_key, sim_time)]
        expected_status = status_event_to_item(
            StatusEvent(
                series_key=series_key,
                delay_min=95,
                last_station="HWH",
                reported_at=sim_time,
                received_at="2026-12-19T21:15:01+05:30",
                source="simulated",
            )
        )
        self.assertEqual(status_item, expected_status)
        self.assertEqual(status_item["source"]["S"], "simulated")

        # Verify EventBridge DisruptionInjected payload
        self.assertEqual(len(fake_eb.entries), 1)
        eb_entry = fake_eb.entries[0]
        self.assertEqual(eb_entry["EventBusName"], "default")
        self.assertEqual(eb_entry["Source"], "raahi.simulator")
        self.assertEqual(eb_entry["DetailType"], "DisruptionInjected")
        self.assertEqual(json.loads(eb_entry["Detail"])["trip_id"], trip_id)

        # Run Person 1's actual evaluate_trips against the SAME fake DynamoDB
        store = TripStore(
            fake_db,
            "raahi-dev-FogTrips",
            "raahi-dev-FogStatusEvents",
            "raahi-dev-FogAlerts",
        )
        pub = Publisher()
        summary = evaluate_trips(
            store,
            make_distributions(),
            datetime(2026, 12, 19, 21, 16, tzinfo=IST),
            publish=pub,
        )
        self.assertEqual(summary.assessed, 1)
        self.assertEqual(summary.alerts.get("sent"), 1)

        # Cold-start second service instance reads persisted FogTrips + FogAlerts
        cold_repo = DynamoDBTripRepository(
            trips_table="raahi-dev-FogTrips",
            status_table="raahi-dev-FogStatusEvents",
            alerts_table="raahi-dev-FogAlerts",
            dynamodb_client=fake_db,
        )
        cold_svc = RaahiApiService(
            timetable=tt,
            station_index=si,
            distributions=None,
            repository=cold_repo,
            compiled_dir=None,
        )
        fetched = dispatch_request("GET", f"/api/trips/{trip_id}", service=cold_svc)
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(fetched.body["risk_status"], "available")
        self.assertTrue(fetched.body["risk_assessment"]["is_simulated"])
        self.assertEqual(fetched.body["latest_decision"]["level"], fetched.body["risk_assessment"]["risk_label"])
        self.assertEqual(len(fetched.body["alerts"]), 1)
        self.assertTrue(fetched.body["alerts"][0]["is_simulated"])

        alerts_resp = dispatch_request("GET", f"/api/trips/{trip_id}/alerts", service=cold_svc)
        self.assertEqual(alerts_resp.status_code, 200)
        self.assertEqual(alerts_resp.body["trip_id"], trip_id)
        self.assertEqual(alerts_resp.body["count"], 1)
        self.assertTrue(alerts_resp.body["alerts"][0]["subject"].startswith("[SIMULATED]"))

        # Unknown trip alerts returns count=0 with 200 (per API_CONTRACTS.md)
        unknown_alerts = dispatch_request("GET", "/api/trips/nonexistent/alerts", service=cold_svc)
        self.assertEqual(unknown_alerts.status_code, 200)
        self.assertEqual(unknown_alerts.body["count"], 0)
        self.assertEqual(unknown_alerts.body["alerts"], [])

        # If evaluation_error is set on FogTrips, old risk MUST NOT be returned
        fake_db.tables["raahi-dev-FogTrips"][(trip_id, None)]["evaluation_error"] = {
            "S": "RuntimeError: risk artifacts unavailable"
        }
        errored = dispatch_request("GET", f"/api/trips/{trip_id}", service=cold_svc)
        self.assertEqual(errored.status_code, 200)
        self.assertEqual(errored.body["risk_status"], "error")
        self.assertIsNone(errored.body["risk_assessment"])
        self.assertIn("risk artifacts unavailable", errored.body["evaluation_error"])

    def test_aws_failure_handling_and_upstream_alerts_proxy(self) -> None:
        fake_db = _alert_fake_with_env_names()
        failing_eb = FakeEventBridge(fail_entry=True)
        tt, si = _make_sample_indices()
        repo = DynamoDBTripRepository(
            trips_table="raahi-dev-FogTrips",
            status_table="raahi-dev-FogStatusEvents",
            alerts_table="raahi-dev-FogAlerts",
            dynamodb_client=fake_db,
        )
        svc = RaahiApiService(
            timetable=tt,
            station_index=si,
            repository=repo,
            events_client=failing_eb,
            alerts_fetcher=lambda tid: {
                "trip_id": tid,
                "alerts": [
                    {"sent_at": "2026-12-19T18:00:00+05:30", "level": "YELLOW", "message": "older", "is_simulated": True},
                    {"sent_at": "2026-12-19T19:00:00+05:30", "level": "RED", "message": "newer", "is_simulated": True},
                ],
            },
            compiled_dir=None,
        )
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

        # EventBridge failure must surface visibly as HTTP 502 (no silent swallow)
        sim_fail = dispatch_request(
            "POST",
            f"/api/trips/{tid}/simulate",
            body=json.dumps({"mode": "jump", "injected_delay_min": 50, "now": "2026-12-19T20:00:00+05:30"}),
            service=svc,
        )
        self.assertEqual(sim_fail.status_code, 502)
        self.assertEqual(sim_fail.body["error"], "EVENTBRIDGE_PUBLISH_FAILED")

        # Alerts proxy keeps newest-first order
        alerts_ok = dispatch_request("GET", f"/api/trips/{tid}/alerts", service=svc)
        self.assertEqual(alerts_ok.status_code, 200)
        self.assertEqual([a["level"] for a in alerts_ok.body["alerts"]], ["RED", "YELLOW"])

    def test_dynamodb_read_failures_sanitization_and_health_degradation(self) -> None:
        class NoCredentialsError(Exception):
            pass

        class FakeAwsClientError(Exception):
            def __init__(self, code: str, message: str) -> None:
                self.response = {"Error": {"Code": code, "Message": message}}
                super().__init__(f"{code}: {message}")

        class BrokenDynamoClient:
            def __init__(self, exc: Exception) -> None:
                self.exc = exc

            def put_item(self, **kwargs):  # noqa: ARG002
                raise self.exc

            def get_item(self, **kwargs):  # noqa: ARG002
                raise self.exc

            def query(self, **kwargs):  # noqa: ARG002
                raise self.exc

            def update_item(self, **kwargs):  # noqa: ARG002
                raise self.exc

        tt, si = _make_sample_indices()

        # Case 1: Missing/invalid credentials with sensitive marker in exception string
        cred_err = NoCredentialsError(
            "Unable to locate credentials; secret AKIAIOSFODNN7EXAMPLE"
        )
        cred_repo = DynamoDBTripRepository(
            trips_table="raahi-dev-FogTrips",
            status_table="raahi-dev-FogStatusEvents",
            alerts_table="raahi-dev-FogAlerts",
            dynamodb_client=BrokenDynamoClient(cred_err),
        )
        cred_svc = RaahiApiService(
            timetable=tt,
            station_index=si,
            repository=cred_repo,
            compiled_dir=None,
        )

        h = dispatch_request("GET", "/api/health", service=cred_svc)
        self.assertEqual(h.status_code, 200)
        self.assertEqual(h.body["status"], "degraded")
        self.assertEqual(h.body["storage_mode"], "dynamodb")
        self.assertFalse(h.body["storage_healthy"])
        self.assertNotIn("AKIAIOSFODNN7EXAMPLE", h.body["storage_error"])
        self.assertIn("credentials", h.body["storage_error"].lower())

        for method, path, body in (
            ("GET", "/api/trips/trip-missing", None),
            ("GET", "/api/trips", None),
            ("GET", "/api/trips/trip-missing/events", None),
            ("POST", "/api/trips/trip-missing/simulate", json.dumps({"mode": "normal"})),
            (
                "POST",
                "/api/trips",
                json.dumps(
                    {
                        "train_a": "13009",
                        "origin_station": "HWH",
                        "transfer_station": "BE",
                        "train_b": "14205",
                        "destination_station": "DLI",
                        "travel_date": "2026-12-18",
                    }
                ),
            ),
        ):
            resp = dispatch_request(method, path, body=body, service=cred_svc)
            self.assertEqual(resp.status_code, 502, f"{method} {path} -> {resp.body}")
            self.assertEqual(resp.body["error"], "STORAGE_ERROR")
            self.assertNotIn("AKIAIOSFODNN7EXAMPLE", resp.body["message"])

        # Case 2: Missing table ResourceNotFoundException & _build_trip_view FogAlerts read failure
        res_err = FakeAwsClientError(
            "ResourceNotFoundException",
            "Requested resource not found: table arn:aws:dynamodb:ap-southeast-2:123456789012:table/raahi-dev-FogTrips",
        )
        res_repo = DynamoDBTripRepository(
            trips_table="raahi-dev-FogTrips",
            status_table="raahi-dev-FogStatusEvents",
            alerts_table="raahi-dev-FogAlerts",
            dynamodb_client=BrokenDynamoClient(res_err),
        )
        res_svc = RaahiApiService(
            timetable=tt,
            station_index=si,
            repository=res_repo,
            compiled_dir=None,
        )
        r_trip = dispatch_request("GET", "/api/trips/trip-1", service=res_svc)
        self.assertEqual(r_trip.status_code, 502)
        self.assertEqual(r_trip.body["error"], "STORAGE_ERROR")
        self.assertIn("ResourceNotFoundException", r_trip.body["message"])

        # Case 3: FogTrips succeeds, only FogAlerts fails during _build_trip_view -> no crash
        partial_db = _alert_fake_with_env_names()
        orig_query = partial_db.query

        def alerts_failing_query(**kwargs):
            if kwargs.get("TableName") == "raahi-dev-FogAlerts":
                raise FakeAwsClientError("ResourceNotFoundException", "FogAlerts missing")
            return orig_query(**kwargs)

        partial_db.query = alerts_failing_query  # type: ignore[method-assign]
        partial_repo = DynamoDBTripRepository(
            trips_table="raahi-dev-FogTrips",
            status_table="raahi-dev-FogStatusEvents",
            alerts_table="raahi-dev-FogAlerts",
            dynamodb_client=partial_db,
        )
        partial_svc = RaahiApiService(
            timetable=tt,
            station_index=si,
            repository=partial_repo,
            compiled_dir=None,
        )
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
            service=partial_svc,
        )
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.body["alerts"], [])
        self.assertIn("ResourceNotFoundException", created.body["alerts_error"])

        alerts_ep = dispatch_request(
            "GET", f"/api/trips/{created.body['trip_id']}/alerts", service=partial_svc
        )
        self.assertEqual(alerts_ep.status_code, 502)
        self.assertEqual(alerts_ep.body["error"], "AWS_ALERTS_ERROR")

    def test_dynamodb_patchy_blackout_do_not_emit_status_or_eventbridge_when_silent(self) -> None:
        fake_db = _alert_fake_with_env_names()
        fake_eb = FakeEventBridge()
        tt, si = _make_sample_indices()
        repo = DynamoDBTripRepository(
            trips_table="raahi-dev-FogTrips",
            status_table="raahi-dev-FogStatusEvents",
            alerts_table="raahi-dev-FogAlerts",
            dynamodb_client=fake_db,
        )
        svc = RaahiApiService(
            timetable=tt,
            station_index=si,
            repository=repo,
            events_client=fake_eb,
            compiled_dir=None,
        )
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

        # Patchy tick 0 emits StatusEvent (no DisruptionInjected because not jump / no delay injected)
        p0 = dispatch_request(
            "POST",
            f"/api/trips/{tid}/simulate",
            body=json.dumps({"mode": "patchy", "now": "2026-12-19T18:00:00+05:30"}),
            service=svc,
        )
        self.assertEqual(p0.status_code, 200)
        self.assertTrue(p0.body["simulation"]["emitted"])
        self.assertEqual(len(fake_db.tables["raahi-dev-FogStatusEvents"]), 1)
        self.assertEqual(len(fake_eb.entries), 0)

        # Patchy tick 1 is a silent gap -> updates ONLY sim_clock, 0 new status events, 0 EventBridge calls
        p1 = dispatch_request(
            "POST",
            f"/api/trips/{tid}/simulate",
            body=json.dumps({"mode": "patchy", "now": "2026-12-19T18:20:00+05:30"}),
            service=svc,
        )
        self.assertEqual(p1.status_code, 200)
        self.assertFalse(p1.body["simulation"]["emitted"])
        self.assertEqual(p1.body["trip"]["data_age_min"], 20.0)
        self.assertEqual(len(fake_db.tables["raahi-dev-FogStatusEvents"]), 1)
        self.assertEqual(len(fake_eb.entries), 0)
        self.assertEqual(
            fake_db.tables["raahi-dev-FogTrips"][(tid, None)]["sim_clock"]["S"],
            "2026-12-19T18:20:00+05:30",
        )

        # Blackout tick -> updates sim_clock only, 0 new status events, 0 EventBridge calls
        b1 = dispatch_request(
            "POST",
            f"/api/trips/{tid}/simulate",
            body=json.dumps({"mode": "blackout", "now": "2026-12-19T19:00:00+05:30"}),
            service=svc,
        )
        self.assertEqual(b1.status_code, 200)
        self.assertFalse(b1.body["simulation"]["emitted"])
        self.assertEqual(b1.body["trip"]["data_age_min"], 60.0)
        self.assertEqual(len(fake_db.tables["raahi-dev-FogStatusEvents"]), 1)
        self.assertEqual(len(fake_eb.entries), 0)
        self.assertEqual(
            fake_db.tables["raahi-dev-FogTrips"][(tid, None)]["sim_clock"]["S"],
            "2026-12-19T19:00:00+05:30",
        )

    def test_alert_proxy_url_encoding_and_http_url_error_handling(self) -> None:
        import io
        import urllib.error

        tt, si = _make_sample_indices()
        svc = RaahiApiService(
            timetable=tt,
            station_index=si,
            alerts_api_base_url="https://example.execute-api.ap-southeast-2.amazonaws.com",
            compiled_dir=None,
        )

        requested_urls: list[str] = []

        class _FakeResp:
            def __init__(self, payload: dict) -> None:
                self._raw = json.dumps(payload).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self) -> bytes:
                return self._raw

        def ok_urlopen(req, timeout=8):  # noqa: ARG001
            requested_urls.append(req.full_url)
            return _FakeResp({"trip_id": "trip a/b", "count": 0, "alerts": []})

        with patch("raahi.api.service.urllib.request.urlopen", side_effect=ok_urlopen):
            res = dispatch_request("GET", "/api/trips/trip a%3Fb/alerts", service=svc)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            requested_urls[0],
            "https://example.execute-api.ap-southeast-2.amazonaws.com/api/trips/trip%20a%253Fb/alerts",
        )

        # HTTPError from upstream endpoint
        http_err = urllib.error.HTTPError(
            url="https://example.execute-api.ap-southeast-2.amazonaws.com/api/trips/t1/alerts",
            code=503,
            msg="Service Unavailable",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(json.dumps({"message": "Lambda timeout"}).encode("utf-8")),
        )
        with patch("raahi.api.service.urllib.request.urlopen", side_effect=http_err):
            err_res = dispatch_request("GET", "/api/trips/t1/alerts", service=svc)
        self.assertEqual(err_res.status_code, 502)
        self.assertEqual(err_res.body["error"], "ALERTS_UPSTREAM_ERROR")
        self.assertIn("HTTP 503", err_res.body["message"])
        self.assertIn("Lambda timeout", err_res.body["message"])

        # URLError without exposing secret tokens
        url_err = urllib.error.URLError("Failed using secret token abc")
        with patch("raahi.api.service.urllib.request.urlopen", side_effect=url_err):
            net_res = dispatch_request("GET", "/api/trips/t1/alerts", service=svc)
        self.assertEqual(net_res.status_code, 502)
        self.assertEqual(net_res.body["error"], "ALERTS_UPSTREAM_ERROR")
        self.assertNotIn("secret token abc", net_res.body["message"])

    def test_initial_sim_clock_and_source_filtering_for_simulated_and_real_trips(self) -> None:
        from raahi.api.storage import TripRecord
        from raahi.intelligence.trip_store import StoredTrip
        from raahi.journey.simulator import SimulatedStatusRecord, SimulatorState

        tt, si = _make_sample_indices()

        # 1. In-memory mode: newly created trip initializes latest_sim_clock (+05:30 whole seconds)
        mem_repo = InMemoryTripRepository()
        mem_svc = RaahiApiService(
            timetable=tt,
            station_index=si,
            repository=mem_repo,
            compiled_dir=None,
        )
        mem_created = dispatch_request(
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
            service=mem_svc,
        )
        self.assertEqual(mem_created.status_code, 201)
        mem_tid = mem_created.body["trip_id"]
        mem_rec = mem_repo.get_trip(mem_tid)
        assert mem_rec is not None
        self.assertIsNotNone(mem_rec.latest_sim_clock)
        assert mem_rec.latest_sim_clock is not None
        self.assertEqual(mem_rec.latest_sim_clock, sort_key_time(mem_rec.latest_sim_clock))
        self.assertTrue(mem_rec.latest_sim_clock.endswith("+05:30"))

        # Mixed simulated + live events on simulated trip -> only source="simulated" returned
        mem_repo.append_status_event(
            mem_tid,
            SimulatedStatusRecord(
                series_key="13009#2026-12-18",
                delay_min=15,
                last_station="HWH",
                reported_at="2026-12-19T17:00:00+05:30",
                received_at="2026-12-19T17:00:01+05:30",
                source="simulated",
            ),
        )
        mem_repo.append_status_event(
            mem_tid,
            SimulatedStatusRecord(
                series_key="13009#2026-12-18",
                delay_min=99,
                last_station="LKO",
                reported_at="2026-12-19T17:10:00+05:30",
                received_at="2026-12-19T17:10:01+05:30",
                source="live",
            ),
        )
        mem_fetched = dispatch_request(
            "GET",
            f"/api/trips/{mem_tid}",
            query_params={"now": "2026-12-19T17:20:00+05:30"},
            service=mem_svc,
        )
        self.assertEqual(mem_fetched.status_code, 200)
        self.assertEqual(mem_fetched.body["latest_status"]["source"], "simulated")
        self.assertEqual(mem_fetched.body["latest_status"]["delay_min"], 15)
        mem_events = dispatch_request("GET", f"/api/trips/{mem_tid}/events", service=mem_svc)
        self.assertEqual(mem_events.body["count"], 1)
        self.assertEqual(mem_events.body["status_events"][0]["source"], "simulated")

        # Real trip in memory (latest_sim_clock=None) excludes simulated events and preserves live
        real_rec = TripRecord(
            trip_id="trip-real-mem",
            created_at="2026-12-18T10:00:00+05:30",
            email=None,
            itinerary=mem_created.body["itinerary"],
            simulator_state=SimulatorState(
                trip_id="trip-real-mem",
                series_key="13009#2026-12-18",
                route_stations=("HWH", "LKO", "BE"),
                last_station="HWH",
            ),
            latest_sim_clock=None,
        )
        mem_repo.save_trip(real_rec)
        mem_repo.append_status_event(
            "trip-real-mem",
            SimulatedStatusRecord(
                series_key="13009#2026-12-18",
                delay_min=12,
                last_station="LKO",
                reported_at="2026-12-19T17:05:00+05:30",
                received_at="2026-12-19T17:05:01+05:30",
                source="live",
            ),
        )
        mem_repo.append_status_event(
            "trip-real-mem",
            SimulatedStatusRecord(
                series_key="13009#2026-12-18",
                delay_min=88,
                last_station="HWH",
                reported_at="2026-12-19T17:15:00+05:30",
                received_at="2026-12-19T17:15:01+05:30",
                source="simulated",
            ),
        )
        real_mem_events = mem_repo.list_status_events("trip-real-mem")
        self.assertEqual(len(real_mem_events), 1)
        self.assertEqual(real_mem_events[0].source, "live")
        self.assertEqual(real_mem_events[0].delay_min, 12)

        # 2. DynamoDB mode: pagination + source isolation across shared series_key
        fake_db = _alert_fake_with_env_names()
        # Force small pagination size (Limit=2) inside fake query to test pagination preservation
        base_query = fake_db.query

        def paginated_status_query(
            TableName,
            KeyConditionExpression,
            ExpressionAttributeValues,
            IndexName=None,
            ExpressionAttributeNames=None,
            ScanIndexForward=True,
            Limit=None,  # noqa: ARG001
            ExclusiveStartKey=None,
        ):
            if TableName == "raahi-dev-FogStatusEvents":
                vals = ExpressionAttributeValues
                all_items = [
                    i
                    for i in fake_db.tables[TableName].values()
                    if i["series_key"]["S"] == vals[":k"]["S"]
                    and i["reported_at"]["S"] <= vals[":t"]["S"]
                ]
                all_items.sort(key=lambda i: i["reported_at"]["S"], reverse=not ScanIndexForward)
                start = 0
                if ExclusiveStartKey:
                    start = (
                        next(
                            idx
                            for idx, it in enumerate(all_items)
                            if it["reported_at"]["S"] == ExclusiveStartKey["reported_at"]["S"]
                        )
                        + 1
                    )
                page = all_items[start : start + 1]
                out: dict = {"Items": page}
                if start + len(page) < len(all_items):
                    out["LastEvaluatedKey"] = {
                        "series_key": page[-1]["series_key"],
                        "reported_at": page[-1]["reported_at"],
                    }
                return out
            return base_query(
                TableName=TableName,
                KeyConditionExpression=KeyConditionExpression,
                ExpressionAttributeValues=ExpressionAttributeValues,
                IndexName=IndexName,
                ExpressionAttributeNames=ExpressionAttributeNames,
                ScanIndexForward=ScanIndexForward,
                Limit=Limit,
                ExclusiveStartKey=ExclusiveStartKey,
            )

        fake_db.query = paginated_status_query  # type: ignore[method-assign]

        ddb_repo = DynamoDBTripRepository(
            trips_table="raahi-dev-FogTrips",
            status_table="raahi-dev-FogStatusEvents",
            alerts_table="raahi-dev-FogAlerts",
            dynamodb_client=fake_db,
        )
        ddb_svc = RaahiApiService(
            timetable=tt,
            station_index=si,
            repository=ddb_repo,
            events_client=FakeEventBridge(),
            compiled_dir=None,
        )

        # Create simulated trip via API -> sim_clock initialized -> StoredTrip.status_source == "simulated"
        sim_created = dispatch_request(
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
            service=ddb_svc,
        )
        self.assertEqual(sim_created.status_code, 201)
        sim_tid = sim_created.body["trip_id"]
        stored_sim = StoredTrip.from_item(fake_db.tables["raahi-dev-FogTrips"][(sim_tid, None)])
        self.assertEqual(stored_sim.status_source, "simulated")

        # Also put a real (live) trip without sim_clock on the same series_key
        ddb_repo.store.put_trip(
            trip_to_item(
                "trip-live-ddb",
                sim_created.body["itinerary"],
                "2026-12-18T10:00:00+05:30",
                sim_clock=None,
            )
        )

        # Write mixed simulated + live events into FogStatusEvents for same series_key
        ddb_repo.store.put_status_event(
            StatusEvent(
                series_key="13009#2026-12-18",
                delay_min=20,
                last_station="HWH",
                reported_at="2026-12-19T18:00:00+05:30",
                received_at="2026-12-19T18:00:01+05:30",
                source="simulated",
            )
        )
        ddb_repo.store.put_status_event(
            StatusEvent(
                series_key="13009#2026-12-18",
                delay_min=5,
                last_station="LKO",
                reported_at="2026-12-19T18:10:00+05:30",
                received_at="2026-12-19T18:10:01+05:30",
                source="live",
            )
        )
        ddb_repo.store.put_status_event(
            StatusEvent(
                series_key="13009#2026-12-18",
                delay_min=35,
                last_station="LKO",
                reported_at="2026-12-19T18:20:00+05:30",
                received_at="2026-12-19T18:20:01+05:30",
                source="simulated",
            )
        )
        ddb_repo.update_sim_clock(sim_tid, "2026-12-19T18:30:00+05:30")

        # Simulated trip sees ONLY source="simulated" in chronological order (20 -> 35)
        sim_view = dispatch_request("GET", f"/api/trips/{sim_tid}", service=ddb_svc)
        self.assertEqual(sim_view.status_code, 200)
        self.assertEqual(sim_view.body["latest_status"]["source"], "simulated")
        self.assertEqual(sim_view.body["latest_status"]["delay_min"], 35)
        sim_ev_resp = dispatch_request("GET", f"/api/trips/{sim_tid}/events", service=ddb_svc)
        self.assertEqual([e["delay_min"] for e in sim_ev_resp.body["status_events"]], [20, 35])
        self.assertTrue(all(e["source"] == "simulated" for e in sim_ev_resp.body["status_events"]))

        # Real trip sees ONLY live event (delay 5, source="live") and ignores simulated events
        live_view = dispatch_request("GET", "/api/trips/trip-live-ddb", service=ddb_svc)
        self.assertEqual(live_view.status_code, 200)
        self.assertEqual(live_view.body["latest_status"]["source"], "live")
        self.assertEqual(live_view.body["latest_status"]["delay_min"], 5)
        live_ev_resp = dispatch_request("GET", "/api/trips/trip-live-ddb/events", service=ddb_svc)
        self.assertEqual(live_ev_resp.body["count"], 1)
        self.assertEqual(live_ev_resp.body["status_events"][0]["source"], "live")


if __name__ == "__main__":
    unittest.main()
