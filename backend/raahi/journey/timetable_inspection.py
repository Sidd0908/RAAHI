"""Reusable timetable CSV inspection utility for Person 2 (journey layer).

Inspects raw railway timetable CSV files (such as ``train_routes_Sep2024.csv``)
without mutating source data or depending on third-party packages.
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

TIME_12H_RE = re.compile(r"^(\d{2}):(\d{2}) (AM|PM)$")
NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


@dataclass(frozen=True)
class ReconstructedStop:
    """Single stop in a reconstructed train route."""

    stop_seq: int
    raw_serial: int
    station_code: str
    station_name: str
    distance_km: float
    arrival_time: str
    departure_time: str
    arr_min_from_origin_day0: int | None
    dep_min_from_origin_day0: int | None
    arr_day_offset: int | None
    dep_day_offset: int | None


@dataclass(frozen=True)
class TimetableInspectionReport:
    """Structured summary produced by inspecting a timetable CSV."""

    file_path: str
    file_size_bytes: int
    has_utf8_bom: bool
    crlf_line_count: int
    lf_only_line_count: int
    columns: list[str]
    inferred_types: dict[str, str]
    total_rows: int
    sample_records: list[dict[str, str]]
    unique_trains: int
    leading_zero_train_count: int
    non_5_digit_train_count: int
    trains_with_multiple_names: dict[str, list[str]]
    non_contiguous_train_blocks: list[str]
    unique_station_codes: int
    unique_station_names: int
    non_canonical_station_codes: list[str]
    missing_values: dict[str, int]
    missing_station_name_examples: list[dict[str, str]]
    exact_duplicate_rows: int
    duplicate_train_station_pairs: dict[str, list[str]]
    duplicate_train_serial_pairs: dict[str, list[int]]
    non_1_start_serial_trains: list[str]
    serial_gap_trains: list[str]
    distance_decrease_raw_order_trains: list[str]
    distance_decrease_by_serial_trains: list[str]
    invalid_time_rows: int
    has_explicit_day_offset_column: bool
    journey_day_span_counts: dict[int, int]
    placeholder_time_trains: list[str]
    codes_with_multiple_names: dict[str, dict[str, int]]
    names_with_multiple_codes: dict[str, dict[str, int]]
    stations_missing_in_zones_mapping: list[str] | None
    zones_missing_in_timetable: list[str] | None
    reconstructable_clean_trains: int
    trains_needing_route_repair: dict[str, list[str]]

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable dictionary representation."""
        return asdict(self)


def parse_clock_time_12h(value: str) -> int | None:
    """Parse ``HH:MM AM/PM`` into minutes since 00:00 (0..1439), or ``None``."""
    match = TIME_12H_RE.match(value.strip())
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2))
    meridiem = match.group(3)
    if not (1 <= hour <= 12 and 0 <= minute <= 59):
        return None
    hour_24 = hour % 12
    if meridiem == "PM":
        hour_24 += 12
    return hour_24 * 60 + minute


def _parse_number(value: str) -> float | None:
    text = value.strip()
    if not NUMBER_RE.match(text):
        return None
    return float(text)


def _parse_int(value: str, default: int = 0) -> int:
    parsed = _parse_number(value)
    return int(parsed) if parsed is not None else default


def _infer_column_type(values: list[str]) -> str:
    non_empty = [v.strip() for v in values if v.strip()]
    if not non_empty:
        return "empty"
    if all(v.isdigit() for v in non_empty):
        # Preserve identifiers like trainNumber with leading zeros as text.
        if any(len(v) > 1 and v.startswith("0") for v in non_empty):
            return "string (zero-padded numeric id)"
        return "integer"
    if all(_parse_number(v) is not None for v in non_empty):
        return "float"
    if all(parse_clock_time_12h(v) is not None for v in non_empty):
        return "time_12h (HH:MM AM/PM)"
    return "string"


def _count_clock_rollovers(rows: list[dict[str, str]]) -> int:
    """Count midnight day rollovers when walking clock times sequentially."""
    rollovers = 0
    prev_abs_min: int | None = None
    day_offset = 0
    for row in rows:
        for field in ("arrivalTime", "departureTime"):
            tod = parse_clock_time_12h(row.get(field, ""))
            if tod is None:
                continue
            candidate = day_offset * 1440 + tod
            if prev_abs_min is not None and candidate < prev_abs_min:
                day_offset += 1
                rollovers += 1
                candidate = day_offset * 1440 + tod
            prev_abs_min = candidate
    return rollovers


