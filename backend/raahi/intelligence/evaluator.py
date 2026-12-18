"""Trip evaluation loop (Person 1, Phase 2 skeleton).

For every ACTIVE trip in FogTrips: read the latest status event of train A from
FogStatusEvents, run ``assess_transfer`` and write the RiskAssessment back to the trip.
Alert decisions (``decide_alert``) and SNS sending come in Phase 3.

Nothing is invented when inputs are missing: a trip with no status gets the library's
"silent" assessment, and a trip that cannot be assessed (bad itinerary, no risk
artifacts) gets ``evaluation_error`` instead of a risk value.
"""

from __future__ import annotations

import gzip
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Iterable

from raahi.intelligence.distributions import DelayDistributions
from raahi.intelligence.risk import assess_transfer
from raahi.intelligence.trip_store import StoredTrip, TripStore, sort_key_time

logger = logging.getLogger(__name__)

ARTIFACT_FILES = ("delay_quantiles.json", "delay_increments.json", "train_runs.json")


@dataclass
class EvaluationSummary:
    evaluated_at: str
    trips_seen: int = 0
    assessed: int = 0
    errors: int = 0
    labels: dict[str, int] = field(default_factory=dict)
    error_trips: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"evaluated_at": self.evaluated_at, "trips_seen": self.trips_seen, "assessed": self.assessed,
                "errors": self.errors, "labels": self.labels, "error_trips": self.error_trips}


def load_distributions_from_s3(s3: Any, bucket: str, prefix: str = "") -> DelayDistributions:
    """Read the compiled artifacts uploaded as ``<prefix><name>.gz`` (gzip JSON)."""
    parts = []
    for name in ARTIFACT_FILES:
        body = s3.get_object(Bucket=bucket, Key=f"{prefix}{name}.gz")["Body"].read()
        parts.append(json.loads(gzip.decompress(body).decode("utf-8")))
    return DelayDistributions(*parts)


def evaluate_trip(store: TripStore, item: dict, distributions: DelayDistributions | None,
                  wall_now: datetime) -> tuple[str | None, str | None]:
    """Assess one trip item and write the result. Returns (risk_label, error)."""
    trip_id = item.get("trip_id", {}).get("S", "?")
    try:
        trip = StoredTrip.from_item(item)
        if distributions is None:
            raise RuntimeError("risk artifacts unavailable; no assessment written")
        now = trip.sim_clock or sort_key_time(wall_now)
        status = store.latest_status(trip.arriving_series_key(), now)
        assessment = assess_transfer(trip.transfer(), status, now, distributions)
    except Exception as exc:  # one bad trip must not stop the loop
        msg = f"{type(exc).__name__}: {exc}"
        logger.warning(json.dumps({"event": "evaluate_trip_error", "trip_id": trip_id, "error": msg}))
        store.write_error(trip_id, msg, wall_now)
        return None, msg
    store.write_assessment(trip.trip_id, assessment.to_dict(), now, wall_now)
    logger.info(json.dumps({"event": "trip_assessed", "trip_id": trip.trip_id, "label": assessment.risk_label,
                            "p_miss_pess": assessment.p_miss_pess, "staleness": assessment.staleness_state,
                            "status_found": status is not None, "clock": "sim" if trip.sim_clock else "wall"}))
    return assessment.risk_label, None


def evaluate_trips(store: TripStore, distributions: DelayDistributions | None, wall_now: datetime,
                   items: Iterable[dict] | None = None) -> EvaluationSummary:
    """Evaluate the given trip items, or every ACTIVE trip when ``items`` is None."""
    summary = EvaluationSummary(evaluated_at=sort_key_time(wall_now))
    for item in (store.active_trips() if items is None else items):
        summary.trips_seen += 1
        label, err = evaluate_trip(store, item, distributions, wall_now)
        if err:
            summary.errors += 1
            summary.error_trips.append(item.get("trip_id", {}).get("S", "?"))
        else:
            summary.assessed += 1
            summary.labels[label] = summary.labels.get(label, 0) + 1
    return summary


def evaluate_one(store: TripStore, trip_id: str, distributions: DelayDistributions | None,
                 wall_now: datetime) -> EvaluationSummary:
    """Evaluate a single trip now (used by the DisruptionInjected event)."""
    item = store.get_trip(trip_id)
    return evaluate_trips(store, distributions, wall_now, items=[item] if item else [])


class CachedDistributions:
    """Loads the artifacts once per Lambda container. After a failure it retries on the next call,
    so uploading the artifacts later fixes a running container without a redeploy."""

    def __init__(self, loader: Callable[[], DelayDistributions]):
        self._loader = loader
        self._value: DelayDistributions | None = None
        self.error: str | None = None

    def get(self) -> DelayDistributions | None:
        if self._value is None:
            try:
                self._value = self._loader()
                self.error = None
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}"
                logger.error(json.dumps({"event": "artifacts_unavailable", "error": self.error}))
        return self._value
