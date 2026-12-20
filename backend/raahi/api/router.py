"""Framework-free HTTP router for Person 2 API endpoints."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from raahi.api.service import RaahiApiService, get_default_service

_TRIP_RE = re.compile(r"^/api/trips/([^/]+)$")
_TRIP_SIMULATE_RE = re.compile(r"^/api/trips/([^/]+)/simulate$")
_TRIP_EVENTS_RE = re.compile(r"^/api/trips/([^/]+)/events$")
_TRIP_ALERTS_RE = re.compile(r"^/api/trips/([^/]+)/alerts$")

CORS_HEADERS = {
    "Content-Type": "application/json",
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization",
}


@dataclass(frozen=True)
class ApiResponse:
    """Normalized HTTP response usable by both stdlib HTTP server and Lambda."""

    status_code: int
    body: dict[str, Any]
    headers: dict[str, str]

    def to_json(self) -> str:
        return json.dumps(self.body)


def _json_response(status_code: int, payload: dict[str, Any]) -> ApiResponse:
    return ApiResponse(
        status_code=status_code,
        body=payload,
        headers=dict(CORS_HEADERS),
    )


def _parse_json_body(body_bytes: bytes | str | None) -> tuple[dict[str, Any] | None, str | None]:
    if not body_bytes:
        return {}, None
    raw = body_bytes.decode("utf-8") if isinstance(body_bytes, bytes) else body_bytes
    if not raw.strip():
        return {}, None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON request body: {exc}"
    if not isinstance(parsed, dict):
        return None, "Request body must be a JSON object"
    return parsed, None


def dispatch_request(
    method: str,
    path: str,
    *,
    query_params: dict[str, str] | None = None,
    body: bytes | str | None = None,
    service: RaahiApiService | None = None,
) -> ApiResponse:
    """Route an HTTP request to ``RaahiApiService``."""
    svc = service or get_default_service()
    norm_method = method.strip().upper()
    norm_path = path.rstrip("/") or "/"
    params = query_params or {}

    if norm_method == "OPTIONS":
        return _json_response(204, {})

    if norm_method == "GET" and norm_path == "/api/health":
        return _json_response(200, svc.health())

    if norm_method == "GET" and norm_path == "/api/stations":
        q = params.get("q", "")
        limit = _safe_int(params.get("limit"), 20)
        status, payload = svc.search_stations(q, limit=limit)
        return _json_response(status, payload)

    if norm_method == "GET" and norm_path == "/api/trains":
        q = params.get("q", "")
        limit = _safe_int(params.get("limit"), 20)
        status, payload = svc.search_trains(q, limit=limit)
        return _json_response(status, payload)

    if norm_method == "POST" and norm_path == "/api/journeys/plan":
        parsed, err = _parse_json_body(body)
        if err is not None or parsed is None:
            return _json_response(400, {"error": "INVALID_JSON", "message": err})
        status, payload = svc.plan_journeys(parsed)
        return _json_response(status, payload)

    if norm_method == "POST" and norm_path == "/api/assistant":
        parsed, err = _parse_json_body(body)
        if err is not None or parsed is None:
            return _json_response(400, {"error": "INVALID_JSON", "message": err})
        from raahi.api.assistant_local import handle_assistant

        status, payload = handle_assistant(parsed, svc)
        return _json_response(status, payload)

    if norm_method == "GET" and norm_path == "/api/trips":
        status, payload = svc.list_trips()
        return _json_response(status, payload)

    if norm_method == "POST" and norm_path == "/api/trips":
        parsed, err = _parse_json_body(body)
        if err is not None or parsed is None:
            return _json_response(400, {"error": "INVALID_JSON", "message": err})
        status, payload = svc.create_trip(parsed)
        return _json_response(status, payload)

    match_trip = _TRIP_RE.match(norm_path)
    if norm_method == "GET" and match_trip:
        trip_id = match_trip.group(1)
        status, payload = svc.get_trip(trip_id, now=params.get("now"))
        return _json_response(status, payload)

    match_events = _TRIP_EVENTS_RE.match(norm_path)
    if norm_method == "GET" and match_events:
        trip_id = match_events.group(1)
        status, payload = svc.get_trip_events(trip_id)
        return _json_response(status, payload)

    match_alerts = _TRIP_ALERTS_RE.match(norm_path)
    if norm_method == "GET" and match_alerts:
        trip_id = match_alerts.group(1)
        status, payload = svc.get_trip_alerts(trip_id)
        return _json_response(status, payload)

    match_sim = _TRIP_SIMULATE_RE.match(norm_path)
    if norm_method == "POST" and match_sim:
        trip_id = match_sim.group(1)
        parsed, err = _parse_json_body(body)
        if err is not None or parsed is None:
            return _json_response(400, {"error": "INVALID_JSON", "message": err})
        status, payload = svc.simulate_trip(trip_id, parsed)
        return _json_response(status, payload)

    return _json_response(
        404,
        {"error": "NOT_FOUND", "message": f"No route for {norm_method} {norm_path}"},
    )


def _safe_int(value: str | None, default: int) -> int:
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default
