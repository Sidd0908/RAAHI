"""RAPTOR-based multi-leg route planner (Mode B) for Person 2 (journey).

Finds schedule-feasible 0-, 1-, and 2-transfer journeys from an origin station
to a destination station on a chosen travel date using ``TimetableIndex``,
enforcing minimum transfer buffers, overnight/multi-day rollovers, timetable
validity, and deterministic ranking.
"""

from __future__ import annotations

import weakref
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Mapping
from uuid import uuid4

from raahi.intelligence.config import DEFAULT_TRANSFER_TYPE, BufferProfile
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
from raahi.journey.validation import (
    JourneyValidationError,
    LegItinerary,
    TransferDetails,
    resolve_buffer_profile,
)

MAX_SUPPORTED_TRANSFERS = 2
DEFAULT_MAX_LAYOVER_HOURS = 12
DEFAULT_MAX_RESULTS = 8
MAX_ALLOWED_RESULTS = 20
# Keep up to two earliest nondominated arrivals per intermediate station per round
# so safer-buffer connections are not pruned prematurely during RAPTOR rounds.
_LABELS_PER_STATION = 2


@dataclass(frozen=True)
class PlannedLeg:
    """Single train segment in a planned Mode B candidate journey."""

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
class PlannedTransfer:
    """Transfer connection between two consecutive planned legs."""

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
    slack_above_min_min: int
    buffer_reliability: str  # "comfortable" | "moderate" | "tight"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PlannedJourney:
    """Complete ranked Mode B candidate journey (0, 1, or 2 transfers)."""

    candidate_id: str
    rank: int
    travel_date: str
    origin_station: str
    destination_station: str
    departure_time: str
    arrival_time: str
    total_duration_min: int
    transfer_count: int
    legs: tuple[PlannedLeg, ...]
    transfers: tuple[PlannedTransfer, ...]
    min_buffer_slack_min: int | None
    buffer_reliability: str
    ranking_score: int
    monitoring_eligible: bool
    monitoring_reason: str
    handoff_payload: dict[str, Any] | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "candidate_id": self.candidate_id,
            "rank": self.rank,
            "travel_date": self.travel_date,
            "origin_station": self.origin_station,
            "destination_station": self.destination_station,
            "departure_time": self.departure_time,
            "arrival_time": self.arrival_time,
            "total_duration_min": self.total_duration_min,
            "transfer_count": self.transfer_count,
            "legs": [leg.to_dict() for leg in self.legs],
            "transfers": [xfer.to_dict() for xfer in self.transfers],
            "min_buffer_slack_min": self.min_buffer_slack_min,
            "buffer_reliability": self.buffer_reliability,
            "ranking_score": self.ranking_score,
            "monitoring_eligible": self.monitoring_eligible,
            "monitoring_reason": self.monitoring_reason,
            "handoff_payload": dict(self.handoff_payload) if self.handoff_payload else None,
        }


@dataclass(frozen=True)
class PlanJourneysResult:
    """Result envelope returned by ``plan_journeys_raptor``."""

    origin_station: str
    origin_name: str
    destination_station: str
    destination_name: str
    travel_date: str
    departure_after: str
    max_transfers: int
    transfer_type: str
    buffer_profile: dict[str, int]
    candidates: tuple[PlannedJourney, ...]
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin_station": self.origin_station,
            "origin_name": self.origin_name,
            "destination_station": self.destination_station,
            "destination_name": self.destination_name,
            "travel_date": self.travel_date,
            "departure_after": self.departure_after,
            "max_transfers": self.max_transfers,
            "transfer_type": self.transfer_type,
            "buffer_profile": dict(self.buffer_profile),
            "count": len(self.candidates),
            "candidates": [c.to_dict() for c in self.candidates],
            "message": self.message,
        }


@dataclass(frozen=True)
class _LegSegment:
    train: TrainSchedule
    board_idx: int
    alight_idx: int
    dep_dt: datetime
    arr_dt: datetime
    run_origin_date: date


