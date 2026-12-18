"""Tests for raahi.intelligence.trip_store and raahi.intelligence.evaluator, and the Phase 2
routes of backend/handlers/evaluate_trips.py, using an in-memory fake of the DynamoDB client.

The fake implements only the calls and expressions the store issues, so a change in those
calls shows up here. Run from the repository root:

    python -m pytest backend/tests/intelligence
"""

from __future__ import annotations

import gzip
import io
import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from handlers import evaluate_trips as handler_mod  # noqa: E402
from raahi.intelligence.evaluator import (  # noqa: E402
    CachedDistributions, evaluate_one, evaluate_trips, load_distributions_from_s3,
)
from raahi.intelligence.risk import StatusEvent  # noqa: E402
from raahi.intelligence.trip_store import (  # noqa: E402
    StoredTrip, TripStore, item_to_status_event, sort_key_time, status_event_to_item, trip_to_item,
)
from test_risk import make_distributions  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
WALL = datetime(2026, 12, 18, 18, 0, tzinfo=IST)


class ConditionalCheckFailedException(Exception):
    pass


class FakeDynamo:
    """Tables keyed by (hash, range); understands the store's expressions only."""

    KEYS = {"trips": ("trip_id", None), "status": ("series_key", "reported_at")}

    def __init__(self):
        self.tables = {"trips": {}, "status": {}}

    def _key(self, table, item):
        h, r = self.KEYS[table]
        return (item[h]["S"], item[r]["S"] if r else None)

    def put_item(self, TableName, Item):
        self.tables[TableName][self._key(TableName, Item)] = json.loads(json.dumps(Item))

    def get_item(self, TableName, Key, ConsistentRead=False):
        item = self.tables[TableName].get(self._key(TableName, Key))
        return {"Item": item} if item else {}

    def query(self, TableName, KeyConditionExpression, ExpressionAttributeValues, IndexName=None,
              ExpressionAttributeNames=None, ScanIndexForward=True, Limit=None, ExclusiveStartKey=None):
        vals = ExpressionAttributeValues
        if IndexName == "status-index":
            assert KeyConditionExpression == "#s = :s" and ExpressionAttributeNames == {"#s": "status"}
            items = [i for i in self.tables[TableName].values() if i.get("status", {}).get("S") == vals[":s"]["S"]]
            items.sort(key=lambda i: i["trip_id"]["S"])
        else:
            assert KeyConditionExpression == "series_key = :k AND reported_at <= :t"
            items = [i for i in self.tables[TableName].values()
                     if i["series_key"]["S"] == vals[":k"]["S"] and i["reported_at"]["S"] <= vals[":t"]["S"]]
            items.sort(key=lambda i: i["reported_at"]["S"], reverse=not ScanIndexForward)
        start = 0
        if ExclusiveStartKey:
            start = next(n for n, i in enumerate(items) if i["trip_id"] == ExclusiveStartKey["trip_id"]) + 1
        page = items[start:start + (Limit or 2)]          # small pages so pagination is exercised
        resp = {"Items": page}
        if start + len(page) < len(items) and not Limit:
            resp["LastEvaluatedKey"] = {"trip_id": page[-1]["trip_id"]}
        return resp

    def update_item(self, TableName, Key, UpdateExpression, ExpressionAttributeValues, ConditionExpression=None):
        k = self._key(TableName, Key)
        item = self.tables[TableName].get(k)
        if ConditionExpression == "attribute_exists(trip_id)" and item is None:
            raise ConditionalCheckFailedException("The conditional request failed")
        v = ExpressionAttributeValues
        for clause in UpdateExpression.replace(" ADD ", "|ADD ").replace(" REMOVE ", "|REMOVE ").split("|"):
            verb, _, body = clause.partition(" ")
            for part in [p.strip() for p in body.split(",")]:
                if verb == "SET":
                    name, val = [x.strip() for x in part.split("=")]
                    item[name] = v[val]
                elif verb == "ADD":
                    name, val = part.split()
                    item[name] = {"N": str(int(item.get(name, {"N": "0"})["N"]) + int(v[val]["N"]))}
                elif verb == "REMOVE":
                    item.pop(part, None)


