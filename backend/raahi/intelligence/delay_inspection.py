"""Inspection of the September 2024 delay dataset.

Reads the raw files from Indian-Railway-Network-and-Delays.zip and measures schema,
encodings, formats, duplicates, station ID consistency, per-date coverage and the
agreement between the CSV and JSON delay files. Nothing here cleans or changes
data; it only reports what the files contain.

Standard library only. Every number in the generated documents comes from these
functions, so rerunning the script on the same files gives the same output.
"""

from __future__ import annotations

import csv
import hashlib
import math
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

DELAY_CSV = "train_routes_delays_Sep2024.csv"
DELAY_JSON = "train_delays_Sep2024.json"
TIMETABLE_CSV = "train_routes_Sep2024.csv"
ZONES_JSON = "stations_zones_mapping.json"

DELAY_COLUMNS = ["train", "date", "station", "sch_arr", "act_arr", "arr_delay",
                 "sch_dep", "act_dep", "dep_delay"]
TIMETABLE_COLUMNS = ["stnSerialNumber", "trainNumber", "trainName", "station_code",
                     "station_name", "distance", "arrivalTime", "departureTime"]

TIME_RE = re.compile(r"^(0[1-9]|1[0-2]):([0-5]\d) (AM|PM)$")
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DMY_DATE_RE = re.compile(r"^(\d{2})-(\d{2})-(\d{4})$")
TRAIN_RE = re.compile(r"^\d{5}$")
STATION_RE = re.compile(r"^[A-Z0-9]{1,5}$")
JSON_DELAY_RE = re.compile(r"^(?:(\d+)H)?\s?(?:(\d+)M)?$")

MINUTES_PER_DAY = 1440
HALF_DAY = 720
QUANTILES = (0.5, 0.8, 0.9, 0.95, 0.99)


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def parse_clock(value: str) -> int | None:
    """'08:05 PM' -> minutes after midnight (1205). None if the format is wrong."""
    m = TIME_RE.match(value)
    if not m:
        return None
    hour = int(m.group(1)) % 12
    if m.group(3) == "PM":
        hour += 12
    return hour * 60 + int(m.group(2))


def parse_delay_number(value: str) -> int | None:
    """CSV delay '15.0' -> 15. None if not a whole, non-negative number."""
    try:
        f = float(value)
    except ValueError:
        return None
    if f < 0 or f != int(f):
        return None
    return int(f)


def parse_json_delay(value: str) -> int | None:
    """JSON delay '1H 05M', '05M', '2H' -> minutes. None if unrecognised."""
    m = JSON_DELAY_RE.match(value.strip())
    if not m or (m.group(1) is None and m.group(2) is None):
        return None
    return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)


def dmy_to_iso(value: str) -> str | None:
    m = DMY_DATE_RE.match(value)
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def clock_gap(scheduled: int, actual: int) -> int:
    """Actual minus scheduled, folded into 0..1439 (the clock has no day)."""
    return (actual - scheduled) % MINUTES_PER_DAY


def quantiles(sorted_values: list[int], qs=QUANTILES) -> dict[str, int | None]:
    """Nearest-rank quantiles on an already sorted list."""
    out: dict[str, int | None] = {}
    n = len(sorted_values)
    for q in qs:
        key = f"p{round(q * 100)}"
        if n == 0:
            out[key] = None
            continue
        rank = max(1, math.ceil(round(q * n, 6)))
        out[key] = sorted_values[min(rank, n) - 1]
    return out


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Encoding / file-level checks
# ---------------------------------------------------------------------------

def inspect_encoding(path: Path) -> dict:
    data = path.read_bytes()
    bom = data.startswith(b"\xef\xbb\xbf")
    try:
        data.decode("utf-8")
        utf8 = True
    except UnicodeDecodeError:
        utf8 = False
    non_ascii = sum(1 for b in data if b > 127)
    crlf = data.count(b"\r\n")
    return {
        "file": path.name,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "utf8_valid": utf8,
        "bom": bom,
        "non_ascii_bytes": non_ascii,
        "crlf_line_endings": crlf,
        "ends_with_newline": data.endswith(b"\n"),
    }


# ---------------------------------------------------------------------------
# Column profiling
# ---------------------------------------------------------------------------

