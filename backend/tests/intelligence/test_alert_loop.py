"""Evaluator + alert tests against the in-memory DynamoDB fake: claim-then-publish idempotency,
publish failure and retry, alert history, and the handler's alert history route.

    python -m pytest backend/tests/intelligence/test_alert_loop.py
"""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from handlers import evaluate_trips as handler_mod  # noqa: E402
from raahi.intelligence.evaluator import apply_alert_policy, evaluate_trips  # noqa: E402
from raahi.intelligence.trip_store import StoredTrip, TripStore, sort_key_time, trip_to_item  # noqa: E402
from test_evaluator import (  # noqa: E402
    WALL, ConditionalCheckFailedException, FakeDynamo, itinerary, status,
)
from test_risk import make_distributions  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
CANDIDATES = [{"train_number": "N1", "train_name": "Next One", "departure": "2026-12-18T22:30:00+05:30",
               "arrival": "2026-12-19T03:00:00+05:30"},
              {"train_number": "N2", "train_name": "Next Two", "departure": "2026-12-18T23:10:00+05:30",
               "arrival": "2026-12-19T04:00:00+05:30"}]


class AlertFake(FakeDynamo):
    """Adds the FogAlerts table and the version-conditioned alert-state write."""
    KEYS = {**FakeDynamo.KEYS, "alerts": ("trip_id", "sent_at")}

    def __init__(self):
        super().__init__()
        self.tables["alerts"] = {}

    def query(self, TableName, KeyConditionExpression, ExpressionAttributeValues, **kw):
        if TableName == "alerts":
            items = [i for i in self.tables["alerts"].values()
                     if i["trip_id"]["S"] == ExpressionAttributeValues[":t"]["S"]]
            items.sort(key=lambda i: i["sent_at"]["S"], reverse=not kw.get("ScanIndexForward", True))
            return {"Items": items[:kw.get("Limit") or len(items)]}
        return super().query(TableName, KeyConditionExpression, ExpressionAttributeValues, **kw)

    def update_item(self, TableName, Key, UpdateExpression, ExpressionAttributeValues, ConditionExpression=None):
        if ConditionExpression and "alert_version" in ConditionExpression:
            item = self.tables[TableName].get(self._key(TableName, Key))
            v = int(ExpressionAttributeValues[":v"]["N"])
            have = int(item.get("alert_version", {"N": "0"})["N"]) if item else None
            ok = item is not None and have == v        # a missing attribute reads as version 0
            if not ok:
                raise ConditionalCheckFailedException("The conditional request failed")
            for part in UpdateExpression.replace("SET ", "").split(","):
                name, val = [x.strip() for x in part.split("=")]
                item[name] = ExpressionAttributeValues[val]
            return
        return super().update_item(TableName, Key, UpdateExpression, ExpressionAttributeValues, ConditionExpression)


class Publisher:
    def __init__(self, fail_times=0):
        self.sent, self.fail_times = [], fail_times

    def __call__(self, subject, message, attributes):
        if self.fail_times:
            self.fail_times -= 1
            raise RuntimeError("SNS unavailable")
        self.sent.append((subject, message, attributes))
        return f"mid-{len(self.sent)}"