def itinerary(train_a="A1", transfer_station="TTT", margin_min=40, transfer_id="tr-1"):
    arr = datetime(2026, 12, 18, 20, 0, tzinfo=IST)
    return {"travel_date": "2026-12-18",
            "leg_a": {"train_number": train_a, "series_key": f"{train_a}#2026-12-18"},
            "leg_b": {"train_number": "B9", "series_key": "B9#2026-12-18"},
            "transfer": {"transfer_id": transfer_id, "station_code": transfer_station, "station_name": "T",
                         "arriving_train": train_a, "departing_train": "B9",
                         "scheduled_arrival": arr.isoformat(),
                         "scheduled_departure": (arr + timedelta(minutes=margin_min)).isoformat(),
                         "transfer_duration_min": margin_min, "transfer_type": "different_platform",
                         "buffer_profile": {"min": 15, "typical": 25, "max": 35}},
            "total_duration_min": 0}


def status(delay, station="SSS", minutes_ago=5, train="A1", source="simulated"):
    return StatusEvent(f"{train}#2026-12-18", delay, station, (WALL - timedelta(minutes=minutes_ago)).isoformat(),
                       source=source)


def loads(item, attr):
    return json.loads(item[attr]["S"])


class TripStoreTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDynamo()
        self.store = TripStore(self.db, "trips", "status")

    def test_sort_key_time_is_ist_whole_seconds(self):
        self.assertEqual(sort_key_time("2026-12-18T12:30:15.123456+00:00"), "2026-12-18T18:00:15+05:30")
        with self.assertRaises(ValueError):
            sort_key_time("2026-12-18T18:00:00")

    def test_status_event_round_trip(self):
        ev = status(12)
        back = item_to_status_event(status_event_to_item(ev, ttl=99))
        self.assertEqual((back.series_key, back.delay_min, back.last_station, back.source),
                         (ev.series_key, 12, "SSS", "simulated"))
        self.assertEqual(back.reported_at, sort_key_time(ev.reported_at))

    def test_latest_status_ignores_future_reports(self):
        for d, ago in ((5, 50), (20, 10), (99, -30)):         # the last one is reported after "now"
            self.store.put_status_event(status(d, minutes_ago=ago))
        self.assertEqual(self.store.latest_status("A1#2026-12-18", WALL).delay_min, 20)
        self.assertIsNone(self.store.latest_status("A1#2026-12-19", WALL))

    def test_active_trips_paginates_and_skips_done(self):
        for n in range(5):
            self.store.put_trip(trip_to_item(f"T-{n}", itinerary(), WALL))
        self.store.put_trip(trip_to_item("T-done", itinerary(), WALL, status="DONE"))
        ids = [i["trip_id"]["S"] for i in self.store.active_trips()]
        self.assertEqual(ids, [f"T-{n}" for n in range(5)])

    def test_stored_trip_builds_transfer(self):
        trip = StoredTrip.from_item(trip_to_item("T-1", itinerary(), WALL, email="x@example.com"))
        t = trip.transfer()
        self.assertEqual((t.station_code, t.arriving_train, t.buffer_profile.typical), ("TTT", "A1", 25))
        self.assertEqual(trip.arriving_series_key(), "A1#2026-12-18")

    def test_write_assessment_requires_existing_trip(self):
        with self.assertRaises(ConditionalCheckFailedException):
            self.store.write_assessment("missing", {}, WALL, WALL)


class EvaluatorTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDynamo()
        self.store = TripStore(self.db, "trips", "status")
        self.dist = make_distributions()

    def trip(self, trip_id="T-1", **kw):
        return self.db.tables["trips"][(trip_id, None)]

    def test_assesses_active_trip_with_latest_status(self):
        self.store.put_trip(trip_to_item("T-1", itinerary(), WALL, sim_clock=WALL))
        self.store.put_status_event(status(5, minutes_ago=40))
        self.store.put_status_event(status(5, minutes_ago=5))
        s = evaluate_trips(self.store, self.dist, WALL)
        self.assertEqual((s.trips_seen, s.assessed, s.errors), (1, 1, 0))
        item = self.trip()
        a = loads(item, "latest_assessment")
        self.assertEqual(a["transfer_id"], "tr-1")
        self.assertEqual(a["staleness_state"], "fresh")         # the 5-min-old report was used
        self.assertTrue(a["is_simulated"])
        self.assertEqual(item["evaluation_count"], {"N": "1"})
        self.assertEqual(item["assessed_at"]["S"], sort_key_time(WALL))
        self.assertEqual(s.labels, {a["risk_label"]: 1})

    def test_real_trip_never_reads_a_simulated_report(self):
        self.store.put_trip(trip_to_item("T-1", itinerary(), WALL))          # no sim clock: a real trip
        self.store.put_status_event(status(10, minutes_ago=30, source="live"))
        self.store.put_status_event(status(90, minutes_ago=5))                 # newer, but simulated
        evaluate_trips(self.store, self.dist, WALL)
        a = loads(self.trip(), "latest_assessment")
        self.assertFalse(a["is_simulated"])
        self.assertEqual(a["data_age_min"], 30)                                # the live report was used

    def test_simulated_trip_never_reads_a_live_report(self):
        self.store.put_trip(trip_to_item("T-1", itinerary(), WALL, sim_clock=WALL))
        self.store.put_status_event(status(10, minutes_ago=30))                # simulated
        self.store.put_status_event(status(90, minutes_ago=5, source="live"))  # newer, but live
        evaluate_trips(self.store, self.dist, WALL)
        a = loads(self.trip(), "latest_assessment")
        self.assertTrue(a["is_simulated"])
        self.assertEqual(a["data_age_min"], 30)

    def test_no_status_gives_silent_assessment_not_an_error(self):
        self.store.put_trip(trip_to_item("T-1", itinerary(), WALL))
        evaluate_trips(self.store, self.dist, WALL)
        a = loads(self.trip(), "latest_assessment")
        self.assertEqual(a["staleness_state"], "silent")
        self.assertIsNone(a["data_age_min"])

    def test_sim_clock_is_used_as_now(self):
        sim = WALL - timedelta(hours=2)
        self.store.put_trip(trip_to_item("T-1", itinerary(), WALL, sim_clock=sim))
        self.store.put_status_event(status(5, minutes_ago=125))   # 5 min before the sim clock
        self.store.put_status_event(status(30, minutes_ago=5))    # after the sim clock: ignored
        evaluate_trips(self.store, self.dist, WALL)
        item = self.trip()
        a = loads(item, "latest_assessment")
        self.assertEqual(item["assessed_at"]["S"], sort_key_time(sim))
        self.assertEqual(item["evaluated_at"]["S"], sort_key_time(WALL))
        self.assertEqual(a["staleness_state"], "fresh")
        self.assertEqual(a["assumptions"]["reported_delay_min"], 5)

    def test_bad_trip_records_error_and_loop_continues(self):
        broken = trip_to_item("T-0", itinerary(), WALL)
        broken["itinerary"] = {"S": "{}"}
        self.store.put_trip(broken)
        self.store.put_trip(trip_to_item("T-1", itinerary(), WALL))
        s = evaluate_trips(self.store, self.dist, WALL)
        self.assertEqual((s.assessed, s.errors, s.error_trips), (1, 1, ["T-0"]))
        self.assertIn("KeyError", self.trip("T-0")["evaluation_error"]["S"])
        self.assertNotIn("latest_assessment", self.trip("T-0"))

    def test_success_clears_previous_error(self):
        self.store.put_trip(trip_to_item("T-1", itinerary(), WALL))
        evaluate_trips(self.store, None, WALL)
        self.assertIn("artifacts unavailable", self.trip()["evaluation_error"]["S"])
        self.assertNotIn("latest_assessment", self.trip())
        evaluate_trips(self.store, self.dist, WALL)
        self.assertNotIn("evaluation_error", self.trip())
        self.assertEqual(self.trip()["evaluation_count"], {"N": "2"})

    def test_evaluate_one_and_missing_trip(self):
        self.store.put_trip(trip_to_item("T-1", itinerary(), WALL))
        self.store.put_trip(trip_to_item("T-2", itinerary(), WALL))
        self.assertEqual(evaluate_one(self.store, "T-2", self.dist, WALL).assessed, 1)
        self.assertNotIn("latest_assessment", self.trip("T-1"))
        self.assertEqual(evaluate_one(self.store, "nope", self.dist, WALL).trips_seen, 0)


