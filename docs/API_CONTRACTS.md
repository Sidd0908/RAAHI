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
| `confidence` | object | **Draft addition, for Person 2 to confirm.** `{label, text}`: how much history stands behind P(miss), in plain words for the UI. `label` is `strong` (this train, this stretch, N of 20 or more), `moderate` (this train with a small N, or other trains into this station), `limited` (zone or network-wide history), `none` (no probability) or `not_needed` (train already at the transfer station). `text` is safe to show as is |

### AlertDecision (Person 1, draft)

Returned by `decide_alert()` (`backend/raahi/intelligence/alert_policy.py`). Rules and tuning: `docs/ALERT_POLICY.md`.

| Field | Type | Meaning |
|---|---|---|
| `trip_id` | string | Trip the decision is for |
| `level` | `GREEN` \| `YELLOW` \| `ORANGE` \| `RED` | The trip's risk level at this evaluation (same as `RiskAssessment.risk_label`) |
| `send` | boolean | Whether to publish now |
| `kind` | `escalation` \| `deadline` \| `silent_feed` \| `all_clear` \| null | Why it is sent; null when `send` is false. The silent-feed notice and all-clear are kinds, not extra levels, so `level` keeps the four-value scale |
| `reason` | string | Plain-language rule that decided it (sent or not) |
| `subject`, `message` | string | Email subject and body; both start with `[SIMULATED]` when the status is simulated. Empty when `send` is false |
| `next_services` | object[] | Up to two `{train_number, departure, arrival, ...}` from `FogTrips.recovery_candidates`, plus optional `same_times_as` (list of train numbers with identical times, shown in the same slot); empty list with a "none found" line in the message when there are none |
| `decision_deadline` | ISO 8601 \| null | First next service's departure minus the minimum buffer, or null with the reason in `message` |
| `dedupe_key` | string | `<trip_id>#<kind or none>#<level>#v<state version>` |
| `is_simulated` | boolean | |

Alert state (`FogTrips.alert_state`, JSON): `last_level`, `last_alert_at`, `last_evaluated_at`, `consecutive_green`, `version`, `alerted`, `silent_notice_sent`, `deadline_notice_sent`.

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
| `sim_clock` | S | API / simulator | optional; when set, the evaluator uses it as "now" and ignores status reported after it. It also marks the trip as simulated: a trip with `sim_clock` reads only `source = "simulated"` status reports, a trip without it reads only `source = "live"` reports (both share the same `series_key`), and only trips without it are polled by the live feed. Set it when the trip is created, not at the first simulate call |
| `recovery_candidates` | S | API | optional JSON list `[{train_number, train_name, departure, arrival}]` of onward services from the transfer station, from `find_next_services` at creation (use a wide look-ahead, e.g. 12 h, and a larger `limit` than 2). The evaluator picks the first two that leave at least the minimum buffer after the *expected* arrival, and derives the decision deadline from them. Without it, alerts say next services are unavailable. |
| `ttl` | N | API | optional epoch seconds |
| `latest_assessment` | S | evaluator | JSON `RiskAssessment` |
| `assessed_at` | S | evaluator | the "now" the assessment used |
| `evaluated_at` | S | evaluator | wall-clock time of the run |
| `evaluation_count` | N | evaluator | incremented every run |
| `evaluation_error` | S | evaluator | set when a trip cannot be assessed (bad itinerary, risk artifacts missing); removed on the next success. No risk value is written in that case. |

| `alert_state` | S | evaluator | JSON alert state (above) |
| `alert_version` | N | evaluator | version of `alert_state`; every write is conditional on it (idempotency) |
| `latest_decision` | S | evaluator | JSON `AlertDecision` of the last evaluation, sent or not |

**FogAlerts** (PK `trip_id`, SK `sent_at`), one row per alert attempt, written by the evaluator: `level`, `kind`, `subject`, `message`, `reason`, `next_services` (JSON string), `decision_deadline`, `p_miss_typ`, `p_miss_pess`, `data_age_min` (numbers, absent when unavailable), `delivery_status` (`published` or `failed`), `message_id` or `error`, `dedupe_key`, `is_simulated` (BOOL). A failed publish still writes a row, so the in-app feed shows the alert; the alert is retried on the next tick.

