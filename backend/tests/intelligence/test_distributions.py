"""Tests for raahi.intelligence.distributions.

Builds a tiny observation table from the hand-written fixtures in test_delay_inspection.py,
then checks the artifacts and the fallback lookups. Run from the repository root:

    python -m pytest backend/tests/intelligence
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from raahi.intelligence.delay_ingestion import build_observations  # noqa: E402
from raahi.intelligence.distributions import (  # noqa: E402
    DelayDistributions, Histogram, build_distributions, delay_bucket, horizon_bucket,
)
from test_delay_inspection import DELAY_ROWS, write_dataset  # noqa: E402

# Train 11111 runs AAA -> BBB -> CCC on 2 dates (fixture). Add a third run and a second train into CCC.
MORE_ROWS = [
    "11111,2024-09-03,AAA,10:00 PM,10:10 PM,10.0,10:00 PM,10:10 PM,10.0",
    "11111,2024-09-03,BBB,11:30 PM,11:35 PM,5.0,11:35 PM,11:40 PM,5.0",
    "11111,2024-09-03,CCC,01:10 AM,01:40 AM,30.0,01:10 AM,01:40 AM,30.0",
    "44444,2024-09-01,BBB,09:00 AM,09:00 AM,0.0,09:00 AM,09:00 AM,0.0",
    "44444,2024-09-01,CCC,09:30 AM,09:45 AM,15.0,09:30 AM,09:45 AM,15.0",
]
TIMETABLE_44444 = (
    "1,44444,Short Exp,BBB,Bravo,0,09:00 AM,09:00 AM\r\n"
    "2,44444,Short Exp,CCC,Charlie,20,09:30 AM,09:30 AM\r\n"
)


class HelperTests(unittest.TestCase):
    def test_horizon_bucket(self):
        self.assertEqual(horizon_bucket(0), "0-30")
        self.assertEqual(horizon_bucket(29), "0-30")
        self.assertEqual(horizon_bucket(30), "30-60")
        self.assertEqual(horizon_bucket(239), "120-240")
        self.assertEqual(horizon_bucket(480), "480+")
        self.assertEqual(horizon_bucket(-5), "0-30")

    def test_delay_bucket(self):
        self.assertEqual([delay_bucket(x) for x in (0, 1, 15, 16, 30, 31, 60, 61, 120, 121, 999, -3)],
                         ["0", "1-15", "1-15", "16-30", "16-30", "31-60", "31-60", "61-120", "61-120",
                          "121+", "121+", "0"])

    def test_histogram(self):
        h = Histogram.from_values([5, -3, 0, 0, 10, 5, 5, 20, 1, 2])
        self.assertEqual(h.n, 10)
        self.assertEqual(h.values, (-3, 0, 1, 2, 5, 10, 20))
        self.assertEqual(h.quantile(0.5), 2)
        self.assertEqual(h.quantile(0.9), 10)
        self.assertEqual(h.quantile(1.0), 20)
        self.assertAlmostEqual(h.share_greater_than(5), 0.2)   # 10 and 20
        self.assertAlmostEqual(h.share_greater_than(-10), 1.0)
        self.assertAlmostEqual(h.share_greater_than(20), 0.0)
        self.assertIsNone(Histogram.from_values([]).share_greater_than(0))
        self.assertEqual(Histogram.from_json(h.to_json()), h)


class BuildAndLookupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        folder = Path(cls._tmp.name)
        write_dataset(folder, delay_rows=DELAY_ROWS + MORE_ROWS)
        with (folder / "train_routes_Sep2024.csv").open("a", encoding="utf-8", newline="") as fh:
            fh.write(TIMETABLE_44444)
        obs = folder / "obs.csv"
        build_observations(folder, obs)
        cls.compiled = folder / "compiled"
        cls.build = build_distributions(obs, cls.compiled, min_n=2)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def dist(self, min_n=None):
        return DelayDistributions.load(self.compiled, min_n=min_n)

    def test_build_counts(self):
        self.assertEqual(self.build["runs"], 4)
        self.assertEqual(self.build["rows_used"], 11)
        self.assertEqual(self.build["pairs"], 3 * 3 + 1)  # three 3-stop runs, one 2-stop run

    def test_delay_quantiles_levels(self):
        d = self.dist()
        look = d.delay_quantiles("11111", "CCC")
        self.assertEqual((look.level, look.n), ("train_station", 3))
        self.assertEqual(look.quantiles["p50"], 30)       # 15, 30, 780
        look = d.delay_quantiles("44444", "CCC")          # only 1 run of 44444 -> station level
        self.assertEqual((look.level, look.n), ("station", 4))
        look = d.delay_quantiles("99999", "AAA")
        self.assertEqual(look.level, "station")
        self.assertIsNone(self.dist(min_n=1000).delay_quantiles("11111", "CCC").level)

    def test_train_pair_increment(self):
        d = self.dist()
        look = d.increment_distribution("11111", "AAA", "CCC")
        self.assertEqual(look.level, "train_pair")
        self.assertEqual(sorted(Counter(dict(zip(look.histogram.values, look.histogram.counts))).elements()),
                         [15, 20, 780])                   # 15-0, 30-10, 780-0
        self.assertEqual(look.horizon_min, 1510 - 1320)
        self.assertAlmostEqual(look.p_exceed(15), 2 / 3)

    def test_fallback_chain(self):
        d = self.dist()
        # 44444 has one run (train_pair N=1 < 2); its 30-minute hop is the only pair in CCC|30-60,
        # so the lookup falls through to all pairs into CCC.
        look = d.increment_distribution("44444", "BBB", "CCC")
        self.assertEqual(look.tried[0], ("train_pair", "44444|BBB|CCC", 1))
        self.assertEqual(look.tried[1], ("station_horizon", "CCC|30-60", 1))
        self.assertEqual((look.level, look.key, look.n), ("station", "CCC", 7))

    def test_unknown_train_needs_horizon(self):
        d = self.dist()
        look = d.increment_distribution("99999", "XXX", "CCC")
        self.assertEqual(look.level, "station")            # no horizon -> skip horizon levels
        look = d.increment_distribution("99999", "XXX", "CCC", horizon_min=100)
        self.assertEqual(look.level, "station_horizon")
        self.assertEqual(look.key, "CCC|60-120")

    def test_degraded_when_no_level_has_enough_data(self):
        look = self.dist(min_n=1000).increment_distribution("11111", "AAA", "CCC")
        self.assertIsNone(look.level)
        self.assertIsNone(look.p_exceed(10))
        self.assertEqual([t[0] for t in look.tried],
                         ["train_pair", "station_horizon", "station", "zone_horizon", "all_horizon"])

    def test_delay_conditioned_train_pair(self):
        d = self.dist()
        # delays at AAA over the three runs: 0, 0, 10. Bucket "0" has two runs: increments 15 and 780.
        look = d.increment_distribution("11111", "AAA", "CCC", delay_at_from=0)
        self.assertEqual((look.level, look.key, look.n), ("train_pair_delay", "11111|AAA|CCC|0", 2))
        self.assertEqual(look.histogram.values, (15, 780))
        # Low delay (1-15): bucket has one run, so the train's own unconditioned runs come next.
        look = d.increment_distribution("11111", "AAA", "CCC", delay_at_from=10)
        self.assertEqual([t[:3] for t in look.tried[:2]],
                         [("train_pair_delay", "11111|AAA|CCC|1-15", 1), ("train_pair", "11111|AAA|CCC", 3)])
        self.assertEqual((look.level, look.n), ("train_pair", 3))

    def test_high_delay_order_puts_pooled_delay_levels_before_train_history(self):
        d = self.dist()
        look = d.increment_distribution("11111", "AAA", "CCC", delay_at_from=200)
        self.assertEqual([t[0] for t in look.tried[:4]],
                         ["train_pair_delay", "station_horizon_delay", "zone_horizon_delay", "train_pair"])
        self.assertEqual(look.level, "train_pair")   # no 121+ history in the fixture

    def test_delay_tables_sum_to_all_pairs(self):
        d = self.dist()
        for level in ("station_horizon_delay", "station_delay", "zone_horizon_delay", "all_horizon_delay"):
            self.assertEqual(sum(sum(h["counts"]) for h in d.inc[level].values()), self.build["pairs"])

    def test_reverse_direction_has_no_train_pair(self):
        self.assertIsNone(self.dist().train_pair_increments("11111", "CCC", "AAA"))


if __name__ == "__main__":
    unittest.main()
