# Alert policy

When RAAHI messages a passenger, and what the message says. Code: `backend/raahi/intelligence/alert_policy.py` (`decide_alert`, pure and tested without AWS), `backend/raahi/intelligence/evaluator.py` (sending and state). Tests: `backend/tests/intelligence/test_alert_policy.py` and `test_alert_loop.py`. Source of the rules: Fog Mode roadmap v3, sections 2.3 to 2.5.

All numbers below live in `backend/raahi/intelligence/config.py` (`RiskConfig`, `AlertConfig`). They are product choices and starting values, not findings from the data.

## Inputs

Each evaluation passes in the trip's latest `RiskAssessment`, the stored alert state, the next services from the transfer station with the decision deadline, and "now". `now` is always passed in (the trip's `sim_clock` in demos), never read inside the function.

## Levels (from the risk library, section 2.3)

| Level | Rule |
|---|---|
| GREEN | Pessimistic P(miss) under 10% |
| YELLOW | Pessimistic P(miss) 10 to 30%, or stale data with pessimistic P(miss) at 10% or more |
| ORANGE | Pessimistic P(miss) 30 to 60%, or typical P(miss) 30% or more |
| RED | Pessimistic P(miss) 60% or more, or typical slack below zero |

Degraded mode: when no probability can be computed, the level comes from pessimistic slack alone (below 0 min RED, below 10 ORANGE, below 20 YELLOW) and the message says "P(miss) unavailable, based on slack only". No probability is ever invented.

## When to send (section 2.4)

Rules are checked in this order; the first that applies decides.

| # | Rule | Setting |
|---|---|---|
| 1 | **Escalate only.** Send when the level is higher than the highest level alerted since the last reset. A lower or equal level sends nothing. | |
| 2 | **Cooldown.** No second message within 10 min of the last, except an escalation, which always goes through. | `cooldown_min = 10` |
| 3 | **Lead time.** The level is not GREEN and the decision deadline is less than 15 min away: send now at the current level, once per trip, ignoring cooldown. The message says how long is left. | `lead_time_min = 15` |
| 4 | **Silent feed.** No status, or status older than 60 min, and the train is due at the transfer station within 90 min: one notice that updates have stopped and risk may be higher than shown. Not repeated while the feed stays silent; re-armed when data returns. Held back by cooldown. | `silent_after_min = 60`, `silent_notice_window_min = 90` |
| 5 | **All clear.** After an earlier alert, GREEN on fresh or aging data for 2 evaluations in a row: one all-clear, then the state resets (a new rise alerts again). GREEN on stale or silent data does not count, because it means "unknown", not "safe". | `all_clear_greens = 2` |
| 6 | **Idempotency.** See below. | |

Staleness states (section 2.2): fresh up to 10 min, aging 10 to 30, stale over 30, silent over 60 or no status. The pessimistic case adds a penalty of `0.2 x (age - 10)` min, capped at 20.

## Idempotency and failure handling (rule 6)

The state is stored on the trip with a `version`. Every write is conditional on the version the evaluator read.

1. Decide. If the decision is "send", **claim first**: write the new state with a condition on the version. If another run already wrote that version, this run stops and sends nothing. This is what keeps the schedule and the simulator's `DisruptionInjected` event from sending the same alert twice.
2. Publish to SNS.
3. Success: append a `FogAlerts` row (`published`). Failure: put the previous state back (conditional on the claimed version, so the next tick retries) and append a `failed` row, so the alert still shows in the in-app feed.

If publishing is not configured (no topic), the evaluator decides and logs but does not claim, so the alert is still sent once publishing is available.

A run that crashes between the claim and the publish loses that one alert; the next tick will not resend it because the state says it was sent. Accepted for a prototype: claim-then-publish chooses "never twice" over "never zero".

## What every alert says (section 2.5)

Level and headline; both trains with scheduled times at the transfer station, plus train A's expected arrival ("expected about 23:33 (75 min late)") when a status report exists and it is at least 1 minute late (never shown without a report); typical and pessimistic miss chance with N and the fallback level (or the slack-only line); a plain-language confidence line from `RiskAssessment.confidence` ("Based on 30 past runs of this train on this stretch", or "Limited history for this route"), shown only when the assessment carries one; data age, staleness and source; the next two services from the transfer station, or "none found" with the reason; the decision deadline, or why it is unavailable; the buffer and staleness assumptions; and a one-line disclaimer (decision support only, no booking, no seat confirmation). A simulated status puts `[SIMULATED]` at the start of the subject and the body.

The text is a fixed template filled from verified values. Nothing in it is generated, so it cannot invent a delay, a train or a route.

## Where next services come from

The API stores `recovery_candidates` on the trip (onward services from Person 2's `find_next_services`, with a wide look-ahead). The evaluator re-filters them against the **expected** arrival (scheduled arrival plus the median predicted arrival delay) on every run, so the list and the deadline move as the delay grows. The decision deadline is the first service's departure minus the minimum buffer, the same rule as `calculate_decision_deadline`.

Trains with identical departure and arrival times share one slot (`same_times_as` lists the others), and the message says "same times on a different running day; check which runs on your date". The timetable has no running days, and such pairs are usually different-day services on the same path: 19408 (from Varanasi) and 20940 (from Sultanpur) both leave Bareilly at 01:15 and reach Delhi at 06:05, but the Sep 2024 delay data has 19408 only on Saturdays and 20940 only on Wednesdays. Without this, the alert could offer one slot twice.

## Tuning log

No tuning done yet. Every value above is the roadmap's starting value. Change them only with simulator or backtest evidence (Phase 4) and record the change and the reason here.

## Known limits

- Train B's own delay is ignored (conservative, as in the risk model).
- Email only (SNS to confirmed addresses). SMS and Telegram are not built.
- One SNS topic: every subscriber gets every trip's alerts. Per-trip addressing (`email` on the trip) is stored but not used for delivery yet. Decision for the team: SNS subscription filter policies on `trip_id`, or SES.
