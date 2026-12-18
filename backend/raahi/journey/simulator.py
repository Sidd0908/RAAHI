"""Four-mode patchy-feed disruption simulator and local event bus (Person 2).

Produces StatusEvent records compatible with Person 1's ``StatusEvent`` contract
(``series_key``, ``delay_min``, ``last_station``, ``reported_at``,
``received_at``, ``source='simulated'``) and emits local ``DisruptionInjected``
events to trigger immediate evaluation without requiring AWS EventBridge.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable

from raahi.intelligence.risk import StatusEvent
from raahi.journey.time_utils import IST, parse_iso_datetime, to_iso_ist

SIMULATOR_MODES = ("normal", "patchy", "blackout", "jump")
# Deterministic emit/gap cycle for patchy feeds (True = emit, False = silent gap).
DEFAULT_PATCHY_PATTERN = (True, False, False, True, False)


@dataclass(frozen=True)
class SimulatedStatusRecord:
    """StatusEvent payload conforming to docs/API_CONTRACTS.md."""

    series_key: str
    delay_min: int
    last_station: str
    reported_at: str
    received_at: str
    source: str = "simulated"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_intelligence_status_event(self) -> StatusEvent:
        """Convert to Person 1's ``raahi.intelligence.risk.StatusEvent``."""
        return StatusEvent(
            series_key=self.series_key,
            delay_min=self.delay_min,
            last_station=self.last_station,
            reported_at=self.reported_at,
            received_at=self.received_at,
            source=self.source,
        )


@dataclass(frozen=True)
class DisruptionInjectedEvent:
    """Local equivalent of the roadmap's EventBridge ``DisruptionInjected`` event."""

    trip_id: str
    series_key: str
    mode: str
    injected_delay_min: int
    occurred_at: str
    status_event: dict[str, Any] | None
    source: str = "raahi.simulator"
    detail_type: str = "DisruptionInjected"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_eventbridge_entry(self, event_bus_name: str = "default") -> dict[str, str]:
        """Format as an AWS EventBridge ``put_events`` entry without calling AWS."""
        import json

        return {
            "EventBusName": event_bus_name,
            "Source": self.source,
            "DetailType": self.detail_type,
            "Detail": json.dumps(
                {
                    "trip_id": self.trip_id,
                    "series_key": self.series_key,
                    "mode": self.mode,
                    "injected_delay_min": self.injected_delay_min,
                    "occurred_at": self.occurred_at,
                    "status_event": self.status_event,
                }
            ),
        }


@dataclass
class SimulatorState:
    """Mutable state for a single simulated train feed."""

    trip_id: str
    series_key: str
    route_stations: tuple[str, ...]
    last_station: str
    latest_delay_min: int = 0
    latest_reported_at: str | None = None
    mode: str = "normal"
    tick_count: int = 0
    station_cursor: int = 0
    events: list[SimulatedStatusRecord] = field(default_factory=list)
    disruption_events: list[DisruptionInjectedEvent] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trip_id": self.trip_id,
            "series_key": self.series_key,
            "mode": self.mode,
            "last_station": self.last_station,
            "latest_delay_min": self.latest_delay_min,
            "latest_reported_at": self.latest_reported_at,
            "tick_count": self.tick_count,
            "emitted_count": len(self.events),
            "latest_event": self.events[-1].to_dict() if self.events else None,
        }


@dataclass(frozen=True)
class SimulationStepResult:
    """Result of one simulator step."""

    mode: str
    emitted: bool
    status_event: SimulatedStatusRecord | None
    disruption_event: DisruptionInjectedEvent | None
    data_age_min: float | None
    note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "emitted": self.emitted,
            "status_event": self.status_event.to_dict() if self.status_event else None,
            "disruption_event": (
                self.disruption_event.to_dict() if self.disruption_event else None
            ),
            "data_age_min": self.data_age_min,
            "note": self.note,
        }


class LocalEventDispatcher:
    """Simple synchronous in-process pub/sub for ``DisruptionInjected`` events."""

    def __init__(self) -> None:
        self._listeners: list[Callable[[DisruptionInjectedEvent], None]] = []

    def subscribe(self, listener: Callable[[DisruptionInjectedEvent], None]) -> None:
        self._listeners.append(listener)

    def publish(self, event: DisruptionInjectedEvent) -> None:
        for listener in self._listeners:
            listener(event)


