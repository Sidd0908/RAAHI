"""Manual two-leg journey validation (Mode A) for Person 2 (journey).

Validates user-selected Train A (origin -> transfer) and Train B (transfer ->
destination) against the indexed timetable and station index, preserving
documented buffer assumptions and Asia/Kolkata (+05:30) timestamps.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any, Mapping
from uuid import uuid4

from raahi.intelligence.config import (
    BUFFER_PROFILES,
    DEFAULT_TRANSFER_TYPE,
    BufferProfile,
)
from raahi.intelligence.risk import Transfer
from raahi.journey.station_index import (
    AmbiguousStationError,
    StationIndex,
    StationNotFoundError,
)
from raahi.journey.time_utils import (
    IST,
    journey_duration_minutes,
    parse_travel_date,
    to_iso_ist,
    to_journey_datetime,
    transfer_duration_minutes,
)
from raahi.journey.timetable_index import TimetableIndex, TimetableStop, TrainSchedule
from raahi.journey.timetable_validation import inspect_train_schedule


class JourneyValidationError(ValueError):
    """Structured validation error raised on invalid Mode A two-leg requests."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class LegItinerary:
    """Validated single train leg between two stations."""

    train_number: str
    train_name: str
    series_key: str
    origin_station: str
    origin_name: str
    destination_station: str
    destination_name: str
    origin_travel_date: str
    scheduled_departure: str
    scheduled_arrival: str
    duration_min: int
    origin_stop_seq: int
    destination_stop_seq: int
    distance_km: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TransferDetails:
    """Validated transfer between Train A and Train B matching Transfer contract."""

    transfer_id: str
    station_code: str
    station_name: str
    arriving_train: str
    departing_train: str
    scheduled_arrival: str
    scheduled_departure: str
    transfer_duration_min: int
    transfer_type: str
    buffer_profile: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_intelligence_transfer(self) -> Transfer:
        """Convert to Person 1's ``raahi.intelligence.risk.Transfer`` contract."""
        bp = BufferProfile(
            minimum=int(self.buffer_profile["min"]),
            typical=int(self.buffer_profile["typical"]),
            maximum=int(self.buffer_profile["max"]),
        )
        return Transfer(
            transfer_id=self.transfer_id,
            station_code=self.station_code,
            arriving_train=self.arriving_train,
            departing_train=self.departing_train,
            scheduled_arrival=self.scheduled_arrival,
            scheduled_departure=self.scheduled_departure,
            buffer_profile=bp,
        )


@dataclass(frozen=True)
class ValidatedItinerary:
    """Validated Mode A two-leg itinerary with transfer details."""

    travel_date: str
    leg_a: LegItinerary
    leg_b: LegItinerary
    transfer: TransferDetails
    total_duration_min: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "travel_date": self.travel_date,
            "leg_a": self.leg_a.to_dict(),
            "leg_b": self.leg_b.to_dict(),
            "transfer": self.transfer.to_dict(),
            "total_duration_min": self.total_duration_min,
        }


