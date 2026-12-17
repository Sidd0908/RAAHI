"""Thin application service backing Person 2 API endpoints.

Delegates all domain work to ``raahi.journey`` modules and optionally calls
Person 1's ``assess_transfer`` when compiled delay distributions are present.
Never fabricates risk assessments or alert history when Person 1 artifacts or
tables are unavailable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from raahi.intelligence.distributions import DelayDistributions
from raahi.intelligence.risk import assess_transfer
from raahi.journey.recovery import find_next_services
from raahi.journey.simulator import (
    DisruptionInjectedEvent,
    LocalEventDispatcher,
    SimulatorState,
    simulate_step,
)
from raahi.journey.station_index import (
    DEFAULT_TIMETABLE_CSV,
    DEFAULT_ZONES_JSON,
    StationIndex,
    get_station_index,
)
from raahi.journey.time_utils import IST, parse_iso_datetime, to_iso_ist
from raahi.journey.timetable_index import TimetableIndex, get_timetable_index
from raahi.journey.validation import JourneyValidationError, validate_two_leg_journey

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_COMPILED_DIR = REPO_ROOT / "data" / "compiled"
COMPILED_FILES = (
    "delay_quantiles.json",
    "delay_increments.json",
    "train_runs.json",
)


def _try_load_distributions(compiled_dir: Path | None) -> DelayDistributions | None:
    if compiled_dir is None or not compiled_dir.exists():
        return None
    if not all((compiled_dir / name).exists() for name in COMPILED_FILES):
        return None
    try:
        return DelayDistributions.load(compiled_dir)
    except Exception:
        return None


@dataclass
class TripRecord:
    """Stored trip state in local/in-memory API mode."""

    trip_id: str
    created_at: str
    email: str | None
    itinerary: dict[str, Any]
    simulator_state: SimulatorState
    last_evaluated_at: str | None = None
    last_evaluation_trigger: str | None = None
    evaluation_count: int = 0
    latest_sim_clock: str | None = None
    alerts: list[dict[str, Any]] = field(default_factory=list)


class RaahiApiService:
    """Stateful API facade for local demo and Lambda HTTP handlers."""

    def __init__(
        self,
        *,
        timetable: TimetableIndex | None = None,
        station_index: StationIndex | None = None,
        distributions: DelayDistributions | None = None,
        csv_path: Path = DEFAULT_TIMETABLE_CSV,
        zones_path: Path = DEFAULT_ZONES_JSON,
        compiled_dir: Path | None = DEFAULT_COMPILED_DIR,
    ) -> None:
        self._csv_path = Path(csv_path)
        self._zones_path = Path(zones_path)
        self._compiled_dir = compiled_dir
        self._timetable = timetable
        self._station_index = station_index
        self._distributions = distributions
        self._distributions_checked = distributions is not None

        self.trips: dict[str, TripRecord] = {}
        self.dispatcher = LocalEventDispatcher()
        self.dispatcher.subscribe(self._on_disruption_injected)

    def _on_disruption_injected(self, event: DisruptionInjectedEvent) -> None:
        trip = self.trips.get(event.trip_id)
        if trip is None:
            return
        trip.last_evaluated_at = event.occurred_at
        trip.last_evaluation_trigger = f"DisruptionInjected:{event.mode}"
        trip.evaluation_count += 1

    def get_timetable(self) -> TimetableIndex | None:
        if self._timetable is not None:
            return self._timetable
        if self._csv_path.exists():
            self._timetable = get_timetable_index(self._csv_path)
        return self._timetable

    def get_stations(self) -> StationIndex | None:
        if self._station_index is not None:
            return self._station_index
        if self._csv_path.exists():
            self._station_index = get_station_index(self._csv_path, self._zones_path)
        return self._station_index

    def get_distributions(self) -> DelayDistributions | None:
        if not self._distributions_checked:
            self._distributions = _try_load_distributions(self._compiled_dir)
            self._distributions_checked = True
        return self._distributions

    def health(self) -> dict[str, Any]:
        tt = self.get_timetable()
        si = self.get_stations()
        dist = self.get_distributions()
        timetable_ready = tt is not None and tt.train_count > 0
        stations_ready = si is not None and si.count > 0
        return {
            "status": "ok" if (timetable_ready and stations_ready) else "degraded",
            "service": "raahi-person2-api",
            "time": to_iso_ist(datetime.now(IST)),
            "timetable": {
                "available": timetable_ready,
                "source": str(self._csv_path),
                "train_count": tt.train_count if tt else 0,
                "station_count": si.count if si else 0,
            },
            "intelligence": {
                "compiled_distributions_available": dist is not None,
                "compiled_dir": str(self._compiled_dir) if self._compiled_dir else None,
            },
            "active_trips": len(self.trips),
        }

    def search_stations(self, query: str, limit: int = 20) -> tuple[int, dict[str, Any]]:
        si = self.get_stations()
        if si is None:
            return 503, {
                "error": "TIMETABLE_UNAVAILABLE",
                "message": "Station index is unavailable because the timetable dataset is missing.",
                "stations": [],
            }
        matches = si.search(query, limit=max(1, min(limit, 100)))
        return 200, {
            "query": query,
            "count": len(matches),
            "stations": [m.to_dict() for m in matches],
        }

    def search_trains(self, query: str, limit: int = 20) -> tuple[int, dict[str, Any]]:
        tt = self.get_timetable()
        if tt is None:
            return 503, {
                "error": "TIMETABLE_UNAVAILABLE",
                "message": "Timetable index is unavailable because the timetable dataset is missing.",
                "trains": [],
            }
        matches = tt.search_trains(query, limit=max(1, min(limit, 100)))
        return 200, {
            "query": query,
            "count": len(matches),
            "trains": [m.to_summary_dict() for m in matches],
        }

    def create_trip(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        tt = self.get_timetable()
        si = self.get_stations()
        if tt is None or si is None:
            return 503, {
                "error": "TIMETABLE_UNAVAILABLE",
                "message": "Cannot validate journey: timetable dataset is not available.",
            }

        required = (
            "train_a",
            "origin_station",
            "transfer_station",
            "train_b",
            "destination_station",
            "travel_date",
        )
        missing = [k for k in required if not str(payload.get(k, "")).strip()]
        if missing:
            return 400, {
                "error": "MISSING_FIELDS",
                "message": f"Missing required field(s): {', '.join(missing)}",
                "missing_fields": missing,
            }

        custom_buffer = payload.get("custom_buffer") or payload.get("buffer_profile")
        transfer_type = str(payload.get("transfer_type") or "different_platform")
        allow_next_day = bool(payload.get("allow_next_day_transfer", False))
        b_dep_date = payload.get("b_departure_date")
        email = str(payload["email"]).strip() if payload.get("email") else None

        trip_id = f"trip-{uuid4().hex[:8]}"
        try:
            validated = validate_two_leg_journey(
                tt,
                si,
                train_a=str(payload["train_a"]),
                origin_station=str(payload["origin_station"]),
                transfer_station=str(payload["transfer_station"]),
                train_b=str(payload["train_b"]),
                destination_station=str(payload["destination_station"]),
                travel_date=str(payload["travel_date"]),
                transfer_type=transfer_type,
                custom_buffer=custom_buffer,
                transfer_id=f"xfer-{trip_id}",
                allow_next_day_transfer=allow_next_day,
                b_departure_date=str(b_dep_date) if b_dep_date else None,
            )
        except JourneyValidationError as exc:
            return 422, {
                "error": exc.code,
                "message": exc.message,
                "details": exc.details,
            }

        sched_a = tt.get_train(validated.leg_a.train_number)
        assert sched_a is not None
        seg_stops = tuple(
            s.station_code
            for s in sched_a.stops[
                validated.leg_a.origin_stop_seq - 1 : validated.leg_a.destination_stop_seq
            ]
        )
        sim_state = SimulatorState(
            trip_id=trip_id,
            series_key=validated.leg_a.series_key,
            route_stations=seg_stops,
            last_station=validated.leg_a.origin_station,
            latest_delay_min=0,
            latest_reported_at=None,
            mode="normal",
        )
        record = TripRecord(
            trip_id=trip_id,
            created_at=to_iso_ist(datetime.now(IST)),
            email=email,
            itinerary=validated.to_dict(),
            simulator_state=sim_state,
        )
        self.trips[trip_id] = record
        return 201, self._build_trip_view(record)

    def get_trip(
        self, trip_id: str, *, now: datetime | str | None = None
    ) -> tuple[int, dict[str, Any]]:
        record = self.trips.get(trip_id)
        if record is None:
            return 404, {
                "error": "TRIP_NOT_FOUND",
                "message": f"Trip {trip_id!r} was not found.",
            }
        effective_now = now if now is not None else record.latest_sim_clock
        return 200, self._build_trip_view(record, now=effective_now)

    def list_trips(self) -> tuple[int, dict[str, Any]]:
        return 200, {
            "count": len(self.trips),
            "trips": [self._build_trip_view(r) for r in self.trips.values()],
        }

    def get_trip_alerts(self, trip_id: str) -> tuple[int, dict[str, Any]]:
        record = self.trips.get(trip_id)
        if record is None:
            return 404, {
                "error": "TRIP_NOT_FOUND",
                "message": f"Trip {trip_id!r} was not found.",
            }
        return 200, {
            "trip_id": trip_id,
            "alerts": list(record.alerts),
            "integration_status": "unavailable",
            "message": (
                "Person 1 alert history (DynamoDB FogAlerts) is not wired in local "
                "Person 2 mode; no alerts fabricated."
            ),
        }

    def simulate_trip(
        self, trip_id: str, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        record = self.trips.get(trip_id)
        if record is None:
            return 404, {
                "error": "TRIP_NOT_FOUND",
                "message": f"Trip {trip_id!r} was not found.",
            }

        mode = payload.get("mode")
        injected_delay = payload.get("injected_delay_min")
        raw_drift = payload.get("drift_min", 2)
        advance_station = bool(payload.get("advance_station", False))
        last_station = payload.get("last_station")
        now_val = payload.get("now")

        if isinstance(raw_drift, bool):
            return 400, {
                "error": "INVALID_DRIFT",
                "message": f"drift_min must be an integer, got {raw_drift!r}",
            }
        try:
            drift_min = int(raw_drift)
        except (TypeError, ValueError):
            return 400, {
                "error": "INVALID_DRIFT",
                "message": f"drift_min must be an integer, got {raw_drift!r}",
            }

        if injected_delay is not None:
            if isinstance(injected_delay, bool):
                return 400, {
                    "error": "INVALID_DELAY",
                    "message": f"injected_delay_min must be an integer, got {injected_delay!r}",
                }
            try:
                injected_delay = int(injected_delay)
            except (TypeError, ValueError):
                return 400, {
                    "error": "INVALID_DELAY",
                    "message": f"injected_delay_min must be an integer, got {injected_delay!r}",
                }

        try:
            step = simulate_step(
                record.simulator_state,
                mode=str(mode) if mode is not None else None,
                now=now_val,
                injected_delay_min=injected_delay,
                drift_min=drift_min,
                advance_station=advance_station,
                last_station_override=str(last_station) if last_station else None,
                dispatcher=self.dispatcher,
            )
        except ValueError as exc:
            return 400, {"error": "INVALID_SIMULATION_REQUEST", "message": str(exc)}

        eval_now = (
            to_iso_ist(parse_iso_datetime(now_val).astimezone(IST))
            if now_val is not None
            else (
                step.status_event.reported_at
                if step.status_event
                else (record.latest_sim_clock or to_iso_ist(datetime.now(IST)))
            )
        )
        record.latest_sim_clock = eval_now
        trip_view = self._build_trip_view(record, now=eval_now)
        return 200, {
            "simulation": step.to_dict(),
            "trip": trip_view,
        }

    def _build_trip_view(
        self, record: TripRecord, *, now: datetime | str | None = None
    ) -> dict[str, Any]:
        now_dt = (
            parse_iso_datetime(now).astimezone(IST)
            if now is not None
            else datetime.now(IST)
        )
        itinerary = record.itinerary
        leg_a = itinerary["leg_a"]
        leg_b = itinerary["leg_b"]
        transfer = itinerary["transfer"]
        sim_state = record.simulator_state

        latest_event = sim_state.events[-1] if sim_state.events else None
        data_age_min: float | None = None
        if latest_event is not None:
            rep_dt = parse_iso_datetime(latest_event.reported_at)
            data_age_min = round(max(0.0, (now_dt - rep_dt).total_seconds() / 60.0), 1)

        # Compute expected arrival using latest known delay (0 min when no status yet).
        known_delay = latest_event.delay_min if latest_event is not None else 0
        sched_arr_dt = parse_iso_datetime(transfer["scheduled_arrival"])
        expected_arr_dt = sched_arr_dt + timedelta(minutes=known_delay)

        tt = self.get_timetable()
        recovery = find_next_services(
            tt,
            transfer_station=transfer["station_code"],
            destination_station=leg_b["destination_station"],
            expected_arrival=expected_arr_dt,
            min_buffer_min=int(transfer["buffer_profile"]["min"]),
            exclude_trains={leg_a["train_number"], leg_b["train_number"]},
            lookahead_hours=12,
            limit=2,
        )

        # Call Person 1's assess_transfer ONLY if compiled distributions are available.
        risk_payload: dict[str, Any] | None = None
        risk_status = "unavailable"
        risk_reason: str | None = (
            "Person 1 compiled delay distributions (data/compiled/) are not present; "
            "risk assessment is omitted rather than fabricated."
        )
        dist = self.get_distributions()
        if dist is not None:
            from raahi.intelligence.config import BufferProfile
            from raahi.intelligence.risk import Transfer as IntelligenceTransfer

            bp = transfer["buffer_profile"]
            p1_transfer = IntelligenceTransfer(
                transfer_id=transfer["transfer_id"],
                station_code=transfer["station_code"],
                arriving_train=transfer["arriving_train"],
                departing_train=transfer["departing_train"],
                scheduled_arrival=transfer["scheduled_arrival"],
                scheduled_departure=transfer["scheduled_departure"],
                buffer_profile=BufferProfile(
                    minimum=int(bp["min"]),
                    typical=int(bp["typical"]),
                    maximum=int(bp["max"]),
                ),
            )
            p1_status = (
                latest_event.to_intelligence_status_event()
                if latest_event is not None
                else None
            )
            assessment = assess_transfer(
                p1_transfer,
                p1_status,
                now_dt,
                dist,
            )
            risk_payload = assessment.to_dict()
            risk_status = "available"
            risk_reason = None

        return {
            "trip_id": record.trip_id,
            "created_at": record.created_at,
            "email": record.email,
            "evaluated_at": to_iso_ist(now_dt),
            "itinerary": itinerary,
            "latest_status": latest_event.to_dict() if latest_event else None,
            "data_age_min": data_age_min,
            "expected_arrival": to_iso_ist(expected_arr_dt),
            "risk_status": risk_status,
            "risk_unavailable_reason": risk_reason,
            "risk_assessment": risk_payload,
            "next_services": [s.to_dict() for s in recovery.next_services],
            "next_services_message": recovery.message,
            "decision_deadline": recovery.decision_deadline,
            "decision_deadline_assumption": recovery.decision_deadline_assumption,
            "simulator": {
                **sim_state.to_dict(),
                "disruption_events": [e.to_dict() for e in sim_state.disruption_events[-10:]],
            },
            "evaluation_meta": {
                "evaluation_count": record.evaluation_count,
                "last_evaluated_at": record.last_evaluated_at,
                "last_evaluation_trigger": record.last_evaluation_trigger,
            },
            "alerts": list(record.alerts),
        }


_DEFAULT_SERVICE: RaahiApiService | None = None


def get_default_service() -> RaahiApiService:
    global _DEFAULT_SERVICE
    if _DEFAULT_SERVICE is None:
        _DEFAULT_SERVICE = RaahiApiService()
    return _DEFAULT_SERVICE
