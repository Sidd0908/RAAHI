"""Transfer risk: assess_transfer() returns a RiskAssessment (roadmap v3, section 2).

Pure function: no I/O, no clock. `now` is always passed in so tests are deterministic.

Definitions (all minutes):
    d           reported delay of train A at its last reported station S
    age         now - reported_at
    p           staleness penalty = lambda * max(0, age - grace), capped
    margin      departure of B - (scheduled arrival of A at T + d)
                = how much extra delay A can still pick up between S and T
    increment   delay(T) - delay(S), from the historical distribution (with fallback)

    raw_slack_typ  = margin - typical buffer
    raw_slack_pess = margin - maximum buffer - p
    P(miss)        = share of historical increments greater than the raw slack
    slack_typ_min / slack_pess_min (reported) = raw slack - median increment
                   i.e. the expected spare time once the usual change in delay is applied

When S is T itself (or a station after T), there is no increment left: the miss is decided
by the raw slack alone (P(miss) is 0 or 1) and N is not applicable.

Train B's own delay is ignored, which is the conservative choice (roadmap 2.2).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime

from raahi.intelligence.config import DEFAULT_RISK_CONFIG, BufferProfile, RiskConfig
from raahi.intelligence.distributions import DelayDistributions, IncrementLookup, delay_bucket

LEVELS = ("GREEN", "YELLOW", "ORANGE", "RED")


# ---------------------------------------------------------------------------
# Inputs and output
# ---------------------------------------------------------------------------

def to_datetime(value: datetime | str) -> datetime:
    """Accept a timezone-aware datetime or an ISO 8601 string with an offset."""
    dt = datetime.fromisoformat(value) if isinstance(value, str) else value
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp must carry a UTC offset (e.g. +05:30): {value!r}")
    return dt


def minutes_between(later: datetime, earlier: datetime) -> float:
    return (later - earlier).total_seconds() / 60


@dataclass(frozen=True)
class Transfer:
    transfer_id: str
    station_code: str                 # transfer station T
    arriving_train: str               # train A
    departing_train: str              # train B
    scheduled_arrival: datetime | str     # A at T
    scheduled_departure: datetime | str   # B from T
    buffer_profile: BufferProfile


@dataclass(frozen=True)
class StatusEvent:
    series_key: str                   # "<train_no>#<travel_date>"
    delay_min: int
    last_station: str
    reported_at: datetime | str
    received_at: datetime | str | None = None
    source: str = "live"              # live, simulated or static

    @property
    def train(self) -> str:
        return self.series_key.split("#", 1)[0]


@dataclass
class RiskAssessment:
    transfer_id: str
    data_age_min: float | None
    staleness_state: str              # fresh, aging, stale, silent
    slack_typ_min: float | None
    slack_pess_min: float | None
    p_miss_typ: float | None
    p_miss_pess: float | None
    sample_count_n: int | None
    quantiles: dict
    fallback_level: str | None
    risk_label: str                   # GREEN, YELLOW, ORANGE, RED
    reasons: list[str] = field(default_factory=list)
    assumptions: dict = field(default_factory=dict)
    scenario_applied: bool = False
    is_simulated: bool = False
    data_timestamp: str | None = None
    confidence: dict = field(default_factory=dict)   # {label, text}; filled from N and fallback level

    def __post_init__(self) -> None:
        if not self.confidence:
            self.confidence = confidence_label(self.fallback_level, self.sample_count_n)

    def to_dict(self) -> dict:
        return asdict(self)


# How much history stands behind P(miss), in plain words for the UI and the alerts. The cut-offs are
# product choices (assumption), not findings: one month of data gives at most about 30 runs per train.
CONFIDENCE_STRONG_N = 20


def confidence_label(fallback_level: str | None, n: int | None) -> dict:
    """Plain-language confidence from the history level used and its sample size N."""
    if fallback_level == "reported_at_transfer":
        return {"label": "not_needed",
                "text": "The train has already reached the change station, so no history is needed."}
    if not fallback_level or not n:
        return {"label": "none",
                "text": "Not enough past trips to give a miss chance; based on the time gap only."}
    if fallback_level.startswith("train_pair"):
        if n >= CONFIDENCE_STRONG_N:
            return {"label": "strong", "text": f"Based on {n} past runs of this train on this stretch (Sep 2024)."}
        return {"label": "moderate", "text": f"Based on {n} past runs of this train on this stretch (Sep 2024); "
                                              "a small sample."}
    if fallback_level.startswith("station"):
        return {"label": "moderate", "text": f"Based on {n} past trips of other trains into this station "
                                              "(Sep 2024); this train has too few runs of its own."}
    return {"label": "limited", "text": f"Limited history for this route: based on {n} past trips across a wider "
                                         "area (Sep 2024), not this station."}


# ---------------------------------------------------------------------------
# Building blocks
# ---------------------------------------------------------------------------

def staleness_state(age_min: float | None, cfg: RiskConfig = DEFAULT_RISK_CONFIG) -> str:
    if age_min is None or age_min > cfg.silent_after_min:
        return "silent"
    if age_min <= cfg.fresh_max_min:
        return "fresh"
    if age_min <= cfg.aging_max_min:
        return "aging"
    return "stale"


def staleness_penalty(age_min: float | None, cfg: RiskConfig = DEFAULT_RISK_CONFIG) -> float:
    if age_min is None:
        return cfg.staleness_cap_min
    return min(cfg.staleness_cap_min, cfg.staleness_lambda * max(0.0, age_min - cfg.staleness_grace_min))


def classify(p_pess: float | None, p_typ: float | None, slack_typ: float | None,
             slack_pess_raw: float, state: str, cfg: RiskConfig = DEFAULT_RISK_CONFIG) -> tuple[str, list[str]]:
    """Risk level and the rule(s) that set it (roadmap 2.3, including degraded mode)."""
    if p_pess is None:
        if slack_pess_raw < cfg.degraded_red_slack:
            level = "RED"
        elif slack_pess_raw < cfg.degraded_orange_slack:
            level = "ORANGE"
        elif slack_pess_raw < cfg.degraded_yellow_slack:
            level = "YELLOW"
        else:
            level = "GREEN"
        return level, [f"P(miss) unavailable, based on slack only: pessimistic slack "
                       f"{slack_pess_raw:.0f} min gives {level}."]

    why = []
    if p_pess >= cfg.red_p_pess:
        why.append(f"pessimistic P(miss) {p_pess:.0%} is at least {cfg.red_p_pess:.0%}")
    if slack_typ is not None and slack_typ < 0:
        why.append(f"typical slack is negative ({slack_typ:.0f} min)")
    if why:
        return "RED", why
    if p_pess >= cfg.orange_p_pess:
        why.append(f"pessimistic P(miss) {p_pess:.0%} is at least {cfg.orange_p_pess:.0%}")
    if p_typ is not None and p_typ >= cfg.orange_p_typ:
        why.append(f"typical P(miss) {p_typ:.0%} is at least {cfg.orange_p_typ:.0%}")
    if why:
        return "ORANGE", why
    if p_pess >= cfg.yellow_p_pess:
        why.append(f"pessimistic P(miss) {p_pess:.0%} is at least {cfg.yellow_p_pess:.0%}")
        if state in ("stale", "silent"):
            why.append(f"status data is {state}")
        return "YELLOW", why
    return "GREEN", [f"pessimistic P(miss) {p_pess:.0%} is under {cfg.yellow_p_pess:.0%}"]


# ---------------------------------------------------------------------------
# assess_transfer
# ---------------------------------------------------------------------------

def assess_transfer(transfer: Transfer, status: StatusEvent | None, now: datetime | str,
                    distributions: DelayDistributions, cfg: RiskConfig = DEFAULT_RISK_CONFIG,
                    is_simulated: bool | None = None, scenario_extra_delay_min: float = 0) -> RiskAssessment:
    """Risk that the passenger misses train B at T, from the latest status of train A.

    scenario_extra_delay_min: optional what-if delay added to A's expected arrival (e.g. the
    Fog Scenario). It is an assumption, never a learned effect, and is labelled as such.
    """
    now = to_datetime(now)
    sched_arr = to_datetime(transfer.scheduled_arrival)
    sched_dep = to_datetime(transfer.scheduled_departure)
    buf = transfer.buffer_profile
    T, A = transfer.station_code, transfer.arriving_train
    reasons: list[str] = []
    assumptions: dict = {
        "buffer_profile": buf.as_dict(),
        "staleness_lambda": cfg.staleness_lambda,
        "staleness_grace_min": cfg.staleness_grace_min,
        "staleness_cap_min": cfg.staleness_cap_min,
        "p_miss_method": "share of historical delay increments (last reported station to T) above the slack, "
                         "conditioned on the current delay bucket where the sample allows",
        "departing_train_delay": "ignored (conservative)",
        "delay_zero_means": "0 to 1 minute late, or early (source data)",
    }

    # --- status -----------------------------------------------------------
    if status is not None and status.train != A:
        reasons.append(f"Status event is for train {status.train}, not {A}; ignored.")
        status = None

    if status is None:
        age = None
        d = 0
        origin = distributions.trains.get(A, {}).get("stations", [None])[0]
        last_station = origin
        source = "none"
        data_ts = None
        reasons.append("No status for the arriving train: delay assumed 0 at its origin, with the full "
                       "staleness penalty.")
        assumptions["delay_assumed"] = "0 at origin (no status)"
    else:
        reported_at = to_datetime(status.reported_at)
        age = minutes_between(now, reported_at)
        if age < 0:
            reasons.append(f"Status is timestamped {-age:.0f} min in the future; data age set to 0.")
            age = 0.0
        d = status.delay_min
        last_station = status.last_station
        source = status.source
        data_ts = reported_at.isoformat()

    state = staleness_state(age, cfg)
    p = staleness_penalty(age, cfg)
    simulated = is_simulated if is_simulated is not None else source == "simulated"
    assumptions.update({"reported_delay_min": d, "last_station": last_station, "status_source": source,
                        "staleness_penalty_min": round(p, 1)})
    if age is not None:
        reasons.append(f"Train {A} reported {d} min late at {last_station}, {age:.0f} min ago ({state}, "
                       f"source {source}).")
    if p > 0:
        reasons.append(f"Staleness penalty of {p:.1f} min added to the pessimistic case.")

    scenario_applied = scenario_extra_delay_min != 0
    if scenario_applied:
        assumptions["scenario_extra_delay_min"] = scenario_extra_delay_min
        reasons.append(f"Scenario adds {scenario_extra_delay_min:g} min to the expected arrival (assumption, "
                       "not a learned effect).")

    # --- slack ------------------------------------------------------------
    margin = minutes_between(sched_dep, sched_arr) - d - scenario_extra_delay_min
    raw_typ = margin - buf.typical
    raw_pess = margin - buf.maximum - p

    # --- increment distribution -------------------------------------------
    look: IncrementLookup | None = None
    if last_station is not None and last_station != T and _is_before(distributions, A, last_station, T):
        look = distributions.increment_distribution(A, last_station, T, delay_at_from=d)
    elif last_station == T or _is_after(distributions, A, last_station, T):
        # Already at (or past) T: no further change in delay to predict.
        p_typ = 1.0 if raw_typ < 0 else 0.0
        p_pess = 1.0 if raw_pess < 0 else 0.0
        reasons.append(f"Last report is at or after {T}; the remaining risk is only the buffer.")
        level, why = classify(p_pess, p_typ, raw_typ, raw_pess, state, cfg)
        reasons.extend(_level_reason(level, why))
        return RiskAssessment(
            transfer_id=transfer.transfer_id, data_age_min=_r(age), staleness_state=state,
            slack_typ_min=_r(raw_typ), slack_pess_min=_r(raw_pess), p_miss_typ=p_typ, p_miss_pess=p_pess,
            sample_count_n=None, quantiles={}, fallback_level="reported_at_transfer", risk_label=level,
            reasons=reasons, assumptions=assumptions, scenario_applied=scenario_applied,
            is_simulated=simulated, data_timestamp=data_ts)
    else:
        # Unknown order (train or station not in the data): pooled levels into T, horizon unknown.
        look = distributions.increment_distribution(A, last_station or "", T, delay_at_from=d)
        reasons.append(f"Stop order of {last_station or 'the last report'} and {T} on train {A} is not in the data; "
                       "pooled history into the transfer station is used.")

    if look.level is None:
        level, why = classify(None, None, None, raw_pess, state, cfg)
        reasons.extend(why)
        assumptions["fallback_tried"] = [list(t) for t in look.tried]
        return RiskAssessment(
            transfer_id=transfer.transfer_id, data_age_min=_r(age), staleness_state=state,
            slack_typ_min=_r(raw_typ), slack_pess_min=_r(raw_pess), p_miss_typ=None, p_miss_pess=None,
            sample_count_n=0, quantiles={}, fallback_level=None, risk_label=level,
            reasons=reasons, assumptions=assumptions, scenario_applied=scenario_applied,
            is_simulated=simulated, data_timestamp=data_ts)

    hist = look.histogram
    q = hist.quantiles((0.5, 0.8, 0.9))
    p_typ = hist.share_greater_than(raw_typ)
    p_pess = hist.share_greater_than(raw_pess)
    slack_typ = raw_typ - q["p50"]
    slack_pess = raw_pess - q["p50"]
    assumptions["fallback_level"] = look.level
    assumptions["fallback_key"] = look.key
    assumptions["horizon_min"] = look.horizon_min
    reasons.append(f"History: {look.n} observations at level {look.level} ({look.key}); median change in delay "
                   f"to {T} is {q['p50']:+d} min, P90 {q['p90']:+d} min.")
    if look.level.endswith("_delay"):
        reasons.append(f"History limited to trains that were {delay_bucket(d)} min late at the earlier "
                       "station, because the change in delay depends on how late a train already is.")
    if not look.level.startswith("train_pair"):
        reasons.append(f"Fewer than {distributions.min_n} matching runs of train {A} cover {last_station} to {T}, "
                       f"so pooled history was used.")
    level, why = classify(p_pess, p_typ, slack_typ, raw_pess, state, cfg)
    reasons.extend(_level_reason(level, why))

    return RiskAssessment(
        transfer_id=transfer.transfer_id, data_age_min=_r(age), staleness_state=state,
        slack_typ_min=_r(slack_typ), slack_pess_min=_r(slack_pess),
        p_miss_typ=round(p_typ, 4), p_miss_pess=round(p_pess, 4),
        sample_count_n=look.n,
        quantiles={"increment_min": q,
                   "arrival_delay_min": {k: d + scenario_extra_delay_min + v for k, v in q.items()}},
        fallback_level=look.level, risk_label=level, reasons=reasons, assumptions=assumptions,
        scenario_applied=scenario_applied, is_simulated=simulated, data_timestamp=data_ts)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _positions(dist: DelayDistributions, train: str, a: str | None, b: str):
    t = dist.trains.get(train)
    if not t or a is None or a not in t["stations"] or b not in t["stations"]:
        return None
    return t["stations"].index(a), t["stations"].index(b)


def _is_before(dist, train, a, b) -> bool:
    pos = _positions(dist, train, a, b)
    return pos is not None and pos[0] < pos[1]


def _is_after(dist, train, a, b) -> bool:
    pos = _positions(dist, train, a, b)
    return pos is not None and pos[0] > pos[1]


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 1)


def _level_reason(level: str, why: list[str]) -> list[str]:
    return [f"{level}: " + "; ".join(why) + "."]
