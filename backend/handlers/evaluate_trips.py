"""evaluate_trips Lambda (Person 1).

Phase 2: the evaluation loop. Every 15 minutes (EventBridge schedule) it reads each ACTIVE
trip from FogTrips, the latest status of train A from FogStatusEvents, runs
``assess_transfer`` and writes the RiskAssessment back to the trip
(``raahi.intelligence.evaluator``). Alert decisions and SNS sending come in Phase 3.

Events handled:
    * EventBridge schedule (source ``aws.events``): evaluate all ACTIVE trips.
    * EventBridge ``DisruptionInjected`` (source ``raahi.simulator``, ``detail.trip_id``):
      evaluate that trip right away.
    * Manual invoke ``{"action": "evaluate"}`` or ``{"action": "evaluate", "trip_id": ...}``.
    * Manual invoke ``{"action": "hello_world"}``: the Phase 1 test email, at most once per
      IST day (conditional write in FogAlerts). The schedule no longer sends it.
    * API Gateway GET /health: names of tables and topic and whether risk artifacts are
      loaded in this container; sends nothing and loads nothing.

Environment (set by infra/template.yaml):
    TRIPS_TABLE, STATUS_TABLE, ALERTS_TABLE, ALERT_TOPIC_ARN,
    ARTIFACTS_BUCKET, ARTIFACTS_PREFIX (compiled delay distributions, gzip JSON)
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta, timezone

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

IST = timezone(timedelta(hours=5, minutes=30))
HELLO_TRIP_ID = "hello-world"

_clients: dict = {}


def _client(name: str):
    """boto3 clients, created lazily so unit tests can inject fakes without boto3 installed."""
    if name not in _clients:
        import boto3  # provided by the Lambda Python runtime
        _clients[name] = boto3.client(name)
    return _clients[name]


def run_hello_world(now: datetime, source: str) -> dict:
    alerts_table = os.environ["ALERTS_TABLE"]
    topic_arn = os.environ["ALERT_TOPIC_ARN"]
    day = now.astimezone(IST).date().isoformat()
    dedupe_key = f"{HELLO_TRIP_ID}#{day}"
    sent_at = now.astimezone(IST).isoformat()

    dynamodb = _client("dynamodb")
    try:
        # Claim today's slot first; only the invocation that wins the conditional write publishes.
        dynamodb.put_item(
            TableName=alerts_table,
            Item={"trip_id": {"S": HELLO_TRIP_ID}, "sent_at": {"S": day},
                  "dedupe_key": {"S": dedupe_key}, "level": {"S": "TEST"},
                  "delivery_status": {"S": "pending"}, "source": {"S": source}},
            ConditionExpression="attribute_not_exists(trip_id) AND attribute_not_exists(sent_at)",
        )
    except Exception as exc:  # boto3 raises ConditionalCheckFailedException via the client
        if type(exc).__name__ == "ConditionalCheckFailedException" or "ConditionalCheckFailed" in str(exc):
            logger.info(json.dumps({"event": "hello_world", "result": "already_sent_today", "day": day}))
            return {"sent": False, "reason": "already_sent_today", "day": day}
        raise

    message = (f"RAAHI hello-world test alert.\n\nIf you can read this, EventBridge/Lambda -> DynamoDB -> SNS "
               f"email works.\nSent at {sent_at} (trigger: {source}).\n\nThis is a test message, not a train alert.")
    try:
        resp = _client("sns").publish(TopicArn=topic_arn, Subject="RAAHI test alert", Message=message)
    except Exception:
        # Release the slot so the next tick retries (state only stays written after a successful publish).
        dynamodb.delete_item(TableName=alerts_table,
                             Key={"trip_id": {"S": HELLO_TRIP_ID}, "sent_at": {"S": day}})
        logger.exception(json.dumps({"event": "hello_world", "result": "publish_failed", "day": day}))
        raise

    dynamodb.update_item(
        TableName=alerts_table,
        Key={"trip_id": {"S": HELLO_TRIP_ID}, "sent_at": {"S": day}},
        UpdateExpression="SET delivery_status = :s, message_id = :m, published_at = :t",
        ExpressionAttributeValues={":s": {"S": "published"}, ":m": {"S": resp.get("MessageId", "")},
                                   ":t": {"S": sent_at}},
    )
    logger.info(json.dumps({"event": "hello_world", "result": "sent", "day": day,
                            "message_id": resp.get("MessageId")}))
    return {"sent": True, "day": day, "message_id": resp.get("MessageId")}


def _store():
    from raahi.intelligence.trip_store import TripStore
    return TripStore(_client("dynamodb"), os.environ["TRIPS_TABLE"], os.environ["STATUS_TABLE"])


def _load_artifacts():
    from raahi.intelligence.evaluator import load_distributions_from_s3
    bucket = os.environ.get("ARTIFACTS_BUCKET")
    if not bucket:
        raise RuntimeError("ARTIFACTS_BUCKET is not set")
    return load_distributions_from_s3(_client("s3"), bucket, os.environ.get("ARTIFACTS_PREFIX", ""))


_artifacts = None


def _distributions():
    global _artifacts
    if _artifacts is None:
        from raahi.intelligence.evaluator import CachedDistributions
        _artifacts = CachedDistributions(_load_artifacts)
    return _artifacts.get()


def run_evaluation(now: datetime, trip_id: str | None, trigger: str) -> dict:
    from raahi.intelligence.evaluator import evaluate_one, evaluate_trips
    dist = _distributions()
    store = _store()
    summary = evaluate_one(store, trip_id, dist, now) if trip_id else evaluate_trips(store, dist, now)
    out = summary.to_dict()
    out.update({"trigger": trigger, "artifacts_loaded": dist is not None})
    if dist is None:
        out["artifacts_error"] = _artifacts.error if _artifacts else None
    logger.info(json.dumps({"event": "evaluation_run", **out}))
    return out


def handler(event, context=None):
    now = datetime.now(timezone.utc)
    event = event or {}
    if event.get("requestContext", {}).get("http"):           # API Gateway HTTP API (payload v2)
        body = {"status": "ok", "service": "raahi-evaluate-trips", "time": now.astimezone(IST).isoformat(),
                "tables": [os.environ.get(k) for k in ("TRIPS_TABLE", "STATUS_TABLE", "ALERTS_TABLE")],
                "topic": os.environ.get("ALERT_TOPIC_ARN"),
                "artifacts_loaded_in_container": bool(_artifacts and _artifacts._value is not None)}
        return {"statusCode": 200, "headers": {"content-type": "application/json"}, "body": json.dumps(body)}
    if event.get("source") == "aws.events":                   # EventBridge schedule
        return run_evaluation(now, None, "schedule")
    if event.get("detail-type") == "DisruptionInjected":       # EventBridge event from the simulator
        return run_evaluation(now, (event.get("detail") or {}).get("trip_id"), "disruption_injected")
    action = event.get("action", "evaluate")
    if action == "hello_world":
        return run_hello_world(now, "manual")
    if action == "evaluate":
        return run_evaluation(now, event.get("trip_id"), "manual")
    raise ValueError(f"unknown action {action!r}")
