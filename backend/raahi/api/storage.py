"""Person 2 trip and simulated status-event repository implementations.

Supports two storage modes controlled via ``RAAHI_STORAGE``:
- ``memory`` (default): non-durable in-memory repository for local tests/dev.
- ``dynamodb``: persists trips to ``FogTrips``, simulated StatusEvents to
  ``FogStatusEvents``, and reads alert history from ``FogAlerts`` using
  Person 1's codecs (``trip_to_item``, ``status_event_to_item``,
  ``sort_key_time``, ``TripStore``) in ``raahi.intelligence.trip_store``.

Evaluator-owned DynamoDB attributes (``latest_assessment``, ``assessed_at``,
``evaluated_at``, ``evaluation_count``, ``evaluation_error``, ``alert_state``,
``alert_version``, ``latest_decision``) are read-only for Person 2 and are
never overwritten by simulator or trip updates.
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

from raahi.intelligence.trip_store import (
    ACTIVE,
    TripStore,
    item_to_status_event,
    sort_key_time,
    trip_to_item,
)
from raahi.journey.time_utils import IST, to_iso_ist

if TYPE_CHECKING:
    from raahi.journey.simulator import SimulatedStatusRecord, SimulatorState

DEFAULT_ALERT_HISTORY_LIMIT = 50
_MAX_ISO_CUTOFF = to_iso_ist(datetime(9999, 12, 31, 23, 59, 59, tzinfo=IST))


@dataclass
class TripRecord:
    """Trip record unifying local/in-memory state and DynamoDB FogTrips reads."""

    trip_id: str
    created_at: str
    email: str | None
    itinerary: dict[str, Any]
    simulator_state: "SimulatorState"
    last_evaluated_at: str | None = None
    last_evaluation_trigger: str | None = None
    evaluation_count: int = 0
    latest_sim_clock: str | None = None
    alerts: list[dict[str, Any]] = field(default_factory=list)
    recovery_candidates: list[dict[str, Any]] | None = None
    # Evaluator-owned read-only attributes populated from FogTrips in DynamoDB mode.
    latest_assessment: dict[str, Any] | None = None
    assessed_at: str | None = None
    evaluated_at: str | None = None
    latest_decision: dict[str, Any] | None = None
    evaluation_error: str | None = None
    alert_state: dict[str, Any] | None = None
    alert_version: int = 0


class TripRepository(Protocol):
    """Storage interface for Person 2 trips, StatusEvents, and alert history reads."""

    storage_mode: str

    def save_trip(self, record: TripRecord) -> None: ...

    def update_sim_clock(self, trip_id: str, sim_clock: str) -> None: ...

    def get_trip(self, trip_id: str) -> TripRecord | None: ...

    def list_trips(self) -> list[TripRecord]: ...

    def append_status_event(
        self, trip_id: str, event: "SimulatedStatusRecord"
    ) -> None: ...

    def list_status_events(self, trip_id: str) -> list["SimulatedStatusRecord"]: ...

    def list_alerts(
        self, trip_id: str, limit: int = DEFAULT_ALERT_HISTORY_LIMIT
    ) -> list[dict[str, Any]]: ...


class InMemoryTripRepository:
    """Non-durable in-memory repository for local tests and development."""

    storage_mode = "in_memory"

    def __init__(self) -> None:
        self.trips: dict[str, TripRecord] = {}
        self.status_events: dict[str, list["SimulatedStatusRecord"]] = defaultdict(list)

    def save_trip(self, record: TripRecord) -> None:
        if not record.trip_id or not record.trip_id.strip():
            raise ValueError("trip_id must be a non-empty string")
        self.trips[record.trip_id] = record

    def update_sim_clock(self, trip_id: str, sim_clock: str) -> None:
        trip = self.trips.get(trip_id)
        if trip is None:
            raise KeyError(f"Cannot update sim_clock for unknown trip {trip_id!r}")
        trip.latest_sim_clock = sort_key_time(sim_clock)

    def get_trip(self, trip_id: str) -> TripRecord | None:
        return self.trips.get(trip_id)

    def list_trips(self) -> list[TripRecord]:
        return list(self.trips.values())

    def append_status_event(
        self, trip_id: str, event: "SimulatedStatusRecord"
    ) -> None:
        trip = self.trips.get(trip_id)
        if trip is None:
            raise KeyError(f"Cannot record status event for unknown trip {trip_id!r}")
        if event.series_key != trip.simulator_state.series_key:
            raise ValueError(
                f"StatusEvent series_key {event.series_key!r} does not match trip "
                f"series_key {trip.simulator_state.series_key!r}"
            )
        if not event.source:
            raise ValueError("StatusEvent source must be non-empty")
        self.status_events[trip_id].append(event)

    def list_status_events(self, trip_id: str) -> list["SimulatedStatusRecord"]:
        trip = self.trips.get(trip_id)
        if trip is None:
            return []
        events = list(self.status_events.get(trip_id, []))
        is_simulated_trip = trip.latest_sim_clock is not None
        if is_simulated_trip:
            return [e for e in events if e.source == "simulated"]
        return [e for e in events if e.source != "simulated"]

    def list_alerts(
        self, trip_id: str, limit: int = DEFAULT_ALERT_HISTORY_LIMIT
    ) -> list[dict[str, Any]]:
        trip = self.trips.get(trip_id)
        if trip is None:
            return []
        ordered = sorted(
            trip.alerts,
            key=lambda a: str(a.get("sent_at") or ""),
            reverse=True,
        )
        return [dict(item) for item in ordered[:limit]]


class DynamoDBTripRepository:
    """AWS DynamoDB repository delegating codecs and queries to ``TripStore``.

    Uses ``PutItem`` solely for initial creation and ``UpdateItem`` on ``sim_clock``
    only for simulator progression so Person 1's evaluator attributes remain intact.
    """

    storage_mode = "dynamodb"

    def __init__(
        self,
        *,
        trips_table: str,
        status_table: str,
        alerts_table: str | None = None,
        dynamodb_client: Any = None,
        region_name: str | None = None,
    ) -> None:
        if not trips_table or not status_table:
            raise RuntimeError(
                "DynamoDB storage requires TRIPS_TABLE and STATUS_TABLE environment variables."
            )
        if dynamodb_client is None:
            try:
                import boto3  # provided in Lambda runtime or AWS environments
            except ImportError as exc:  # pragma: no cover - exercised when boto3 missing
                raise RuntimeError(
                    "RAAHI_STORAGE=dynamodb requires boto3 to be installed or a client injected."
                ) from exc
            kwargs = {"region_name": region_name} if region_name else {}
            dynamodb_client = boto3.client("dynamodb", **kwargs)

        self.client = dynamodb_client
        self.trips_table = trips_table
        self.status_table = status_table
        self.alerts_table = alerts_table
        self.store = TripStore(dynamodb_client, trips_table, status_table, alerts_table)
        # Lightweight per-process simulator counter cache so patchy/blackout tick
        # progression works across requests without writing custom keys to FogTrips.
        self._sim_states: dict[str, "SimulatorState"] = {}

    def save_trip(self, record: TripRecord) -> None:
        if not record.trip_id or not record.trip_id.strip():
            raise ValueError("trip_id must be a non-empty string")
        email = record.email.strip() if record.email and record.email.strip() else None
        item = trip_to_item(
            record.trip_id,
            record.itinerary,
            record.created_at,
            email=email,
            status=ACTIVE,
            sim_clock=record.latest_sim_clock,
            recovery_candidates=record.recovery_candidates,
        )
        self.store.put_trip(item)
        self._sim_states[record.trip_id] = record.simulator_state

    def update_sim_clock(self, trip_id: str, sim_clock: str) -> None:
        self.client.update_item(
            TableName=self.trips_table,
            Key={"trip_id": {"S": trip_id}},
            UpdateExpression="SET sim_clock = :sc",
            ConditionExpression="attribute_exists(trip_id)",
            ExpressionAttributeValues={":sc": {"S": sort_key_time(sim_clock)}},
        )

    def get_trip(self, trip_id: str) -> TripRecord | None:
        item = self.store.get_trip(trip_id)
        if item is None:
            return None
        return self._item_to_trip_record(item)

    def list_trips(self) -> list[TripRecord]:
        return [self._item_to_trip_record(item) for item in self.store.active_trips()]

    def append_status_event(
        self, trip_id: str, event: "SimulatedStatusRecord"
    ) -> None:
        item = self.store.get_trip(trip_id)
        if item is None:
            raise KeyError(f"Cannot record status event for unknown trip {trip_id!r}")
        itinerary = json.loads(item["itinerary"]["S"])
        expected_series = itinerary["leg_a"]["series_key"]
        if event.series_key != expected_series:
            raise ValueError(
                f"StatusEvent series_key {event.series_key!r} does not match trip "
                f"series_key {expected_series!r}"
            )
        if not event.source:
            raise ValueError("StatusEvent source must be non-empty")
        self.store.put_status_event(event.to_intelligence_status_event())

    def _query_status_events(
        self,
        series_key: str,
        *,
        as_of: str | None = None,
        simulated_only: bool | None = None,
    ) -> list["SimulatedStatusRecord"]:
        from raahi.journey.simulator import SimulatedStatusRecord

        cutoff = sort_key_time(as_of) if as_of else _MAX_ISO_CUTOFF
        events: list[SimulatedStatusRecord] = []
        kwargs: dict[str, Any] = {
            "TableName": self.status_table,
            "KeyConditionExpression": "series_key = :k AND reported_at <= :t",
            "ExpressionAttributeValues": {
                ":k": {"S": series_key},
                ":t": {"S": cutoff},
            },
            "ScanIndexForward": True,
            "Limit": 200,
        }
        while True:
            resp = self.client.query(**kwargs)
            for row in resp.get("Items", []):
                ev = item_to_status_event(row)
                if simulated_only is True and ev.source != "simulated":
                    continue
                if simulated_only is False and ev.source == "simulated":
                    continue
                events.append(
                    SimulatedStatusRecord(
                        series_key=ev.series_key,
                        delay_min=ev.delay_min,
                        last_station=ev.last_station,
                        reported_at=ev.reported_at,
                        received_at=ev.received_at or ev.reported_at,
                        source=ev.source,
                    )
                )
            if "LastEvaluatedKey" not in resp:
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        return events

    def list_status_events(self, trip_id: str) -> list["SimulatedStatusRecord"]:
        item = self.store.get_trip(trip_id)
        if item is None:
            return []
        itinerary = json.loads(item["itinerary"]["S"])
        series_key = itinerary["leg_a"]["series_key"]
        sim_clock = item.get("sim_clock", {}).get("S")
        return self._query_status_events(
            series_key,
            as_of=sim_clock,
            simulated_only=sim_clock is not None,
        )

    def list_alerts(
        self, trip_id: str, limit: int = DEFAULT_ALERT_HISTORY_LIMIT
    ) -> list[dict[str, Any]]:
        if not self.alerts_table:
            return []
        return self.store.alert_history(trip_id, limit=limit)

    def _item_to_trip_record(self, item: dict[str, Any]) -> TripRecord:
        from raahi.journey.simulator import SimulatorState

        trip_id = item["trip_id"]["S"]
        itinerary = json.loads(item["itinerary"]["S"])
        leg_a = itinerary["leg_a"]
        series_key = leg_a["series_key"]
        sim_clock = item.get("sim_clock", {}).get("S")

        status_events = self._query_status_events(
            series_key,
            as_of=sim_clock,
            simulated_only=sim_clock is not None,
        )
        cached = self._sim_states.get(trip_id)
        if cached is not None:
            # Synchronize authoritative events from DynamoDB while preserving local tick counter/mode.
            cached.events = list(status_events)
            if status_events:
                latest = status_events[-1]
                cached.latest_delay_min = latest.delay_min
                cached.last_station = latest.last_station
                cached.latest_reported_at = latest.reported_at
            sim_state = cached
        else:
            origin_station = leg_a.get("origin_station", "")
            latest = status_events[-1] if status_events else None
            sim_state = SimulatorState(
                trip_id=trip_id,
                series_key=series_key,
                route_stations=(origin_station,) if origin_station else (),
                last_station=latest.last_station if latest else origin_station,
                latest_delay_min=latest.delay_min if latest else 0,
                latest_reported_at=latest.reported_at if latest else None,
                mode="normal",
                tick_count=len(status_events),
                events=list(status_events),
            )
            self._sim_states[trip_id] = sim_state

        rc_raw = item.get("recovery_candidates", {}).get("S")
        la_raw = item.get("latest_assessment", {}).get("S")
        as_raw = item.get("alert_state", {}).get("S")
        ld_raw = item.get("latest_decision", {}).get("S")
        evaluated_at = item.get("evaluated_at", {}).get("S")
        assessed_at = item.get("assessed_at", {}).get("S")
        eval_error = item.get("evaluation_error", {}).get("S")
        eval_count = int(item.get("evaluation_count", {}).get("N", "0"))
        alert_version = int(item.get("alert_version", {}).get("N", "0"))

        return TripRecord(
            trip_id=trip_id,
            created_at=item.get("created_at", {}).get("S", ""),
            email=item.get("email", {}).get("S"),
            itinerary=itinerary,
            simulator_state=sim_state,
            last_evaluated_at=evaluated_at,
            evaluation_count=eval_count,
            latest_sim_clock=sim_clock,
            alerts=[],
            recovery_candidates=json.loads(rc_raw) if rc_raw else None,
            latest_assessment=json.loads(la_raw) if la_raw else None,
            assessed_at=assessed_at,
            evaluated_at=evaluated_at,
            latest_decision=json.loads(ld_raw) if ld_raw else None,
            evaluation_error=eval_error,
            alert_state=json.loads(as_raw) if as_raw else None,
            alert_version=alert_version,
        )


def get_storage_mode_from_env() -> str:
    """Read normalized storage mode from ``RAAHI_STORAGE`` (default ``memory``)."""
    raw = os.environ.get("RAAHI_STORAGE", "memory").strip().lower()
    if raw in ("memory", "in_memory", ""):
        return "memory"
    if raw == "dynamodb":
        return "dynamodb"
    raise ValueError(
        f"Unsupported RAAHI_STORAGE={raw!r}; expected 'memory' or 'dynamodb'."
    )


def create_trip_repository_from_env(
    *,
    dynamodb_client: Any = None,
) -> TripRepository:
    """Instantiate ``TripRepository`` based on ``RAAHI_STORAGE`` env setting."""
    mode = get_storage_mode_from_env()
    if mode == "memory":
        return InMemoryTripRepository()

    trips_table = os.environ.get("TRIPS_TABLE", "").strip()
    status_table = os.environ.get("STATUS_TABLE", "").strip()
    alerts_table = os.environ.get("ALERTS_TABLE", "").strip() or None
    region = (
        os.environ.get("AWS_REGION", "").strip()
        or os.environ.get("AWS_DEFAULT_REGION", "").strip()
        or None
    )
    return DynamoDBTripRepository(
        trips_table=trips_table,
        status_table=status_table,
        alerts_table=alerts_table,
        dynamodb_client=dynamodb_client,
        region_name=region,
    )
