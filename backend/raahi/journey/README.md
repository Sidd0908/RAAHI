# journey (Person 2)

Journey planning, timetable routing and the recovery engine.

Planned scope, from the blueprint:
- Timetable ingestion, station index and a single time-handling utility (overnight and multi-day trains).
- Timetable search (Connection Scan or RAPTOR) over the schedule, with transfer buffers.
- Recovery: alternative itineraries, ranking and the decision window.
- Deterministic disruption simulator for the demo.

Calls the intelligence library for delay and risk results; does not recompute them.