def _deduplicate_ordered_stops(
    ordered: list[tuple[int, dict[str, str]]],
) -> tuple[list[dict[str, str]], list[str]]:
    """Keep one occurrence per station_code, preferring fewer false day rollovers."""
    positions_by_code: dict[str, list[int]] = defaultdict(list)
    for pos, (_, row) in enumerate(ordered):
        code = row.get("station_code", "").strip()
        positions_by_code[code].append(pos)

    chosen_pos: dict[str, int] = {
        code: positions[0] for code, positions in positions_by_code.items()
    }
    duplicate_codes = [c for c, positions in positions_by_code.items() if len(positions) > 1]

    # When a single repeated station has a copied timestamp on an earlier row
    # (e.g., 17029/17030 HG), switching to the later occurrence removes the
    # backward clock inversion and avoids a spurious +1 day rollover.
    if duplicate_codes and len(duplicate_codes) < len(positions_by_code):
        for code in duplicate_codes:
            current_indices = sorted(chosen_pos.values())
            best_pos = chosen_pos[code]
            best_rollovers = _count_clock_rollovers(
                [ordered[i][1] for i in current_indices]
            )
            for alt_pos in positions_by_code[code][1:]:
                trial_map = dict(chosen_pos)
                trial_map[code] = alt_pos
                trial_indices = sorted(trial_map.values())
                trial_rollovers = _count_clock_rollovers(
                    [ordered[i][1] for i in trial_indices]
                )
                if trial_rollovers < best_rollovers:
                    best_rollovers = trial_rollovers
                    best_pos = alt_pos
            chosen_pos[code] = best_pos

    selected_set = set(chosen_pos.values())
    deduped: list[dict[str, str]] = []
    dropped_dups: list[str] = []
    for pos, (_, row) in enumerate(ordered):
        code = row.get("station_code", "").strip()
        if pos in selected_set:
            deduped.append(row)
        else:
            dropped_dups.append(code)
    return deduped, dropped_dups


def reconstruct_train_route(
    train_rows: list[dict[str, str]],
) -> tuple[list[ReconstructedStop], list[str]]:
    """Reconstruct an ordered, deduplicated route for a single train.

    Strategy:
    1. Sort stops by ``(distance, stnSerialNumber, csv_index)`` so serial typos
       (e.g., train ``16545``) do not break travel order.
    2. Deduplicate repeated ``station_code`` rows, preferring first occurrence
       unless a later occurrence eliminates a spurious backward clock rollover
       (e.g., ``17029``, ``17030``).
    3. Walk stops sequentially and increment the day offset whenever a clock
       time is earlier than the previous clock time.
    """
    notes: list[str] = []
    indexed = list(enumerate(train_rows))

    raw_dists = [_parse_number(r.get("distance", "")) or 0.0 for _, r in indexed]
    raw_serials = [_parse_int(r.get("stnSerialNumber", "")) for _, r in indexed]
    if raw_dists != sorted(raw_dists):
        notes.append("distance_non_monotonic_in_csv")
    if len(raw_serials) != len(set(raw_serials)):
        notes.append("duplicate_serial_number")
    if raw_serials != sorted(raw_serials):
        notes.append("serial_out_of_order")

    ordered = sorted(
        indexed,
        key=lambda item: (
            _parse_number(item[1].get("distance", "")) or 0.0,
            _parse_int(item[1].get("stnSerialNumber", "")),
            item[0],
        ),
    )

    deduped, dropped_dups = _deduplicate_ordered_stops(ordered)

    if dropped_dups:
        notes.append(f"deduplicated_stations:{len(dropped_dups)}")

    stops: list[ReconstructedStop] = []
    prev_abs_min: int | None = None
    day_offset = 0

    for seq, row in enumerate(deduped, start=1):
        arr_str = row.get("arrivalTime", "").strip()
        dep_str = row.get("departureTime", "").strip()
        arr_tod = parse_clock_time_12h(arr_str)
        dep_tod = parse_clock_time_12h(dep_str)

        arr_abs: int | None = None
        arr_day: int | None = None
        if arr_tod is not None:
            if prev_abs_min is not None and (day_offset * 1440 + arr_tod) < prev_abs_min:
                day_offset += 1
            arr_day = day_offset
            arr_abs = day_offset * 1440 + arr_tod
            prev_abs_min = arr_abs

        dep_abs: int | None = None
        dep_day: int | None = None
        if dep_tod is not None:
            if prev_abs_min is not None and (day_offset * 1440 + dep_tod) < prev_abs_min:
                day_offset += 1
            dep_day = day_offset
            dep_abs = day_offset * 1440 + dep_tod
            prev_abs_min = dep_abs

        dist_val = _parse_number(row.get("distance", ""))
        serial_val = _parse_number(row.get("stnSerialNumber", ""))
        stops.append(
            ReconstructedStop(
                stop_seq=seq,
                raw_serial=int(serial_val) if serial_val is not None else seq,
                station_code=row.get("station_code", "").strip(),
                station_name=row.get("station_name", "").strip(),
                distance_km=dist_val if dist_val is not None else 0.0,
                arrival_time=arr_str,
                departure_time=dep_str,
                arr_min_from_origin_day0=arr_abs,
                dep_min_from_origin_day0=dep_abs,
                arr_day_offset=arr_day,
                dep_day_offset=dep_day,
            )
        )

    return stops, notes


