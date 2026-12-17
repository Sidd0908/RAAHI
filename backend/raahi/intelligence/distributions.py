"""Empirical delay and delay-increment distributions with a fallback hierarchy.

Built from the observation table (data/processed/delay_observations.csv) and written
as three compiled JSON artifacts that the risk library reads at run time:

    delay_quantiles.json   P50/P80/P90/P95 and N of the delay at a stop
                           levels: train_station -> station -> zone -> all
    delay_increments.json  histograms of the change in delay from an earlier stop S to a
                           stop T, pooled over trains, each with and without the delay
                           bucket at S (how late the train already was)
    train_runs.json        per train: stop order, modal schedule and the delay at every stop
                           of every run, so the exact train-level increment S -> T is
                           computed on demand (level train_pair)

Method decision (roadmap section 2.2, "pick one on Day 1"): P(miss) uses the delay
increment from the last reported station S to the transfer station T, not the
unconditional delay at T. The data supports it for every run (see the validation report).

Levels for an increment S -> T on train X whose delay at S is d. The *_delay levels only use
observations whose delay at S was in the same bucket as d, and are skipped when d is unknown.
    train_pair_delay       train X, exact S -> T, runs with delay at S in d's bucket
    train_pair             train X, exact S -> T, all runs
    station_horizon_delay  any train into T, same horizon bucket, same delay bucket
    station_horizon        any train into T, same horizon bucket
    station_delay          any train into T, same delay bucket
    station                any train into T
    zone_horizon_delay     any train into T's zone, same horizon and delay bucket
    zone_horizon           any train into T's zone, same horizon bucket
    all_horizon_delay      every station, same horizon and delay bucket
    all_horizon            every station, same horizon bucket
The first level with N >= min_n wins; if none does, the result says so and P(miss) must not
be invented. Two orders are used (see LOW_DELAY_ORDER and HIGH_DELAY_ORDER):
  * d under 16 min: the delay effect is negligible (on-time and 1-15 min buckets behave the
    same), and most of a train's own runs are in that range, so the train's own history
    comes first: train_pair_delay, train_pair, then the pooled levels.
  * d of 16 min or more: the delay effect is large, and a train's unconditioned history is
    dominated by low-delay runs, so delay-conditioned pooled levels come before it:
    train_pair_delay, station_horizon_delay, zone_horizon_delay, then train_pair and the rest.

WHY THE DELAY BUCKET: the change in delay depends strongly on how late the train already is.
Over about 6 hours, trains 31-60 min late recover a median 22 min, while trains over 120 min
late have a P90 increase of +117 min against +45 for on-time trains (measured on the
observation table, 17 Dec 2026). Pooling them overstates risk for moderately late trains and
understates it for very late ones. The backtest (workstream F) should confirm both orders.

INTERPRETATION: the roadmap's "station and time bucket" is read as station and *horizon*
bucket (scheduled minutes between S and T), because increments grow with the time left
to travel, not with the hour of day.

Rows flagged station_known = 0 or on_route = 0 are excluded (cleaning rules R6, R7).
Pooled increments from several earlier stops of the same run are correlated; N counts
pairs, not independent runs, at levels 2 to 5. Standard library only.
"""

from __future__ import annotations

import bisect
import csv
import json
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

MIN_N = 20
HORIZON_BUCKETS = ((0, 30), (30, 60), (60, 120), (120, 240), (240, 480), (480, None))
DELAY_BUCKETS = ((0, 1), (1, 16), (16, 31), (31, 61), (61, 121), (121, None))   # labels 0, 1-15, ... 121+
QUANTILE_LEVELS = (0.5, 0.8, 0.9, 0.95)
ARTIFACT_VERSION = 2

DELAY_LEVELS = ("train_station", "station", "zone", "all")
INCREMENT_LEVELS = ("train_pair_delay", "train_pair", "station_horizon_delay", "station_horizon",
                    "station_delay", "station", "zone_horizon_delay", "zone_horizon",
                    "all_horizon_delay", "all_horizon")
LOW_DELAY_BUCKETS = ("0", "1-15")
LOW_DELAY_ORDER = ("train_pair_delay", "train_pair", "station_horizon_delay", "station_horizon",
                   "station_delay", "station", "zone_horizon_delay", "zone_horizon",
                   "all_horizon_delay", "all_horizon")
HIGH_DELAY_ORDER = ("train_pair_delay", "station_horizon_delay", "zone_horizon_delay", "train_pair",
                    "station_horizon", "station_delay", "station", "zone_horizon",
                    "all_horizon_delay", "all_horizon")
