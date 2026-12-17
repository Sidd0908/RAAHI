# Demo corridor proposal (Person 1, for joint decision)

Phase 1 exit gate: "corridor chosen by intersecting both datasets". This is Person 1's proposal from the delay data. **It is not final until Person 2 confirms the timetable side** (checklist below). Figures come from [`corridor_candidates.md`](corridor_candidates.md) (September 2024 data, buffer profile "different platform" 15/25/35 min).

## Proposed pick: Doon Express into Bareilly, connecting to Ayodhya Express

| | Value |
|---|---|
| Transfer station | **BE Bareilly** (Northern Railway, fog belt) |
| Train A | **13009 Doon Express**, Howrah → Dehradun, passes **Dhanbad (DHN)** before BE |
| A scheduled arrival at BE | 22:18 (clock time; day offset not checked here) |
| Train B | **14205 Ayodhya Express**, Ayodhya Cantt → Delhi |
| B scheduled departure from BE | 23:36, gap 78 min |
| Delay history | A has 30 of 30 September runs recorded at BE; B has 30 runs |
| A delay at BE | median 22 min, P90 113 min |
| Miss share (typical / max buffer) | 27% / 33% |
| Backup departures from BE in the next 4 h | 11 |

Why this one:

1. **Fits the pitch.** It is a night transfer in the North Indian fog belt, which is where the problem is real in winter.
2. **The demo can show both outcomes.** About one run in four or three would have missed the connection, so the data has both safe days and risky days.
3. **Full history.** Both trains ran every day of the month in the data (N = 30). That suggests both are daily services, so risk can use the train's own history (`train_pair` level) and avoid pooled fallbacks.
4. **Recovery has options.** There are 11 other departures from BE in the next 4 hours to rank as alternatives.
5. **Personal hook.** The arriving train starts at Howrah and passes Dhanbad, so the story starts from IIT (ISM) Dhanbad.

## Backups if Person 2's checks fail

| T | Train A | arr | Train B | dep | Gap | N(A) / N(B) | Miss (typ / max) | Backups |
|---|---|---|---|---|---:|---|---|---:|
| LKO Lucknow (NR) | 13152 Kolkata Express | 17:00 | 20402 Lko Bsb SF Express | 18:00 | 60 | 29 / 30 | 28% / 34% | 12 |
| GZB Ghaziabad (NR) | 14521 Dli Umb Express | 13:55 | 12561 Swatantra S Express | 14:50 | 55 | 29 / 30 | 17% / 34% | 11 |
| LKO Lucknow (NR) | 13009 Doon Express | 17:45 | 14205 Ayodhya Express | 19:50 | 125 | 30 / 30 | 20% / 20% | 12 |

Trains numbered 0xxxx (specials) are left out because they may not run in December.

## Person 2 checklist (timetable side)

- [ ] Both legs resolve in the timetable, and the trip prints: HWH → BE on 13009, then BE → DLI on 14205.
- [ ] Day offsets: 13009 leaves Howrah at 20:25, so it reaches BE the next night. Check that the 22:18 arrival and the 23:36 departure fall on the same calendar day.
- [ ] Both trains run daily, or on the demo date.
- [ ] Neither train has placeholder times (the candidate script already excludes the known placeholder trains).
- [ ] Next-service lookup from BE returns real alternatives.

Once both people agree, record the pick in `docs/API_CONTRACTS.md` or the README. That closes this gate item.
