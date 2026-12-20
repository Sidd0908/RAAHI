"""Local POST /api/assistant: serves the Ask RAAHI helper from the local repository.

The helper (raahi.intelligence.assistant) reads a DynamoDB-shaped TripStore. This adapter exposes the
local trip repository through the same few methods, so no assistant logic is duplicated.
Reads only; nothing is written.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from raahi.intelligence.assistant import assistant_response


class LocalAssistantStore:
    alerts_table = None  # alert history is not kept locally in the assistant's shape

    def __init__(self, repository: Any):
        self.repository = repository

    def get_trip(self, trip_id: str) -> dict | None:
        rec = self.repository.get_trip(trip_id)
        if rec is None:
            return None
        item: dict[str, Any] = {
            "trip_id": {"S": rec.trip_id},
            "status": {"S": "ACTIVE"},
            "itinerary": {"S": json.dumps(rec.itinerary, default=str)},
            "evaluation_count": {"N": str(rec.evaluation_count or 0)},
        }
        if rec.email:
            item["email"] = {"S": rec.email}
        if rec.latest_sim_clock:
            item["sim_clock"] = {"S": rec.latest_sim_clock}
        if rec.recovery_candidates:
            item["recovery_candidates"] = {"S": json.dumps(rec.recovery_candidates, default=str)}
        if rec.latest_assessment:
            item["latest_assessment"] = {"S": json.dumps(rec.latest_assessment, default=str)}
        return item

    def latest_status(self, series_key: str, as_of: Any, source: str | None = None):
        from raahi.intelligence.risk import to_datetime

        cutoff = to_datetime(as_of)
        best = None
        for trip in self.repository.list_trips():
            for ev in self.repository.list_status_events(trip.trip_id):
                if ev.series_key != series_key:
                    continue
                if source is not None and ev.source != source:
                    continue
                if to_datetime(ev.reported_at) > cutoff:
                    continue
                if best is None or to_datetime(ev.reported_at) > to_datetime(best.reported_at):
                    best = ev
        return None if best is None else best.to_intelligence_status_event()

    def alert_history(self, trip_id: str, limit: int = 5) -> list[dict]:
        return self.repository.list_alerts(trip_id, limit)


def handle_assistant(body: Any, service: Any) -> tuple[int, dict]:
    store = LocalAssistantStore(service.repository)
    return assistant_response(body, store, service.get_distributions(), datetime.now(timezone.utc))
