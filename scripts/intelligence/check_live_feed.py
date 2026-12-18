"""One real call to the live-status API, to check the response matches what the parser expects.

    RAILRADAR_API_KEY=<key> python scripts/intelligence/check_live_feed.py 13009
    RAILRADAR_API_KEY=<key> python scripts/intelligence/check_live_feed.py 13009 --date 2026-12-18

Prints the top-level shape of the response, the StatusEvent the parser builds (or why it could
not), and saves nothing. The key is read from the environment and is never printed. One call
uses one request of the free plan's 500 a month.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))

from raahi.intelligence.live_feed import LiveFeedError, make_railradar_fetcher, parse_railradar_live  # noqa: E402
from raahi.intelligence.trip_store import IST  # noqa: E402


def shape(value, depth=0):
    """Keys and types only, so the output shows the structure without dumping the whole route."""
    if isinstance(value, dict):
        return {k: shape(v, depth + 1) if depth < 2 else type(v).__name__ for k, v in value.items()}
    if isinstance(value, list):
        return [f"list of {len(value)}", shape(value[0], depth + 1)] if value else []
    return type(value).__name__


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("train")
    p.add_argument("--date", default=datetime.now(IST).date().isoformat(), help="journey start date, YYYY-MM-DD")
    a = p.parse_args(argv)
    key = os.environ.get("RAILRADAR_API_KEY")
    if not key:
        print("Set RAILRADAR_API_KEY in the environment.", file=sys.stderr)
        return 1
    try:
        body = make_railradar_fetcher(key)(a.train, a.date)
    except LiveFeedError as exc:
        print(f"Live call failed: {exc}", file=sys.stderr)
        return 1
    print("Response shape:")
    print(json.dumps(shape(body), indent=2)[:3000])
    data = body.get("data", {}) if isinstance(body, dict) else {}
    for name in ("delayMinutes", "lastUpdatedAt", "previousHalt", "currentLocation"):
        print(f"{name}: {json.dumps(data.get(name))[:300]}")
    ev = parse_railradar_live(body, a.train, a.date, datetime.now(IST))
    print("Parsed StatusEvent:", ev if ev else "None (missing delay, station or timestamp; see fields above)")
    return 0 if ev else 2


if __name__ == "__main__":
    sys.exit(main())
