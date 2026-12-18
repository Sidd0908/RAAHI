# Demo rehearsal, including the network-off run (Phase 5)

Roadmap v3 exit gate for Phase 5: three rehearsed runs, one of them with the network off, and the
regression tests pass. This page is the script for all three. Every status report in the demo is
SIMULATED and every alert starts with `[SIMULATED]`; the live RailRadar feed is never part of a
rehearsal (it may have no running train at demo time and its quota is 500 requests a month).

## Before any rehearsal (with network, once)

1. `git pull` on main, then `python -m pytest backend/tests -q`: everything passes.
2. `python scripts/intelligence/validate_artifacts.py`: all checks pass (delay history and alert policy).
3. Web app (Person 2): `cd apps/web && npm install && npm test && npm run build`, so nothing has to be
   downloaded later.
4. The local data must be on the laptop: `data/raw/Indian-Railway-Network-and-Delays/` (timetable) and
   `data/compiled/` (delay history). Both are needed with the network off.

## Run 1 and run 2: online, on AWS (the real demo)

Same flow both times; the second run is the timing check.

1. Person 2's app creates the trip (13009 Howrah to Bareilly, then 14205 to Delhi) and uses its
   simulator: a normal update at LKO, then a delay jump.
2. The jump sends `DisruptionInjected` to EventBridge; the `evaluate-trips` Lambda assesses the trip
   within seconds and emails one `[SIMULATED]` alert with the next services.
3. The app's alert panel shows the same alert (`GET /api/trips/{id}/alerts`), and the what-if slider
   calls `POST /api/risk`.
4. After the run, set the trip to DONE so the 15-minute schedule leaves it alone, and check that
   0 trips are ACTIVE.

Expected: one email per level change, never a repeat; the data age is shown next to the risk.

## Run 3: network off

Turn off Wi-Fi (or unplug the network) **before** starting, then:

1. Alert loop, Person 1:

   ```
   python scripts/intelligence/offline_demo.py --outbox demo_outbox
   ```

   The script blocks every network connection itself, builds the trip from the local timetable,
   runs the real evaluator and alert policy on the compiled delay history, and prints each alert that
   would be emailed (saved as text files in `demo_outbox/`). Four scenarios, in this order on screen:

   | Scenario | What happens | Alerts (all `[SIMULATED]`) |
   |---|---|---|
   | A normal feed, small delay | GREEN, miss chance about 3%, with N | none |
   | B delay creeping up | YELLOW, ORANGE, then RED as the delay grows; same state twice sends nothing | 3, once each |
   | C patchy feed | data ages from fresh to stale to silent; then a jump | YELLOW, "updates have stopped", RED |
   | D recovery | ORANGE, then two GREEN evaluations | ORANGE, all clear |

   The last line must read `A: OK, B: OK, C: OK, D: OK`. Add `--scenario C` to show one scenario.

2. App, Person 2 (local API in memory, no AWS):

   ```
   set RAAHI_STORAGE=memory          (PowerShell: $env:RAAHI_STORAGE="memory")
   python backend/raahi/api/server.py --port 8000
   cd apps/web && npm run preview
   ```

   Checked offline on 19 Dec 2026 with the network blocked: health, create trip, normal update
   (GREEN 3%) and a 70-minute jump (RED 90%) all work, risk marked simulated. The alert history
   endpoint answers "unavailable" in memory mode, which is honest; the alert emails for this run are
   the outbox from step 1.

## What Person 2 still needs to check (network off)

- The UI shows an "offline" or "unavailable" state, not a blank panel, when the AWS alert history
  (`VITE_ALERTS_API_BASE_URL`) or `POST /api/risk` cannot be reached.
- No font, icon or script is loaded from the internet (today none is; keep it that way).
- `npm run preview` serves the built app with the network off.

## If something fails during the demo

| Symptom | Fallback |
|---|---|
| AWS or email slow | Show run 3 (network off): same code path, alerts in the outbox |
| No email arrives | The app's alert panel and the Lambda log show the alert; the history row says `failed` if SNS failed, and it is retried on the next run |
| Live train data absent | Expected: the demo uses the simulator only, marked `[SIMULATED]` |
