"""Person 2 local trip and simulated status-event storage interface.

Provides a clean Person 2-owned repository abstraction for local Phase 2
operation without touching Person 1's DynamoDB tables (FogTrips / FogStatusEvents)
or AWS infrastructure. In-memory storage is non-durable by design.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from raahi.journey.simulator import SimulatedStatusRecord, SimulatorState


@dataclass
class TripRecord:
    """Stored trip state in local/in-memory Person 2 mode."""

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


class TripRepository(Protocol):
    """Storage interface for Person 2 trips and local simulated StatusEvents."""

    storage_mode: str

    def save_trip(self, record: TripRecord) -> None: ...

    def get_trip(self, trip_id: str) -> TripRecord | None: ...

    def list_trips(self) -> list[TripRecord]: ...

    def append_status_event(
        self, trip_id: str, event: "SimulatedStatusRecord"
    ) -> None: ...

    def list_status_events(self, trip_id: str) -> list["SimulatedStatusRecord"]: ...


class InMemoryTripRepository:
    """Non-durable in-memory repository for local Phase 2 demonstrations."""

    storage_mode = "in_memory"

    def __init__(self) -> None:
        self.trips: dict[str, TripRecord] = {}
        self.status_events: dict[str, list["SimulatedStatusRecord"]] = defaultdict(list)

    def save_trip(self, record: TripRecord) -> None:
        if not record.trip_id or not record.trip_id.strip():
            raise ValueError("trip_id must be a non-empty string")
        self.trips[record.trip_id] = record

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
        return list(self.status_events.get(trip_id, []))
