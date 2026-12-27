# LMNOP — shared contract (backend ⇄ frontend ⇄ agent)

LMNOP is an agent inside the cicd app. On the schedule set in its console tab (default:
daily at 09:00 UTC; see `GET /api/lmnop/schedule`) it reads Roadrunner
(Woodpecker + Dagger) history, finds the pipelines that hurt the fleet most —
flaky, high failure rate, very slow, or hogging the queue — and opens fix PRs.

**Hard rule: at most ONE new LMNOP PR per repo per UTC day**, however many runs
the day has. No global cap: 10 bad repos → up to 10 PRs. Also never more than one *open* LMNOP PR per repo at a
time (a still-open PR may receive follow-up commits instead).

Identity: GitHub App `lmnop` (bot login `<app-slug>[bot]`), env `LMNOP_APP_ID`,
`LMNOP_APP_KEY_B64` (PEM, base64, single line); installation looked up per repo
owner (Exowatt-Labs, Exowatt-EMS, Exowatt-ExoDyne). Model: gateway Opus (latest
= Opus 5.5) at high effort, via the per-app key the platform mints from `llm:`.

## API (all under `/api/lmnop`, SSO/Bearer like the rest of `/api`; JSON)

`GET /api/lmnop/summary`
```json
{
  "enabled": true,                    // runs on its own: LMNOP_ENABLED and the schedule isn't paused
  "schedule": "0 9 * * *",            // the stored schedule as cron, UTC; "" when paused
  "next_run_at": "2026-10-26T09:00:00Z", // next slot; the next 15-min tick when a run is due now; null = none
  "last_run": RunSummary | null,
  "window_days": 7,
  "totals": { "runs": 12, "prs_opened": 31, "prs_merged": 20, "repos_touched": 17,
              "prs_closed_stuck": 2 },  // additive: closed by refresh-prs as stuck
  "today": { "date": "2026-10-25", "prs_opened": 3, "repos_with_pr_today": ["Exowatt-Labs/bingo"] },
  "github_app": { "configured": true, "slug": "exowatt-lmnop" },
  // additive (run schedule):
  "schedule_mode": "paused" | "every_n_hours" | "daily" | "weekly",
  "schedule_description": "Daily at 09:00 UTC",
  "switched_off": false,              // LMNOP_ENABLED=false: nothing runs, not even Run now
  "run_requested_at": "…Z" | null, "run_requested_by": "farce@exowatt.com" | null,
  "next_tick_at": "…Z", "tick_minutes": 15,
  // additive (parallel runs): repo workers at once, each one's time box, the run's hard cap
  "parallel": 4, "repo_minutes": 25, "run_minutes": 45
}
```

`GET /api/lmnop/schedule` → `Schedule` (everyone; `can_edit` says whether the caller may change it)
```json
Schedule = {
  "mode": "paused" | "every_n_hours" | "daily" | "weekly",
  "every_hours": 6,                   // 1 | 2 | 3 | 4 | 6 | 8 | 12 (every_n_hours: hours divisible by N, from 00:00 UTC)
  "hour_utc": 9,                      // daily / weekly
  "weekday": 0,                       // weekly; 0 = Monday … 6 = Sunday
  "description": "Every 6 hours" | "Daily at 09:00 UTC" | "Weekly on Mon at 09:00 UTC" | "Paused",
  "cron": "0 */6 * * *",              // "" when paused
  "enabled": true,                    // LMNOP_ENABLED (hard kill switch on top of the schedule)
  "next_run_at": "…Z" | null,         // same rule as the summary's
  "next_slot_at": "…Z" | null,        // the next slot itself
  "next_tick_at": "…Z", "tick_minutes": 15,
  "due": false,                       // the next tick starts a run
  "running_run_id": 12 | null,        // a run in progress: nothing else starts meanwhile
  "run_requested_at": "…Z" | null, "run_requested_by": "…" | null,
  "updated_by": "farce@exowatt.com" | "default", "updated_at": "…Z",
  "can_edit": false,                  // the caller is in LMNOP_ADMIN_EMAILS (and the DB is reachable)
  "history": [{ "at": "…Z", "actor": "…", "action": "schedule" | "run_now" | "cancel_run_now", "detail": {} }],
  "problem": null | "DATABASE_URL not configured: …"
}
```

`PUT /api/lmnop/schedule` body `{ "mode", "every_hours"?, "hour_utc"?, "weekday"? }` → `Schedule`.
LMNOP admins only (`LMNOP_ADMIN_EMAILS`, SSO e-mail; bots never): else **403**. 422 on
out-of-range values, 503 without a database. Audited. Applies from the next slot (a slot
that passed before the change is never caught up). Saving the current schedule is a no-op.

`POST /api/lmnop/run-now` → `Schedule` with `run_requested_at` set: the next tick (≤ 15 min)
starts a run (trigger `manual`), whatever the schedule, paused included. Idempotent while
pending. 403 non-admin; **409** while a run is in progress or when switched off.
`DELETE /api/lmnop/run-now` withdraws a pending request (403 non-admin). Both audited.