@dataclass
class ColumnProfile:
    name: str
    empty: int = 0
    whitespace_padded: int = 0
    uniques: set = field(default_factory=set)
    example: str | None = None
    format_failures: int = 0
    format_failure_examples: list = field(default_factory=list)

    def observe(self, value: str, valid: bool | None) -> None:
        if value == "":
            self.empty += 1
        elif value != value.strip():
            self.whitespace_padded += 1
        self.uniques.add(value)
        if self.example is None and value != "":
            self.example = value
        if valid is False:
            self.format_failures += 1
            if len(self.format_failure_examples) < 5:
                self.format_failure_examples.append(value)

    def summary(self) -> dict:
        return {
            "column": self.name,
            "empty": self.empty,
            "whitespace_padded": self.whitespace_padded,
            "unique": len(self.uniques),
            "example": self.example,
            "format_failures": self.format_failures,
            "format_failure_examples": self.format_failure_examples,
        }


# ---------------------------------------------------------------------------
# Timetable
# ---------------------------------------------------------------------------

def load_timetable(path: Path) -> dict:
    """Timetable profile plus per-train stop lists used by the delay checks.

    Day offsets are inferred because the file has no day column: walking the stops
    in serial order, a clock time earlier than the previous one starts a new day.
    ASSUMPTION: no single hop or halt lasts 24 hours or more.
    """
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames or []
        rows = list(reader)

    validators = {
        "stnSerialNumber": lambda v: v.isdigit(),
        "trainNumber": lambda v: bool(TRAIN_RE.match(v)),
        "trainName": None,
        "station_code": lambda v: bool(STATION_RE.match(v)),
        "station_name": None,
        "distance": lambda v: v.isdigit(),
        "arrivalTime": lambda v: parse_clock(v) is not None,
        "departureTime": lambda v: parse_clock(v) is not None,
    }
    profiles = {c: ColumnProfile(c) for c in header}
    stops: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        for c in header:
            v = validators.get(c)
            profiles[c].observe(row[c], v(row[c]) if v else None)
        stops[row["trainNumber"]].append(row)

    dup_train_station = Counter((r["trainNumber"], r["station_code"]) for r in rows)
    dup_train_serial = Counter((r["trainNumber"], r["stnSerialNumber"]) for r in rows)
    dup_station_pairs = sorted(k for k, n in dup_train_station.items() if n > 1)
    dup_serial_pairs = sorted(k for k, n in dup_train_serial.items() if n > 1)

    max_day = Counter()
    origin_arr_ne_dep = 0
    terminus_dep_ne_arr = 0
    serial_not_1_to_n = 0
    distance_decreasing = 0
    train_schedule: dict[str, dict] = {}
    for train, lst in stops.items():
        lst.sort(key=lambda r: int(r["stnSerialNumber"]) if r["stnSerialNumber"].isdigit() else 0)
        serials = [r["stnSerialNumber"] for r in lst]
        if serials != [str(i) for i in range(1, len(lst) + 1)]:
            serial_not_1_to_n += 1
        dists = [int(r["distance"]) for r in lst if r["distance"].isdigit()]
        if any(b < a for a, b in zip(dists, dists[1:])):
            distance_decreasing += 1
        if lst[0]["arrivalTime"] != lst[0]["departureTime"]:
            origin_arr_ne_dep += 1
        if lst[-1]["arrivalTime"] != lst[-1]["departureTime"]:
            terminus_dep_ne_arr += 1

        # Event sequence: origin departure, then arrival+departure at each halt,
        # then terminus arrival. Origin arrival / terminus departure are ignored.
        day, prev = 0, None
        order: dict[str, int] = {}
        sched_arr: dict[str, int | None] = {}
        for i, r in enumerate(lst):
            events = []
            if i > 0:
                events.append(parse_clock(r["arrivalTime"]))
            if i < len(lst) - 1:
                events.append(parse_clock(r["departureTime"]))
            for t in events:
                if t is None:
                    continue
                if prev is not None and t < prev:
                    day += 1
                prev = t
            order.setdefault(r["station_code"], i)
            sched_arr[r["station_code"]] = parse_clock(r["arrivalTime"])
        max_day[day] += 1
        train_schedule[train] = {
            "order": order,
            "n_stops": len(lst),
            "n_unique_stations": len(order),
            "max_day_offset": day,
            "arr": {r["station_code"]: r["arrivalTime"] for r in lst},
            "dep": {r["station_code"]: r["departureTime"] for r in lst},
        }

    return {
        "header": header,
        "header_ok": header == TIMETABLE_COLUMNS,
        "rows": len(rows),
        "trains": len(stops),
        "stations": len({r["station_code"] for r in rows}),
        "columns": [profiles[c].summary() for c in header],
        "duplicate_train_station_pairs": len(dup_station_pairs),
        "duplicate_train_station_examples": dup_station_pairs[:5],
        "trains_with_duplicate_station": len({t for t, _ in dup_station_pairs}),
        "duplicate_train_serial_pairs": len(dup_serial_pairs),
        "duplicate_train_serial_examples": dup_serial_pairs[:5],
        "trains_serial_not_1_to_n": serial_not_1_to_n,
        "trains_distance_decreasing": distance_decreasing,
        "origin_arrival_ne_departure": origin_arr_ne_dep,
        "terminus_departure_ne_arrival": terminus_dep_ne_arr,
        "max_day_offset_distribution": dict(sorted(max_day.items())),
        "station_codes": {r["station_code"] for r in rows},
        "train_numbers": set(stops),
        "pairs": set(dup_train_station),
        "schedule": train_schedule,
    }


