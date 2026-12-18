"""Timezone-aware railway time and day-offset utilities for Person 2 (journey).

Conventions:
- All API and itinerary timestamps use ISO 8601 with Asia/Kolkata (+05:30).
- Timetable CSV rows use 12-hour clock strings (``HH:MM AM/PM``) with no explicit
  day-offset column; day offsets are derived strictly from stop sequence.
- Missing arrival/departure strings are never silently treated as midnight.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Mapping, Sequence

from raahi.journey.timetable_inspection import parse_clock_time_12h

IST = timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")
TIME_24H_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
MISSING_TIME_TOKENS = {"", "-", "--", "na", "n/a", "null", "none"}


@dataclass(frozen=True)
class ResolvedStopTime:
    """Sequential day-offset and minute-offset timing for one stop."""

    stop_seq: int
    station_code: str
    arr_min_from_origin_day0: int | None
    dep_min_from_origin_day0: int | None
    arr_day_offset: int | None
    dep_day_offset: int | None
    arrival_inferred_from_departure: bool = False
    departure_inferred_from_arrival: bool = False


def parse_railway_time(value: str | None) -> int | None:
    """Parse ``HH:MM AM/PM`` or 24-hour ``HH:MM[:SS]`` into minutes since 00:00.

    Returns ``None`` for empty or documented missing tokens (never defaults to
    midnight). Raises ``ValueError`` for non-empty malformed time strings.
    """
    if value is None:
        return None
    text = value.strip()
    if text.lower() in MISSING_TIME_TOKENS:
        return None

    parsed_12h = parse_clock_time_12h(text)
    if parsed_12h is not None:
        return parsed_12h

    match_24h = TIME_24H_RE.match(text)
    if match_24h:
        hour = int(match_24h.group(1))
        minute = int(match_24h.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return hour * 60 + minute

    raise ValueError(f"Invalid railway time format: {value!r}")


def parse_travel_date(value: date | str) -> date:
    """Parse an ISO ``YYYY-MM-DD`` string or return a ``date`` directly."""
    if isinstance(value, datetime):
        return value.astimezone(IST).date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(value.strip())


def to_journey_datetime(travel_date: date | str, minutes_from_origin_day0: int) -> datetime:
    """Convert minutes since 00:00 IST on origin ``travel_date`` to aware IST datetime."""
    base_date = parse_travel_date(travel_date)
    origin_midnight = datetime(
        base_date.year, base_date.month, base_date.day, 0, 0, tzinfo=IST
    )
    return origin_midnight + timedelta(minutes=minutes_from_origin_day0)


def parse_iso_datetime(value: datetime | str) -> datetime:
    """Parse an ISO 8601 timestamp and require an explicit UTC offset."""
    if not isinstance(value, (datetime, str)):
        raise ValueError(
            f"Timestamp must be an ISO 8601 string or datetime, got {type(value).__name__}"
        )
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp must be timezone-aware (e.g. +05:30): {value!r}")
    return dt


def to_iso_ist(value: datetime) -> str:
    """Format an aware datetime in ISO 8601 with ``+05:30`` offset at whole seconds."""
    if value.tzinfo is None:
        raise ValueError(f"Timestamp must be timezone-aware: {value!r}")
    return value.astimezone(IST).replace(microsecond=0).isoformat()


def journey_duration_minutes(start: datetime | str, end: datetime | str) -> int:
    """Return non-negative journey duration in whole minutes between two timestamps."""
    start_dt = parse_iso_datetime(start)
    end_dt = parse_iso_datetime(end)
    diff_min = round((end_dt - start_dt).total_seconds() / 60)
    if diff_min < 0:
        raise ValueError(
            f"Journey end {end_dt.isoformat()} precedes start {start_dt.isoformat()}"
        )
    return diff_min


def transfer_duration_minutes(arrival: datetime | str, departure: datetime | str) -> int:
    """Return signed transfer duration in whole minutes (departure - arrival)."""
    arr_dt = parse_iso_datetime(arrival)
    dep_dt = parse_iso_datetime(departure)
    return round((dep_dt - arr_dt).total_seconds() / 60)


def resolve_route_stop_times(
    stops: Sequence[Mapping[str, str]],
    *,
    allow_terminal_inference: bool = True,
) -> list[ResolvedStopTime]:
    """Derive sequential day offsets across ordered stops of a train.

    Missing arrival/departure fields are preserved as ``None`` except at
    origin/terminus when ``allow_terminal_inference=True`` (documented R5
    convention: origin arrival = departure, terminus departure = arrival).
    """
    if not stops:
        return []

    resolved: list[ResolvedStopTime] = []
    prev_abs_min: int | None = None
    day_offset = 0
    total = len(stops)

    for idx, stop in enumerate(stops):
        arr_tod = parse_railway_time(stop.get("arrivalTime"))
        dep_tod = parse_railway_time(stop.get("departureTime"))
        arr_inferred = False
        dep_inferred = False

        if allow_terminal_inference:
            if idx == 0 and arr_tod is None and dep_tod is not None:
                arr_tod = dep_tod
                arr_inferred = True
            if idx == total - 1 and dep_tod is None and arr_tod is not None:
                dep_tod = arr_tod
                dep_inferred = True

        arr_abs: int | None = None
        arr_day: int | None = None
        if arr_tod is not None:
            candidate = day_offset * 1440 + arr_tod
            if prev_abs_min is not None and candidate < prev_abs_min:
                day_offset += 1
                candidate = day_offset * 1440 + arr_tod
            arr_day = day_offset
            arr_abs = candidate
            prev_abs_min = candidate

        dep_abs: int | None = None
        dep_day: int | None = None
        if dep_tod is not None:
            candidate = day_offset * 1440 + dep_tod
            if prev_abs_min is not None and candidate < prev_abs_min:
                day_offset += 1
                candidate = day_offset * 1440 + dep_tod
            dep_day = day_offset
            dep_abs = candidate
            prev_abs_min = candidate

        resolved.append(
            ResolvedStopTime(
                stop_seq=idx + 1,
                station_code=(stop.get("station_code") or "").strip().upper(),
                arr_min_from_origin_day0=arr_abs,
                dep_min_from_origin_day0=dep_abs,
                arr_day_offset=arr_day,
                dep_day_offset=dep_day,
                arrival_inferred_from_departure=arr_inferred,
                departure_inferred_from_arrival=dep_inferred,
            )
        )

    return resolved
