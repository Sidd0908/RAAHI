"""evaluate_trips Lambda (Person 1).

Phase 2 and 3: the evaluation and alert loop. Every 15 minutes (EventBridge schedule) it
reads each ACTIVE trip from FogTrips, the latest status of train A from FogStatusEvents,
runs ``assess_transfer`` and writes the RiskAssessment back to the trip, then applies the
alert policy and publishes to SNS when it says send (``raahi.intelligence.evaluator``,
``raahi.intelligence.alert_policy``, docs/ALERT_POLICY.md).

Events handled:
    * EventBridge schedule (source ``aws.events``): evaluate all ACTIVE trips.
    * EventBridge ``DisruptionInjected`` (source ``raahi.simulator``, ``detail.trip_id``):
      evaluate that trip right away.
    * Manual invoke ``{"action": "evaluate"}`` or ``{"action": "evaluate", "trip_id": ...}``.
    * Manual invoke ``{"action": "hello_world"}``: the Phase 1 test email, at most once per
      IST day (conditional write in FogAlerts). The schedule no longer sends it.
    * Before each schedule or manual evaluation the live feed runs when ``RAILRADAR_KEY_PARAM``
      names an SSM SecureString holding a RailRadar key (``raahi.intelligence.live_feed``).
    * API Gateway GET /api/trips/{trip_id}/alerts: alert history, newest first.
    * API Gateway POST /api/risk: stateless what-if risk (``raahi.intelligence.risk_api``); reads and
      writes no table.
    * API Gateway GET /health: names of tables and topic and whether risk artifacts are
      loaded in this container; sends nothing and loads nothing.

Environment (set by infra/template.yaml):
    TRIPS_TABLE, STATUS_TABLE, ALERTS_TABLE, ALERT_TOPIC_ARN,
    ARTIFACTS_BUCKET, ARTIFACTS_PREFIX (compiled delay distributions, gzip JSON),
    RAILRADAR_KEY_PARAM (optional, SSM parameter name(s) of the live-feed API key)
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
    return TripStore(_client("dynamodb"), os.environ["TRIPS_TABLE"], os.environ["STATUS_TABLE"],
                     os.environ.get("ALERTS_TABLE"))


def _publisher():
    """SNS publisher for alerts, or None when no topic is configured (decide only)."""
    topic_arn = os.environ.get("ALERT_TOPIC_ARN")
    if not topic_arn:
        return None

    def publish(subject: str, message: str, attributes: dict) -> str:
        resp = _client("sns").publish(
            TopicArn=topic_arn, Subject=subject[:100], Message=message,
            MessageAttributes={k: {"DataType": "String", "StringValue": str(v)} for k, v in attributes.items()})
        return resp.get("MessageId", "")
    return publish


def _email_ok():
    """ALERT_EMAIL_ALLOWLIST (comma separated, normally the stack's AlertEmail): only trips whose
    email is on it are emailed; other trips' alerts stay in the app's alert history. Unset: no limit."""
    raw = os.environ.get("ALERT_EMAIL_ALLOWLIST", "")
    allowed = {e.strip().lower() for e in raw.split(",") if e.strip()}
    if not allowed:
        return None
    return lambda trip: bool(trip.email) and trip.email.strip().lower() in allowed


_live_fetcher_cache: dict = {}


def _live_fetcher():
    """RailRadar fetcher using the key stored in SSM Parameter Store (SecureString). The
    ``RAILRADAR_KEY_PARAM`` setting lists parameter names to try in order (comma separated); the
    first that exists is used. Returns None when none exists (live feed off, simulator only).
    The key is read once per container and never logged."""
    names = [n.strip() for n in os.environ.get("RAILRADAR_KEY_PARAM", "").split(",") if n.strip()]
    if not names:
        return None
    if "fetch" not in _live_fetcher_cache:
        for name in names:
            try:
                key = _client("ssm").get_parameter(Name=name, WithDecryption=True)["Parameter"]["Value"]
            except Exception as exc:
                logger.info(json.dumps({"event": "live_key_not_found", "name": name, "reason": type(exc).__name__}))
                continue
            from raahi.intelligence.live_feed import make_railradar_fetcher
            _live_fetcher_cache["fetch"] = make_railradar_fetcher(key)
            break
        else:
            logger.warning(json.dumps({"event": "live_feed_disabled", "reason": "no key parameter found"}))
            return None
    return _live_fetcher_cache["fetch"]


def run_live_feed(now: datetime, store) -> dict:
    """Never stops the evaluation: if the feed fails as a whole, trips are assessed on the last
    report they have, and the data age (staleness) tells the passenger how old it is."""
    try:
        fetch = _live_fetcher()
        if fetch is None:
            return {"enabled": False}
        from raahi.intelligence.live_feed import poll_live
        out = poll_live(store, fetch, now).to_dict()
    except Exception as exc:
        out = {"enabled": True, "failed": f"{type(exc).__name__}: {exc}"}
        logger.error(json.dumps({"event": "live_feed_failed", "error": out["failed"]}))
        return out
    out["enabled"] = True
    logger.info(json.dumps({"event": "live_feed_run", **out}))
    return out


def alert_history_response(trip_id: str) -> dict:
    """GET /api/trips/{trip_id}/alerts: rows from FogAlerts, newest first (docs/API_CONTRACTS.md)."""
    from raahi.intelligence.config import DEFAULT_ALERT_CONFIG
    rows = _store().alert_history(trip_id, DEFAULT_ALERT_CONFIG.history_limit)
    body = {"trip_id": trip_id, "count": len(rows), "alerts": rows}
    return {"statusCode": 200, "headers": {"content-type": "application/json",
                                           "access-control-allow-origin": "*"}, "body": json.dumps(body)}


_JSON_HEADERS = {"content-type": "application/json", "access-control-allow-origin": "*"}


def risk_api_response(event: dict, now: datetime) -> dict:
    """POST /api/risk: same risk library as the evaluator, nothing stored (docs/API_CONTRACTS.md)."""
    import base64
    from raahi.intelligence.risk_api import risk_response
    raw = event.get("body") or ""
    try:
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw).decode("utf-8")
        body = json.loads(raw) if raw else None
    except (ValueError, UnicodeDecodeError):
        return {"statusCode": 400, "headers": _JSON_HEADERS,
                "body": json.dumps({"error": "INVALID_JSON", "message": "body must be JSON"})}
    status, payload = risk_response(body, _distributions(), now)
    logger.info(json.dumps({"event": "risk_api", "status": status, "error": payload.get("error"),
                            "label": (payload.get("risk") or {}).get("risk_label")}))
    return {"statusCode": status, "headers": _JSON_HEADERS, "body": json.dumps(payload, default=str)}


def assistant_api_response(event: dict, now: datetime) -> dict:
    """POST /api/assistant: Ask RAAHI, answers only from the trip's stored data (docs/ASSISTANT.md)."""
    import base64
    from raahi.intelligence.assistant import assistant_response
    raw = event.get("body") or ""
    try:
        if event.get("isBase64Encoded"):
            raw = base64.b64decode(raw).decode("utf-8")
        body = json.loads(raw) if raw else None
    except (ValueError, UnicodeDecodeError):
        return {"statusCode": 400, "headers": _JSON_HEADERS,
                "body": json.dumps({"error": "INVALID_JSON", "message": "body must be JSON"})}
    status, payload = assistant_response(body, _store(), _distributions(), now)
    # The question itself is not logged (it may contain personal details); only what was answered.
    logger.info(json.dumps({"event": "assistant_api", "status": status, "error": payload.get("error"),
                            "intent": payload.get("intent"), "trip": bool(payload.get("trip_id"))}))
    return {"statusCode": status, "headers": _JSON_HEADERS, "body": json.dumps(payload, default=str, ensure_ascii=False)}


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
    live = run_live_feed(now, store) if trigger != "disruption_injected" else None
    publish = _publisher()
    email_ok = _email_ok()
    summary = (evaluate_one(store, trip_id, dist, now, publish, email_ok=email_ok) if trip_id
               else evaluate_trips(store, dist, now, publish=publish, email_ok=email_ok))
    out = summary.to_dict()
    out.update({"trigger": trigger, "artifacts_loaded": dist is not None})
    if live is not None:
        out["live_feed"] = live
    if dist is None:
        out["artifacts_error"] = _artifacts.error if _artifacts else None
    logger.info(json.dumps({"event": "evaluation_run", **out}))
    return out


def handler(event, context=None):
    now = datetime.now(timezone.utc)
    event = event or {}
    http = event.get("requestContext", {}).get("http")
    if http and http.get("method") == "POST" and http.get("path", "").rstrip("/").endswith("/api/risk"):
        return risk_api_response(event, now)
    if http and http.get("method") == "POST" and http.get("path", "").rstrip("/").endswith("/api/assistant"):
        return assistant_api_response(event, now)
    if http and (event.get("pathParameters") or {}).get("trip_id"):   # GET /api/trips/{trip_id}/alerts
        return alert_history_response(event["pathParameters"]["trip_id"])
    if http:                                                  # API Gateway HTTP API (payload v2)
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
