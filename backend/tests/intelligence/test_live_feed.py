"""Live feed tests: response parsing, quota rules and failure behaviour, with no network.

    python -m pytest backend/tests/intelligence/test_live_feed.py
"""

from __future__ import annotations

import io
import json
import sys
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from raahi.intelligence.live_feed import (  # noqa: E402
    LiveFeedConfig, LiveFeedError, make_railradar_fetcher, parse_railradar_live, poll_live,
)
from raahi.intelligence.trip_store import TripStore, trip_to_item  # noqa: E402
from test_alert_loop import AlertFake  # noqa: E402
from test_evaluator import itinerary  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 18, 18, 0, tzinfo=IST)         # itinerary(): A arrives T at 20:00 the same day


def body(delay=12, prev="SSS", stamp="2026-12-18T17:50:00+05:30", **extra):
    data = {"delayMinutes": delay, "previousHalt": {"code": prev}, "lastUpdatedAt": stamp}
    data.update(extra)
    return {"data": data}


def trip_with_window(trip_id="T-1", train="A1", **kw):
    it = itinerary(train_a=train)
    it["leg_a"].update({"origin_travel_date": "2026-12-18", "scheduled_departure": "2026-12-18T08:00:00+05:30"})
    return trip_to_item(trip_id, it, NOW, **kw)


class ParseTests(unittest.TestCase):
    def test_maps_documented_fields(self):
        ev = parse_railradar_live(body(delay=12.4, prev="lko"), "A1", "2026-12-18", NOW)
        self.assertEqual((ev.series_key, ev.delay_min, ev.last_station, ev.source),
                         ("A1#2026-12-18", 12, "LKO", "live"))
        self.assertEqual(ev.reported_at, "2026-12-18T17:50:00+05:30")
        self.assertEqual(ev.received_at, "2026-12-18T18:00:00+05:30")

    def test_early_running_clamped_to_zero(self):
        self.assertEqual(parse_railradar_live(body(delay=-7), "A1", "2026-12-18", NOW).delay_min, 0)

    def test_utc_timestamp_converted_to_ist(self):
        ev = parse_railradar_live(body(stamp="2026-12-18T12:20:00Z"), "A1", "2026-12-18", NOW)
        self.assertEqual(ev.reported_at, "2026-12-18T17:50:00+05:30")

    def test_falls_back_to_current_location_code(self):
        b = {"data": {"delayMinutes": 3, "currentLocation": {"stationCode": "MMM"},
                      "lastUpdatedAt": "2026-12-18T17:55:00+05:30"}}
        self.assertEqual(parse_railradar_live(b, "A1", "2026-12-18", NOW).last_station, "MMM")

    def test_not_started_train_has_no_report(self):
        self.assertIsNone(parse_railradar_live(body(status="not-started"), "A1", "2026-12-18", NOW))
        self.assertIsNotNone(parse_railradar_live(body(status="running"), "A1", "2026-12-18", NOW))

    def test_other_run_of_the_same_train_is_ignored(self):
        self.assertIsNone(parse_railradar_live(body(startDate="2026-12-17"), "A1", "2026-12-18", NOW))
        self.assertIsNotNone(parse_railradar_live(body(startDate="2026-12-18"), "A1", "2026-12-18", NOW))

    def test_unusable_responses_return_none_never_guess(self):
        for bad in ({}, {"data": None}, {"data": {}}, body(delay=None), body(delay="12"), body(delay=True),
                    body(prev=None), body(stamp=None), body(stamp="not a time"),
                    body(stamp="2026-12-18T17:50:00"), "oops", None):
            self.assertIsNone(parse_railradar_live(bad, "A1", "2026-12-18", NOW), bad)


