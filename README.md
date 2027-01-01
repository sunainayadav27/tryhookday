# Hookday signal history

Written every hour by `.github/workflows/pull-signals.yml` (on `main`).
Layout and retention are described in `ingest/pull.py`.

- `youtube/` — India trending charts (overall + every category). Kept 30 days.
- `google_trends/` — trending searches for India and each state. Kept 1 year.
- `status.json` — the last run: counts and any errors.
