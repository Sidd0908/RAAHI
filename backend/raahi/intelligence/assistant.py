"""Ask RAAHI: the in-app helper (docs/ASSISTANT.md).

Rule-based on purpose: Amazon Bedrock is not enabled on the project's AWS account (checked 18 and
19 Dec 2026, "Operation not allowed"), and a helper that can never invent a delay, a train or a time
is the safer first version anyway. A language model may later reword these answers; it must never
replace the facts.

How it works:
  1. ``gather_facts`` reads ONE trip, the one named by ``trip_id``, from the tables (read only) and
     recomputes its risk with the alert loop's own code: latest status of the right source,
     ``assess_transfer``, the alerts' backup-train rule, and the alert history. Any trip works:
     live or simulated, with or without a status report.
  2. ``answer`` matches the question to one intent by keywords (English plus common Hindi and
     Hinglish words), resolves short follow-ups ("why?", "and the next one?") against the previous
     answer's topic sent back by the client, and fills plain-language templates with those facts.

The question is data, never instructions: it is only matched against keyword lists and a number
pattern (for what-ifs); it is never echoed back, executed or used to choose which facts are read.
Whether the trip uses simulated positions is returned once per answer (``is_simulated`` and
``notice``); the chat panel shows it as one banner, not on every line.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from .alert_policy import expected_arrival, plan_recovery
from .config import DEFAULT_RISK_CONFIG
from .risk import Transfer, assess_transfer, to_datetime
from .trip_store import IST, StoredTrip, TripStore

MAX_QUESTION_CHARS = 500
MAX_WHAT_IF_MIN = 720              # same cap as POST /api/risk
BACKUPS_SHOWN = 2                  # first answer; "and the next one?" shows the rest
BACKUPS_KEPT = 4
TRIP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SIM_NOTICE = "Simulated train positions (demo), not live data."
WHAT_IF_NOTICE = "What-if scenario, not a prediction."


class AssistantRequestError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------------------
# Understanding the question
# ---------------------------------------------------------------------------

# Checked in this order, first match wins. ASCII keywords match whole words or phrases on
# lower-cased text; Devanagari keywords match as substrings.
INTENTS: list[tuple[str, tuple[str, ...]]] = [
    ("summary", ("summary", "summarise", "summarize", "overview", "sum up", "my trip", "trip details",
                 "everything", "full picture", "sab batao", "saransh", "सारांश")),
    ("deadline", ("decide by", "deadline", "when should i decide", "when do i decide", "when do i need to decide",
                  "when should i leave", "when do i have to", "by when", "how long do i have", "last moment",
                  "kab tak", "kab decide", "कब तक")),
    ("recommend", ("which train", "which one", "best", "recommend", "suggest", "should i take", "should i switch",
                   "should i change train", "konsi", "kaunsi", "kaun si", "kon si", "कौन सी", "कौनसी")),
    ("backup", ("backup", "back up", "next train", "next trains", "alternative", "alternatives", "other train",
                "what should i do", "what do i do", "what can i do", "plan b", "if i miss", "option", "options",
                "dusri train", "doosri train", "agli train", "kya karu", "kya karun", "kya karoon",
                "विकल्प", "दूसरी ट्रेन", "अगली ट्रेन", "क्या करूं", "क्या करूँ")),
    ("buffer", ("enough time", "time to change", "change time", "transfer time", "buffer", "margin", "slack",
                "how much time", "spare time", "time between", "kitna time", "kitna samay", "कितना समय")),
    ("eta", ("eta", "when will it reach", "when will it arrive", "when will my train", "when does it reach",
             "arrive", "arrival", "reach", "pahunch", "pahuchegi", "pahunchegi", "पहुंचेगी", "पहुँचेगी")),
    ("worry", ("worry", "worried", "tension", "nervous", "scared", "panic", "chinta", "darr", "चिंता")),
    ("why", ("why", "reason", "how do you know", "how is it calculated", "explain", "kyun", "kyon", "kyu",
             "क्यों", "कारण")),
    ("data_age", ("stale", "old data", "how old", "last update", "last updated", "updated", "data age", "fresh",
                  "silent", "no update", "no updates", "purana", "kab update", "पुराना", "अपडेट")),
    ("simulated", ("simulated", "simulation", "simulator", "is this real", "real data", "live data", "fake", "demo",
                   "asli", "sach", "नकली", "असली")),
    ("alerts", ("alert", "alerts", "email", "emails", "notification", "notifications", "notify", "message me",
                "अलर्ट", "ईमेल")),
    ("status", ("where is", "where's", "how late", "is it late", "running late", "delay", "delayed", "status",
                "kahan", "kahaan", "kitna late", "kitni late", "late hai", "कहाँ", "कहां", "देरी", "लेट")),
    ("risk", ("miss", "missing", "make it", "catch", "safe", "risk", "risky", "chance", "chances", "connection",
              "will i", "am i ok", "on time", "pakad", "chhoot", "chhut", "chut", "milegi", "chhutegi", "khatra",
              "पकड़", "छूट", "मिलेगी", "खतरा")),
    ("help_whatif", ("what if", "what-if", "slider", "scenario", "agar")),
    ("help_mode_b", ("mode b", "find trains", "find routes", "find a route", "route", "routes", "plan a journey",
                     "search trains", "multi")),
    ("help_create", ("create", "add a trip", "add trip", "new trip", "track", "start", "how do i use", "how to use",
                     "get started", "kaise", "कैसे")),
    ("help_levels", ("green", "yellow", "orange", "red", "colour", "colours", "color", "colors", "level", "levels",
                     "badge", "confidence", "what does")),
    ("greeting", ("hi", "hello", "hey", "namaste", "namaskar", "good morning", "good evening", "thanks",
                  "thank you", "shukriya", "dhanyavad", "नमस्ते", "धन्यवाद")),
]
TRIP_INTENTS = {"summary", "deadline", "recommend", "backup", "backup_more", "buffer", "eta", "worry", "why",
                "data_age", "alerts", "status", "risk", "whatif"}
ALL_INTENTS = TRIP_INTENTS | {name for name, _ in INTENTS} | {"unknown"}

LEVEL_WORDS = {"green": "GREEN", "yellow": "YELLOW", "orange": "ORANGE", "red": "RED",
               "हरा": "GREEN", "पीला": "YELLOW", "नारंगी": "ORANGE", "लाल": "RED"}
MEANING_WORDS = ("mean", "means", "meaning", "what is", "what's", "matlab", "मतलब")

# "what if it gets 30 more minutes late", "agar 1 ghanta aur late ho", "suppose 45 min more"
WHAT_IF_CUE = ("what if", "what-if", "if it gets", "if it is", "if it's", "if the train", "suppose", "agar",
               "more late", "later", "aur late", "zyada late", "अगर")
NUMBER_UNIT = re.compile(r"(\d{1,4}(?:\.\d)?)\s*(?:more\s+|aur\s+|और\s+)?"
                         r"(min|mins|minute|minutes|hour|hours|hr|hrs|h|ghanta|ghante|घंटा|घंटे|मिनट)\b",
                         re.UNICODE)

# Short follow-ups that only make sense with the previous answer's topic.
FOLLOWUP_WORDS = ("more", "tell me more", "and", "then", "what about that", "what about it", "next", "next one",
                  "the next one", "another", "another one", "any other", "anything else", "go on", "continue",
                  "details", "explain more", "ok and", "aur", "aur batao", "phir", "uske baad", "aage",
                  "और", "फिर")
FOLLOW_NEXT = {"risk": "why", "summary": "why", "worry": "why", "why": "backup", "backup": "backup_more",
               "backup_more": "deadline", "recommend": "deadline", "deadline": "backup", "status": "eta",
               "eta": "buffer", "buffer": "why", "whatif": "backup", "data_age": "status", "alerts": "risk"}


def normalise(question: str) -> str:
    text = unicodedata.normalize("NFKC", question).lower()
    return re.sub(r"\s+", " ", text).strip()


def _has(text: str, kw: str) -> bool:
    if not kw.isascii():
        return kw in text
    return re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", text) is not None


def what_if_minutes(question: str) -> int | None:
    """Extra delay asked about in a what-if question, in minutes (capped), or None."""
    text = normalise(question)
    m = NUMBER_UNIT.search(text)
    if not m or not any(_has(text, c) for c in WHAT_IF_CUE):
        return None
    value, unit = float(m.group(1)), m.group(2)
    minutes = value * 60 if unit.startswith(("hour", "hr", "h", "ghant", "घंट")) else value
    return int(max(0, min(MAX_WHAT_IF_MIN, round(minutes))))


def asked_level(question: str) -> str | None:
    """The colour a "what does ORANGE mean" question asks about."""
    text = normalise(question)
    if not any(_has(text, w) for w in MEANING_WORDS):
        return None
    return next((lvl for w, lvl in LEVEL_WORDS.items() if _has(text, w)), None)


def match_intent(question: str, last_intent: str | None = None) -> str:
    text = normalise(question)
    if what_if_minutes(question) is not None:
        return "whatif"
    if asked_level(question):
        return "help_levels"
    for intent, words in INTENTS:
        if any(_has(text, w) for w in words):
            return intent
    if last_intent in FOLLOW_NEXT and len(text.split()) <= 6 and \
            any(_has(text, w) for w in FOLLOWUP_WORDS):
        return FOLLOW_NEXT[last_intent]
    return "unknown"


# ---------------------------------------------------------------------------
# Facts (read only)
# ---------------------------------------------------------------------------

@dataclass
class TripFacts:
    trip_id: str
    is_simulated: bool
    train_a: str
    train_a_name: str
    train_b: str
    train_b_name: str
    origin: str
    station: str
    station_name: str
    destination: str
    scheduled_arrival: str
    scheduled_departure: str
    buffer_min: int
    buffer_typical: int
    buffer_max: int
    status: dict | None               # delay_min, last_station, reported_at, source
    risk: dict | None                 # RiskAssessment.to_dict(), or None if it could not be computed
    risk_note: str = ""               # why risk is missing, or that it is the last stored check
    backups: list[dict] = field(default_factory=list)
    decision_deadline: str | None = None
    backup_note: str = ""
    alerts: list[dict] = field(default_factory=list)
    alerts_available: bool = True
    has_email: bool = False
    now: str = ""                     # the trip's clock: sim clock for a simulated trip, else wall time
    # kept for what-if questions; never sent to the client
    _transfer: Transfer | None = field(default=None, repr=False)
    _status_event: Any = field(default=None, repr=False)
    _distributions: Any = field(default=None, repr=False)
    _candidates: list[dict] | None = field(default=None, repr=False)

    @property
    def margin_min(self) -> int:
        return round((to_datetime(self.scheduled_departure) - to_datetime(self.scheduled_arrival)).total_seconds() / 60)


def gather_facts(store: TripStore, trip_id: str, distributions: Any, wall_now: datetime) -> TripFacts | None:
    """Everything the helper may say about the trip ``trip_id``, read from the tables and recomputed
    with the alert loop's own code. None for an unknown trip. Writes nothing."""
    item = store.get_trip(trip_id)
    if not item:
        return None
    trip = StoredTrip.from_item(item)
    it = trip.itinerary
    transfer = trip.transfer()
    now = to_datetime(trip.sim_clock) if trip.sim_clock else wall_now
    st = store.latest_status(trip.arriving_series_key(), now, source=trip.status_source)
    status = None if st is None else {"delay_min": st.delay_min, "last_station": st.last_station,
                                      "reported_at": str(st.reported_at), "source": st.source}
    risk, note = None, ""
    if distributions is not None:
        risk = assess_transfer(transfer, st, now, distributions).to_dict()
    elif item.get("latest_assessment", {}).get("S"):
        risk = json.loads(item["latest_assessment"]["S"])
        note = f"from the last check at {_hm(item.get('assessed_at', {}).get('S') or now)}"
    else:
        note = "the delay history isn't loaded"
    bp = transfer.buffer_profile
    facts = TripFacts(
        trip_id=trip.trip_id, is_simulated=trip.status_source == "simulated" or bool(risk and risk.get("is_simulated")),
        train_a=transfer.arriving_train, train_a_name=it["leg_a"].get("train_name", ""),
        train_b=transfer.departing_train, train_b_name=it["leg_b"].get("train_name", ""),
        origin=it["leg_a"].get("origin_name") or it["leg_a"].get("origin_station", ""),
        station=transfer.station_code, station_name=_place(it["transfer"].get("station_name"), transfer.station_code),
        destination=it["leg_b"].get("destination_name") or it["leg_b"].get("destination_station", ""),
        scheduled_arrival=str(transfer.scheduled_arrival), scheduled_departure=str(transfer.scheduled_departure),
        buffer_min=bp.minimum, buffer_typical=bp.typical, buffer_max=bp.maximum,
        status=status, risk=risk, risk_note=note, has_email=bool(trip.email), now=now.isoformat(),
        _transfer=transfer, _status_event=st, _distributions=distributions,
        _candidates=trip.recovery_candidates)
    if risk is not None:
        plan = plan_recovery(trip.recovery_candidates, expected_arrival(transfer, risk), bp.minimum,
                             limit=BACKUPS_KEPT)
        facts.backups, facts.decision_deadline, facts.backup_note = list(plan.next_services), plan.decision_deadline, plan.note
    else:
        facts.backup_note = "backup trains need the risk check, which isn't available right now"
    if store.alerts_table:
        facts.alerts = store.alert_history(trip_id, limit=5)
    else:
        facts.alerts_available = False
    return facts