# ---------------------------------------------------------------------------
# Delay CSV
# ---------------------------------------------------------------------------

def record_digest(train: str, date_iso: str, station: str, sch_arr: str, act_arr: str,
                  arr_delay: int, sch_dep: str, act_dep: str, dep_delay: int) -> int:
    """Order-independent fingerprint of one delay record, shared by CSV and JSON."""
    raw = "|".join([train, date_iso, station, sch_arr, act_arr, str(arr_delay),
                    sch_dep, act_dep, str(dep_delay)]).encode()
    return int.from_bytes(hashlib.blake2b(raw, digest_size=8).digest(), "big")


def inspect_delay_csv(path: Path, timetable: dict, zones: dict[str, str]) -> dict:
    validators = {
        "train": lambda v: bool(TRAIN_RE.match(v)),
        "date": lambda v: bool(ISO_DATE_RE.match(v)),
        "station": lambda v: bool(STATION_RE.match(v)),
        "sch_arr": lambda v: parse_clock(v) is not None,
        "act_arr": lambda v: parse_clock(v) is not None,
        "arr_delay": lambda v: parse_delay_number(v) is not None,
        "sch_dep": lambda v: parse_clock(v) is not None,
        "act_dep": lambda v: parse_clock(v) is not None,
        "dep_delay": lambda v: parse_delay_number(v) is not None,
    }
    schedule = timetable["schedule"]
    tt_pairs = timetable["pairs"]

    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames or []
        profiles = {c: ColumnProfile(c) for c in header}

        rows = 0
        key_counts: Counter = Counter()
        exact_seen: set[int] = set()
        exact_dups = 0
        arr_eq_dep = 0
        gap_vs_delay = Counter()          # 'equal', 'one_minute_recorded_as_zero', 'other'
        gap_other_examples: list = []
        early_running_rows = 0            # actual earlier than scheduled by < 12 h
        delays: list[int] = []
        stations_not_in_tt: Counter = Counter()
        stations_not_in_zones: Counter = Counter()
        pairs_not_in_tt: set = set()
        sch_arr_matches_tt = 0
        sch_dep_matches_tt = 0
        sch_compared = 0
        sch_mismatch_examples: list = []
        rows_per_date: Counter = Counter()
        runs_per_date: Counter = Counter()
        trains_per_date: dict[str, set] = defaultdict(set)
        dates_per_train: dict[str, set] = defaultdict(set)
        run_digests: dict[tuple, list] = {}
        run_order_violations = 0
        run_row_vs_stops = Counter()      # 'full', 'partial', 'more_than_timetable'
        partial_runs_min_share = 1.0
        runs_crossing_midnight = 0
        increments: list[int] = []
        runs_with_increment = 0
        runs_non_contiguous = 0
        seen_runs: set = set()

        current_key = None
        current_rows: list[tuple] = []

        def close_run(key, run_rows):
            nonlocal run_order_violations, partial_runs_min_share, runs_crossing_midnight
            nonlocal runs_with_increment
            train, date = key
            sched = schedule.get(train)
            if sched is None:
                return
            n_tt = sched["n_unique_stations"]
            n = len(run_rows)
            if n == n_tt:
                run_row_vs_stops["full"] += 1
            elif n < n_tt:
                run_row_vs_stops["partial"] += 1
                partial_runs_min_share = min(partial_runs_min_share, n / n_tt)
            else:
                run_row_vs_stops["more_than_timetable"] += 1
            if sched["max_day_offset"] > 0:
                runs_crossing_midnight += 1
            ordered = [(sched["order"].get(st), d) for st, d in run_rows]
            positions = [p for p, _ in ordered if p is not None]
            if positions != sorted(positions):
                run_order_violations += 1
            known = sorted((p, d) for p, d in ordered if p is not None)
            if len(known) >= 2:
                runs_with_increment += 1
                increments.extend(b[1] - a[1] for a, b in zip(known, known[1:]))

        for row in reader:
            rows += 1
            for c in header:
                v = validators.get(c)
                profiles[c].observe(row[c], v(row[c]) if v else None)

            train, date, station = row["train"], row["date"], row["station"]
            key = (train, date, station)
            key_counts[key] += 1
            fp = hash(tuple(row[c] for c in header))
            if fp in exact_seen:
                exact_dups += 1
            exact_seen.add(fp)

            arr_d = parse_delay_number(row["arr_delay"])
            dep_d = parse_delay_number(row["dep_delay"])
            if row["arr_delay"] == row["dep_delay"]:
                arr_eq_dep += 1

            for s_col, a_col, d_val in (("sch_arr", "act_arr", arr_d), ("sch_dep", "act_dep", dep_d)):
                s, a = parse_clock(row[s_col]), parse_clock(row[a_col])
                if s is None or a is None or d_val is None:
                    continue
                gap = clock_gap(s, a)
                if gap == d_val % MINUTES_PER_DAY:
                    gap_vs_delay["equal"] += 1
                elif gap == 1 and d_val == 0:
                    gap_vs_delay["one_minute_recorded_as_zero"] += 1
                else:
                    gap_vs_delay["other"] += 1
                    if len(gap_other_examples) < 5:
                        gap_other_examples.append({k: row[k] for k in header})
                if gap > HALF_DAY and d_val < HALF_DAY:
                    early_running_rows += 1

            if arr_d is not None:
                delays.append(arr_d)

            if station not in timetable["station_codes"]:
                stations_not_in_tt[station] += 1
            if station not in zones:
                stations_not_in_zones[station] += 1
            if (train, station) not in tt_pairs:
                pairs_not_in_tt.add((train, station))
            sched = schedule.get(train)
            if sched and station in sched["arr"]:
                sch_compared += 1
                sch_arr_matches_tt += row["sch_arr"] == sched["arr"][station]
                sch_dep_matches_tt += row["sch_dep"] == sched["dep"][station]
                if (row["sch_arr"] != sched["arr"][station] and len(sch_mismatch_examples) < 5
                        and train not in {e["train"] for e in sch_mismatch_examples}):
                    sch_mismatch_examples.append({
                        "train": train, "date": date, "station": station,
                        "delay_file_sch_arr": row["sch_arr"],
                        "timetable_arrival": sched["arr"][station]})

            rows_per_date[date] += 1
            trains_per_date[date].add(train)
            dates_per_train[train].add(date)

            if arr_d is not None and dep_d is not None:
                d = run_digests.setdefault((train, date), [0, 0])
                d[0] += 1
                d[1] = (d[1] + record_digest(train, date, station, row["sch_arr"], row["act_arr"],
                                             arr_d, row["sch_dep"], row["act_dep"], dep_d)) % (1 << 64)

            run_key = (train, date)
            if run_key != current_key:
                if current_key is not None:
                    close_run(current_key, current_rows)
                if run_key in seen_runs:
                    runs_non_contiguous += 1
                seen_runs.add(run_key)
                runs_per_date[date] += 1
                current_key, current_rows = run_key, []
            current_rows.append((station, arr_d if arr_d is not None else 0))
        if current_key is not None:
            close_run(current_key, current_rows)

    delays.sort()
    increments.sort()
    dup_keys = sum(1 for n in key_counts.values() if n > 1)
    dates_hist = Counter()
    for t, ds in dates_per_train.items():
        n = len(ds)
        bucket = ("1" if n == 1 else "2-4" if n < 5 else "5-9" if n < 10 else
                  "10-19" if n < 20 else "20-29" if n < 30 else "30")
        dates_hist[bucket] += 1

    def share(pred):
        return sum(1 for x in increments if pred(x))

    return {
        "header": header,
        "header_ok": header == DELAY_COLUMNS,
        "rows": rows,
        "columns": [profiles[c].summary() for c in header],
        "trains": len(dates_per_train),
        "stations": len({k[2] for k in key_counts}),
        "runs": len(seen_runs),
        "dates": sorted(rows_per_date),
        "exact_duplicate_rows": exact_dups,
        "duplicate_keys_train_date_station": dup_keys,
        "arr_delay_equals_dep_delay_rows": arr_eq_dep,
        "gap_vs_delay": dict(gap_vs_delay),
        "gap_vs_delay_other_examples": gap_other_examples,
        "early_running_rows": early_running_rows,
        "delay_min": delays[0] if delays else None,
        "delay_max": delays[-1] if delays else None,
        "delay_mean": round(sum(delays) / len(delays), 2) if delays else None,
        "delay_quantiles": quantiles(delays),
        "delay_zero_rows": sum(1 for x in delays if x == 0),
        "delay_value_1_rows": sum(1 for x in delays if x == 1),
        "delay_over": {f">{t}": sum(1 for x in delays if x > t) for t in (60, 180, 720, 1440)},
        "stations_not_in_timetable": dict(stations_not_in_tt),
        "stations_not_in_zones": dict(stations_not_in_zones),
        "train_station_pairs": len({(k[0], k[2]) for k in key_counts}),
        "train_station_pairs_not_in_timetable": sorted(pairs_not_in_tt),
        "trains_not_in_timetable": sorted(set(dates_per_train) - timetable["train_numbers"]),
        "timetable_trains_without_delays": len(timetable["train_numbers"] - set(dates_per_train)),
        "sch_compared": sch_compared,
        "sch_arr_matches_timetable": sch_arr_matches_tt,
        "sch_dep_matches_timetable": sch_dep_matches_tt,
        "sch_mismatch_examples": sch_mismatch_examples,
        "rows_per_date": dict(sorted(rows_per_date.items())),
        "runs_per_date": dict(sorted(runs_per_date.items())),
        "trains_per_date": {d: len(s) for d, s in sorted(trains_per_date.items())},
        "dates_per_train_histogram": {b: dates_hist.get(b, 0)
                                      for b in ("1", "2-4", "5-9", "10-19", "20-29", "30")},
        "runs_non_contiguous": runs_non_contiguous,
        "run_rows_vs_timetable": dict(run_row_vs_stops),
        "partial_runs_min_share": round(partial_runs_min_share, 3),
        "runs_order_differs_from_timetable": run_order_violations,
        "runs_on_trains_crossing_midnight": runs_crossing_midnight,
        "runs_with_increment": runs_with_increment,
        "increments": len(increments),
        "increment_quantiles": quantiles(increments, (0.01, 0.1, 0.5, 0.9, 0.99)),
        "increment_negative": share(lambda x: x < 0),
        "increment_zero": share(lambda x: x == 0),
        "increment_positive": share(lambda x: x > 0),
        "_run_digests": run_digests,
    }


