# data

| Folder | Contents | Committed |
|---|---|---|
| `raw/` | Original dataset files, never edited | No |
| `interim/` | Cleaned intermediate tables | No |
| `processed/` | Analysis-ready tables | No |
| `compiled/` | Compact schedule and quantile files for the backend | No |
| `samples/` | Small mock JSON fixtures that match the contracts | Yes |

Large files live in S3 or documented storage. Record dataset provenance in `docs/DATA_DICTIONARY.md`.
