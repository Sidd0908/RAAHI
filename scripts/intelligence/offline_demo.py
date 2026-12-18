"""Network-off rehearsal (roadmap v3, demo scenario F): run the real alert loop on this laptop with the
network blocked, using only files in the repository.

Usage (from the repository root):

    python scripts/intelligence/offline_demo.py                  # all four scenarios
    python scripts/intelligence/offline_demo.py --scenario C     # one scenario
    python scripts/intelligence/offline_demo.py --outbox out/    # also save each alert as a .txt file

What runs is the production code path: Person 2's timetable validator builds the trip from
data/raw, ``evaluate_trips`` assesses it with the compiled delay history in data/compiled and
applies the alert policy, and every alert that would be emailed is printed (the "outbox"). Storage
is an in-memory table set with the same calls as DynamoDB. Every status report is SIMULATED, so
every alert starts with [SIMULATED]; nothing is presented as live.

Before anything runs the script blocks all network connections in this process, so a pass also
proves the demo needs no AWS, no RailRadar and no internet.

Scenarios (docs/ALERT_POLICY.md, roadmap section 9):
  A  normal feed, small delay         -> no alert, risk low with N
  B  delay creeping up                -> watch, then at-risk alerts, once each
  C  patchy feed (silence then jump)  -> silent-feed notice, then likely-missed alert with next services
  D  recovery                         -> all-clear after two GREEN evaluations
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))


def block_network() -> None:
    """Any attempt to open a connection fails loudly (DNS included)."""
    def refuse(*_a, **_k):
        raise OSError("network is blocked by offline_demo.py: the demo must not go online")
    socket.socket.connect = refuse          # type: ignore[method-assign]
    socket.socket.connect_ex = refuse       # type: ignore[method-assign]
    socket.create_connection = refuse       # type: ignore[assignment]
    socket.getaddrinfo = refuse             # type: ignore[assignment]


block_network()

from raahi.intelligence.distributions import DelayDistributions  # noqa: E402
from raahi.intelligence.evaluator import evaluate_trips  # noqa: E402
from raahi.intelligence.risk import StatusEvent  # noqa: E402
from raahi.intelligence.trip_store import IST, TripStore, sort_key_time, trip_to_item  # noqa: E402
from raahi.journey.recovery import find_next_services  # noqa: E402
from raahi.journey.station_index import StationIndex  # noqa: E402
from raahi.journey.timetable_index import TimetableIndex  # noqa: E402
from raahi.journey.validation import validate_two_leg_journey  # noqa: E402


class ConditionalCheckFailedException(Exception):
    """Same class name as the boto3 error, so the evaluator treats it as a lost race."""


class LocalTables:
    """In-memory stand-in for the three DynamoDB tables, limited to the calls TripStore makes."""
    KEYS = {"trips": ("trip_id", None), "status": ("series_key", "reported_at"), "alerts": ("trip_id", "sent_at")}

    def __init__(self):
        self.t = {name: {} for name in self.KEYS}

    def _k(self, table, item):
        h, r = self.KEYS[table]
        return item[h]["S"], (item[r]["S"] if r else None)

    def put_item(self, TableName, Item):
        self.t[TableName][self._k(TableName, Item)] = json.loads(json.dumps(Item))

    def get_item(self, TableName, Key, ConsistentRead=False):
        item = self.t[TableName].get(self._k(TableName, Key))
        return {"Item": json.loads(json.dumps(item))} if item else {}

    def query(self, TableName, KeyConditionExpression, ExpressionAttributeValues, IndexName=None,
              ExpressionAttributeNames=None, ScanIndexForward=True, Limit=None, ExclusiveStartKey=None):
        v, rows = ExpressionAttributeValues, list(self.t[TableName].values())
        if IndexName:                                          # status-index: ACTIVE trips
            rows = [i for i in rows if i.get("status", {}).get("S") == v[":s"]["S"]]
            sort = "trip_id"
        elif TableName == "status":
            rows = [i for i in rows if i["series_key"]["S"] == v[":k"]["S"] and i["reported_at"]["S"] <= v[":t"]["S"]]
            sort = "reported_at"
        else:
            rows = [i for i in rows if i["trip_id"]["S"] == v[":t"]["S"]]
            sort = "sent_at"
        rows.sort(key=lambda i: i[sort]["S"], reverse=not ScanIndexForward)
        return {"Items": json.loads(json.dumps(rows[:Limit] if Limit else rows))}

    def update_item(self, TableName, Key, UpdateExpression, ExpressionAttributeValues, ConditionExpression=None):
        item, v = self.t[TableName].get(self._k(TableName, Key)), ExpressionAttributeValues
        if ConditionExpression:
            ok = item is not None
            if ok and "alert_version = :v" in ConditionExpression:
                have = item.get("alert_version")
                ok = (have is None and "attribute_not_exists(alert_version)" in ConditionExpression) or \
                     (have is not None and have["N"] == v[":v"]["N"])
            if not ok:
                raise ConditionalCheckFailedException("The conditional request failed")
        for clause in UpdateExpression.replace(" ADD ", "|ADD ").replace(" REMOVE ", "|REMOVE ").split("|"):
            verb, _, body = clause.strip().partition(" ")
            for part in (p.strip() for p in body.split(",")):
                if verb == "SET":
                    name, val = (x.strip() for x in part.split("="))
                    item[name] = v[val]
                elif verb == "ADD":
                    name, val = part.split()
                    item[name] = {"N": str(int(item.get(name, {"N": "0"})["N"]) + int(v[val]["N"]))}
                elif verb == "REMOVE":
                    item.pop(part, None)


# (minutes after start, simulated report (delay, station) or None)
SCENARIOS = {
    "A": ("Normal feed, small delay", [(0, (5, "LKO")), (15, (6, "LKO")), (30, (5, "SPN"))]),
    "B": ("Delay creeping up", [(0, (0, "LKO")), (15, (20, "LKO")), (30, (40, "LKO")), (30, None),
                                (45, (55, "SPN"))]),
    "C": ("Patchy feed: silence, then a jump", [(0, (15, "LKO")), (30, None), (60, None), (90, None),
                                                 (105, (95, "SPN"))]),
    "D": ("Recovery", [(0, (50, "LKO")), (15, (8, "SPN")), (30, (5, "SPN")), (45, (5, "SPN"))]),
}


def build_trip(travel_date: str):
    timetable, stations = TimetableIndex.from_csv(), StationIndex.from_files()
    it = validate_two_leg_journey(timetable, stations, train_a="13009", origin_station="HWH",
                                  transfer_station="BE", train_b="14205", destination_station="DLI",
                                  travel_date=travel_date, transfer_type="different_platform",
                                  transfer_id="offline-x1").to_dict()
    arrival = datetime.fromisoformat(it["transfer"]["scheduled_arrival"])
    found = find_next_services(timetable, transfer_station="BE", expected_arrival=arrival,
                               min_buffer_min=int(it["transfer"]["buffer_profile"]["min"]),
                               destination_station="DLI", exclude_trains={"13009", "14205"},
                               lookahead_hours=24, limit=8)
    return it, arrival, [s.to_dict() for s in found.next_services]


def run(letter: str, dist: DelayDistributions, trip, outbox: Path | None) -> bool:
    title, steps = SCENARIOS[letter]
    itinerary, arrival, candidates = trip
    db, start = LocalTables(), arrival - timedelta(hours=3)
    store = TripStore(db, "trips", "status", "alerts")
    trip_id = f"offline-{letter}"
    store.put_trip(trip_to_item(trip_id, itinerary, start, sim_clock=start, recovery_candidates=candidates))
    series = itinerary["leg_a"]["series_key"]
    print(f"\n=== Scenario {letter}: {title} (13009 HWH->BE, then 14205 BE->DLI; arrival {arrival:%d %b %H:%M})")
    sent = []
    for minutes, rep in steps:
        now = start + timedelta(minutes=minutes)
        if rep:
            at = now - timedelta(minutes=2)
            store.put_status_event(StatusEvent(series, rep[0], rep[1], at, at, "simulated"))
        db.t["trips"][(trip_id, None)]["sim_clock"] = {"S": sort_key_time(now)}   # the simulator's clock
        out = evaluate_trips(store, dist, now, publish=lambda s, m, attrs: sent.append((now, s, m)) or f"local-{len(sent)}")
        trip_item = db.t["trips"][(trip_id, None)]
        a = json.loads(trip_item["latest_assessment"]["S"]) if "latest_assessment" in trip_item else {}
        d = json.loads(trip_item.get("latest_decision", {"S": "{}"})["S"])
        p = (f"{100 * a['p_miss_typ']:.0f}% / {100 * a['p_miss_pess']:.0f}%" if a.get("p_miss_typ") is not None
             else "unavailable")
        what = f"{rep[0]} min late at {rep[1]}" if rep else "no new report"
        print(f"  +{minutes:>3} min  {what:<24} -> {a.get('risk_label', '?'):<6} miss {p}, N={a.get('sample_count_n')}, "
              f"data age {a.get('data_age_min')} min ({a.get('staleness_state')})"
              f"  | {'EMAIL: ' + d['kind'] if d.get('send') else 'no email'}"
              + (f"  [errors {out.errors}]" if out.errors else ""))
    ok = all(s.startswith("[SIMULATED]") and m.startswith("[SIMULATED]") for _, s, m in sent)
    print(f"  Outbox ({len(sent)} email{'s' if len(sent) != 1 else ''}):")
    for i, (when, subject, message) in enumerate(sent, 1):
        print(f"    {i}. {when:%H:%M}  {subject}")
        if outbox:
            outbox.mkdir(parents=True, exist_ok=True)
            (outbox / f"{letter}-{i}.txt").write_text(f"Subject: {subject}\n\n{message}\n", encoding="utf-8")
    history = store.alert_history(trip_id)
    ok = ok and len(history) == len(sent) and all(h["delivery_status"] == "published" for h in history)
    return ok


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--scenario", choices=sorted(SCENARIOS), action="append")
    p.add_argument("--travel-date", default=(datetime.now(IST) + timedelta(days=1)).date().isoformat())
    p.add_argument("--outbox", type=Path, help="folder to save each alert as a text file")
    a = p.parse_args(argv)
    try:
        socket.create_connection(("example.com", 443), timeout=1)
        print("network block failed", file=sys.stderr)
        return 1
    except OSError:
        print("Network blocked for this run: no AWS, no RailRadar, no internet. All reports are SIMULATED.")
    dist = DelayDistributions.load(REPO_ROOT / "data" / "compiled")
    trip = build_trip(a.travel_date)
    results = {s: run(s, dist, trip, a.outbox) for s in (a.scenario or sorted(SCENARIOS))}
    print("\n" + ", ".join(f"{s}: {'OK' if ok else 'CHECK'}" for s, ok in results.items()))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