@dataclass(frozen=True)
class _PathLabel:
    station_code: str
    arrival_dt: datetime
    legs: tuple[_LegSegment, ...]
    visited_stations: frozenset[str]
    used_trains: frozenset[str]


def _resolve_station(
    station_index: StationIndex, query: str, role: str
) -> tuple[str, str]:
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


def _parse_departure_after(travel_date_val: date, raw: str | None) -> datetime:
    if raw is None or not raw.strip():
        return datetime(travel_date_val.year, travel_date_val.month, travel_date_val.day, 0, 0, tzinfo=IST)
    cleaned = raw.strip()
    if "T" in cleaned:
        try:
            dt = datetime.fromisoformat(cleaned)
        except ValueError as exc:
            raise JourneyValidationError(
                "INVALID_DEPARTURE_TIME",
                f"Invalid departure_after {raw!r}: {exc}",
            ) from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        else:
            dt = dt.astimezone(IST)
        if dt.date() != travel_date_val:
            raise JourneyValidationError(
                "INVALID_DEPARTURE_TIME",
                f"departure_after date {dt.date().isoformat()} must match travel_date {travel_date_val.isoformat()}",
            )
        return dt

    parts = cleaned.split(":")
    if len(parts) not in (2, 3):
        raise JourneyValidationError(
            "INVALID_DEPARTURE_TIME",
            f"departure_after must be HH:MM (24h), got {raw!r}",
        )
    try:
        hour = int(parts[0])
        minute = int(parts[1])
        second = int(parts[2]) if len(parts) == 3 else 0
        parsed_t = time(hour, minute, second)
    except ValueError as exc:
        raise JourneyValidationError(
            "INVALID_DEPARTURE_TIME",
            f"Invalid departure_after {raw!r}: {exc}",
        ) from exc
    return datetime(
        travel_date_val.year,
        travel_date_val.month,
        travel_date_val.day,
        parsed_t.hour,
        parsed_t.minute,
        parsed_t.second,
        tzinfo=IST,
    )


def _classify_buffer_reliability(wait_min: int, profile: BufferProfile) -> tuple[int, str]:
    slack_above_min = wait_min - profile.minimum
    if wait_min >= profile.maximum:
        return slack_above_min, "comfortable"
    if wait_min >= profile.typical:
        return slack_above_min, "moderate"
    return slack_above_min, "tight"


def _segment_to_planned_leg(seg: _LegSegment, station_index: StationIndex) -> PlannedLeg:
    board_stop = seg.train.stops[seg.board_idx]
    alight_stop = seg.train.stops[seg.alight_idx]
    board_rec = station_index.lookup_by_code(board_stop.station_code)
    alight_rec = station_index.lookup_by_code(alight_stop.station_code)
    origin_name = (board_rec.station_name if board_rec else "") or board_stop.station_name or board_stop.station_code
    dest_name = (alight_rec.station_name if alight_rec else "") or alight_stop.station_name or alight_stop.station_code

    duration_min = journey_duration_minutes(seg.dep_dt, seg.arr_dt)
    distance_km = round(max(0.0, float(alight_stop.distance_km) - float(board_stop.distance_km)), 2)
    origin_date_iso = seg.run_origin_date.isoformat()

    return PlannedLeg(
        train_number=seg.train.train_number,
        train_name=seg.train.train_name,
        series_key=f"{seg.train.train_number}#{origin_date_iso}",
        origin_station=board_stop.station_code,
        origin_name=origin_name,
        destination_station=alight_stop.station_code,
        destination_name=dest_name,
        origin_travel_date=origin_date_iso,
        scheduled_departure=to_iso_ist(seg.dep_dt),
        scheduled_arrival=to_iso_ist(seg.arr_dt),
        duration_min=duration_min,
        origin_stop_seq=board_stop.stop_seq,
        destination_stop_seq=alight_stop.stop_seq,
        distance_km=distance_km,
    )


