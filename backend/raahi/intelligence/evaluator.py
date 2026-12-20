"""Trip evaluation loop (Person 1).

For every ACTIVE trip in FogTrips: read the latest status event of train A from
FogStatusEvents, run ``assess_transfer``, write the RiskAssessment back to the trip, then
run the alert policy (``decide_alert``). When it says send:

    1 claim: write the new alert state with a conditional check on ``alert_version``;
      a second run holding the same version fails here and sends nothing;
    2 publish to SNS;
    3 on success append a FogAlerts row (delivery_status published);
      on failure put the previous alert state back (conditional on the claimed version),
      so the next tick retries, and append a FogAlerts row with delivery_status failed so
      the in-app feed still shows the alert.

Claiming before publishing is the only order that stops two concurrent runs (schedule and
DisruptionInjected) from both sending; the roll-back keeps "state unchanged after a failed
publish" from roadmap 2.4 rule 6.

Nothing is invented when inputs are missing: a trip with no status gets the library's
"silent" assessment, and a trip that cannot be assessed (bad itinerary, no risk
artifacts) gets ``evaluation_error`` instead of a risk value.
"""

from __future__ import annotations

import gzip
import json
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Callable, Iterable

from raahi.intelligence.alert_policy import AlertState, decide_alert, expected_arrival, plan_recovery
from raahi.intelligence.config import DEFAULT_ALERT_CONFIG, AlertConfig
from raahi.intelligence.distributions import DelayDistributions
from raahi.intelligence.risk import assess_transfer
from raahi.intelligence.trip_store import StoredTrip, TripStore, sort_key_time

# publish(subject, message, attributes) -> message id; raises on failure
# email_ok(trip) -> whether this trip's alerts may be emailed. None: every trip may. When it says no,
# the alert is still decided and kept in the alert history ("in_app"), but nothing is published.
# On a public site this stops strangers' trips from emailing the project owner's inbox.
Publisher = Callable[[str, str, dict], str]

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
    alerts: dict[str, int] = field(default_factory=dict)   # sent, failed, conflict, held, disabled

    def to_dict(self) -> dict:
        return {"evaluated_at": self.evaluated_at, "trips_seen": self.trips_seen, "assessed": self.assessed,
                "errors": self.errors, "labels": self.labels, "error_trips": self.error_trips,
                "alerts": self.alerts}


def load_distributions_from_s3(s3: Any, bucket: str, prefix: str = "") -> DelayDistributions:
    """Read the compiled artifacts uploaded as ``<prefix><name>.gz`` (gzip JSON)."""
    parts = []
    for name in ARTIFACT_FILES:
        body = s3.get_object(Bucket=bucket, Key=f"{prefix}{name}.gz")["Body"].read()
        parts.append(json.loads(gzip.decompress(body).decode("utf-8")))
    return DelayDistributions(*parts)


def evaluate_trip(store: TripStore, item: dict, distributions: DelayDistributions | None,
                  wall_now: datetime, publish: Publisher | None = None,
                  alert_cfg: AlertConfig = DEFAULT_ALERT_CONFIG,
                  email_ok: Callable[[StoredTrip], bool] | None = None) -> tuple[str | None, str | None, str | None]:
    """Assess one trip item, write the result and apply the alert policy.
    Returns (risk_label, error, alert_outcome)."""
    trip_id = item.get("trip_id", {}).get("S", "?")
    try:
        trip = StoredTrip.from_item(item)
        if distributions is None:
            raise RuntimeError("risk artifacts unavailable; no assessment written")
        now = trip.sim_clock or sort_key_time(wall_now)
        status = store.latest_status(trip.arriving_series_key(), now, source=trip.status_source)
        transfer = trip.transfer()
        assessment = assess_transfer(transfer, status, now, distributions)
        a = assessment.to_dict()
        store.write_assessment(trip.trip_id, a, now, wall_now)
    except Exception as exc:  # one bad trip (or one failed read/write for it) must not stop the loop
        msg = f"{type(exc).__name__}: {exc}"
        logger.warning(json.dumps({"event": "evaluate_trip_error", "trip_id": trip_id, "error": msg}))
        _record_error(store, trip_id, msg, wall_now)
        return None, msg, None
    outcome = None
    if store.alerts_table:
        try:
            outcome = apply_alert_policy(store, trip, a, now, wall_now, publish, alert_cfg, email_ok)
        except Exception as exc:  # the assessment is stored; the alert retries next tick
            outcome = "error"
            logger.exception(json.dumps({"event": "alert_error", "trip_id": trip.trip_id,
                                         "error": f"{type(exc).__name__}: {exc}"}))
    logger.info(json.dumps({"event": "trip_assessed", "trip_id": trip.trip_id, "label": assessment.risk_label,
                            "p_miss_typ": assessment.p_miss_typ, "p_miss_pess": assessment.p_miss_pess,
                            "data_age_min": assessment.data_age_min, "staleness": assessment.staleness_state,
                            "status_found": status is not None, "clock": "sim" if trip.sim_clock else "wall",
                            "alert": outcome}))
    return assessment.risk_label, None, outcome


def _record_error(store: TripStore, trip_id: str, msg: str, wall_now: datetime) -> None:
    """Best effort: if DynamoDB is failing, writing the error can fail too; the log still has it."""
    try:
        store.write_error(trip_id, msg, wall_now)
    except Exception as exc:
        logger.warning(json.dumps({"event": "write_error_failed", "trip_id": trip_id,
                                   "error": f"{type(exc).__name__}: {exc}"}))


def _is_conflict(exc: Exception) -> bool:
    return type(exc).__name__ == "ConditionalCheckFailedException" or "ConditionalCheckFailed" in str(exc)


