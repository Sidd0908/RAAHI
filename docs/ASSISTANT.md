# Ask RAAHI: the in-app helper

A small floating chat (round button, bottom-right, on every screen) that answers a passenger's
questions about their own journey and about using the app. It opens a mini chat window on top of
the current page and never navigates away.

| Part | Where | Owner |
|---|---|---|
| Answers, `POST /api/assistant` | `backend/raahi/intelligence/assistant.py`, route in `backend/handlers/evaluate_trips.py` | Person 1 |
| Chat widget | `apps/web/src/components/AskRaahi.tsx` + `AskRaahi.css` (new files, self-contained) | Person 1 builds, Person 2 mounts |

## Why it has no language model (yet)

Amazon Bedrock is not enabled on the project's AWS account: every model call is refused with
"Operation not allowed" (checked 18 and 19 Dec 2026 with several Bedrock models, ap-southeast-2).
So the helper is rule-based: it recognises the question by keywords and answers with plain-language
templates filled with the trip's verified data. It can never invent a delay, a train, a time or a
route. If Bedrock is enabled later, a model may only reword these answers (same facts), as a
separate, optional step; the rule-based answer stays the fallback.

## Any trip, not just the demo

The widget sends the `trip_id` of the journey on screen. The server reads THAT trip's own stored
data: the trip, its latest status report (live reports for a live trip, simulated ones for a
simulated trip), its risk recomputed with the alert loop's code, its stored backup trains and its
alert history. Tested on several different trips (live, simulated, no report yet, unknown id) in
`backend/tests/intelligence/test_assistant.py`.

## Mounting the widget (Person 2): 2 lines in `App.tsx`

```tsx
import { AskRaahi } from "./components/AskRaahi";
// ...as the last child of <div className="app-shell">, after </main>:
<AskRaahi tripId={trip?.trip_id ?? null} isOffline={isOffline} />
```

Mounted once at the root, the conversation survives switching between Mode A and Mode B; a
different trip starts a new conversation. API address: `VITE_ASSISTANT_API_BASE_URL`, else
`VITE_RISK_API_BASE_URL`, else the deployed AWS API.

Widget behaviour: round button bottom-right (orange dot when an answer arrives while minimised);
chat window 360 x 540 px, full screen on phones; Esc or the minimise button closes it; suggestion
chips change with each answer (follow-ups); typing dots while waiting; "The helper is unavailable
right now" on any error or timeout (12 s); disabled with a message when offline. Answers are shown
as text, never HTML. A simulated trip shows ONE "Simulated data" tag per answer; a what-if answer a
"What-if" tag. No external fonts or scripts.

## Endpoint

`POST /api/assistant` on the same HTTP API as `/api/risk`. CORS `*`. Reads only: no table writes,
no email, no events. The question is not logged.

Request:

```json
{"question": "and the next one?", "trip_id": "trip-06d80d4a", "context": {"last_intent": "backup"}}
```

| Field | Required | Rules |
|---|---|---|
| `question` | yes | text, 1 to 500 characters |
| `trip_id` | no | 1 to 64 letters, digits, `-` or `_`. Without it only app-help questions can be answered |
| `context.last_intent` | no | the previous answer's `context.last_intent`, for follow-ups ("why?", "and the next one?", "tell me more"). Unknown values are ignored |

Response `200`:

```json
{
  "summary": "Your connection to 14205 at Bareilly is at risk, so keep a backup ready.",
  "details": [
    "The chance of missing 14205 is real: 31% normally, 40% if things go badly, based on 671 similar past trips.",
    "13009 was 45 min late at LKO (12 min ago).",
    "13009 should reach Bareilly around 22:52 (34 min late), or as late as 00:22 on 23 Dec in a bad case."
  ],
  "answer": "<summary and details joined with new lines>",
  "intent": "risk",
  "is_simulated": true,
  "is_what_if": false,
  "notice": "Simulated train positions (demo), not live data.",
  "facts_used": [{"name": "risk_label", "value": "ORANGE", "source": "risk model"}, "..."],
  "suggestions": ["Why?", "What should I do?", "Is my change time enough?"],
  "context": {"last_intent": "risk"},
  "trip_id": "trip-06d80d4a",
  "engine": "rules"
}
```

- `summary`: one plain sentence, shown first. `details`: the supporting facts, one per line.
- `is_simulated` / `notice`: the trip uses simulated positions. Show it once per answer (the
  widget's tag), not inside the text.
- `facts_used`: every number or name in the answer and where it came from.

Errors `400` (`{"error", "message"}`): `INVALID_JSON`, `MISSING_FIELD`, `QUESTION_TOO_LONG`, `INVALID_TRIP_ID`.
An unknown `trip_id` is not an error: the answer says the trip was not found.

## What it can answer

| Intent | Example questions (English, Hinglish, Hindi) | Built from |
|---|---|---|
| `risk` | "Will I make my connection?", "train chhoot jayegi kya", "मेरी ट्रेन छूट जाएगी क्या?" | latest status + risk recomputed now |
| `summary` | "Summarise my trip" | trip, status, risk, best backup, alerts on/off |
| `worry` | "Should I worry?" | risk level, best backup |
| `why` | "Why?", "kyun?" | the risk model's own inputs, in plain words |
| `backup`, `backup_more` | "What should I do if I miss it?", then "and the next one?" | stored backup trains, decide-by time |
| `recommend` | "Which train is best?", "konsi train lu" | first backup that works; checks the bad case |
| `deadline` | "When do I need to decide?", "kab tak" | first backup's departure minus the minimum change time |
| `buffer` | "Is my change time enough?" | scheduled gap, change time, expected spare time |
| `eta` | "When will it reach?" | scheduled arrival plus the predicted delay (typical and bad case) |
| `status` | "Where is my train?", "kitna late hai" | latest status report |
| `whatif` | "What if it gets 30 more minutes late?", "agar 1 ghanta aur late ho" | the same risk code with the extra delay (max 720 min), labelled what-if |
| `data_age`, `alerts`, `simulated` | "How old is the data?", "Did you email me?", "Is this real?" | data age, alert history, trip source |
| `help_levels` | "What does ORANGE mean?" | the alert thresholds |
| `help_create`, `help_mode_b`, `help_whatif`, `greeting` | "How do I add a trip?" | fixed help text |
| `unknown` | anything else | an honest "I can't answer that" plus suggestions |

A trip question without a trip (or with an unknown trip) gets `<intent>_no_trip` and explains how
to create one. Hindi and Hinglish questions are understood but answered in English (assumption:
fine for the demo).

## Safety rules (tested)

- Facts come only from the tables and the risk library for the given `trip_id`; the question
  never changes which facts are read.
- The question is data, never instructions: matched against keyword lists and a number pattern
  only, never echoed, executed, stored or logged.
- Simulated trips are always flagged; live trips never are. What-ifs are always flagged and change
  nothing.
- If the delay history is not loaded, the answer uses the trip's last stored check and says when it
  was made, or says it can't answer. It never guesses.
- No backup train is ever named that is not in the trip's stored timetable candidates.