class FetcherTests(unittest.TestCase):
    def test_request_has_bearer_key_and_date_and_parses_json(self):
        seen = {}

        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def opener(req, timeout):
            seen.update(url=req.full_url, auth=req.get_header("Authorization"), timeout=timeout)
            return Resp(json.dumps(body()).encode())

        out = make_railradar_fetcher("SECRET", timeout_s=7, opener=opener)("13009", "2026-12-18")
        self.assertEqual(out["data"]["delayMinutes"], 12)
        self.assertEqual(seen["url"], "https://api.railradar.in/v1/trains/13009/live?date=2026-12-18")
        self.assertEqual((seen["auth"], seen["timeout"]), ("Bearer SECRET", 7))

    def test_errors_become_livefeederror_without_the_key(self):
        def http_error(req, timeout):
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many", {}, None)

        def net_error(req, timeout):
            raise urllib.error.URLError("boom SECRET")

        for opener in (http_error, net_error):
            with self.assertRaises(LiveFeedError) as cm:
                make_railradar_fetcher("SECRET", opener=opener)("13009", "2026-12-18")
            self.assertNotIn("SECRET", str(cm.exception))

    def test_non_json_body_becomes_livefeederror(self):
        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False

        with self.assertRaises(LiveFeedError):
            make_railradar_fetcher("k", opener=lambda req, timeout: Resp(b"not json"))("13009", "2026-12-18")


class PollTests(unittest.TestCase):
    def setUp(self):
        self.db = AlertFake()
        self.store = TripStore(self.db, "trips", "status", "alerts")
        self.calls = []

    def fetch(self, response=None, error=None):
        def f(train, date):
            self.calls.append((train, date))
            if error:
                raise LiveFeedError(error)
            return response if response is not None else body()
        return f

    def events(self, key="A1#2026-12-18"):
        return [i for i in self.db.tables["status"].values() if i["series_key"]["S"] == key]

    def test_writes_live_event_for_active_trip(self):
        self.store.put_trip(trip_with_window())
        s = poll_live(self.store, self.fetch(), NOW)
        self.assertEqual((s.polled, s.written, self.calls), (1, 1, [("A1", "2026-12-18")]))
        ev = self.events()[0]
        self.assertEqual((ev["source"]["S"], ev["delay_min"]["N"], ev["last_station"]["S"]), ("live", "12", "SSS"))
        self.assertIn("ttl", ev)
        # and the evaluator-facing read returns it
        self.assertEqual(self.store.latest_status("A1#2026-12-18", NOW).source, "live")

    def test_two_trips_on_one_train_share_one_request(self):
        self.store.put_trip(trip_with_window("T-1"))
        self.store.put_trip(trip_with_window("T-2"))
        s = poll_live(self.store, self.fetch(), NOW)
        self.assertEqual((len(self.calls), s.written), (1, 1))

    def test_simulated_trips_are_never_polled(self):
        self.store.put_trip(trip_with_window(sim_clock=NOW))
        s = poll_live(self.store, self.fetch(), NOW)
        self.assertEqual((self.calls, s.skipped), ([], {"simulated_trip": 1}))

    def test_outside_travel_window_is_not_polled(self):
        self.store.put_trip(trip_with_window())
        before = NOW.replace(hour=7)
        after = datetime(2026, 12, 18, 23, 5, tzinfo=IST)      # arrival 20:00 + 180 min = 23:00
        self.assertEqual(poll_live(self.store, self.fetch(), before).skipped, {"before_departure": 1})
        self.assertEqual(poll_live(self.store, self.fetch(), after).skipped, {"after_window": 1})
        self.assertEqual(self.calls, [])

    def test_recent_live_event_skips_request_until_interval_passes(self):
        self.store.put_trip(trip_with_window())
        poll_live(self.store, self.fetch(), NOW)
        s = poll_live(self.store, self.fetch(body(stamp="2026-12-18T18:03:00+05:30", delay=20)),
                      NOW + timedelta(minutes=5))
        self.assertEqual((s.polled, s.skipped), (0, {"fresh_enough": 1}))
        s = poll_live(self.store, self.fetch(body(stamp="2026-12-18T18:08:00+05:30", delay=20)),
                      NOW + timedelta(minutes=11))
        self.assertEqual((s.polled, s.written), (1, 1))
        self.assertEqual(len(self.events()), 2)

    def test_same_report_twice_is_not_stored_again(self):
        self.store.put_trip(trip_with_window())
        poll_live(self.store, self.fetch(), NOW)
        s = poll_live(self.store, self.fetch(), NOW + timedelta(minutes=15))    # provider has nothing new
        self.assertEqual((s.polled, s.written, s.skipped), (1, 0, {"no_new_report": 1}))
        self.assertEqual(len(self.events()), 1)

    def test_provider_failure_writes_nothing_and_reports_error(self):
        self.store.put_trip(trip_with_window())
        s = poll_live(self.store, self.fetch(error="HTTP 429 for train A1"), NOW)
        self.assertEqual((s.written, s.errors, self.events()), (0, ["HTTP 429 for train A1"], []))

    def test_unusable_response_writes_nothing(self):
        self.store.put_trip(trip_with_window())
        s = poll_live(self.store, self.fetch({"data": {"delayMinutes": 5}}), NOW)
        self.assertEqual((s.written, s.skipped), (0, {"unusable_response": 1}))

    def test_request_cap_protects_quota(self):
        for n in range(4):
            self.store.put_trip(trip_with_window(f"T-{n}", train=f"A{n}"))
        s = poll_live(self.store, self.fetch(), NOW, cfg=LiveFeedConfig(max_requests_per_run=2))
        self.assertEqual((s.polled, s.skipped.get("request_cap")), (2, 2))

    def test_malformed_trip_does_not_stop_the_feed(self):
        self.db.put_item("trips", {"trip_id": {"S": "bad"}, "status": {"S": "ACTIVE"}, "itinerary": {"S": "{}"}})
        self.store.put_trip(trip_with_window())
        s = poll_live(self.store, self.fetch(), NOW)
        self.assertEqual((s.written, len(s.errors)), (1, 1))


