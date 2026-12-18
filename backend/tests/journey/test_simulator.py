"""Unit tests for Person 2 four-mode disruption simulator."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.journey.simulator import (  # noqa: E402
    LocalEventDispatcher,
    SimulatorState,
    simulate_step,
)
from raahi.journey.time_utils import IST  # noqa: E402


class SimulatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.t0 = datetime(2026, 12, 19, 18, 0, tzinfo=IST)
        self.state = SimulatorState(
            trip_id="trip-1",
            series_key="13009#2026-12-18",
            route_stations=("HWH", "DHN", "LKO", "BE"),
            last_station="LKO",
            latest_delay_min=10,
            latest_reported_at=self.t0.isoformat(),
        )

    def test_normal_updates_gradual_increase_and_decrease(self) -> None:
        res1 = simulate_step(
            self.state, mode="normal", now=self.t0 + timedelta(minutes=5), drift_min=4
        )
        self.assertTrue(res1.emitted)
        assert res1.status_event is not None
        self.assertEqual(res1.status_event.delay_min, 14)
        self.assertEqual(res1.status_event.source, "simulated")
        self.assertEqual(res1.status_event.series_key, "13009#2026-12-18")
        self.assertEqual(res1.status_event.last_station, "LKO")

        res2 = simulate_step(
            self.state, mode="normal", now=self.t0 + timedelta(minutes=10), drift_min=-6
        )
        self.assertTrue(res2.emitted)
        assert res2.status_event is not None
        self.assertEqual(res2.status_event.delay_min, 8)
        # Compatible with Person 1 StatusEvent dataclass
        p1_evt = res2.status_event.to_intelligence_status_event()
        self.assertEqual(p1_evt.train, "13009")
        self.assertEqual(p1_evt.source, "simulated")

    def test_patchy_updates_have_silent_gaps(self) -> None:
        emitted_flags = []
        for idx in range(5):
            res = simulate_step(
                self.state,
                mode="patchy",
                now=self.t0 + timedelta(minutes=(idx + 1) * 10),
            )
            emitted_flags.append(res.emitted)
        self.assertEqual(emitted_flags, [True, False, False, True, False])

    def test_blackout_stops_updates_and_increases_data_age(self) -> None:
        res1 = simulate_step(
            self.state, mode="blackout", now=self.t0 + timedelta(minutes=25)
        )
        res2 = simulate_step(
            self.state, mode="blackout", now=self.t0 + timedelta(minutes=65)
        )
        self.assertFalse(res1.emitted)
        self.assertIsNone(res1.status_event)
        self.assertEqual(res1.data_age_min, 25.0)
        self.assertFalse(res2.emitted)
        self.assertEqual(res2.data_age_min, 65.0)

    def test_jump_adds_injected_delay_and_dispatches_disruption_event(self) -> None:
        dispatched = []
        dispatcher = LocalEventDispatcher()
        dispatcher.subscribe(dispatched.append)

        res = simulate_step(
            self.state,
            mode="jump",
            now=self.t0 + timedelta(minutes=12),
            injected_delay_min=50,
            dispatcher=dispatcher,
        )
        self.assertTrue(res.emitted)
        assert res.status_event is not None
        # Added on top of latest_delay_min (10 + 50 = 60)
        self.assertEqual(res.status_event.delay_min, 60)
        self.assertEqual(res.status_event.source, "simulated")
        self.assertIsNotNone(res.disruption_event)
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(dispatched[0].detail_type, "DisruptionInjected")
        self.assertEqual(dispatched[0].injected_delay_min, 50)
        eb_entry = dispatched[0].to_eventbridge_entry()
        self.assertEqual(eb_entry["DetailType"], "DisruptionInjected")

    def test_status_event_preserves_series_key_timestamps_and_blackout_history(self) -> None:
        res1 = simulate_step(
            self.state,
            mode="normal",
            now="2026-12-19T18:15:00+05:30",
            drift_min=5,
        )
        assert res1.status_event is not None
        self.assertEqual(res1.status_event.series_key, "13009#2026-12-18")
        self.assertTrue(res1.status_event.reported_at.endswith("+05:30"))
        self.assertTrue(res1.status_event.received_at.endswith("+05:30"))
        self.assertEqual(res1.status_event.source, "simulated")
        self.assertEqual(len(self.state.events), 1)

        # Blackout must not fabricate or append any StatusEvent to local state.
        res_blackout = simulate_step(
            self.state,
            mode="blackout",
            now="2026-12-19T18:55:00+05:30",
        )
        self.assertFalse(res_blackout.emitted)
        self.assertIsNone(res_blackout.status_event)
        self.assertEqual(len(self.state.events), 1)
        self.assertEqual(res_blackout.data_age_min, 40.0)


if __name__ == "__main__":
    unittest.main()
