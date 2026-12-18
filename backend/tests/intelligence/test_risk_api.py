"""Tests for POST /api/risk (raahi.intelligence.risk_api and its route in the evaluate_trips handler)."""

from __future__ import annotations

import base64
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from handlers import evaluate_trips as handler_mod  # noqa: E402
from raahi.intelligence.risk_api import risk_response  # noqa: E402
from test_risk import NOW, make_distributions  # noqa: E402

ARR = "2026-12-18T20:00:00+05:30"


def body(margin=40, delay=10, what_if=0, source="live", **extra):
    dep_min = 20 * 60 + margin
    b = {"transfer": {"station_code": "TTT", "arriving_train": "A1", "departing_train": "B9",
                      "scheduled_arrival": ARR,
                      "scheduled_departure": f"2026-12-18T{dep_min // 60:02d}:{dep_min % 60:02d}:00+05:30",
                      "transfer_type": "different_platform"},
         "status": {"delay_min": delay, "last_station": "SSS", "reported_at": NOW.isoformat(), "source": source},
         "what_if_delay_min": what_if}
    b.update(extra)
    return b


class RiskApiTests(unittest.TestCase):
    def setUp(self):
        self.dist = make_distributions()

    def call(self, b):
        return risk_response(b, self.dist, NOW)

    def test_returns_the_same_assessment_as_the_library(self):
        code, out = self.call(body())
        self.assertEqual(code, 200)
        r = out["risk"]
        self.assertEqual((r["fallback_level"], r["sample_count_n"]), ("train_pair_delay", 10))
        self.assertFalse(r["is_simulated"])
        self.assertFalse(r["scenario_applied"])
        self.assertEqual(out["inputs"]["status_source"], "live")
        self.assertIn("confidence", r)

    def test_what_if_raises_risk_and_is_labelled_simulated(self):
        _, base = self.call(body(margin=90, delay=0))
        _, more = self.call(body(margin=90, delay=0, what_if=60))
        self.assertGreater(more["risk"]["p_miss_typ"], base["risk"]["p_miss_typ"])
        self.assertTrue(more["risk"]["scenario_applied"])
        self.assertTrue(more["risk"]["is_simulated"])          # the slider is not real data
        self.assertEqual(more["inputs"]["what_if_delay_min"], 60)

    def test_simulated_status_is_labelled_and_no_status_is_allowed(self):
        _, sim = self.call(body(source="simulated"))
        self.assertTrue(sim["risk"]["is_simulated"])
        b = body()
        b["status"] = None
        code, out = self.call(b)
        self.assertEqual((code, out["inputs"]["status_source"]), (200, "none"))
        self.assertEqual(out["risk"]["staleness_state"], "silent")

    def test_explicit_errors(self):
        cases = [
            ({"transfer": None}, "MISSING_FIELD"),
            (body(**{"transfer": {**body()["transfer"], "scheduled_arrival": "2026-12-18T20:00:00"}}), "INVALID_TIME"),
            (body(**{"transfer": {**body()["transfer"], "scheduled_departure": ARR}}), "INVALID_TRANSFER"),
            (body(**{"transfer": {**body()["transfer"], "transfer_type": "teleport"}}), "INVALID_BUFFER"),
            (body(**{"transfer": {**body()["transfer"], "buffer_profile": {"min": 30, "typical": 20, "max": 40}}}),
             "INVALID_BUFFER"),
            (body(what_if=-5), "INVALID_NUMBER"),
            (body(what_if=10_000), "INVALID_NUMBER"),
            (body(what_if=True), "INVALID_NUMBER"),
            (body(source="rumour"), "INVALID_STATUS"),
            ([1, 2], "INVALID_JSON"),
        ]
        for b, code in cases:
            status, out = self.call(b)
            self.assertEqual((status, out["error"]), (400, code), b)

    def test_custom_buffer_profile_is_used(self):
        b = body()
        b["transfer"]["buffer_profile"] = {"min": 5, "typical": 10, "max": 15}
        b["transfer"].pop("transfer_type")
        _, out = self.call(b)
        self.assertEqual(out["inputs"]["buffer_profile"], {"min": 5, "typical": 10, "max": 15})

    def test_no_history_loaded_is_503(self):
        status, out = risk_response(body(), None, NOW)
        self.assertEqual((status, out["error"]), (503, "ARTIFACTS_UNAVAILABLE"))


class RiskRouteTests(unittest.TestCase):
    def setUp(self):
        handler_mod._artifacts = None
        self._orig = handler_mod._distributions
        handler_mod._distributions = lambda: make_distributions()

    def tearDown(self):
        handler_mod._distributions = self._orig

    def event(self, raw, b64=False):
        return {"requestContext": {"http": {"method": "POST", "path": "/api/risk"}},
                "body": base64.b64encode(raw.encode()).decode() if b64 else raw, "isBase64Encoded": b64}

    def test_post_route_plain_and_base64(self):
        for b64 in (False, True):
            out = handler_mod.handler(self.event(json.dumps(body()), b64))
            self.assertEqual(out["statusCode"], 200)
            self.assertEqual(out["headers"]["access-control-allow-origin"], "*")
            self.assertEqual(json.loads(out["body"])["risk"]["fallback_level"], "train_pair_delay")

    def test_bad_json_is_400_not_a_crash(self):
        out = handler_mod.handler(self.event("{not json"))
        self.assertEqual((out["statusCode"], json.loads(out["body"])["error"]), (400, "INVALID_JSON"))


if __name__ == "__main__":
    unittest.main()
