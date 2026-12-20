# RAAHI · Fog Mode

**Know early if you'll miss your connecting train, and what to do about it.**

Every winter, fog makes trains across North India run hours late. Passengers booked on two trains,
for example Howrah to Bareilly and then on to Delhi, only find out at the platform that their
connection has gone. RAAHI watches the first train and works out how likely you are to miss the
second, using how this train and this station actually behaved in the past. Before it's too late,
it tells you which backup train to take and by when you need to decide.

**Try it live:** https://main.d2jtldl3o0f5xb.amplifyapp.com
(works on a phone too; train positions on the public site are simulated and clearly labelled)

![RAAHI trip status: connection risk, decide-by time, what-if slider and backup trains](docs/images/trip-everyday.png)

---

## Try it in 30 seconds

1. Open the live link and click **+ Add a trip**. The form is already filled with the demo journey:
   train **13009** from Howrah (HWH), change at Bareilly (**BE**), train **14205** to Delhi (DLI).
   Pick a travel date and press **Validate & Track Journey**.
2. You land on **Trip status**: the risk level, the chance of missing the connection, and a
   *decide by* time.
3. Scroll to the **What-If Delay Explorer** and drag the slider to +60 min. ORANGE turns RED.
   It's a preview only; nothing is saved or sent.
4. In the **Disruption Simulator**, press **Inject Delay Spike**. The AWS alert checker re-assesses
   the trip within seconds, and the alert shows up under **Alerts**.
5. Tap the round chat button and ask *"Will I make my connection?"* or *"What should I do if I miss it?"*.

No sign-up. Leave the email field empty: on the public site, alert emails only go to the project
owner, and everyone else sees their alerts in the app.

## What it does

| | |
|---|---|
| **Honest miss chance** | Two numbers, typical and pessimistic, plus how many past runs they are based on (`N = 30` means 30 real runs of this train on this stretch). When a train has too little history, RAAHI says so and uses similar trains into the same station. |
| **Four plain levels** | GREEN, YELLOW, ORANGE, RED, each with a one-line meaning and a *decide by* time before the first backup train leaves. |
| **Backup trains** | The next services from the transfer station to your destination, with departure and arrival times. |
| **Calm alerts** | An email only when the risk goes **up**. No repeats, a 10-minute cooldown, one "updates stopped" notice if the train goes silent, and an all-clear when things recover. |
| **Data age, always shown** | Every risk says how old its train report is. Old data makes the pessimistic case worse, never better. |
| **Mode B: find trains** | Don't know your trains yet? Give origin, destination and date, and RAAHI ranks journeys with up to two changes, each with its transfer risk. |
| **Ask RAAHI** | A small chat helper that answers in plain English, Hinglish or Hindi: *why is it orange?*, *which backup is best?*, *what if it gets 2 hours later?* |
| **Simulator** | Make a train late on purpose to see the whole loop work. Simulated data is always tagged `[SIMULATED]`. |

## Two looks: Everyday and Midnight Express

<table>
  <tr>
    <td width="50%"><img src="docs/images/home-christmas.png" alt="My Trips home screen in the Midnight Express theme" /></td>
    <td width="50%"><img src="docs/images/trip-christmas.png" alt="Trip status in the Midnight Express theme" /></td>
  </tr>
  <tr>
    <td align="center"><sub><b>My Trips:</b> active journeys, decide-by time and latest alerts</sub></td>
    <td align="center"><sub><b>Trip status:</b> risk gauge, what-if slider and backup trains</sub></td>
  </tr>
</table>

<sub>These screenshots are from the design preview, which uses sample trains and numbers (the
banner on each page says so). The live app shows only what the API returns.</sub>

## Do the numbers hold up?

We checked the model against trains it had never seen: history from 1 to 20 September 2024, test
cases from 21 to 30 September, **56,623** real train pairs, train A's delay read 2 hours before it
reached the transfer station. Full method and caveats:
[`docs/reports/backtest.md`](docs/reports/backtest.md).

| Level RAAHI showed | Cases | Actually missed |
|---|---|---|
| GREEN | 34,678 | 1.0% |
| YELLOW | 7,415 | 5.2% |
| ORANGE | 4,468 | 14.3% |
| RED | 10,062 | 54.6% |

- The typical miss chance beats a constant base-rate guess by **41%** (Brier score 0.0624 vs 0.1063).
- It leans toward warning you: the connecting train is often late too, which saves some connections
  RAAHI flagged. That is the safe side, by design.
- The data is from September (monsoon), so fog-season risk is likely higher than these numbers.

## How it works

```mermaid
flowchart LR
    U([Passenger]) -->|web app| W[Amplify Hosting<br/>React site]
    W -->|HTTPS| G[API Gateway<br/>HTTP API]
    G -->|trips, stations, routes,<br/>simulator| A[Lambda: web API]
    G -->|risk, what-if,<br/>alerts, Ask RAAHI| E[Lambda: evaluate-trips]
    A -->|DisruptionInjected| B[EventBridge]
    B -->|every 15 min + on events| E
    A --- D[(DynamoDB<br/>trips · status · alerts)]
    E --- D
    E -->|delay history| S[(S3<br/>compiled artifacts)]
    E -->|RailRadar key| P[SSM Parameter Store]
    E -->|only when risk goes up| N[SNS email]
```

