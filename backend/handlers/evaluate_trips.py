"""evaluate_trips Lambda (Person 1).

Phase 1 scope: AWS hello-world only. It proves the path EventBridge / API Gateway ->
Lambda -> DynamoDB -> SNS email works end to end. The real evaluation loop
(assess_transfer + decide_alert per trip) replaces `run_hello_world` in Phase 2-3.

Behaviour:
    * Scheduled (EventBridge) or manual invoke: writes one heartbeat row to FogAlerts and
      publishes one test email to the SNS topic, at most once per IST day. The once-per-day
      guard is a DynamoDB conditional write, so repeated or simultaneous invocations
      cannot send duplicates (the same idempotency pattern the alert policy will use).
    * API Gateway GET /health: returns table and topic names; sends nothing.

Environment (set by infra/template.yaml):
    TRIPS_TABLE, STATUS_TABLE, ALERTS_TABLE, ALERT_TOPIC_ARN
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


def handler(event, context=None):
    now = datetime.now(timezone.utc)
    event = event or {}
    if event.get("requestContext", {}).get("http"):           # API Gateway HTTP API (payload v2)
        body = {"status": "ok", "service": "raahi-evaluate-trips", "time": now.astimezone(IST).isoformat(),
                "tables": [os.environ.get(k) for k in ("TRIPS_TABLE", "STATUS_TABLE", "ALERTS_TABLE")],
                "topic": os.environ.get("ALERT_TOPIC_ARN")}
        return {"statusCode": 200, "headers": {"content-type": "application/json"}, "body": json.dumps(body)}
    source = "eventbridge" if event.get("source") == "aws.events" else "manual"
    return run_hello_world(now, source)