def _place(name: str | None, code: str) -> str:
    """'Bareilly(nr)' -> 'Bareilly'. The timetable's '(nr)' only marks a railway zone."""
    return re.sub(r"\s*\((?:nr|er|wr|cr|sr|ncr|ner|nfr|ecr|ecor|ser|secr|swr|wcr|scr)\)$", "", name or "", flags=re.I) or code


# ---------------------------------------------------------------------------
# Wording helpers
# ---------------------------------------------------------------------------

def _hm(value: str | datetime) -> str:
    return to_datetime(value).astimezone(IST).strftime("%H:%M")


def _day_hm(value: str | datetime, ref: str | datetime | None = None) -> str:
    """'22:18', or '22:18 on 23 Dec' when it is a different day from ``ref``."""
    t = to_datetime(value).astimezone(IST)
    if ref is not None and to_datetime(ref).astimezone(IST).date() == t.date():
        return t.strftime("%H:%M")
    return t.strftime("%H:%M on %d %b").replace(" 0", " ")


def _pct(p: float) -> str:
    return f"{round(p * 100)}%"


def _chance_words(p: float) -> str:
    """Plain words for a miss chance (the bands are a wording choice, not model output)."""
    pct = round(p * 100)
    for limit, words in ((5, "very low"), (20, "low"), (40, "real"), (60, "high"), (95, "very high")):
        if pct < limit:
            return words
    return "almost certain"


