# LMNOP — the CI-fixing agent

**LMNOP** (*LMNOP Mends Nightly Obstinate Pipelines* — a recursive backronym; the console shows
a different one on every visit) is an AI agent that lives inside the cicd app. On a schedule set
in the console (daily at 09:00 UTC unless changed there) it reads Roadrunner's pipeline history
across every repo, finds the pipelines that hurt the fleet most, and opens fix PRs as the
**LMNOP GitHub App** bot.

- Console page: **LMNOP** in cicd.apps.exowatt.com (runs, findings, PRs, the run schedule).
- API: `/api/lmnop/*` — shapes in [the contract](lmnop-contract.md).
- Agent: `agents/lmnop/` (role spec `CLAUDE.md`, runtime config `manifest.yml`).
- Code: `backend/src/app/lmnop/` (analyzer, PR gate, ledger, CLI, `verify`).
- **LMNOP never runs repository code on its host.** Tests, builds and linters run only in the
  repo's own Roadrunner CI containers (`lmnop verify`, Dagger on the engine VMs), and the agent
  runs sandboxed — see [*Sandbox*](#sandbox). Since the 2026-11-11 incident (a worker's local
  pytest TRUNCATEd cicd's production database) LMNOP stays **off** (`LMNOP_ENABLED: "false"`)
  until the sandbox is installed and checked.

## The rules

1. **At most one new LMNOP PR per repo per UTC day**, however many runs that day has. There is
   no global cap: ten bad repos can get ten PRs. One PR may fix every problem found in its repo.
2. **Never more than one open LMNOP PR per repo.** While one is open, the repo is skipped — so a
   PR that can't land is closed (rule 6) rather than left to block its repo for good.
3. Both rules are enforced by the `open-pr` gate, the only way the agent can open a PR:
   - the PR ledger (`lmnop_prs`) has `UNIQUE (repo, day)` (and a case-insensitive unique index);
   - GitHub is checked too: any open PR by the bot, or any bot PR created today (UTC), refuses;
   - the check and the create run in one Postgres transaction under a per-repo
     `pg_advisory_xact_lock`, and the ledger row is written before GitHub creates the PR (a
     failed create rolls the claim back).
   A refusal exits with code 3 and a reason (`pr_opened_today`, `open_pr_exists`, `excluded`,
   `archived`, `bad_branch`); the agent logs it and moves on.
4. PR branches are always `lmnop/<YYYY-MM-DD>-<slug>`, pushed without force; the default branch
   is never pushed to. The agent never merges, approves, or closes anyone's PR (merging and
   closing LMNOP's own PRs is the `lmnop-refresh` task's job, rules 5 and 6).
5. **LMNOP merges its own PRs** (the `lmnop-refresh` task, not the agent): once a PR's CI is green
   on a head that contains the current base branch, it is merged (squash, else merge, else
   rebase) at exactly that head. A PR behind its base is updated first ("Update branch"), so CI
   reruns on the fresh merge and the next refresh merges it. Red/pending CI or a GitHub refusal
   (branch protection asking for a human review) leave it open; a conflict is rule 6.
   `LMNOP_AUTOMERGE=false` turns this off.
6. **LMNOP closes its own stuck PRs** (the same `lmnop-refresh` task), so the one-open-PR rule can
   never block a repo forever (Nov 2026: phi#126 went CONFLICTING and kept the fleet's #1 failing
   repo blocked for 4 days). An open LMNOP PR is closed when it
   - **conflicts** with its base after an Update-branch attempt (`conflict`),
   - has had **red CI on its current head for more than 24 h** (`red_ci`,
     `LMNOP_CLOSE_RED_HOURS`; the clock starts when a refresh first sees that head red and
     restarts when the head changes), or
   - has been **open more than 3 days** without merging (`stale`, `LMNOP_CLOSE_OPEN_DAYS`).

   Closing = a PR comment saying why and what happens next, close, delete the `lmnop/` branch;
   the ledger row becomes `state = closed` with `close_reason`, and the run that called
   `refresh-prs` logs it. The repo is eligible again after its review cooldown (rule 7), and a
   later run redoes the fix on the current default branch. Rule 1 still holds: a PR opened and
   closed the same UTC day blocks that repo for the rest of the day only. Never closed: drafts (a person took it over)
   and a PR LMNOP already closed once that a person reopened. `LMNOP_CLOSE_STUCK=false` turns
   this off.