class AlertLoopTests(unittest.TestCase):
    def setUp(self):
        self.db = AlertFake()
        self.store = TripStore(self.db, "trips", "status", "alerts")
        self.dist = make_distributions()

    def add_trip(self, trip_id="T-1", margin=40, candidates=CANDIDATES, delay=None, **kw):
        kw.setdefault("sim_clock", WALL)                       # simulated trip: reads simulated reports
        self.store.put_trip(trip_to_item(trip_id, itinerary(margin_min=margin), WALL,
                                         recovery_candidates=candidates, **kw))
        if delay is not None:
            self.store.put_status_event(status(delay))

    def trip(self, trip_id="T-1"):
        return self.db.tables["trips"][(trip_id, None)]

    def alerts(self, trip_id="T-1"):
        return self.store.alert_history(trip_id)

    def tick(self, pub, minutes=0, items=None):
        for item in self.db.tables["trips"].values():           # the simulator moves the sim clock
            if "sim_clock" in item:
                item["sim_clock"] = {"S": sort_key_time(WALL + timedelta(minutes=minutes))}
        return evaluate_trips(self.store, self.dist, WALL + timedelta(minutes=minutes), items=items, publish=pub)

    def test_sends_once_then_quiet_and_writes_history(self):
        self.add_trip(delay=45)                                # 40 min margin, 45 late: RED
        pub = Publisher()
        s1 = self.tick(pub)
        self.assertEqual(s1.alerts, {"sent": 1})
        self.assertEqual(self.tick(pub, 15).alerts, {"quiet": 1})
        self.assertEqual(len(pub.sent), 1)
        subject, message, attrs = pub.sent[0]
        self.assertIn("RAAHI RED", subject)
        self.assertIn("[SIMULATED]", message)
        self.assertIn("N1", message)
        self.assertEqual(attrs["kind"], "escalation")
        rows = self.alerts()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["delivery_status"], rows[0]["level"], rows[0]["message_id"]),
                         ("published", "RED", "mid-1"))
        self.assertTrue(rows[0]["is_simulated"])
        self.assertEqual([s["train_number"] for s in rows[0]["next_services"]], ["N1", "N2"])
        state = json.loads(self.trip()["alert_state"]["S"])
        self.assertEqual((state["last_level"], state["version"]), ("RED", 2))
        self.assertEqual(self.trip()["alert_version"]["N"], "2")

    def test_green_trip_sends_nothing_but_keeps_state(self):
        self.add_trip(margin=240, delay=0)
        pub = Publisher()
        self.assertEqual(self.tick(pub).alerts, {"quiet": 1})
        self.assertEqual((pub.sent, self.alerts()), ([], []))
        self.assertEqual(self.trip()["alert_version"]["N"], "1")

    def test_two_runs_on_same_version_send_once(self):
        """Schedule and DisruptionInjected read the same item: the second claim must lose."""
        self.add_trip(delay=45)
        stale_item = json.loads(json.dumps(self.trip()))
        pub = Publisher()
        trip = StoredTrip.from_item(stale_item)
        a = json.loads(json.dumps({"risk_label": "RED", "p_miss_typ": 0.9, "p_miss_pess": 0.95,
                                   "sample_count_n": 30, "fallback_level": "train_pair",
                                   "staleness_state": "fresh", "data_age_min": 5, "is_simulated": True,
                                   "quantiles": {}, "assumptions": {"reported_delay_min": 45,
                                   "buffer_profile": {"min": 15, "typical": 25, "max": 35}}}))
        now = WALL.isoformat()
        first = apply_alert_policy(self.store, trip, a, now, WALL, pub)
        second = apply_alert_policy(self.store, trip, a, now, WALL, pub)    # same stale read
        self.assertEqual((first, second), ("sent", "conflict"))
        self.assertEqual(len(pub.sent), 1)
        self.assertEqual(len(self.alerts()), 1)

    def test_publish_failure_keeps_state_retries_and_shows_in_feed(self):
        self.add_trip(delay=45)
        pub = Publisher(fail_times=1)
        self.assertEqual(self.tick(pub).alerts, {"failed": 1})
        rows = self.alerts()
        self.assertEqual((len(rows), rows[0]["delivery_status"]), (1, "failed"))
        self.assertIn("SNS unavailable", rows[0]["error"])
        state = json.loads(self.trip()["alert_state"]["S"])
        self.assertEqual((state["last_level"], state["alerted"]), ("GREEN", False))   # as before the attempt
        self.assertEqual(self.tick(pub, 1).alerts, {"sent": 1})                       # next tick retries
        self.assertEqual(len(pub.sent), 1)
        self.assertEqual([r["delivery_status"] for r in self.alerts()].count("published"), 1)

    def test_no_publisher_decides_but_does_not_consume_the_alert(self):
        self.add_trip(delay=45)
        self.assertEqual(self.tick(None).alerts, {"disabled": 1})
        self.assertNotIn("alert_state", self.trip())
        pub = Publisher()
        self.assertEqual(self.tick(pub).alerts, {"sent": 1})

    def test_escalation_sequence_over_ticks_and_all_clear(self):
        self.add_trip(margin=90, delay=0)
        pub, kinds = Publisher(), []
        for minutes, delay in [(0, 0), (15, 30), (30, 52), (45, 75), (60, 75), (75, 0), (90, 0), (105, 0)]:
            self.store.put_status_event(status(delay, minutes_ago=-minutes + 5))   # report "5 min ago" at tick time
            self.tick(pub, minutes)
        kinds = [(m[2]["kind"], m[2]["level"]) for m in pub.sent]
        self.assertEqual(kinds, [("escalation", "YELLOW"), ("escalation", "RED"), ("all_clear", "GREEN")])

    def test_missing_recovery_candidates_alert_says_unavailable(self):
        self.add_trip(delay=45, candidates=None)
        pub = Publisher()
        self.tick(pub)
        self.assertIn("Next services: none found (next services unavailable", pub.sent[0][1])

    def test_trip_without_alerts_table_still_assesses(self):
        db = AlertFake()
        store = TripStore(db, "trips", "status")               # no alerts table: Phase 2 behaviour
        store.put_trip(trip_to_item("T-1", itinerary(), WALL))
        s = evaluate_trips(store, self.dist, WALL, publish=Publisher())
        self.assertEqual((s.assessed, s.alerts), (1, {}))

    def test_alert_history_newest_first_and_limited(self):
        self.add_trip(delay=45)
        for n in range(3):
            self.store.put_alert("T-1", WALL + timedelta(minutes=n),
                                 {"level": "RED", "kind": "escalation", "subject": "s", "message": "m",
                                  "reason": "r", "next_services": [], "dedupe_key": f"k{n}", "is_simulated": False,
                                  "decision_deadline": None}, {"p_miss_pess": 0.5, "data_age_min": 5}, "published")
        rows = self.store.alert_history("T-1", limit=2)
        self.assertEqual([r["dedupe_key"] for r in rows], ["k2", "k1"])
        self.assertEqual((rows[0]["p_miss_pess"], rows[0]["data_age_min"]), (0.5, 5))