def simulate_step(
    state: SimulatorState,
    *,
    mode: str | None = None,
    now: datetime | str | None = None,
    injected_delay_min: int | None = None,
    drift_min: int = 2,
    advance_station: bool = False,
    last_station_override: str | None = None,
    dispatcher: LocalEventDispatcher | None = None,
) -> SimulationStepResult:
    """Advance the simulator by one step under the requested mode.

    Contract: ``injected_delay_min`` is added to ``state.latest_delay_min`` at
    ``state.last_station`` (clamped to >= 0). In ``blackout`` mode, no update is
    emitted so ``data_age_min`` increases naturally from the last ``reported_at``.
    """
    active_mode = (mode or state.mode).strip().lower()
    if active_mode not in SIMULATOR_MODES:
        raise ValueError(
            f"Unsupported simulator mode {active_mode!r}; expected one of {SIMULATOR_MODES}"
        )

    state.mode = active_mode
    step_idx = state.tick_count
    state.tick_count += 1

    now_dt = (
        parse_iso_datetime(now).astimezone(IST)
        if now is not None
        else datetime.now(IST)
    ).replace(microsecond=0)

    if last_station_override:
        station = last_station_override.strip().upper()
        state.last_station = station
    elif advance_station and state.route_stations:
        state.station_cursor = min(
            state.station_cursor + 1, len(state.route_stations) - 1
        )
        state.last_station = state.route_stations[state.station_cursor]

    # Blackout: produce zero updates regardless of ticks so data_age grows naturally.
    # If an explicit injected_delay_min is passed in blackout mode without switching
    # to jump, blackout still suppresses feed updates unless mode == 'jump'.
    if active_mode == "blackout":
        age = _compute_age(now_dt, state.latest_reported_at)
        return SimulationStepResult(
            mode=active_mode,
            emitted=False,
            status_event=None,
            disruption_event=None,
            data_age_min=age,
            note="Blackout active: feed silent; data age increases naturally.",
        )

    if active_mode == "patchy":
        should_emit = DEFAULT_PATCHY_PATTERN[step_idx % len(DEFAULT_PATCHY_PATTERN)]
        # An explicit non-zero delay injection still delivers a delayed/patchy burst,
        # while normal patchy ticks follow the gap pattern.
        if not should_emit and injected_delay_min is None:
            age = _compute_age(now_dt, state.latest_reported_at)
            return SimulationStepResult(
                mode=active_mode,
                emitted=False,
                status_event=None,
                disruption_event=None,
                data_age_min=age,
                note="Patchy feed gap: update skipped on this tick.",
            )

    delta = 0
    if active_mode == "jump":
        delta = 45 if injected_delay_min is None else int(injected_delay_min)
    elif injected_delay_min is not None:
        delta = int(injected_delay_min)
    elif active_mode == "normal":
        delta = int(drift_min)

    new_delay = max(0, state.latest_delay_min + delta)
    state.latest_delay_min = new_delay
    reported_iso = to_iso_ist(now_dt)
    received_iso = to_iso_ist(now_dt + timedelta(seconds=1))
    state.latest_reported_at = reported_iso

    record = SimulatedStatusRecord(
        series_key=state.series_key,
        delay_min=new_delay,
        last_station=state.last_station,
        reported_at=reported_iso,
        received_at=received_iso,
        source="simulated",
    )
    state.events.append(record)

    disruption_evt: DisruptionInjectedEvent | None = None
    if active_mode == "jump" or (injected_delay_min is not None and injected_delay_min != 0):
        disruption_evt = DisruptionInjectedEvent(
            trip_id=state.trip_id,
            series_key=state.series_key,
            mode=active_mode,
            injected_delay_min=delta,
            occurred_at=reported_iso,
            status_event=record.to_dict(),
        )
        state.disruption_events.append(disruption_evt)
        if dispatcher is not None:
            dispatcher.publish(disruption_evt)

    note = (
        f"Emitted simulated status ({active_mode}): "
        f"{new_delay} min delay at {state.last_station}."
    )
    return SimulationStepResult(
        mode=active_mode,
        emitted=True,
        status_event=record,
        disruption_event=disruption_evt,
        data_age_min=0.0,
        note=note,
    )


def _compute_age(now_dt: datetime, latest_reported_at: str | None) -> float | None:
    if latest_reported_at is None:
        return None
    rep_dt = parse_iso_datetime(latest_reported_at)
    return round(max(0.0, (now_dt - rep_dt).total_seconds() / 60.0), 1)