def _mins(n: float) -> str:
    n = round(n)
    if abs(n) < 60:
        return f"{abs(n)} min"
    h, m = divmod(abs(n), 60)
    return f"{h} h {m} min" if m else f"{h} h"


def _ago(reported_at: str, now: datetime) -> str:
    minutes = max(0, round((now - to_datetime(reported_at)).total_seconds() / 60))
    return "just now" if minutes == 0 else f"{_mins(minutes)} ago"


def _train(number: str, name: str) -> str:
    return f"{number} {name}".strip()


def _arrival_quantiles(f: TripFacts, r: dict | None = None) -> dict:
    return ((r or f.risk or {}).get("quantiles") or {}).get("arrival_delay_min") or {}


HEADLINE = {
    "GREEN": "Good news: you should make your connection to {b} at {t}.",
    "YELLOW": "You should still make {b} at {t}, but it's worth keeping an eye on {a}.",
    "ORANGE": "Your connection to {b} at {t} is at risk, so keep a backup ready.",
    "RED": "You'll probably miss {b} at {t}. It's time to plan for a backup train.",
}
WORRY = {
    "GREEN": "No need to worry. ",
    "YELLOW": "Not really, but stay alert. ",
    "ORANGE": "A little, yes. ",
    "RED": "Yes, this one needs attention. ",
}
LEVEL_TEXT = {
    "GREEN": f"GREEN means you should make your connection: even in a cautious case the chance of missing it is "
             f"under {DEFAULT_RISK_CONFIG.yellow_p_pess:.0%}.",
    "YELLOW": f"YELLOW means keep an eye on it: in a cautious case there's a {DEFAULT_RISK_CONFIG.yellow_p_pess:.0%}"
              f" to {DEFAULT_RISK_CONFIG.orange_p_pess:.0%} chance of missing the connection.",
    "ORANGE": f"ORANGE means your connection is at risk: a {DEFAULT_RISK_CONFIG.orange_p_pess:.0%} or higher chance "
              "of missing it. Check the backup trains and when you'd need to decide.",
    "RED": f"RED means you'll probably miss it: a {DEFAULT_RISK_CONFIG.red_p_pess:.0%} or higher chance in a cautious "
           "case, or no time left to change at all. Plan for a backup train.",
}