7. **Review cooldown.** For `LMNOP_REVIEW_COOLDOWN_HOURS` (72; 0 = off) a repo is not eligible
   when a worker logged a no-PR verdict for it (`reviewed_recently`: a run-log line
   `<Owner/name>: no PR — <why>`, or older `…: skipped …`, in a run where a worker logged
   `<Owner/name>: starting …`) or `refresh-prs` closed its LMNOP PR as stuck
   (`closed_stuck_recently`), so runs stop re-diagnosing the same top repos and stop reopening a
   closed fix into the same wall. It lifts early when the default branch is red now (red streak
   ≥ 2) with a blamed default-branch run created after the verdict / close. `pr_opened_today` and
   `open_pr_exists` win over it; it is a scheduling hint (the `open-pr` gate ignores it), read
   from `lmnop_run_log` / `lmnop_prs`, and fails open (no cooldown) if that query fails.
8. **Every run is capped at 45 minutes** (`bin/tick`: `timeout 45m`, `LMNOP_RUN_LIMIT`), runs at
   low CPU/IO priority, and **the whole run — agent and parallel repo workers — lives in
   `lmnop.slice`: 3 GB memory (no swap), 2 CPUs** (see *Resource cap* below),
   so it can never starve the cicd web app on the same CT. A stopped run is closed as failed.
9. Excluded: `LMNOP_EXCLUDE_REPOS` (default `Exowatt-Labs/phifactory`) and
   archived repos — never analysed, cloned, verified, pushed to or PR'd; matched
   case-insensitively against the given name and GitHub's canonical one. **Exowatt-Labs/phifactory is
   excluded permanently**, whatever the env says
   (`app.config.LMNOP_ALWAYS_EXCLUDED`, checked by the CLI, the analyzer and the open-pr gate).
