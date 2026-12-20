"""AWS Lambda entry point for the web app's API (Person 2's ``raahi.api``) on the public site.

Person 2's code is used unchanged; this file only wires it up for Lambda:
- the timetable and station files are read from S3 once per container (``TIMETABLE_PREFIX`` in the
  artifacts bucket) into /tmp, and the delay history from the same artifacts as the evaluator;
- trips are stored in the stack's DynamoDB tables (``RAAHI_STORAGE=dynamodb``), so the alert
  checker and Ask RAAHI see them;
- public safety: at most ``MAX_ACTIVE_TRIPS`` active trips at once (429 after that), and every new
  trip gets a DynamoDB ``ttl`` so it is deleted ``TRIP_TTL_HOURS`` after creation;
- cold start: loading the timetable and delay history takes several seconds, longer than the web
  app waits, so a 5-minute EventBridge warm-up does that loading off the visitor's path.
  Trips made in the web app always run on the simulator clock, so they never poll the live feed.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger()
logger.setLevel(logging.INFO)

TMP = Path("/tmp/raahi")
TIMETABLE_FILES = ("train_routes_Sep2024.csv", "stations_zones_mapping.json")
_service = None
_clients: dict[str, Any] = {}

JSON_HEADERS = {"content-type": "application/json", "access-control-allow-origin": "*"}


def _client(name: str):
    if name not in _clients:
        import boto3
        _clients[name] = boto3.client(name)
    return _clients[name]


def _download_timetable(tmp: Path = TMP) -> tuple[Path, Path]:
    bucket = os.environ["ARTIFACTS_BUCKET"]
    prefix = os.environ.get("TIMETABLE_PREFIX", "timetable/")
    tmp.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in TIMETABLE_FILES:
        dest = tmp / name
        if not dest.exists():
            _client("s3").download_file(bucket, f"{prefix}{name}", str(dest))
        paths.append(dest)
    return paths[0], paths[1]


def _get_service():
    global _service
    if _service is None:
        from raahi.api.service import RaahiApiService
        from raahi.intelligence.evaluator import load_distributions_from_s3
        csv_path, zones_path = _download_timetable()
        dist = load_distributions_from_s3(_client("s3"), os.environ["ARTIFACTS_BUCKET"],
                                          os.environ.get("ARTIFACTS_PREFIX", ""))
        _service = RaahiApiService(csv_path=csv_path, zones_path=zones_path, compiled_dir=None,
                                   distributions=dist, alerts_api_base_url="")
    return _service


def _active_trip_count() -> int:
    from raahi.intelligence.trip_store import TripStore
    store = TripStore(_client("dynamodb"), os.environ["TRIPS_TABLE"], os.environ.get("STATUS_TABLE", ""))
    return sum(1 for _ in store.active_trips())


def _set_ttl(trip_id: str, hours: float) -> None:
    _client("dynamodb").update_item(
        TableName=os.environ["TRIPS_TABLE"], Key={"trip_id": {"S": trip_id}},
        UpdateExpression="SET #t = :t", ConditionExpression="attribute_exists(trip_id)",
        ExpressionAttributeNames={"#t": "ttl"},
        ExpressionAttributeValues={":t": {"N": str(int(time.time() + hours * 3600))}})


def _is_create_trip(event: dict) -> bool:
    http = (event.get("requestContext") or {}).get("http") or {}
    path = (event.get("rawPath") or http.get("path") or "").rstrip("/")
    return http.get("method") == "POST" and path == "/api/trips"


def _warm_up() -> dict:
    t = time.time()
    svc = _get_service()
    svc.get_timetable()
    svc.get_stations()
    svc.get_distributions()
    out = {"warm": True, "seconds": round(time.time() - t, 2)}
    logger.info(json.dumps({"event": "warm_up", **out}))
    return out


def handler(event, context=None, *, service=None):
    from raahi.api.lambda_handler import handler as api_handler
    event = event or {}
    if event.get("source") == "aws.events" or event.get("action") == "warm_up":   # scheduled warm-up
        return _warm_up()
    creating = _is_create_trip(event)
    if creating:
        limit = int(os.environ.get("MAX_ACTIVE_TRIPS", "30"))
        try:
            active = _active_trip_count()
        except Exception as exc:   # fail closed: never let an unknown count open the gate
            logger.warning(json.dumps({"event": "active_count_failed", "error": f"{type(exc).__name__}: {exc}"}))
            active = limit
        if active >= limit:
            logger.info(json.dumps({"event": "trip_limit", "active": active, "limit": limit}))
            return {"statusCode": 429, "headers": JSON_HEADERS, "body": json.dumps(
                {"error": "TOO_MANY_TRIPS", "message": "The demo is busy right now. Please try again later."})}
    resp = api_handler(event, context, service=service or _get_service())
    if creating and resp.get("statusCode") == 201:
        try:
            trip_id = json.loads(resp.get("body") or "{}").get("trip_id")
            if trip_id:
                _set_ttl(trip_id, float(os.environ.get("TRIP_TTL_HOURS", "24")))
        except Exception as exc:   # the trip exists; it just won't expire on its own
            logger.warning(json.dumps({"event": "ttl_failed", "error": f"{type(exc).__name__}: {exc}"}))
    return resp