class _Reply:
    def __init__(self) -> None:
        self.summary = ""
        self.details: list[str] = []
        self.used: list[dict] = []
        self.notices: list[str] = []

    def fact(self, name: str, value: Any, source: str) -> Any:
        self.used.append({"name": name, "value": value, "source": source})
        return value


# ---------------------------------------------------------------------------
# Answers, one per intent
# ---------------------------------------------------------------------------

def _headline(rp: _Reply, f: TripFacts) -> str:
    if f.risk is None:
        return f"I can't check your connection to {f.train_b} right now: {f.risk_note}."
    level = rp.fact("risk_label", f.risk["risk_label"], "risk model")
    return HEADLINE[level].format(a=f.train_a, b=f.train_b, t=f.station_name)


def _chance_line(rp: _Reply, f: TripFacts, r: dict | None = None, source: str = "risk model") -> str:
    r = r or f.risk
    if r.get("p_miss_typ") is None:
        return ("There isn't enough history for a percentage, so the level comes from the time you have "
                "to change alone.")
    typ = rp.fact("p_miss_typ", r["p_miss_typ"], source)
    pess = rp.fact("p_miss_pess", r["p_miss_pess"], source)
    n = r.get("sample_count_n")
    base = f", based on {rp.fact('sample_count_n', n, 'delay history Sep 2024')} similar past trips" if n else ""
    if round(typ * 100) == round(pess * 100):
        return f"The chance of missing {f.train_b} is {_chance_words(typ)} ({_pct(typ)}){base}."
    return (f"The chance of missing {f.train_b} is {_chance_words(typ)}: {_pct(typ)} normally, "
            f"{_pct(pess)} if things go badly{base}.")


def _status_line(rp: _Reply, f: TripFacts, now: datetime) -> str:
    s = f.status
    if not s:
        return (f"No position report for {f.train_a} has come in yet, so I assume it's on time and add a "
                "safety margin.")
    delay = rp.fact("delay_min", s["delay_min"], f"{s['source']} status")
    where = rp.fact("last_station", s["last_station"], f"{s['source']} status")
    when = rp.fact("reported", _ago(s["reported_at"], now), f"{s['source']} status")
    late = "on time" if delay <= 0 else f"{_mins(delay)} late"
    return f"{f.train_a} was {late} at {where} ({when})."


def _eta_line(rp: _Reply, f: TripFacts, r: dict | None = None, source: str = "risk model") -> str | None:
    q = _arrival_quantiles(f, r)
    sched = to_datetime(f.scheduled_arrival)
    if "p50" not in q:
        if f.status:
            eta = sched + timedelta(minutes=f.status["delay_min"])
            return (f"If it doesn't lose more time, {f.train_a} reaches {f.station_name} around "
                    f"{rp.fact('expected_arrival', _day_hm(eta, sched), source)}.")
        return None
    eta = sched + timedelta(minutes=q["p50"])
    line = (f"{f.train_a} should reach {f.station_name} around {rp.fact('expected_arrival', _day_hm(eta, sched), source)}"
            f" ({_late(q['p50'])})")
    if "p90" in q and q["p90"] > q["p50"]:
        bad = sched + timedelta(minutes=q["p90"])
        line += f", or as late as {rp.fact('late_case_arrival', _day_hm(bad, sched), source)} in a bad case"
    return line + "."


def _late(minutes: float) -> str:
    return "on time" if minutes <= 0 else f"{_mins(minutes)} late"


def _backup_text(s: dict, f: TripFacts) -> str:
    text = f"{_train(s['train_number'], s.get('train_name', ''))}, leaves {_day_hm(s['departure'], f.scheduled_departure)}"
    if s.get("arrival"):
        text += f", arrives {_day_hm(s['arrival'], s['departure'])}"
    if s.get("same_times_as"):
        text += f" (or {' / '.join(s['same_times_as'])}, same times; check which one runs on your date)"
    return text


def _ans_risk(rp: _Reply, f: TripFacts, now: datetime) -> None:
    rp.summary = _headline(rp, f)
    if f.risk is None:
        rp.details.append("Please try again in a minute.")
        return
    rp.details.append(_chance_line(rp, f))
    rp.details.append(_status_line(rp, f, now))
    eta = _eta_line(rp, f)
    if eta:
        rp.details.append(eta)
    if f.risk_note:
        rp.details.append(f"(This is {f.risk_note}.)")


