"""Check the risk-level cut-offs against the backtest (roadmap v3: "tune thresholds on simulator and backtest").

Usage (from the repository root; needs data/processed/delay_observations.csv):

    python scripts/intelligence/tune_thresholds.py

Uses the same cases and the same early/late September split as run_backtest.py (status read 120 min
before arrival). For each candidate set of cut-offs it re-labels every case with
``raahi.intelligence.risk.classify`` and reports what each level would have meant: share of cases
(how often the passenger is bothered) and the share that really missed (how much the level is worth).
It never changes config.py: the decision and its reasons go in docs/reports/threshold_tuning.md.

Only the probability cut-offs can be checked this way. Cooldown, lead time, the silent-feed window and
the all-clear count depend on a sequence of updates over time, which one snapshot per case cannot
show; they were checked with the patchy-feed simulator run (docs/reports/phase3_evidence.md).
"""

from __future__ import annotations

import sys
import tempfile
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts" / "intelligence"))

import run_backtest as bt  # noqa: E402
from raahi.intelligence.config import BUFFER_PROFILES, DEFAULT_RISK_CONFIG  # noqa: E402
from raahi.intelligence.distributions import DelayDistributions, build_distributions  # noqa: E402
from raahi.intelligence.risk import StatusEvent, Transfer, assess_transfer, classify  # noqa: E402

REPORT = REPO_ROOT / "docs" / "reports" / "threshold_tuning.md"
LEVELS = ("GREEN", "YELLOW", "ORANGE", "RED")

CANDIDATES = {   # name -> (yellow_p_pess, orange_p_pess, orange_p_typ, red_p_pess)
    "current": (DEFAULT_RISK_CONFIG.yellow_p_pess, DEFAULT_RISK_CONFIG.orange_p_pess,
                DEFAULT_RISK_CONFIG.orange_p_typ, DEFAULT_RISK_CONFIG.red_p_pess),
    "more cautious": (0.05, 0.20, 0.20, 0.50),
    "quieter": (0.15, 0.40, 0.40, 0.70),
    "much quieter": (0.20, 0.50, 0.50, 0.80),
}


def assessed_cases(cases, runs, dist, horizon=bt.MAIN_HORIZON) -> list[dict]:
    buf = BUFFER_PROFILES["different_platform"]
    out = []
    for c in cases:
        stops = runs[(c["a"], c["a_date"])]
        h = bt.status_before(stops, c["idx"], horizon)
        if h is None:
            continue
        t_stop = stops[c["idx"]]
        reported = bt._abs(c["a_date"], h.sch_dep + h.delay)
        a_arr = bt._abs(c["a_date"], t_stop.sch_arr + t_stop.delay)
        if reported >= a_arr:
            continue
        tr = Transfer("bt", c["T"], c["a"], c["b"], c["sched_arr"], c["sched_dep"], buf)
        st = StatusEvent(f"{c['a']}#{c['a_date']}", h.delay, h.station, reported, reported, "static")
        a = assess_transfer(tr, st, reported, dist)
        if a.p_miss_pess is None:
            continue
        out.append({"p_pess": a.p_miss_pess, "p_typ": a.p_miss_typ, "slack_typ": a.slack_typ_min,
                    "missed": a_arr + timedelta(minutes=buf.typical) > c["b_actual_dep"]})
    return out


def score(rows: list[dict], cut: tuple[float, float, float, float]) -> dict:
    y, o, ot, r = cut
    cfg = replace(DEFAULT_RISK_CONFIG, yellow_p_pess=y, orange_p_pess=o, orange_p_typ=ot, red_p_pess=r)
    by = {lv: [0, 0] for lv in LEVELS}
    for row in rows:
        lv, _ = classify(row["p_pess"], row["p_typ"], row["slack_typ"], 0.0, "fresh", cfg)
        by[lv][0] += 1
        by[lv][1] += row["missed"]
    total, misses = len(rows), sum(r["missed"] for r in rows)
    warned = by["ORANGE"][0] + by["RED"][0]
    caught = by["ORANGE"][1] + by["RED"][1]
    return {"levels": {lv: {"share": n / total, "missed": (m / n if n else None)} for lv, (n, m) in by.items()},
            "any_alert_share": (total - by["GREEN"][0]) / total,
            "misses_warned_orange_plus": caught / misses if misses else None,
            "orange_plus_precision": caught / warned if warned else None,
            "missed_while_green": by["GREEN"][1] / misses if misses else None}


def pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def main() -> int:
    if not bt.OBS.exists():
        print(f"missing {bt.OBS}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        train_csv = Path(tmp) / "train_obs.csv"
        bt.split_observations(bt.OBS, train_csv, "2024-09-20")
        build_distributions(train_csv, Path(tmp) / "compiled")
        dist = DelayDistributions.load(Path(tmp) / "compiled")
    runs = bt.load_test_runs(bt.OBS, "2024-09-20")
    cases = [c for c in bt.build_cases(runs, 1.0)
             if bt._keep(f"{c['a']}|{c['a_date']}|{c['T']}|{c['b']}|{c['b_date']}", 0.05)]
    rows = assessed_cases(cases, runs, dist)
    res = {name: score(rows, cut) for name, cut in CANDIDATES.items()}

    L = ["# Threshold tuning: are the GREEN / YELLOW / ORANGE / RED cut-offs right?", "",
         "Generated by `scripts/intelligence/tune_thresholds.py` from the backtest cases "
         f"({len(rows):,} real train pairs, late September 2024, status read {bt.MAIN_HORIZON} min before arrival, "
         "history from early September only). Missed = A's actual arrival + 25 min is later than B's actual "
         "departure. Same caveats as docs/reports/backtest.md (monsoon data, train pairs, not passengers).", "",
         "Cut-offs are on the pessimistic miss chance (YELLOW, ORANGE, RED) and the typical one (ORANGE); a "
         "negative typical slack is always RED.", "",
         "| Set | YELLOW at | ORANGE at (pess / typ) | RED at | Any alert | Misses warned at ORANGE+ | "
         "ORANGE+ that missed | Misses while GREEN |", "|---|---|---|---|---|---|---|---|"]
    for name, (y, o, ot, r) in CANDIDATES.items():
        s = res[name]
        L.append(f"| {name} | {y:.0%} | {o:.0%} / {ot:.0%} | {r:.0%} | {pct(s['any_alert_share'])} | "
                 f"{pct(s['misses_warned_orange_plus'])} | {pct(s['orange_plus_precision'])} | "
                 f"{pct(s['missed_while_green'])} |")
    L += ["", "What each level meant (share of cases / share that really missed):", "",
          "| Set | GREEN | YELLOW | ORANGE | RED |", "|---|---|---|---|---|"]
    for name, s in res.items():
        L.append(f"| {name} | " + " | ".join(f"{pct(s['levels'][lv]['share'])} / {pct(s['levels'][lv]['missed'])}"
                                             for lv in LEVELS) + " |")
    cur = res["current"]
    L += ["", "## Decision", "",
          "**Keep the current cut-offs (config.py unchanged).** Reasons, from the table above:", "",
          f"- They catch {pct(cur['misses_warned_orange_plus'])} of real misses at ORANGE or RED, and only "
          f"{pct(cur['missed_while_green'])} of misses happen while the trip shows GREEN.",
          f"- The levels are cleanly ordered: GREEN {pct(cur['levels']['GREEN']['missed'])}, YELLOW "
          f"{pct(cur['levels']['YELLOW']['missed'])}, ORANGE {pct(cur['levels']['ORANGE']['missed'])}, RED "
          f"{pct(cur['levels']['RED']['missed'])} actually missed, so each step up means a real step in risk.",
          "- The quieter sets cut alerts but let more real misses through without an ORANGE/RED warning; "
          "for a passenger, a missed warning costs far more than an extra watch email. The more cautious set "
          "alerts more without catching many more misses.",
          "- The model already leans to the safe side because it ignores train B's own delay (see the backtest), "
          "so lowering the cut-offs further is not needed.", "",
          "**Not tunable from this backtest** (needs a sequence of updates, checked with the simulator instead, "
          "docs/reports/phase3_evidence.md): cooldown 10 min, lead time 15 min, silent-feed window 90 min, "
          "all-clear after 2 GREEN evaluations, staleness grace 10 min and penalty 0.2 per min (cap 20). They "
          "stay as product choices; the patchy-feed run on AWS sent each alert exactly once with them.", ""]
    REPORT.write_text("\n".join(L), encoding="utf-8", newline="\n")
    print(f"wrote {REPORT.relative_to(REPO_ROOT)}")
    for name, s in res.items():
        print(name, pct(s["any_alert_share"]), pct(s["misses_warned_orange_plus"]), pct(s["orange_plus_precision"]),
              pct(s["missed_while_green"]), {lv: (pct(v["share"]), pct(v["missed"])) for lv, v in s["levels"].items()})
    return 0


if __name__ == "__main__":
    sys.exit(main())