POOLED_INCREMENT_TABLES = ("station_horizon_delay", "station_horizon", "station_delay", "station",
                           "zone_horizon_delay", "zone_horizon", "all_horizon_delay", "all_horizon")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def horizon_bucket(minutes: int) -> str:
    """Scheduled minutes from S departure to T arrival -> bucket label like '60-120' or '480+'."""
    m = max(0, minutes)
    for lo, hi in HORIZON_BUCKETS:
        if hi is None or m < hi:
            return f"{lo}+" if hi is None else f"{lo}-{hi}"
    raise AssertionError("unreachable")


def delay_bucket(delay_min: int) -> str:
    """Delay at the last reported station -> '0', '1-15', '16-30', '31-60', '61-120' or '121+'."""
    d = max(0, delay_min)
    for lo, hi in DELAY_BUCKETS:
        if hi is None:
            return f"{lo}+"
        if d < hi:
            return "0" if (lo, hi) == (0, 1) else f"{lo}-{hi - 1}"
    raise AssertionError("unreachable")


def key(*parts) -> str:
    return "|".join(str(p) for p in parts)


@dataclass(frozen=True)
class Histogram:
    """Integer-valued empirical distribution stored as sorted values with counts."""
    values: tuple[int, ...]
    counts: tuple[int, ...]

    @classmethod
    def from_counter(cls, counter: Counter) -> "Histogram":
        items = sorted(counter.items())
        return cls(tuple(v for v, _ in items), tuple(c for _, c in items))

    @classmethod
    def from_values(cls, values) -> "Histogram":
        return cls.from_counter(Counter(values))

    @classmethod
    def from_json(cls, obj: dict) -> "Histogram":
        return cls(tuple(obj["values"]), tuple(obj["counts"]))

    def to_json(self) -> dict:
        return {"values": list(self.values), "counts": list(self.counts)}

    @property
    def n(self) -> int:
        return sum(self.counts)

    def quantile(self, q: float) -> int | None:
        """Nearest-rank quantile, same convention as the validation report."""
        n = self.n
        if n == 0:
            return None
        rank = max(1, math.ceil(round(q * n, 6)))
        running = 0
        for v, c in zip(self.values, self.counts):
            running += c
            if running >= rank:
                return v
        return self.values[-1]

    def quantiles(self, qs=QUANTILE_LEVELS) -> dict[str, int | None]:
        return {f"p{round(q * 100)}": self.quantile(q) for q in qs}

    def share_greater_than(self, x: float) -> float | None:
        """P(value > x). This is P(miss) when x is the slack in minutes."""
        n = self.n
        if n == 0:
            return None
        idx = bisect.bisect_right(self.values, x)
        return sum(self.counts[idx:]) / n


def summary(hist: Histogram) -> dict:
    return {"n": hist.n, **hist.quantiles()}


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------

def _iter_runs(observations_path: Path):
    """Yield (train, run_date, [row, ...]) with excluded rows removed."""
    with observations_path.open(newline="", encoding="utf-8") as fh:
        current, rows = None, []
        for row in csv.DictReader(fh):
            k = (row["train"], row["run_date"])
            if k != current:
                if current is not None:
                    yield current[0], current[1], rows
                current, rows = k, []
            if row["station_known"] == "1" and row["on_route"] == "1":
                rows.append(row)
        if current is not None:
            yield current[0], current[1], rows


