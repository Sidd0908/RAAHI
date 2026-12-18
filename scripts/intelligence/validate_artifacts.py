"""Phase 5 check (roadmap v3: "validate quantiles, P(miss) and policy"): recompute the compiled delay
quantiles from the observation table with separate, simple code and compare every entry; check that
the alert policy document states the values the code uses; check the backtest's level ordering.

Usage (from the repository root; needs data/processed and data/compiled):

    python scripts/intelligence/validate_artifacts.py

Writes docs/reports/phase5_validation.md and exits 1 if any check fails. Standard library only.
"""

from __future__ import annotations

import csv
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from raahi.intelligence.config import DEFAULT_ALERT_CONFIG as A, DEFAULT_RISK_CONFIG as R  # noqa: E402

OBS = REPO_ROOT / "data" / "processed" / "delay_observations.csv"
COMPILED = REPO_ROOT / "data" / "compiled"
REPORT = REPO_ROOT / "docs" / "reports" / "phase5_validation.md"
LEVELS = (0.5, 0.8, 0.9, 0.95)


def nearest_rank(sorted_values: list[int], q: float) -> int:
    """Textbook nearest rank on a plain sorted list (independent of Histogram.quantile)."""
    return sorted_values[max(1, math.ceil(round(q * len(sorted_values), 6))) - 1]


def recompute_quantiles(path: Path) -> dict[str, dict[str, dict]]:
    groups: dict[str, dict[str, list[int]]] = {"train_station": defaultdict(list), "station": defaultdict(list),
                                               "zone": defaultdict(list), "all": defaultdict(list)}
    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            if row["station_known"] != "1" or row["on_route"] != "1":   # cleaning rules R6, R7
                continue
            d = int(row["delay_min"])
            groups["train_station"][f"{row['train']}|{row['station']}"].append(d)
            groups["station"][row["station"]].append(d)
            groups["zone"][row["zone"]].append(d)
            groups["all"][""].append(d)
    out = {}
    for level, g in groups.items():
        out[level] = {}
        for k, vals in g.items():
            vals.sort()
            out[level][k] = {"n": len(vals), **{f"p{round(q * 100)}": nearest_rank(vals, q) for q in LEVELS}}
    return out


def compare_quantiles(compiled: dict, fresh: dict) -> list[tuple[str, bool, str]]:
    rows = []
    for level in ("train_station", "station", "zone"):
        have, want = compiled[level], fresh[level]
        missing = set(want) ^ set(have)
        bad = [k for k in want if k in have and have[k] != want[k]]
        rows.append((f"Delay quantiles, level {level}: same keys and identical N, P50, P80, P90, P95",
                     not missing and not bad,
                     f"{len(want):,} keys recomputed; {len(missing)} key differences; {len(bad)} value differences"
                     + (f" (e.g. {bad[0]}: {have[bad[0]]} vs {want[bad[0]]})" if bad else "")))
    ok = compiled["all"] == fresh["all"][""]
    rows.append(("Delay quantiles, all stops", ok, f"compiled {compiled['all']} vs recomputed {fresh['all']['']}"))
    return rows


def policy_rows(doc: str) -> list[tuple[str, bool, str]]:
    def has(pattern: str) -> bool:
        return re.search(pattern, doc) is not None
    checks = [
        ("GREEN under the YELLOW cut-off", has(rf"GREEN \| Pessimistic P\(miss\) under {R.yellow_p_pess:.0%}")),
        ("ORANGE cut-offs (pessimistic and typical)",
         has(rf"ORANGE \| Pessimistic P\(miss\) {R.orange_p_pess:.0%}".replace("%", "") + r" to "
             + rf"{R.red_p_pess:.0%}, or typical P\(miss\) {R.orange_p_typ:.0%} or more")),
        ("RED cut-off and negative typical slack",
         has(rf"RED \| Pessimistic P\(miss\) {R.red_p_pess:.0%} or more, or typical slack below zero")),
        ("Cooldown", has(rf"cooldown_min = {A.cooldown_min:g}")),
        ("Lead time", has(rf"lead_time_min = {A.lead_time_min:g}")),
        ("Silent-feed window", has(rf"silent_after_min = {R.silent_after_min:g}`, `silent_notice_window_min = "
                                   rf"{A.silent_notice_window_min:g}")),
    ]
    return [(f"ALERT_POLICY.md states the code's value: {name}", ok, "found" if ok else "text differs from config.py")
            for name, ok in checks]


def backtest_rows(summary: dict) -> list[tuple[str, bool, str]]:
    rows = []
    for horizon, h in summary["by_horizon"].items():
        rates = [h["per_label"][lv]["observed_miss_rate"] for lv in ("GREEN", "YELLOW", "ORANGE", "RED")
                 if h["per_label"].get(lv, {}).get("cases")]
        ok = all(a < b for a, b in zip(rates, rates[1:]))
        rows.append((f"Backtest at {horizon} min: observed miss rate rises GREEN < YELLOW < ORANGE < RED", ok,
                     " < ".join(f"{100 * r:.1f}%" for r in rates)))
    return rows


def main() -> int:
    for p in (OBS, COMPILED / "delay_quantiles.json"):
        if not p.exists():
            print(f"missing {p}", file=sys.stderr)
            return 1
    compiled = json.loads((COMPILED / "delay_quantiles.json").read_text(encoding="utf-8"))
    rows = compare_quantiles(compiled, recompute_quantiles(OBS))
    rows += policy_rows((REPO_ROOT / "docs" / "ALERT_POLICY.md").read_text(encoding="utf-8"))
    bt = REPO_ROOT / "docs" / "reports" / "backtest_summary.json"
    if bt.exists():
        rows += backtest_rows(json.loads(bt.read_text(encoding="utf-8")))
    failed = [r for r in rows if not r[1]]
    lines = ["# Phase 5 validation: quantiles, P(miss) and alert policy", "",
             "Generated by `scripts/intelligence/validate_artifacts.py`. The delay quantiles are recomputed from "
             "`data/processed/delay_observations.csv` with separate code (plain sorted lists, textbook nearest rank) "
             "and compared entry by entry with the compiled artifact the AWS evaluator loads.", "",
             "| Result | Check | Detail |", "|---|---|---|"]
    lines += [f"| {'PASS' if ok else 'FAIL'} | {name} | {detail} |" for name, ok, detail in rows]
    lines += ["", "P(miss) itself is checked by unit tests on hand-built histograms "
              "(`backend/tests/intelligence/test_risk.py`: zero, negative and very large slack, empty and tiny "
              "samples, exact thresholds, staleness penalty) and against real outcomes by the backtest "
              "(`docs/reports/backtest.md`, Brier skill 41% at 120 min). Failure handling is covered by "
              "`backend/tests/intelligence/test_failure_modes.py`.", "",
              f"**{len(rows) - len(failed)} of {len(rows)} checks pass.**", ""]
    REPORT.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    print(f"wrote {REPORT.relative_to(REPO_ROOT)}: {len(rows) - len(failed)}/{len(rows)} pass")
    for name, ok, detail in failed:
        print("FAIL", name, detail)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