1. **Delay history.** 1.28 million real delay records from September 2024 are compiled into compact
   distributions: how much later a train usually gets between two points, by train, station and zone.
2. **Risk.** For a connection, RAAHI combines the latest report of train A (live or simulated) with
   that history to get the typical and pessimistic chance of missing train B, after the time you
   need to change platforms (8 to 50 min, depending on the station).
3. **Alert loop.** An AWS Lambda re-checks every active trip every 15 minutes and immediately when the
   simulator reports a delay. It decides whether to alert with a small, tested policy
   ([`docs/ALERT_POLICY.md`](docs/ALERT_POLICY.md)) and keeps an alert history per trip.
4. **Web app.** React + TypeScript, with a second Lambda serving trips, station search, route
   planning (RAPTOR) and the simulator.

**AWS services:** Lambda (Python 3.12, arm64), API Gateway HTTP API, DynamoDB, EventBridge, SNS, S3,
SSM Parameter Store, CloudWatch Logs, Amplify Hosting. Everything is defined in
[`infra/template.yaml`](infra/template.yaml) (AWS SAM) and [`infra/web.yaml`](infra/web.yaml).

## Honesty and safety rules

- **Never pretend.** Simulated reports are labelled, and alerts built on them start with `[SIMULATED]`.
- **No invented numbers.** If there isn't enough history, RAAHI falls back to the gap in minutes and
  says the probability is unavailable.
- **Decision support only.** RAAHI does not book tickets or confirm seats; every alert says to check
  NTES or the station before acting.
- **Why Ask RAAHI isn't an LLM:** Amazon Bedrock wasn't available on our account. Instead the helper
  is rule-based. It only repeats facts RAAHI has already computed for your trip, so it can't make
  up a train or a time. It reads only, and questions aren't logged. See [`docs/ASSISTANT.md`](docs/ASSISTANT.md).
- **Public-site limits:** alert emails go only to the owner's address, at most 30 active trips,
  every web trip deletes itself after 24 hours, and the API is rate-limited.

## Data and its limits

| Data | What we use it for | Limits |
|---|---|---|
| Indian Railway Network and Delays dataset (timetable + September 2024 delays) | Timetable, stations, delay history | One month of data, monsoon not fog season; the timetable has no running-day masks, so some backups need a "check it runs on your date" note |
| RailRadar live train API | Live positions for real trips | Free tier, 500 requests a month, so live polling is limited to a few trips |
| Simulator | The demo and the public site | Clearly labelled; never mixed with live data |

The raw data is not committed. It goes in `data/raw/Indian-Railway-Network-and-Delays/`
([`docs/DATA_DICTIONARY.md`](docs/DATA_DICTIONARY.md)).

## Run it yourself

You need Python 3.12 and Node 20+. The backend uses only the Python standard library (plus `boto3`
on AWS).

```bash
git clone https://github.com/Sidd0908/RAAHI.git
cd RAAHI

# 1. Put the dataset in data/raw/Indian-Railway-Network-and-Delays/, then build the delay history
python scripts/intelligence/prepare_delay_data.py
python scripts/intelligence/build_delay_distributions.py

# 2. Local API on http://127.0.0.1:8000
cd backend && python -m raahi.api.server

# 3. Web app on http://localhost:5173 (new terminal)
cd apps/web && npm install && npm run dev
```

No network? [`scripts/intelligence/offline_demo.py`](scripts/intelligence/offline_demo.py) runs the
whole alert loop on your laptop with in-memory tables.

### Tests

```bash
python -m pytest backend/tests -q        # 271 tests
cd apps/web && npm test                  # 29 tests
```

### Deploy and roll back

- Deploy: [`infra/README.md`](infra/README.md) (`sam deploy` for the API, Amplify for the site)
- Roll back: [`docs/ROLLBACK.md`](docs/ROLLBACK.md)
- Demo script, including a network-off run: [`docs/REHEARSAL.md`](docs/REHEARSAL.md)

## Repository map

```
apps/web/                   React + TypeScript web app
backend/raahi/intelligence/ delay history, risk, alert policy, evaluator, live feed, Ask RAAHI
backend/raahi/journey/      timetable, station index, route planning, recovery, simulator
backend/raahi/api/          the web app's API (local server and Lambda)
backend/handlers/           AWS Lambda entry points
backend/tests/              backend tests
scripts/intelligence/       data preparation, backtest, demo tools
infra/                      AWS SAM templates and deploy notes
docs/                       architecture, contracts, alert policy, reports
```

## Team

Built for **Winter Hacks** (WeMakeDevs × AWS) by two developers:

- **Sidd** ([@Sidd0908](https://github.com/Sidd0908)): delay intelligence, risk model, alerts,
  Ask RAAHI and the AWS setup
- **Shivam** ([@Shivamd0608](https://github.com/Shivamd0608)): journey planning, recovery, the web
  app and its API

## What's next

- Winter fog data, so the risk reflects the season it's built for
- Running-day masks in the timetable, so every backup train is certain to run on your date
- More live trains once a bigger RailRadar quota is available
- SMS or WhatsApp alerts for passengers without email
- A language model for Ask RAAHI, used only to rephrase facts RAAHI has already checked

---

<sub>RAAHI is a hackathon prototype for decision support. It does not book tickets, check seat
availability or guarantee connections. Always confirm with NTES or the station.</sub>
