"""Live status feed (Person 1): real train delay into FogStatusEvents.

``poll_live`` asks a live-status API how late each watched train is and stores the answer as a
StatusEvent with ``source = "live"``, the same shape the simulator writes, so the risk and alert
code needs no change. When the API fails, nothing is written: the data simply ages and the
existing staleness rules (aging, stale, silent) apply. A live event is never invented.

Provider: RailRadar, ``GET https://api.railradar.in/v1/trains/{number}/live?date=YYYY-MM-DD``,
API key in ``Authorization: Bearer``. Docs: https://railradar.in/docs/live-train-status. Positions
come from anonymous GPS reports by app users, so this is a best estimate, not official data.
Checked against one real response on 2026-12-18 (13009, not yet started): ``delayMinutes``,
``currentLocation.stationCode`` and ``lastUpdatedAt`` are present; ``previousHalt`` can be null
(so the station falls back to ``currentLocation``) and ``status`` is "not-started" before the train
leaves, in which case no event is stored. Re-check with ``scripts/intelligence/check_live_feed.py``
while the train is running; fields seen only in the docs (``previousHalt`` when running) are untested.

Quota care (free plan: 500 requests a month): only trips without a ``sim_clock`` are polled, only
while train A is on its way (from its origin departure until ``window_after_min`` after its
scheduled arrival at the transfer station), and a train is skipped when its latest live event is
younger than ``min_interval_min``. Several trips on the same train share one request.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Iterable

from raahi.intelligence.risk import StatusEvent, to_datetime
from raahi.intelligence.trip_store import StoredTrip, TripStore, sort_key_time

logger = logging.getLogger(__name__)

RAILRADAR_URL = "https://api.railradar.in/v1/trains/{train}/live"

# fetch(train_number, travel_date) -> parsed JSON body; raises LiveFeedError on any failure
Fetcher = Callable[[str, str], dict]


class LiveFeedError(Exception):
    """The live API could not be used (network, HTTP error, bad body). Carries a short reason."""


@dataclass(frozen=True)
class LiveFeedConfig:
    min_interval_min: float = 10          # skip a train whose latest live event is younger than this
    window_after_min: float = 180         # keep polling this long after A's scheduled arrival at T
    max_requests_per_run: int = 10        # hard cap per invocation (quota protection)
    event_ttl_days: int = 7


DEFAULT_LIVE_CONFIG = LiveFeedConfig()


@dataclass
class LiveFeedSummary:
    polled: int = 0
    written: int = 0
    skipped: dict[str, int] = field(default_factory=dict)   # reason -> count
    errors: list[str] = field(default_factory=list)

    def skip(self, reason: str) -> None:
        self.skipped[reason] = self.skipped.get(reason, 0) + 1

    def to_dict(self) -> dict:
        return {"polled": self.polled, "written": self.written, "skipped": self.skipped,
                "errors": self.errors}


# ---------------------------------------------------------------------------
# Provider adapter
# ---------------------------------------------------------------------------

def make_railradar_fetcher(api_key: str, timeout_s: float = 10,
                           opener: Callable[..., Any] = urllib.request.urlopen) -> Fetcher:
    """Fetcher for RailRadar. ``opener`` is injectable so tests never touch the network."""
    def fetch(train: str, travel_date: str) -> dict:
        url = RAILRADAR_URL.format(train=urllib.parse.quote(train, safe="")) + "?" + \
            urllib.parse.urlencode({"date": travel_date})
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {api_key}",
                                                   "Accept": "application/json"})
        try:
            with opener(req, timeout=timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise LiveFeedError(f"HTTP {exc.code} for train {train}") from None   # never echo the key
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise LiveFeedError(f"{type(exc).__name__} for train {train}") from None
    return fetch


def parse_railradar_live(body: dict, train: str, travel_date: str,
                         received_at: datetime | str) -> StatusEvent | None:
    """Turn a RailRadar live response into a StatusEvent, or None when it lacks what we need.

    delay_min        <- data.delayMinutes (early running is clamped to 0, like the delay data)
    last_station     <- data.previousHalt.code, else data.currentLocation.stationCode
    reported_at      <- data.lastUpdatedAt (the age of the data is what matters, not when we asked)
    A response without a delay, a station or a timestamp returns None: nothing is guessed.
    """
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return None
    if data.get("status") == "not-started":     # no real report yet; its timestamp is a stale placeholder
        return None
    if data.get("startDate") not in (None, travel_date):   # a different run of the same train
        return None
    delay = data.get("delayMinutes")
    if not isinstance(delay, (int, float)) or isinstance(delay, bool):
        return None
    prev, cur = data.get("previousHalt") or {}, data.get("currentLocation") or {}
    station = (prev.get("code") or prev.get("stationCode") or cur.get("code") or cur.get("stationCode"))
    stamp = data.get("lastUpdatedAt")
    if not station or not stamp:
        return None
    try:
        reported = to_datetime(stamp)
    except (ValueError, TypeError):
        return None
    if reported.tzinfo is None:
        return None
    return StatusEvent(series_key=f"{train}#{travel_date}", delay_min=max(0, int(round(delay))),
                       last_station=str(station).upper(), reported_at=sort_key_time(reported),
                       received_at=sort_key_time(received_at), source="live")


# ---------------------------------------------------------------------------
# Poller
# ---------------------------------------------------------------------------

def _watched(trip: StoredTrip, now: datetime, cfg: LiveFeedConfig) -> tuple[bool, str]:
    if trip.sim_clock:
        return False, "simulated_trip"
    leg = trip.itinerary["leg_a"]
    start = to_datetime(leg["scheduled_departure"])
    end = to_datetime(trip.itinerary["transfer"]["scheduled_arrival"]) + timedelta(minutes=cfg.window_after_min)
    if now < start:
        return False, "before_departure"
    if now > end:
        return False, "after_window"
    return True, ""


def poll_live(store: TripStore, fetch: Fetcher, now: datetime, items: Iterable[dict] | None = None,
              cfg: LiveFeedConfig = DEFAULT_LIVE_CONFIG) -> LiveFeedSummary:
    """Fetch and store live status for the trains of ACTIVE trips (or the given trip items)."""
    summary = LiveFeedSummary()
    series: dict[str, tuple[str, str]] = {}        # series_key -> (train, date), one request per train
    for item in (store.active_trips() if items is None else items):
        try:
            trip = StoredTrip.from_item(store.get_trip(item["trip_id"]["S"]) or item)
            ok, why = _watched(trip, now, cfg)
            if not ok:
                summary.skip(why)
                continue
            leg = trip.itinerary["leg_a"]
            series[leg["series_key"]] = (leg["train_number"], leg["origin_travel_date"])
        except Exception as exc:                    # a malformed trip must not stop the feed
            summary.errors.append(f"{item.get('trip_id', {}).get('S', '?')}: {type(exc).__name__}")
    for key, (train, date) in series.items():
        latest = store.latest_status(key, now)
        if (latest and latest.source == "live"
                and (now - to_datetime(latest.received_at or latest.reported_at)).total_seconds()
                < cfg.min_interval_min * 60):
            summary.skip("fresh_enough")
            continue
        if summary.polled >= cfg.max_requests_per_run:
            summary.skip("request_cap")
            continue
        summary.polled += 1
        try:
            ev = parse_railradar_live(fetch(train, date), train, date, now)
        except LiveFeedError as exc:
            summary.errors.append(str(exc))
            logger.warning(json.dumps({"event": "live_fetch_failed", "series": key, "error": str(exc)}))
            continue
        if ev is None:
            summary.skip("unusable_response")
            logger.warning(json.dumps({"event": "live_response_unusable", "series": key}))
            continue
        if latest and latest.reported_at == ev.reported_at and latest.source == "live":
            summary.skip("no_new_report")      # provider has nothing newer; data keeps aging honestly
            continue
        store.put_status_event(ev, ttl=int((now + timedelta(days=cfg.event_ttl_days)).timestamp()))
        summary.written += 1
        logger.info(json.dumps({"event": "live_status_stored", "series": key, "delay_min": ev.delay_min,
                                "station": ev.last_station, "reported_at": ev.reported_at}))
    return summary
