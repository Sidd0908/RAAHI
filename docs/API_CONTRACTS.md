# API contracts

Shared document and the only interface between Person 1 and Person 2. Change this file first, by pull request reviewed by both developers, before changing code.

Conventions: ISO 8601 timestamps with the Asia/Kolkata offset; station codes as the canonical key.

## Objects

| Object | Owner | Status | Fields |
|---|---|---|---|
| Itinerary | Person 2 | to be defined | |
| Leg | Person 2 | to be defined | |
| Transfer | Person 2 | to be defined | Person 1 reads the fields listed under "Inputs Person 1 needs" below |
| StatusEvent | Shared | to be defined | Person 1 reads the fields listed under "Inputs Person 1 needs" below |
| RiskAssessment | Person 1 | **draft, awaiting review** | see below |
| AlertDecision | Person 1 | **draft, awaiting review** | see below |
| RecoveryResult | Person 2 | to be defined | |

### Inputs Person 1 needs (for Person 2 to confirm when defining Transfer and StatusEvent)

| Object | Field | Type | Meaning |
|---|---|---|---|
| Transfer | `transfer_id` | string | Unique id |
| Transfer | `station_code` | string | Transfer station T |
| Transfer | `arriving_train` | string | 5-digit train number of train A, as text (keeps leading zeros) |
| Transfer | `departing_train` | string | Train B |
| Transfer | `scheduled_arrival` | ISO 8601 with offset | A at T |
| Transfer | `scheduled_departure` | ISO 8601 with offset | B from T |
| Transfer | `buffer_profile` | `{min, typical, max}` minutes | Platform-change time; defaults per transfer type in roadmap section 3 |
| StatusEvent | `series_key` | string | `<train_no>#<travel_date>`, e.g. `13031#2026-12-18` |
| StatusEvent | `delay_min` | integer ≥ 0 | Reported delay at `last_station` |
| StatusEvent | `last_station` | string | Station code the delay refers to |
| StatusEvent | `reported_at` | ISO 8601 with offset | When the delay was observed |
| StatusEvent | `received_at` | ISO 8601 with offset | When we stored it |
| StatusEvent | `source` | `live` \| `simulated` \| `static` | Origin of the event |

### RiskAssessment (Person 1, draft)

Returned by `assess_transfer()` in `backend/raahi/intelligence/risk.py`. A full example is in [`reports/risk_samples.md`](reports/risk_samples.md). Twelve fixtures with their inputs (for the UI and the evaluator to build against) are in [`data/samples/risk_assessments.json`](../data/samples/risk_assessments.json); a test checks they match this table field for field.

| Field | Type | Meaning |
|---|---|---|
| `transfer_id` | string | Same as the Transfer |
| `data_age_min` | number \| null | Minutes since `reported_at`; null when there is no status |
| `staleness_state` | `fresh` \| `aging` \| `stale` \| `silent` | Up to 10, 10–30, over 30, over 60 min or no status |
| `slack_typ_min` | number \| null | Expected spare minutes with the typical buffer, after the median change in delay |
| `slack_pess_min` | number \| null | Same with the maximum buffer and the staleness penalty |
| `p_miss_typ` | number 0–1 \| null | Chance of missing B, typical case; null when no history level has enough data |
| `p_miss_pess` | number 0–1 \| null | Same, pessimistic case |
| `sample_count_n` | integer \| null | Observations behind P(miss); 0 in degraded mode; null when A already reported at T |
| `quantiles` | object | `{increment_min: {p50, p80, p90}, arrival_delay_min: {p50, p80, p90}}`; empty when not computed |
| `fallback_level` | string \| null | History level used, e.g. `train_pair`, `station_horizon_delay`, `reported_at_transfer`; null in degraded mode |
| `risk_label` | `GREEN` \| `YELLOW` \| `ORANGE` \| `RED` | Level from roadmap section 2.3 |
| `reasons` | string[] | Plain-language reasons; safe to show to users |
| `assumptions` | object | Buffer profile, staleness settings, reported delay and station, fallback key, horizon |
| `scenario_applied` | boolean | True when a what-if delay (e.g. Fog Scenario) was added |
| `is_simulated` | boolean | True when the status came from the simulator; the UI must label it |
| `data_timestamp` | ISO 8601 \| null | `reported_at` of the status used |