def _ans_summary(rp: _Reply, f: TripFacts, now: datetime) -> None:
    rp.summary = _headline(rp, f)
    rp.details.append(f"Your trip: {_train(f.train_a, f.train_a_name)} from {f.origin} arrives at {f.station_name} at "
                      f"{_day_hm(f.scheduled_arrival)}, and {_train(f.train_b, f.train_b_name)} leaves at "
                      f"{_day_hm(f.scheduled_departure, f.scheduled_arrival)} for {f.destination}. That's "
                      f"{_mins(rp.fact('scheduled_margin_min', f.margin_min, 'timetable'))} to change trains.")
    rp.details.append(_status_line(rp, f, now))
    if f.risk is not None:
        rp.details.append(_chance_line(rp, f))
        if f.risk["risk_label"] in ("ORANGE", "RED") and f.backups:
            rp.details.append(f"Best backup: {_backup_text(f.backups[0], f)}. Decide by "
                              f"{_day_hm(f.decision_deadline, f.scheduled_departure)}.")
    rp.details.append("Alerts: on, by email." if f.has_email else "Alerts: off (no email was given for this trip).")


def _ans_worry(rp: _Reply, f: TripFacts, now: datetime) -> None:
    if f.risk is None:
        rp.summary = _headline(rp, f)
        return
    level = f.risk["risk_label"]
    rp.summary = WORRY[level] + _headline(rp, f)
    rp.details.append(_chance_line(rp, f))
    if level in ("ORANGE", "RED"):
        if f.backups:
            rp.details.append(f"You have a way out: {_backup_text(f.backups[0], f)}.")
        else:
            rp.details.append("I don't have a backup train for you, so ask at the station enquiry counter early.")
    rp.details.append("I'll email you if it gets worse." if f.has_email else
                      "Add an email when you track a trip and I'll alert you if it gets worse.")


def _ans_why(rp: _Reply, f: TripFacts, now: datetime) -> None:
    r = f.risk
    if r is None:
        rp.summary = f"I can't explain the risk right now: {f.risk_note}."
        return
    level = rp.fact("risk_label", r["risk_label"], "risk model")
    rp.summary = f"Here's how I worked out {level}:"
    s = f.status
    if s and r.get("fallback_level") == "reported_at_transfer":
        rp.details.append(f"{f.train_a} has already reported at {f.station_name}, {_late(s['delay_min'])}, so "
                          "it's only about the time left to change trains.")
    else:
        rp.details.append(_status_line(rp, f, now))
    rp.details.append(f"Your plan has {_mins(f.margin_min)} between trains at {f.station_name}, and changing "
                      f"platforms takes about {f.buffer_typical} min ({f.buffer_min} to {f.buffer_max}).")
    inc = (r.get("quantiles") or {}).get("increment_min") or {}
    if "p50" in inc and s:
        usual = inc["p50"]
        usual_txt = (f"usually made up {_mins(-usual)}" if usual < 0 else
                     f"usually lost another {_mins(usual)}" if usual > 0 else "usually kept the same delay")
        rp.details.append(f"On similar past trips (Sep 2024), trains this late at {s['last_station']} {usual_txt} "
                          f"by {f.station_name}, but 1 in 10 lost {_mins(max(0, inc['p90']))} or more.")
    eta = _eta_line(rp, f)
    if eta:
        rp.details.append(eta)
    if r.get("p_miss_typ") is not None:
        rp.details.append(_chance_line(rp, f) + " " + LEVEL_TEXT[level].split(":")[0] + ".")
    elif r.get("slack_typ_min") is not None and r["slack_typ_min"] < 0:
        rp.details.append("There isn't enough time left to change trains at all.")
    if r.get("staleness_state") in ("stale", "silent"):
        rp.details.append("The last report is old, so I've added extra safety margin; old data never makes "
                          "the risk look lower.")
    conf = (r.get("confidence") or {}).get("text")
    if conf:
        rp.details.append(f"How sure I am: {conf}")


def _ans_backup(rp: _Reply, f: TripFacts, now: datetime, more: bool = False) -> None:
    shown = f.backups[BACKUPS_SHOWN:] if more else f.backups[:BACKUPS_SHOWN]
    level = (f.risk or {}).get("risk_label")
    if more:
        rp.summary = ("Here are more backups:" if shown else
                      "That's all the backups I have for this trip from the timetable.")
    elif not f.backups:
        rp.summary = f"I don't have a backup train to suggest: {f.backup_note or 'none found'}."
        rp.details.append("Please check at the station enquiry counter or on the IRCTC app.")
        return
    elif level == "GREEN":
        rp.summary = f"You probably won't need one, but if you miss {f.train_b}, here's what's next:"
    else:
        rp.summary = f"If you miss {f.train_b}, here's what's next from {f.station_name}:"
    if shown:
        rp.fact("backup_trains", [s["train_number"] for s in shown], "timetable")
        rp.details.extend(f"• {_backup_text(s, f)}" for s in shown)
    if not more and f.decision_deadline:
        rp.details.append(f"Decide by {rp.fact('decision_deadline', _day_hm(f.decision_deadline, f.scheduled_departure), 'timetable')}.")
    if not more and len(f.backups) > BACKUPS_SHOWN:
        rp.details.append("Ask \"and the next one?\" for more.")


