# AGENTS.md — cicd

CI console at https://cicd.apps.exowatt.com. Generated from
`Exowatt-Labs/app-template-fullstack`, trimmed: no Alembic, no FluxBots example. Read-only over
the CI systems, except the **outage watcher** (`app/watcher/`), which owns the failsafe deploy
switch and keeps its state in the platform Postgres (`services: [postgres]`, transaction pooler:
no session `SET`, no prepared statements, lease row instead of long transactions).

## Layout

```
backend/src/app/
  main.py              FastAPI factory, /preview card, SPA mount (prod only)
  config.py            Settings: upstream URLs + SecretStr tokens; prod guards
  deps.py              app.auth identity (forward-auth headers; DEV_BYPASS_AUTH local only), hub
  schemas.py           THE browser contract — whitelisted fields only
  upstreams/base.py    Upstream: httpx GET, Bearer, TTL cache, request coalescing, health
  upstreams/hub.py     builds the four upstreams (scaleset, woodpecker, tempo, loki)
  services/            runners.py (CONTRACT /api/state + /metrics), pipelines.py (Woodpecker v3),
                       traces.py (Tempo OTLP-JSON + Loki), daggercall.py (dag.call args),
                       overview.py, status.py, webhooks.py (wp-reconciler health), engines.py (Now →
                       Dagger engines: node_exporter per engine VM + Woodpecker agents; ENGINE_HOSTS)
  demo.py              MockTransport speaking the real wire formats (CICD_DEMO_MODE, never prod)
  watcher/             GitHub Actions outage watcher: rules.py (pure; shared with the backtest),
                       backtest.py (+ backtest_results.json), sources.py (githubstatus/GitHub App/
                       Woodpecker), store.py (Postgres), tick.py (sample → hysteresis → actuate),
                       notify.py (Slack; disabled/dry_run/enabled). Scheduled task: every minute.
                       intent.py: lane-intent snapshot (WATCH_INTENT_PATH) + restore of lost lanes.
                       Also: deploy-workflow ledger (watch_gha_workflows: baseline on lane-on, re-enable
                       on lane-off), force_on_outage drill, override expiry, repo-rename following.
                       Per-repo reads on a thread pool paced by the App budget (sources._Budget).
                       lanes.py: Roadrunner-first watched repos (watch_repo_lanes; switch on, GHA
                       deploy pinned off, automatic GHA fallback; docs/roadrunner.md).
  routers/outage.py    Outage Monitor API (state, timeline, backtest, SSO-gated override)
frontend/src/
  pages/               Now (/), Runs, Repos, Repo, RunStory (one run; trace + steps from PipelineDetail),
                       Runners, Outage (Failsafe), analytics: Timing, Lanes, Fleet, ScalesetAnalytics, Engine
  components/          ui (PageHeader, Panel, Stat…), run (RunRow, LiveRunCard, SlotBoard, RecentStrip,
                       RepoGlyph…), Waterfall (trace tree + bars + hover card), LogViewer, status, charts
  index.css            semantic colour tokens (light + dark via <html data-theme>), the only raw hex
  lib/trace.ts         span tree building with Dagger UI hints (unit-tested)
  lib/pages.ts         route-page chunk loaders (router lazy() + sidebar hover/idle prefetch)
  lib/chunkReload.ts   stale chunk after a deploy → one guarded full reload; RouteError offers Reload
  components/QueryErrors.tsx  shell-wide "couldn't load" + Retry when a page query failed with no data
                       (fetchApi bounds reads at 30 s, so nothing waits on a skeleton forever)
```

## Rules

- Never pass upstream JSON straight through; map into `schemas.py` models (Woodpecker
  objects carry agent tokens).
- Tokens are `SecretStr`; never log or return them.
- An unset URL/token must render "not connected yet", not an error.
- UI: sidebar shell + sticky page bar (`PageHeader`/`PageBody`), neutral token surfaces, Exowatt
  orange as the single accent (it means "reached production"), light/dark/system theme. Use the
  tokens (`bg-surface`, `text-muted`, `bg-bar`…), never raw hex in pages. Status always icon + label,
  no horizontal scrollbars (wrap or truncate; the waterfall uses % widths).
- Baseline design = the console revamp (Now / Runs / Repositories / run story, live ribbons, slot board,
  Failsafe deploy-switch grid). 2026-10-07: Felipe first called it "WAY too much", lived with the calm
  simplify pass that replaced it, found that "too plain" and asked for the revamp back ("the last one was
  PERFECT"). Change it incrementally — add features in its visual language, trim a noisy bit when asked —
  never swing to a full rewrite in either direction.
- Validate with `task lint` + `task test`; visual QA in headless Copper with `CICD_DEMO_MODE=true`.
- Watcher DB tests need native Postgres: `CICD_TEST_DATABASE_URL=postgresql://<you>@127.0.0.1:5433/postgres`
  (they create and drop a throwaway database). Never Docker.
- Changing `app/watcher/rules.py` or the fixtures: re-run `uv run python -m app.watcher.backtest --write`;
  `tests/test_backtest.py` fails if the committed results drift, and must keep 0 false positives.

## MBS (Merkle Build Service)

`mbs/` (stdlib-only client + shared verification library, served as the CLI zipapp),
`backend/src/app/mbs/` + `routers/mbs.py` (`/api/mbs/v1`: T0/T1 in-process, S3 CAS, append-only
Merkle ledger, `mbs/verify` statuses, T2 dispatch), the MBS tab (`frontend/src/pages/Mbs*.tsx`,
`components/mbs/`), and `.woodpecker/mbs-verify.yaml` (trusted T2 pipeline; `ci.yaml`/`deploy.yaml`
skip runs that carry `MBS_JOB`). Inert until a repo is enabled on `/mbs/repos`. MBS only ever means
"Merkle Build Service". Docs: `docs/mbs.md`; tests: `cd mbs && python3 -m unittest discover -s tests`
plus `backend/tests/test_mbs_*.py` (PG variants need `CICD_TEST_DATABASE_URL`).

## CI/CD

This repo builds and deploys on **Roadrunner** (Exowatt's Woodpecker + Dagger CI, `.woodpecker/`). Check builds with `gh rr status`, `gh rr watch`, `gh rr logs`, `gh rr rerun` (install: `gh extension install exowatt-oss/roadrunner && gh alias set rr roadrunner --clobber`) — `gh run` only sees GitHub Actions, which is just the automatic fallback here. Console: https://cicd.apps.exowatt.com.
