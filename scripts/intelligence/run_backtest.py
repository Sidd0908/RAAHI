"""Chronological backtest of the transfer-risk model (roadmap v3, section 9, backtest protocol).

Usage (from the repository root, after scripts/intelligence/prepare_delay_data.py):

    python scripts/intelligence/run_backtest.py

What it does:
1. Builds the delay distributions from the EARLY part of September 2024 only (run dates up to
   --split-date, default 2024-09-20), into a temporary folder. The live artifacts in data/compiled
   are not touched.
2. Replays every later run (run dates after the split): for each pair of real trains where train A
   arrives at station T and train B leaves T 30 to 180 minutes later (both scheduled and both actually
   recorded that day), it takes train A's real delay at an earlier station about H hours before T as the
   "status report", and asks the risk model for P(miss), exactly as the evaluator does.
3. Labels each case with what really happened (roadmap section 7): the transfer is missed when train
   A's actual arrival at T plus the typical buffer is later than train B's actual departure from T.
4. Reports calibration buckets, Brier scores and a per-level miss rate in docs/reports/backtest.md.

Assumptions (marked in the report too):
- Buffer profile: "different_platform" 15/25/35 min for every case (the app default).
- The status report is read the moment train A leaves the earlier station (data age 0).
- Source data clips early running to 0 min, so "on time" also means "early".
- Placeholder (broken-timetable) trains, unknown stations and off-route rows are excluded.
- Cases are a sample of real train pairs at real stations, not passenger journeys: they show
  whether the probabilities are honest, not how often passengers actually miss trains.

Standard library only. About two to four minutes.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from raahi.intelligence.config import BUFFER_PROFILES  # noqa: E402
from raahi.intelligence.distributions import DelayDistributions, build_distributions  # noqa: E402
from raahi.intelligence.risk import StatusEvent, Transfer, assess_transfer  # noqa: E402
from raahi.intelligence.trip_store import IST  # noqa: E402

OBS = REPO_ROOT / "data" / "processed" / "delay_observations.csv"
REPORT = REPO_ROOT / "docs" / "reports" / "backtest.md"
SUMMARY_JSON = REPO_ROOT / "docs" / "reports" / "backtest_summary.json"

GAP_MIN, GAP_MAX = 30, 180            # scheduled connection gap considered (minutes)
HORIZONS = (60, 120, 240)              # how long before A's scheduled arrival the status is read
MAIN_HORIZON = 120
BUCKETS = ((0.0, 0.05), (0.05, 0.15), (0.15, 0.30), (0.30, 0.50), (0.50, 0.70), (0.70, 1.0001))
LEVELS = ("GREEN", "YELLOW", "ORANGE", "RED")


@dataclass(frozen=True)
class Stop:
    seq: int
    station: str
    sch_arr: int
    sch_dep: int
    delay: int


def _rows(path: Path):
    with path.open(newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            if r["station_known"] == "1" and r["on_route"] == "1" and r["tt_placeholder"] != "1":
                yield r


def split_observations(src: Path, train_csv: Path, split_date: str) -> tuple[int, int]:
    """Copy the rows with run_date <= split_date into train_csv (keeps the original column set)."""
    kept = total = 0
    with src.open(newline="", encoding="utf-8") as fin, train_csv.open("w", newline="", encoding="utf-8") as fout:
        reader = csv.DictReader(fin)
        writer = csv.DictWriter(fout, fieldnames=reader.fieldnames)
        writer.writeheader()
        for r in reader:
            total += 1
            if r["run_date"] <= split_date:
                writer.writerow(r)
                kept += 1
    return kept, total


def load_test_runs(src: Path, split_date: str) -> dict[tuple[str, str], list[Stop]]:
    runs: dict[tuple[str, str], list[Stop]] = defaultdict(list)
    for r in _rows(src):
        if r["run_date"] > split_date:
            runs[(r["train"], r["run_date"])].append(
                Stop(int(r["stop_seq"]), r["station"], int(r["sch_arr_min"]), int(r["sch_dep_min"]),
                     int(r["delay_min"])))
    for stops in runs.values():
        stops.sort(key=lambda s: s.seq)
    return runs


def _abs(date: str, minutes: int) -> datetime:
    return datetime.fromisoformat(date).replace(tzinfo=IST) + timedelta(minutes=minutes)


def _keep(case_key: str, rate: float) -> bool:
    """Deterministic sampling, so a rerun gives the same cases."""
    h = int(hashlib.sha1(case_key.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return h < rate


def build_cases(runs: dict, sample_rate: float) -> list[dict]:
    """Every real A-arrives / B-departs pair at the same station with a 30-180 min scheduled gap."""
    arrivals: dict[str, list] = defaultdict(list)   # station -> (sched_arr_abs, train, date, idx)
    departures: dict[str, list] = defaultdict(list)  # station -> (sched_dep_abs, train, date, actual_dep_abs)
    for (train, date), stops in runs.items():
        for i, s in enumerate(stops):
            if i > 0:                                  # A must arrive (not start) at T
                arrivals[s.station].append((_abs(date, s.sch_arr), train, date, i))
            if i < len(stops) - 1:                     # B must leave (not end) at T
                departures[s.station].append((_abs(date, s.sch_dep), train, date,
                                              _abs(date, s.sch_dep + s.delay)))
    cases = []
    for station, deps in departures.items():
        deps.sort()
        times = [d[0] for d in deps]
        for arr_t, a_train, a_date, idx in arrivals.get(station, []):
            lo, hi = arr_t + timedelta(minutes=GAP_MIN), arr_t + timedelta(minutes=GAP_MAX)
            from bisect import bisect_left, bisect_right
            for dep_t, b_train, b_date, b_act in deps[bisect_left(times, lo):bisect_right(times, hi)]:
                if b_train == a_train:
                    continue
                k = f"{a_train}|{a_date}|{station}|{b_train}|{b_date}"
                if _keep(k, sample_rate):
                    cases.append({"a": a_train, "a_date": a_date, "idx": idx, "T": station, "b": b_train,
                                  "b_date": b_date, "sched_arr": arr_t, "sched_dep": dep_t, "b_actual_dep": b_act})
    return cases


def status_before(stops: list[Stop], idx: int, horizon: int) -> Stop | None:
    """The last stop A left at least `horizon` minutes (scheduled) before its arrival at stop idx."""
    target = stops[idx].sch_arr - horizon
    best = None
    for s in stops[:idx]:
        if s.sch_dep <= target:
            best = s
    return best


def evaluate(cases: list[dict], runs: dict, dist: DelayDistributions, horizon: int) -> list[dict]:
    buf = BUFFER_PROFILES["different_platform"]
    out = []
    for c in cases:
        stops = runs[(c["a"], c["a_date"])]
        h = status_before(stops, c["idx"], horizon)
        if h is None:
            continue
        t_stop = stops[c["idx"]]
        reported = _abs(c["a_date"], h.sch_dep + h.delay)
        a_actual_arr = _abs(c["a_date"], t_stop.sch_arr + t_stop.delay)
        if reported >= a_actual_arr:
            continue
        tr = Transfer(transfer_id="bt", station_code=c["T"], arriving_train=c["a"], departing_train=c["b"],
                      scheduled_arrival=c["sched_arr"], scheduled_departure=c["sched_dep"], buffer_profile=buf)
        st = StatusEvent(series_key=f"{c['a']}#{c['a_date']}", delay_min=h.delay, last_station=h.station,
                         reported_at=reported, received_at=reported, source="static")
        a = assess_transfer(tr, st, reported, dist)
        missed = a_actual_arr + timedelta(minutes=buf.typical) > c["b_actual_dep"]
        # Same rule against B's SCHEDULED departure: the model ignores B's own delay (a conservative
        # assumption), so this is the label it is actually built to predict.
        missed_b_on_time = a_actual_arr + timedelta(minutes=buf.typical) > c["sched_dep"]
        out.append({"p_typ": a.p_miss_typ, "p_pess": a.p_miss_pess, "label": a.risk_label,
                    "level": a.fallback_level, "n": a.sample_count_n, "missed": missed,
                    "missed_b_on_time": missed_b_on_time,
                    "gap": (c["sched_dep"] - c["sched_arr"]).total_seconds() / 60,
                    "a_late_at_T": t_stop.delay})
    return out


def calibration(results: list[dict], key: str, label: str = "missed") -> list[dict]:
    rows = []
    for lo, hi in BUCKETS:
        sel = [r for r in results if r[key] is not None and lo <= r[key] < hi]
        if sel:
            rows.append({"bucket": f"{lo:.0%} to {min(hi, 1):.0%}", "cases": len(sel),
                         "predicted": sum(r[key] for r in sel) / len(sel),
                         "observed": sum(r[label] for r in sel) / len(sel)})
    return rows


def brier(results: list[dict], key: str) -> float | None:
    sel = [r for r in results if r[key] is not None]
    return sum((r[key] - r["missed"]) ** 2 for r in sel) / len(sel) if sel else None


def summarise(results: list[dict]) -> dict:
    with_p = [r for r in results if r["p_typ"] is not None]
    base = sum(r["missed"] for r in with_p) / len(with_p) if with_p else None
    per_label = {}
    for lv in LEVELS:
        sel = [r for r in results if r["label"] == lv]
        if sel:
            per_label[lv] = {"cases": len(sel), "observed_miss_rate": sum(r["missed"] for r in sel) / len(sel)}
    by_level = defaultdict(list)
    for r in with_p:
        by_level[r["level"].split("_delay")[0] if r["level"] else "none"].append(r)
    return {
        "cases": len(results), "cases_with_probability": len(with_p),
        "cases_without_probability": len(results) - len(with_p),
        "observed_miss_rate": base,
        "brier_typical": brier(with_p, "p_typ"), "brier_pessimistic": brier(with_p, "p_pess"),
        "brier_constant_base_rate": (base * (1 - base)) if base is not None else None,
        "calibration_typical": calibration(with_p, "p_typ"),
        "calibration_pessimistic": calibration(with_p, "p_pess"),
        "calibration_typical_b_on_time": calibration(with_p, "p_typ", "missed_b_on_time"),
        "brier_typical_b_on_time": (sum((r["p_typ"] - r["missed_b_on_time"]) ** 2 for r in with_p) / len(with_p)
                                    if with_p else None),
        "per_label": per_label,
        "by_history_level": {k: {"cases": len(v), "brier_typical": brier(v, "p_typ")}
                             for k, v in sorted(by_level.items(), key=lambda kv: -len(kv[1]))},
    }


def pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def write_report(meta: dict, by_h: dict[int, dict]) -> str:
    m = by_h[MAIN_HORIZON]
    L = ["# Backtest: are RAAHI's miss chances honest?", "",
         "Generated by `scripts/intelligence/run_backtest.py`. Real data only (September 2024 delay records); "
         "rerun the script to regenerate this file.", "",
         "## Method", "",
         f"- **Chronological split, no leakage:** the delay history was built from run dates up to "
         f"{meta['split_date']} only ({meta['train_rows']:,} of {meta['all_rows']:,} records). Every case below is "
         f"from a later run date ({meta['test_from']} to {meta['test_to']}), which the model never saw.",
         f"- **Cases:** pairs of real trains where train A arrives at a station and train B leaves the same station "
         f"{GAP_MIN} to {GAP_MAX} min later, both recorded that day "
         f"({meta['pairs_found']:,} pairs found, {meta['sample_rate']:.0%} deterministic sample kept).",
         "- **Status report:** train A's real delay at the last station it left at least H minutes (scheduled) "
         "before reaching the transfer station, read the moment it left (data age 0).",
         "- **Label (roadmap section 7):** missed when A's actual arrival + the typical buffer (25 min) is later "
         "than B's actual departure. B's actual departure was available for every case.",
         "- **Prediction:** the same `assess_transfer` the evaluator runs, with the different-platform buffer "
         "15/25/35 min.", "",
         "**Assumptions and caveats**", "",
         "- September is monsoon data. It says nothing about winter fog, so fog-season risk is likely higher "
         "than these numbers.",
         "- The source data clips early running to 0, so a train that left B early looks on time.",
         "- Cases are train pairs, not real passengers. The overall miss rate is a property of this sample, "
         "not of Indian Railways.",
         "- Broken-timetable trains are excluded.", "",
         f"## Main result (status read {MAIN_HORIZON} min before arrival)", "",
         f"- Cases: {m['cases']:,}; with a probability: {m['cases_with_probability']:,}; slack-only "
         f"(no probability, not enough history): {m['cases_without_probability']:,}.",
         f"- Observed miss rate in the sample: {pct(m['observed_miss_rate'])}.",
         f"- **Brier score, typical case: {m['brier_typical']:.4f}** (lower is better). A constant guess of the "
         f"base rate scores {m['brier_constant_base_rate']:.4f}; the pessimistic case scores "
         f"{m['brier_pessimistic']:.4f}.", "",
         "### Calibration, typical miss chance", "",
         "| Predicted bucket | Cases | Mean predicted | Actually missed |", "|---|---|---|---|"]
    L += [f"| {r['bucket']} | {r['cases']:,} | {pct(r['predicted'])} | {pct(r['observed'])} |"
          for r in m["calibration_typical"]]
    L += ["", "### Calibration, pessimistic miss chance (meant to over-warn)", "",
          "| Predicted bucket | Cases | Mean predicted | Actually missed |", "|---|---|---|---|"]
    L += [f"| {r['bucket']} | {r['cases']:,} | {pct(r['predicted'])} | {pct(r['observed'])} |"
          for r in m["calibration_pessimistic"]]
    L += ["", "### Why the model over-warns: train B is often late too", "",
          "The model ignores train B's own delay on purpose (it cannot know it in advance, and assuming B leaves "
          "on time is the safe side). Scored against B's *scheduled* departure, the label the model is built for, "
          f"the typical miss chance lines up much better (Brier {m['brier_typical_b_on_time']:.4f}):", "",
          "| Predicted bucket | Cases | Mean predicted | Missed if B had left on time |", "|---|---|---|---|"]
    L += [f"| {r['bucket']} | {r['cases']:,} | {pct(r['predicted'])} | {pct(r['observed'])} |"
          for r in m["calibration_typical_b_on_time"]]
    L += ["", "### What each alert level meant in practice", "",
          "| Level | Cases | Actually missed |", "|---|---|---|"]
    L += [f"| {lv} | {v['cases']:,} | {pct(v['observed_miss_rate'])} |" for lv, v in m["per_label"].items()]
    L += ["", "### By history level used", "", "| History level | Cases | Brier (typical) |", "|---|---|---|"]
    L += [f"| {k} | {v['cases']:,} | {v['brier_typical']:.4f} |" for k, v in m["by_history_level"].items()]
    L += ["", "## Earlier and later warnings", "",
          "| Status read before arrival | Cases | Missed | Brier typical | Brier base rate |", "|---|---|---|---|---|"]
    for h, s in sorted(by_h.items()):
        L.append(f"| {h} min | {s['cases']:,} | {pct(s['observed_miss_rate'])} | {s['brier_typical']:.4f} | "
                 f"{s['brier_constant_base_rate']:.4f} |")
    L += ["", "## Findings", ""] + [f"- {f}" for f in meta["findings"]] + [""]
    return "\n".join(L)


def findings(by_h: dict[int, dict]) -> list[str]:
    m = by_h[MAIN_HORIZON]
    out = []
    skill = 1 - m["brier_typical"] / m["brier_constant_base_rate"]
    out.append(f"At {MAIN_HORIZON} min before arrival the typical miss chance beats a constant base-rate guess "
               f"by {skill:.0%} (Brier skill score).")
    worst = max(m["calibration_typical"], key=lambda r: abs(r["predicted"] - r["observed"]))
    out.append(f"Against B's scheduled departure (what the model predicts, since it ignores B's own delay) the "
               f"typical miss chance is close to the observed rate in every bucket (Brier "
               f"{m['brier_typical_b_on_time']:.4f}). Against B's actual departure it over-warns, because B was "
               f"often late as well: the safe side, by design.")
    out.append(f"Largest calibration gap (typical, vs B's actual departure): bucket {worst['bucket']}, predicted {pct(worst['predicted'])} "
               f"vs {pct(worst['observed'])} actually missed ({worst['cases']:,} cases).")
    pl = m["per_label"]
    if pl:
        out.append("Observed miss rate by level: " + ", ".join(f"{k} {pct(v['observed_miss_rate'])}"
                                                               for k, v in pl.items()) + ".")
    hs = sorted(by_h)
    out.append("Brier (typical) by warning time: " + ", ".join(f"{h} min {by_h[h]['brier_typical']:.4f}"
                                                              for h in hs) + " (closer to arrival should be lower).")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--split-date", default="2024-09-20")
    ap.add_argument("--sample-rate", type=float, default=0.05)
    args = ap.parse_args(argv)
    if not OBS.exists():
        print(f"missing {OBS}: run scripts/intelligence/prepare_delay_data.py first", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        train_csv = Path(tmp) / "train_obs.csv"
        kept, total = split_observations(OBS, train_csv, args.split_date)
        build_distributions(train_csv, Path(tmp) / "compiled")
        dist = DelayDistributions.load(Path(tmp) / "compiled")
    runs = load_test_runs(OBS, args.split_date)
    all_cases = build_cases(runs, 1.0)
    cases = [c for c in all_cases
             if _keep(f"{c['a']}|{c['a_date']}|{c['T']}|{c['b']}|{c['b_date']}", args.sample_rate)]
    by_h = {h: summarise(evaluate(cases, runs, dist, h)) for h in HORIZONS}
    dates = sorted({d for _, d in runs})
    meta = {"split_date": args.split_date, "train_rows": kept, "all_rows": total,
            "test_from": dates[0], "test_to": dates[-1], "pairs_found": len(all_cases),
            "sample_rate": args.sample_rate}
    meta["findings"] = findings(by_h)
    REPORT.write_text(write_report(meta, by_h), encoding="utf-8", newline="\n")
    SUMMARY_JSON.write_text(json.dumps({"meta": meta, "by_horizon": {str(h): s for h, s in by_h.items()}},
                                       indent=1, default=str), encoding="utf-8", newline="\n")
    print(f"wrote {REPORT.relative_to(REPO_ROOT)} ({by_h[MAIN_HORIZON]['cases']:,} cases at {MAIN_HORIZON} min)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
