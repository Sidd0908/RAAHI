#!/usr/bin/env python3
"""CLI wrapper to inspect the raw railway timetable CSV (Person 2)."""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from raahi.journey.timetable_inspection import (  # noqa: E402
    TimetableInspectionReport,
    inspect_timetable_csv,
    reconstruct_train_route,
)

DEFAULT_CSV = (
    REPO_ROOT
    / "data"
    / "raw"
    / "Indian-Railway-Network-and-Delays"
    / "train_routes_Sep2024.csv"
)
DEFAULT_ZONES = (
    REPO_ROOT
    / "data"
    / "raw"
    / "Indian-Railway-Network-and-Delays"
    / "stations_zones_mapping.json"
)


def _format_report(report: TimetableInspectionReport) -> str:
    lines: list[str] = [
        "=== RAAHI Timetable Dataset Inspection ===",
        f"File: {report.file_path}",
        (
            f"Size: {report.file_size_bytes:,} bytes | "
            f"UTF-8 BOM: {report.has_utf8_bom} | "
            f"CRLF lines: {report.crlf_line_count:,} | "
            f"LF-only lines: {report.lf_only_line_count:,}"
        ),
        f"Total rows: {report.total_rows:,}",
        "",
        "--- Schema & Inferred Types ---",
    ]
    for col in report.columns:
        lines.append(
            f"  - {col}: {report.inferred_types.get(col, 'unknown')} "
            f"(missing={report.missing_values.get(col, 0)})"
        )

    lines.extend(["", "--- Sample Records (first 5) ---"])
    for idx, rec in enumerate(report.sample_records, start=1):
        lines.append(f"  [{idx}] {rec}")

    lines.extend(
        [
            "",
            "--- Trains, Stations & Sequences ---",
            f"Unique trains: {report.unique_trains:,}",
            f"  - Leading-zero 5-digit train numbers: {report.leading_zero_train_count:,}",
            f"  - Non-5-digit train numbers: {report.non_5_digit_train_count}",
            f"  - Trains with multiple trainName values: {len(report.trains_with_multiple_names)}",
            f"  - Non-contiguous train blocks in CSV: {len(report.non_contiguous_train_blocks)}",
            f"Unique station codes: {report.unique_station_codes:,}",
            f"Unique non-empty station names: {report.unique_station_names:,}",
            f"Non-canonical (untrimmed/lowercase) station codes: {len(report.non_canonical_station_codes)}",
            "",
            "--- Time Format & Inferred Day Offsets ---",
            f"Explicit day-offset column present: {report.has_explicit_day_offset_column}",
            f"Rows failing HH:MM AM/PM parsing: {report.invalid_time_rows}",
            f"Inferred journey day-span distribution: {report.journey_day_span_counts}",
            (
                "Placeholder-time trains (>2 stops with identical arr/dep): "
                f"{len(report.placeholder_time_trains)} "
                f"(examples: {report.placeholder_time_trains[:5]})"
            ),
            "",
            "--- Data Quality & Consistency Issues ---",
            f"Exact duplicate rows: {report.exact_duplicate_rows}",
            f"Missing station_name rows: {report.missing_values.get('station_name', 0)}",
            (
                "Duplicate (trainNumber, station_code) pairs: "
                f"{len(report.duplicate_train_station_pairs)} trains -> "
                f"{ {k: v[:5] for k, v in report.duplicate_train_station_pairs.items()} }"
            ),
            (
                "Duplicate (trainNumber, stnSerialNumber) pairs: "
                f"{report.duplicate_train_serial_pairs}"
            ),
            f"Trains with serial not starting at 1: {report.non_1_start_serial_trains}",
            f"Trains with serial gaps / non-1..N: {report.serial_gap_trains}",
            f"Trains with distance decreasing in raw CSV order: {report.distance_decrease_raw_order_trains}",
            f"Trains with distance decreasing when sorted by serial: {report.distance_decrease_by_serial_trains}",
            f"station_code mapped to >1 station_name: {len(report.codes_with_multiple_names)}",
        ]
    )
    for code, names in list(report.codes_with_multiple_names.items())[:5]:
        lines.append(f"  - {code}: {names}")

    lines.append(f"station_name mapped to >1 station_code: {len(report.names_with_multiple_codes)}")
    for name, codes in list(report.names_with_multiple_codes.items())[:6]:
        lines.append(f"  - {name}: {codes}")

    if report.stations_missing_in_zones_mapping is not None:
        lines.append(
            f"Timetable stations missing from zones mapping: {len(report.stations_missing_in_zones_mapping)}"
        )
        lines.append(
            f"Zones mapping stations missing from timetable: {len(report.zones_missing_in_timetable or [])}"
        )

    lines.extend(
        [
            "",
            "--- Route Reconstruction Check ---",
            f"Clean trains (no repair needed): {report.reconstructable_clean_trains:,}",
            f"Trains needing repair/deduplication: {report.trains_needing_route_repair}",
        ]
    )
    return "\n".join(lines)


def _format_sample_route(csv_path: Path, train_number: str) -> str:
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        trows = [
            row
            for row in csv.DictReader(handle)
            if row.get("trainNumber", "").strip() == train_number
        ]
    if not trows:
        return f"\nNo rows found for trainNumber={train_number}"
    stops, notes = reconstruct_train_route(trows)
    out = [
        "",
        f"--- Reconstructed Route Sample: Train {train_number} ({trows[0].get('trainName', '')}) ---",
        f"Raw rows: {len(trows)} -> Reconstructed stops: {len(stops)} | Notes: {notes or ['clean']}",
    ]
    preview = stops[:4] + (stops[-3:] if len(stops) > 7 else stops[4:])
    for idx, stop in enumerate(preview):
        if len(stops) > 7 and idx == 4:
            out.append("  ...")
        out.append(
            f"  seq={stop.stop_seq:2d} (raw_serial={stop.raw_serial:2d}) "
            f"{stop.station_code:<5s} {stop.station_name:<24s} "
            f"dist={stop.distance_km:>6.0f}km "
            f"arr={stop.arrival_time} (day+{stop.arr_day_offset}) "
            f"dep={stop.departure_time} (day+{stop.dep_day_offset})"
        )
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect a railway timetable CSV file (Person 2)."
    )
    parser.add_argument(
        "--csv",
        type=Path,
        default=DEFAULT_CSV,
        help="Path to train_routes_Sep2024.csv",
    )
    parser.add_argument(
        "--zones",
        type=Path,
        default=DEFAULT_ZONES,
        help="Optional path to stations_zones_mapping.json",
    )
    parser.add_argument(
        "--train",
        type=str,
        default="12303",
        help="Sample trainNumber to reconstruct and display",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit the inspection report as JSON instead of human-readable text",
    )
    args = parser.parse_args(argv)

    if not args.csv.exists():
        print(f"Error: dataset file not found: {args.csv}", file=sys.stderr)
        return 1

    zones_arg = args.zones if args.zones and args.zones.exists() else None
    report = inspect_timetable_csv(args.csv, zones_path=zones_arg)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(_format_report(report))
        if args.train:
            print(_format_sample_route(args.csv, args.train))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