def _ans_recommend(rp: _Reply, f: TripFacts, now: datetime) -> None:
    if f.risk is None:
        rp.summary = _headline(rp, f)
        return
    level = rp.fact("risk_label", f.risk["risk_label"], "risk model")
    if level in ("GREEN", "YELLOW"):
        rp.summary = f"Stay with {_train(f.train_b, f.train_b_name)}: your connection looks fine."
        if f.backups:
            rp.details.append(f"If that changes, the best backup is {_backup_text(f.backups[0], f)}.")
        rp.details.append("I only compare times; I can't see seats or fares.")
        return
    if not f.backups:
        rp.summary = f"I can't recommend another train: {f.backup_note or 'none found'}."
        return
    best = f.backups[0]
    rp.fact("recommended_train", best["train_number"], "timetable")
    rp.summary = (f"Keep {f.train_b} as plan A, but {best['train_number']} is your best backup." if level == "ORANGE"
                  else f"Plan on {_train(best['train_number'], best.get('train_name', ''))} instead.")
    rp.details.append(f"{_backup_text(best, f)}. It's the earliest train that still works if {f.train_a} arrives "
                      "when expected.")
    q = _arrival_quantiles(f)
    if "p90" in q:
        bad = to_datetime(f.scheduled_arrival) + timedelta(minutes=q["p90"] + f.buffer_min)
        rp.details.append("It still works even in a bad case." if to_datetime(best["departure"]) >= bad else
                          "In a bad case even this one could be tight; the next backup is safer.")
    rp.details.append("I only compare times; I can't see seats or fares.")


def _ans_deadline(rp: _Reply, f: TripFacts, now: datetime) -> None:
    level = (f.risk or {}).get("risk_label")
    if not f.decision_deadline:
        rp.summary = "There's no backup train to decide on, so there's no deadline I can give."
        if f.backup_note:
            rp.details.append(f"({f.backup_note}.)")
        return
    dl = rp.fact("decision_deadline", _day_hm(f.decision_deadline, now), "timetable")
    first = f.backups[0]
    if level in ("GREEN", "YELLOW"):
        rp.summary = "You don't need to decide anything right now."
        rp.details.append(f"If things get worse, the latest moment to switch would be {dl}, to catch "
                          f"{first['train_number']} ({_backup_text(first, f)}).")
    else:
        rp.summary = f"Decide by {dl}."
        rp.details.append(f"That's when you'd need to commit to {_backup_text(first, f)}: its departure minus "
                          f"the {f.buffer_min} min you need to change platforms.")
    left = (to_datetime(f.decision_deadline) - now).total_seconds() / 60
    if left > 0:
        rp.details.append(f"That's {_mins(left)} from now.")


def _ans_buffer(rp: _Reply, f: TripFacts, now: datetime) -> None:
    margin = rp.fact("scheduled_margin_min", f.margin_min, "timetable")
    r = f.risk or {}
    typ, pess = r.get("slack_typ_min"), r.get("slack_pess_min")
    if typ is None:
        rp.summary = (f"On paper you have {_mins(margin)} between trains; changing platforms takes about "
                      f"{f.buffer_typical} min.")
        return
    rp.summary = (f"On a normal run, yes: about {_mins(typ)} to spare." if typ >= 10 else
                  f"Only just: about {_mins(typ)} to spare on a normal run." if typ >= 0 else
                  f"Probably not: you'd be about {_mins(-typ)} short.")
    rp.fact("spare_min_typical", typ, "risk model")
    if typ >= 0 and r.get("risk_label") in ("ORANGE", "RED"):
        rp.summary += f" But delays vary a lot on this stretch, which is why your risk is {r['risk_label']}."
    rp.details.append(f"On paper you have {_mins(margin)} between trains at {f.station_name}. Changing platforms "
                      f"takes about {f.buffer_typical} min ({f.buffer_min} to {f.buffer_max}).")
    eta = _eta_line(rp, f)
    if eta:
        rp.details.append(eta)
    if pess is not None:
        rp.details.append(f"If the change is slow ({f.buffer_max} min) and the report gets older, you'd have "
                          + (f"about {_mins(pess)} to spare." if pess >= 0 else f"none: about {_mins(-pess)} short."))


def _ans_eta(rp: _Reply, f: TripFacts, now: datetime) -> None:
    eta = _eta_line(rp, f)
    rp.summary = eta or (f"{f.train_a} is due at {f.station_name} at {_day_hm(f.scheduled_arrival)}; I have no report "
                         "yet to estimate a delay.")
    rp.details.append(_status_line(rp, f, now))
    rp.details.append(f"Scheduled: {_day_hm(f.scheduled_arrival)}. {f.train_b} leaves at "
                      f"{_day_hm(f.scheduled_departure, f.scheduled_arrival)}.")


def _ans_status(rp: _Reply, f: TripFacts, now: datetime) -> None:
    rp.summary = _status_line(rp, f, now)
    if f.risk is not None and f.risk.get("staleness_state") in ("stale", "silent"):
        rp.details.append("That report is old, so the real position may be different.")
    eta = _eta_line(rp, f)
    if eta:
        rp.details.append(eta)