def build_distributions(observations_path: Path, out_dir: Path, min_n: int = MIN_N) -> dict:
    """Read the observation table once and write the three compiled artifacts."""
    delay_ts: dict[str, Counter] = defaultdict(Counter)
    delay_st: dict[str, Counter] = defaultdict(Counter)
    delay_zone: dict[str, Counter] = defaultdict(Counter)
    delay_all: Counter = Counter()
    inc_sh: dict[str, Counter] = defaultdict(Counter)
    inc_s: dict[str, Counter] = defaultdict(Counter)
    inc_zh: dict[str, Counter] = defaultdict(Counter)
    inc_h: dict[str, Counter] = defaultdict(Counter)
    inc_shd: dict[str, Counter] = defaultdict(Counter)
    inc_sd: dict[str, Counter] = defaultdict(Counter)
    inc_zhd: dict[str, Counter] = defaultdict(Counter)
    inc_hd: dict[str, Counter] = defaultdict(Counter)
    station_zone: dict[str, str] = {}

    train_runs: dict[str, dict] = {}
    train_sched: dict[str, dict[str, Counter]] = defaultdict(lambda: defaultdict(Counter))
    train_order: dict[str, dict[str, float]] = defaultdict(dict)
    rows_used = runs = pairs = 0

    for train, date, rows in _iter_runs(observations_path):
        runs += 1
        rows_used += len(rows)
        delays = [int(r["delay_min"]) for r in rows]
        arr = [int(r["sch_arr_min"]) for r in rows]
        dep = [int(r["sch_dep_min"]) for r in rows]
        stations = [r["station"] for r in rows]
        zones = [r["zone"] for r in rows]
        entry = train_runs.setdefault(train, {"runs": {}})
        entry["runs"][date] = dict(zip(stations, delays))
        for i, st in enumerate(stations):
            station_zone[st] = zones[i]
            train_sched[train][st][(arr[i], dep[i])] += 1
            # first stop_seq seen; the validation report shows stop sequences never vary within a train
            train_order[train].setdefault(st, int(rows[i]["stop_seq"]))
            d = delays[i]
            delay_ts[key(train, st)][d] += 1
            delay_st[st][d] += 1
            delay_zone[zones[i]][d] += 1
            delay_all[d] += 1
        dbs = [delay_bucket(x) for x in delays]
        for j in range(1, len(rows)):
            t, z = stations[j], zones[j]
            for i in range(j):
                b = horizon_bucket(arr[j] - dep[i])
                db = dbs[i]
                inc = delays[j] - delays[i]
                inc_sh[key(t, b)][inc] += 1
                inc_s[t][inc] += 1
                inc_zh[key(z, b)][inc] += 1
                inc_h[b][inc] += 1
                inc_shd[key(t, b, db)][inc] += 1
                inc_sd[key(t, db)][inc] += 1
                inc_zhd[key(z, b, db)][inc] += 1
                inc_hd[key(b, db)][inc] += 1
                pairs += 1

    # Train artifact: stops in order, modal schedule, delays aligned to stops (None = no record)
    compiled_trains = {}
    for train, entry in train_runs.items():
        order = sorted(train_order[train], key=lambda s: train_order[train][s])
        sched = [train_sched[train][s].most_common(1)[0][0] for s in order]
        compiled_trains[train] = {
            "stations": order,
            "sch_arr_min": [a for a, _ in sched],
            "sch_dep_min": [d for _, d in sched],
            "runs": {date: [by_station.get(s) for s in order]
                     for date, by_station in sorted(entry["runs"].items())},
        }

    meta = {"artifact_version": ARTIFACT_VERSION, "min_n": min_n,
            "source": "data/processed/delay_observations.csv",
            "horizon_buckets": [horizon_bucket(lo) for lo, _ in HORIZON_BUCKETS],
            "delay_buckets": [delay_bucket(lo) for lo, _ in DELAY_BUCKETS],
            "quantile_method": "nearest rank", "delay_unit": "minutes"}

    def table(counters: dict) -> dict:
        return {k: summary(Histogram.from_counter(c)) for k, c in sorted(counters.items())}

    def hist_table(counters: dict) -> dict:
        return {k: Histogram.from_counter(c).to_json() for k, c in sorted(counters.items())}

    quantiles_art = {"meta": meta,
                     "train_station": table(delay_ts), "station": table(delay_st),
                     "zone": table(delay_zone), "all": summary(Histogram.from_counter(delay_all)),
                     "station_zone": dict(sorted(station_zone.items()))}
    increments_art = {"meta": meta,
                      "station_horizon": hist_table(inc_sh), "station": hist_table(inc_s),
                      "zone_horizon": hist_table(inc_zh), "all_horizon": hist_table(inc_h),
                      "station_horizon_delay": hist_table(inc_shd), "station_delay": hist_table(inc_sd),
                      "zone_horizon_delay": hist_table(inc_zhd), "all_horizon_delay": hist_table(inc_hd)}
    trains_art = {"meta": meta, "trains": dict(sorted(compiled_trains.items()))}

    out_dir.mkdir(parents=True, exist_ok=True)
    for name, obj in (("delay_quantiles.json", quantiles_art),
                      ("delay_increments.json", increments_art),
                      ("train_runs.json", trains_art)):
        (out_dir / name).write_text(json.dumps(obj, separators=(",", ":")), encoding="utf-8")

    return {"runs": runs, "rows_used": rows_used, "pairs": pairs,
            "trains": len(compiled_trains), "stations": len(delay_st), "zones": len(delay_zone),
            "train_station_keys": len(delay_ts), "station_horizon_keys": len(inc_sh),
            "station_horizon_delay_keys": len(inc_shd)}


# ---------------------------------------------------------------------------
# Lookup (used by the risk library)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DelayLookup:
    level: str | None      # None when no level reaches min_n
    key: str | None
    n: int
    quantiles: dict


@dataclass(frozen=True)
class IncrementLookup:
    level: str | None
    key: str | None
    n: int
    histogram: Histogram | None
    horizon_min: int | None
    tried: tuple            # (level, key, n) for every level considered, for the reasons list

    def p_exceed(self, slack_min: float) -> float | None:
        return self.histogram.share_greater_than(slack_min) if self.histogram else None