def _find_boardings(
    stop: TimetableStop,
    *,
    earliest_board_dt: datetime,
    is_first_leg: bool,
    travel_date_val: date,
    max_layover_hours: int,
) -> list[tuple[datetime, date]]:
    if stop.dep_min_of_day is None or stop.dep_min_from_origin_day0 is None:
        return []
    dep_tod = stop.dep_min_of_day
    dep_day_offset = stop.dep_day_offset or 0

    if is_first_leg:
        dep_dt = datetime(
            travel_date_val.year, travel_date_val.month, travel_date_val.day, tzinfo=IST
        ) + timedelta(minutes=dep_tod)
        if dep_dt < earliest_board_dt:
            return []
        return [(dep_dt, travel_date_val - timedelta(days=dep_day_offset))]

    latest_board_dt = earliest_board_dt + timedelta(hours=max_layover_hours)
    board_dates = (
        earliest_board_dt.date(),
        earliest_board_dt.date() + timedelta(days=1),
    )
    matches: list[tuple[datetime, date]] = []
    for cal_date in board_dates:
        dep_dt = datetime(cal_date.year, cal_date.month, cal_date.day, tzinfo=IST) + timedelta(
            minutes=dep_tod
        )
        if earliest_board_dt <= dep_dt <= latest_board_dt:
            matches.append((dep_dt, cal_date - timedelta(days=dep_day_offset)))
    return matches


@dataclass(frozen=True)
class _PlannerGraph:
    safe_trains: dict[str, TrainSchedule]
    trains_at_stop: dict[str, list[tuple[TrainSchedule, int]]]


_GRAPH_CACHE: weakref.WeakKeyDictionary[TimetableIndex, _PlannerGraph] = (
    weakref.WeakKeyDictionary()
)


def _get_planner_graph(timetable: TimetableIndex) -> _PlannerGraph:
    cached = _GRAPH_CACHE.get(timetable)
    if cached is not None:
        return cached
    safe_trains: dict[str, TrainSchedule] = {}
    trains_at_stop: dict[str, list[tuple[TrainSchedule, int]]] = {}
    for sched in timetable.all_trains():
        if sched.is_placeholder or len(sched.stops) < 2:
            continue
        if inspect_train_schedule(sched).safe_for_journey:
            safe_trains[sched.train_number] = sched
            for idx, stop in enumerate(sched.stops):
                trains_at_stop.setdefault(stop.station_code, []).append((sched, idx))
    graph = _PlannerGraph(safe_trains=safe_trains, trains_at_stop=trains_at_stop)
    _GRAPH_CACHE[timetable] = graph
    return graph


def _insert_station_label(
    bucket: list[_PathLabel],
    candidate: _PathLabel,
    *,
    max_labels: int = _LABELS_PER_STATION,
) -> bool:
    if (
        len(bucket) >= max_labels
        and candidate.arrival_dt >= bucket[-1].arrival_dt
    ):
        return False
    # Reject identical train chains already stored for this station.
    for existing in bucket:
        if existing.used_trains == candidate.used_trains and existing.arrival_dt <= candidate.arrival_dt:
            return False

    bucket.append(candidate)
    bucket.sort(
        key=lambda lbl: (
            lbl.arrival_dt,
            len(lbl.legs),
            tuple(seg.train.train_number for seg in lbl.legs),
        )
    )
    if len(bucket) > max_labels:
        del bucket[max_labels:]
    return any(lbl is candidate for lbl in bucket)


