"""Build the compiled delay and delay-increment distributions and their report.

Usage (from the repository root, after scripts/intelligence/prepare_delay_data.py):

    python scripts/intelligence/build_delay_distributions.py

Input:
    data/processed/delay_observations.csv     observation table (not committed)

Outputs:
    data/compiled/delay_quantiles.json        (not committed; ~5 MB)
    data/compiled/delay_increments.json       (not committed; ~21 MB)
    data/compiled/train_runs.json             (not committed; ~6 MB)
    docs/reports/delay_distributions.md       coverage, fallback usage, checks and examples

Exit code 1 if any artifact check fails. Standard library only; about two minutes.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from raahi.intelligence.distributions import (  # noqa: E402
    DELAY_BUCKETS, DELAY_LEVELS, HORIZON_BUCKETS, INCREMENT_LEVELS, MIN_N, POOLED_INCREMENT_TABLES,
    DelayDistributions, Histogram, build_distributions, delay_bucket, horizon_bucket,
)

EXAMPLE_SLACKS = (0, 15, 30, 60)


def fmt(n) -> str:
    return f"{n:,}" if isinstance(n, int) else str(n)


def pct(part: int, whole: int) -> str:
    return f"{100 * part / whole:.1f}%" if whole else "n/a"


def check_artifacts(dist: DelayDistributions, build: dict) -> list[dict]:
    out = []

    def add(name, ok, detail):
        out.append({"check": name, "status": "PASS" if ok else "FAIL", "detail": detail})

    def monotone(s):
        vals = [s[k] for k in ("p50", "p80", "p90", "p95")]
        return all(a <= b for a, b in zip(vals, vals[1:]))

    bad = sum(1 for lvl in ("train_station", "station", "zone")
              for s in dist.q[lvl].values() if not monotone(s))
    add("Quantiles non-decreasing (P50 ≤ P80 ≤ P90 ≤ P95)", bad == 0 and monotone(dist.q["all"]),
        f"{bad} summaries out of order")

    for lvl in ("train_station", "station", "zone"):
        total = sum(s["n"] for s in dist.q[lvl].values())
        add(f"Delay N at level {lvl} sums to rows used", total == build["rows_used"],
            f"{fmt(total)} vs {fmt(build['rows_used'])}")
    add("Delay N at level all equals rows used", dist.q["all"]["n"] == build["rows_used"],
        f"{fmt(dist.q['all']['n'])}")

    for lvl in POOLED_INCREMENT_TABLES:
        total = sum(sum(h["counts"]) for h in dist.inc[lvl].values())
        add(f"Increment pairs at level {lvl} sum to all pairs", total == build["pairs"],
            f"{fmt(total)} vs {fmt(build['pairs'])}")

    unsorted = sum(1 for lvl in POOLED_INCREMENT_TABLES
                   for h in dist.inc[lvl].values()
                   if list(h["values"]) != sorted(set(h["values"])) or min(h["counts"]) <= 0)
    add("Histograms sorted, unique values, positive counts", unsorted == 0, f"{unsorted} bad histograms")

    runs_total = sum(len(t["runs"]) for t in dist.trains.values())
    add("Every run present in train_runs", runs_total == build["runs"],
        f"{fmt(runs_total)} vs {fmt(build['runs'])}")

    # Train-level increments reproduce the observation table exactly for a full-coverage train
    full = next((tr for tr, t in dist.trains.items() if len(t["runs"]) == 30 and len(t["stations"]) >= 3), None)
    if full:
        t = dist.trains[full]
        s, e = t["stations"][0], t["stations"][-1]
        h = dist.train_pair_increments(full, s, e)
        direct = Histogram.from_values(d[-1] - d[0] for d in t["runs"].values()
                                       if d[0] is not None and d[-1] is not None)
        add("Train-level increment matches direct computation", h == direct,
            f"train {full}, {s} -> {e}, N = {h.n if h else 0}")
    return out


def coverage(dist: DelayDistributions) -> dict:
    """Which fallback level answers realistic lookups."""
    delay_levels = Counter()
    for k in dist.q["train_station"]:
        train, station = k.split("|")
        delay_levels[dist.delay_quantiles(train, station).level] += 1

    one_hop, from_origin, late_one_hop = Counter(), Counter(), Counter()
    for train, t in dist.trains.items():
        st = t["stations"]
        for j in range(1, len(st)):
            one_hop[dist.increment_distribution(train, st[j - 1], st[j], delay_at_from=0).level] += 1
            from_origin[dist.increment_distribution(train, st[0], st[j], delay_at_from=0).level] += 1
            late_one_hop[dist.increment_distribution(train, st[j - 1], st[j], delay_at_from=150).level] += 1

    sh = dist.inc["station_horizon"]
    sh_ok = sum(1 for h in sh.values() if sum(h["counts"]) >= dist.min_n)
    runs_hist = Counter(len(t["runs"]) for t in dist.trains.values())
    trains_ok = sum(c for n, c in runs_hist.items() if n >= dist.min_n)
    return {"delay_levels": delay_levels, "one_hop": one_hop, "from_origin": from_origin,
            "late_one_hop": late_one_hop,
            "station_horizon_keys": len(sh), "station_horizon_ok": sh_ok,
            "trains_with_min_runs": trains_ok, "trains": len(dist.trains)}


def examples(dist: DelayDistributions) -> list[dict]:
    """Three full-coverage trains, origin to the middle stop and origin to terminus. Deterministic."""
    trains = sorted((tr for tr, t in dist.trains.items() if len(t["runs"]) == 30 and len(t["stations"]) >= 5),
                    key=lambda tr: (-len(dist.trains[tr]["stations"]), tr))[:3]
    out = []
    for tr in trains:
        st = dist.trains[tr]["stations"]
        for s, t in ((st[0], st[len(st) // 2]), (st[len(st) // 2], st[-1])):
            look = dist.increment_distribution(tr, s, t, delay_at_from=0)
            out.append({"train": tr, "from": s, "to": t, "level": look.level, "n": look.n,
                        "horizon": look.horizon_min,
                        "q": look.histogram.quantiles((0.5, 0.8, 0.9)) if look.histogram else {},
                        "p": {x: look.p_exceed(x) for x in EXAMPLE_SLACKS}})
    return out


def level_table(title: str, counts: Counter, levels) -> list[str]:
    total = sum(counts.values())
    lines = [f"| {title} | Lookups | Share |", "|---|---:|---:|"]
    for lv in list(levels) + [None]:
        lines.append(f"| {lv or 'none (degraded)'} | {fmt(counts.get(lv, 0))} | {pct(counts.get(lv, 0), total)} |")
    return lines


def delay_effect_table(dist: DelayDistributions) -> list[str]:
    """Evidence for the delay buckets: increments by delay at S, pooled over all stations, per horizon."""
    lines = ["| Horizon | Delay at S | N | P50 | P90 | P(> 15 min) |", "|---|---|---:|---:|---:|---:|"]
    for lo, _ in HORIZON_BUCKETS[2:5]:
        hb = horizon_bucket(lo)
        for dlo, _ in DELAY_BUCKETS:
            db = delay_bucket(dlo)
            obj = dist.inc["all_horizon_delay"].get(f"{hb}|{db}")
            if not obj:
                continue
            h = Histogram.from_json(obj)
            lines.append(f"| {hb} | {db} | {fmt(h.n)} | {h.quantile(0.5):+d} | {h.quantile(0.9):+d} | "
                         f"{h.share_greater_than(15):.0%} |")
    return lines


def render_report(build: dict, checks: list[dict], cov: dict, ex: list[dict], dist: DelayDistributions) -> str:
    fails = sum(1 for c in checks if c["status"] != "PASS")
    allq = dist.q["all"]
    lines = [
        "# Delay distributions report",
        "",
        "Generated by `scripts/intelligence/build_delay_distributions.py`. Do not edit by hand; rerun the script.",
        "Input: `data/processed/delay_observations.csv` from `scripts/intelligence/prepare_delay_data.py`.",
        "",
        f"**Artifact checks: {len(checks) - fails} of {len(checks)} pass.** Minimum sample size per level: N ≥ {dist.min_n}.",
        "",
        "## Method",
        "",
        "- **P(miss) uses the delay increment** from the last reported station S to the transfer station T "
        "(roadmap 2.2 option 1), because the increment is computable for every run. P(miss) for a slack x "
        "is the share of increments greater than x.",
        "- **Conditioned on the current delay.** The change in delay depends on how late the train already is "
        "(table below), so each level is first tried with only the observations whose delay at S fell in the same "
        f"bucket ({', '.join(delay_bucket(lo) for lo, _ in DELAY_BUCKETS)} min), then without.",
        "- **Increment fallback, train under 16 min late** (delay effect negligible, own history first): "
        "train_pair_delay → train_pair → station_horizon_delay → station_horizon → station_delay → station → "
        "zone_horizon_delay → zone_horizon → all_horizon_delay → all_horizon.",
        "- **Increment fallback, train 16 min or more late** (delay effect large; a train's unconditioned history "
        "is mostly low-delay runs): train_pair_delay → station_horizon_delay → zone_horizon_delay → train_pair → "
        "station_horizon → station_delay → station → zone_horizon → all_horizon_delay → all_horizon.",
        "- train_pair is this train's exact S → T history (one value per run); station_horizon pools any train "
        "into T with the same scheduled S → T horizon bucket. The first level with N ≥ min_n is used; if none, "
        "the result carries no distribution and P(miss) must not be invented (degraded mode). "
        "The backtest (workstream F) should confirm both orders.",
        "- **Delay-at-stop fallback:** train_station → station → zone → all.",
        f"- **Horizon buckets** (scheduled minutes from S departure to T arrival): "
        f"{', '.join(horizon_bucket(lo) for lo, _ in HORIZON_BUCKETS)}.",
        "- **Interpretation (flagged):** the roadmap's \"station and time bucket\" is read as a horizon bucket, "
        "not an hour-of-day bucket, because increments grow with the time left to travel.",
        "- Quantiles are nearest-rank. Off-route and unknown-station rows are excluded (rules R6, R7).",
        "- **Caveat:** at pooled levels, several S → T pairs come from the same run, so N counts pairs, "
        "not independent observations. Only train_pair has one value per run.",
        "",
        "## Artifacts (`data/compiled/`, not committed)",
        "",
        "| File | Contents |",
        "|---|---|",
        "| `delay_quantiles.json` | `{meta, train_station, station, zone, all, station_zone}`; each summary is "
        "`{n, p50, p80, p90, p95}`; keys are `train\\|station`, `station`, `zone`. |",
        "| `delay_increments.json` | `{meta, station_horizon, station, zone_horizon, all_horizon}` plus the same four "
        "with `_delay`; each entry is a histogram `{values: [minutes…], counts: […]}`; keys `station\\|horizon`, "
        "`station`, `zone\\|horizon`, `horizon`, with `\\|delay_bucket` appended in the `_delay` tables. |",
        "| `train_runs.json` | `{meta, trains: {train: {stations, sch_arr_min, sch_dep_min, runs: {date: [delay or null per station]}}}}`. |",
        "",
        "Read them with `DelayDistributions.load(Path(\"data/compiled\"))` from "
        "`backend/raahi/intelligence/distributions.py`.",
        "",
        "## Build summary",
        "",
        f"- Runs {fmt(build['runs'])}, rows used {fmt(build['rows_used'])}, trains {fmt(build['trains'])}, "
        f"stations {fmt(build['stations'])}, zones {build['zones']}.",
        f"- Increment pairs (every earlier stop S to every later stop T in a run): {fmt(build['pairs'])}.",
        f"- Overall delay at a stop: N {fmt(allq['n'])}, P50 {allq['p50']}, P80 {allq['p80']}, "
        f"P90 {allq['p90']}, P95 {allq['p95']} minutes.",
        "",
        "## Checks",
        "",
        "| Status | Check | Detail |",
        "|---|---|---|",
        *[f"| {c['status']} | {c['check']} | {c['detail']} |" for c in checks],
        "",
        "## Why the delay bucket matters",
        "",
        "All stations pooled. Trains already 16 to 120 min late tend to recover; trains over 120 min late have a "
        "much heavier upper tail.",
        "",
        *delay_effect_table(dist),
        "",
        "## Coverage: which level answers",
        "",
        f"Trains with at least {dist.min_n} runs (so train-level answers are possible): "
        f"{fmt(cov['trains_with_min_runs'])} of {fmt(cov['trains'])} ({pct(cov['trains_with_min_runs'], cov['trains'])}). "
        f"Station-horizon keys with N ≥ {dist.min_n}: {fmt(cov['station_horizon_ok'])} of {fmt(cov['station_horizon_keys'])}.",
        "",
        "Delay at a stop, one lookup per (train, station) in the data:",
        "",
        *level_table("Level", cov["delay_levels"], DELAY_LEVELS),
        "",
        "Increment, last report one stop before T, train on time:",
        "",
        *level_table("Level", cov["one_hop"], INCREMENT_LEVELS),
        "",
        "Increment, last report one stop before T, train 150 min late:",
        "",
        *level_table("Level", cov["late_one_hop"], INCREMENT_LEVELS),
        "",
        "Increment, last report at the origin (long horizon), train on time:",
        "",
        *level_table("Level", cov["from_origin"], INCREMENT_LEVELS),
        "",
        "## Examples",
        "",
        "Three trains with all 30 runs, train on time at S. P(miss) at slack x = share of increments greater than x minutes.",
        "",
        "| Train | S → T | Horizon (min) | Level | N | P50 | P80 | P90 | "
        + " | ".join(f"P(>{x})" for x in EXAMPLE_SLACKS) + " |",
        "|---|---|---:|---|---:|---:|---:|---:|" + "---:|" * len(EXAMPLE_SLACKS),
    ]
    for e in ex:
        ps = " | ".join("n/a" if e["p"][x] is None else f"{e['p'][x]:.2f}" for x in EXAMPLE_SLACKS)
        lines.append(f"| {e['train']} | {e['from']} → {e['to']} | {e['horizon']} | {e['level']} | {fmt(e['n'])} | "
                     f"{e['q'].get('p50')} | {e['q'].get('p80')} | {e['q'].get('p90')} | {ps} |")
    lines += [
        "",
        "## Limits",
        "",
        "- One month of monsoon data (September 2024); no fog-season data. Fog effects stay a labelled scenario.",
        "- A delay of 0 means 0 to 1 minute late or early (rule R8), so the lower tail is compressed.",
        "- Train-level N is at most 30. Most trains fall back to pooled levels.",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--observations", type=Path, default=REPO_ROOT / "data/processed/delay_observations.csv")
    parser.add_argument("--compiled-dir", type=Path, default=REPO_ROOT / "data/compiled")
    parser.add_argument("--report", type=Path, default=REPO_ROOT / "docs/reports/delay_distributions.md")
    parser.add_argument("--min-n", type=int, default=MIN_N)
    args = parser.parse_args(argv)

    if not args.observations.is_file():
        print(f"Missing {args.observations}. Run scripts/intelligence/prepare_delay_data.py first.", file=sys.stderr)
        return 2

    build = build_distributions(args.observations, args.compiled_dir, args.min_n)
    dist = DelayDistributions.load(args.compiled_dir)
    checks = check_artifacts(dist, build)
    cov = coverage(dist)
    ex = examples(dist)

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(render_report(build, checks, cov, ex, dist), encoding="utf-8")
    (args.compiled_dir / "build_summary.json").write_text(json.dumps(build, indent=2), encoding="utf-8")

    for c in checks:
        print(f"{c['status']:4}  {c['check']}")
    print(f"\nWrote {', '.join(p.name for p in sorted(args.compiled_dir.glob('*.json')))} and {args.report.name}")
    return 1 if any(c["status"] != "PASS" for c in checks) else 0


if __name__ == "__main__":
    sys.exit(main())