`GET /api/lmnop/runs?limit=30` → `{ "runs": RunSummary[] }`
```json
RunSummary = {
  "id": 12, "started_at": "…Z", "finished_at": "…Z" | null,
  "status": "running" | "succeeded" | "failed" | "partial",
  "trigger": "cron" | "manual",
  "candidates": 9, "prs_opened": 4, "skipped": 5,
  "model": "claude-opus", "cost_usd": 3.12 | null,
  "summary": "markdown, written by the agent at the end of the run" | null,
  // additive:
  "slot_at": "…Z" | null,             // the schedule slot a cron run covers
  "requested_by": "…" | null          // who pressed Run now (trigger manual)
}
```

`GET /api/lmnop/runs/{id}` → `RunSummary & { "findings": Finding[], "prs": Pr[], "log": [{"at":"…Z","msg":"…"}] }`

`GET /api/lmnop/findings?window_days=7` → live analyzer output (no LLM):
```json
{ "generated_at": "…Z", "window_days": 7, "findings": Finding[] }
Finding = {
  "repo": "Exowatt-Labs/bingo",
  "kind": "flaky" | "failing" | "slow" | "queue_hog",
  "score": 0.0-100.0,                // ranking within the window
  "headline": "fails 38% of runs; 6 fail→pass reruns on the same commit",
  "metrics": {
    "runs": 54, "fail_rate": 0.38, "flake_count": 6,
    "p50_duration_s": 240, "p95_duration_s": 1310,
    "queue_wait_p95_s": 95, "ci_minutes": 812,
    "worst_step": "test" | null
  },
  "sample_pipelines": [{ "number": 411, "status": "failure", "url": "https://ci.dev.exowatt.com/repos/10/pipeline/411" }],
  "eligible_today": true,            // false when a PR was already opened today or one is still open
  "blocked_reason": null | "pr_opened_today" | "open_pr_exists"
    // additive: the review cooldown (LMNOP_REVIEW_COOLDOWN_HOURS, docs/lmnop.md rule 7): a worker
    // logged "<repo>: no PR — …" for it, or refresh-prs closed its LMNOP PR as stuck, recently
    | "reviewed_recently" | "closed_stuck_recently"
}
```

`GET /api/lmnop/prs?limit=100` → `{ "prs": Pr[] }`
```json
Pr = {
  "repo": "Exowatt-Labs/bingo", "number": 88, "url": "https://github.com/…/pull/88",
  "title": "LMNOP: …", "opened_at": "…Z", "day": "2026-10-25",
  "state": "open" | "merged" | "closed",
  "kinds": ["flaky"], "run_id": 12, "ci_state": "success" | "failure" | "pending" | null,
  // additive
  "branch": "lmnop/2026-10-25-fix" | null, "closed_at": "…Z" | null,
  "close_reason": null | "conflict" | "red_ci" | "stale"  // set when LMNOP closed it as stuck
}
```

`GET /api/lmnop/backronym?not=<index>` → `{ "index": 7, "text": "LMNOP Mends Nightly Obstinate Pipelines", "words": ["LMNOP","Mends","Nightly","Obstinate","Pipelines"] }`
Recursive backronyms: the first word is always LMNOP itself (like GNU / npm).
Server picks a random entry different from `not`. The frontend also bundles the
same list so it works offline / in demo mode.

## Agent CLI (what the agent calls; the only sanctioned way to open PRs)

Run from anywhere in the CT: `uv run --directory /opt/cicd/backend python -m app.lmnop <cmd>`

- `run-start [--trigger cron|manual]` → prints `{"run_id": N, "trigger", "attached", "parallel", "repo_minutes", "started_at", "finish_by", "hard_stop_at", …}`: attaches to the run the 15-minute tick gate opened (`LMNOP_RUN_ID`) or to any run in progress. With none, `cron` opens a run only when one is due, else prints `{"not_due": true, "next_run_at"}` (or `{"paused": true}`) and the agent stops; `manual` opens one outside the schedule. `"already_done"` is always `false` now (kept for old prompts).
- `tick-gate` → the schedule gate `agents/lmnop/bin/tick` runs before any model call: opens the due run and prints its id (exit 0), or exits 4 (not due). Not for the agent.
- `schedule` → the schedule and what the next tick would do (read-only).
- `findings [--window-days 7] [--json]` → ranked Finding[] (eligible ones first).
- `logs <repo> <pipeline_number> [--step NAME] [--tail 400]` → failing step logs.
- `token <repo>` → prints a short-lived installation token for that repo's owner (contents/PR write) for `git clone/push`.
- `open-pr --run-id N --repo O/R --branch B --title T --body-file F [--kind flaky ...]` → enforces the per-repo-per-day + one-open-PR gate *before* calling GitHub; on refusal exits 3 with a reason; on success records the PR and prints its URL.
- `refresh-prs` → PR state + head CI from GitHub; merges proven LMNOP PRs, closes stuck ones (conflict / red CI > 24 h / open > 3 days; comment + close + delete branch, `close_reason` in the ledger); prints `{"refreshed", "errors", "merged": [...], "closed": [{"pr", "reason"}]}`.
- `run-log --run-id N "message"` (a worker's no-PR outcome is `"<Owner/name>: no PR — <why>"`: it starts the repo's review cooldown); `run-finish --run-id N --status succeeded|partial|failed --summary-file F`.