def resolve_buffer_profile(
    transfer_type: str = DEFAULT_TRANSFER_TYPE,
    custom_buffer: Mapping[str, int] | None = None,
) -> tuple[str, BufferProfile]:
    """Return ``(transfer_type_label, BufferProfile)`` enforcing 0 <= min <= typ <= max."""
    key = (transfer_type or DEFAULT_TRANSFER_TYPE).strip()
    if key == "custom" and custom_buffer is None:
        raise JourneyValidationError(
            "MISSING_CUSTOM_BUFFER",
            "custom_buffer with {min, typical, max} is required when transfer_type is 'custom'",
        )

    if custom_buffer is not None:
        if not isinstance(custom_buffer, Mapping):
            raise JourneyValidationError(
                "INVALID_BUFFER_PROFILE",
                f"Invalid custom buffer_profile {custom_buffer!r}: expected object with min, typical, max",
            )
        try:
            raw_min = custom_buffer["min"]
            raw_typ = custom_buffer["typical"]
            raw_max = custom_buffer["max"]
            if any(isinstance(v, bool) for v in (raw_min, raw_typ, raw_max)):
                raise ValueError("buffer values must be integers, not booleans")
            minimum = int(raw_min)
            typical = int(raw_typ)
            maximum = int(raw_max)
            profile = BufferProfile(minimum=minimum, typical=typical, maximum=maximum)
        except (KeyError, TypeError, ValueError) as exc:
            raise JourneyValidationError(
                "INVALID_BUFFER_PROFILE",
                f"Invalid custom buffer_profile {custom_buffer!r}: {exc}",
            ) from exc
        return (key or "custom", profile)

    if key not in BUFFER_PROFILES:
        raise JourneyValidationError(
            "INVALID_TRANSFER_TYPE",
            f"Unknown transfer_type {key!r}; expected one of {sorted(BUFFER_PROFILES)}",
        )
    return key, BUFFER_PROFILES[key]


def _resolve_station(station_index: StationIndex, query: str, role: str) -> tuple[str, str]:
    try:
        rec = station_index.resolve(query)
        return rec.station_code, rec.station_name or rec.station_code
    except AmbiguousStationError as exc:
        raise JourneyValidationError(
            "AMBIGUOUS_STATION",
            f"{role} station {query!r} is ambiguous; pass an exact station_code",
            details={"candidates": [c.station_code for c in exc.candidates]},
        ) from exc
    except StationNotFoundError as exc:
        raise JourneyValidationError(
            "STATION_NOT_FOUND",
            f"{role} station {query!r} was not found in the station index",
        ) from exc


def _require_train(timetable: TimetableIndex, train_number: str, role: str) -> TrainSchedule:
    schedule = timetable.get_train(train_number)
    if schedule is None:
        raise JourneyValidationError(
            "TRAIN_NOT_FOUND",
            f"{role} train {train_number!r} does not exist in the timetable",
        )
    if schedule.is_placeholder:
        raise JourneyValidationError(
            "PLACEHOLDER_SCHEDULE",
            f"{role} train {train_number} has placeholder timetable times and cannot be validated",
        )
    quality = inspect_train_schedule(schedule)
    if not quality.safe_for_journey:
        raise JourneyValidationError(
            "BROKEN_TIMETABLE_RECORD",
            f"{role} train {train_number} has a broken timetable record: {quality.error_issues[0].message}",
            details={"issues": [issue.to_dict() for issue in quality.error_issues]},
        )
    return schedule


def _require_segment(
    schedule: TrainSchedule,
    from_code: str,
    to_code: str,
    role: str,
) -> tuple[TimetableStop, TimetableStop]:
    from_idx = schedule.stop_index(from_code)
    to_idx = schedule.stop_index(to_code)
    if from_idx is None:
        raise JourneyValidationError(
            "STOP_NOT_ON_ROUTE",
            f"{role} ({schedule.train_number}) does not stop at {from_code}",
        )
    if to_idx is None:
        raise JourneyValidationError(
            "STOP_NOT_ON_ROUTE",
            f"{role} ({schedule.train_number}) does not stop at {to_code}",
        )
    if from_idx >= to_idx:
        raise JourneyValidationError(
            "INVALID_SEGMENT_ORDER",
            f"{role} ({schedule.train_number}) reaches {to_code} (seq {to_idx + 1}) "
            f"before {from_code} (seq {from_idx + 1})",
        )

    from_stop = schedule.stops[from_idx]
    to_stop = schedule.stops[to_idx]
    if from_stop.dep_min_from_origin_day0 is None or to_stop.arr_min_from_origin_day0 is None:
        raise JourneyValidationError(
            "MISSING_SCHEDULE_TIME",
            f"{role} ({schedule.train_number}) is missing scheduled times for {from_code} -> {to_code}",
        )
    return from_stop, to_stop


