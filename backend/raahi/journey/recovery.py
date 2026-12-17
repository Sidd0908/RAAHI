"""P0 next-service recovery lookup and decision-deadline utilities (Person 2).

Finds up to two schedule-feasible onward trains from the transfer station
after Train A's expected arrival + minimum transfer buffer, handles overnight
rollovers honestly, and never fabricates missing timetable entries.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Any

from raahi.journey.time_utils import (
    IST,
    journey_duration_minutes,
    parse_iso_datetime,
    to_iso_ist,
    to_journey_datetime,
)
from raahi.journey.timetable_index import TimetableIndex


@dataclass(frozen=True)
class NextServiceOption:
    """Single feasible recovery departure matching API contract fields."""

    train_number: str
    train_name: str
    departure_station: str
    arrival_station: str
    arrival_station_name: str
    departure: str
    arrival: str
    duration_min: int
    wait_min: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_alert_contract_dict(self) -> dict[str, str]:
        """Minimal shape expected by Person 1 AlertDecision.next_services."""
        return {
            "train_number": self.train_number,
            "departure": self.departure,
            "arrival": self.arrival,
        }


@dataclass(frozen=True)
class NextServicesResult:
    """Result of P0 next-service lookup plus simple decision deadline."""

    transfer_station: str
    destination_station: str | None
    expected_arrival: str
    min_buffer_min: int
    earliest_feasible_departure: str
    next_services: tuple[NextServiceOption, ...]
    decision_deadline: str | None
    decision_deadline_assumption: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "transfer_station": self.transfer_station,
            "destination_station": self.destination_station,
            "expected_arrival": self.expected_arrival,
            "min_buffer_min": self.min_buffer_min,
            "earliest_feasible_departure": self.earliest_feasible_departure,
            "next_services": [s.to_dict() for s in self.next_services],
            "decision_deadline": self.decision_deadline,
            "decision_deadline_assumption": self.decision_deadline_assumption,
            "message": self.message,
        }


def calculate_decision_deadline(
    recommended_departure: datetime | str | None,
    min_buffer_min: int,
    *,
    train_number: str | None = None,
) -> tuple[str | None, str]:
    """Calculate the latest practical switch time before a recovery departure.

    Assumption: the passenger needs at least ``min_buffer_min`` minutes at the
    transfer station before ``recommended_departure`` to switch platforms/trains.
    """
    if min_buffer_min < 0:
        raise ValueError(f"min_buffer_min must be non-negative, got {min_buffer_min}")
    if recommended_departure is None:
        return (
            None,
            "No decision deadline available because no feasible recovery service was found.",
        )
    dep_dt = parse_iso_datetime(recommended_departure).astimezone(IST)
    deadline_dt = dep_dt - timedelta(minutes=min_buffer_min)
    train_label = f"train {train_number} " if train_number else "recovery departure "
    assumption = (
        f"Departure of {train_label}({to_iso_ist(dep_dt)}) minus minimum "
        f"transfer buffer ({min_buffer_min} min)."
    )
    return to_iso_ist(deadline_dt), assumption


def find_next_services(
    timetable: TimetableIndex | None,
    *,
    transfer_station: str,
    expected_arrival: datetime | str,
    min_buffer_min: int,
    destination_station: str | None = None,
    exclude_trains: set[str] | None = None,
    lookahead_hours: int = 12,
    limit: int = 2,
) -> NextServicesResult:
    """Find up to ``limit`` schedule-feasible onward trains from ``transfer_station``."""
    if min_buffer_min < 0:
        raise ValueError(f"min_buffer_min must be non-negative, got {min_buffer_min}")
    if lookahead_hours <= 0:
        raise ValueError(f"lookahead_hours must be positive, got {lookahead_hours}")

    xfer_code = transfer_station.strip().upper()
    dest_code = destination_station.strip().upper() if destination_station else None
    exp_arr_dt = parse_iso_datetime(expected_arrival).astimezone(IST)
    earliest_dep_dt = exp_arr_dt + timedelta(minutes=min_buffer_min)
    latest_dep_dt = earliest_dep_dt + timedelta(hours=lookahead_hours)

    if timetable is None or timetable.train_count == 0:
        deadline_iso, assumption = calculate_decision_deadline(None, min_buffer_min)
        return NextServicesResult(
            transfer_station=xfer_code,
            destination_station=dest_code,
            expected_arrival=to_iso_ist(exp_arr_dt),
            min_buffer_min=min_buffer_min,
            earliest_feasible_departure=to_iso_ist(earliest_dep_dt),
            next_services=(),
            decision_deadline=deadline_iso,
            decision_deadline_assumption=assumption,
            message="Timetable data is unavailable; cannot look up next services.",
        )

    excluded = {t.strip() for t in (exclude_trains or set()) if t.strip()}
    raw_departures = timetable.departures_from_station(xfer_code, include_placeholders=False)

    candidates: list[tuple[datetime, str, NextServiceOption]] = []
    # Check calendar dates covering [earliest_dep_dt.date(), latest_dep_dt.date()]
    # so overnight departures after midnight are captured cleanly.
    day_span = (latest_dep_dt.date() - earliest_dep_dt.date()).days
    candidate_dates = [
        earliest_dep_dt.date() + timedelta(days=offset)
        for offset in range(day_span + 1)
    ]

    for dep_entry in raw_departures:
        if dep_entry.train_number in excluded:
            continue
        schedule = timetable.get_train(dep_entry.train_number)
        if schedule is None or schedule.is_placeholder:
            continue

        xfer_idx = schedule.stop_index(xfer_code)
        if xfer_idx is None:
            continue
        xfer_stop = schedule.stops[xfer_idx]
        if xfer_stop.dep_min_from_origin_day0 is None:
            continue

        if dest_code is not None:
            dest_idx = schedule.stop_index(dest_code)
            if dest_idx is None or dest_idx <= xfer_idx:
                continue
            arr_stop = schedule.stops[dest_idx]
        else:
            if xfer_idx >= len(schedule.stops) - 1:
                continue
            arr_stop = schedule.stops[-1]

        if arr_stop.arr_min_from_origin_day0 is None:
            continue

        for dep_date in candidate_dates:
            dep_dt = datetime(
                dep_date.year, dep_date.month, dep_date.day, tzinfo=IST
            ) + timedelta(minutes=dep_entry.dep_min_of_day)
            if dep_dt < earliest_dep_dt or dep_dt > latest_dep_dt:
                continue

            train_origin_date = dep_date - timedelta(days=dep_entry.dep_day_offset_in_train)
            arr_dt = to_journey_datetime(train_origin_date, arr_stop.arr_min_from_origin_day0)
            if arr_dt <= dep_dt:
                continue

            duration_min = journey_duration_minutes(dep_dt, arr_dt)
            wait_min = round((dep_dt - exp_arr_dt).total_seconds() / 60)

            option = NextServiceOption(
                train_number=schedule.train_number,
                train_name=schedule.train_name,
                departure_station=xfer_code,
                arrival_station=arr_stop.station_code,
                arrival_station_name=arr_stop.station_name or arr_stop.station_code,
                departure=to_iso_ist(dep_dt),
                arrival=to_iso_ist(arr_dt),
                duration_min=duration_min,
                wait_min=wait_min,
            )
            candidates.append((dep_dt, schedule.train_number, option))

    candidates.sort(key=lambda item: (item[0], item[1]))
    chosen = tuple(item[2] for item in candidates[:limit])

    if chosen:
        deadline_iso, assumption = calculate_decision_deadline(
            chosen[0].departure,
            min_buffer_min,
            train_number=chosen[0].train_number,
        )
        message = (
            f"Found {len(chosen)} feasible onward service(s) from {xfer_code}"
            + (f" to {dest_code}" if dest_code else "")
            + f" within {lookahead_hours}h."
        )
    else:
        deadline_iso, assumption = calculate_decision_deadline(None, min_buffer_min)
        message = (
            f"None found: no feasible onward service from {xfer_code}"
            + (f" to {dest_code}" if dest_code else "")
            + f" within {lookahead_hours}h after {to_iso_ist(earliest_dep_dt)}."
        )

    return NextServicesResult(
        transfer_station=xfer_code,
        destination_station=dest_code,
        expected_arrival=to_iso_ist(exp_arr_dt),
        min_buffer_min=min_buffer_min,
        earliest_feasible_departure=to_iso_ist(earliest_dep_dt),
        next_services=chosen,
        decision_deadline=deadline_iso,
        decision_deadline_assumption=assumption,
        message=message,
    )
