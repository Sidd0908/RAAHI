# intelligence (Person 1)

Historical data processing, prediction engine, delay intelligence, weather intelligence and risk assessment.

Planned scope, from the blueprint:
- Ingest and clean the September 2024 delay records into one observation table.
- Empirical delay distributions (P50, P80, P90, N) per train and station, with a fallback hierarchy.
- Weather context along the route (visibility bands, fog scenario toggle labelled as an assumption).
- Transfer risk: slack, P(miss) with sample size, label and reasons.
- Counterfactual backtest of the risk engine.

Exposes results to the journey and API layers only through the contracts in `docs/API_CONTRACTS.md`.
