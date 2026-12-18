"""DynamoDB item formats and access for the trip evaluator (Person 1).

Three tables come from ``infra/template.yaml``. The item formats below are the shared
contract between Person 2's API and simulator, which write trips and status events, and
Person 1's evaluator, which reads them and writes risk back. The same formats are
documented in ``docs/API_CONTRACTS.md`` under "DynamoDB items".

FogTrips (PK ``trip_id``; GSI ``status-index`` on ``status`` + ``trip_id``)
    trip_id            S  written by API
    status             S  ACTIVE while the evaluator should watch it, else DONE
    created_at         S  ISO 8601, +05:30
    email              S  optional alert address
    itinerary          S  JSON of ``ValidatedItinerary.to_dict()`` (leg_a, leg_b, transfer)
    sim_clock          S  optional ISO time; when present the evaluator uses it as "now"
    recovery_candidates S optional JSON list of onward services from the transfer station
                          [{train_number, train_name, departure, arrival}], from the timetable
                          at creation; without it alerts say next services are unavailable
    ttl                N  optional epoch seconds
    -- written only by the evaluator --
    latest_assessment  S  JSON of ``RiskAssessment.to_dict()``
    assessed_at        S  ISO time the assessment refers to ("now" used)
    evaluated_at       S  wall-clock time of the evaluation run
    evaluation_count   N  incremented each run
    evaluation_error   S  set when the trip could not be assessed, removed on success
    alert_state        S  JSON of ``AlertState`` (last_level, last_alert_at, consecutive_green, ...)
    alert_version      N  version of alert_state; every write is conditional on it
    latest_decision    S  JSON of the last ``AlertDecision`` (sent or not)

FogAlerts (PK ``trip_id``, SK ``sent_at``), one row per alert, written by the evaluator
    sent_at          S  wall-clock time of the attempt
    level, kind      S  risk level and alert kind (escalation, deadline, silent_feed, all_clear)
    subject, message S  text that was sent
    p_miss_typ, p_miss_pess N  (absent when unavailable)
    data_age_min     N  (absent when no status)
    next_services    S  JSON list; decision_deadline S (optional)
    delivery_status  S  published or failed; message_id / error S
    dedupe_key       S  "<trip>#<kind>#<level>#v<version>"
    is_simulated     BOOL

FogStatusEvents (PK ``series_key``, SK ``reported_at``)
    series_key   S  "<train_no>#<origin travel date YYYY-MM-DD>"
    reported_at  S  ISO 8601 in +05:30 at whole seconds, see ``sort_key_time``
    delay_min    N
    last_station S
    received_at  S  optional
    source       S  live, simulated or static
    ttl          N  optional epoch seconds

All times are compared as strings in DynamoDB, so every writer must store them with
``sort_key_time`` (same offset, no fractional seconds).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from raahi.intelligence.config import BufferProfile
from raahi.intelligence.risk import StatusEvent, Transfer

IST = timezone(timedelta(hours=5, minutes=30))
ACTIVE = "ACTIVE"
STATUS_INDEX = "status-index"


def sort_key_time(value: datetime | str) -> str:
    """Canonical stored time: ISO 8601 in +05:30, whole seconds."""
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    if dt.tzinfo is None:
        raise ValueError(f"time must carry a UTC offset: {value!r}")
    return dt.astimezone(IST).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------------------
# Item codecs
# ---------------------------------------------------------------------------

def status_event_to_item(ev: StatusEvent, ttl: int | None = None) -> dict:
    item = {"series_key": {"S": ev.series_key}, "reported_at": {"S": sort_key_time(ev.reported_at)},
            "delay_min": {"N": str(int(ev.delay_min))}, "last_station": {"S": ev.last_station},
            "source": {"S": ev.source}}
    if ev.received_at is not None:
        item["received_at"] = {"S": sort_key_time(ev.received_at)}
    if ttl is not None:
        item["ttl"] = {"N": str(int(ttl))}
    return item


def item_to_status_event(item: dict) -> StatusEvent:
    return StatusEvent(series_key=item["series_key"]["S"], delay_min=int(item["delay_min"]["N"]),
                       last_station=item["last_station"]["S"], reported_at=item["reported_at"]["S"],
                       received_at=item.get("received_at", {}).get("S"),
                       source=item.get("source", {}).get("S", "live"))


def trip_to_item(trip_id: str, itinerary: dict, created_at: datetime | str, *, email: str | None = None,
                 status: str = ACTIVE, sim_clock: datetime | str | None = None,
                 ttl: int | None = None, recovery_candidates: list[dict] | None = None) -> dict:
    item = {"trip_id": {"S": trip_id}, "status": {"S": status},
            "created_at": {"S": sort_key_time(created_at)},
            "itinerary": {"S": json.dumps(itinerary, separators=(",", ":"), ensure_ascii=False)}}
    if email:
        item["email"] = {"S": email}
    if sim_clock is not None:
        item["sim_clock"] = {"S": sort_key_time(sim_clock)}
    if ttl is not None:
        item["ttl"] = {"N": str(int(ttl))}
    if recovery_candidates is not None:
        item["recovery_candidates"] = {"S": _dumps(recovery_candidates)}
    return item


def _dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, default=str)


@dataclass(frozen=True)
class StoredTrip:
    trip_id: str
    status: str
    itinerary: dict
    email: str | None
    sim_clock: str | None
    evaluation_count: int
    alert_state: dict | None = None
    alert_version: int = 0
    recovery_candidates: list[dict] | None = None

    @classmethod
    def from_item(cls, item: dict) -> "StoredTrip":
        rc = item.get("recovery_candidates", {}).get("S")
        st = item.get("alert_state", {}).get("S")
        return cls(trip_id=item["trip_id"]["S"], status=item.get("status", {}).get("S", ""),
                   itinerary=json.loads(item["itinerary"]["S"]), email=item.get("email", {}).get("S"),
                   sim_clock=item.get("sim_clock", {}).get("S"),
                   evaluation_count=int(item.get("evaluation_count", {}).get("N", "0")),
                   alert_state=json.loads(st) if st else None,
                   alert_version=int(item.get("alert_version", {}).get("N", "0")),
                   recovery_candidates=json.loads(rc) if rc else None)

    @property
    def status_source(self) -> str:
        """Which status reports this trip reads: "simulated" for a trip with a sim clock, else "live"."""
        return "simulated" if self.sim_clock else "live"

    def transfer(self) -> Transfer:
        """The itinerary's transfer as the risk library's ``Transfer``."""
        t = self.itinerary["transfer"]
        bp = t["buffer_profile"]
        return Transfer(transfer_id=t["transfer_id"], station_code=t["station_code"],
                        arriving_train=t["arriving_train"], departing_train=t["departing_train"],
                        scheduled_arrival=t["scheduled_arrival"], scheduled_departure=t["scheduled_departure"],
                        buffer_profile=BufferProfile(int(bp["min"]), int(bp["typical"]), int(bp["max"])))

    def arriving_series_key(self) -> str:
        """Status series of train A, the train whose delay decides the connection."""
        return self.itinerary["leg_a"]["series_key"]


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------

class TripStore:
    """Thin wrapper over a boto3 DynamoDB *client* (low-level API, typed attribute values)."""

    def __init__(self, client: Any, trips_table: str, status_table: str, alerts_table: str | None = None):
        self.db = client
        self.trips_table = trips_table
        self.status_table = status_table
        self.alerts_table = alerts_table

    def active_trips(self) -> Iterator[dict]:
        """Raw items of every ACTIVE trip, following pagination."""
        kwargs = {"TableName": self.trips_table, "IndexName": STATUS_INDEX,
                  "KeyConditionExpression": "#s = :s", "ExpressionAttributeNames": {"#s": "status"},
                  "ExpressionAttributeValues": {":s": {"S": ACTIVE}}}
        while True:
            resp = self.db.query(**kwargs)
            yield from resp.get("Items", [])
            if "LastEvaluatedKey" not in resp:
                return
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    def get_trip(self, trip_id: str) -> dict | None:
        """Full item; the GSI may not project every attribute."""
        return self.db.get_item(TableName=self.trips_table, Key={"trip_id": {"S": trip_id}},
                                ConsistentRead=True).get("Item")

    def latest_status(self, series_key: str, as_of: datetime | str,
                      source: str | None = None) -> StatusEvent | None:
        """Newest status event reported at or before ``as_of`` (events from the future are ignored).
        With ``source`` ("simulated" or "live"), only events from that source count, so a simulated
        report never reaches a real trip and a live report never reaches a simulated one."""
        kwargs = {"TableName": self.status_table,
                  "KeyConditionExpression": "series_key = :k AND reported_at <= :t",
                  "ExpressionAttributeValues": {":k": {"S": series_key}, ":t": {"S": sort_key_time(as_of)}},
                  "ScanIndexForward": False, "Limit": 1 if source is None else 25}
        while True:
            resp = self.db.query(**kwargs)
            for it in resp.get("Items", []):
                if source is None or it.get("source", {}).get("S") == source:
                    return item_to_status_event(it)
            if source is None or "LastEvaluatedKey" not in resp:
                return None
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    def put_status_event(self, ev: StatusEvent, ttl: int | None = None) -> None:
        self.db.put_item(TableName=self.status_table, Item=status_event_to_item(ev, ttl))

    def put_trip(self, item: dict) -> None:
        self.db.put_item(TableName=self.trips_table, Item=item)

    def write_assessment(self, trip_id: str, assessment: dict, assessed_at: datetime | str,
                         evaluated_at: datetime | str) -> None:
        """Store the latest assessment; fails if the trip was deleted meanwhile."""
        self.db.update_item(
            TableName=self.trips_table, Key={"trip_id": {"S": trip_id}},
            UpdateExpression=("SET latest_assessment = :a, assessed_at = :t, evaluated_at = :e "
                              "ADD evaluation_count :one REMOVE evaluation_error"),
            ConditionExpression="attribute_exists(trip_id)",
            ExpressionAttributeValues={":a": {"S": json.dumps(assessment, separators=(",", ":"),
                                                              ensure_ascii=False, default=str)},
                                       ":t": {"S": sort_key_time(assessed_at)},
                                       ":e": {"S": sort_key_time(evaluated_at)}, ":one": {"N": "1"}})

    def write_error(self, trip_id: str, message: str, evaluated_at: datetime | str) -> None:
        self.db.update_item(
            TableName=self.trips_table, Key={"trip_id": {"S": trip_id}},
            UpdateExpression="SET evaluation_error = :m, evaluated_at = :e ADD evaluation_count :one",
            ConditionExpression="attribute_exists(trip_id)",
            ExpressionAttributeValues={":m": {"S": message[:1000]}, ":e": {"S": sort_key_time(evaluated_at)},
                                       ":one": {"N": "1"}})

    # --- alerts (Phase 3) -------------------------------------------------

    def write_alert_state(self, trip_id: str, state: dict, decision: dict, expected_version: int) -> None:
        """Store the new alert state only if nobody else wrote one since we read version
        ``expected_version``. Raises the client's ConditionalCheckFailedException otherwise."""
        cond = ("attribute_exists(trip_id) AND (attribute_not_exists(alert_version) OR alert_version = :v)"
                if expected_version == 0 else "attribute_exists(trip_id) AND alert_version = :v")
        self.db.update_item(
            TableName=self.trips_table, Key={"trip_id": {"S": trip_id}},
            UpdateExpression="SET alert_state = :s, alert_version = :nv, latest_decision = :d",
            ConditionExpression=cond,
            ExpressionAttributeValues={":s": {"S": _dumps(state)}, ":nv": {"N": str(state["version"])},
                                       ":d": {"S": _dumps(decision)}, ":v": {"N": str(expected_version)}})

    def put_alert(self, trip_id: str, sent_at: datetime | str, decision: dict, assessment: dict,
                  delivery_status: str, message_id: str | None = None, error: str | None = None) -> dict:
        item = {"trip_id": {"S": trip_id}, "sent_at": {"S": sort_key_time(sent_at)},
                "level": {"S": decision["level"]}, "kind": {"S": decision["kind"] or ""},
                "subject": {"S": decision["subject"]}, "message": {"S": decision["message"]},
                "reason": {"S": decision["reason"]},
                "next_services": {"S": _dumps(decision["next_services"])},
                "delivery_status": {"S": delivery_status}, "dedupe_key": {"S": decision["dedupe_key"]},
                "is_simulated": {"BOOL": bool(decision["is_simulated"])}}
        for name in ("p_miss_typ", "p_miss_pess", "data_age_min"):
            if assessment.get(name) is not None:
                item[name] = {"N": str(assessment[name])}
        if decision.get("decision_deadline"):
            item["decision_deadline"] = {"S": decision["decision_deadline"]}
        if message_id:
            item["message_id"] = {"S": message_id}
        if error:
            item["error"] = {"S": error[:1000]}
        self.db.put_item(TableName=self.alerts_table, Item=item)
        return item

    def alert_history(self, trip_id: str, limit: int = 50) -> list[dict]:
        """Newest first, as plain dicts for the API."""
        resp = self.db.query(TableName=self.alerts_table, KeyConditionExpression="trip_id = :t",
                             ExpressionAttributeValues={":t": {"S": trip_id}},
                             ScanIndexForward=False, Limit=limit)
        return [alert_item_to_dict(i) for i in resp.get("Items", [])]


def alert_item_to_dict(item: dict) -> dict:
    out: dict = {}
    for k, v in item.items():
        if "S" in v:
            out[k] = json.loads(v["S"]) if k == "next_services" else v["S"]
        elif "N" in v:
            out[k] = float(v["N"]) if "." in v["N"] else int(v["N"])
        elif "BOOL" in v:
            out[k] = v["BOOL"]
    return out
