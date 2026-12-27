# Outage watcher + deploy interlock

**https://cicd.apps.exowatt.com/outage** — watches GitHub Actions and, during an outage,
hands deploys of the enabled repos (`WATCH_REPOS`) to **Roadrunner** — the Woodpecker +
Dagger lane — as their failsafe.

For those repos GitHub Actions is the deploy lane and knows nothing about Roadrunner — no
workflow was changed. Roadrunner does all of the yielding (see [Interlock](#interlock));
this one-way check and target serialization do not guarantee cross-lane exactly-once deployment.

**Roadrunner-primary repos** (new apps from the app templates, onboarded with
`POST /api/roadrunner/repos`) are the other way round: Roadrunner deploys every push and
GitHub Actions only has a manual emergency deploy. They are not in `WATCH_REPOS`, never
switched. Unenrolled primary apps remain alert-only. The two explicitly reviewed/enrolled
apps share the RR-first fallback driver with exact-SHA CI/terminal-ownership authorization
and manual-emergency baseline preservation. See [Roadrunner](roadrunner.md).

## What it watches

One sample a minute (app-platform scheduled task `outage-watch`, `python -m app.watcher tick`):

| Signal | Bad when |
|---|---|
| githubstatus.com — Actions component | `degraded_performance`, `partial_outage` or `major_outage` |
| githubstatus.com — open Actions incident | an unresolved incident *named* for Actions is still `investigating`/`identified` |
| Probe — main push without a deploy run | main's HEAD needs a deploy (not only paths the repo's `ignore=` globs cover — default `**.md` — and, with `paths=`, at least one path the allow-list covers; no `[skip ci]`, not committed by GitHub Actions itself) and its deploy workflow has no run 10 min after the watcher first saw it; for an `after=` repo, no trigger-workflow run 10 min after the push, or no deploy run 10 min after the trigger run succeeded |
| Probe — run stuck in queue | any run in an enabled repo has been `queued` for 15 min (concurrency `pending`/`waiting` excluded; runs queued longer than `WATCH_STUCK_QUEUED_MAX_HOURS` — 2 h in production, 24 h by default — are GitHub zombies and ignored: the 2026-10-07 incident left PR runs queued with no jobs that GitHub would neither cancel nor delete) |

A sample is bad if any signal is bad. A signal that cannot be read is **unknown** and never
counts as bad. Probes use the GitHub App `exowatt-ci-failsafe`.

**Hysteresis:** trip after **3** consecutive bad samples; clear after **15 min** of
uninterrupted healthy samples. A gap of more than 15 min between samples (watcher down)
restarts both counters; it was 5 min until 2026-10-09, shorter than a full-read tick over
170 repos while the lane is on (6–7 min), so an auto trip could never clear. All thresholds are env settings (`WATCH_TRIP_SAMPLES`, `WATCH_CLEAR_MINUTES`,
`WATCH_MISSING_RUN_MINUTES`, `WATCH_STUCK_QUEUED_MINUTES`, `WATCH_STUCK_QUEUED_MAX_HOURS`,
`WATCH_DEPLOY_STALL_MINUTES`).

**Override:** `auto` (follow the signals), `force_on`, `force_off`, `force_on_outage` — the
switch on the Outage Monitor (Google SSO; a confirm dialog asks for a reason; actor + reason
go to the event log; applied immediately, not at the next tick). `force_on_outage` is the
**outage drill**: `force_on`, and the watcher itself disables the GitHub Actions deploy
workflow(s) of every enabled repo that are `active` (never by hand: see
[deploy-workflow ledger](#deploy-workflow-ledger)). Every override **expires** after
`WATCH_OVERRIDE_MAX_HOURS` (default 3 h, from when it was set): the watcher sets `auto`
(actor `watcher`, reason `override expired after 3h`, `override_expired` event + Slack).
Setting the same override again restarts the clock.

## What it does

When the failsafe is **on** (tripped in `auto`, or `force_on`):

1. Sets the Woodpecker repo secret `ci_failsafe_deploy=on` for every enabled repo
   (re-asserted every 10 min).
2. If main's HEAD is not deployed (no successful GitHub deploy run, no `ci/failsafe-deploy`
   success) and nothing is deploying it: cancels GitHub deploy runs **stuck in the queue**
   (≥ 15 min; `in_progress` runs are never cancelled — they own the deploy) and creates a
   manual Woodpecker pipeline on main. A stuck run GitHub never gave a job (a ghost — zero
   jobs, cancel refused with 409) does not hold the hand-off back. Pushes while on also run Woodpecker's
   `.woodpecker/deploy.yaml` directly. Either way the interlock has the last word.
3. **Lost workflow re-trigger.** If every running Woodpecker pipeline for that HEAD has a
   workflow an agent accepted (`running`) whose steps have not started 5 min later
   (`WATCH_DEPLOY_STALL_MINUTES`), it creates one more manual pipeline — never cancelling
   the old one (on Woodpecker 3.18.1 cancelling a workflow still inside `rpc.Init` panics
   the agent and kills every workflow on it). At most 4 pipelines per commit. Cause seen
   live (pcu-platform #6, 2026-10-07): Woodpecker's `rpc.Init` posts the commit status to
   GitHub synchronously with no timeout, and a stalled TCP connection from the lab held
   the deploy workflow for ~17 min after `ci` succeeded. `rpc.Init` posts twice — before
   and after marking the workflow running — so a lost workflow is either `running` with no
   step started, or still `pending` while `/api/queue/info` lists it as running on an agent
   (reproduced live on p3certification #17). A workflow merely waiting for a free agent is
   `pending` and not in the queue's running list, so it is never treated as lost. CT 152's
   `tcp_retries2=8` bounds such stalls to ~2 min, so the re-trigger is the backstop.
4. **Failures that do not go away are not retried.** When the newest failed failsafe pipeline
   for HEAD logged `Container not found for app` (the app was never provisioned or its
   container was deleted), the watcher logs `failsafe_not_retryable` once and creates no more
   pipelines for that commit; a new push is tried again. Before 2026-11-11 such apps
   (bed-heat-storage) got four failing pipelines per commit.

When it turns **off**: `ci_failsafe_deploy=off`, and for the next 60 min a **guard**
cancels queued, first-attempt push runs of the GitHub deploy workflow for commits the
Roadrunner already claimed or deployed (or older ones — they would roll back). Human
re-runs and manual dispatches are never touched.

### Deploy-workflow ledger

2026-10-08/09: a drill agent forced the lane on, disabled the deploy workflows of all
watched repos by hand to simulate an outage, then died; 97 stayed disabled for ~4 h. Now
the watcher owns that cleanup (table `watch_gha_workflows`, `GET /api/outage/workflows`,
the *GHA workflows* row on the Outage Monitor):

- **Baseline** — when the lane turns on (for an override: before sampling, so the tick
  started by the override records it within seconds), one `GET …/actions/workflows/{file}`
  per watched deploy workflow records its state. Anything not `active` (`disabled_manually`,
  `disabled_inactivity`, `not_found` …) was off before the window: **never re-enabled**.
- **While on** — nothing is read. In `force_on_outage` the watcher disables the
  baseline-`active` ones (`PUT …/disable`, `disabled_by=watcher`).
- **Lane off** (auto clear, back to `auto`/`force_off`, override expiry) — each
  baseline-`active` workflow is read once; a disabled one (`disabled_by=agent` if the
  watcher did not do it) is re-enabled (`PUT …/enable`, `gha_workflow_restored` per
  workflow, one `gha_workflows_restored` summary + Slack). A failed enable stays pending,
  is reported as an error and retried every tick (no re-read). At most 100 enables/disables
  per tick. Repos no longer in `WATCH_REPOS` are never touched.

GitHub budget: ~1 read per watched workflow when the lane turns on, ~1 more when it turns
off, plus one `PUT` per workflow actually changed; nothing per tick in between. A
workflow a human disables *during* the window is indistinguishable from an agent's and is
re-enabled at the end: disable it again afterwards.

### Renamed repos

GitHub answers a renamed repo's old name with a redirect (`301`/`307` to
`/repositories/{id}/…`). The watcher's client resolves the new name once, retries there and
keeps the alias for the process (REST, installation lookup, GraphQL); the repo is sampled
and switched as usual (Woodpecker is looked up by the new name) with no error. A
`repo_renamed` event (+ Slack, at most once a day per repo) says to rename it in
`WATCH_REPOS`.

Everything — every sample with every signal's detail, trips, clears, overrides, switch
flips, pipelines created, runs cancelled, failsafe deploys seen, errors — is in Postgres
(`services: [postgres]`) and on the Outage Monitor.

## Interlock

In `exowatt-oss/ci-dagger` ≥ **v0.2.0** (`release --deploy=true`, package `interlock/`). A
failsafe deploy happens only if, read from the GitHub API at that moment:

1. no run of the repo's deploy workflow is queued, in progress, waiting, pending or
   requested — for **any** commit;
2. no successful deploy run exists for this commit or a newer one on main;
3. no `ci/failsafe-deploy` status `success` on this commit or a newer one (SHA-idempotent;
   the lane never rolls itself back), and no fresh `pending` (another failsafe deploy);
4. the commit is on main and at most 50 commits behind it.

Any GitHub API error is a skip (**fail closed**). The order is: check → build + push `:<sha>`
→ per-repo `flock` on VM 153 → re-check → claim (`ci/failsafe-deploy` = `pending`) →
promote `:latest` → final check (GitHub Actions runs read last) → SSM roll →
`ci/failsafe-deploy` = `success`. `:latest` and the target only move behind the interlock.

The remaining window is a GitHub run *created* after the final check (GitHub replaying a
delayed push) for a commit Roadrunner is deploying; the guard above cancels it while
it is still queued.

## Backtest

`backend/src/app/watcher/backtest.py` replays every githubstatus.com update since Jul 8
2026 plus cloud-ems-ui's own Actions history at the 60 s tick through the same rules.
Results are on the Outage Monitor and in `backtest_results.json`; `tests/test_backtest.py`
asserts every labelled Actions outage trips, nothing else does, and the committed results
are current. Refresh the fixtures with `scripts/backtest_fetch.py`.

| | |
|---|---|
| GitHub Actions outages caught | 14 / 14 (Oct 1 retroactive post excluded: undetectable live) |
| Time to trip after GitHub marked Actions | median 2.2 min, max 2.9 min |
| Non-Actions incidents tripped (Copilot, Webhooks, Pages, API …) | 0 / 48 |
| False-positive trips | 0 (20 trips: 19 incidents + our own Oct 6 drill) |

## Notifications

Slack app **CICD App** (`chat:write`, `chat:write.public`), token in the `SLACK_BOT_TOKEN`
runtime secret. Off until the channel exists: set `SLACK_CHANNEL=#ci-alerts`,
`SLACK_ENABLED=true` and — to actually post rather than render into the log —
`SLACK_DRY_RUN=false`.

## Switches

| Switch | Where | Default |
|---|---|---|
| Watcher override | Outage Monitor (`auto` / `force_on` / `force_off` / `force_on_outage`) | `auto` |
| Override expiry | `WATCH_OVERRIDE_MAX_HOURS` (0.25–72) | `3` |
| Actuation | `WATCH_ACTUATE` (manifest env) | `true` (`false` = observe only) |
| Failsafe deploy | Woodpecker repo secret `ci_failsafe_deploy` (owned by the watcher) | `off` |
| Enabled repos | `WATCH_REPOS` (`Owner/name=deploy.yml[\|other.yml][;ignore=…\|;paths=…][;after=…],…`), continued in `WATCH_REPOS_2` … `WATCH_REPOS_20` (same syntax, appended in order, blanks skipped; app-platform caps an env value at 1024 chars) | see `app-manifest.yml` |
| Non-main default branches | `WATCH_BRANCH_OVERRIDES` (`Owner/name=branch,…`); applies to sampling **and** Woodpecker hand-off without changing the recorded `WATCH_REPOS` entry | `central-log-manager=master`, `unused-apps-auditor=master` |
| Slack | `SLACK_ENABLED`, `SLACK_DRY_RUN`, `SLACK_CHANNEL` | off |

### Watching more repos

`WATCH_REPOS` lists every enabled repo with its GitHub Actions deploy
workflow file(s): `Owner/name=deploy-app.yml`, several separated by `|`
(`Owner/name=deploy.yml|legacy-deploy.yml`). A run of any of them counts as a
deploy; runs triggered by pull requests never do. Malformed entries are skipped
and shown as problems on the Outage Monitor, never fatal.

Options follow the workflows, `;`-separated, so the missing-run probe expects a
deploy run exactly when GitHub would start one:

| Option | Use when | Example |
|---|---|---|
| `ignore=glob\|glob…` | the deploy workflow has `on.push.paths-ignore`: copy its globs verbatim (GitHub semantics: `*` stops at `/`, `**` crosses it, `**/*.md` includes top-level files). Replaces the `**.md` default; `ignore=` = no filter | `Exowatt-Labs/feads=deploy-app.yml;ignore=docs/**\|engdocs/**\|exowatt-docs/**\|mkdocs.yml\|docs-requirements.txt\|**/*.md` |
| `paths=glob\|glob…` | the deploy workflow has an `on.push.paths` allow-list instead: copy its globs verbatim, in order (`!glob` negates; the last matching pattern decides). A push gets a deploy run only when at least one changed file passes the list; there is no `**.md` default. Cannot be combined with `ignore=` (GitHub forbids `paths` and `paths-ignore` on one event). A deploy branch other than `main` goes in `WATCH_BRANCH_OVERRIDES` | `Exowatt-Labs/PhiMech=deploy-app.yml;paths=app-manifest.yml\|phimech/**\|docs/**\|site/**\|pyproject.toml\|.github/workflows/deploy-app.yml` + `WATCH_BRANCH_OVERRIDES` `Exowatt-Labs/PhiMech=dev` |
| `after=wf.yml[\|…]` | the deploy workflow runs on `workflow_run` after another workflow (e.g. Tests). The probe then wants a run of that workflow 10 min after the push and, once it succeeded, a deploy run 10 min after it finished; a failed or cancelled trigger owes no deploy. Existing workflow-based probe semantics are unchanged | `Owner/app=deploy-app.yml;after=tests.yml` |
| `after=status:<context>[\|status:<context>…]` | the deploy workflow runs on `status`. Reads the latest commit status for every exact context on the current SHA (not Actions check runs). Missing status is probed after 10 min; pending waits; failure/error owes no deploy and cannot trip the failsafe. All contexts must succeed; the deploy grace starts at the last success timestamp. Do not mix workflows and statuses | `Exowatt-Labs/AutoGen-Fab-Out-Assembly=deploy-app.yml;after=status:ci/woodpecker/push/ci` |

For status callers, unrelated/skipped wrapper runs are **not** deploy evidence. An active
eligible gate or actual deploy/verify job counts as a run; settlement requires both
`deploy / deploy` and `deploy / verify` to succeed. ExoFuse's successful gate with skipped
deploy jobs is healthy only when its production `/api/health` reports the exact run SHA
(`commit`); unreadable health is unknown, not success. This mirrors its already-live skip
without restarting CAD or changing its `gha_first` lane/failsafe switch. Legacy settled
status-wrapper rows are revalidated on every tick; historical wrapper success cannot mask
an undeployed HEAD. The guard recognizes first-attempt `status` deploys as automatic;
manual dispatches and human re-runs remain untouched. Exact-SHA status-caller deploy
history is paginated, so newer unrelated wrappers cannot bury a real deployment. The
guard reads raw active runs separately from qualified probe evidence: an automatic
queued wrapper with no jobs yet is still cancellable once failsafe claims its SHA.
Unreadable live-SHA proof on one skipped wrapper never discards independent successful
deploy/verify jobs. Without independent proof the probe is unknown and new deployments
wait, but raw guard owners are still read and cancelled normally.

Commits whose committer is GitHub Actions itself (`actions-user`,
`github-actions[bot]`, `actions@github.com`) were pushed with `GITHUB_TOKEN`,
which never starts a workflow; the probe expects no deploy run for them (e.g.
System-Sizing's optics-freshness bot).

Before adding a repo:

1. its Woodpecker twin is activated (the watcher looks it up by name and creates
   the `ci_failsafe_deploy` secret, value `off`, on first use);
2. the exowatt-ci-failsafe App is installed on it (installations are looked up
   per org: Exowatt-EMS 168556923, Exowatt-Labs 168650303, Exowatt-ExoDyne 171467725);
3. its `.woodpecker/deploy.yaml` runs the ci-dagger `failsafe` interlock with the
   same workflow list.

GitHub API budget: one installation token serves every repo of an org (15 000
requests/h for Exowatt-Labs, shared with ci-dagger's interlock). A full read of a
repo costs 3–4 requests per tick (HEAD commit, deploy runs, `ci/failsafe-deploy`
status, queued runs), ~300 per minute for 76 repos. So while the lane is off, a
HEAD already *settled* (its deploy run was seen, or Roadrunner deployed
it; kept in `watch_heads`) is read with one GraphQL query for all repos plus its
queued runs: ~95 requests per tick for 76 repos (2026-10-07 measurement). New
HEADs, and every repo while the lane is on or guarding, get the full read — except a
HEAD deployed for good (a successful deploy run, `settled_by = run_ok`, or Roadrunner's
`ci/failsafe-deploy` success), which only needs its deploy runs for the guard.

**Tick speed (since 2026-10-09).** Per-repo reads run on `WATCH_GH_WORKERS` (12) threads
sharing one App client (one installation lookup and one token per org); the database is
written from the tick's own thread. Sequentially, a lane-on tick over 170 repos took 6–7 min
and a light tick ~1 min. Every request goes through a per-installation budget
(`sources._Budget`) fed by each answer's `x-ratelimit-remaining`/`-reset`: at most
`WATCH_GH_MAX_RPS` (12/s, under GitHub's 900 GET/min secondary limit); a tick may burst one
minute of the *sustainable* rate, (remaining − `WATCH_GH_RESERVE`) / seconds to the reset, and
is paced at that rate after; at the reserve (3 000) requests fail fast, so the interlock in
every Roadrunner deploy (same installation) always has budget. Paced reads give up after
`WATCH_TICK_READ_SECONDS` (240 s) and the next tick continues. The tick log line carries
`gh_requests`, `gh_remaining` and `seconds`; the lease (3 min) is renewed between phases.

Repos set to **Roadrunner-first** (`watch_repo_lanes`, see [Roadrunner](roadrunner.md#roadrunner-first-watched-repos))
stay in `WATCH_REPOS` but leave everything on this page: their switch is always on, their
GitHub Actions deploy workflow is pinned off, and they are never probed, handed off, guarded
or baselined by an outage window.

The trip is global: one repo's probe going bad turns the failsafe on for all
watched repos (each Woodpecker deploy still passes its own interlock). The
stuck-queue probe only counts runs waiting on GitHub-hosted runners; a backlog
on self-hosted lab runners is not a GitHub outage. Recipe:
reports/ci-failsafe-2026-10-05/ONBOARDING.md.

Rotate the GitHub App key: generate a new key on the app, then update the
`FAILSAFE_APP_KEY_B64` runtime secret (base64 PEM) and the Woodpecker repo secret
`gh_failsafe_app_key`.