class ArtifactLoadingTests(unittest.TestCase):
    def test_load_from_s3_gzip(self):
        dist = make_distributions()
        raw = {"delay_quantiles.json": dist.q, "delay_increments.json": dist.inc,
               "train_runs.json": {"trains": dist.trains}}

        class FakeS3:
            def get_object(self, Bucket, Key):
                assert Bucket == "b" and Key.startswith("v2/")
                name = Key[3:-3]
                return {"Body": io.BytesIO(gzip.compress(json.dumps(raw[name]).encode()))}

        loaded = load_distributions_from_s3(FakeS3(), "b", "v2/")
        self.assertEqual(loaded.trains.keys(), dist.trains.keys())

    def test_cache_retries_after_failure(self):
        calls = []

        def loader():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("NoSuchKey")
            return "dist"

        c = CachedDistributions(loader)
        self.assertIsNone(c.get())
        self.assertIn("NoSuchKey", c.error)
        self.assertEqual(c.get(), "dist")
        self.assertEqual(c.get(), "dist")
        self.assertEqual(len(calls), 2)


class HandlerRoutingTests(unittest.TestCase):
    ENV = {"TRIPS_TABLE": "trips", "STATUS_TABLE": "status", "ALERTS_TABLE": "a", "ALERT_TOPIC_ARN": "arn:t"}

    def setUp(self):
        self._env = dict(os.environ)
        os.environ.update(self.ENV)
        self.db = FakeDynamo()
        handler_mod._clients.clear()
        handler_mod._clients["dynamodb"] = self.db
        handler_mod._artifacts = CachedDistributions(make_distributions)
        TripStore(self.db, "trips", "status").put_trip(trip_to_item("T-1", itinerary(), WALL))

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)
        handler_mod._clients.clear()
        handler_mod._artifacts = None

    def test_schedule_evaluates_all_and_sends_nothing(self):
        # No alert topic: decide only. Without this the test would build a real SNS client
        # whenever boto3 is installed locally (it is always present on Lambda).
        os.environ.pop("ALERT_TOPIC_ARN", None)
        out = handler_mod.handler({"source": "aws.events", "detail-type": "Scheduled Event"})
        self.assertEqual((out["trigger"], out["assessed"], out["artifacts_loaded"]), ("schedule", 1, True))
        self.assertNotIn("sns", handler_mod._clients)

    def test_disruption_injected_evaluates_that_trip(self):
        out = handler_mod.handler({"source": "raahi.simulator", "detail-type": "DisruptionInjected",
                                   "detail": {"trip_id": "T-1"}})
        self.assertEqual((out["trigger"], out["trips_seen"]), ("disruption_injected", 1))

    def test_missing_artifacts_reported_not_invented(self):
        handler_mod._artifacts = None
        os.environ.pop("ARTIFACTS_BUCKET", None)
        out = handler_mod.handler({"action": "evaluate"})
        self.assertFalse(out["artifacts_loaded"])
        self.assertIn("ARTIFACTS_BUCKET", out["artifacts_error"])
        self.assertEqual(out["errors"], 1)

    def test_unknown_action_rejected(self):
        with self.assertRaises(ValueError):
            handler_mod.handler({"action": "drop_tables"})


if __name__ == "__main__":
    unittest.main()