### AlertDecision (Person 1, draft)

Will be returned by `decide_alert()` (Phase 3). Fields from roadmap section 6.

| Field | Type | Meaning |
|---|---|---|
| `trip_id` | string | Trip the decision is for |
| `level` | `GREEN` \| `YELLOW` \| `ORANGE` \| `RED` \| `SILENT_NOTICE` \| `ALL_CLEAR` | What the message is about. The last two are proposed additions so the silent-feed notice and all-clear (roadmap 2.4) have their own value |
| `send` | boolean | Whether to publish now |
| `reason` | string | Rule that decided it: `escalation`, `cooldown`, `lead_time`, `silent_feed`, `all_clear`, `no_change` |
| `message` | string \| null | Text to send; starts with `[SIMULATED]` when the status is simulated |
| `next_services` | object[] | Up to two `{train_number, departure, arrival}` from Person 2's lookup; empty list with a "none found" message when there are none |
| `decision_deadline` | ISO 8601 \| null | Latest time to switch, or null with the reason in `message` |
| `dedupe_key` | string | `<trip_id>#<level>#<state version>`; prevents duplicate sends |

## DynamoDB items (shared, draft for Person 2 to confirm)

The evaluator reads what the API and the simulator write, so the stored formats are a contract too. Code: `backend/raahi/intelligence/trip_store.py` (codecs `trip_to_item`, `status_event_to_item`; use them rather than hand-building items). **Every stored time is ISO 8601 in `+05:30` at whole seconds** (`sort_key_time`), because DynamoDB compares sort keys as strings.

**FogTrips** (PK `trip_id`, GSI `status-index` = `status` + `trip_id`)

| Attribute | Type | Writer | Notes |
|---|---|---|---|
| `trip_id` | S | API | |
| `status` | S | API | `ACTIVE` while it should be evaluated; anything else (e.g. `DONE`) stops evaluation |
| `created_at` | S | API | |
| `email` | S | API | optional |
| `itinerary` | S | API | JSON of `ValidatedItinerary.to_dict()`: `leg_a.series_key` and `transfer` (with `buffer_profile`) are read |
| `sim_clock` | S | API / simulator | optional; when set, the evaluator uses it as "now" and ignores status reported after it |
| `ttl` | N | API | optional epoch seconds |
| `latest_assessment` | S | evaluator | JSON `RiskAssessment` |
| `assessed_at` | S | evaluator | the "now" the assessment used |
| `evaluated_at` | S | evaluator | wall-clock time of the run |
| `evaluation_count` | N | evaluator | incremented every run |
| `evaluation_error` | S | evaluator | set when a trip cannot be assessed (bad itinerary, risk artifacts missing); removed on the next success. No risk value is written in that case. |

**FogStatusEvents** (PK `series_key`, SK `reported_at`): `series_key` S (`<train>#<origin travel date>`), `reported_at` S, `delay_min` N, `last_station` S, `received_at` S (optional), `source` S (`live`, `simulated`, `static`), `ttl` N (optional). The evaluator takes the newest event with `reported_at` ≤ now for train A's series.

**Events:** the simulator can trigger an immediate evaluation by putting an EventBridge event on the default bus with `Source = raahi.simulator`, `DetailType = DisruptionInjected` and `detail.trip_id` (the shape `DisruptionInjectedEvent.to_eventbridge_entry()` already produces).

## Endpoints

| Method and path | Owner | Purpose |
|---|---|---|
| `GET /api/trips/{id}/alerts` | Person 1 | **Draft.** Alert history for a trip from DynamoDB `FogAlerts`: list of `{sent_at, level, p_miss_typ, p_miss_pess, data_age_min, message, next_services, delivery_status}`, newest first |
| Others | Person 2 | to be defined |
