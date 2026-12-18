"""Alert-policy tests: the 13-scenario matrix of roadmap v3 section 9, plus boundaries.

decide_alert is pure, so these tests need no AWS and no clock. Run from the repository root:

    python -m pytest backend/tests/intelligence/test_alert_policy.py
"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from raahi.intelligence.alert_policy import (  # noqa: E402
    AlertState, RecoveryPlan, build_message, decide_alert, expected_arrival, plan_recovery,
)
from raahi.intelligence.config import BUFFER_PROFILES, AlertConfig  # noqa: E402
from raahi.intelligence.risk import Transfer  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
T0 = datetime(2026, 12, 18, 19, 0, tzinfo=IST)           # base "now"
ARR = datetime(2026, 12, 18, 21, 0, tzinfo=IST)          # A scheduled at T
DEP = ARR + timedelta(minutes=78)                        # B scheduled
TRANSFER = Transfer("tr-1", "BE", "13009", "14205", ARR.isoformat(), DEP.isoformat(),
                    BUFFER_PROFILES["different_platform"])
NEXT = ({"train_number": "19408", "departure": (DEP + timedelta(minutes=100)).isoformat(),
         "arrival": (DEP + timedelta(minutes=500)).isoformat()},
        {"train_number": "14207", "departure": (DEP + timedelta(minutes=118)).isoformat(),
         "arrival": (DEP + timedelta(minutes=520)).isoformat()})


def assessment(level="GREEN", p_pess=0.02, p_typ=0.01, state="fresh", age=5.0, simulated=False, **kw):
    a = {"transfer_id": "tr-1", "risk_label": level, "p_miss_typ": p_typ, "p_miss_pess": p_pess,
         "sample_count_n": 778, "fallback_level": "station_horizon_delay", "staleness_state": state,
         "data_age_min": age, "slack_typ_min": 30, "slack_pess_min": 20, "is_simulated": simulated,
         "quantiles": {"arrival_delay_min": {"p50": 20, "p80": 60, "p90": 100}},
         "assumptions": {"buffer_profile": {"min": 15, "typical": 25, "max": 35}, "status_source": "live",
                         "staleness_penalty_min": 0.0, "reported_delay_min": 20}}
    a.update(kw)
    return a


def plan(deadline_in_min=None, now=T0, services=NEXT, note=""):
    deadline = (now + timedelta(minutes=deadline_in_min)).isoformat() if deadline_in_min is not None else None
    return RecoveryPlan(tuple(services), deadline, note)


def run(a, state, now, rp=None, cfg=AlertConfig()):
    return decide_alert("T-1", a, state, now, TRANSFER, rp or plan(), cfg)


class MatrixTests(unittest.TestCase):
    def test_1_fresh_small_delay_green_no_alert(self):
        d, s = run(assessment("GREEN"), AlertState(), T0)
        self.assertFalse(d.send)
        self.assertEqual((d.level, d.kind, s.version, s.last_level), ("GREEN", None, 1, "GREEN"))

    def test_2_growing_delay_one_alert_per_level_in_order(self):
        state, sent = AlertState(), []
        now = T0
        for level in ["GREEN", "YELLOW", "YELLOW", "ORANGE", "ORANGE", "RED", "RED"]:
            d, state = run(assessment(level), state, now)
            if d.send:
                sent.append(d.level)
            now += timedelta(minutes=15)
        self.assertEqual(sent, ["YELLOW", "ORANGE", "RED"])

    def test_3_stale_borderline_yellow_states_data_age(self):
        a = assessment("YELLOW", p_pess=0.15, state="stale", age=40.0)
        d, _ = run(a, AlertState(), T0)
        self.assertTrue(d.send)
        self.assertIn("40 min old (stale)", d.message)

    def test_4_silent_feed_within_window_notice_once(self):
        a = assessment("GREEN", state="silent", age=None, p_typ=None, p_pess=None)
        a["assumptions"]["status_source"] = "none"
        now = ARR - timedelta(minutes=60)                  # transfer in 60 min, inside the 90 min window
        d1, s1 = run(a, AlertState(), now)
        self.assertEqual((d1.send, d1.kind), (True, "silent_feed"))
        self.assertIn("Updates for train 13009 have stopped", d1.message)
        d2, s2 = run(a, s1, now + timedelta(minutes=15))
        self.assertFalse(d2.send)
        d3, _ = run(a, s2, now + timedelta(minutes=30))
        self.assertFalse(d3.send)

    def test_4b_silent_feed_outside_window_no_notice(self):
        a = assessment("GREEN", state="silent", age=None)
        d, _ = run(a, AlertState(), ARR - timedelta(minutes=120))
        self.assertFalse(d.send)

    def test_4c_silent_notice_rearms_after_feed_returns(self):
        a_silent = assessment("GREEN", state="silent", age=None)
        _, s = run(a_silent, AlertState(), ARR - timedelta(minutes=60))
        _, s = run(assessment("GREEN"), s, ARR - timedelta(minutes=45))
        self.assertFalse(s.silent_notice_sent)

    def test_5_same_state_twice_no_duplicate(self):
        a = assessment("ORANGE", p_pess=0.4)
        d1, s1 = run(a, AlertState(), T0)
        d2, _ = run(a, s1, T0 + timedelta(minutes=1))
        self.assertTrue(d1.send)
        self.assertFalse(d2.send)
        self.assertNotEqual(d1.dedupe_key, d2.dedupe_key)

    def test_6_two_greens_after_alert_give_one_all_clear_and_reset(self):
        _, s = run(assessment("ORANGE", p_pess=0.4), AlertState(), T0)
        d, s = run(assessment("GREEN"), s, T0 + timedelta(minutes=20))
        self.assertFalse(d.send)                           # first green
        d, s = run(assessment("GREEN"), s, T0 + timedelta(minutes=35))
        self.assertEqual((d.send, d.kind), (True, "all_clear"))
        self.assertIn("All clear", d.message)
        self.assertEqual((s.last_level, s.alerted, s.consecutive_green), ("GREEN", False, 0))
        d, _ = run(assessment("GREEN"), s, T0 + timedelta(minutes=50))
        self.assertFalse(d.send)                           # not repeated

    def test_6b_no_all_clear_without_earlier_alert(self):
        s = AlertState()
        for n in range(4):
            d, s = run(assessment("GREEN"), s, T0 + timedelta(minutes=15 * n))
            self.assertFalse(d.send)

    def test_6d_green_on_stale_data_is_not_all_clear(self):
        _, s = run(assessment("ORANGE", p_pess=0.4), AlertState(), T0)
        for n in range(1, 4):
            d, s = run(assessment("GREEN", state="stale", age=45.0), s, T0 + timedelta(minutes=15 * n))
            self.assertFalse(d.send)
        self.assertEqual(s.consecutive_green, 0)

    def test_6c_green_streak_broken_by_yellow(self):
        _, s = run(assessment("ORANGE", p_pess=0.4), AlertState(), T0)
        _, s = run(assessment("GREEN"), s, T0 + timedelta(minutes=20))
        _, s = run(assessment("YELLOW", p_pess=0.2), s, T0 + timedelta(minutes=35))
        d, _ = run(assessment("GREEN"), s, T0 + timedelta(minutes=50))
        self.assertFalse(d.send)                           # streak restarted at 1

    def test_7_escalation_inside_cooldown_still_sends(self):
        _, s = run(assessment("YELLOW", p_pess=0.2), AlertState(), T0)
        d, _ = run(assessment("RED", p_pess=0.7), s, T0 + timedelta(minutes=2))
        self.assertTrue(d.send)
        self.assertIn("cooldown", d.reason)

    def test_8_deadline_inside_lead_time_sends_immediately_with_time_left(self):
        _, s = run(assessment("ORANGE", p_pess=0.4), AlertState(), T0)
        now = T0 + timedelta(minutes=3)                     # inside cooldown, level unchanged
        d, s2 = run(assessment("ORANGE", p_pess=0.4), s, now, plan(deadline_in_min=12, now=now))
        self.assertEqual((d.send, d.kind), (True, "deadline"))
        self.assertIn("Decide in 12 min", d.message)
        self.assertIn("12 min left", d.message)
        d, _ = run(assessment("ORANGE", p_pess=0.4), s2, now + timedelta(minutes=15),
                   plan(deadline_in_min=0, now=now + timedelta(minutes=15)))
        self.assertFalse(d.send)                            # only once

    def test_8b_deadline_just_outside_lead_time_no_send(self):
        _, s = run(assessment("ORANGE", p_pess=0.4), AlertState(), T0)
        now = T0 + timedelta(minutes=30)
        d, _ = run(assessment("ORANGE", p_pess=0.4), s, now, plan(deadline_in_min=15, now=now))
        self.assertFalse(d.send)

    def test_8c_lead_time_not_for_green(self):
        d, _ = run(assessment("GREEN"), AlertState(), T0, plan(deadline_in_min=5))
        self.assertFalse(d.send)

    def test_9_negative_typical_slack_red_with_next_services(self):
        a = assessment("RED", p_pess=0.9, p_typ=0.8, slack_typ_min=-12, slack_pess_min=-22)
        d, _ = run(a, AlertState(), T0)
        self.assertTrue(d.send)
        self.assertIn("Switch now", d.message)
        self.assertIn("19408", d.message)
        self.assertEqual(len(d.next_services), 2)

    def test_10_no_next_service_says_so(self):
        d, _ = run(assessment("RED", p_pess=0.9), AlertState(), T0,
                   RecoveryPlan((), None, "no onward service found in the stored schedule"))
        self.assertTrue(d.send)
        self.assertIn("Next services: none found", d.message)
        self.assertIn("Decision deadline unavailable", d.message)
        self.assertEqual(d.next_services, [])

    def test_13_no_probability_slack_only_wording(self):
        a = assessment("ORANGE", p_pess=None, p_typ=None, slack_pess_min=5, fallback_level=None)
        d, _ = run(a, AlertState(), T0)
        self.assertTrue(d.send)
        self.assertIn("P(miss) unavailable, based on slack only", d.message)
        self.assertNotIn("Miss chance", d.message)


class MessageAndBoundaryTests(unittest.TestCase):
    def test_simulated_alert_is_labelled_everywhere(self):
        d, _ = run(assessment("ORANGE", p_pess=0.4, simulated=True), AlertState(), T0)
        self.assertTrue(d.subject.startswith("[SIMULATED]"))
        self.assertTrue(d.message.startswith("[SIMULATED]"))
        self.assertTrue(d.is_simulated)

    def test_message_contents_roadmap_2_5(self):
        d, _ = run(assessment("ORANGE", p_pess=0.4, p_typ=0.25), AlertState(), T0, plan(deadline_in_min=90))
        for needle in ("40% pessimistic", "25% typical", "N=778", "station_horizon_delay", "5 min old",
                       "source live", "Next from BE", "19408", "Decide by", "15/25/35", "does not book"):
            self.assertIn(needle, d.message)

    def test_reported_at_transfer_wording_has_no_n_none(self):
        _, s = run(assessment("ORANGE", p_pess=0.4), AlertState(), T0)
        a = assessment("GREEN", p_pess=0.0, p_typ=0.0, fallback_level="reported_at_transfer", sample_count_n=None)
        _, s = run(a, s, T0 + timedelta(minutes=20))
        d, _ = run(a, s, T0 + timedelta(minutes=35))
        self.assertEqual(d.kind, "all_clear")
        self.assertNotIn("N=None", d.message)
        self.assertIn("already reported at BE", d.message)

    def test_lower_level_after_alert_does_not_send(self):
        _, s = run(assessment("RED", p_pess=0.8), AlertState(), T0)
        d, _ = run(assessment("YELLOW", p_pess=0.2), s, T0 + timedelta(minutes=30))
        self.assertFalse(d.send)
        self.assertIn("only escalate", d.reason)

    def test_version_increments_every_evaluation(self):
        s = AlertState()
        for n in range(3):
            _, s = run(assessment("GREEN"), s, T0 + timedelta(minutes=n))
        self.assertEqual(s.version, 3)

    def test_state_round_trip_ignores_unknown_keys(self):
        s = AlertState.from_dict({"last_level": "RED", "version": 4, "future_field": 1})
        self.assertEqual((s.last_level, s.version), ("RED", 4))
        self.assertEqual(AlertState.from_dict(s.to_dict()), s)
        self.assertEqual(AlertState.from_dict(None), AlertState())

    def test_cooldown_applies_to_silent_notice(self):
        _, s = run(assessment("YELLOW", p_pess=0.2), AlertState(), ARR - timedelta(minutes=61))
        d, _ = run(assessment("YELLOW", p_pess=0.2, state="silent", age=None), s, ARR - timedelta(minutes=58))
        self.assertFalse(d.send)
        self.assertIn("cooldown", d.reason)


class RecoveryPlanTests(unittest.TestCase):
    def test_none_candidates_means_unavailable(self):
        rp = plan_recovery(None, ARR, 15)
        self.assertEqual((rp.next_services, rp.decision_deadline), ((), None))
        self.assertIn("unavailable", rp.note)

    def test_filters_by_buffer_sorts_and_limits(self):
        cands = [{"train_number": "L", "departure": (ARR + timedelta(minutes=300)).isoformat(), "arrival": "x"},
                 {"train_number": "TOO_SOON", "departure": (ARR + timedelta(minutes=10)).isoformat(), "arrival": "x"},
                 {"train_number": "S", "departure": (ARR + timedelta(minutes=90)).isoformat(), "arrival": "x"},
                 {"train_number": "M", "departure": (ARR + timedelta(minutes=120)).isoformat(), "arrival": "x"}]
        rp = plan_recovery(cands, ARR, 15)
        self.assertEqual([s["train_number"] for s in rp.next_services], ["S", "M"])
        self.assertEqual(rp.decision_deadline, (ARR + timedelta(minutes=75)).isoformat())

    def test_boundary_exactly_at_buffer_is_feasible(self):
        c = [{"train_number": "E", "departure": (ARR + timedelta(minutes=15)).isoformat(), "arrival": "x"}]
        self.assertEqual(len(plan_recovery(c, ARR, 15).next_services), 1)

    def test_empty_after_filter_has_note(self):
        rp = plan_recovery([], ARR, 15)
        self.assertEqual(rp.next_services, ())
        self.assertIn("no onward service", rp.note)

    def test_same_time_twins_share_one_slot(self):
        dep, arr = (ARR + timedelta(minutes=90)).isoformat(), (ARR + timedelta(minutes=500)).isoformat()
        cands = [{"train_number": "20940", "departure": dep, "arrival": arr},
                 {"train_number": "19408", "departure": dep, "arrival": arr},
                 {"train_number": "14207", "departure": (ARR + timedelta(minutes=108)).isoformat(),
                  "arrival": (ARR + timedelta(minutes=520)).isoformat()}]
        rp = plan_recovery(cands, ARR, 15)
        self.assertEqual([s["train_number"] for s in rp.next_services], ["19408", "14207"])
        self.assertEqual(rp.next_services[0]["same_times_as"], ["20940"])
        self.assertNotIn("same_times_as", cands[1])          # input candidates are not modified
        _, msg = build_message("escalation", assessment("ORANGE", p_pess=0.4), TRANSFER, rp, T0, None, False)
        self.assertIn("19408 dep", msg)
        self.assertIn("(or 20940, same times on a different running day; check which runs on your date)", msg)
        self.assertIn("14207 dep", msg)

    def test_message_shows_expected_arrival_only_with_status(self):
        _, msg = build_message("escalation", assessment("ORANGE", p_pess=0.4), TRANSFER, plan(), T0, None, False)
        self.assertIn(f"arrives BE {ARR:%d %b %H:%M} (scheduled), expected about "
                      f"{ARR + timedelta(minutes=20):%d %b %H:%M} (20 min late);", msg)
        _, msg = build_message("silent_feed", assessment("YELLOW", state="silent", age=None), TRANSFER, plan(),
                               T0, None, False)
        self.assertIn("(scheduled); train 14205", msg)
        self.assertNotIn("expected about", msg)
        on_time = assessment(quantiles={"arrival_delay_min": {"p50": 0}})
        _, msg = build_message("all_clear", on_time, TRANSFER, plan(), T0, None, False)
        self.assertNotIn("expected about", msg)

    def test_message_includes_confidence_line(self):
        a = assessment("ORANGE", p_pess=0.4, confidence={"label": "moderate", "text": "Based on 778 past trips."})
        _, msg = build_message("escalation", a, TRANSFER, plan(), T0, None, False)
        self.assertIn("Confidence: Based on 778 past trips.", msg)
        _, msg = build_message("escalation", assessment("ORANGE", p_pess=0.4), TRANSFER, plan(), T0, None, False)
        self.assertNotIn("Confidence:", msg)                  # no label stored: nothing invented

    def test_expected_arrival_uses_median_then_reported_delay(self):
        self.assertEqual(expected_arrival(TRANSFER, assessment()), ARR + timedelta(minutes=20))
        a = assessment(quantiles={}, assumptions={"reported_delay_min": 30, "scenario_extra_delay_min": 5})
        self.assertEqual(expected_arrival(TRANSFER, a), ARR + timedelta(minutes=35))


if __name__ == "__main__":
    unittest.main()