def _ans_whatif(rp: _Reply, f: TripFacts, now: datetime, minutes: int) -> None:
    rp.notices.append(WHAT_IF_NOTICE)
    if f._distributions is None or f._transfer is None:
        rp.summary = "I can't run a what-if right now: the delay history isn't loaded."
        return
    r = assess_transfer(f._transfer, f._status_event, now, f._distributions, scenario_extra_delay_min=minutes).to_dict()
    rp.fact("what_if_extra_delay_min", minutes, "your question")
    new = rp.fact("what_if_risk_label", r["risk_label"], "what-if")
    old = (f.risk or {}).get("risk_label")
    change = (f"your risk would stay {new}" if new == old else
              f"your risk would go from {old} to {new}" if old else f"your risk would be {new}")
    rp.summary = f"What if {f.train_a} gets {_mins(minutes)} later? Then {change}."
    rp.details.append(_chance_line(rp, f, r, "what-if"))
    eta = _eta_line(rp, f, r, "what-if")
    if eta:
        rp.details.append(eta)
    if new in ("ORANGE", "RED"):
        plan = plan_recovery(f._candidates, expected_arrival(f._transfer, r), f.buffer_min, limit=1)
        if plan.next_services:
            rp.details.append(f"Your backup would then be {_backup_text(plan.next_services[0], f)}.")
    rp.details.append("This is only a scenario to help you plan; it doesn't change your trip or send alerts.")


def _ans_data_age(rp: _Reply, f: TripFacts, now: datetime) -> None:
    r = f.risk or {}
    state = rp.fact("staleness_state", r.get("staleness_state", "unknown"), "risk model")
    age = r.get("data_age_min")
    if f.status and age is not None:
        rp.summary = f"The latest report is {_mins(rp.fact('data_age_min', round(age), 'risk model'))} old ({state})."
    else:
        rp.summary = "There's no report for your train yet."
    rp.details.append(f"Fresh means under {DEFAULT_RISK_CONFIG.fresh_max_min:g} min, stale over "
                      f"{DEFAULT_RISK_CONFIG.aging_max_min:g} min, silent over {DEFAULT_RISK_CONFIG.silent_after_min:g}"
                      " min. The older the report, the more safety margin I add, so old data makes the risk look "
                      "higher, never lower.")


def _ans_alerts(rp: _Reply, f: TripFacts, now: datetime) -> None:
    if not f.alerts_available:
        rp.summary = "Alert history isn't available here (it's kept on AWS)."
    elif not f.alerts:
        rp.summary = "No alert has been sent for this trip yet."
    else:
        last = f.alerts[0]
        rp.fact("alerts_sent", len(f.alerts), "alert history")
        rp.summary = f"Latest alert: \"{last.get('subject', '')}\" at {_day_hm(last['sent_at'], now)}."
    rp.details.append("Alerts go by email: one each time the risk goes up a level, a notice if updates stop, and "
                      "an all-clear once it's safe again. Never the same alert twice.")
    if not f.has_email:
        rp.details.append("This trip has no email, so it gets no alerts.")


def _ans_simulated(rp: _Reply, f: TripFacts | None) -> None:
    if f is not None and f.is_simulated:
        rp.summary = "This trip uses simulated train positions from the demo simulator, not live data."
    elif f is not None:
        rp.summary = "This trip uses live train positions when they're available."
    else:
        rp.summary = "Trips can use live train positions or, for demos, simulated ones; each answer says which."
    rp.details.append("The miss chances come from real delay records (Indian Railways, September 2024), and the "
                      "timetable is real. Simulated positions only show how the app reacts.")


def _ans_levels(rp: _Reply, f: TripFacts | None, question: str) -> None:
    lvl = asked_level(question)
    if lvl:
        rp.summary = LEVEL_TEXT[lvl]
    else:
        rp.summary = "The colour shows how likely you are to miss your connection:"
        rp.details.extend(f"• {LEVEL_TEXT[k]}" for k in ("GREEN", "YELLOW", "ORANGE", "RED"))
        rp.details.append("\"Confidence\" says how much past data stands behind the numbers.")
    if f is not None and f.risk is not None:
        rp.details.append(f"Your trip is {rp.fact('risk_label', f.risk['risk_label'], 'risk model')} right now.")


HELP = {
    "greeting": "Hi! I'm RAAHI's helper. Ask me if you'll make your connection, why, or what to do if you miss it.",
    "help_create": "To track a journey: open Mode A, enter train A, its boarding station, the change station, train B, "
                   "your destination and the travel date, then press \"Validate & Track Journey\". Add an email to "
                   "get alerts. Don't know the trains? Use Mode B (\"Find Trains\").",
    "help_mode_b": "Mode B finds trains for you: enter where you start, where you're going and the date, choose how "
                   "many changes you accept, and press \"Find Routes\". Pick a two-train route and press \"Monitor "
                   "This Two-Leg Trip\" to track it.",
    "help_whatif": "Ask me \"what if it gets 30 minutes later?\" (any number), or use the What-If Delay Explorer "
                   "slider. It's only a scenario: it never changes your trip or sends an alert.",
    "unknown": "Sorry, I can't answer that one. I can tell you if you'll make your connection, why, how late your "
               "train is, which backup to take and by when, and how to use the app.",
}
SUGGEST = {
    "risk": ["Why?", "What should I do?", "Is my change time enough?"],
    "summary": ["Why?", "Should I worry?", "What if it gets 30 min later?"],
    "worry": ["Why?", "Which train is best?", "When do I need to decide?"],
    "why": ["What should I do?", "What if it gets 30 min later?", "When will it reach?"],
    "backup": ["Which train is best?", "And the next one?", "When do I need to decide?"],
    "backup_more": ["Which train is best?", "When do I need to decide?"],
    "recommend": ["When do I need to decide?", "Why?", "And the next one?"],
    "deadline": ["Which train is best?", "Should I worry?", "Why?"],
    "buffer": ["When will it reach?", "Why?", "What if it gets 30 min later?"],
    "eta": ["Is my change time enough?", "Will I make my connection?"],
    "status": ["When will it reach?", "Will I make my connection?", "How old is the data?"],
    "whatif": ["What if it gets 1 hour later?", "Will I make my connection?", "What should I do?"],
    "data_age": ["Where is my train?", "Will I make my connection?"],
    "alerts": ["Will I make my connection?", "Summarise my trip"],
    "trip": ["Will I make my connection?", "Summarise my trip", "What should I do if I miss it?",
             "What does ORANGE mean?"],
    "no_trip": ["How do I track a journey?", "How does Mode B work?", "What do the colours mean?",
                "Is this real data?"],
}


