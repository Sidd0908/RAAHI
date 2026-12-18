"""Thin application service backing Person 2 API endpoints.

Delegates all domain work to ``raahi.journey`` modules and optionally calls
Person 1's ``assess_transfer`` when compiled delay distributions are present.
Never fabricates risk assessments or alert history when Person 1 artifacts or
tables are unavailable.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote
from uuid import uuid4

from raahi.api.storage import (
    DEFAULT_ALERT_HISTORY_LIMIT,
    DynamoDBTripRepository,
    InMemoryTripRepository,
    TripRecord,
    TripRepository,
    create_trip_repository_from_env,
)
from raahi.intelligence.distributions import DelayDistributions
from raahi.intelligence.risk import assess_transfer
from raahi.intelligence.trip_store import sort_key_time
from raahi.journey.planner import DEFAULT_MAX_RESULTS, MAX_SUPPORTED_TRANSFERS, plan_journeys_raptor
from raahi.journey.recovery import NextServicesResult, calculate_decision_deadline, find_next_services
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
from raahi.journey.timetable_validation import inspect_timetable_index, inspect_train_schedule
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


_SENSITIVE_MARKERS = (
    "credential",
    "secret",
    "token",
    "password",
    "akia",
    "asia",
    "signature",
    "authorization",
    "accesskey",
)


def _sanitize_aws_error(exc: Exception, *, operation: str) -> str:
    """Return a safe, client-facing AWS/storage error message without leaking secrets."""
    exc_name = type(exc).__name__
    response = getattr(exc, "response", None)
    aws_code: str | None = None
    if isinstance(response, dict):
        err = response.get("Error")
        if isinstance(err, dict) and isinstance(err.get("Code"), str):
            aws_code = err["Code"].strip()

    raw_msg = str(exc)
    lower_msg = raw_msg.lower()
    lower_name = exc_name.lower()

    if (
        "nocredentials" in lower_name
        or "partialcredentials" in lower_name
        or "unable to locate credentials" in lower_msg
        or any(marker in lower_msg for marker in _SENSITIVE_MARKERS)
    ):
        return f"AWS credentials or authorization are unavailable during {operation}."
    if aws_code == "ResourceNotFoundException" or "resourcenotfound" in lower_name:
        return f"Configured AWS resource was not found during {operation} (ResourceNotFoundException)."
    if aws_code in ("AccessDeniedException", "UnrecognizedClientException"):
        return f"AWS authorization failed ({aws_code}) during {operation}."
    if aws_code:
        return f"AWS {operation} failed ({aws_code})."
    return f"Storage operation ({operation}) failed ({exc_name})."


def _sanitize_upstream_detail(raw: str, *, fallback: str) -> str:
    cleaned = " ".join(raw.split()).strip()
    if not cleaned:
        return fallback
    lower = cleaned.lower()
    if any(marker in lower for marker in _SENSITIVE_MARKERS):
        return fallback
    return cleaned[:240]


class RaahiApiService:
    """Stateful API facade for local demo and Lambda HTTP handlers."""

    def __init__(
        self,
        *,
        timetable: TimetableIndex | None = None,
        station_index: StationIndex | None = None,
        distributions: DelayDistributions | None = None,
        repository: TripRepository | None = None,
        events_client: Any = None,
        event_bus_name: str | None = None,
        alerts_api_base_url: str | None = None,
        alerts_fetcher: Callable[[str], dict[str, Any]] | None = None,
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

        self.repository: TripRepository = repository or create_trip_repository_from_env()
        self._events_client = events_client
        self._event_bus_name = (
            event_bus_name
            or os.environ.get("RAAHI_EVENT_BUS_NAME", "default").strip()
            or "default"
        )
        raw_alerts_url = (
            alerts_api_base_url
            if alerts_api_base_url is not None
            else os.environ.get("RAAHI_ALERTS_API_BASE_URL", "")
        )
        self.alerts_api_base_url = raw_alerts_url.strip().rstrip("/") or None
        self.alerts_fetcher = alerts_fetcher
        self._dispatched_eventbridge_keys: set[str] = set()

        self.dispatcher = LocalEventDispatcher()
        self.dispatcher.subscribe(self._on_disruption_injected)

    @property
    def trips(self) -> dict[str, TripRecord]:
        if isinstance(self.repository, InMemoryTripRepository):
            return self.repository.trips
        return {t.trip_id: t for t in self.repository.list_trips()}

    def _on_disruption_injected(self, event: DisruptionInjectedEvent) -> None:
        if not isinstance(self.repository, InMemoryTripRepository):
            return
        trip = self.repository.get_trip(event.trip_id)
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
        quality = inspect_timetable_index(tt).to_dict() if timetable_ready and tt is not None else None

        storage_healthy = True
        storage_error: str | None = None
        active_trips = 0
        try:
            active_trips = len(self.repository.list_trips())
        except Exception as exc:
            storage_healthy = False
            storage_error = _sanitize_aws_error(exc, operation="health storage check")

        overall_ok = timetable_ready and stations_ready and storage_healthy
        return {
            "status": "ok" if overall_ok else "degraded",
            "service": "raahi-person2-api",
            "time": sort_key_time(datetime.now(IST)),
            "timetable": {
                "available": timetable_ready,
                "source": str(self._csv_path),
                "train_count": tt.train_count if tt else 0,
                "station_count": si.count if si else 0,
                **({"quality": quality} if quality is not None else {}),
            },
            "intelligence": {
                "compiled_distributions_available": dist is not None,
                "compiled_dir": str(self._compiled_dir) if self._compiled_dir else None,
            },
            "storage_mode": self.repository.storage_mode,
            "storage_healthy": storage_healthy,
            **({"storage_error": storage_error} if storage_error is not None else {}),
            "active_trips": active_trips,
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

    def plan_journeys(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """Plan 0-, 1-, or 2-transfer journeys (Mode B) via RAPTOR without persisting a trip."""
        tt = self.get_timetable()
        si = self.get_stations()
        if tt is None or si is None:
            return 503, {
                "error": "TIMETABLE_UNAVAILABLE",
                "message": "Cannot plan journey: timetable dataset is not available.",
            }

        required = ("origin_station", "destination_station", "travel_date")
        missing = [
            k
            for k in required
            if payload.get(k) is None
            or (isinstance(payload.get(k), str) and not payload[k].strip())
        ]
        if missing:
            return 400, {
                "error": "MISSING_FIELDS",
                "message": f"Missing required field(s): {', '.join(missing)}",
                "missing_fields": missing,
            }

        non_string = [k for k in required if not isinstance(payload.get(k), str)]
        if non_string:
            return 400, {
                "error": "INVALID_FIELD_TYPE",
                "message": f"Expected string value for field(s): {', '.join(non_string)}",
                "fields": non_string,
            }

        raw_departure_after = payload.get("departure_after")
        if raw_departure_after is not None and not isinstance(raw_departure_after, str):
            return 400, {
                "error": "INVALID_FIELD_TYPE",
                "message": "departure_after must be an HH:MM string",
            }

        raw_max_transfers = payload.get("max_transfers", MAX_SUPPORTED_TRANSFERS)
        if isinstance(raw_max_transfers, bool) or not isinstance(raw_max_transfers, int):
            return 400, {
                "error": "INVALID_FIELD_TYPE",
                "message": "max_transfers must be an integer between 0 and 2",
            }

        raw_max_results = payload.get("max_results", DEFAULT_MAX_RESULTS)
        if isinstance(raw_max_results, bool) or not isinstance(raw_max_results, int):
            return 400, {
                "error": "INVALID_FIELD_TYPE",
                "message": "max_results must be an integer",
            }

        custom_buffer = payload.get("custom_buffer")
        if custom_buffer is None and "buffer_profile" in payload:
            custom_buffer = payload.get("buffer_profile")

        raw_transfer_type = payload.get("transfer_type")
        if raw_transfer_type is None:
            transfer_type = "different_platform"
        elif isinstance(raw_transfer_type, str):
            transfer_type = raw_transfer_type.strip() or "different_platform"
        else:
            return 400, {
                "error": "INVALID_FIELD_TYPE",
                "message": "transfer_type must be a string",
            }

        try:
            planned = plan_journeys_raptor(
                tt,
                si,
                origin_station=str(payload["origin_station"]),
                destination_station=str(payload["destination_station"]),
                travel_date=str(payload["travel_date"]),
                departure_after=raw_departure_after,
                max_transfers=raw_max_transfers,
                transfer_type=transfer_type,
                custom_buffer=custom_buffer,
                max_results=raw_max_results,
            )
        except JourneyValidationError as exc:
            return 422, {
                "error": exc.code,
                "message": exc.message,
                "details": exc.details,
            }

        return 200, planned.to_dict()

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
        missing = [
            k
            for k in required
            if payload.get(k) is None
            or (isinstance(payload.get(k), str) and not payload[k].strip())
        ]
        if missing:
            return 400, {
                "error": "MISSING_FIELDS",
                "message": f"Missing required field(s): {', '.join(missing)}",
                "missing_fields": missing,
            }

        non_string = [k for k in required if not isinstance(payload.get(k), str)]
        if non_string:
            return 400, {
                "error": "INVALID_FIELD_TYPE",
                "message": f"Expected string value for field(s): {', '.join(non_string)}",
                "fields": non_string,
            }

        custom_buffer = payload.get("custom_buffer")
        if custom_buffer is None and "buffer_profile" in payload:
            custom_buffer = payload.get("buffer_profile")

        raw_transfer_type = payload.get("transfer_type")
        if raw_transfer_type is None:
            transfer_type = "different_platform"
        elif isinstance(raw_transfer_type, str):
            transfer_type = raw_transfer_type.strip() or "different_platform"
        else:
            return 400, {
                "error": "INVALID_FIELD_TYPE",
                "message": "transfer_type must be a string",
            }

        raw_allow_next = payload.get("allow_next_day_transfer", False)
        if not isinstance(raw_allow_next, bool):
            return 400, {
                "error": "INVALID_FIELD_TYPE",
                "message": "allow_next_day_transfer must be a boolean",
            }
        allow_next_day = raw_allow_next

        b_dep_date = payload.get("b_departure_date")
        if b_dep_date is not None and not isinstance(b_dep_date, str):
            return 400, {
                "error": "INVALID_FIELD_TYPE",
                "message": "b_departure_date must be an ISO YYYY-MM-DD string",
            }

        raw_email = payload.get("email")
        if raw_email is not None and not isinstance(raw_email, str):
            return 400, {
                "error": "INVALID_FIELD_TYPE",
                "message": "email must be a string",
            }
        email = raw_email.strip() if raw_email and raw_email.strip() else None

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
        candidate_lookup = find_next_services(
            tt,
            transfer_station=validated.transfer.station_code,
            destination_station=validated.leg_b.destination_station,
            expected_arrival=validated.transfer.scheduled_arrival,
            min_buffer_min=int(validated.transfer.buffer_profile["min"]),
            exclude_trains={validated.leg_a.train_number, validated.leg_b.train_number},
            lookahead_hours=12,
            limit=8,
        )
        recovery_candidates = [
            opt.to_alert_contract_dict() for opt in candidate_lookup.next_services
        ]
        sim_state = SimulatorState(
            trip_id=trip_id,
            series_key=validated.leg_a.series_key,
            route_stations=seg_stops,
            last_station=validated.leg_a.origin_station,
            latest_delay_min=0,
            latest_reported_at=None,
            mode="normal",
        )
        initial_sim_clock = sort_key_time(datetime.now(IST))
        record = TripRecord(
            trip_id=trip_id,
            created_at=initial_sim_clock,
            email=email,
            itinerary=validated.to_dict(),
            simulator_state=sim_state,
            latest_sim_clock=initial_sim_clock,
            recovery_candidates=recovery_candidates,
        )
        try:
            self.repository.save_trip(record)
        except Exception as exc:
            return self._storage_error_response(exc, operation="save trip")
        return 201, self._build_trip_view(record, now=record.latest_sim_clock)

    @staticmethod
    def _storage_error_response(exc: Exception, *, operation: str) -> tuple[int, dict[str, Any]]:
        return 502, {
            "error": "STORAGE_ERROR",
            "message": _sanitize_aws_error(exc, operation=operation),
        }

    def get_trip(
        self, trip_id: str, *, now: datetime | str | None = None
    ) -> tuple[int, dict[str, Any]]:
        try:
            record = self.repository.get_trip(trip_id)
        except Exception as exc:
            return self._storage_error_response(exc, operation="get trip")
        if record is None:
            return 404, {
                "error": "TRIP_NOT_FOUND",
                "message": f"Trip {trip_id!r} was not found.",
            }
        effective_now = now if now is not None else record.latest_sim_clock
        try:
            return 200, self._build_trip_view(record, now=effective_now)
        except ValueError as exc:
            return 400, {
                "error": "INVALID_TIMESTAMP",
                "message": str(exc),
            }
        except Exception as exc:
            return self._storage_error_response(exc, operation="build trip view")

    def list_trips(self) -> tuple[int, dict[str, Any]]:
        try:
            trips = self.repository.list_trips()
            return 200, {
                "count": len(trips),
                "trips": [self._build_trip_view(r) for r in trips],
            }
        except Exception as exc:
            return self._storage_error_response(exc, operation="list trips")

    def get_trip_events(self, trip_id: str) -> tuple[int, dict[str, Any]]:
        try:
            record = self.repository.get_trip(trip_id)
        except Exception as exc:
            return self._storage_error_response(exc, operation="get trip")
        if record is None:
            return 404, {
                "error": "TRIP_NOT_FOUND",
                "message": f"Trip {trip_id!r} was not found.",
            }
        try:
            events = self.repository.list_status_events(trip_id)
        except Exception as exc:
            return self._storage_error_response(exc, operation="list status events")
        return 200, {
            "trip_id": trip_id,
            "series_key": record.simulator_state.series_key,
            "storage_mode": self.repository.storage_mode,
            "count": len(events),
            "status_events": [e.to_dict() for e in events],
        }

    def get_trip_alerts(self, trip_id: str) -> tuple[int, dict[str, Any]]:
        if self.alerts_fetcher is not None:
            try:
                raw = self.alerts_fetcher(trip_id)
                return 200, self._normalize_alerts_response(trip_id, raw.get("alerts", []), source="upstream")
            except Exception as exc:
                return 502, {
                    "error": "ALERTS_UPSTREAM_ERROR",
                    "message": _sanitize_aws_error(exc, operation="fetch upstream alert history"),
                }

        if isinstance(self.repository, DynamoDBTripRepository) and self.repository.alerts_table:
            try:
                rows = self.repository.list_alerts(trip_id, limit=DEFAULT_ALERT_HISTORY_LIMIT)
                return 200, self._normalize_alerts_response(trip_id, rows, source="dynamodb")
            except Exception as exc:
                return 502, {
                    "error": "AWS_ALERTS_ERROR",
                    "message": _sanitize_aws_error(exc, operation="query FogAlerts"),
                }

        if self.alerts_api_base_url:
            encoded_id = quote(trip_id, safe="")
            url = f"{self.alerts_api_base_url}/api/trips/{encoded_id}/alerts"
            try:
                req = urllib.request.Request(url, headers={"Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=8) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                return 200, self._normalize_alerts_response(
                    trip_id, payload.get("alerts", []), source="upstream"
                )
            except urllib.error.HTTPError as exc:
                raw_body = ""
                try:
                    raw_body = exc.read().decode("utf-8", errors="replace")
                except Exception:
                    raw_body = ""
                detail_msg = _sanitize_upstream_detail(
                    raw_body, fallback=f"HTTP {exc.code}"
                )
                try:
                    parsed_err = json.loads(raw_body) if raw_body else {}
                    if isinstance(parsed_err, dict) and isinstance(parsed_err.get("message"), str):
                        detail_msg = _sanitize_upstream_detail(
                            parsed_err["message"], fallback=f"HTTP {exc.code}"
                        )
                except json.JSONDecodeError:
                    pass
                return 502, {
                    "error": "ALERTS_UPSTREAM_ERROR",
                    "message": f"Upstream alerts endpoint returned HTTP {exc.code}: {detail_msg}",
                }
            except urllib.error.URLError as exc:
                reason = _sanitize_upstream_detail(
                    str(getattr(exc, "reason", exc)),
                    fallback="network or DNS error",
                )
                return 502, {
                    "error": "ALERTS_UPSTREAM_ERROR",
                    "message": f"Failed to reach upstream alerts endpoint: {reason}",
                }
            except (json.JSONDecodeError, TimeoutError, OSError) as exc:
                return 502, {
                    "error": "ALERTS_UPSTREAM_ERROR",
                    "message": _sanitize_aws_error(exc, operation="parse upstream alerts response"),
                }

        rows = self.repository.list_alerts(trip_id, limit=DEFAULT_ALERT_HISTORY_LIMIT)
        normalized = self._normalize_alerts_response(trip_id, rows, source="in_memory")
        normalized["integration_status"] = "unavailable"
        normalized["message"] = (
            "Person 1 alert history (DynamoDB FogAlerts) is not wired in local "
            "in-memory mode; no alerts fabricated."
        )
        return 200, normalized

    @staticmethod
    def _normalize_alerts_response(
        trip_id: str, rows: list[dict[str, Any]], *, source: str
    ) -> dict[str, Any]:
        ordered = sorted(
            [dict(r) for r in rows],
            key=lambda r: str(r.get("sent_at") or ""),
            reverse=True,
        )[:DEFAULT_ALERT_HISTORY_LIMIT]
        return {
            "trip_id": trip_id,
            "count": len(ordered),
            "alerts": ordered,
            "source": source,
        }

    def simulate_trip(
        self, trip_id: str, payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        try:
            record = self.repository.get_trip(trip_id)
        except Exception as exc:
            return self._storage_error_response(exc, operation="get trip for simulate")
        if record is None:
            return 404, {
                "error": "TRIP_NOT_FOUND",
                "message": f"Trip {trip_id!r} was not found.",
            }

        mode = payload.get("mode")
        injected_delay = payload.get("injected_delay_min")
        raw_drift = payload.get("drift_min", 2)
        raw_advance = payload.get("advance_station", False)
        last_station = payload.get("last_station")
        now_val = payload.get("now")

        if mode is not None and not isinstance(mode, str):
            return 400, {
                "error": "INVALID_SIMULATION_REQUEST",
                "message": "mode must be a string",
            }
        if not isinstance(raw_advance, bool):
            return 400, {
                "error": "INVALID_SIMULATION_REQUEST",
                "message": "advance_station must be a boolean",
            }
        if last_station is not None and not isinstance(last_station, str):
            return 400, {
                "error": "INVALID_SIMULATION_REQUEST",
                "message": "last_station must be a station code string",
            }
        if now_val is not None and not isinstance(now_val, (str, datetime)):
            return 400, {
                "error": "INVALID_SIMULATION_REQUEST",
                "message": "now must be an ISO 8601 timestamp string with offset",
            }
        advance_station = raw_advance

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

        tt = self.get_timetable()
        if tt is not None and len(record.simulator_state.route_stations) <= 1:
            sched_a = tt.get_train(record.itinerary["leg_a"]["train_number"])
            if sched_a is not None:
                seg_stops = tuple(
                    s.station_code
                    for s in sched_a.stops[
                        record.itinerary["leg_a"]["origin_stop_seq"]
                        - 1 : record.itinerary["leg_a"]["destination_stop_seq"]
                    ]
                )
                if seg_stops:
                    record.simulator_state.route_stations = seg_stops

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

        eval_now = sort_key_time(
            parse_iso_datetime(now_val).astimezone(IST)
            if now_val is not None
            else (
                step.status_event.reported_at
                if step.status_event
                else (record.latest_sim_clock or datetime.now(IST))
            )
        )

        try:
            if step.status_event is not None:
                self.repository.append_status_event(trip_id, step.status_event)
            self.repository.update_sim_clock(trip_id, eval_now)
        except Exception as exc:
            return self._storage_error_response(exc, operation="persist simulation update")

        record.latest_sim_clock = eval_now
        if step.disruption_event is not None and (
            self._events_client is not None
            or self.repository.storage_mode == "dynamodb"
        ):
            eb_err = self._publish_disruption_to_eventbridge(step.disruption_event)
            if eb_err is not None:
                trip_view = self._build_trip_view(record, now=eval_now)
                return 502, {
                    "error": "EVENTBRIDGE_PUBLISH_FAILED",
                    "message": eb_err,
                    "simulation": step.to_dict(),
                    "trip": trip_view,
                }

        trip_view = self._build_trip_view(record, now=eval_now)
        return 200, {
            "simulation": step.to_dict(),
            "trip": trip_view,
        }

    def _get_events_client(self) -> Any:
        if self._events_client is None:
            try:
                import boto3  # provided in Lambda runtime or AWS environments
            except ImportError as exc:  # pragma: no cover - exercised when boto3 missing
                raise RuntimeError(
                    "EventBridge publishing requires boto3 or an injected events client."
                ) from exc
            region = (
                os.environ.get("AWS_REGION", "").strip()
                or os.environ.get("AWS_DEFAULT_REGION", "").strip()
                or None
            )
            kwargs = {"region_name": region} if region else {}
            self._events_client = boto3.client("events", **kwargs)
        return self._events_client

    def _publish_disruption_to_eventbridge(
        self, event: DisruptionInjectedEvent
    ) -> str | None:
        dedupe_key = (
            f"{event.trip_id}|{event.occurred_at}|{event.mode}|{event.injected_delay_min}"
        )
        if dedupe_key in self._dispatched_eventbridge_keys:
            return None
        entry = event.to_eventbridge_entry(self._event_bus_name)
        try:
            client = self._get_events_client()
            resp = client.put_events(Entries=[entry])
        except Exception as exc:
            return _sanitize_aws_error(exc, operation="EventBridge put_events")

        failed_count = int((resp or {}).get("FailedEntryCount", 0) or 0)
        if failed_count > 0:
            entries = (resp or {}).get("Entries") or []
            err_detail = next((e for e in entries if e.get("ErrorCode") or e.get("ErrorMessage")), {})
            code = err_detail.get("ErrorCode", "UnknownError")
            msg = _sanitize_upstream_detail(
                str(err_detail.get("ErrorMessage") or ""),
                fallback="put_events entry failed",
            )
            return f"EventBridge rejected DisruptionInjected event ({code}): {msg}"

        self._dispatched_eventbridge_keys.add(dedupe_key)
        return None

    def _build_trip_view(
        self, record: TripRecord, *, now: datetime | str | None = None
    ) -> dict[str, Any]:
        now_dt = (
            parse_iso_datetime(now).astimezone(IST)
            if now is not None
            else datetime.now(IST)
        ).replace(microsecond=0)
        itinerary = record.itinerary
        leg_a = itinerary["leg_a"]
        leg_b = itinerary["leg_b"]
        transfer = itinerary["transfer"]
        sim_state = record.simulator_state

        visible_events = (
            sim_state.events
            if isinstance(self.repository, DynamoDBTripRepository)
            else self.repository.list_status_events(record.trip_id)
        )
        latest_event = visible_events[-1] if visible_events else None
        data_age_min: float | None = None
        if latest_event is not None:
            rep_dt = parse_iso_datetime(latest_event.reported_at)
            data_age_min = round(max(0.0, (now_dt - rep_dt).total_seconds() / 60.0), 1)

        # Compute expected arrival using latest known delay (0 min when no status yet).
        known_delay = latest_event.delay_min if latest_event is not None else 0
        sched_arr_dt = parse_iso_datetime(transfer["scheduled_arrival"])
        expected_arr_dt = sched_arr_dt + timedelta(minutes=known_delay)
        min_buf = int(transfer["buffer_profile"]["min"])

        tt = self.get_timetable()
        timetable_warnings: list[str] = []
        if tt is not None:
            for tr_num in (leg_a["train_number"], leg_b["train_number"]):
                sched = tt.get_train(tr_num)
                if sched is not None:
                    q = inspect_train_schedule(sched)
                    timetable_warnings.extend(q.warnings)
            recovery = find_next_services(
                tt,
                transfer_station=transfer["station_code"],
                destination_station=leg_b["destination_station"],
                expected_arrival=expected_arr_dt,
                min_buffer_min=min_buf,
                exclude_trains={leg_a["train_number"], leg_b["train_number"]},
                lookahead_hours=12,
                limit=2,
            )
            next_services_payload = [s.to_dict() for s in recovery.next_services]
            next_services_message = recovery.message
            decision_deadline = recovery.decision_deadline
            decision_deadline_assumption = recovery.decision_deadline_assumption
        elif record.recovery_candidates:
            earliest_dt = expected_arr_dt + timedelta(minutes=min_buf)
            feasible = [
                c
                for c in sorted(
                    record.recovery_candidates,
                    key=lambda item: (item["departure"], item["train_number"]),
                )
                if parse_iso_datetime(c["departure"]) >= earliest_dt
            ][:2]
            next_services_payload = feasible
            if feasible:
                decision_deadline, decision_deadline_assumption = calculate_decision_deadline(
                    feasible[0]["departure"],
                    min_buf,
                    train_number=feasible[0]["train_number"],
                )
                next_services_message = (
                    f"Found {len(feasible)} feasible onward service(s) from stored candidates."
                )
            else:
                decision_deadline, decision_deadline_assumption = calculate_decision_deadline(
                    None, min_buf
                )
                next_services_message = "None found in stored recovery candidates after expected arrival."
        else:
            recovery = find_next_services(
                None,
                transfer_station=transfer["station_code"],
                destination_station=leg_b["destination_station"],
                expected_arrival=expected_arr_dt,
                min_buffer_min=min_buf,
            )
            next_services_payload = []
            next_services_message = recovery.message
            decision_deadline = recovery.decision_deadline
            decision_deadline_assumption = recovery.decision_deadline_assumption

        # Evaluator read-only precedence: if evaluation_error is set, surface the error
        # cleanly rather than showing stale risk; otherwise prefer FogTrips.latest_assessment
        # and only fall back to local distributions when AWS results are absent.
        risk_payload: dict[str, Any] | None = None
        risk_status = "unavailable"
        risk_reason: str | None = (
            "Person 1 compiled delay distributions (data/compiled/) are not present; "
            "risk assessment is omitted rather than fabricated."
        )
        if record.evaluation_error:
            risk_status = "error"
            risk_payload = None
            risk_reason = record.evaluation_error
        elif record.latest_assessment is not None:
            risk_status = "available"
            risk_payload = dict(record.latest_assessment)
            risk_reason = None
        else:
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

        alerts_error: str | None = None
        if isinstance(self.repository, DynamoDBTripRepository) and self.repository.alerts_table:
            try:
                alerts_list = self.repository.list_alerts(
                    record.trip_id, limit=DEFAULT_ALERT_HISTORY_LIMIT
                )
            except Exception as exc:
                alerts_list = []
                alerts_error = _sanitize_aws_error(exc, operation="read FogAlerts")
        else:
            alerts_list = list(record.alerts)

        recent_status_events = [e.to_dict() for e in visible_events[-20:]]

        return {
            "trip_id": record.trip_id,
            "created_at": record.created_at,
            "email": record.email,
            "evaluated_at": sort_key_time(now_dt),
            "itinerary": itinerary,
            "latest_status": latest_event.to_dict() if latest_event else None,
            "data_age_min": data_age_min,
            "expected_arrival": to_iso_ist(expected_arr_dt),
            "risk_status": risk_status,
            "risk_unavailable_reason": risk_reason,
            "risk_assessment": risk_payload,
            "evaluation_error": record.evaluation_error,
            "latest_decision": record.latest_decision,
            "timetable_warnings": timetable_warnings,
            "next_services": next_services_payload,
            "next_services_message": next_services_message,
            "recovery_candidates": record.recovery_candidates or [],
            "decision_deadline": decision_deadline,
            "decision_deadline_assumption": decision_deadline_assumption,
            "simulator": {
                **sim_state.to_dict(),
                "storage_mode": self.repository.storage_mode,
                "status_events": recent_status_events,
                "disruption_events": [e.to_dict() for e in sim_state.disruption_events[-10:]],
            },
            "evaluation_meta": {
                "evaluation_count": record.evaluation_count,
                "last_evaluated_at": record.evaluated_at or record.last_evaluated_at,
                "last_evaluation_trigger": record.last_evaluation_trigger,
                "assessed_at": record.assessed_at,
                "evaluation_error": record.evaluation_error,
            },
            "alerts": alerts_list,
            **({"alerts_error": alerts_error} if alerts_error is not None else {}),
        }


_DEFAULT_SERVICE: RaahiApiService | None = None


def get_default_service() -> RaahiApiService:
    global _DEFAULT_SERVICE
    if _DEFAULT_SERVICE is None:
        _DEFAULT_SERVICE = RaahiApiService()
    return _DEFAULT_SERVICE