# ---------------------------------------------------------------------------
# Delay JSON and CSV/JSON agreement
# ---------------------------------------------------------------------------

def inspect_delay_json(path: Path, csv_run_digests: dict) -> dict:
    with path.open(encoding="utf-8") as fh:
        data = json.load(fh)

    train_dates = 0
    empty_train_dates = 0
    empty_per_date: Counter = Counter()
    records = 0
    bad_shape = 0
    bad_delay = 0
    bad_date = 0
    delay_formats: Counter = Counter()
    arr_eq_dep = 0
    dates_seen: set = set()
    digests: dict[tuple, list] = {}

    for train, by_date in data.items():
        for dmy, by_station in by_date.items():
            train_dates += 1
            date = dmy_to_iso(dmy)
            if date is None:
                bad_date += 1
                continue
            dates_seen.add(date)
            if not by_station:
                empty_train_dates += 1
                empty_per_date[date] += 1
                continue
            for station, v in by_station.items():
                records += 1
                if not isinstance(v, list) or len(v) != 6:
                    bad_shape += 1
                    continue
                sch_arr, act_arr, arr_raw, sch_dep, act_dep, dep_raw = v
                delay_formats[re.sub(r"\d", "9", arr_raw)] += 1
                arr_d, dep_d = parse_json_delay(arr_raw), parse_json_delay(dep_raw)
                if arr_d is None or dep_d is None:
                    bad_delay += 1
                    continue
                if arr_d == dep_d:
                    arr_eq_dep += 1
                d = digests.setdefault((train, date), [0, 0])
                d[0] += 1
                d[1] = (d[1] + record_digest(train, date, station, sch_arr, act_arr, arr_d,
                                             sch_dep, act_dep, dep_d)) % (1 << 64)

    only_json = sorted(set(digests) - set(csv_run_digests))
    only_csv = sorted(set(csv_run_digests) - set(digests))
    differing = sorted(k for k in set(digests) & set(csv_run_digests)
                       if digests[k] != csv_run_digests[k])
    return {
        "trains": len(data),
        "train_dates": train_dates,
        "empty_train_dates": empty_train_dates,
        "empty_train_dates_per_date": dict(sorted(empty_per_date.items())),
        "dates": sorted(dates_seen),
        "records": records,
        "bad_record_shape": bad_shape,
        "bad_delay_string": bad_delay,
        "bad_date_key": bad_date,
        "delay_string_formats": dict(delay_formats.most_common()),
        "arr_delay_equals_dep_delay_records": arr_eq_dep,
        "runs_only_in_json": len(only_json),
        "runs_only_in_csv": len(only_csv),
        "runs_with_different_records": len(differing),
        "mismatch_examples": (only_json + only_csv + differing)[:5],
        "identical_to_csv": not (only_json or only_csv or differing),
    }


