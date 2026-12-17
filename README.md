# RAAHI

Railway journey intelligence and recovery. RAAHI plans a multi-train journey, estimates how likely each connection is to be missed using historical delay patterns and weather context, and rebuilds the journey when a connection becomes unsafe.

This repository is a monorepo for a two-person hackathon team. It currently contains structure and documentation only. No application code has been written yet.

> **Layout note:** the folder structure is derived from the project blueprint (v2) and team roadmap (v3), adapted to the ownership split below. Treat it as a starting assumption. Change it by pull request once both developers agree.

## Repository layout

```
RAAHI/
├── apps/
│   └── web/                  Person 2  React + TypeScript frontend
├── backend/
│   ├── raahi/                single Python package for all backend logic
│   │   ├── intelligence/     Person 1  data processing, delay, weather, prediction, risk
│   │   ├── journey/          Person 2  timetable, routing, recovery, simulator
│   │   └── api/              Person 2  main application backend (thin Lambda/API handlers)
│   └── tests/
│       ├── intelligence/     Person 1
│       ├── journey/          Person 2
│       └── api/              Person 2
├── data/                     raw (immutable), interim, processed, compiled, samples
├── scripts/
│   ├── intelligence/         Person 1  data validation, quantile build, backtest
│   └── journey/              Person 2  schedule compilation, smoke tests
├── infra/                    Shared    AWS infrastructure and deploy config
├── docs/                     Shared    architecture, API contracts, data dictionary
└── .github/                  Shared    CODEOWNERS, PR template
```

## Ownership

| Area | Owner | Folders |
|---|---|---|
| Historical data processing, prediction engine, delay intelligence, weather intelligence, risk assessment | Person 1 | `backend/raahi/intelligence/`, `backend/tests/intelligence/`, `scripts/intelligence/`, `data/interim/`, `data/processed/`, `data/compiled/` |
| Journey planning, timetable routing, recovery engine, frontend, main application backend | Person 2 | `apps/web/`, `backend/raahi/journey/`, `backend/raahi/api/`, `backend/tests/journey/`, `backend/tests/api/`, `scripts/journey/` |
| Shared infrastructure, contracts and documentation | Both | `infra/`, `docs/`, `data/samples/`, root config files, `.github/` |

The two areas meet only at the contracts in [`docs/API_CONTRACTS.md`](docs/API_CONTRACTS.md). Person 2 calls the intelligence library for delay, P(miss) and risk results and does not recompute them.

## Getting started

```bash
git clone https://github.com/Sidhant-benara/RAAHI.git
cd RAAHI
cp .env.example .env   # fill in your own values, never commit .env
```

Person 1 works on `feature/person1-intelligence`, Person 2 on `feature/person2-journey-recovery`. See [`CONTRIBUTING.md`](CONTRIBUTING.md) for the branch and pull request workflow.

Runtime versions, dependencies and lockfiles are added by each owner when the first code lands. None are installed yet.

## Project boundaries

RAAHI is a decision-support prototype. It does not book tickets, check seat availability or guarantee connections. Simulated disruptions are always labelled as simulated.