class HandlerAlertTests(unittest.TestCase):
    def setUp(self):
        self.db = AlertFake()
        self.old = (handler_mod._client, dict(handler_mod._clients))
        handler_mod._clients.clear()
        handler_mod._clients["dynamodb"] = self.db
        self.sns = []

        class SNS:
            def publish(inner, **kw):
                self.sns.append(kw)
                return {"MessageId": "m-1"}
        handler_mod._clients["sns"] = SNS()
        import os
        self.env = {k: os.environ.get(k) for k in ("TRIPS_TABLE", "STATUS_TABLE", "ALERTS_TABLE", "ALERT_TOPIC_ARN")}
        os.environ.update(TRIPS_TABLE="trips", STATUS_TABLE="status", ALERTS_TABLE="alerts", ALERT_TOPIC_ARN="arn:t")
        handler_mod._artifacts = type("A", (), {"get": lambda s: make_distributions(), "error": None,
                                                "_value": None})()

    def tearDown(self):
        import os
        for k, v in self.env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        handler_mod._clients.clear()
        handler_mod._clients.update(self.old[1])
        handler_mod._artifacts = None

    def test_manual_evaluate_publishes_through_sns_and_history_route_returns_it(self):
        store = TripStore(self.db, "trips", "status", "alerts")
        store.put_trip(trip_to_item("T-9", itinerary(margin_min=40), datetime.now(IST),
                                    recovery_candidates=CANDIDATES,
                                    sim_clock=WALL))
        store.put_status_event(status(45))
        out = handler_mod.handler({"action": "evaluate", "trip_id": "T-9"})
        self.assertEqual(out["alerts"], {"sent": 1})
        self.assertEqual(self.sns[0]["TopicArn"], "arn:t")
        self.assertTrue(self.sns[0]["Subject"].startswith("[SIMULATED] RAAHI RED"))
        self.assertEqual(self.sns[0]["MessageAttributes"]["kind"]["StringValue"], "escalation")
        resp = handler_mod.handler({"requestContext": {"http": {"method": "GET"}},
                                    "pathParameters": {"trip_id": "T-9"}})
        body = json.loads(resp["body"])
        self.assertEqual((resp["statusCode"], body["count"], body["alerts"][0]["level"]), (200, 1, "RED"))

    def test_history_route_for_unknown_trip_is_empty_not_error(self):
        resp = handler_mod.handler({"requestContext": {"http": {"method": "GET"}},
                                    "pathParameters": {"trip_id": "nope"}})
        self.assertEqual(json.loads(resp["body"]), {"trip_id": "nope", "count": 0, "alerts": []})


if __name__ == "__main__":
    unittest.main()
