"""Build the cleaned delay observation table from the raw September 2024 files.

One output row per (train, run date, station), in travel order, with absolute
scheduled times, the delay in minutes, the change in delay since the previous
stop, and flags for every known data problem. Rows are never silently dropped:
problems are flagged so later steps decide what to exclude.

Cleaning rules (each one answers a WARN in the validation report):

R1  Source of the schedule. The delay file's own sch_arr / sch_dep are used, not the
    timetable. The timetable carries a placeholder time on most stops of some trains
    (flag ``tt_placeholder``), so it is used only for route membership and order.
R2  Timetable repair for ordering. Stops are ordered by (distance, serial) and only the
    first occurrence of a station per train is kept. This fixes a doubled route
    (16546), a wrong serial (16545 CHKE) and a spurious repeated halt (17030 HG).
R3  Stop order in a run is the delay file's row order. Validation checks that it agrees
    with the repaired timetable order.
R4  Day offsets. Walking the run's scheduled events in order, a clock time earlier than
    the previous one starts a new day. ASSUMPTION: no hop or halt lasts 24 h or more.
    Times are minutes after 00:00 IST on the run date (the date the run starts).
R5  Origin and terminus. The origin's arrival and the terminus's departure carry no
    meaning; they are set equal to the departure / arrival of the same stop.
R6  Unknown stations (TMA) are kept with an empty zone and ``station_known`` = 0.
R7  Stations not on that train's timetable route are kept with ``on_route`` = 0.
R8  Delay = arr_delay (identical to dep_delay in every row). 0 means "0 to 1 minute
    late, or early": the source never records early running or a 1-minute delay.

Standard library only.
"""

from __future__ import annotations

import csv
import json
from collections import Counter, defaultdict
from pathlib import Path

from raahi.intelligence.delay_inspection import (
    DELAY_CSV, TIMETABLE_CSV, ZONES_JSON, MINUTES_PER_DAY, parse_clock, parse_delay_number,
)

OBSERVATION_COLUMNS = [
    "train", "run_date", "stop_seq", "station", "zone",
    "sch_arr_min", "sch_dep_min", "delay_min", "act_arr_min", "act_dep_min",
    "prev_station", "delay_increment_min",
    "is_origin", "is_terminus", "station_known", "on_route", "tt_placeholder",
]
PLACEHOLDER_SHARE = 0.5  # timetable train is broken if one arrival time covers > 50% of its stops


def load_route_order(timetable_path: Path) -> tuple[dict[str, dict[str, int]], set[str]]:
    """Repaired stop order per train (R2) and the set of trains with placeholder times (R1)."""
    by_train: dict[str, list[dict]] = defaultdict(list)
    with timetable_path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            by_train[row["trainNumber"]].append(row)

    order: dict[str, dict[str, int]] = {}
    placeholder: set[str] = set()
    for train, rows in by_train.items():
        rows.sort(key=lambda r: (int(r["distance"]), int(r["stnSerialNumber"])))
        seq: dict[str, int] = {}
        for r in rows:
            seq.setdefault(r["station_code"], len(seq))
        order[train] = seq
        top = Counter(r["arrivalTime"] for r in rows).most_common(1)[0][1]
        if len(rows) > 2 and top / len(rows) > PLACEHOLDER_SHARE:
            placeholder.add(train)
    return order, placeholder


def _build_run(train: str, date: str, rows: list[dict], zones: dict[str, str],
               route: dict[str, int], placeholder: bool) -> list[dict]:
    out = []
    day = 0
    prev_clock = None

    def absolute(clock: int) -> int:
        nonlocal day, prev_clock
        if prev_clock is not None and clock < prev_clock:
            day += 1
        prev_clock = clock
        return day * MINUTES_PER_DAY + clock

    n = len(rows)
    prev_station, prev_delay = "", None
    for i, row in enumerate(rows):
        is_origin, is_terminus = i == 0, i == n - 1
        arr_clock, dep_clock = parse_clock(row["sch_arr"]), parse_clock(row["sch_dep"])
        if is_origin:
            sch_dep = absolute(dep_clock)
            sch_arr = sch_dep
        elif is_terminus:
            sch_arr = absolute(arr_clock)
            sch_dep = sch_arr
        else:
            sch_arr = absolute(arr_clock)
            sch_dep = absolute(dep_clock)
        delay = parse_delay_number(row["arr_delay"])
        station = row["station"]
        out.append({
            "train": train,
            "run_date": date,
            "stop_seq": i + 1,
            "station": station,
            "zone": zones.get(station, ""),
            "sch_arr_min": sch_arr,
            "sch_dep_min": sch_dep,
            "delay_min": delay,
            "act_arr_min": sch_arr + delay,
            "act_dep_min": sch_dep + delay,
            "prev_station": prev_station,
            "delay_increment_min": "" if prev_delay is None else delay - prev_delay,
            "is_origin": int(is_origin),
            "is_terminus": int(is_terminus),
            "station_known": int(station in zones),
            "on_route": int(station in route),
            "tt_placeholder": int(placeholder),
        })
        prev_station, prev_delay = station, delay
    return out


