"""POST /api/risk: stateless transfer risk for the what-if slider (roadmap v3 section 7).

Same library as the evaluator (``assess_transfer``); nothing is read from or written to DynamoDB.
Request and response: docs/API_CONTRACTS.md, "POST /api/risk".

Labelling rules:
- ``what_if_delay_min`` is added to train A's expected arrival as a scenario (``scenario_applied``
  true). Like the simulator's injected delay, it is not real data, so the result is marked
  ``is_simulated`` true whenever it is non-zero.
- Otherwise ``is_simulated`` follows the status source ("simulated" means true).
"""

from __future__ import annotations

from datetime import datetime

from raahi.intelligence.config import BUFFER_PROFILES, DEFAULT_TRANSFER_TYPE, BufferProfile
from raahi.intelligence.distributions import DelayDistributions
from raahi.intelligence.risk import StatusEvent, Transfer, assess_transfer, to_datetime

MAX_WHAT_IF_MIN = 720          # 12 hours: beyond this the slider is meaningless (product choice)
MAX_DELAY_MIN = 1440
SOURCES = ("live", "simulated", "static")


class RiskRequestError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _str(obj: dict, key: str, where: str) -> str:
    v = obj.get(key)
    if not isinstance(v, str) or not v.strip():
        raise RiskRequestError("MISSING_FIELD", f"{where}.{key} must be a non-empty string")
    return v.strip()


def _time(obj: dict, key: str, where: str) -> datetime:
    raw = _str(obj, key, where)
    try:
        return to_datetime(raw)
    except ValueError:
        raise RiskRequestError("INVALID_TIME", f"{where}.{key} must be ISO 8601 with a UTC offset, e.g. "
                                               f"2026-12-19T22:18:00+05:30") from None


def _int(obj: dict, key: str, where: str, lo: int, hi: int, default: int | None = None) -> int:
    v = obj.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != int(v) or not lo <= v <= hi:
        raise RiskRequestError("INVALID_NUMBER", f"{where}.{key} must be a whole number from {lo} to {hi}")
    return int(v)


def parse_request(body: dict) -> tuple[Transfer, StatusEvent | None, datetime | None, int]:
    if not isinstance(body, dict):
        raise RiskRequestError("INVALID_JSON", "body must be a JSON object")
    t = body.get("transfer")
    if not isinstance(t, dict):
        raise RiskRequestError("MISSING_FIELD", "transfer must be an object")
    bp = t.get("buffer_profile")
    if bp is not None:
        if not isinstance(bp, dict):
            raise RiskRequestError("INVALID_BUFFER", "transfer.buffer_profile must be {min, typical, max}")
        try:
            buf = BufferProfile(_int(bp, "min", "buffer_profile", 0, 180), _int(bp, "typical", "buffer_profile", 0, 180),
                                _int(bp, "max", "buffer_profile", 0, 180))
        except RiskRequestError:
            raise
        except ValueError as exc:
            raise RiskRequestError("INVALID_BUFFER", str(exc)) from None
    else:
        tt = t.get("transfer_type", DEFAULT_TRANSFER_TYPE)
        if tt not in BUFFER_PROFILES:
            raise RiskRequestError("INVALID_BUFFER", f"transfer.transfer_type must be one of {sorted(BUFFER_PROFILES)}")
        buf = BUFFER_PROFILES[tt]
    arr, dep = _time(t, "scheduled_arrival", "transfer"), _time(t, "scheduled_departure", "transfer")
    if dep <= arr:
        raise RiskRequestError("INVALID_TRANSFER", "transfer.scheduled_departure must be after scheduled_arrival")
    a, b = _str(t, "arriving_train", "transfer"), _str(t, "departing_train", "transfer")
    transfer = Transfer(transfer_id=str(t.get("transfer_id") or "what-if"), station_code=_str(t, "station_code", "transfer").upper(),
                        arriving_train=a, departing_train=b, scheduled_arrival=arr, scheduled_departure=dep,
                        buffer_profile=buf)

    status = None
    s = body.get("status")
    if s is not None:
        if not isinstance(s, dict):
            raise RiskRequestError("INVALID_STATUS", "status must be an object or null")
        source = s.get("source", "simulated")
        if source not in SOURCES:
            raise RiskRequestError("INVALID_STATUS", f"status.source must be one of {list(SOURCES)}")
        reported = _time(s, "reported_at", "status")
        status = StatusEvent(series_key=f"{a}#{s.get('travel_date') or reported.date().isoformat()}",
                             delay_min=_int(s, "delay_min", "status", 0, MAX_DELAY_MIN),
                             last_station=_str(s, "last_station", "status").upper(),
                             reported_at=reported, received_at=reported, source=source)
    now = _time(body, "now", "body") if body.get("now") is not None else None
    what_if = _int(body, "what_if_delay_min", "body", 0, MAX_WHAT_IF_MIN, default=0)
    return transfer, status, now, what_if


def risk_response(body: dict, distributions: DelayDistributions | None, server_now: datetime) -> tuple[int, dict]:
    """(HTTP status, JSON body). Errors are explicit; nothing is invented when history is missing."""
    try:
        transfer, status, now, what_if = parse_request(body)
    except RiskRequestError as exc:
        return 400, {"error": exc.code, "message": str(exc)}
    if distributions is None:
        return 503, {"error": "ARTIFACTS_UNAVAILABLE", "message": "Delay history is not loaded; try again shortly."}
    now = now or (to_datetime(status.reported_at) if status else server_now)
    simulated = True if what_if else (status is not None and status.source == "simulated")
    a = assess_transfer(transfer, status, now, distributions, is_simulated=simulated,
                        scenario_extra_delay_min=what_if)
    return 200, {"risk": a.to_dict(),
                 "inputs": {"what_if_delay_min": what_if, "now": now.isoformat(),
                            "status_source": status.source if status else "none",
                            "buffer_profile": transfer.buffer_profile.as_dict()}}
