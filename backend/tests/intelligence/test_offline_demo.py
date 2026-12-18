"""The network-off rehearsal script runs end to end (needs data/raw and data/compiled; skipped without)."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
DATA = [ROOT / "data" / "compiled" / "delay_quantiles.json",
        ROOT / "data" / "raw" / "Indian-Railway-Network-and-Delays" / "train_routes_Sep2024.csv"]


@unittest.skipUnless(all(p.exists() for p in DATA), "local data files not present")
class OfflineDemoTests(unittest.TestCase):
    def test_all_scenarios_pass_with_network_blocked(self):
        out = subprocess.run([sys.executable, str(ROOT / "scripts" / "intelligence" / "offline_demo.py"),
                              "--travel-date", "2026-12-21"], capture_output=True, text=True, timeout=300)
        self.assertEqual(out.returncode, 0, out.stdout[-2000:] + out.stderr[-2000:])
        self.assertIn("Network blocked for this run", out.stdout)
        self.assertIn("A: OK, B: OK, C: OK, D: OK", out.stdout)
        self.assertIn("[SIMULATED] RAAHI: updates for train 13009 have stopped", out.stdout)   # scenario C
        self.assertIn("[SIMULATED] RAAHI all clear", out.stdout)                                 # scenario D
        emails = [line for line in out.stdout.splitlines() if line.strip()[:2] in {"1.", "2.", "3.", "4."}]
        self.assertTrue(emails and all("[SIMULATED]" in line for line in emails))


if __name__ == "__main__":
    unittest.main()