def build_observations(data_dir: Path, out_path: Path) -> dict:
    """Stream the delay CSV run by run and write the observation table. Returns a summary."""
    with (data_dir / ZONES_JSON).open(encoding="utf-8") as fh:
        zones = json.load(fh)
    order, placeholder = load_route_order(data_dir / TIMETABLE_CSV)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    summary = Counter()
    with (data_dir / DELAY_CSV).open(newline="", encoding="utf-8") as src, \
            out_path.open("w", newline="", encoding="utf-8") as dst:
        writer = csv.DictWriter(dst, fieldnames=OBSERVATION_COLUMNS, lineterminator="\n")
        writer.writeheader()
        current, rows = None, []

        def flush():
            train, date = current
            built = _build_run(train, date, rows, zones, order.get(train, {}), train in placeholder)
            writer.writerows(built)
            summary["runs"] += 1
            summary["rows"] += len(built)
            summary["unknown_station_rows"] += sum(1 for r in built if not r["station_known"])
            summary["off_route_rows"] += sum(1 for r in built if not r["on_route"])
            summary["placeholder_train_rows"] += sum(r["tt_placeholder"] for r in built)

        for row in csv.DictReader(src):
            key = (row["train"], row["date"])
            if key != current:
                if current is not None:
                    flush()
                current, rows = key, []
            rows.append(row)
        if current is not None:
            flush()
    summary["placeholder_trains"] = len(placeholder)
    return dict(summary)


def validate_observations(path: Path, route_order: dict[str, dict[str, int]]) -> dict:
    """Checks on the built table. All must hold for the table to be used downstream."""
    keys_station: set = set()
    keys_seq: set = set()
    dup_station = dup_seq = 0
    bad_delay = 0
    increment_mismatch = 0
    time_backwards = 0
    order_violation_runs: set = set()
    runs: set = set()
    max_offset_days = Counter()
    unknown_without_flag = 0
    increments = 0
    first_rows_with_increment = 0
    train_sequences: dict[str, set] = defaultdict(set)

    prev = None
    run_positions: list[int] = []
    run_stations: list[str] = []
    run_last_time = 0

    def close(prev_row):
        if prev_row is None:
            return
        if run_positions != sorted(run_positions):
            order_violation_runs.add((prev_row["train"], prev_row["run_date"]))
        max_offset_days[run_last_time // MINUTES_PER_DAY] += 1
        train_sequences[prev_row["train"]].add(tuple(run_stations))

    with path.open(newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            train, date, station = row["train"], row["run_date"], row["station"]
            if prev is None or (train, date) != (prev["train"], prev["run_date"]):
                close(prev)
                runs.add((train, date))
                run_positions, run_stations, last_dep = [], [], None
            k1, k2 = (train, date, station), (train, date, row["stop_seq"])
            dup_station += k1 in keys_station
            dup_seq += k2 in keys_seq
            keys_station.add(k1)
            keys_seq.add(k2)

            delay = int(row["delay_min"])
            if delay < 0:
                bad_delay += 1
            sch_arr, sch_dep = int(row["sch_arr_min"]), int(row["sch_dep_min"])
            if int(row["act_arr_min"]) != sch_arr + delay:
                bad_delay += 1
            if sch_dep < sch_arr or (last_dep is not None and sch_arr < last_dep):
                time_backwards += 1
            last_dep = sch_dep
            run_last_time = sch_dep

            if row["delay_increment_min"] == "":
                pass
            else:
                increments += 1
                if prev is not None and prev["train"] == train and prev["run_date"] == date:
                    if int(row["delay_increment_min"]) != delay - int(prev["delay_min"]):
                        increment_mismatch += 1
            if row["is_origin"] == "1" and row["delay_increment_min"] != "":
                first_rows_with_increment += 1
            if row["zone"] == "" and row["station_known"] == "1":
                unknown_without_flag += 1

            pos = route_order.get(train, {}).get(station)
            if pos is not None:
                run_positions.append(pos)
            run_stations.append(station)
            prev = row
        close(prev)

    trains_with_varying_sequence = sum(1 for s in train_sequences.values() if len(s) > 1)
    return {
        "rows": len(keys_station) + dup_station,
        "runs": len(runs),
        "duplicate_train_date_station": dup_station,
        "duplicate_train_date_seq": dup_seq,
        "bad_delay_rows": bad_delay,
        "schedule_goes_backwards": time_backwards,
        "runs_out_of_route_order": len(order_violation_runs),
        "run_span_days_distribution": dict(sorted(max_offset_days.items())),
        "increments": increments,
        "increment_mismatch": increment_mismatch,
        "origin_rows_with_increment": first_rows_with_increment,
        "unflagged_unknown_stations": unknown_without_flag,
        "trains_with_varying_stop_sequence": trains_with_varying_sequence,
    }


def observation_checks(v: dict) -> list[dict]:
    out = []

    def add(name, ok, detail):
        out.append({"check": name, "status": "PASS" if ok else "FAIL", "detail": detail})

    add("Unique (train, run_date, station) and (train, run_date, stop_seq)",
        v["duplicate_train_date_station"] == 0 and v["duplicate_train_date_seq"] == 0,
        f"{v['duplicate_train_date_station']} / {v['duplicate_train_date_seq']} duplicates")
    add("Delays whole, non-negative, actual = scheduled + delay", v["bad_delay_rows"] == 0,
        f"{v['bad_delay_rows']} bad rows")
    add("Scheduled times never go backwards within a run", v["schedule_goes_backwards"] == 0,
        f"{v['schedule_goes_backwards']} rows")
    add("Stop order agrees with repaired timetable order", v["runs_out_of_route_order"] == 0,
        f"{v['runs_out_of_route_order']} runs out of order")
    add("Delay increments consistent", v["increment_mismatch"] == 0 and v["origin_rows_with_increment"] == 0,
        f"{v['increments']} increments, {v['increment_mismatch']} mismatches")
    add("Unknown stations flagged", v["unflagged_unknown_stations"] == 0,
        f"{v['unflagged_unknown_stations']} unflagged")
    return out