def load_zones(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        zones = json.load(fh)
    return {"mapping": zones, "stations": len(zones),
            "zone_counts": dict(Counter(zones.values()).most_common())}


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

REQUIRED_FILES = (DELAY_CSV, DELAY_JSON, TIMETABLE_CSV, ZONES_JSON)


def run_inspection(data_dir: Path) -> dict:
    missing = [f for f in REQUIRED_FILES if not (data_dir / f).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing dataset files in {data_dir}: {', '.join(missing)}")

    files = [inspect_encoding(data_dir / f) for f in REQUIRED_FILES]
    zones = load_zones(data_dir / ZONES_JSON)
    timetable = load_timetable(data_dir / TIMETABLE_CSV)
    delay_csv = inspect_delay_csv(data_dir / DELAY_CSV, timetable, zones["mapping"])
    delay_json = inspect_delay_json(data_dir / DELAY_JSON, delay_csv.pop("_run_digests"))

    tt_public = {k: v for k, v in timetable.items()
                 if k not in ("station_codes", "train_numbers", "pairs", "schedule")}
    tt_public["stations_not_in_zones"] = sorted(timetable["station_codes"] - set(zones["mapping"]))
    zones_public = {k: v for k, v in zones.items() if k != "mapping"}
    zones_public["zone_stations_not_in_timetable"] = len(set(zones["mapping"]) - timetable["station_codes"])

    result = {"files": files, "timetable": tt_public, "zones": zones_public,
              "delay_csv": delay_csv, "delay_json": delay_json}
    result["checks"] = evaluate_checks(result)
    return result


def evaluate_checks(r: dict) -> list[dict]:
    """PASS / WARN / FAIL lines for the report. FAIL means the data cannot be used as is."""
    c, j, t = r["delay_csv"], r["delay_json"], r["timetable"]
    fmt_fail = sum(col["format_failures"] for col in c["columns"])
    empty = sum(col["empty"] for col in c["columns"])
    out = []

    def add(name, status, detail):
        out.append({"check": name, "status": status, "detail": detail})

    add("Delay CSV header", "PASS" if c["header_ok"] else "FAIL", ", ".join(c["header"]))
    add("All files valid UTF-8", "PASS" if all(f["utf8_valid"] for f in r["files"]) else "FAIL",
        "; ".join(f"{f['file']}: BOM={f['bom']}, non-ASCII bytes={f['non_ascii_bytes']}, "
                  f"CRLF={f['crlf_line_endings']}" for f in r["files"]))
    add("No empty cells in delay CSV", "PASS" if empty == 0 else "WARN", f"{empty} empty cells")
    add("Delay CSV field formats", "PASS" if fmt_fail == 0 else "FAIL", f"{fmt_fail} cells fail format")
    add("No duplicate (train, date, station)",
        "PASS" if c["duplicate_keys_train_date_station"] == 0 else "FAIL",
        f"{c['duplicate_keys_train_date_station']} duplicate keys, {c['exact_duplicate_rows']} exact duplicate rows")
    other = c["gap_vs_delay"].get("other", 0)
    one_min = c["gap_vs_delay"].get("one_minute_recorded_as_zero", 0)
    add("Delay column agrees with clock times",
        "FAIL" if other else "WARN" if one_min else "PASS",
        f"{c['gap_vs_delay']} (compared per arrival and per departure)")
    add("arr_delay differs from dep_delay somewhere",
        "WARN" if c["arr_delay_equals_dep_delay_rows"] == c["rows"] else "PASS",
        f"{c['arr_delay_equals_dep_delay_rows']} of {c['rows']} rows have identical values")
    add("Early running visible", "WARN" if c["early_running_rows"] == 0 else "PASS",
        f"{c['early_running_rows']} rows with actual earlier than scheduled; min delay = {c['delay_min']}")
    add("Delay stations exist in timetable", "PASS" if not c["stations_not_in_timetable"] else "WARN",
        f"missing: {c['stations_not_in_timetable'] or 'none'}")
    add("Delay stations exist in zone mapping", "PASS" if not c["stations_not_in_zones"] else "WARN",
        f"missing: {c['stations_not_in_zones'] or 'none'}")
    add("(train, station) pairs exist in timetable",
        "PASS" if not c["train_station_pairs_not_in_timetable"] else "WARN",
        f"{len(c['train_station_pairs_not_in_timetable'])} of {c['train_station_pairs']}: "
        f"{c['train_station_pairs_not_in_timetable']}")
    add("Scheduled times match timetable",
        "PASS" if c["sch_arr_matches_timetable"] == c["sch_compared"] else "WARN",
        f"sch_arr {c['sch_arr_matches_timetable']}/{c['sch_compared']}, "
        f"sch_dep {c['sch_dep_matches_timetable']}/{c['sch_compared']}")
    add("Rows of a run are contiguous and in timetable order",
        "PASS" if c["runs_non_contiguous"] == 0 and c["runs_order_differs_from_timetable"] == 0 else "WARN",
        f"{c['runs_non_contiguous']} non-contiguous runs, "
        f"{c['runs_order_differs_from_timetable']} runs out of timetable order")
    add("Every September 2024 date present", "PASS" if len(c["dates"]) == 30 else "WARN",
        f"{len(c['dates'])} dates, {c['dates'][0]} to {c['dates'][-1]}")
    add("Delay increment between stations computable",
        "PASS" if c["runs_with_increment"] > 0 else "FAIL",
        f"{c['runs_with_increment']} of {c['runs']} runs, {c['increments']} increments")
    add("JSON delay file identical to CSV", "PASS" if j["identical_to_csv"] else "WARN",
        f"{j['records']} JSON records vs {c['rows']} CSV rows; "
        f"runs only in JSON {j['runs_only_in_json']}, only in CSV {j['runs_only_in_csv']}, "
        f"different {j['runs_with_different_records']}")
    add("Timetable has no duplicate (train, station)",
        "PASS" if t["duplicate_train_station_pairs"] == 0 else "WARN",
        f"{t['duplicate_train_station_pairs']} pairs in {t['trains_with_duplicate_station']} trains: "
        f"{t['duplicate_train_station_examples']}")
    return out