10. **Repository code runs only in Dagger** (`lmnop verify`), never on the LMNOP host: an exec
   guard refuses it, and the agent runs as a user with no credentials and no database route
   ([*Sandbox*](#sandbox)).

## What counts as a problem

The analyzer (`app/lmnop/analyzer.py`, no LLM) looks at the last 7 days (`LMNOP_WINDOW_DAYS`) of
Woodpecker pipelines. It reads the analytics collector's `an_pipelines` table when the database
is there (fast) and Woodpecker's API otherwise, plus the logs of failing steps (each log once;
signatures cached in `lmnop_log_sigs`).

**Only failures the repo can fix are blamed.** Excluded from every rate:

- cancelled / killed runs (cancel-previous, a person);
- runs where only the **deploy** workflow failed (provisioning-api errors, "deployed Git SHA
  differs" races) — the CI part counts as green;
- **infra** failures: a failed clone step, or a failing step whose log shows a network,
  registry, Dagger-engine, runner or OOM problem and names no failing test.
  Also a pipeline that ended `error` before any step started (Woodpecker could not fetch its
  config: "could not load config from forge … 502", "pipeline definition not found") — unless its
  `errors` name a real config problem (YAML/compiler error, missing secret, no config), which stays
  blamed. `an_pipelines` rows keep no `errors`, so from there every such pipeline reads as infra
  (187 of 197 real ones were fetch blips).

| Kind | Rule (per repo, window) | Pain used for the score |
|---|---|---|
| `flaky` | ≥ 2 flakes. A flake = the same commit failed then passed (rerun/restart/re-push), or the same test failed again on a branch/PR that went green in between | flakes × (15 min + p50) |
| `failing` | default branch red for its last ≥ 2 runs, or ≥ 20 % of its runs fail (≥ 2), or ≥ 3 failures at ≥ 50 % overall. Failures that were flakes don't count | default-branch failures × 20 min + PR failures × 4 min (+ 90 if red) |
| `slow` | ≥ 3 green runs and CI wall time p50 ≥ 10 min or p95 ≥ 15 min | runs × (minutes over 5 min at p50 + ¼ of the p95 tail) |
| `queue_hog` | ≥ 300 agent-minutes and ≥ 7 % of the fleet's agent-minutes | agent-minutes × fleet share × 2 |

`score = 100 · (1 − e^(−pain / 250))` — stable across days, 0–100. Each finding also carries
`runs`, `fail_rate`, `flake_count`, p50/p95 CI wall time, queue wait p95 (created → started),
agent-minutes (sum of workflow durations), the worst step and the top failing tests.

**Calibration (2026-10-25, live, 7 days, 1 626 pipelines over 300 repos):** 7 findings in 6 repos —
a default branch red for 27 runs (simulink-systemmodel-dashboard), forca (20-min CI, 3/4 main
runs failing), phi (main failing 2/8), inventory-management (9 % of all agent-minutes), fluxbots
(2 same-commit fail→pass on main, the same socket-broadcast test both times) and exocup (a
date-dependent test failing 3 PRs in a row). The fleet's queue wait p95 was ~5 s, so `queue_hog`
is about agent capacity, not waiting.

## When it runs

How often is set in the console's **LMNOP** tab (header button, e.g. "Daily at 09:00 UTC") and
stored in Postgres (`lmnop_settings`), so changing it needs no code change or deploy:

| Mode | Runs at (UTC) |
|---|---|
| Paused | never on its own ("Run now" still works) |
| Every N hours (1, 2, 3, 4, 6, 8, 12) | every hour divisible by N, counted from 00:00 |
| Daily | at the chosen hour |
| Weekly | on the chosen weekday at the chosen hour |

Everyone reads the schedule; only `LMNOP_ADMIN_EMAILS` (SSO e-mails, default
`farce@exowatt.com`) can change it or press **Run now**. Every change and request is recorded
in `lmnop_settings_log` (who, when, from → to).

**The tick.** `agent-cron@lmnop.timer` fires every **15 minutes** (`*/15 * * * *` under `agents:`
in `app-manifest.yml`). The unit's ExecStart is the `command:` override `./bin/tick` (in
`agents/lmnop`), not the default agent command. `bin/tick` first runs the **schedule gate**,
`lmnop tick-gate` — plain Python and one Postgres transaction, **no model call**:

- a run is **due** when "Run now" was pressed, or when the latest slot is in the past, came after
  the schedule was last changed, and no run has started at or after it. Missed slots (the CT was
  down) collapse into one catch-up run. A new schedule starts at its next slot: it never runs
  immediately because of a slot that passed before the change (use Run now for that);
- nothing starts while a run is in progress (a `running` run with activity in the last 6 h,
  `LMNOP_RUN_STALE_HOURS`; older ones are closed as failed);
- the decision, opening the run row and consuming the Run-now request happen under the
  `lmnop:run-start` advisory lock, so two ticks can never both start a run.

Not due → `bin/tick` exits 0 after one journal line (`lmnop tick: not due (…; next run …)`); the
agent runtime is never started, so a quiet tick costs nothing. Due → it opens the run and `exec`s
exactly the platform's default command, `uv run --frozen python -m agent_runtime.handlers.cron
--name lmnop`, from the same WorkingDirectory with the same unit env, plus `LMNOP_RUN_ID`. A gate
error (database down) fails the tick visibly and starts nothing.

`LMNOP_ENABLED: "false"` in `app-manifest.yml` is a hard kill switch on top of all this: no run
starts, not even Run now.

!!! warning "Platform note: the cron `command:` override is deprecated"
    app-platform logs `agent.cron(s)[].command override is DEPRECATED (#336)` at parse time; it
    still renders (`ExecStart=/bin/bash -c ./bin/tick`, everything else in the unit identical to
    the default). Its suggested replacement, `scheduled_tasks:`, is no drop-in here: those units
    run from `/opt/cicd` without the agent unit's `AGENT_*` environment. If the override is ever
    dropped (the platform model ignores unknown keys, so silently), the unit falls back to the
    default command every 15 minutes: the schedule still holds (`run-start` opens a run only
    when due; the agent stops at `not_due`), but each quiet tick would then cost one short model
    call. Re-check this when app-platform removes the override.

## A run

The agent (Claude Code via `agent_runtime`, model `claude-opus` = the newest Opus, effort **high**):

1. `run-start --trigger cron` — attaches to the run the tick opened (`trigger` `cron` for a
   slot, `manual` for Run now). Started any other way, it opens a run only if one is due and
   otherwise answers `not_due` (or `paused`) and the agent stops.
2. `refresh-prs`, then `findings --json --run-id N` (snapshotted on the run).
3. **Repo workers, in parallel.** The eligible repos, best first, go to `lmnop-repo` sub-agents
   (declared in `manifest.yml` `sub_agents`; Claude Code's Agent tool): up to `LMNOP_PARALLEL`
   (**4** in `app-manifest.yml`; code default 2) launched in one message so they run at the same
   time, each on its own clone dir (`/var/tmp/lmnop/<run>/<Owner>__<name>`) and time-boxed to
   `LMNOP_REPO_MINUTES` (default **25**) and to the run's `finish_by`. Each reads failing logs, `clone`s, finds the root cause,
   fixes it, verifies it with `lmnop verify` (the repo's CI steps, or a targeted command in a
   step's container, in Dagger on the engine VMs — never on the host), commits as the bot,
   `push-branch`es and `open-pr`s. A new wave
   starts only while ≥ 15 minutes remain before `finish_by`; the rest wait for the next run.
   The waves are foreground parallel Agent calls: the runtime disables background tasks
   (`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1`), so a wave ends when its slowest worker does.
   Parallel workers are safe for the database: `run-log` is a plain insert, `open-pr` serialises
   per repo (advisory lock + `UNIQUE (repo, day)`), and `migrate` is a no-op once the schema is
   current (no table locks per call).
4. `run-finish` with a markdown summary (shown on the console); the runtime's `post_run` hook
   records cost on that run (`LMNOP_RUN_ID`) and closes it if the agent never finished it.

A scheduled task every 15 minutes (`lmnop-refresh`) keeps PR state (open/merged/closed) and
head CI state current, merges LMNOP PRs that are green and up to date (rule 5) and closes stuck
ones (rule 6).

### The CLI

`agents/lmnop/bin/lmnop <cmd>` = `uv run --frozen --directory /opt/cicd/backend python -m app.lmnop <cmd>`
(as the app user; the sandboxed worker reaches it through `sudo` → `bin/lmnop-priv`):

| Command | |
|---|---|
| `run-start [--trigger cron\|manual]` | `{"run_id", "day", "status", "trigger", "attached", "parallel", "repo_minutes", "started_at", "finish_by", "hard_stop_at"}`, `{"not_due": true, "next_run_at"}` or `{"paused": true}`; `manual` opens a run outside the schedule |
| `tick-gate` | the schedule gate `bin/tick` runs (exit 0 + run id = opened, 4 = not due); not for the agent |
| `schedule` | the schedule and what the next tick would do (read-only; change it in the console) |
| `findings [--window-days 7] [--json] [--run-id N]` | ranked findings, eligible first |
| `logs <repo> <pipeline> [--step NAME] [--tail 400]` | failing step logs |
| `clone <repo> <dir>` / `push-branch <dir> <repo> <branch>` | git as the bot; token only in the git process env |
| `token <repo>` / `git-identity <repo>` | installation token / bot author |
| `verify <dir> <repo> [--step S] [--cmd C] [--workflow ci] [--config base\|worktree] [--timeout MIN]` | run the clone's CI steps in Dagger ([*Verify*](#verify-lmnop-verify)); exit 0 passed, 1 failed, 124 timed out, 3 refused |
| `open-pr --run-id N --repo R --branch B --title T --body-file F --kind K…` | the gate (exit 3 = refused) |
| `run-log --run-id N "msg"` / `run-finish --run-id N --status S --summary-file F` | timeline / close |
| `refresh-prs` / `post-run` | ledger refresh: merges proven PRs, closes stuck ones (rules 5–6; one refresh at a time) / runtime hook |

## Ops runbook

CT commands: `pct enter <ct>`; units run as the `app` user.

- **Change how often it runs:** LMNOP tab → the schedule button in the header → pick Paused /
  Every N hours / Daily / Weekly (hours are UTC; your local time is shown beside them) → Save.
  It applies from the next slot; the page shows the next run. Admins only (`LMNOP_ADMIN_EMAILS`
  in `app-manifest.yml`, comma list; a deploy changes the list). To check from the CT:
  `sudo -u app /opt/cicd/agents/lmnop/bin/lmnop schedule`.
- **Run now:** the same dialog → **Run now** → confirm. The next tick (within 15 minutes) starts
  the run; until then the request can be withdrawn there. Refused while a run is in progress.
  `systemctl start agent-cron@lmnop.service` on the CT only runs a tick early: it starts the
  agent only if a run is due (so: press Run now first, then start the unit to skip the wait).
- **Pause:** set the schedule to **Paused** in the tab (Run now still works). Hard stop: set
  `LMNOP_ENABLED: "false"` in `app-manifest.yml` and deploy (nothing starts, the ticks keep
  firing and exit at once), or `systemctl disable --now agent-cron@lmnop.timer` on the CT (undone
  by the next deploy, which re-enables it).
- **Watch it:** `journalctl -u agent-cron@lmnop.service -f` (one `lmnop tick:` line per quarter
  hour; the agent's output when a run starts); the console's LMNOP page shows the run log as the
  agent writes it.
- **Resource cap (`lmnop.slice`):** `agents/lmnop/systemd/` holds `lmnop.slice` (MemoryHigh =
  MemoryMax = 3G, MemorySwapMax=0, CPUQuota=200%, low CPU/IO weight) and a drop-in that puts
  `agent-cron@lmnop.service` in it. The platform renders that unit (its own MemoryMax is sized to
  the CT) and the `app` user cannot create cgroups, so the cap is installed once per CT as root:
  `pct exec <ct> -- /opt/cicd/agents/lmnop/bin/install-caps` (idempotent; prints the live
  `memory.max` / `cpu.max`). The platform never touches either file, so redeploys keep it, and
  its memory-cap reconcile still agrees (the unit's own caps are unchanged). cgroup limits are
  hierarchical: over 3 GB the kernel OOM-kills inside the slice (a runaway test), never the web
  app. If the cap is missing (rebuilt CT), `bin/tick` sees no `memory.max` ≤ 3 GB on its cgroup
  path, logs `no LMNOP memory cap …` on the run and works **one repo at a time** pinned to 2
  CPUs. Installed and proven on CT 1166 on 2026-11-10 (a 512 MB allocation under a temporarily
  128 MB slice cap ended `Result=oom-kill`). (No tests run on the CT any more — `lmnop verify`
  runs them on the engine VMs — so the cap now only bounds the agent processes themselves.)
- **Parallelism:** `LMNOP_PARALLEL` (4 in `app-manifest.yml` since 2026-11-13; code default 2,
  max 8) repo workers at once, each boxed to `LMNOP_REPO_MINUTES` (25); `app-manifest.yml` `env:`.
  The workers are in-process Claude Code sub-agents whose repo code runs in Dagger, so the CT's
  memory is not the limit (anon RSS ~270 MB with 2); raise it only with the cap in place and
  headroom shown in `lmnop.slice`'s `memory.peak`.
- **Review cooldown:** `LMNOP_REVIEW_COOLDOWN_HOURS` (72; 0 = off), rule 7. To work a cooling
  repo sooner, lower it in `app-manifest.yml` (it applies to every repo) — or let its default
  branch go red again, which lifts it by itself.
- **Exclude a repo:** add it to `LMNOP_EXCLUDE_REPOS` (comma list, case-insensitive). phifactory is
  excluded in code too and cannot be re-included from the env.
- **Check the CLI:** `sudo -u app /opt/cicd/agents/lmnop/bin/lmnop findings` (read-only).
- **Budget:** the model runs on the app's own LiteLLM key, minted from `llm:` (aliases
  `claude-opus`, `claude-sonnet`, `claude-haiku`). The platform default budget is $100/month; a
  daily Opus run that fixes several repos needs more — raise it as a governed change in
  #apps-help. On a budget error the agent stops and finishes the run as `partial`. Each run's
  cost is on the console (`cost_usd`, from the runtime's `post_run` hook).
- **Model / effort:** `agents/lmnop/manifest.yml` `model: claude-opus` (the gateway alias that
  tracks the newest Opus; never bare `opus`, which the Claude Code CLI rewrites to a version
  pin). Effort comes from `CLAUDE_CODE_EFFORT_LEVEL=high` in `app-manifest.yml` `env:`: the CLI
  sends `output_config.effort: "high"` with adaptive thinking on every request.
- **GitHub App:** `exowatt-lmnop`, permissions contents: write, pull requests: write, checks +
  commit statuses: read, metadata: read; installed on Exowatt-Labs, Exowatt-EMS,
  Exowatt-ExoDyne. `LMNOP_APP_ID` in `env:`, the private key as the `LMNOP_APP_KEY_B64` secret
  (base64 of the PEM, one line). With either empty the console renders and `open-pr` refuses.

## Verify (`lmnop verify`)

`./bin/lmnop verify <clone_dir> <Owner/repo> [--step <name>] [--cmd "<command>"]` is the agent's
only way to run a repository's code. It runs the repo's own Roadrunner CI on the clone's working
tree, in Dagger on the Roadrunner engine VMs (VM 153 / VM 154 / the office Mac mini's VM), exactly as a pull request's CI
would:

1. **Plan (on the CT, `app.lmnop.verify`).** Reads `.woodpecker/<workflow>.yaml` (default `ci`)
   from the clone's **base branch** (`origin/HEAD`; the working tree's copy only with
   `--config worktree` or when the base has none), keeps the steps that run for
   `pull_request`, and turns each into `ci-dagger` argument lists — the same pinned
   `ci-dagger vX.Y.Z` and function the yaml uses, with Woodpecker's `$$`/`${CI_…}` substitution
   done here (also bash's case forms `${NAME,,}`, `${NAME^^}`, `${NAME,}`, `${NAME^}`; no other
   `${…}` expansion). Allowed: `bash`/`sh` steps whose every command is one `ci-dagger <pinned tag>
   <build/test function> …` (`ci`, `python-uv`, `python-plain`, `npm`, `bun`, `pnpm`, `go`,
   `rust`, `container-run`, `security-scan`); `--src` only the checkout; host references
   (`file://`, `env://`, …) only the CI test database / dependency cache credentials the
   engine VM already gives every PR run; step `environment` only `OTEL_*` (never a
   `from_secret`). Anything else is skipped (plugin steps, release/deploy steps) or refused
   (exit 3, with the reason). `--step` picks one step; `--cmd` replaces that step's
   `--checks`/`--scripts`/`--run` with `--run=<cmd>`, so a targeted command runs in the step's
   container with its toolchain, apt packages and CI database.
2. **Ship.** The working tree (`git ls-files --cached --others --exclude-standard`: tracked and
   new files, never ignored ones like `.env`, never `.git`; symlinks kept as links, never
   followed) is a gzip tarball; it and the plan (with the tarball's sha256) go to the cicd S3
   bucket under `lmnop-verify/<job>/`, reachable only through presigned GET URLs that expire
   with the run; both are deleted when `verify` returns.
3. **Run.** `verify` starts a **manual pipeline on exowatt-oss/cicd's `main`** with
   `LMNOP_VERIFY=<job>` and `LMNOP_VERIFY_PLAN=<url>`. Only `.woodpecker/lmnop-verify.yaml` runs
   for it (ci/deploy/docs skip runs that carry `LMNOP_VERIFY` or `MBS_JOB`); its one step
   embeds `app/lmnop/verify_runner.py` verbatim (reviewed code from cicd `main`, never the
   repo's), which re-checks the plan (same allowlists, job id, checksum), unpacks the tree with
   tarfile's `data` filter into a fresh directory and runs each planned `ci-dagger` call there,
   in parallel per step, with **only** `PATH`, `HOME`, `LANG`, `CI_REPO*`, `CI_COMMIT_SHA`,
   `CI_PIPELINE_EVENT=pull_request` (→ the PR engine and the read-only cache identity, like any
   PR) and `CI_DAGGER_NORMALIZE_MTIME=1` in its environment — no agent token, no CI secret, no
   cicd credential. Each call is wrapped in `timeout`.
4. **Report.** `verify` polls the pipeline (every 10 s, up to `--timeout` minutes, default
   `LMNOP_VERIFY_TIMEOUT_MIN` = 20, plus 5 minutes of queue slack; then it cancels it), prints
   the pipeline URL, each step's exit code and the last `--tail` lines of its output, and logs
   the result on the run's timeline. Exit 0 passed, 1 failed, 124 timed out, 3 refused.

Settings: `LMNOP_VERIFY_REPO` (exowatt-oss/cicd), `LMNOP_VERIFY_BRANCH` (main),
`LMNOP_VERIFY_TIMEOUT_MIN` (20, max 60); it needs the app's Woodpecker token and S3 bucket (both
already configured for MBS).

## Sandbox

Why: on 2026-11-11 ~00:23 UTC an LMNOP repo worker ran ExoLoop's pytest on CT 1166 as the `app`
user. It inherited cicd's production `DATABASE_URL`; ExoLoop's conftest ran alembic and then
`TRUNCATE` on every table. The day before, local jest/pytest runs had taken the CT out of
memory. Three independent layers now keep repository code off the host; any one of them alone
would have stopped the incident:

| Layer | What | Where |
|---|---|---|
| 1. Exec guard | A PreToolUse hook on every Bash call refuses test runners, interpreters, package managers, build tools, containers, database clients, scripts run by path, and the wrappers that hide them (`env`, `timeout`, `bash -c`, `eval`, `xargs`, `find -exec`, `$(…)`, git aliases/hooks/`bisect run`, …). Allows git, reading/editing files and `./bin/lmnop`. Fails closed. | `agents/lmnop/bin/exec-guard`, installed root-owned at `/usr/local/libexec/lmnop/exec-guard` and wired by `/etc/claude-code/managed-settings.json` (Claude Code's managed settings: no agent or project setting can remove it); a project copy in `agents/lmnop/.claude/settings.json` |
| 2. OS user | `bin/tick` runs the agent as user **`lmnop`** (`sudo` → `bin/as-worker`), which cannot read `/etc/cicd/cicd.env` (app 0600) or `/home/app`, and gets only the model-gateway settings (`ANTHROPIC_*`, `CLAUDE_CODE_*`, `AGENT_*`, run id) through sudo's `env_keep`; `bin/clean-worker-env` strips anything else credential-like. Its one other sudo rule is the LMNOP CLI (`bin/lmnop-priv`, as `app`), which loads the app settings from the env file into its own short-lived process and only touches paths under `/var/tmp/lmnop` (no symlinks; git hardened against hooks/fsmonitor/aliases in the clone). | `agents/lmnop/sandbox/lmnop-sandbox.sudoers` → `/etc/sudoers.d/61-lmnop-sandbox`; user `lmnop` (home `/var/lib/lmnop`); clones in `/var/tmp/lmnop` (`root:lmnop 2770`, app is in group `lmnop`) |
| 3. Firewall | nftables: every TCP/UDP connection by uid `lmnop` to the app database host(s), any PostgreSQL/PgBouncer port (5432–5439, 6432–6439) and loopback is rejected. | `agents/lmnop/sandbox/lmnop-sandbox.nft.in` → `/etc/lmnop-sandbox.nft`, `lmnop-sandbox-firewall.service` |

And the verification path itself (`lmnop verify`) runs in the PR-isolated Dagger engine with no
host environment. `bin/sandbox-check` checks every layer as the worker (user, unreadable env
file, no credentials in the environment, no route to the database, guard root-owned, wired and
denying `pytest`, work-dir permissions); `bin/as-worker` runs it before every agent start and
`bin/tick` fails the run closed (`sandbox check failed; not starting the agent …`) if it fails.

**Install (once per CT, root, idempotent):**
`pct exec <ct> -- /opt/cicd/agents/lmnop/bin/install-sandbox` — creates the user and group, the
sudoers file (validated with `visudo` first), the firewall (database hosts resolved from the env
file's `*DATABASE_URL` hosts and `postgresql.example.internal`), the managed settings and
guard, then runs `install-caps` and prints `sandbox-check`'s verdict. Nothing lives under
`/opt/cicd`, so redeploys keep it; re-run it after the guard changes (it copies
`bin/exec-guard`) or on a rebuilt CT. To check: `pct exec <ct> -- runuser -u lmnop --
/opt/cicd/agents/lmnop/bin/sandbox-check`.

**Re-enabling LMNOP** after the incident: install the sandbox as above and see `sandbox-check`
print `sandbox ok`; then set `LMNOP_ENABLED: "true"` in `app-manifest.yml` and deploy (and set
a schedule in the LMNOP tab).

## Data

Postgres (the app's platform database), created idempotently on first use:

| Table | |
|---|---|
| `lmnop_settings` | the run schedule, one row (`mode`, `every_hours`, `hour_utc`, `weekday` 0 = Monday, `updated_by/_at`, pending `run_requested_at/_by`) |
| `lmnop_settings_log` | audit: schedule changes, Run now requests and withdrawals (`actor`, `action`, `detail`) |
| `lmnop_runs` | one row per run (`day`, `trigger`, `status`, `slot_at`, `requested_by`, `candidates`, `skipped`, `model`, `cost_usd`, `summary`) |
| `lmnop_run_log` | the run timeline (workers' `<repo>: no PR — …` verdicts drive the review cooldown, rule 7) |
| `lmnop_findings` | the ranked snapshot each run worked from |
| `lmnop_prs` | the PR ledger, `UNIQUE (repo, day)`; `close_reason` (`conflict` / `red_ci` / `stale` when LMNOP closed it as stuck), `ci_red_since` (when the current head was first seen red) |
| `lmnop_log_sigs` | per failing step: infra flag + failing test ids (45-day retention) |
