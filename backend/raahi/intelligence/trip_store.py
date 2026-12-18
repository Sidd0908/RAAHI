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
    ttl                N  optional epoch seconds
    -- written only by the evaluator --
    latest_assessment  S  JSON of ``RiskAssessment.to_dict()``
    assessed_at        S  ISO time the assessment refers to ("now" used)
    evaluated_at       S  wall-clock time of the evaluation run
    evaluation_count   N  incremented each run
    evaluation_error   S  set when the trip could not be assessed, removed on success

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
                 ttl: int | None = None) -> dict:
    item = {"trip_id": {"S": trip_id}, "status": {"S": status},
            "created_at": {"S": sort_key_time(created_at)},
            "itinerary": {"S": json.dumps(itinerary, separators=(",", ":"), ensure_ascii=False)}}
    if email:
        item["email"] = {"S": email}
    if sim_clock is not None:
        item["sim_clock"] = {"S": sort_key_time(sim_clock)}
    if ttl is not None:
        item["ttl"] = {"N": str(int(ttl))}
    return item


@dataclass(frozen=True)
class StoredTrip:
    trip_id: str
    status: str
    itinerary: dict
    email: str | None
    sim_clock: str | None
    evaluation_count: int

    @classmethod
    def from_item(cls, item: dict) -> "StoredTrip":
        return cls(trip_id=item["trip_id"]["S"], status=item.get("status", {}).get("S", ""),
                   itinerary=json.loads(item["itinerary"]["S"]), email=item.get("email", {}).get("S"),
                   sim_clock=item.get("sim_clock", {}).get("S"),
                   evaluation_count=int(item.get("evaluation_count", {}).get("N", "0")))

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

    def __init__(self, client: Any, trips_table: str, status_table: str):
        self.db = client
        self.trips_table = trips_table
        self.status_table = status_table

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

    def latest_status(self, series_key: str, as_of: datetime | str) -> StatusEvent | None:
        """Newest status event reported at or before ``as_of`` (events from the future are ignored)."""
        resp = self.db.query(TableName=self.status_table,
                             KeyConditionExpression="series_key = :k AND reported_at <= :t",
                             ExpressionAttributeValues={":k": {"S": series_key}, ":t": {"S": sort_key_time(as_of)}},
                             ScanIndexForward=False, Limit=1)
        items = resp.get("Items", [])
        return item_to_status_event(items[0]) if items else None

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
