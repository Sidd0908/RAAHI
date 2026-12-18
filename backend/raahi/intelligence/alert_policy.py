"""Alert policy (Person 1, Phase 3): when to message the passenger, and what to say.

``decide_alert`` is a pure function. It takes the trip's latest RiskAssessment, the alert
state stored on the trip, the recovery plan and "now", and returns an AlertDecision plus
the new alert state. It reads no clock, sends nothing and touches no AWS service, so the
whole policy is unit-tested without AWS (backend/tests/intelligence/test_alert_policy.py).
The evaluator does the sending and the conditional state write.

Rules (roadmap v3 section 2.4, details and tuning notes in docs/ALERT_POLICY.md):
    1 Escalate only: send when the level is higher than the last level alerted.
    2 Cooldown: no second message within ``cooldown_min`` unless the level rose.
    3 Lead time: decision deadline closer than ``lead_time_min`` and the level is not
      GREEN: send now at the current level (ignores cooldown), once, with the time left.
    4 Silent feed: no status, or status older than 60 min, and the transfer is within
      ``silent_notice_window_min``: one notice. Re-armed when the feed is live again.
    5 All clear: GREEN on fresh or aging data for ``all_clear_greens`` evaluations in a row
      after an earlier alert: one all-clear, then the state is reset.
    6 Idempotency: every state write carries ``version``; the evaluator writes it with a
      conditional check, so two runs on the same state cannot both send.

Nothing is invented: when no next service or deadline is known the message says so.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Iterable

from raahi.intelligence.config import DEFAULT_ALERT_CONFIG, AlertConfig
from raahi.intelligence.risk import RiskAssessment, Transfer, minutes_between, to_datetime

LEVELS = ("GREEN", "YELLOW", "ORANGE", "RED")
LEVEL_ORDER = {name: n for n, name in enumerate(LEVELS)}

HEADLINES = {
    "YELLOW": "Connection may be tight.",
    "ORANGE": "Connection is at risk. Look at the next services below.",
    "RED": "Connection likely missed. Switch now.",
}
DISCLAIMER = ("RAAHI is decision support only: it does not book tickets or confirm seats. "
              "Check NTES or the station before acting.")


# ---------------------------------------------------------------------------
# State and outputs
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AlertState:
    """Stored on the trip as ``alert_state`` (see trip_store)."""
    last_level: str = "GREEN"          # highest level alerted since the last reset
    last_alert_at: str | None = None
    last_evaluated_at: str | None = None
    consecutive_green: int = 0
    version: int = 0
    alerted: bool = False              # any alert sent since the last reset (all-clear needs one)
    silent_notice_sent: bool = False
    deadline_notice_sent: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> "AlertState":
        if not d:
            return cls()
        known = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**known)


@dataclass(frozen=True)
class RecoveryPlan:
    """Next services from the transfer station and the decision deadline for this evaluation."""
    next_services: tuple[dict, ...] = ()
    decision_deadline: str | None = None
    note: str = ""                     # why services or deadline are missing, when they are


@dataclass
class AlertDecision:
    trip_id: str
    level: str
    send: bool
    reason: str
    message: str
    next_services: list[dict] = field(default_factory=list)
    decision_deadline: str | None = None
    dedupe_key: str = ""
    kind: str | None = None            # escalation, deadline, silent_feed, all_clear (None: no send)
    subject: str = ""
    is_simulated: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# Recovery plan from stored candidates
# ---------------------------------------------------------------------------

def expected_arrival(transfer: Transfer, assessment: dict) -> datetime:
    """Scheduled arrival at T plus the median predicted arrival delay, or the reported delay
    when no history was available."""
    sched = to_datetime(transfer.scheduled_arrival)
    arr_q = (assessment.get("quantiles") or {}).get("arrival_delay_min") or {}
    if "p50" in arr_q:
        return sched + timedelta(minutes=float(arr_q["p50"]))
    a = assessment.get("assumptions") or {}
    return sched + timedelta(minutes=float(a.get("reported_delay_min", 0))
                             + float(a.get("scenario_extra_delay_min", 0)))


def plan_recovery(candidates: Iterable[dict] | None, arrival: datetime, min_buffer_min: int,
                  limit: int = 2) -> RecoveryPlan:
    """First ``limit`` stored onward services leaving at least ``min_buffer_min`` after the
    expected arrival. Deadline = first one's departure minus the minimum buffer (the same rule
    as raahi.journey.recovery.calculate_decision_deadline)."""
    if candidates is None:
        return RecoveryPlan(note="next services unavailable: no onward schedule stored for this trip")
    earliest = arrival + timedelta(minutes=min_buffer_min)
    ordered = sorted((c for c in candidates if to_datetime(c["departure"]) >= earliest),
                     key=lambda c: (to_datetime(c["departure"]), str(c["train_number"])))
    # Trains with identical departure and arrival times share one slot. The timetable has no running
    # days, and such pairs are usually different-day services on the same path (e.g. weekly 19408
    # and 20940 via Bareilly), so listing both as two options would offer one slot twice.
    ok: list[dict] = []
    for c in ordered:
        twin = next((s for s in ok if to_datetime(s["departure"]) == to_datetime(c["departure"])
                     and str(s.get("arrival")) == str(c.get("arrival"))), None)
        if twin is not None:
            twin["same_times_as"] = [*twin.get("same_times_as", []), c["train_number"]]
        elif len(ok) < limit:
            ok.append(dict(c))
    if not ok:
        return RecoveryPlan(note="no onward service found in the stored schedule after the expected arrival")
    deadline = to_datetime(ok[0]["departure"]) - timedelta(minutes=min_buffer_min)
    return RecoveryPlan(next_services=tuple(ok), decision_deadline=deadline.isoformat())


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------

def decide_alert(trip_id: str, assessment: RiskAssessment | dict, state: AlertState, now: datetime | str,
                 transfer: Transfer, recovery: RecoveryPlan,
                 cfg: AlertConfig = DEFAULT_ALERT_CONFIG) -> tuple[AlertDecision, AlertState]:
    """Decide whether to send, and the state to store afterwards (version + 1)."""
    a = assessment.to_dict() if isinstance(assessment, RiskAssessment) else assessment
    now = to_datetime(now)
    level = a["risk_label"]
    cur, last = LEVEL_ORDER[level], LEVEL_ORDER.get(state.last_level, 0)
    # A GREEN reading only counts toward the all-clear when the data behind it is current: GREEN on
    # stale or silent data is "unknown", not "safe".
    trusted = a.get("staleness_state") in ("fresh", "aging")
    greens = state.consecutive_green + 1 if level == "GREEN" and trusted else 0
    silent = a.get("staleness_state") == "silent"

    since = minutes_between(now, to_datetime(state.last_alert_at)) if state.last_alert_at else None
    cooling = since is not None and since < cfg.cooldown_min
    cool_left = cfg.cooldown_min - since if cooling else 0
    left = (minutes_between(to_datetime(recovery.decision_deadline), now)
            if recovery.decision_deadline else None)
    to_transfer = minutes_between(to_datetime(transfer.scheduled_arrival), now)
    before_departure = minutes_between(to_datetime(transfer.scheduled_departure), now) > 0

    kind: str | None = None
    if cur > last:
        kind = "escalation"
        reason = f"level rose from {state.last_level} to {level}"
        if cooling:
            reason += f" (inside the {cfg.cooldown_min:g} min cooldown; escalation overrides it)"
    elif (level != "GREEN" and left is not None and 0 <= left < cfg.lead_time_min
          and not state.deadline_notice_sent):
        kind = "deadline"
        reason = f"decision deadline in {left:.0f} min (under the {cfg.lead_time_min:g} min lead time)"
    elif (silent and not state.silent_notice_sent and before_departure
          and to_transfer <= cfg.silent_notice_window_min):
        if cooling:
            reason = f"silent-feed notice held by cooldown, {cool_left:.0f} min left"
        else:
            kind = "silent_feed"
            reason = f"feed silent and transfer in {max(to_transfer, 0):.0f} min"
    elif level == "GREEN" and trusted and state.alerted and greens >= cfg.all_clear_greens:
        if cooling:
            reason = f"all-clear held by cooldown, {cool_left:.0f} min left"
        else:
            kind = "all_clear"
            reason = f"GREEN for {greens} evaluations after an earlier alert"
    elif cur < last:
        reason = f"level {level} is below the last alert ({state.last_level}); alerts only escalate"
    elif cur == last and cur > 0:
        reason = f"level unchanged since the last alert ({level})"
    else:
        reason = "GREEN, no alert" + (f" ({greens} in a row)" if state.alerted else "")

    new = replace(state, last_evaluated_at=now.isoformat(), consecutive_green=greens,
                  version=state.version + 1)
    if not silent and state.silent_notice_sent:
        new = replace(new, silent_notice_sent=False)          # feed is back: re-arm the notice
    if kind == "escalation":
        new = replace(new, last_level=level, last_alert_at=now.isoformat(), alerted=True,
                      deadline_notice_sent=state.deadline_notice_sent or
                      (left is not None and 0 <= left < cfg.lead_time_min))
    elif kind == "deadline":
        new = replace(new, last_alert_at=now.isoformat(), alerted=True, deadline_notice_sent=True)
    elif kind == "silent_feed":
        new = replace(new, last_alert_at=now.isoformat(), alerted=True, silent_notice_sent=True)
    elif kind == "all_clear":
        new = AlertState(last_level="GREEN", last_alert_at=now.isoformat(), last_evaluated_at=now.isoformat(),
                         consecutive_green=0, version=state.version + 1)

    simulated = bool(a.get("is_simulated"))
    subject, message = ("", "")
    if kind:
        subject, message = build_message(kind, a, transfer, recovery, now, left, simulated)
    decision = AlertDecision(
        trip_id=trip_id, level=level, send=kind is not None, reason=reason, message=message,
        next_services=list(recovery.next_services), decision_deadline=recovery.decision_deadline,
        dedupe_key=f"{trip_id}#{kind or 'none'}#{level}#v{new.version}", kind=kind, subject=subject,
        is_simulated=simulated)
    return decision, new


# ---------------------------------------------------------------------------
# Message text (roadmap 2.5)
# ---------------------------------------------------------------------------

def _hm(value: str | datetime) -> str:
    return to_datetime(value).strftime("%d %b %H:%M")


def _pct(p: float | None) -> str:
    return f"{round(p * 100):d}%"


def _service_text(s: dict) -> str:
    text = f"{s['train_number']} dep {_hm(s['departure'])} arr {_hm(s['arrival'])}"
    twins = s.get("same_times_as") or []
    if twins:
        text += (f" (or {' / '.join(twins)}, same times on a different running day; "
                 f"check which runs on your date)")
    return text


def build_message(kind: str, a: dict, transfer: Transfer, recovery: RecoveryPlan, now: datetime,
                  left: float | None, simulated: bool) -> tuple[str, str]:
    level = a["risk_label"]
    T, A, B = transfer.station_code, transfer.arriving_train, transfer.departing_train
    tag = "[SIMULATED] " if simulated else ""
    if kind == "silent_feed":
        subject = f"{tag}RAAHI: updates for train {A} have stopped"
        head = (f"Updates for train {A} have stopped, so the risk may be higher than shown. "
                f"Current level {level}.")
    elif kind == "all_clear":
        subject = f"{tag}RAAHI all clear: {A} to {B} at {T}"
        head = "All clear: your connection looks safe again."
    else:
        subject = f"{tag}RAAHI {level}: {A} to {B} at {T}"
        head = HEADLINES[level]
        if kind == "deadline" and left is not None:
            head = f"Decide in {left:.0f} min. " + head

    sched_arr = to_datetime(transfer.scheduled_arrival)
    arrives = f"Train {A} arrives {T} {_hm(sched_arr)} (scheduled)"
    if a.get("data_age_min") is not None:            # only from a real status report, never invented
        exp = expected_arrival(transfer, a)
        late = round(minutes_between(exp, sched_arr))
        if late >= 1:
            arrives += f", expected about {_hm(exp)} ({late} min late)"
    lines = [tag + head, f"{arrives}; train {B} leaves {_hm(transfer.scheduled_departure)}."]
    if a.get("fallback_level") == "reported_at_transfer":
        lines.append(f"Train {A} has already reported at {T}; the miss chance is {_pct(a['p_miss_typ'])} typical / "
                     f"{_pct(a['p_miss_pess'])} pessimistic, from the connection time alone.")
    elif a.get("p_miss_pess") is not None:
        lines.append(f"Miss chance {_pct(a['p_miss_typ'])} typical / {_pct(a['p_miss_pess'])} pessimistic "
                     f"(N={a.get('sample_count_n')}, {a.get('fallback_level')}).")
    else:
        lines.append(f"P(miss) unavailable, based on slack only (pessimistic slack "
                     f"{a.get('slack_pess_min')} min).")
    conf = (a.get("confidence") or {}).get("text")
    if conf and a.get("fallback_level") != "reported_at_transfer":
        lines.append(f"Confidence: {conf}")
    src = (a.get("assumptions") or {}).get("status_source", "none")
    if a.get("data_age_min") is None:
        lines.append("Data: no status received for this train (silent).")
    else:
        lines.append(f"Data: {a['data_age_min']:.0f} min old ({a.get('staleness_state')}), source {src}.")
    if kind != "all_clear":
        if recovery.next_services:
            lines.append("Next from " + T + ": " + "; ".join(
                _service_text(s) for s in recovery.next_services) + ".")
        else:
            lines.append(f"Next services: none found ({recovery.note}).")
        if recovery.decision_deadline:
            tail = f" ({left:.0f} min left)" if left is not None and left >= 0 else ""
            lines.append(f"Decide by {_hm(recovery.decision_deadline)}{tail}.")
        else:
            lines.append("Decision deadline unavailable: no onward service to switch to.")
    asm = a.get("assumptions") or {}
    bp = asm.get("buffer_profile") or {}
    lines.append(f"Assumes {bp.get('min')}/{bp.get('typical')}/{bp.get('max')} min to change trains, "
                 f"staleness penalty {asm.get('staleness_penalty_min', 0)} min.")
    lines.append(DISCLAIMER)
    return subject, "\n".join(lines)


def level_rank(level: str) -> int:
    return LEVEL_ORDER[level]


__all__: list[Any] = ["AlertState", "AlertDecision", "RecoveryPlan", "decide_alert", "plan_recovery",
                      "expected_arrival", "build_message", "LEVELS"]
