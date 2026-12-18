"""Unit tests for the backtest helpers in scripts/intelligence/run_backtest.py (no data files needed)."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location("run_backtest", ROOT / "scripts" / "intelligence" / "run_backtest.py")
bt = importlib.util.module_from_spec(_spec)
sys.modules["run_backtest"] = bt          # dataclasses need the module registered
_spec.loader.exec_module(bt)
Stop = bt.Stop


def run(*stops):
    return [Stop(i + 1, st, arr, dep, d) for i, (st, arr, dep, d) in enumerate(stops)]


class BacktestHelperTests(unittest.TestCase):
    def test_status_is_last_stop_left_before_the_horizon(self):
        stops = run(("O", 0, 0, 0), ("P", 60, 62, 5), ("Q", 150, 152, 20), ("T", 240, 245, 30))
        self.assertEqual(bt.status_before(stops, 3, 120).station, "P")    # Q leaves 88 min before T: too late
        self.assertEqual(bt.status_before(stops, 3, 60).station, "Q")
        self.assertIsNone(bt.status_before(stops, 3, 300))                 # nothing that early

    def test_cases_need_gap_in_window_different_trains_and_a_real_arrival(self):
        runs = {("A", "2024-09-25"): run(("O", 0, 0, 0), ("T", 600, 605, 10)),
                ("B", "2024-09-25"): run(("T", 640, 650, 0), ("D", 800, 800, 0)),       # gap 50: kept
                ("C", "2024-09-25"): run(("T", 800, 810, 0), ("D", 900, 900, 0)),       # gap 210: too far
                ("E", "2024-09-25"): run(("X", 0, 0, 0), ("T", 610, 615, 0))}           # ends at T: can be A, never B
        cases = bt.build_cases(runs, 1.0)
        self.assertEqual({(c["a"], c["b"]) for c in cases}, {("A", "B"), ("E", "B")})
        c = next(c for c in cases if c["a"] == "A")
        self.assertEqual((c["sched_dep"] - c["sched_arr"]).total_seconds() / 60, 50)
        self.assertEqual(c["b_actual_dep"], c["sched_dep"])                   # B left on time

    def test_sampling_is_deterministic(self):
        keys = [f"k{i}" for i in range(2000)]
        first = [k for k in keys if bt._keep(k, 0.1)]
        self.assertEqual(first, [k for k in keys if bt._keep(k, 0.1)])
        self.assertTrue(100 < len(first) < 300)

    def test_calibration_and_brier(self):
        res = [{"p": 0.0, "missed": False}, {"p": 0.02, "missed": True},
               {"p": 0.9, "missed": True}, {"p": 0.8, "missed": False}]
        cal = bt.calibration(res, "p")
        self.assertEqual([(r["cases"], r["observed"]) for r in cal], [(2, 0.5), (2, 0.5)])
        self.assertAlmostEqual(bt.brier(res, "p"), (0 + 0.98 ** 2 + 0.1 ** 2 + 0.8 ** 2) / 4)
        self.assertIsNone(bt.brier([{"p": None, "missed": True}], "p"))


if __name__ == "__main__":
    unittest.main()