class DelayDistributions:
    """Reads the compiled artifacts and answers lookups with the fallback hierarchy."""

    def __init__(self, quantiles: dict, increments: dict, trains: dict, min_n: int | None = None):
        self.q = quantiles
        self.inc = increments
        self.trains = trains["trains"]
        self.min_n = min_n if min_n is not None else quantiles["meta"]["min_n"]
        self.station_zone = quantiles["station_zone"]
        self._hist_cache: dict[tuple, Histogram] = {}

    @classmethod
    def load(cls, compiled_dir: Path, min_n: int | None = None) -> "DelayDistributions":
        def read(name):
            return json.loads((compiled_dir / name).read_text(encoding="utf-8"))
        return cls(read("delay_quantiles.json"), read("delay_increments.json"),
                   read("train_runs.json"), min_n)

    # -- delay at a stop -----------------------------------------------------

    def delay_quantiles(self, train: str, station: str) -> DelayLookup:
        zone = self.station_zone.get(station)
        for level, k in (("train_station", key(train, station)), ("station", station), ("zone", zone)):
            s = self.q[level].get(k) if k else None
            if s and s["n"] >= self.min_n:
                return DelayLookup(level, k, s["n"], {q: v for q, v in s.items() if q != "n"})
        s = self.q["all"]
        if s["n"] >= self.min_n:
            return DelayLookup("all", "all", s["n"], {q: v for q, v in s.items() if q != "n"})
        return DelayLookup(None, None, 0, {})

    # -- increment S -> T ----------------------------------------------------

    def scheduled_horizon(self, train: str, from_station: str, to_station: str) -> int | None:
        t = self.trains.get(train)
        if not t or from_station not in t["stations"] or to_station not in t["stations"]:
            return None
        i, j = t["stations"].index(from_station), t["stations"].index(to_station)
        if i >= j:
            return None
        return t["sch_arr_min"][j] - t["sch_dep_min"][i]

    def train_pair_increments(self, train: str, from_station: str, to_station: str,
                              from_delay_bucket: str | None = None) -> Histogram | None:
        """Exact S -> T increments of one train; optionally only runs whose delay at S is in a bucket."""
        t = self.trains.get(train)
        if not t or from_station not in t["stations"] or to_station not in t["stations"]:
            return None
        i, j = t["stations"].index(from_station), t["stations"].index(to_station)
        if i >= j:
            return None
        vals = [d[j] - d[i] for d in t["runs"].values()
                if d[i] is not None and d[j] is not None
                and (from_delay_bucket is None or delay_bucket(d[i]) == from_delay_bucket)]
        return Histogram.from_values(vals)

    def _hist(self, level: str, k: str) -> Histogram | None:
        ck = (level, k)
        if ck not in self._hist_cache:
            obj = self.inc.get(level, {}).get(k)
            if obj is None:
                return None
            self._hist_cache[ck] = Histogram.from_json(obj)
        return self._hist_cache[ck]

    def increment_distribution(self, train: str, from_station: str, to_station: str,
                               horizon_min: int | None = None,
                               delay_at_from: int | None = None) -> IncrementLookup:
        """Distribution of delay(to_station) - delay(from_station).

        horizon_min: scheduled minutes from from_station departure to to_station arrival.
        Taken from the train's own schedule when known; pass it for trains not in the data.
        delay_at_from: current delay at from_station in minutes. When given, delay-conditioned
        levels are tried first at each step (see the module docstring for the order).
        """
        if horizon_min is None:
            horizon_min = self.scheduled_horizon(train, from_station, to_station)
        zone = self.station_zone.get(to_station)
        hb = horizon_bucket(horizon_min) if horizon_min is not None else None
        db = delay_bucket(delay_at_from) if delay_at_from is not None else None
        pair_key = key(train, from_station, to_station)
        keys = {
            "train_pair_delay": key(pair_key, db) if db else None,
            "station_horizon_delay": key(to_station, hb, db) if hb and db else None,
            "train_pair": pair_key,
            "station_horizon": key(to_station, hb) if hb else None,
            "station_delay": key(to_station, db) if db else None,
            "station": to_station,
            "zone_horizon_delay": key(zone, hb, db) if zone and hb and db else None,
            "zone_horizon": key(zone, hb) if zone and hb else None,
            "all_horizon_delay": key(hb, db) if hb and db else None,
            "all_horizon": hb,
        }
        order = HIGH_DELAY_ORDER if db is not None and db not in LOW_DELAY_BUCKETS else LOW_DELAY_ORDER
        tried = []
        for level in order:
            k = keys[level]
            if k is None:
                continue
            if level == "train_pair_delay":
                hist = self.train_pair_increments(train, from_station, to_station, db)
            elif level == "train_pair":
                hist = self.train_pair_increments(train, from_station, to_station)
            else:
                hist = self._hist(level, k)
            n = hist.n if hist else 0
            tried.append((level, k, n))
            if hist and n >= self.min_n:
                return IncrementLookup(level, k, n, hist, horizon_min, tuple(tried))
        return IncrementLookup(None, None, 0, None, horizon_min, tuple(tried))
