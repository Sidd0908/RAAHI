# Contributing

## Branches

| Branch | Purpose |
|---|---|
| `main` | Integrated, working state. Changes land only through pull requests. |
| `feature/person1-intelligence` | Person 1: data processing, prediction, delay, weather and risk work |
| `feature/person2-journey-recovery` | Person 2: journey planning, routing, recovery, frontend and API |

Both feature branches start from the same initial commit on `main`. For larger pieces of work, branch off your feature branch (for example `feature/person1-quantiles`) and merge back into it.

## Daily workflow

```bash
git checkout feature/<your-branch>
git pull
# work, then commit small coherent changes
git add -A
git commit -m "intelligence: build delay quantile table"
git push
```

Keep your branch current with `main` to catch integration problems early:

```bash
git fetch origin
git merge origin/main
```

## Pull requests

1. Open a pull request from your feature branch into `main`.
2. Fill in the pull request template.
3. The other developer reviews any change that touches shared files: `docs/API_CONTRACTS.md`, `infra/`, `data/samples/` or root config.
4. Merge once checks pass and the reviewer approves.

## Rules

- Stay inside your own folders. If you need a change in the other person's area, ask or open a pull request they review.
- Contract changes go to `docs/API_CONTRACTS.md` first, then the code.
- Raw data in `data/raw/` is immutable and is not committed. Large generated files go to S3 or documented storage, not git.
- Never commit secrets, `.env` files or absolute paths.
- Pin runtime versions and commit lockfiles when dependencies are added.
- Commit messages start with the area: `intelligence:`, `journey:`, `api:`, `web:`, `infra:`, `docs:`.