def answer(question: str, facts: TripFacts | None, trip_requested: bool, now: datetime,
           last_intent: str | None = None) -> dict:
    """The helper's reply. ``facts`` is None when no trip was given or it was not found."""
    intent = match_intent(question, last_intent)
    rp = _Reply()
    f = facts
    if intent in TRIP_INTENTS and f is None:
        rp.summary = ("I couldn't find that trip, so I can't say anything about it." if trip_requested else
                      "I don't have a trip to look at yet.")
        rp.details.append("To track one, open Mode A, enter both trains and the change station, and press "
                          "\"Validate & Track Journey\". Then ask me from that trip.")
        intent = f"{intent}_no_trip"
    elif intent == "whatif":
        _ans_whatif(rp, f, now, what_if_minutes(question))
    elif intent in TRIP_INTENTS:
        handler = {"risk": _ans_risk, "summary": _ans_summary, "worry": _ans_worry, "why": _ans_why,
                   "backup": _ans_backup, "recommend": _ans_recommend, "deadline": _ans_deadline,
                   "buffer": _ans_buffer, "eta": _ans_eta, "status": _ans_status, "data_age": _ans_data_age,
                   "alerts": _ans_alerts}.get(intent)
        if intent == "backup_more":
            _ans_backup(rp, f, now, more=True)
        else:
            handler(rp, f, now)
    elif intent == "simulated":
        _ans_simulated(rp, f)
    elif intent == "help_levels":
        _ans_levels(rp, f, question)
    else:
        rp.summary = HELP.get(intent, HELP["unknown"])
    uses_trip = f is not None and (intent in TRIP_INTENTS or intent in ("simulated", "help_levels"))
    simulated = bool(uses_trip and f.is_simulated)
    if simulated:
        rp.notices.insert(0, SIM_NOTICE)
    text = rp.summary + ("\n" + "\n".join(rp.details) if rp.details else "")
    suggestions = SUGGEST.get(intent) or SUGGEST["trip" if f is not None else "no_trip"]
    return {"answer": text, "summary": rp.summary, "details": rp.details, "intent": intent,
            "is_simulated": simulated, "is_what_if": intent == "whatif",
            "notice": " ".join(rp.notices) or None, "facts_used": rp.used, "suggestions": suggestions,
            "context": {"last_intent": intent if intent in FOLLOW_NEXT or intent in TRIP_INTENTS else None},
            "trip_id": f.trip_id if f else None, "engine": "rules"}


# ---------------------------------------------------------------------------
# Request handling
# ---------------------------------------------------------------------------

def parse_request(body: Any) -> tuple[str, str | None, str | None]:
    if not isinstance(body, dict):
        raise AssistantRequestError("INVALID_JSON", "body must be a JSON object")
    q = body.get("question")
    if not isinstance(q, str) or not q.strip():
        raise AssistantRequestError("MISSING_FIELD", "question is required")
    if len(q) > MAX_QUESTION_CHARS:
        raise AssistantRequestError("QUESTION_TOO_LONG", f"question must be at most {MAX_QUESTION_CHARS} characters")
    trip_id = body.get("trip_id")
    if trip_id is not None and (not isinstance(trip_id, str) or not TRIP_ID_RE.match(trip_id)):
        raise AssistantRequestError("INVALID_TRIP_ID", "trip_id must be 1-64 letters, digits, - or _")
    ctx = body.get("context")
    last = ctx.get("last_intent") if isinstance(ctx, dict) else None
    last = last if isinstance(last, str) and last in ALL_INTENTS else None   # anything else is ignored
    return q, trip_id, last


def assistant_response(body: Any, store: TripStore | None, distributions: Any, wall_now: datetime) -> tuple[int, dict]:
    """POST /api/assistant. Returns (HTTP status, JSON body). Reads only."""
    try:
        question, trip_id, last_intent = parse_request(body)
    except AssistantRequestError as exc:
        return 400, {"error": exc.code, "message": str(exc)}
    facts = None
    if trip_id and store is not None:
        facts = gather_facts(store, trip_id, distributions, wall_now)
    now = to_datetime(facts.now) if facts else wall_now
    return 200, answer(question, facts, trip_requested=bool(trip_id), now=now, last_intent=last_intent)