class HandlerKeyLookupTests(unittest.TestCase):
    def setUp(self):
        import os
        from handlers import evaluate_trips as h
        self.h, self.os = h, os
        self.saved = (dict(h._clients), dict(h._live_fetcher_cache), os.environ.get("RAILRADAR_KEY_PARAM"))
        h._clients.clear()
        h._live_fetcher_cache.clear()
        self.asked = []

        class SSM:
            def get_parameter(inner, Name, WithDecryption):
                self.asked.append(Name)
                if Name == "/b":
                    return {"Parameter": {"Value": "k"}}
                raise RuntimeError("ParameterNotFound")
        h._clients["ssm"] = SSM()

    def tearDown(self):
        h = self.h
        h._clients.clear(); h._clients.update(self.saved[0])
        h._live_fetcher_cache.clear(); h._live_fetcher_cache.update(self.saved[1])
        if self.saved[2] is None:
            self.os.environ.pop("RAILRADAR_KEY_PARAM", None)
        else:
            self.os.environ["RAILRADAR_KEY_PARAM"] = self.saved[2]

    def test_tries_names_in_order_and_uses_the_first_that_exists(self):
        self.os.environ["RAILRADAR_KEY_PARAM"] = "/a, /b"
        self.assertIsNotNone(self.h._live_fetcher())
        self.assertEqual(self.asked, ["/a", "/b"])
        self.h._live_fetcher()
        self.assertEqual(self.asked, ["/a", "/b"])           # cached per container

    def test_no_parameter_means_live_feed_off(self):
        self.os.environ["RAILRADAR_KEY_PARAM"] = "/x"
        self.assertIsNone(self.h._live_fetcher())
        self.assertEqual(self.h.run_live_feed(NOW, None), {"enabled": False})
        self.os.environ["RAILRADAR_KEY_PARAM"] = ""
        self.assertIsNone(self.h._live_fetcher())


if __name__ == "__main__":
    unittest.main()
