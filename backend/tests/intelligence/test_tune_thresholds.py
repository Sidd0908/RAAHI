"""Unit test for the level re-labelling in scripts/intelligence/tune_thresholds.py (no data files needed)."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "scripts" / "intelligence"))
_spec = importlib.util.spec_from_file_location("tune_thresholds", ROOT / "scripts" / "intelligence" / "tune_thresholds.py")
tt = importlib.util.module_from_spec(_spec)
sys.modules["tune_thresholds"] = tt
_spec.loader.exec_module(tt)


class ScoreTests(unittest.TestCase):
    def test_levels_follow_the_cut_offs(self):
        rows = [{"p_pess": 0.02, "p_typ": 0.0, "slack_typ": 30, "missed": False},   # GREEN
                {"p_pess": 0.12, "p_typ": 0.05, "slack_typ": 20, "missed": False},  # YELLOW
                {"p_pess": 0.35, "p_typ": 0.10, "slack_typ": 10, "missed": True},   # ORANGE
                {"p_pess": 0.80, "p_typ": 0.60, "slack_typ": 5, "missed": True}]    # RED
        s = tt.score(rows, (0.10, 0.30, 0.30, 0.60))
        self.assertEqual([s["levels"][lv]["share"] for lv in tt.LEVELS], [0.25] * 4)
        self.assertEqual(s["misses_warned_orange_plus"], 1.0)
        self.assertEqual(s["missed_while_green"], 0.0)
        self.assertEqual(s["any_alert_share"], 0.75)
        quiet = tt.score(rows, (0.20, 0.50, 0.50, 0.90))
        self.assertEqual(quiet["levels"]["RED"]["share"], 0.0)     # 80% is ORANGE under a 90% RED cut-off
        self.assertEqual(quiet["levels"]["YELLOW"]["share"], 0.25)


if __name__ == "__main__":
    unittest.main()
