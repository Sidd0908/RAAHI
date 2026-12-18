"""Phase 5 failure tests (roadmap v3, section 9): what the alert loop does when AWS or the data fails.
In-memory fakes only; no AWS, no network.

    python -m pytest backend/tests/intelligence/test_failure_modes.py

Rules checked: one failing trip never stops the others; an email is never sent twice and never
reported as sent when it was not; missing or broken delay history gives a clear error, not a
guess; a failing live feed never blocks evaluation and never makes data look live or fresh.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import sys
import unittest
import urllib.error
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from handlers import evaluate_trips as handler_mod  # noqa: E402
from raahi.intelligence.evaluator import (  # noqa: E402
    CachedDistributions, evaluate_trips, load_distributions_from_s3,
)
from raahi.intelligence.live_feed import LiveFeedError, make_railradar_fetcher, poll_live  # noqa: E402
from raahi.intelligence.risk_api import risk_response  # noqa: E402
from raahi.intelligence.trip_store import TripStore, trip_to_item  # noqa: E402
from test_alert_loop import CANDIDATES, AlertFake, Publisher  # noqa: E402
from test_evaluator import WALL, itinerary, status  # noqa: E402
from test_risk import make_distributions  # noqa: E402


class ProvisionedThroughputExceededException(Exception):
    """Same class name as the boto3 client error for DynamoDB throttling."""


class FlakyDynamo(AlertFake):
    """AlertFake that fails chosen calls: fail[(method, table, trip_id or None)] = times."""

    def __init__(self):
        super().__init__()
        self.fail = {}

    def _maybe_fail(self, method, table, key_item):
        trip = (key_item or {}).get("trip_id", {}).get("S")
        for k in ((method, table, trip), (method, table, None)):
            if self.fail.get(k):
                self.fail[k] -= 1
                raise ProvisionedThroughputExceededException(f"throttled {method} {table}")

    def get_item(self, TableName, Key, ConsistentRead=False):
        self._maybe_fail("get_item", TableName, Key)
        return super().get_item(TableName, Key, ConsistentRead)

    def put_item(self, TableName, Item):
        self._maybe_fail("put_item", TableName, Item)
        return super().put_item(TableName, Item)

    def update_item(self, TableName, Key, UpdateExpression, ExpressionAttributeValues, ConditionExpression=None):
        kind = "update_state" if ConditionExpression and "alert_version" in ConditionExpression else "update_item"
        if "evaluation_error" in UpdateExpression and "SET evaluation_error" in UpdateExpression:
            kind = "write_error"
        self._maybe_fail(kind, TableName, Key)
        return super().update_item(TableName, Key, UpdateExpression, ExpressionAttributeValues, ConditionExpression)

    def query(self, TableName, KeyConditionExpression, ExpressionAttributeValues, **kw):
        self._maybe_fail("query", TableName, None)
        return super().query(TableName, KeyConditionExpression, ExpressionAttributeValues, **kw)


class LoopFailureTests(unittest.TestCase):
    def setUp(self):
        self.db = FlakyDynamo()
        self.store = TripStore(self.db, "trips", "status", "alerts")
        self.dist = make_distributions()
        for tid in ("T-1", "T-2"):
            self.store.put_trip(trip_to_item(tid, itinerary(margin_min=40), WALL, sim_clock=WALL,
                                             recovery_candidates=CANDIDATES))
        self.store.put_status_event(status(60))        # both trips: train A1, 60 min late -> alert

    def run_loop(self, pub, minutes=0):
        return evaluate_trips(self.store, self.dist, WALL + timedelta(minutes=minutes), publish=pub)

    def history(self, tid):
        return self.store.alert_history(tid)

    def test_throttled_assessment_write_skips_only_that_trip(self):
        self.db.fail[("update_item", "trips", "T-1")] = 1
        pub = Publisher()
        out = self.run_loop(pub)
        self.assertEqual((out.assessed, out.errors, out.error_trips), (1, 1, ["T-1"]))
        self.assertEqual(len(pub.sent), 1)                       # T-2 still alerted
        self.assertIn("ProvisionedThroughputExceeded", self.db.tables["trips"][("T-1", None)]["evaluation_error"]["S"])
        out = self.run_loop(pub, minutes=1)                      # next tick: T-1 catches up, T-2 quiet
        self.assertEqual((out.assessed, out.errors, len(pub.sent)), (2, 0, 2))

    def test_failing_error_write_does_not_stop_the_loop(self):
        self.db.fail[("query", "status", None)] = 1              # T-1's status read fails...
        self.db.fail[("write_error", "trips", "T-1")] = 1        # ...and so does recording the error
        out = self.run_loop(Publisher())
        self.assertEqual((out.assessed, out.errors), (1, 1))

    def test_failing_full_trip_read_falls_back_to_index_item(self):
        self.db.fail[("get_item", "trips", "T-1")] = 1
        out = self.run_loop(Publisher())
        self.assertEqual(out.trips_seen, 2)
        self.assertEqual(out.assessed + out.errors, 2)

    def test_trip_list_failure_raises_so_lambda_retries(self):
        self.db.fail[("query", "trips", None)] = 1               # cannot even list ACTIVE trips
        with self.assertRaises(ProvisionedThroughputExceededException):
            self.run_loop(Publisher())                           # an error, not a silent "0 trips"

    def test_alert_state_write_failure_sends_nothing_then_retries(self):
        self.db.fail[("update_state", "trips", "T-1")] = 1
        pub = Publisher()
        out = self.run_loop(pub)
        self.assertEqual(out.alerts, {"error": 1, "sent": 1})
        self.assertEqual([a[2]["trip_id"] for a in pub.sent], ["T-2"])
        self.run_loop(pub, minutes=1)
        self.assertEqual(sorted(a[2]["trip_id"] for a in pub.sent), ["T-1", "T-2"])   # once each

    def test_history_write_failure_after_send_is_still_sent_and_not_resent(self):
        self.db.fail[("put_item", "alerts", "T-1")] = 1
        pub = Publisher()
        out = self.run_loop(pub)
        self.assertEqual(out.alerts, {"sent": 2})               # the email did go out
        self.run_loop(pub, minutes=1)
        self.assertEqual(len(pub.sent), 2)                       # and is not sent again
        self.assertEqual(self.history("T-1"), [])                # the missing row is only logged

    def test_publish_failure_with_failed_rollback_is_reported_failed(self):
        pub = Publisher(fail_times=1)
        self.db.fail[("update_state", "trips", "T-1")] = 0
        orig = self.db.update_item
        calls = {"n": 0}

        def update(TableName, Key, UpdateExpression, ExpressionAttributeValues, ConditionExpression=None):
            if ConditionExpression and "alert_version" in ConditionExpression and Key["trip_id"]["S"] == "T-1":
                calls["n"] += 1
                if calls["n"] == 2:                              # 1 = claim, 2 = rollback
                    raise ProvisionedThroughputExceededException("throttled rollback")
            return orig(TableName, Key, UpdateExpression, ExpressionAttributeValues, ConditionExpression)

        self.db.update_item = update
        with self.assertLogs("raahi.intelligence.evaluator", "ERROR") as logs:
            out = evaluate_trips(self.store, self.dist, WALL, items=[self.db.tables["trips"][("T-1", None)]],
                                 publish=pub)
        self.assertEqual(out.alerts, {"failed": 1})
        self.assertTrue(any("rollback_failed" in m for m in logs.output))
        self.assertEqual(self.history("T-1")[0]["delivery_status"], "failed")   # visible in the app

    def test_malformed_status_row_is_an_error_for_that_trip_only(self):
        self.store.put_trip(trip_to_item("T-3", itinerary(train_a="B9", margin_min=40), WALL, sim_clock=WALL))
        bad = {"series_key": {"S": "B9#2026-12-18"}, "reported_at": {"S": "2026-12-18T18:00:00+05:30"},
               "source": {"S": "simulated"}}                    # no delay, no station
        self.db.put_item(TableName="status", Item=bad)
        out = self.run_loop(Publisher())
        self.assertEqual((out.assessed, out.error_trips), (2, ["T-3"]))


class ArtifactFailureTests(unittest.TestCase):
    def s3_with(self, body):
        class S3:
            def get_object(self, Bucket, Key):
                return {"Body": io.BytesIO(body)}
        return S3()

    def test_corrupt_or_truncated_artifacts_are_unavailable_not_guessed(self):
        good = gzip.compress(json.dumps({"x": 1}).encode())
        for body in (b"not gzip", good[:10], gzip.compress(b"{not json")):
            cache = CachedDistributions(lambda: load_distributions_from_s3(self.s3_with(body), "b", "v2/"))
            self.assertIsNone(cache.get())
            self.assertTrue(cache.error)

    def test_no_artifacts_means_no_assessment_and_no_alert(self):
        db = AlertFake()
        store = TripStore(db, "trips", "status", "alerts")
        store.put_trip(trip_to_item("T-1", itinerary(), WALL, sim_clock=WALL))
        store.put_status_event(status(90))
        pub = Publisher()
        out = evaluate_trips(store, None, WALL, publish=pub)
        self.assertEqual((out.assessed, out.errors, pub.sent), (0, 1, []))
        self.assertNotIn("latest_assessment", db.tables["trips"][("T-1", None)])

    def test_risk_endpoint_without_artifacts_is_503(self):
        body = {"transfer": {"station_code": "TTT", "arriving_train": "A1", "departing_train": "B1",
                             "scheduled_arrival": "2026-12-18T20:00:00+05:30",
                             "scheduled_departure": "2026-12-18T20:40:00+05:30"}}
        code, out = risk_response(body, None, WALL)
        self.assertEqual((code, out["error"]), (503, "ARTIFACTS_UNAVAILABLE"))


class LiveFeedFailureTests(unittest.TestCase):
    def setUp(self):
        self.db = FlakyDynamo()
        self.store = TripStore(self.db, "trips", "status", "alerts")
        self.store.put_trip(trip_to_item("R-1", itinerary(), WALL))          # real trip, no sim_clock

    def test_provider_failures_never_write_or_claim_live(self):
        def opener_for(exc):
            def opener(req, timeout):
                raise exc
            return opener
        errors = [urllib.error.HTTPError("u", 403, "Forbidden", {}, None),
                  urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None),
                  urllib.error.HTTPError("u", 500, "Server Error", {}, None),
                  TimeoutError("timed out"), urllib.error.URLError("no network")]
        for exc in errors:
            fetch = make_railradar_fetcher("KEY", opener=opener_for(exc))
            out = poll_live(self.store, fetch, WALL)
            self.assertEqual(out.written, 0)
            self.assertTrue(out.errors and "KEY" not in " ".join(out.errors))
        self.assertEqual(self.db.tables["status"], {})               # nothing stored, nothing "live"

    def test_storage_failure_in_feed_does_not_block_evaluation(self):
        env = dict(os.environ)
        os.environ.update({"TRIPS_TABLE": "trips", "STATUS_TABLE": "status", "ALERTS_TABLE": "alerts",
                           "RAILRADAR_KEY_PARAM": "/test/key"})
        os.environ.pop("ALERT_TOPIC_ARN", None)
        handler_mod._clients.clear()
        handler_mod._clients["dynamodb"] = self.db
        handler_mod._artifacts = CachedDistributions(make_distributions)
        handler_mod._live_fetcher_cache["fetch"] = lambda train, date: (_ for _ in ()).throw(LiveFeedError("x"))
        self.db.fail[("query", "trips", None)] = 1                    # the feed cannot list trips
        try:
            out = handler_mod.handler({"source": "aws.events", "detail-type": "Scheduled Event"})
        finally:
            os.environ.clear()
            os.environ.update(env)
            handler_mod._clients.clear()
            handler_mod._artifacts = None
            handler_mod._live_fetcher_cache.clear()
        self.assertIn("ProvisionedThroughputExceeded", out["live_feed"]["failed"])
        self.assertEqual((out["trips_seen"], out["assessed"]), (1, 1))  # evaluation still ran


if __name__ == "__main__":
    unittest.main()