def plan_journeys_raptor(
    timetable: TimetableIndex,
    station_index: StationIndex,
    *,
    origin_station: str,
    destination_station: str,
    travel_date: date | str,
    departure_after: str | None = None,
    max_transfers: int = MAX_SUPPORTED_TRANSFERS,
    transfer_type: str = DEFAULT_TRANSFER_TYPE,
    custom_buffer: Mapping[str, int] | None = None,
    max_results: int = DEFAULT_MAX_RESULTS,
    max_layover_hours: int = DEFAULT_MAX_LAYOVER_HOURS,
) -> PlanJourneysResult:
    """Plan 0-, 1-, and 2-transfer journeys via round-based RAPTOR scanning."""
    if isinstance(max_transfers, bool) or not isinstance(max_transfers, int) or not (0 <= max_transfers <= MAX_SUPPORTED_TRANSFERS):
        raise JourneyValidationError(
            "INVALID_MAX_TRANSFERS",
            f"max_transfers must be an integer between 0 and {MAX_SUPPORTED_TRANSFERS}, got {max_transfers!r}",
        )
    if isinstance(max_results, bool) or not isinstance(max_results, int) or not (1 <= max_results <= MAX_ALLOWED_RESULTS):
        raise JourneyValidationError(
            "INVALID_MAX_RESULTS",
            f"max_results must be an integer between 1 and {MAX_ALLOWED_RESULTS}, got {max_results!r}",
        )
    if max_layover_hours <= 0:
        raise JourneyValidationError(
            "INVALID_LAYOVER_WINDOW",
            f"max_layover_hours must be positive, got {max_layover_hours!r}",
        )

    try:
        parsed_travel_date = parse_travel_date(travel_date)
    except ValueError as exc:
        raise JourneyValidationError(
            "INVALID_DATE", f"Invalid travel_date {travel_date!r}: {exc}"
        ) from exc

    earliest_origin_dt = _parse_departure_after(parsed_travel_date, departure_after)
    resolved_type, buffer_profile = resolve_buffer_profile(transfer_type, custom_buffer)

    origin_code, origin_name = _resolve_station(station_index, origin_station, "Origin")
    dest_code, dest_name = _resolve_station(station_index, destination_station, "Destination")
    if origin_code == dest_code:
        raise JourneyValidationError(
            "INVALID_STATIONS", "Origin and destination stations must be different"
        )

    graph = _get_planner_graph(timetable)
    safe_trains = graph.safe_trains
    trains_at_stop = graph.trains_at_stop
    buffer_dict = buffer_profile.as_dict()

    if not safe_trains:
        return PlanJourneysResult(
            origin_station=origin_code,
            origin_name=origin_name,
            destination_station=dest_code,
            destination_name=dest_name,
            travel_date=parsed_travel_date.isoformat(),
            departure_after=to_iso_ist(earliest_origin_dt),
            max_transfers=max_transfers,
            transfer_type=resolved_type,
            buffer_profile=buffer_dict,
            candidates=(),
            message="No safe timetable schedules are available to plan this journey.",
        )

    round_labels: dict[int, dict[str, list[_PathLabel]]] = {0: {
        origin_code: [
            _PathLabel(
                station_code=origin_code,
                arrival_dt=earliest_origin_dt,
                legs=(),
                visited_stations=frozenset({origin_code}),
                used_trains=frozenset(),
            )
        ]
    }}
    marked_stations: set[str] = {origin_code}
    dest_paths: list[_PathLabel] = []
    seen_train_chains: set[tuple[tuple[str, str], ...]] = set()
    best_station_arr: dict[str, datetime] = {origin_code: earliest_origin_dt}

    total_rounds = max_transfers + 1
    for round_num in range(1, total_rounds + 1):
        prev_labels = round_labels[round_num - 1]
        current_round: dict[str, list[_PathLabel]] = {}
        next_marked: set[str] = set()
        is_final_round = round_num == total_rounds

        if is_final_round:
            # In the final round, only trains that stop at destination can complete a path.
            for train, dest_idx in trains_at_stop.get(dest_code, ()):
                dest_stop = train.stops[dest_idx]
                if dest_stop.arr_min_from_origin_day0 is None:
                    continue
                for board_idx in range(0, dest_idx):
                    board_stop = train.stops[board_idx]
                    if board_stop.station_code not in marked_stations:
                        continue
                    if board_stop.dep_min_from_origin_day0 is None:
                        continue
                    for prev_path in prev_labels.get(board_stop.station_code, ()):
                        if train.train_number in prev_path.used_trains:
                            continue
                        if dest_code in prev_path.visited_stations:
                            continue
                        earliest_board_dt = (
                            earliest_origin_dt
                            if round_num == 1
                            else prev_path.arrival_dt + timedelta(minutes=buffer_profile.minimum)
                        )
                        boardings = _find_boardings(
                            board_stop,
                            earliest_board_dt=earliest_board_dt,
                            is_first_leg=(round_num == 1),
                            travel_date_val=parsed_travel_date,
                            max_layover_hours=max_layover_hours,
                        )
                        for dep_dt, run_origin_date in boardings:
                            arr_dt = to_journey_datetime(
                                run_origin_date, dest_stop.arr_min_from_origin_day0
                            )
                            if arr_dt <= dep_dt:
                                continue
                            seg = _LegSegment(
                                train=train,
                                board_idx=board_idx,
                                alight_idx=dest_idx,
                                dep_dt=dep_dt,
                                arr_dt=arr_dt,
                                run_origin_date=run_origin_date,
                            )
                            new_legs = prev_path.legs + (seg,)
                            sig = tuple((s.train.train_number, s.dep_dt.isoformat()) for s in new_legs)
                            if sig not in seen_train_chains:
                                seen_train_chains.add(sig)
                                dest_paths.append(
                                    _PathLabel(
                                        station_code=dest_code,
                                        arrival_dt=arr_dt,
                                        legs=new_legs,
                                        visited_stations=prev_path.visited_stations | {dest_code},
                                        used_trains=prev_path.used_trains | {train.train_number},
                                    )
                                )
            break

        # Gather candidate routes reachable from any station marked in round_num - 1.
        earliest_board_index: dict[str, int] = {}
        for station_code in sorted(marked_stations):
            if not prev_labels.get(station_code):
                continue
            for train, stop_idx in trains_at_stop.get(station_code, ()):
                if stop_idx >= len(train.stops) - 1:
                    continue
                prev_idx = earliest_board_index.get(train.train_number)
                if prev_idx is None or stop_idx < prev_idx:
                    earliest_board_index[train.train_number] = stop_idx

        for train_no in sorted(earliest_board_index):
            train = safe_trains[train_no]
            start_idx = earliest_board_index[train_no]

            # Check every marked stop along this train's route in stop order.
            for board_idx in range(start_idx, len(train.stops) - 1):
                board_stop = train.stops[board_idx]
                if board_stop.station_code not in marked_stations:
                    continue
                if board_stop.dep_min_from_origin_day0 is None:
                    continue

                prev_paths = prev_labels.get(board_stop.station_code, ())
                for prev_path in prev_paths:
                    if train.train_number in prev_path.used_trains:
                        continue
                    earliest_board_dt = (
                        earliest_origin_dt
                        if round_num == 1
                        else prev_path.arrival_dt + timedelta(minutes=buffer_profile.minimum)
                    )
                    boardings = _find_boardings(
                        board_stop,
                        earliest_board_dt=earliest_board_dt,
                        is_first_leg=(round_num == 1),
                        travel_date_val=parsed_travel_date,
                        max_layover_hours=max_layover_hours,
                    )
                    if not boardings:
                        continue

                    for dep_dt, run_origin_date in boardings:
                        for alight_idx in range(board_idx + 1, len(train.stops)):
                            alight_stop = train.stops[alight_idx]
                            alight_code = alight_stop.station_code
                            if alight_code in prev_path.visited_stations:
                                continue
                            if alight_stop.arr_min_from_origin_day0 is None:
                                continue
                            arr_dt = to_journey_datetime(
                                run_origin_date, alight_stop.arr_min_from_origin_day0
                            )
                            if arr_dt <= dep_dt:
                                continue

                            if alight_code == dest_code:
                                seg = _LegSegment(
                                    train=train,
                                    board_idx=board_idx,
                                    alight_idx=alight_idx,
                                    dep_dt=dep_dt,
                                    arr_dt=arr_dt,
                                    run_origin_date=run_origin_date,
                                )
                                new_legs = prev_path.legs + (seg,)
                                sig = tuple(
                                    (s.train.train_number, s.dep_dt.isoformat()) for s in new_legs
                                )
                                if sig not in seen_train_chains:
                                    seen_train_chains.add(sig)
                                    dest_paths.append(
                                        _PathLabel(
                                            station_code=dest_code,
                                            arrival_dt=arr_dt,
                                            legs=new_legs,
                                            visited_stations=prev_path.visited_stations | {dest_code},
                                            used_trains=prev_path.used_trains | {train.train_number},
                                        )
                                    )
                                continue

                            # Exact RAPTOR pruning: skip if an equal-or-fewer-transfer round
                            # already reached this station at or before `arr_dt`.
                            known_arr = best_station_arr.get(alight_code)
                            if known_arr is not None and arr_dt >= known_arr:
                                continue
                            bucket = current_round.setdefault(alight_code, [])
                            if (
                                len(bucket) >= _LABELS_PER_STATION
                                and arr_dt >= bucket[-1].arrival_dt
                            ):
                                continue

                            seg = _LegSegment(
                                train=train,
                                board_idx=board_idx,
                                alight_idx=alight_idx,
                                dep_dt=dep_dt,
                                arr_dt=arr_dt,
                                run_origin_date=run_origin_date,
                            )
                            new_label = _PathLabel(
                                station_code=alight_code,
                                arrival_dt=arr_dt,
                                legs=prev_path.legs + (seg,),
                                visited_stations=prev_path.visited_stations | {alight_code},
                                used_trains=prev_path.used_trains | {train.train_number},
                            )
                            if _insert_station_label(bucket, new_label):
                                next_marked.add(alight_code)

        for station_code, labels_here in current_round.items():
            if labels_here:
                prev_best = best_station_arr.get(station_code)
                round_best = labels_here[0].arrival_dt
                if prev_best is None or round_best < prev_best:
                    best_station_arr[station_code] = round_best

        round_labels[round_num] = current_round
        marked_stations = next_marked
        if not marked_stations:
            break

    if not dest_paths:
        return PlanJourneysResult(
            origin_station=origin_code,
            origin_name=origin_name,
            destination_station=dest_code,
            destination_name=dest_name,
            travel_date=parsed_travel_date.isoformat(),
            departure_after=to_iso_ist(earliest_origin_dt),
            max_transfers=max_transfers,
            transfer_type=resolved_type,
            buffer_profile=buffer_dict,
            candidates=(),
            message=(
                f"No feasible journeys found from {origin_code} to {dest_code} "
                f"on {parsed_travel_date.isoformat()} with up to {max_transfers} transfer(s)."
            ),
        )

    # Convert paths into structured candidates and score deterministically.
    fastest_arrival_dt = min(p.arrival_dt for p in dest_paths)
    scored_candidates: list[tuple[tuple[Any, ...], PlannedJourney]] = []

    for path in dest_paths:
        planned_legs = tuple(_segment_to_planned_leg(seg, station_index) for seg in path.legs)
        planned_xfers: list[PlannedTransfer] = []
        min_slack: int | None = None
        reliability_penalty = 0

        for idx in range(len(path.legs) - 1):
            leg_prev = path.legs[idx]
            leg_next = path.legs[idx + 1]
            xfer_stop = leg_prev.train.stops[leg_prev.alight_idx]
            xfer_rec = station_index.lookup_by_code(xfer_stop.station_code)
            xfer_name = (xfer_rec.station_name if xfer_rec else "") or xfer_stop.station_name or xfer_stop.station_code
            wait_min = transfer_duration_minutes(leg_prev.arr_dt, leg_next.dep_dt)
            slack_above_min, reliability = _classify_buffer_reliability(wait_min, buffer_profile)
            if min_slack is None or slack_above_min < min_slack:
                min_slack = slack_above_min
            if reliability == "tight":
                reliability_penalty += 20
            elif reliability == "moderate":
                reliability_penalty += 5

            planned_xfers.append(
                PlannedTransfer(
                    transfer_id=(
                        f"plan-xfer-{idx + 1}-{leg_prev.train.train_number}-"
                        f"{leg_next.train.train_number}-{xfer_stop.station_code}-"
                        f"{leg_next.dep_dt.strftime('%H%M')}"
                    ),
                    station_code=xfer_stop.station_code,
                    station_name=xfer_name,
                    arriving_train=leg_prev.train.train_number,
                    departing_train=leg_next.train.train_number,
                    scheduled_arrival=to_iso_ist(leg_prev.arr_dt),
                    scheduled_departure=to_iso_ist(leg_next.dep_dt),
                    transfer_duration_min=wait_min,
                    transfer_type=resolved_type,
                    buffer_profile=buffer_dict,
                    slack_above_min_min=slack_above_min,
                    buffer_reliability=reliability,
                )
            )

        transfer_count = len(planned_xfers)
        if transfer_count == 0:
            overall_reliability = "direct"
            monitoring_eligible = False
            monitoring_reason = (
                "Direct single-train journey has no transfer connection to monitor."
            )
            handoff_payload = None
        elif transfer_count == 1:
            overall_reliability = planned_xfers[0].buffer_reliability
            leg0, leg1 = path.legs[0], path.legs[1]
            uses_canonical_stops = (
                leg0.board_idx == leg0.train.stop_index(planned_legs[0].origin_station)
                and leg0.alight_idx == leg0.train.stop_index(planned_xfers[0].station_code)
                and leg1.board_idx == leg1.train.stop_index(planned_xfers[0].station_code)
                and leg1.alight_idx == leg1.train.stop_index(planned_legs[1].destination_station)
            )
            if uses_canonical_stops:
                monitoring_eligible = True
                monitoring_reason = (
                    "Eligible for two-leg monitoring via POST /api/trips."
                )
                handoff_payload = {
                    "train_a": planned_legs[0].train_number,
                    "origin_station": planned_legs[0].origin_station,
                    "transfer_station": planned_xfers[0].station_code,
                    "train_b": planned_legs[1].train_number,
                    "destination_station": planned_legs[1].destination_station,
                    "travel_date": parsed_travel_date.isoformat(),
                    "transfer_type": resolved_type,
                    "allow_next_day_transfer": leg1.dep_dt.date() > leg0.arr_dt.date(),
                    "b_departure_date": leg1.dep_dt.date().isoformat(),
                    **(
                        {"custom_buffer": buffer_dict}
                        if resolved_type == "custom"
                        else {}
                    ),
                }
            else:
                monitoring_eligible = False
                monitoring_reason = (
                    "Route uses a repeated station stop on one train that cannot be tracked "
                    "unambiguously by the two-leg monitoring endpoint."
                )
                handoff_payload = None
        else:
            if any(x.buffer_reliability == "tight" for x in planned_xfers):
                overall_reliability = "tight"
            elif any(x.buffer_reliability == "moderate" for x in planned_xfers):
                overall_reliability = "moderate"
            else:
                overall_reliability = "comfortable"
            monitoring_eligible = False
            monitoring_reason = (
                "Multi-transfer (3-leg) journey cannot be sent directly to the two-leg monitoring API; "
                "inspect per-transfer risk below or monitor a single two-leg connection separately."
            )
            handoff_payload = None

        first_dep_dt = path.legs[0].dep_dt
        last_arr_dt = path.legs[-1].arr_dt
        total_duration_min = journey_duration_minutes(first_dep_dt, last_arr_dt)
        arrival_offset_min = max(
            0, round((last_arr_dt - fastest_arrival_dt).total_seconds() / 60)
        )
        reliability_rank = {
            "direct": 0,
            "comfortable": 1,
            "moderate": 2,
            "tight": 3,
        }.get(overall_reliability, 4)
        # Strict ranking priority per spec:
        #   1. Earliest arrival time
        #   2. Fewer transfers
        #   3. Better transfer-buffer reliability (plus larger slack above min)
        #   4. Deterministic tie-breakers (total duration, train numbers, departure)
        ranking_score = arrival_offset_min
        leg_chain = tuple(leg.train_number for leg in planned_legs)
        sort_key = (
            last_arr_dt,
            transfer_count,
            reliability_rank,
            -(min_slack if min_slack is not None else 10**6),
            total_duration_min,
            leg_chain,
            first_dep_dt,
        )

        xfer_chain = "-".join(x.station_code for x in planned_xfers) or "direct"
        candidate_id = (
            f"cand-{parsed_travel_date.isoformat()}-{'-'.join(leg_chain)}-"
            f"{xfer_chain}-{first_dep_dt.strftime('%H%M')}"
        )
        prelim = PlannedJourney(
            candidate_id=candidate_id,
            rank=0,
            travel_date=parsed_travel_date.isoformat(),
            origin_station=origin_code,
            destination_station=dest_code,
            departure_time=to_iso_ist(first_dep_dt),
            arrival_time=to_iso_ist(last_arr_dt),
            total_duration_min=total_duration_min,
            transfer_count=transfer_count,
            legs=planned_legs,
            transfers=tuple(planned_xfers),
            min_buffer_slack_min=min_slack,
            buffer_reliability=overall_reliability,
            ranking_score=ranking_score,
            monitoring_eligible=monitoring_eligible,
            monitoring_reason=monitoring_reason,
            handoff_payload=handoff_payload,
        )
        scored_candidates.append((sort_key, prelim))

    scored_candidates.sort(key=lambda item: item[0])
    # Deduplicate variants that use the exact same train sequence with identical
    # origin departure and destination arrival (e.g. parallel shared transfer stops),
    # keeping only the top-ranked (safest-buffer) option.
    deduped_items: list[PlannedJourney] = []
    seen_journey_sigs: set[tuple[tuple[str, ...], str, str]] = set()
    for _, item in scored_candidates:
        jsig = (
            tuple(leg.train_number for leg in item.legs),
            item.departure_time,
            item.arrival_time,
        )
        if jsig in seen_journey_sigs:
            continue
        seen_journey_sigs.add(jsig)
        deduped_items.append(item)
        if len(deduped_items) >= max_results:
            break

    ranked: list[PlannedJourney] = []
    for idx, item in enumerate(deduped_items, start=1):
        ranked.append(
            PlannedJourney(
                candidate_id=item.candidate_id,
                rank=idx,
                travel_date=item.travel_date,
                origin_station=item.origin_station,
                destination_station=item.destination_station,
                departure_time=item.departure_time,
                arrival_time=item.arrival_time,
                total_duration_min=item.total_duration_min,
                transfer_count=item.transfer_count,
                legs=item.legs,
                transfers=item.transfers,
                min_buffer_slack_min=item.min_buffer_slack_min,
                buffer_reliability=item.buffer_reliability,
                ranking_score=item.ranking_score,
                monitoring_eligible=item.monitoring_eligible,
                monitoring_reason=item.monitoring_reason,
                handoff_payload=item.handoff_payload,
            )
        )

    return PlanJourneysResult(
        origin_station=origin_code,
        origin_name=origin_name,
        destination_station=dest_code,
        destination_name=dest_name,
        travel_date=parsed_travel_date.isoformat(),
        departure_after=to_iso_ist(earliest_origin_dt),
        max_transfers=max_transfers,
        transfer_type=resolved_type,
        buffer_profile=buffer_dict,
        candidates=tuple(ranked),
        message=(
            f"Found {len(ranked)} feasible journey candidate(s) from {origin_code} "
            f"to {dest_code} on {parsed_travel_date.isoformat()}."
        ),
    )