def inspect_timetable_csv(
    csv_path: str | Path,
    zones_path: str | Path | None = None,
    sample_limit: int = 5,
) -> TimetableInspectionReport:
    """Inspect a railway timetable CSV file and return a structured report."""
    path = Path(csv_path)
    raw_bytes = path.read_bytes()
    has_utf8_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
    lines = raw_bytes.splitlines(keepends=True)
    crlf_count = sum(1 for line in lines if line.endswith(b"\r\n"))
    lf_only_count = sum(
        1 for line in lines if line.endswith(b"\n") and not line.endswith(b"\r\n")
    )

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        columns = list(reader.fieldnames or [])
        rows = list(reader)

    inferred_types = {
        col: _infer_column_type([r.get(col, "") for r in rows]) for col in columns
    }
    missing_values = {
        col: sum(1 for r in rows if not r.get(col, "").strip()) for col in columns
    }
    missing_station_name_examples = [
        r for r in rows if not r.get("station_name", "").strip()
    ][:10]

    exact_duplicate_rows = len(rows) - len(
        {tuple(r.get(c, "") for c in columns) for r in rows}
    )

    rows_by_train: dict[str, list[dict[str, str]]] = defaultdict(list)
    seen_trains: set[str] = set()
    prev_train: str | None = None
    non_contiguous: set[str] = set()
    code_to_names: dict[str, Counter[str]] = defaultdict(Counter)
    name_to_codes: dict[str, Counter[str]] = defaultdict(Counter)
    non_canonical_codes: set[str] = set()
    invalid_time_rows = 0

    for row in rows:
        raw_train = row.get("trainNumber", "")
        train = raw_train.strip()
        rows_by_train[train].append(row)

        if train != prev_train:
            if train in seen_trains:
                non_contiguous.add(train)
            seen_trains.add(train)
            prev_train = train

        raw_code = row.get("station_code", "")
        code = raw_code.strip()
        if raw_code != code.upper():
            non_canonical_codes.add(raw_code)

        name = row.get("station_name", "").strip()
        code_to_names[code][name] += 1
        if name:
            name_to_codes[name][code] += 1

        if (
            parse_clock_time_12h(row.get("arrivalTime", "")) is None
            or parse_clock_time_12h(row.get("departureTime", "")) is None
        ):
            invalid_time_rows += 1

    leading_zero_trains = sum(1 for t in rows_by_train if t.startswith("0"))
    non_5_digit_trains = sum(
        1 for t in rows_by_train if not (len(t) == 5 and t.isdigit())
    )

    trains_with_multiple_names: dict[str, list[str]] = {}
    duplicate_train_station_pairs: dict[str, list[str]] = {}
    duplicate_train_serial_pairs: dict[str, list[int]] = {}
    non_1_start_serial_trains: list[str] = []
    serial_gap_trains: list[str] = []
    distance_decrease_raw_order_trains: list[str] = []
    distance_decrease_by_serial_trains: list[str] = []
    placeholder_time_trains: list[str] = []
    journey_day_span_counts: Counter[int] = Counter()
    reconstructable_clean_trains = 0
    trains_needing_route_repair: dict[str, list[str]] = {}

    for train, trows in rows_by_train.items():
        names = sorted({r.get("trainName", "").strip() for r in trows})
        if len(names) > 1:
            trains_with_multiple_names[train] = names

        codes = [r.get("station_code", "").strip() for r in trows]
        dup_codes = sorted(c for c, cnt in Counter(codes).items() if cnt > 1)
        if dup_codes:
            duplicate_train_station_pairs[train] = dup_codes

        serials = [_parse_int(r.get("stnSerialNumber", "")) for r in trows]
        dup_serials = sorted(s for s, cnt in Counter(serials).items() if cnt > 1)
        if dup_serials:
            duplicate_train_serial_pairs[train] = dup_serials
        if serials and min(serials) != 1:
            non_1_start_serial_trains.append(train)
        if sorted(serials) != list(range(1, len(trows) + 1)):
            serial_gap_trains.append(train)

        dists_raw = [_parse_number(r.get("distance", "")) or 0.0 for r in trows]
        if dists_raw != sorted(dists_raw):
            distance_decrease_raw_order_trains.append(train)

        by_serial = sorted(
            trows,
            key=lambda r: _parse_int(r.get("stnSerialNumber", "")),
        )
        dists_by_serial = [
            _parse_number(r.get("distance", "")) or 0.0 for r in by_serial
        ]
        if dists_by_serial != sorted(dists_by_serial):
            distance_decrease_by_serial_trains.append(train)

        time_pairs = {
            (r.get("arrivalTime", "").strip(), r.get("departureTime", "").strip())
            for r in trows
        }
        if len(trows) > 2 and len(time_pairs) == 1:
            placeholder_time_trains.append(train)

        stops, notes = reconstruct_train_route(trows)
        if notes:
            trains_needing_route_repair[train] = notes
        else:
            reconstructable_clean_trains += 1

        if stops and stops[-1].dep_day_offset is not None:
            journey_day_span_counts[stops[-1].dep_day_offset] += 1

    codes_with_multiple_names = {
        code: dict(counts)
        for code, counts in code_to_names.items()
        if len({n for n in counts if n}) > 1
    }
    names_with_multiple_codes = {
        name: dict(counts)
        for name, counts in name_to_codes.items()
        if len(counts) > 1
    }

    stations_missing_in_zones: list[str] | None = None
    zones_missing_in_tt: list[str] | None = None
    if zones_path is not None:
        zpath = Path(zones_path)
        if zpath.exists():
            zones_data = json.loads(zpath.read_text(encoding="utf-8"))
            if isinstance(zones_data, dict):
                tt_codes = set(code_to_names.keys())
                z_codes = set(zones_data.keys())
                stations_missing_in_zones = sorted(tt_codes - z_codes)
                zones_missing_in_tt = sorted(z_codes - tt_codes)

    lower_cols = {c.lower() for c in columns}
    has_day_col = any("day" in c or "offset" in c for c in lower_cols)

    return TimetableInspectionReport(
        file_path=str(path),
        file_size_bytes=path.stat().st_size,
        has_utf8_bom=has_utf8_bom,
        crlf_line_count=crlf_count,
        lf_only_line_count=lf_only_count,
        columns=columns,
        inferred_types=inferred_types,
        total_rows=len(rows),
        sample_records=rows[:sample_limit],
        unique_trains=len(rows_by_train),
        leading_zero_train_count=leading_zero_trains,
        non_5_digit_train_count=non_5_digit_trains,
        trains_with_multiple_names=trains_with_multiple_names,
        non_contiguous_train_blocks=sorted(non_contiguous),
        unique_station_codes=len(code_to_names),
        unique_station_names=len(name_to_codes),
        non_canonical_station_codes=sorted(non_canonical_codes),
        missing_values=missing_values,
        missing_station_name_examples=missing_station_name_examples,
        exact_duplicate_rows=exact_duplicate_rows,
        duplicate_train_station_pairs=duplicate_train_station_pairs,
        duplicate_train_serial_pairs=duplicate_train_serial_pairs,
        non_1_start_serial_trains=sorted(non_1_start_serial_trains),
        serial_gap_trains=sorted(serial_gap_trains),
        distance_decrease_raw_order_trains=sorted(distance_decrease_raw_order_trains),
        distance_decrease_by_serial_trains=sorted(distance_decrease_by_serial_trains),
        invalid_time_rows=invalid_time_rows,
        has_explicit_day_offset_column=has_day_col,
        journey_day_span_counts=dict(sorted(journey_day_span_counts.items())),
        placeholder_time_trains=sorted(placeholder_time_trains),
        codes_with_multiple_names=codes_with_multiple_names,
        names_with_multiple_codes=names_with_multiple_codes,
        stations_missing_in_zones_mapping=stations_missing_in_zones,
        zones_missing_in_timetable=zones_missing_in_tt,
        reconstructable_clean_trains=reconstructable_clean_trains,
        trains_needing_route_repair=trains_needing_route_repair,
    )
