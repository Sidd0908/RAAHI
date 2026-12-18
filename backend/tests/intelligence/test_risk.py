"""Tests for raahi.intelligence.risk.assess_transfer and its building blocks.

Distributions are built in memory from hand-checked numbers, so every expected P(miss)
below can be verified by counting. Run from the repository root:

    python -m pytest backend/tests/intelligence
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from raahi.intelligence.config import BUFFER_PROFILES, BufferProfile, RiskConfig  # noqa: E402
from raahi.intelligence.distributions import DelayDistributions, Histogram  # noqa: E402
from raahi.intelligence.risk import (  # noqa: E402
    StatusEvent, Transfer, assess_transfer, classify, staleness_penalty, staleness_state,
)

IST = timezone(timedelta(hours=5, minutes=30))
NOW = datetime(2026, 12, 18, 18, 0, tzinfo=IST)

# Train A1 runs SSS -> MMM -> TTT. Ten runs; delay at SSS is 0, so the SSS -> TTT increments
# are exactly the TTT delays: -5 is impossible from 0, so use a start delay of 5 on every run.
INCREMENTS = [-5, 0, 0, 2, 5, 8, 10, 15, 20, 40]          # sorted for hand counting
RUNS = {f"2024-09-{i + 1:02d}": [5, 5 + max(0, inc // 2), 5 + inc] for i, inc in enumerate(INCREMENTS)}


def make_distributions(min_n=5, pooled_station_values=None, extra_tables=None) -> DelayDistributions:
    pooled = Histogram.from_values(pooled_station_values or [])
    quantiles = {"meta": {"min_n": min_n}, "station_zone": {"SSS": "NR", "MMM": "NR", "TTT": "NR"},
                 "train_station": {}, "station": {}, "zone": {}, "all": {"n": 0}}
    increments = {"station_horizon": {}, "zone_horizon": {}, "all_horizon": {},
                  "station": {"TTT": pooled.to_json()} if pooled.n else {}}
    for level, table in (extra_tables or {}).items():
        increments[level] = {k: Histogram.from_values(v).to_json() for k, v in table.items()}
    trains = {"trains": {"A1": {"stations": ["SSS", "MMM", "TTT"], "sch_arr_min": [600, 660, 720],
                                "sch_dep_min": [600, 662, 720], "runs": RUNS}}}
    return DelayDistributions(quantiles, increments, trains)


def make_transfer(margin_min: int, profile: BufferProfile = BUFFER_PROFILES["different_platform"]) -> Transfer:
    arr = datetime(2026, 12, 18, 20, 0, tzinfo=IST)
    return Transfer("tr-1", "TTT", "A1", "B9", arr.isoformat(), (arr + timedelta(minutes=margin_min)).isoformat(),
                    profile)


def status(delay=0, station="SSS", minutes_ago=5, train="A1", source="live") -> StatusEvent:
    return StatusEvent(f"{train}#2026-12-18", delay, station, (NOW - timedelta(minutes=minutes_ago)).isoformat(),
                       source=source)


class BuildingBlockTests(unittest.TestCase):
    def test_staleness_states_at_boundaries(self):
        self.assertEqual(staleness_state(0), "fresh")
        self.assertEqual(staleness_state(10), "fresh")
        self.assertEqual(staleness_state(10.1), "aging")
        self.assertEqual(staleness_state(30), "aging")
        self.assertEqual(staleness_state(30.1), "stale")
        self.assertEqual(staleness_state(60), "stale")
        self.assertEqual(staleness_state(60.1), "silent")
        self.assertEqual(staleness_state(None), "silent")

    def test_staleness_penalty(self):
        self.assertEqual(staleness_penalty(5), 0)
        self.assertEqual(staleness_penalty(10), 0)
        self.assertAlmostEqual(staleness_penalty(40), 6.0)
        self.assertEqual(staleness_penalty(500), 20)
        self.assertEqual(staleness_penalty(None), 20)

    def test_classify_exact_thresholds(self):
        self.assertEqual(classify(0.0999, 0.0, 10, 10, "fresh")[0], "GREEN")
        self.assertEqual(classify(0.10, 0.0, 10, 10, "fresh")[0], "YELLOW")
        self.assertEqual(classify(0.30, 0.0, 10, 10, "fresh")[0], "ORANGE")
        self.assertEqual(classify(0.05, 0.30, 10, 10, "fresh")[0], "ORANGE")
        self.assertEqual(classify(0.60, 0.0, 10, 10, "fresh")[0], "RED")
        self.assertEqual(classify(0.0, 0.0, -0.5, 10, "fresh")[0], "RED")

    def test_classify_degraded(self):
        self.assertEqual(classify(None, None, None, -1, "fresh")[0], "RED")
        self.assertEqual(classify(None, None, None, 0, "fresh")[0], "ORANGE")
        self.assertEqual(classify(None, None, None, 9.9, "fresh")[0], "ORANGE")
        self.assertEqual(classify(None, None, None, 10, "fresh")[0], "YELLOW")
        self.assertEqual(classify(None, None, None, 20, "fresh")[0], "GREEN")
        self.assertIn("P(miss) unavailable", classify(None, None, None, 5, "fresh")[1][0])

    def test_buffer_profile_validation(self):
        with self.assertRaises(ValueError):
            BufferProfile(20, 10, 30)


class AssessTransferTests(unittest.TestCase):
    def setUp(self):
        self.dist = make_distributions()

    def test_fresh_small_delay_large_slack_is_green(self):
        # margin 120 - 0 delay; typical raw slack 95, pessimistic 85: nothing in history exceeds them
        r = assess_transfer(make_transfer(120), status(0), NOW, self.dist)
        self.assertEqual(r.risk_label, "GREEN")
        self.assertEqual((r.p_miss_typ, r.p_miss_pess), (0.0, 0.0))
        self.assertEqual((r.sample_count_n, r.fallback_level), (10, "train_pair"))
        self.assertEqual(r.staleness_state, "fresh")
        self.assertEqual(r.quantiles["increment_min"]["p50"], 5)
        self.assertEqual(r.slack_typ_min, 95 - 5)

    def test_p_miss_counts(self):
        # margin 50, delay 0 -> raw typical 25, raw pessimistic 15 (fresh, no penalty)
        r = assess_transfer(make_transfer(50), status(0), NOW, self.dist)
        self.assertAlmostEqual(r.p_miss_typ, 0.1)    # only 40 > 25
        self.assertAlmostEqual(r.p_miss_pess, 0.2)   # 20 and 40 > 15
        self.assertEqual(r.risk_label, "YELLOW")

    def test_zero_slack(self):
        # raw pessimistic slack exactly 0: increments greater than 0 -> 2,5,8,10,15,20,40
        r = assess_transfer(make_transfer(35), status(0), NOW, self.dist)
        self.assertAlmostEqual(r.p_miss_pess, 0.7)
        self.assertEqual(r.risk_label, "RED")

    def test_negative_slack_is_red(self):
        r = assess_transfer(make_transfer(30), status(30), NOW, self.dist)
        self.assertEqual(r.p_miss_pess, 1.0)
        self.assertEqual(r.risk_label, "RED")
        self.assertLess(r.slack_typ_min, 0)

    def test_very_large_slack(self):
        r = assess_transfer(make_transfer(10_000), status(0), NOW, self.dist)
        self.assertEqual((r.p_miss_typ, r.p_miss_pess, r.risk_label), (0.0, 0.0, "GREEN"))

    def test_staleness_penalty_moves_pessimistic_only(self):
        fresh = assess_transfer(make_transfer(60), status(0, minutes_ago=5), NOW, self.dist)
        stale = assess_transfer(make_transfer(60), status(0, minutes_ago=45), NOW, self.dist)
        self.assertEqual(stale.staleness_state, "stale")
        self.assertAlmostEqual(stale.data_age_min, 45)
        self.assertEqual(fresh.p_miss_typ, stale.p_miss_typ)
        self.assertGreater(stale.p_miss_pess, fresh.p_miss_pess)   # raw pess 25 -> 18
        self.assertEqual(stale.assumptions["staleness_penalty_min"], 7.0)

    def test_no_status_assumes_zero_at_origin_with_full_penalty(self):
        r = assess_transfer(make_transfer(120), None, NOW, self.dist)
        self.assertEqual(r.staleness_state, "silent")
        self.assertIsNone(r.data_age_min)
        self.assertEqual(r.assumptions["last_station"], "SSS")
        self.assertEqual(r.assumptions["staleness_penalty_min"], 20)
        self.assertTrue(any("No status" in x for x in r.reasons))

    def test_status_for_other_train_is_ignored(self):
        r = assess_transfer(make_transfer(120), status(90, train="Z9"), NOW, self.dist)
        self.assertEqual(r.assumptions["reported_delay_min"], 0)
        self.assertTrue(any("not A1" in x for x in r.reasons))

    def test_future_timestamp_clamped(self):
        r = assess_transfer(make_transfer(120), status(0, minutes_ago=-5), NOW, self.dist)
        self.assertEqual(r.data_age_min, 0)

    def test_report_at_transfer_station(self):
        r = assess_transfer(make_transfer(60), status(30, station="TTT"), NOW, self.dist)
        self.assertEqual(r.fallback_level, "reported_at_transfer")
        self.assertIsNone(r.sample_count_n)
        self.assertEqual((r.slack_typ_min, r.slack_pess_min), (5.0, -5.0))
        self.assertEqual((r.p_miss_typ, r.p_miss_pess), (0.0, 1.0))
        self.assertEqual(r.risk_label, "RED")

    def test_tiny_sample_degrades_without_inventing_probability(self):
        dist = make_distributions(min_n=50)
        r = assess_transfer(make_transfer(45), status(0), NOW, dist)
        self.assertIsNone(r.p_miss_typ)
        self.assertIsNone(r.p_miss_pess)
        self.assertEqual(r.sample_count_n, 0)
        self.assertEqual(r.risk_label, "YELLOW")      # pessimistic slack 45 - 35 = 10
        self.assertTrue(any("P(miss) unavailable" in x for x in r.reasons))
        self.assertEqual([t[0] for t in r.assumptions["fallback_tried"]],
                         ["train_pair_delay", "train_pair", "station_horizon_delay", "station_horizon",
                          "station_delay", "station", "zone_horizon_delay", "zone_horizon",
                          "all_horizon_delay", "all_horizon"])

    def test_pooled_fallback_is_reported(self):
        dist = make_distributions(min_n=50, pooled_station_values=list(range(60)))
        r = assess_transfer(make_transfer(120), status(0), NOW, dist)
        self.assertEqual((r.fallback_level, r.sample_count_n), ("station", 60))
        self.assertTrue(any("pooled history" in x for x in r.reasons))

    def test_reasons_match_numbers(self):
        r = assess_transfer(make_transfer(50), status(0), NOW, self.dist)
        text = " ".join(r.reasons)
        self.assertIn("10 observations at level train_pair", text)
        self.assertIn("20%", text)

    def test_simulated_and_scenario_labels(self):
        r = assess_transfer(make_transfer(120), status(0, source="simulated"), NOW, self.dist,
                            scenario_extra_delay_min=30)
        self.assertTrue(r.is_simulated)
        self.assertTrue(r.scenario_applied)
        self.assertEqual(r.assumptions["scenario_extra_delay_min"], 30)
        self.assertEqual(r.quantiles["arrival_delay_min"]["p50"], 0 + 30 + 5)

    def test_current_delay_selects_matching_history(self):
        # Very late trains in history gain much more delay; a 150-min-late report must use them.
        late_history = [0, 10, 20, 30, 40, 50, 60, 70, 80, 90]
        dist = make_distributions(extra_tables={"station_horizon_delay": {"TTT|120-240|121+": late_history}})
        on_time = assess_transfer(make_transfer(300), status(0), NOW, dist)
        late = assess_transfer(make_transfer(300), status(150), NOW, dist)
        self.assertEqual(on_time.fallback_level, "train_pair")   # no on-time pooled table, own runs used
        self.assertEqual((late.fallback_level, late.sample_count_n), ("station_horizon_delay", 10))
        self.assertEqual(late.assumptions["fallback_key"], "TTT|120-240|121+")
        # margin 300 - 150 = 150; raw pessimistic slack 115 > every value; raw typical 125 too
        self.assertEqual(late.p_miss_pess, 0.0)
        tight = assess_transfer(make_transfer(205), status(150), NOW, dist)   # raw pess 20 -> 30..90 exceed
        self.assertAlmostEqual(tight.p_miss_pess, 0.7)
        self.assertTrue(any("121+ min late" in x for x in tight.reasons))

    def test_naive_datetime_rejected(self):
        with self.assertRaises(ValueError):
            assess_transfer(make_transfer(60), status(0), datetime(2026, 12, 18, 18, 0), self.dist)

    def test_custom_config(self):
        cfg = RiskConfig(yellow_p_pess=0.25)
        r = assess_transfer(make_transfer(50), status(0), NOW, self.dist, cfg)   # p_pess 0.2
        self.assertEqual(r.risk_label, "GREEN")

    def test_to_dict_has_contract_fields(self):
        d = assess_transfer(make_transfer(60), status(0), NOW, self.dist).to_dict()
        for f in ("transfer_id", "data_age_min", "staleness_state", "slack_typ_min", "slack_pess_min",
                  "p_miss_typ", "p_miss_pess", "sample_count_n", "quantiles", "fallback_level", "risk_label",
                  "reasons", "assumptions", "scenario_applied", "is_simulated", "data_timestamp", "confidence"):
            self.assertIn(f, d)
        self.assertEqual(set(d["confidence"]), {"label", "text"})

    def test_confidence_label_follows_level_and_n(self):
        from raahi.intelligence.risk import confidence_label
        self.assertEqual(confidence_label("train_pair", 30)["label"], "strong")
        self.assertIn("30 past runs of this train", confidence_label("train_pair_delay", 30)["text"])
        self.assertEqual(confidence_label("train_pair", 8)["label"], "moderate")
        self.assertEqual(confidence_label("station_horizon_delay", 778)["label"], "moderate")
        self.assertIn("778 past trips of other trains", confidence_label("station_horizon_delay", 778)["text"])
        self.assertEqual(confidence_label("zone_horizon", 5000)["label"], "limited")
        self.assertEqual(confidence_label("all_horizon_delay", 9000)["label"], "limited")
        self.assertEqual(confidence_label(None, 0)["label"], "none")
        self.assertEqual(confidence_label("reported_at_transfer", None)["label"], "not_needed")


if __name__ == "__main__":
    unittest.main()
