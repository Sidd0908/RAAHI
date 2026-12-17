"""Rank candidate demo corridors (two-leg transfers) by delay-data coverage.

Phase 1 exit gate (roadmap v3 section 7): "Corridor chosen by intersecting both datasets
(enough delay observations at the transfer station, for example N of 20 or more)."
This script does the delay-data half; Person 2 confirms the timetable half.

Usage (from the repository root, after prepare_delay_data.py and build_delay_distributions.py):

    python scripts/intelligence/corridor_candidates.py

A candidate is train A arriving at station T and train B leaving T 30 to 180 minutes later
(scheduled), where:
  * A has at least --min-n runs with a recorded delay at T (the gate);
  * B has at least --min-n runs through T (it really runs on most days);
  * neither train has placeholder timetable times (cleaning rule R1), so Person 2's
    timetable can resolve the trip;
  * T is not A's origin and not B's terminus.
Historical miss share = share of A's runs whose delay at T exceeded the scheduled gap minus
the buffer (typical 25, maximum 35 min, the "different platform" profile). B's own delay
is ignored, as in the risk method. A useful demo corridor is neither always safe nor
always missed.

Outputs:
    docs/reports/corridor_candidates.md      shortlist for both developers to choose from
    data/interim/corridor_candidates.csv      full candidate list (not committed)
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from raahi.intelligence.config import BUFFER_PROFILES, DEFAULT_TRANSFER_TYPE  # noqa: E402
from raahi.intelligence.delay_ingestion import load_route_order  # noqa: E402
from raahi.intelligence.distributions import DelayDistributions, Histogram  # noqa: E402

GAP_MIN, GAP_MAX = 30, 180
HOME_STATION = "DHN"   # Dhanbad, named in the blueprint's day-offset example
FOG_BELT_ZONES = ("NR", "NCR", "NE", "ECR", "NWR")   # North Indian zones where winter fog hits trains
RECOVERY_WINDOW = 240  # minutes after A's arrival in which other departures count as backup options


def clock(minutes: int) -> str:
    m = minutes % 1440
    return f"{m // 60:02d}:{m % 60:02d}"


def find_candidates(dist: DelayDistributions, placeholder: set, min_n: int) -> list[dict]:
    buf = BUFFER_PROFILES[DEFAULT_TRANSFER_TYPE]
    arrivals = defaultdict(list)     # T -> [(train, arr_min, delays at T)]
    departures = defaultdict(list)   # T -> [(train, dep_min, runs through T)]
    for train, t in dist.trains.items():
        if train in placeholder:
            continue
        st = t["stations"]
        for i, s in enumerate(st):
            col = [run[i] for run in t["runs"].values() if run[i] is not None]
            if i > 0 and len(col) >= min_n:
                arrivals[s].append((train, t["sch_arr_min"][i], col, st[0]))
            if i < len(st) - 1 and len(col) >= min_n:
                departures[s].append((train, t["sch_dep_min"][i], len(col), st[-1]))

    out = []
    for T, arr_list in arrivals.items():
        for a, a_arr, delays, a_origin in arr_list:
            for b, b_dep, n_b, b_dest in departures.get(T, ()):
                if b == a:
                    continue
                gap = (b_dep - a_arr) % 1440
                if not GAP_MIN <= gap <= GAP_MAX:
                    continue
                backups = sum(1 for o, o_dep, _, _ in departures[T]
                              if o not in (a, b) and 30 <= (o_dep - a_arr) % 1440 <= RECOVERY_WINDOW)
                h = Histogram.from_values(delays)
                miss_typ = h.share_greater_than(gap - buf.typical)
                miss_max = h.share_greater_than(gap - buf.maximum)
                out.append({
                    "transfer_station": T, "zone": dist.station_zone.get(T, ""),
                    "train_a": a, "a_origin": a_origin, "a_arrival": clock(a_arr),
                    "train_b": b, "b_destination": b_dest, "b_departure": clock(b_dep),
                    "gap_min": gap, "n_a": h.n, "n_b": n_b, "backup_departures": backups,
                    "a_delay_p50": h.quantile(0.5), "a_delay_p90": h.quantile(0.9),
                    "miss_share_typ": round(miss_typ, 3), "miss_share_max": round(miss_max, 3),
                    "passes_dhn": int(HOME_STATION in dist.trains[a]["stations"][
                        :dist.trains[a]["stations"].index(T)]),
                })
    return out


def demo_score(c: dict) -> float:
    """Higher is better. A heuristic for picking a demo, not a model output:
    40 % a pessimistic miss share near 35 % (shows both safe and risky days),
    30 % delay coverage of A at T, 30 % backup departures from T (recovery options to show)."""
    interest = max(0.0, 1 - abs(c["miss_share_max"] - 0.35) / 0.35)
    coverage = min(c["n_a"], 30) / 30
    backups = min(c["backup_departures"], 10) / 10
    return round(interest * 0.4 + coverage * 0.3 + backups * 0.3, 4)


def render(cands: list[dict], min_n: int, top: int) -> str:
    for c in cands:
        c["score"] = demo_score(c)
    cands.sort(key=lambda c: (-c["score"], -c["n_a"], c["transfer_station"], c["train_a"], c["train_b"]))
    stations = len({c["transfer_station"] for c in cands})
    buf = BUFFER_PROFILES[DEFAULT_TRANSFER_TYPE]

    def table(rows):
        lines = ["| # | T (zone) | Train A (from) | A arr | Train B (to) | B dep | Gap | N(A at T) | N(B) | "
                 "A delay P50/P90 | Miss (typ / max buffer) | Backups |",
                 "|---:|---|---|---|---|---|---:|---:|---:|---|---|---:|"]
        for i, c in enumerate(rows, 1):
            lines.append(f"| {i} | {c['transfer_station']} ({c['zone']}) | {c['train_a']} ({c['a_origin']}) | {c['a_arrival']} | "
                         f"{c['train_b']} ({c['b_destination']}) | {c['b_departure']} | {c['gap_min']} | {c['n_a']} | "
                         f"{c['n_b']} | {c['a_delay_p50']} / {c['a_delay_p90']} | "
                         f"{c['miss_share_typ']:.0%} / {c['miss_share_max']:.0%} | {c['backup_departures']} |")
        return lines

    dhn = [c for c in cands if c["passes_dhn"]]
    fog = [c for c in cands if c["zone"] in FOG_BELT_ZONES]
    lines = [
        "# Corridor candidates (Phase 1 exit gate)",
        "",
        "Generated by `scripts/intelligence/corridor_candidates.py`. Do not edit by hand.",
        "",
        f"**{len(cands):,} candidate transfers at {stations:,} stations** pass the delay-data half of the gate: "
        f"train A has N ≥ {min_n} recorded delays at the transfer station, train B has ≥ {min_n} runs through it, "
        f"B leaves {GAP_MIN}–{GAP_MAX} min after A's scheduled arrival, and neither train has placeholder timetable "
        "times. **Person 2 must still confirm each pick against the timetable** (two-leg trip resolves, "
        "next services exist).",
        "",
        f"Miss share = share of A's September 2024 runs whose delay at T exceeded the gap minus the buffer "
        f"({buf.typical} typical / {buf.maximum} max, \"different platform\"). Times are scheduled clock times (IST). "
        "Ranking favours full coverage and a pessimistic miss share near 35%, so the demo shows both safe and "
        "risky days, and stations with many other departures in the next 4 hours (\"Backups\": recovery "
        "options to show). Run days and day offsets are not checked here.",
        "",
        "## Top candidates overall",
        "",
        *table(cands[:top]),
        "",
        f"## Fog-belt transfers (zones {', '.join(FOG_BELT_ZONES)})",
        "",
        "Fog Mode's story is North Indian winter fog, so a transfer in these zones fits the pitch best. "
        "The data itself is September (monsoon) and has no fog effect.",
        "",
        *(table(fog[:top]) if fog else ["None found."]),
        "",
        f"## Candidates where train A passes Dhanbad ({HOME_STATION}) before the transfer",
        "",
        *(table(dhn[:top]) if dhn else ["None found."]),
        "",
        "## How to choose",
        "",
        "1. Pick one main corridor and one backup from these tables.",
        "2. Person 2 resolves both as two-leg trips in the timetable and lists the next services from T.",
        "3. Record the choice in `docs/ARCHITECTURE.md` (shared) so both developers build the demo on it.",
    ]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--compiled-dir", type=Path, default=REPO_ROOT / "data/compiled")
    parser.add_argument("--timetable", type=Path,
                        default=REPO_ROOT / "data/raw/Indian-Railway-Network-and-Delays/train_routes_Sep2024.csv")
    parser.add_argument("--min-n", type=int, default=20)
    parser.add_argument("--top", type=int, default=15)
    parser.add_argument("--report", type=Path, default=REPO_ROOT / "docs/reports/corridor_candidates.md")
    parser.add_argument("--csv-out", type=Path, default=REPO_ROOT / "data/interim/corridor_candidates.csv")
    args = parser.parse_args(argv)

    dist = DelayDistributions.load(args.compiled_dir)
    _, placeholder = load_route_order(args.timetable)
    cands = find_candidates(dist, placeholder, args.min_n)
    args.report.write_text(render(cands, args.min_n, args.top), encoding="utf-8")
    args.csv_out.parent.mkdir(parents=True, exist_ok=True)
    with args.csv_out.open("w", newline="", encoding="utf-8") as fh:
        if cands:
            w = csv.DictWriter(fh, fieldnames=list(cands[0].keys()), lineterminator="\n")
            w.writeheader()
            w.writerows(cands)
    print(f"{len(cands):,} candidates; wrote {args.report.name} and {args.csv_out.name}")
    return 0 if cands else 1


if __name__ == "__main__":
    sys.exit(main())