def apply_alert_policy(store: TripStore, trip: StoredTrip, a: dict, now: str, wall_now: datetime,
                       publish: Publisher | None, cfg: AlertConfig = DEFAULT_ALERT_CONFIG,
                       email_ok: Callable[[StoredTrip], bool] | None = None) -> str:
    """Run decide_alert for one assessed trip and carry out its decision.
    Returns sent, failed, conflict, quiet, in_app or disabled."""
    transfer = trip.transfer()
    old = replace(AlertState.from_dict(trip.alert_state), version=trip.alert_version)
    recovery = plan_recovery(trip.recovery_candidates, expected_arrival(transfer, a),
                             transfer.buffer_profile.minimum)
    decision, new = decide_alert(trip.trip_id, a, old, now, transfer, recovery, cfg)
    d = decision.to_dict()
    log = {"event": "alert_decision", "trip_id": trip.trip_id, "level": decision.level, "send": decision.send,
           "kind": decision.kind, "reason": decision.reason, "dedupe_key": decision.dedupe_key}
    in_app = decision.send and email_ok is not None and not email_ok(trip)
    if decision.send and publish is None and not in_app:
        logger.info(json.dumps({**log, "result": "disabled"}))
        return "disabled"                      # no publisher: decide only, keep state so it sends later
    try:
        store.write_alert_state(trip.trip_id, new.to_dict(), d, old.version)
    except Exception as exc:
        if _is_conflict(exc):
            logger.info(json.dumps({**log, "result": "conflict"}))
            return "conflict"                  # another run wrote this version first
        raise
    if not decision.send:
        logger.info(json.dumps({**log, "result": "quiet"}))
        return "quiet"
    if in_app:                                 # shown in the app's alert history, not emailed
        _put_alert_logged(store, trip.trip_id, wall_now, d, a, "in_app", log)
        logger.info(json.dumps({**log, "result": "in_app"}))
        return "in_app"
    try:
        message_id = publish(decision.subject, decision.message,
                             {"trip_id": trip.trip_id, "level": decision.level, "kind": decision.kind,
                              "simulated": str(decision.is_simulated).lower()})
    except Exception as exc:
        err = f"{type(exc).__name__}: {exc}"
        back = replace(old, version=new.version + 1)
        try:
            store.write_alert_state(trip.trip_id, back.to_dict(), {**d, "send": False,
                                    "reason": f"publish failed, will retry: {err}"}, new.version)
        except Exception as exc2:   # the claim stays, so this alert will not be retried: say so loudly
            logger.error(json.dumps({**log, "result": "rollback_failed", "error": err,
                                     "rollback_error": f"{type(exc2).__name__}: {exc2}"}))
        _put_alert_logged(store, trip.trip_id, wall_now, d, a, "failed", log, error=err)
        logger.warning(json.dumps({**log, "result": "failed", "error": err}))
        return "failed"
    _put_alert_logged(store, trip.trip_id, wall_now, d, a, "published", log, message_id=message_id)
    logger.info(json.dumps({**log, "result": "sent", "message_id": message_id}))
    return "sent"


def _put_alert_logged(store: TripStore, trip_id: str, wall_now: datetime, d: dict, a: dict, status: str,
                      log: dict, **kw) -> None:
    """The history row is a record of what already happened (email sent or failed). If writing it
    fails, the outcome stays true and the gap is logged; it must not turn a sent email into a resend."""
    try:
        store.put_alert(trip_id, wall_now, d, a, status, **kw)
    except Exception as exc:
        logger.error(json.dumps({**log, "result": "history_write_failed", "delivery_status": status,
                                 "error": f"{type(exc).__name__}: {exc}"}))


def evaluate_trips(store: TripStore, distributions: DelayDistributions | None, wall_now: datetime,
                   items: Iterable[dict] | None = None, publish: Publisher | None = None,
                   alert_cfg: AlertConfig = DEFAULT_ALERT_CONFIG,
                   email_ok: Callable[[StoredTrip], bool] | None = None) -> EvaluationSummary:
    """Evaluate the given trip items, or every ACTIVE trip when ``items`` is None."""
    summary = EvaluationSummary(evaluated_at=sort_key_time(wall_now))
    for item in (store.active_trips() if items is None else items):
        summary.trips_seen += 1
        if items is None:   # the status index may not project every attribute; read the full item
            try:
                item = store.get_trip(item["trip_id"]["S"]) or item
            except Exception as exc:   # keep going; evaluate_trip reports what is missing
                logger.warning(json.dumps({"event": "get_trip_failed", "trip_id": item["trip_id"]["S"],
                                           "error": f"{type(exc).__name__}: {exc}"}))
        label, err, alert = evaluate_trip(store, item, distributions, wall_now, publish, alert_cfg, email_ok)
        if alert:
            summary.alerts[alert] = summary.alerts.get(alert, 0) + 1
        if err:
            summary.errors += 1
            summary.error_trips.append(item.get("trip_id", {}).get("S", "?"))
        else:
            summary.assessed += 1
            summary.labels[label] = summary.labels.get(label, 0) + 1
    return summary


def evaluate_one(store: TripStore, trip_id: str, distributions: DelayDistributions | None,
                 wall_now: datetime, publish: Publisher | None = None,
                 alert_cfg: AlertConfig = DEFAULT_ALERT_CONFIG,
                 email_ok: Callable[[StoredTrip], bool] | None = None) -> EvaluationSummary:
    """Evaluate a single trip now (used by the DisruptionInjected event)."""
    item = store.get_trip(trip_id)
    return evaluate_trips(store, distributions, wall_now, items=[item] if item else [], publish=publish,
                          alert_cfg=alert_cfg, email_ok=email_ok)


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
