"""Public-site safety: owner-only alert emails, and the web API's trip cap and expiry. In-memory fakes only.

    python -m pytest backend/tests/intelligence/test_public_site.py
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from handlers import api as api_mod  # noqa: E402
from handlers import evaluate_trips as handler_mod  # noqa: E402
from raahi.intelligence.evaluator import evaluate_trips  # noqa: E402
from raahi.intelligence.trip_store import IST, TripStore, trip_to_item  # noqa: E402
from test_alert_loop import CANDIDATES, AlertFake, Publisher  # noqa: E402
from test_evaluator import WALL, itinerary, status  # noqa: E402
from test_risk import make_distributions  # noqa: E402

OWNER = "owner@example.com"


class NamesFake(AlertFake):
    """AlertFake plus ExpressionAttributeNames on update_item ("ttl" is a DynamoDB reserved word)."""
    def update_item(self, TableName, Key, UpdateExpression, ExpressionAttributeValues,
                    ConditionExpression=None, ExpressionAttributeNames=None):
        for alias, name in (ExpressionAttributeNames or {}).items():
            UpdateExpression = UpdateExpression.replace(alias, name)
        return super().update_item(TableName, Key, UpdateExpression, ExpressionAttributeValues, ConditionExpression)


class OwnerOnlyEmailTests(unittest.TestCase):
    def setUp(self):
        self.db = AlertFake()
        self.store = TripStore(self.db, "trips", "status", "alerts")
        self.store.put_status_event(status(45))                     # RED for a 40 min margin

    def add(self, trip_id, email):
        self.store.put_trip(trip_to_item(trip_id, itinerary(margin_min=40), WALL, email=email,
                                         sim_clock=WALL, recovery_candidates=CANDIDATES))

    def test_only_the_owners_trip_is_emailed_others_stay_in_app(self):
        self.add("OWN", OWNER.upper())                               # case does not matter
        self.add("VISITOR", "stranger@example.com")
        self.add("NOMAIL", None)
        pub = Publisher()
        allowed = {OWNER}
        summary = evaluate_trips(self.store, make_distributions(), WALL, publish=pub,
                                 email_ok=lambda t: bool(t.email) and t.email.lower() in allowed)
        self.assertEqual(summary.alerts, {"sent": 1, "in_app": 2})
        self.assertEqual(len(pub.sent), 1)
        self.assertEqual(pub.sent[0][2]["trip_id"], "OWN")
        for trip_id in ("VISITOR", "NOMAIL"):
            rows = self.store.alert_history(trip_id)
            self.assertEqual([r["delivery_status"] for r in rows], ["in_app"], trip_id)
            self.assertTrue(rows[0]["subject"].startswith("[SIMULATED]"))
        # the in-app alert is not repeated on the next run
        again = evaluate_trips(self.store, make_distributions(), WALL, publish=pub,
                               email_ok=lambda t: bool(t.email) and t.email.lower() in allowed)
        self.assertEqual(again.alerts, {"quiet": 3})

    def test_without_allowlist_every_trip_is_emailed_as_before(self):
        self.add("VISITOR", "stranger@example.com")
        pub = Publisher()
        self.assertEqual(evaluate_trips(self.store, make_distributions(), WALL, publish=pub).alerts, {"sent": 1})

    def test_handler_reads_the_allowlist_from_the_environment(self):
        old = os.environ.get("ALERT_EMAIL_ALLOWLIST")
        try:
            os.environ["ALERT_EMAIL_ALLOWLIST"] = f" {OWNER} , second@example.com"
            ok = handler_mod._email_ok()
            Trip = type("T", (), {})
            t = Trip()
            for email, want in ((OWNER, True), ("Second@Example.com", True), ("x@example.com", False), (None, False)):
                t.email = email
                self.assertEqual(ok(t), want, email)
            os.environ["ALERT_EMAIL_ALLOWLIST"] = ""
            self.assertIsNone(handler_mod._email_ok())
        finally:
            os.environ.pop("ALERT_EMAIL_ALLOWLIST", None) if old is None else os.environ.__setitem__("ALERT_EMAIL_ALLOWLIST", old)


class WebApiWrapperTests(unittest.TestCase):
    def setUp(self):
        self.env = dict(os.environ)
        os.environ.update(TRIPS_TABLE="trips", MAX_ACTIVE_TRIPS="2", TRIP_TTL_HOURS="24")
        self.db = NamesFake()
        self.store = TripStore(self.db, "trips", "status", "alerts")
        api_mod._clients.clear()
        api_mod._clients["dynamodb"] = self.db
        self.calls = []

        def fake_api(event, context=None, *, service=None):
            self.calls.append(event)
            if event["requestContext"]["http"]["method"] == "POST":
                self.store.put_trip(trip_to_item("NEW-1", itinerary(), WALL, sim_clock=WALL))
                return {"statusCode": 201, "headers": {}, "body": json.dumps({"trip_id": "NEW-1"})}
            return {"statusCode": 200, "headers": {}, "body": "{}"}
        import raahi.api.lambda_handler as lh
        self._orig = lh.handler
        lh.handler = fake_api

    def tearDown(self):
        import raahi.api.lambda_handler as lh
        lh.handler = self._orig
        os.environ.clear()
        os.environ.update(self.env)
        api_mod._clients.clear()

    def event(self, method, path):
        return {"rawPath": path, "requestContext": {"http": {"method": method, "path": path}}}

    def test_new_trip_gets_a_ttl_and_other_routes_pass_through(self):
        resp = api_mod.handler(self.event("POST", "/api/trips"), service=object())
        self.assertEqual(resp["statusCode"], 201)
        ttl = int(self.db.tables["trips"][("NEW-1", None)]["ttl"]["N"])
        self.assertAlmostEqual(ttl - datetime.now(IST).timestamp(), 24 * 3600, delta=120)
        self.assertEqual(api_mod.handler(self.event("GET", "/api/health"), service=object())["statusCode"], 200)
        self.assertEqual(len(self.calls), 2)

    def test_trip_cap_returns_429_without_creating(self):
        for i in range(2):
            self.store.put_trip(trip_to_item(f"A-{i}", itinerary(), WALL, sim_clock=WALL))
        resp = api_mod.handler(self.event("POST", "/api/trips"), service=object())
        self.assertEqual(resp["statusCode"], 429)
        self.assertEqual(json.loads(resp["body"])["error"], "TOO_MANY_TRIPS")
        self.assertEqual(self.calls, [])
        # reading still works at the cap
        self.assertEqual(api_mod.handler(self.event("GET", "/api/trips/A-0"), service=object())["statusCode"], 200)

    def test_cap_fails_closed_when_the_count_cannot_be_read(self):
        class Broken:
            def query(self, **kw):
                raise RuntimeError("DynamoDB down")
        api_mod._clients["dynamodb"] = Broken()
        self.assertEqual(api_mod.handler(self.event("POST", "/api/trips"), service=object())["statusCode"], 429)


if __name__ == "__main__":
    unittest.main()