def validate_two_leg_journey(
    timetable: TimetableIndex,
    station_index: StationIndex,
    *,
    train_a: str,
    origin_station: str,
    transfer_station: str,
    train_b: str,
    destination_station: str,
    travel_date: date | str,
    transfer_type: str = DEFAULT_TRANSFER_TYPE,
    custom_buffer: Mapping[str, int] | None = None,
    transfer_id: str | None = None,
    allow_next_day_transfer: bool = False,
    b_departure_date: date | str | None = None,
) -> ValidatedItinerary:
    """Validate a manually selected two-leg journey against the timetable."""
    try:
        parsed_travel_date = parse_travel_date(travel_date)
    except ValueError as exc:
        raise JourneyValidationError(
            "INVALID_DATE", f"Invalid travel_date {travel_date!r}: {exc}"
        ) from exc

    parsed_b_dep_date: date | None = None
    if b_departure_date is not None:
        try:
            parsed_b_dep_date = parse_travel_date(b_departure_date)
        except ValueError as exc:
            raise JourneyValidationError(
                "INVALID_DATE", f"Invalid b_departure_date {b_departure_date!r}: {exc}"
            ) from exc

    resolved_type, buffer_profile = resolve_buffer_profile(transfer_type, custom_buffer)

    origin_code, origin_name = _resolve_station(station_index, origin_station, "Origin")
    transfer_code, transfer_name = _resolve_station(station_index, transfer_station, "Transfer")
    dest_code, dest_name = _resolve_station(station_index, destination_station, "Destination")

    if origin_code == transfer_code:
        raise JourneyValidationError(
            "INVALID_STATIONS", "Origin and transfer stations must be different"
        )
    if transfer_code == dest_code:
        raise JourneyValidationError(
            "INVALID_STATIONS", "Transfer and destination stations must be different"
        )

    sched_a = _require_train(timetable, train_a, "Train A")
    sched_b = _require_train(timetable, train_b, "Train B")
    if sched_a.train_number == sched_b.train_number:
        raise JourneyValidationError(
            "SAME_TRAIN", "Train A and Train B must be different trains for a transfer"
        )

    a_orig_stop, a_xfer_stop = _require_segment(sched_a, origin_code, transfer_code, "Train A")
    b_xfer_stop, b_dest_stop = _require_segment(sched_b, transfer_code, dest_code, "Train B")

    assert a_orig_stop.dep_min_from_origin_day0 is not None
    assert a_xfer_stop.arr_min_from_origin_day0 is not None
    assert b_xfer_stop.dep_min_from_origin_day0 is not None
    assert b_dest_stop.arr_min_from_origin_day0 is not None

    # Anchor Train A's origin run date so the passenger boards at `origin` on `travel_date`.
    a_origin_day_shift = a_orig_stop.dep_day_offset or 0
    a_run_origin_date = parsed_travel_date - timedelta(days=a_origin_day_shift)
    a_dep_dt = to_journey_datetime(a_run_origin_date, a_orig_stop.dep_min_from_origin_day0)
    a_arr_dt = to_journey_datetime(a_run_origin_date, a_xfer_stop.arr_min_from_origin_day0)
    leg_a_dur = journey_duration_minutes(a_dep_dt, a_arr_dt)

    # Anchor Train B's departure at `transfer_station`.
    b_dep_tod = b_xfer_stop.dep_min_of_day
    assert b_dep_tod is not None
    b_dep_calendar_date = parsed_b_dep_date or a_arr_dt.date()
    b_dep_dt = datetime(
        b_dep_calendar_date.year,
        b_dep_calendar_date.month,
        b_dep_calendar_date.day,
        tzinfo=IST,
    ) + timedelta(minutes=b_dep_tod)

    if parsed_b_dep_date is None and allow_next_day_transfer and b_dep_dt <= a_arr_dt:
        b_dep_dt += timedelta(days=1)

    xfer_dur = transfer_duration_minutes(a_arr_dt, b_dep_dt)
    if xfer_dur <= 0:
        raise JourneyValidationError(
            "INVALID_CHRONOLOGY",
            (
                f"Train A ({sched_a.train_number}) arrives at {transfer_code} at "
                f"{to_iso_ist(a_arr_dt)}, which is not before Train B ({sched_b.train_number}) "
                f"departs at {to_iso_ist(b_dep_dt)}"
            ),
            details={"transfer_duration_min": xfer_dur},
        )

    if xfer_dur < buffer_profile.minimum:
        raise JourneyValidationError(
            "INSUFFICIENT_BUFFER",
            (
                f"Transfer time at {transfer_code} is {xfer_dur} min, below minimum "
                f"required buffer of {buffer_profile.minimum} min ({resolved_type})"
            ),
            details={
                "transfer_duration_min": xfer_dur,
                "min_buffer_min": buffer_profile.minimum,
            },
        )

    b_xfer_day_shift = b_xfer_stop.dep_day_offset or 0
    b_run_origin_date = b_dep_dt.date() - timedelta(days=b_xfer_day_shift)
    b_arr_dt = to_journey_datetime(b_run_origin_date, b_dest_stop.arr_min_from_origin_day0)
    leg_b_dur = journey_duration_minutes(b_dep_dt, b_arr_dt)
    total_dur = journey_duration_minutes(a_dep_dt, b_arr_dt)

    leg_a = LegItinerary(
        train_number=sched_a.train_number,
        train_name=sched_a.train_name,
        series_key=f"{sched_a.train_number}#{a_run_origin_date.isoformat()}",
        origin_station=origin_code,
        origin_name=origin_name,
        destination_station=transfer_code,
        destination_name=transfer_name,
        origin_travel_date=a_run_origin_date.isoformat(),
        scheduled_departure=to_iso_ist(a_dep_dt),
        scheduled_arrival=to_iso_ist(a_arr_dt),
        duration_min=leg_a_dur,
        origin_stop_seq=a_orig_stop.stop_seq,
        destination_stop_seq=a_xfer_stop.stop_seq,
        distance_km=round(a_xfer_stop.distance_km - a_orig_stop.distance_km, 2),
    )

    leg_b = LegItinerary(
        train_number=sched_b.train_number,
        train_name=sched_b.train_name,
        series_key=f"{sched_b.train_number}#{b_run_origin_date.isoformat()}",
        origin_station=transfer_code,
        origin_name=transfer_name,
        destination_station=dest_code,
        destination_name=dest_name,
        origin_travel_date=b_run_origin_date.isoformat(),
        scheduled_departure=to_iso_ist(b_dep_dt),
        scheduled_arrival=to_iso_ist(b_arr_dt),
        duration_min=leg_b_dur,
        origin_stop_seq=b_xfer_stop.stop_seq,
        destination_stop_seq=b_dest_stop.stop_seq,
        distance_km=round(b_dest_stop.distance_km - b_xfer_stop.distance_km, 2),
    )

    xfer = TransferDetails(
        transfer_id=transfer_id or f"xfer-{uuid4().hex[:8]}",
        station_code=transfer_code,
        station_name=transfer_name,
        arriving_train=sched_a.train_number,
        departing_train=sched_b.train_number,
        scheduled_arrival=to_iso_ist(a_arr_dt),
        scheduled_departure=to_iso_ist(b_dep_dt),
        transfer_duration_min=xfer_dur,
        transfer_type=resolved_type,
        buffer_profile=buffer_profile.as_dict(),
    )

    return ValidatedItinerary(
        travel_date=parsed_travel_date.isoformat(),
        leg_a=leg_a,
        leg_b=leg_b,
        transfer=xfer,
        total_duration_min=total_dur,
    )
