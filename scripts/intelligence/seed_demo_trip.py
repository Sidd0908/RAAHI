"""Put one real corridor trip and one simulated status event into the deployed tables.

Used for the Phase 2 gate check ("evaluate_trips reads and writes DynamoDB"). Usage, from
the repository root, with the AWS CLI signed in:

    python scripts/intelligence/seed_demo_trip.py --stage dev --delay 30 --station LKO

The trip is resolved by Person 2's validator against the real timetable (default: 13009
Howrah -> Bareilly, then 14205 Bareilly -> Delhi, the proposed corridor). The status event
is SIMULATED (source = simulated), marked as such, and reported a few minutes before the
trip's sim clock. The trip's sim_clock is set so the evaluator assesses it as if it were
--hours-before hours before train A reaches the transfer station.

Items are written with the codecs in raahi.intelligence.trip_store and sent with
`aws dynamodb put-item`, so no extra Python packages are needed. Use --dry-run to print them.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from raahi.intelligence.risk import StatusEvent  # noqa: E402
from raahi.intelligence.trip_store import IST, status_event_to_item, trip_to_item  # noqa: E402
from raahi.journey.recovery import find_next_services  # noqa: E402
from raahi.journey.station_index import StationIndex  # noqa: E402
from raahi.journey.timetable_index import TimetableIndex  # noqa: E402
from raahi.journey.validation import validate_two_leg_journey  # noqa: E402


def put(aws: str, table: str, item: dict, region: str) -> None:
    subprocess.run([aws, "dynamodb", "put-item", "--table-name", table, "--item", json.dumps(item),
                    "--region", region], check=True)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--stage", default="dev")
    p.add_argument("--region", default="ap-southeast-2")
    p.add_argument("--trip-id", default="demo-13009-BE")
    p.add_argument("--train-a", default="13009")
    p.add_argument("--origin", default="HWH")
    p.add_argument("--transfer", default="BE")
    p.add_argument("--train-b", default="14205")
    p.add_argument("--destination", default="DLI")
    p.add_argument("--travel-date", default=datetime.now(IST).date().isoformat())
    p.add_argument("--hours-before", type=float, default=3.0,
                   help="sim clock = this many hours before train A's scheduled arrival at the transfer")
    p.add_argument("--delay", type=int, default=30, help="simulated delay of train A, minutes")
    p.add_argument("--station", help="station of the simulated report (default: train A's origin)")
    p.add_argument("--report-age", type=int, default=5, help="minutes between the report and the sim clock")
    p.add_argument("--email", help="optional alert address stored on the trip")
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args(argv)

    timetable = TimetableIndex.from_csv()
    stations = StationIndex.from_files()
    it = validate_two_leg_journey(timetable, stations, train_a=a.train_a, origin_station=a.origin,
                                  transfer_station=a.transfer, train_b=a.train_b,
                                  destination_station=a.destination, travel_date=a.travel_date,
                                  transfer_type="different_platform", transfer_id=f"{a.trip_id}-x1")
    itinerary = it.to_dict()
    arrival = datetime.fromisoformat(itinerary["transfer"]["scheduled_arrival"])
    sim_clock = arrival - timedelta(hours=a.hours_before)
    status = StatusEvent(series_key=itinerary["leg_a"]["series_key"], delay_min=a.delay,
                         last_station=a.station or itinerary["leg_a"]["origin_station"],
                         reported_at=sim_clock - timedelta(minutes=a.report_age),
                         received_at=sim_clock - timedelta(minutes=a.report_age), source="simulated")
    # Onward services from the transfer station, wide enough that the evaluator can re-pick the next two
    # as the expected arrival moves (docs/API_CONTRACTS.md, FogTrips.recovery_candidates).
    tr = itinerary["transfer"]
    found = find_next_services(timetable, transfer_station=tr["station_code"], expected_arrival=arrival,
                               min_buffer_min=int(tr["buffer_profile"]["min"]),
                               destination_station=itinerary["leg_b"]["destination_station"],
                               exclude_trains={a.train_a, a.train_b}, lookahead_hours=24, limit=8)
    candidates = [s.to_dict() for s in found.next_services]
    trip_item = trip_to_item(a.trip_id, itinerary, datetime.now(IST), email=a.email, sim_clock=sim_clock,
                             recovery_candidates=candidates)
    status_item = status_event_to_item(status)

    print(f"Trip {a.trip_id}: {a.train_a} {a.origin}->{a.transfer} arr {arrival.isoformat()}, "
          f"{a.train_b} dep {itinerary['transfer']['scheduled_departure']} "
          f"({itinerary['transfer']['transfer_duration_min']} min)")
    print(f"{len(candidates)} onward services stored for recovery: "
          + ", ".join(f"{c['train_number']} dep {c['departure']}" for c in candidates[:4]))
    print(f"Sim clock {sim_clock.isoformat()}; SIMULATED status: {a.delay} min late at "
          f"{status.last_station}, reported {a.report_age} min earlier")
    if a.dry_run:
        print(json.dumps({"trip": trip_item, "status": status_item}, indent=2)[:3000])
        return 0
    aws = shutil.which("aws")
    if aws is None:
        print("AWS CLI not found on PATH.", file=sys.stderr)
        return 1
    put(aws, f"raahi-{a.stage}-FogStatusEvents", status_item, a.region)
    put(aws, f"raahi-{a.stage}-FogTrips", trip_item, a.region)
    print("Written. Invoke the evaluator, then read the trip's latest_assessment.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
