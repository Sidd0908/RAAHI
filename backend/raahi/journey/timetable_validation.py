"""Reusable broken-timetable detection and schedule validation (Person 2).

Flags missing arrival/departure times, invalid time formats, impossible or
inconsistent time sequences, invalid day offsets, and placeholder/broken records
without mutating source datasets.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Any, Iterable, Mapping

from raahi.journey.time_utils import parse_railway_time
from raahi.journey.timetable_index import TimetableIndex, TrainSchedule


@dataclass(frozen=True)
class TimetableIssue:
    """Single quality or validity issue detected in a timetable schedule or row."""

    code: str
    severity: str  # "error" | "warning"
    message: str
    train_number: str
    stop_seq: int | None = None
    station_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TrainValidationResult:
    """Validation outcome for a single indexed ``TrainSchedule``."""

    train_number: str
    safe_for_journey: bool
    issues: tuple[TimetableIssue, ...]

    @property
    def warnings(self) -> tuple[str, ...]:
        return tuple(issue.message for issue in self.issues)

    @property
    def error_issues(self) -> tuple[TimetableIssue, ...]:
        return tuple(issue for issue in self.issues if issue.severity == "error")

    def to_dict(self) -> dict[str, Any]:
        return {
            "train_number": self.train_number,
            "safe_for_journey": self.safe_for_journey,
            "issues": [issue.to_dict() for issue in self.issues],
        }


@dataclass(frozen=True)
class TimetableValidationSummary:
    """Aggregate quality summary across an entire ``TimetableIndex``."""

    total_trains: int
    safe_trains: int
    broken_trains: int
    placeholder_trains: int
    warning_trains: int
    sample_warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_trains": self.total_trains,
            "safe_trains": self.safe_trains,
            "broken_trains": self.broken_trains,
            "placeholder_trains": self.placeholder_trains,
            "warning_trains": self.warning_trains,
            "warnings": list(self.sample_warnings),
        }


def _check_time_string(
    raw_value: str,
    *,
    field_label: str,
    train_number: str,
    stop_seq: int,
    station_code: str,
) -> TimetableIssue | None:
    try:
        parsed = parse_railway_time(raw_value)
    except ValueError as exc:
        return TimetableIssue(
            code="INVALID_TIME_FORMAT",
            severity="error",
            message=(
                f"Train {train_number} stop {stop_seq} ({station_code}) has invalid "
                f"{field_label} format {raw_value!r}: {exc}"
            ),
            train_number=train_number,
            stop_seq=stop_seq,
            station_code=station_code,
        )
    if parsed is None:
        return TimetableIssue(
            code="MISSING_STOP_TIME",
            severity="error",
            message=(
                f"Train {train_number} stop {stop_seq} ({station_code}) is missing {field_label}"
            ),
            train_number=train_number,
            stop_seq=stop_seq,
            station_code=station_code,
        )
    return None


def _check_day_offset(
    minutes_from_origin: int | None,
    day_offset: int | None,
    *,
    field_label: str,
    train_number: str,
    stop_seq: int,
    station_code: str,
) -> TimetableIssue | None:
    if day_offset is None:
        return None
    if day_offset < 0 or day_offset > 10:
        return TimetableIssue(
            code="INVALID_DAY_OFFSET",
            severity="error",
            message=(
                f"Train {train_number} stop {stop_seq} ({station_code}) has invalid "
                f"{field_label} day offset {day_offset}"
            ),
            train_number=train_number,
            stop_seq=stop_seq,
            station_code=station_code,
        )
    if minutes_from_origin is not None and minutes_from_origin // 1440 != day_offset:
        return TimetableIssue(
            code="INVALID_DAY_OFFSET",
            severity="error",
            message=(
                f"Train {train_number} stop {stop_seq} ({station_code}) {field_label} "
                f"day offset {day_offset} disagrees with timeline minutes {minutes_from_origin}"
            ),
            train_number=train_number,
            stop_seq=stop_seq,
            station_code=station_code,
        )
    return None


def inspect_train_schedule(schedule: TrainSchedule) -> TrainValidationResult:
    """Validate an indexed ``TrainSchedule`` for safety in journey calculations."""
    issues: list[TimetableIssue] = []
    train_no = schedule.train_number

    if len(schedule.stops) < 2:
        issues.append(
            TimetableIssue(
                code="INSUFFICIENT_STOPS",
                severity="error",
                message=f"Train {train_no} has fewer than 2 stops ({len(schedule.stops)})",
                train_number=train_no,
            )
        )

    if schedule.is_placeholder:
        issues.append(
            TimetableIssue(
                code="PLACEHOLDER_SCHEDULE",
                severity="error",
                message=(
                    f"Train {train_no} uses identical placeholder times across all stops "
                    "and cannot safely support journey calculations."
                ),
                train_number=train_no,
            )
        )

    for note in schedule.reconstruction_notes:
        severity = "error" if note.startswith("BROKEN_TIMETABLE:") else "warning"
        issues.append(
            TimetableIssue(
                code="BROKEN_TIMETABLE_RECORD" if severity == "error" else "RECONSTRUCTED_ROUTE_WARNING",
                severity=severity,
                message=f"Train {train_no}: {note}",
                train_number=train_no,
            )
        )

    prev_dep_min: int | None = None
    prev_day_offset: int | None = None
    for stop in schedule.stops:
        arr_err = _check_time_string(
            stop.arrival_time,
            field_label="arrival time",
            train_number=train_no,
            stop_seq=stop.stop_seq,
            station_code=stop.station_code,
        )
        dep_err = _check_time_string(
            stop.departure_time,
            field_label="departure time",
            train_number=train_no,
            stop_seq=stop.stop_seq,
            station_code=stop.station_code,
        )
        # Missing arrival at terminus / departure at origin are terminal rules, while
        # resolve_route_stop_times infers origin/terminus single-missing endpoints; only
        # flag MISSING_STOP_TIME as an error if resolved minutes remained None.
        for raw_err, resolved_val in (
            (arr_err, stop.arr_min_from_origin_day0),
            (dep_err, stop.dep_min_from_origin_day0),
        ):
            if raw_err is not None and (
                raw_err.code == "INVALID_TIME_FORMAT" or resolved_val is None
            ):
                issues.append(raw_err)

        for offset_err in (
            _check_day_offset(
                stop.arr_min_from_origin_day0,
                stop.arr_day_offset,
                field_label="arrival",
                train_number=train_no,
                stop_seq=stop.stop_seq,
                station_code=stop.station_code,
            ),
            _check_day_offset(
                stop.dep_min_from_origin_day0,
                stop.dep_day_offset,
                field_label="departure",
                train_number=train_no,
                stop_seq=stop.stop_seq,
                station_code=stop.station_code,
            ),
        ):
            if offset_err is not None:
                issues.append(offset_err)

        arr_min = stop.arr_min_from_origin_day0
        dep_min = stop.dep_min_from_origin_day0
        if arr_min is not None and dep_min is not None and dep_min < arr_min:
            issues.append(
                TimetableIssue(
                    code="DEPARTURE_BEFORE_ARRIVAL",
                    severity="error",
                    message=(
                        f"Train {train_no} stop {stop.stop_seq} ({stop.station_code}) "
                        f"departs ({dep_min}m) before arrival ({arr_min}m)"
                    ),
                    train_number=train_no,
                    stop_seq=stop.stop_seq,
                    station_code=stop.station_code,
                )
            )
        if prev_dep_min is not None and arr_min is not None and arr_min < prev_dep_min:
            issues.append(
                TimetableIssue(
                    code="NON_MONOTONIC_STOP_TIME",
                    severity="error",
                    message=(
                        f"Train {train_no} stop {stop.stop_seq} ({stop.station_code}) "
                        f"arrives ({arr_min}m) before previous stop departure ({prev_dep_min}m)"
                    ),
                    train_number=train_no,
                    stop_seq=stop.stop_seq,
                    station_code=stop.station_code,
                )
            )
        if prev_day_offset is not None and stop.arr_day_offset is not None:
            if stop.arr_day_offset < prev_day_offset or stop.arr_day_offset - prev_day_offset > 2:
                issues.append(
                    TimetableIssue(
                        code="INVALID_DAY_OFFSET",
                        severity="error",
                        message=(
                            f"Train {train_no} stop {stop.stop_seq} ({stop.station_code}) "
                            f"has implausible day jump ({prev_day_offset} -> {stop.arr_day_offset})"
                        ),
                        train_number=train_no,
                        stop_seq=stop.stop_seq,
                        station_code=stop.station_code,
                    )
                )

        if dep_min is not None:
            prev_dep_min = dep_min
        elif arr_min is not None:
            prev_dep_min = arr_min
        if stop.dep_day_offset is not None:
            prev_day_offset = stop.dep_day_offset

    # Deduplicate identical issue codes/messages while preserving order.
    deduped: list[TimetableIssue] = []
    seen: set[tuple[str, int | None, str | None, str]] = set()
    for issue in issues:
        sig = (issue.code, issue.stop_seq, issue.station_code, issue.message)
        if sig not in seen:
            seen.add(sig)
            deduped.append(issue)

    safe = not any(issue.severity == "error" for issue in deduped)
    return TrainValidationResult(
        train_number=train_no,
        safe_for_journey=safe,
        issues=tuple(deduped),
    )


def inspect_raw_timetable_rows(
    rows: Iterable[Mapping[str, str]],
) -> dict[str, tuple[TimetableIssue, ...]]:
    """Inspect raw CSV rows for invalid formats or missing times before indexing."""
    by_train: dict[str, list[TimetableIssue]] = defaultdict(list)
    for idx, row in enumerate(rows, start=1):
        train_no = (row.get("trainNumber") or "").strip() or f"<row-{idx}>"
        code = (row.get("station_code") or "").strip().upper() or "?"
        raw_seq = (row.get("stnSerialNumber") or "").strip()
        stop_seq = int(raw_seq) if raw_seq.isdigit() else idx
        for col, label in (("arrivalTime", "arrival time"), ("departureTime", "departure time")):
            raw_val = row.get(col) or ""
            issue = _check_time_string(
                raw_val,
                field_label=label,
                train_number=train_no,
                stop_seq=stop_seq,
                station_code=code,
            )
            if issue is not None:
                by_train[train_no].append(issue)
    return {train_no: tuple(items) for train_no, items in by_train.items() if items}


def inspect_timetable_index(timetable: TimetableIndex) -> TimetableValidationSummary:
    """Summarize safe, placeholder, broken, and reconstructed trains in an index."""
    trains = timetable.all_trains()
    safe_cnt = 0
    broken_cnt = 0
    placeholder_cnt = 0
    warning_cnt = 0
    non_placeholder_broken_notes: list[str] = []

    for sched in trains:
        res = inspect_train_schedule(sched)
        if sched.is_placeholder:
            placeholder_cnt += 1
        if res.safe_for_journey:
            safe_cnt += 1
        else:
            broken_cnt += 1
            if not sched.is_placeholder:
                non_placeholder_broken_notes.append(res.error_issues[0].message)
        if res.issues:
            warning_cnt += 1

    warnings: list[str] = []
    if placeholder_cnt > 0:
        warnings.append(
            f"{placeholder_cnt} placeholder train(s) have identical times across stops "
            "and are excluded from journey planning."
        )
    non_placeholder_broken = broken_cnt - placeholder_cnt
    if non_placeholder_broken > 0:
        warnings.append(
            f"{non_placeholder_broken} train(s) have broken timetable records "
            "(missing/invalid times or sequences) and cannot safely support journeys."
        )
        warnings.extend(non_placeholder_broken_notes[:3])

    repaired_cnt = sum(1 for t in trains if t.reconstruction_notes and not t.is_placeholder)
    if repaired_cnt > 0:
        warnings.append(
            f"{repaired_cnt} train(s) had duplicate/sequence anomalies handled during route reconstruction."
        )

    return TimetableValidationSummary(
        total_trains=len(trains),
        safe_trains=safe_cnt,
        broken_trains=broken_cnt,
        placeholder_trains=placeholder_cnt,
        warning_trains=warning_cnt,
        sample_warnings=tuple(warnings),
    )
