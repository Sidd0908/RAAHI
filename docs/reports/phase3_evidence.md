# Phase 3 evidence: alert loop and live status feed on AWS

Runs on the deployed stack `raahi-dev` (ap-southeast-2) on 18 Dec 2026. Every number below was read
back from the stack (Lambda output, DynamoDB tables `FogTrips`, `FogStatusEvents`, `FogAlerts`, and
CloudWatch logs). The deployed Lambda was commit `ae5b892`, so alert texts here do not yet show the
expected-arrival line or the merged same-time backup trains (added later in `b7ff93a`).

Roadmap v3 exit gate for Phase 3: "Patchy-feed run sends the right emails once each: watch, stale notice,
at risk or likely missed, all clear."

## 1. Patchy-feed run (simulator only)

Trip `demo-13009-BE`: 13009 Howrah to Bareilly (scheduled 19 Dec 22:18) into 14205 Bareilly to Delhi
(23:36), a 78 minute gap, different-platform buffer 15/25/35 min. Status reports are **SIMULATED**
(source `simulated`), reported 5 min before each step. The trip's `sim_clock` was moved 15 min per step
and the evaluator invoked once per step.

| Step | Sim time | Status of 13009 | Level | Miss chance typical / pessimistic (N, level) | Data age | Alert |
|---|---|---|---|---|---|---|
| 1 | 19:18 | on time at LKO | GREEN | 0% / 3% (30, train_pair) | 5 min | none |
| 2 | 19:33 | 15 min late at LKO | YELLOW | 3% / 10% (30, train_pair) | 5 min | sent, escalation |
| 3 | 19:48 | 30 min late at LKO | ORANGE | 25% / 32% (778, station_horizon_delay) | 5 min | sent, escalation |
| 3b | 19:48 | same state again | ORANGE | same | 5 min | none (no duplicate) |
| 4 | 20:18 | no update | ORANGE | 25% / 38% | 35 min, stale | none (already ORANGE) |
| 5 | 20:48 | no update | ORANGE | 25% / 45% | 65 min, silent | sent, silent_feed |
| 6 | 21:03 | 75 min late at SPN | RED | 90% / 91% (139, station_horizon_delay) | 5 min | sent, escalation |
| 7 | 21:18 | 10 min late at SPN | GREEN | 0% / 3% (30, train_pair) | 5 min | none (first GREEN) |
| 8 | 21:33 | 10 min late at SPN | GREEN | same | 5 min | sent, all_clear |
| 9 | 21:48 | 10 min late at SPN | GREEN | same | 5 min | none |

Checks:
- Gate met: watch (YELLOW), at risk (ORANGE), stale notice (silent feed), likely missed (RED), all clear,
  each sent exactly once. `FogAlerts` has one row per alert, all `published`, dedupe keys `v2`, `v3`, `v6`,
  `v7`, `v9`. The 15-minute schedule also ran during the test and added no rows.
- The staleness penalty raised the pessimistic miss chance from 32% to 45% as the data aged, with no new
  delay invented.
- The RED email started with `[SIMULATED]` and listed both miss chances with N and level, data age and
  source, the next two services from Bareilly, the decision deadline (20 Dec 01:00), the assumptions and
  the disclaimer.
- 0 evaluation errors. Afterwards the trip was set to `DONE`.

## 2. Live status feed (one real train)

Trip `live-check-13009-2026-12-18`: the same corridor on the real 18 Dec run of 13009 (left Howrah 20:25),
no `sim_clock`, no email on the trip. One evaluator invocation at 18 Dec 23:58 IST.

- Live feed: polled 1 train, wrote 1 event, 0 errors. **1 RailRadar request used.**
- Stored event: source `live`, 13009 **23 min late at DGR (Durgapur)**, reported 23:57:48, received 23:58:19.
- Assessment from it: YELLOW, miss chance 16% typical / 20% pessimistic (N=3,459, station_horizon_delay),
  data fresh, `is_simulated` false, source `live`.
- A real alert was sent ("RAAHI YELLOW: 13009 to 14205 at BE", no `[SIMULATED]` tag); one `FogAlerts` row,
  `published`. Afterwards the trip was set to `DONE`.

Limits: RailRadar positions are crowdsourced (a best estimate); live data exists only while a train runs;
the free plan allows 500 requests a month. The demo does not depend on it: section 1 used the simulator only.