**FogStatusEvents** (PK `series_key`, SK `reported_at`): `series_key` S (`<train>#<origin travel date>`), `reported_at` S, `delay_min` N, `last_station` S, `received_at` S (optional), `source` S (`live`, `simulated`, `static`), `ttl` N (optional). The evaluator takes the newest event with `reported_at` ≤ now for train A's series.

**Events:** the simulator can trigger an immediate evaluation by putting an EventBridge event on the default bus with `Source = raahi.simulator`, `DetailType = DisruptionInjected` and `detail.trip_id` (the shape `DisruptionInjectedEvent.to_eventbridge_entry()` already produces).

## Endpoints

| Method and path | Owner | Purpose |
|---|---|---|
| `GET /api/trips/{id}/alerts` | Person 1 | **Draft, implemented** in the `evaluate-trips` Lambda (`backend/handlers/evaluate_trips.py`, HTTP API route `/api/trips/{trip_id}/alerts`). Response `{trip_id, count, alerts: [...]}`, newest first, at most 50. Each alert has the `FogAlerts` fields above with `next_services` as a list. Unknown trip: `count` 0, not an error. Person 2's API can proxy it or the UI can call it directly (CORS `*`). |
| `POST /api/risk` | Person 1 | **Draft for Person 2, implemented** in the `evaluate-trips` Lambda (`backend/raahi/intelligence/risk_api.py`, HTTP API route `/api/risk`). Stateless what-if risk for the slider: the same `assess_transfer` as the evaluator; reads and writes no table. Request and response below. CORS `*` with a preflight answered by API Gateway (header `content-type` allowed). |
| `POST /api/assistant` | Person 1 | **Draft for Person 2, implemented** in the `evaluate-trips` Lambda (`backend/raahi/intelligence/assistant.py`, HTTP API route `/api/assistant`). Ask RAAHI: answers a question about the given trip (any trip, its own stored data) or the app, from verified data only (rule-based; no language model). Supports follow-ups via `context.last_intent`. Reads only. Chat widget: `apps/web/src/components/AskRaahi.tsx`. Contract, supported questions and safety rules: `docs/ASSISTANT.md`. |
| Others | Person 2 | to be defined |

### `POST /api/risk` (draft)

Request body (JSON):

| Field | Type | Required | Meaning |
|---|---|---|---|
| `transfer.station_code`, `arriving_train`, `departing_train` | string | yes | Transfer station T, train A, train B |
| `transfer.scheduled_arrival`, `scheduled_departure` | ISO 8601 with offset | yes | A at T, B from T; departure must be after arrival |
| `transfer.transfer_type` | string | no | `same_platform` (8/12/20), `different_platform` (15/25/35, default) or `big_junction` (20/35/50) |
| `transfer.buffer_profile` | `{min, typical, max}` | no | Custom buffer in minutes (0 to 180, min ≤ typical ≤ max); overrides `transfer_type` |
| `status` | object or null | no | Latest report of train A: `delay_min` (0 to 1440), `last_station`, `reported_at` (ISO with offset), `source` (`live`, `simulated` default, `static`), optional `travel_date`. Null or missing: no status (delay 0 at origin, full staleness penalty) |
| `now` | ISO 8601 with offset | no | Evaluation time; default `status.reported_at`, else the server time |
| `what_if_delay_min` | integer | no | 0 to 720, default 0. Added to A's expected arrival as a scenario |

Response `200`: `{"risk": RiskAssessment, "inputs": {what_if_delay_min, now, status_source, buffer_profile}}`. `risk.scenario_applied` is true when `what_if_delay_min` > 0. **Labelling:** a non-zero what-if delay is not real data, so `risk.is_simulated` is true (show `[SIMULATED]`, same rule as the simulator); otherwise it follows `status.source`.

Errors (`{"error": CODE, "message": text}`): `400` with `INVALID_JSON`, `MISSING_FIELD`, `INVALID_TIME`, `INVALID_TRANSFER`, `INVALID_BUFFER`, `INVALID_NUMBER` or `INVALID_STATUS`; `503 ARTIFACTS_UNAVAILABLE` when the delay history is not loaded yet. Missing history for a route is not an error: the assessment comes back slack-only with `p_miss_*` null, as in the evaluator.
