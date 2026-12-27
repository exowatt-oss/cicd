# Roadrunner

**Roadrunner** is Exowatt's Woodpecker + Dagger CI lane (Woodpecker at
`https://ci.dev.exowatt.com`, pipelines run the shared `exowatt-oss/ci-dagger` module on the
lab's Dagger engines). Hostnames, repos, env vars, modules and check contexts keep their
technical names (`ci/woodpecker/*`, `ci/failsafe-deploy`, `ci_failsafe_deploy`).

A repo is on Roadrunner in one of these ways (docs-primary combines with any of them):

| Mode | Who deploys | Recorded in | Used by |
|---|---|---|---|
| **failsafe** | GitHub Actions; Roadrunner only while the outage watcher (or on-call) sets `ci_failsafe_deploy=on` | `WATCH_REPOS` (app manifest) | the ~170 watched repos onboarded 2026-10-05…08 |
| **roadrunner-first** | Roadrunner, every push to main; GitHub Actions automatically when Roadrunner does not deploy | `WATCH_REPOS` + `watch_repo_lanes` (cicd Postgres) | onboarded deploy-capable repos migrated in bounded batches (2026-10-09) |
| **primary** | Roadrunner, every push to main; GitHub Actions keeps at most a manual **emergency deploy** | `roadrunner_repos` (cicd Postgres) | new apps from the `app-template-*` repos; `Exowatt-ExoDyne/omega-star` (EC2, [graduated](#graduating-a-watched-repo-to-primary) from Roadrunner-first 2026-11-18, no GitHub Actions deploy at all) |
| **ci** | nobody (checks only) | `roadrunner_repos` | the app templates themselves |
| **docs-primary** | Roadrunner publishes the docs site (`deploy-docs` step, `.woodpecker/docs.yaml` or beside `deploy`); the GitHub Actions `deploy-docs.yml` is a manual "Emergency docs publish" | nothing (no watcher entry: docs have no automatic fallback — a failed publish leaves the site stale until fixed or the emergency workflow is dispatched) | app templates, and the docs sites onboarded in wave 3 (2026-10-12, Exowatt-Labs + Exowatt-EMS; EMS org secret `docs_deploy_key`) |

## Primary mode

The repo's `.woodpecker/deploy.yaml` runs the interlocked deploy on every push to main (no
switch):

```
ci-dagger v0.16.3 failsafe --repo="$CI_REPO" --sha="$CI_COMMIT_SHA" \
  --deploy-workflows=deploy-app.yml,first-deploy.yml --github-app-key=env://GH_FAILSAFE_APP_KEY \
  --lock-held=true --pipeline-url="$CI_PIPELINE_URL" \
  provisioning --src=. --provisioning-api-key=env://PROVISIONING_API_KEY --first-deploy=auto
```

- `--first-deploy=auto`: an app without a container gets created and set up (the port of
  `first-deploy-app.yml`), so a new app's very first deploy needs no GitHub Actions. From
  ci-dagger v0.16.3 it also re-runs a first deploy that failed (nothing successful on record).
- **The pin (`v0.16.3`) is exact and moves by itself.** Copy whatever the `app-template-*` repos
  pin; never hand-bump a fleet. Renovate's `ci-dagger` preset
  ([renovate-config](https://github.com/Exowatt-Labs/renovate-config#ci-dagger-pins)) opens one
  PR per repo, 3 days after each ci-dagger tag, moving every `ci-dagger vX.Y.Z` in
  `.woodpecker/*.yaml` to it, and merges it once the PR's checks are green — in the templates
  and, through the `ci-dagger-pins` lane, in every `internal-app` repo. The engine-VM wrapper
  takes only `vX.Y.Z` (no `v0` / `stable` alias), so every run names the exact module it used.
  Who is behind: `task apps:ci-dagger-pins` in internal-platform-management.
- The interlock still prevents doubles: if someone runs the GitHub Actions emergency deploy
  for the same (or a newer) commit, or one is still running, Roadrunner skips.
- Credentials come from **Woodpecker org secrets** of `Exowatt-Labs` (`provisioning_api_key`,
  `gh_failsafe_app_key`, `static_deploy_key`, `marketplace_service_token`), event scope
  `push` + `manual` only. Repo secrets of the same name win, so the failsafe-mode repos are
  unaffected.
- The outage watcher never flips anything for a primary repo and never counts it toward
  the global trip. Each tick it checks main's HEAD: `ci/failsafe-deploy` success (or a
  successful emergency run) settles it; a HEAD with no Roadrunner deploy after
  `ROADRUNNER_MISSING_DEPLOY_MINUTES` (20), a failed deploy, or one pending longer than
  `ROADRUNNER_STUCK_MINUTES` (60) raises one alert event per commit (`roadrunner_*`, on the
  Failsafe page; Slack when enabled). Unenrolled primary repos remain alert-only: the
  emergency deploy is a human decision. The two reviewed apps can explicitly opt in below.
- **Long pipelines.** While a Woodpecker pipeline of HEAD is still pending or running, a HEAD past
  either threshold reads `waiting` / `deploying`, not `missing` / `stuck` (an unreadable Woodpecker
  waits too; an outage is `roadrunner_down`'s alert). omega-star's CI takes ~75 min before its
  deploy step; without this every push would alert. Once the pipeline ends without a deploy
  result, the usual alert follows (`still_running` in `backend/src/app/watcher/primary.py`).

### Graduating a watched repo to primary

A repo that deploys on Roadrunner-first (it is in `WATCH_REPOS`, with a switch-gated `deploy.yaml`
and a GitHub Actions fallback) becomes primary in this order, so production always has a deploy path:

1. **The repo**: its `deploy.yaml` deploys every push to main (no `ci_failsafe_deploy`, no
   `ci-dagger failsafe` interlock on the GitHub Actions workflow) and still records
   `ci/failsafe-deploy`; the GitHub Actions deploy workflow is deleted (or is manual-only). Merge,
   and see one real Roadrunner deploy of main.
2. **cicd**: remove its `WATCH_REPOS_*` entry (and refresh the watch-inventory fingerprint in
   `tests/test_status_deploys.py`), merge and let cicd deploy. Onboarding refuses a repo that is
   still watched (`409 watched`).
3. **Enroll**: a cicd admin with a GitHub token (what `gh rr` uses) —

   ```bash
   curl -fsS -X POST https://cicd.apps.exowatt.com/api/roadrunner/mode/primary \
     -H "Authorization: Bearer $(gh auth token)" -H 'Content-Type: application/json' \
     -d '{"repo": "Exowatt-ExoDyne/omega-star", "reason": "graduate to Roadrunner-primary"}'
   ```

   It runs the [onboarding](#onboarding-one-call) below as `primary` (`deploy` defaults to false:
   main was just deployed) and logs `roadrunner_primary_set` with the reason. The repo's
   Roadrunner-first lane row is **retired** (`lane_retired` event with the old row; its pinned
   GitHub Actions workflows are restored or closed by the next tick), so `gh rr mode` reports
   `roadrunner (primary)`.

**Back to checks only** (a repo that stops deploying, e.g. omega-star as a docs-only umbrella): a cicd
admin sets mode `ci` the same way —

```bash
curl -fsS -X POST https://cicd.apps.exowatt.com/api/roadrunner/mode/ci \
  -H "Authorization: Bearer $(gh auth token)" -H 'Content-Type: application/json' \
  -d '{"repo": "Exowatt-PhysicalAI/omega-star", "reason": "docs-only umbrella, no deploy pipeline"}'
```

It runs the onboarding as `ci` (never starts a pipeline) and logs `roadrunner_ci_set`. A `primary` repo
downgrades: the watcher stops checking it for missing deploys, its last primary verdict is cleared and
any deploy lane left on it is retired (step `primary_retired`).

A renamed or transferred repo keeps one registry row: onboarding finds the row by GitHub's repository id
and moves it to the new name (step `inventory_renamed`, event `roadrunner_renamed`; creator kept), so
`Exowatt-ExoDyne/omega-star` and `Exowatt-PhysicalAI/omega-star` both reach the same row.

Repos in `ROADRUNNER_EXTRA_ORGS` (`Exowatt-ExoDyne,Exowatt-PhysicalAI` in `app-manifest.yml`: the same org before and after its 2026-11-17 rename; its `woodpecker-bot` team exists) can
be onboarded like `Exowatt-Labs` ones; the admin-grant auto-onboarding stays `Exowatt-Labs` only. A
deploy that does not go through the apps platform (no ci-dagger `provisioning`, e.g. omega-star's
EC2 deploy over SSM) needs no `app-manifest.yml` and no Woodpecker org secrets: it brings its own.

### Explicit automatic primary fallback

`epic-console` and `vendorcompare` may opt in using the signed-in-person
`PUT /api/roadrunner/primary-fallback/{owner}/{name}` route with the same confirmed lane
body as watched repos. This does not change `roadrunner_repos.mode=primary`, write a
`ci_failsafe_deploy` switch, or enable/disable a manual workflow. The actual default branch,
primary interlock, manual-only emergency caller and reviewed reusable deploy/verify target
are validated before enrollment and on each pass; templates and unreviewed apps are refused.

The shared lane driver retains fallback/resume/hold hysteresis. The production authorizer
reads the newest exact-SHA/default-branch push/manual RR pipeline and workflow steps: red
CI blocks, live CI/deploy waits, unreadable ownership waits, and confirmed missing pipeline
or terminal deploy after green CI permits takeover. The manual workflow's original active
baseline is required, and human disablement is respected. Each new eligible fallback HEAD
needs its own branch dispatch; enabling a manual workflow never creates a push trigger.
Atomic claims and actual-run reconciliation apply; first-deploy and old-SHA reruns are never
selected. Unenrollment closes bookkeeping only. Primary apps have no switch-gated drill.

## Roadrunner-first (watched repos)

The default deploy lane of a **watched** repo (one in `WATCH_REPOS`, with the drilled
switch-gated `.woodpecker/deploy.yaml`) can be flipped from GitHub Actions to Roadrunner
without touching the repo: the watcher keeps its `ci_failsafe_deploy` switch **on** and
disables its GitHub Actions deploy workflow, so every push to main is deployed by Roadrunner
(the ci-dagger interlock still yields to any GitHub Actions deploy run). Code:
`backend/src/app/watcher/lanes.py`.

| | |
|---|---|
| Turn on / off | `gh rr mode roadrunner -R Owner/name` / `gh rr mode gha -R Owner/name -m "why"` (cicd admins; see [Deploy mode switch](#deploy-mode-switch-per-repo-and-fleet)), the Failsafe page → **Roadrunner-first** panel (**Add**, **Switch back**, **Re-arm**, **Roadrunner-first**), or `PUT /api/roadrunner/lanes/{owner}/{name}` `{"mode": "roadrunner_first" \| "gha_first", "reason": "…", "confirm": true}` (a signed-in person; logged as `lane_mode`). Applied by a tick started right away. |
| Eligible | in `WATCH_REPOS`, not Roadrunner-primary. Reviewed `;after=` contracts are AutoGen's `ci/woodpecker/push/ci` commit status and unifi's Tests + Repository Quality + Security Scan; other chained deploys remain blocked. `GET /api/roadrunner/lanes` lists candidate reasons. |
| GitHub Actions workflow | disabled through the deploy-workflow ledger: its row moves to phase **`pinned`** with the state it had (`baseline_state`). Switching back re-enables exactly the workflows that were `active` (one a human had disabled stays disabled). The real state is re-read every 10 min; a workflow someone re-enabled by hand is disabled again (`lane_workflow_disabled` "was active"). |
| Global outage trip | not involved: no probe, hand-off, guard or outage-window ledger for these repos. **A GitHub Actions outage while Roadrunner is up changes nothing for them.** |

### Fallback to GitHub Actions

Per repo, the watcher falls back when

- main's HEAD has no Roadrunner deploy (`ci/failsafe-deploy` success)
  `ROADRUNNER_FIRST_FALLBACK_MINUTES` (**10**) after the watcher first saw it, Roadrunner's
  deploy of it failed, or it has been `pending` for `ROADRUNNER_FIRST_STUCK_MINUTES` (20); or
- **Roadrunner is down** — [automatic failover](#automatic-failover): every Roadrunner-first repo
  at once, after 5 minutes of failed health checks in a row; or
- the **fleet switch** says GitHub Actions ([below](#deploy-mode-switch-per-repo-and-fleet)).

Then it re-enables the pinned workflows, and if HEAD is not deployed, has no GitHub run
yet and no deploy run is active, **dispatches** the first one on the deploy branch
(`workflow_dispatch`) — once per requested commit (`lane_gha_dispatched`). GitHub accepts
branch/tag refs, not raw commit SHAs. The watcher checks that the requested commit is still
current before dispatch and records a returned run's actual SHA when visible. A branch
advance can still race the request: this is latest-branch deployment, not an immutable-SHA
guarantee, and a superseded request is not evidence that its old SHA deployed. Workflows
without dispatch can only re-run a run for the exact requested SHA; an older commit is
never re-run as fallback for a newer HEAD.
The dispatch never goes out in the tick that re-enabled the workflow, nor within 30 s of the enable (wall clock)
(`ENABLE_SETTLE`): on 2026-11-25 dispatches sent 2–4 s after the enable (ECM run 45539940746,
cicd 45584517938, inventory-management 43096852442) became **ghost runs** — `queued` forever,
GitHub never created a job, cancel answers 409 and delete 403. A run `queued` for
`WATCH_STUCK_QUEUED_MINUTES` (15) with zero jobs is treated as a ghost: it does not count as an
active run (dispatch and resume gates) nor as an exact-SHA run, and a HEAD whose fallback
dispatch became a ghost gets **one** more dispatch. Only queued runs that old have their jobs
read; an unreadable count is not a ghost. ci-dagger's interlock ignores ghosts from v0.16.2.
A `roadrunner_fallback` alert names the reason (one per repo for a missed/failed deploy; a
Roadrunner-down fallback is covered by the single `roadrunner_down` alert). Pushes during the
fallback trigger GitHub Actions themselves; Roadrunner also runs (switch on) and its
interlock skips them. A `pending` deploy cannot be handed over merely because its HEAD is
older than 20 minutes: matching RR pipelines must be confirmed terminal. Running, pending,
absent or unreadable ownership waits rather than enabling fallback. A HEAD that touches only the repo's `;ignore=` paths (the deploy
workflow's `paths-ignore`; default `**.md`) — or, for a `;paths=` repo, none of the deploy workflow's
`paths` allow-list — or carries `[skip ci]` is `skipped`, never a fallback. A `;paths=` repo's
`.woodpecker/deploy.yaml` path filter should cover the same paths: a push that touches only a path the
GitHub workflow lists but Roadrunner's filter lacks gets no Roadrunner deploy and falls back
(PhiMech: `.github/workflows/deploy-app.yml`).

It returns to Roadrunner (`roadrunner_resumed`, workflow disabled again) when Roadrunner is
healthy, the fleet switch is `roadrunner`, no failure drill is running, HEAD is deployed (by
either lane), no GitHub deploy run of the repo is active, `ROADRUNNER_FIRST_RESUME_MINUTES` (15)
have passed since the fallback started **and** since Roadrunner last came back up (sustained
health; a fleet switch-back skips the first wait, not the second). A repo whose own deploy fell
back (`fallback_cause: repo`) `ROADRUNNER_FIRST_HOLD_AFTER` (3) times in 24 h is **held** on
GitHub Actions (`roadrunner_fallback_held`) until someone **re-arms** it (setting
`roadrunner_first` again clears the hold and the count). Outage failovers and the fleet switch
never count toward the hold: three Roadrunner outages in a day must not hold the whole fleet.

Note: Roadrunner's deploy waits for its CI step (`depends_on: [ci]`), the GitHub Actions
`deploy-app.yml` does not. A commit whose Roadrunner CI fails therefore falls back after 10 min
and is deployed by GitHub Actions — exactly what happened to it before the flip.

### Dependency-gated deployment

Only the two reviewed `;after=` contracts are eligible: both RR and GHA manual paths
preserve actual prerequisite checks. The controller checks **all** configured prerequisites
for the actual commit and deploy branch, taking the latest attempt. Unifi requires push
runs of Tests, Repository Quality and Security Scan (unchanged). AutoGen uses
`after=status:ci/woodpecker/push/ci`: the latest exact-SHA Roadrunner push CI status must
be success, matching both its automatic status caller and manual dispatch gate. No Actions
Tests run is required for main. Each prerequisite must complete successfully. Missing/pending checks wait;
failed/cancelled checks block rather than fall back to a deployment that bypasses CI.
The missing-deploy grace starts at the last prerequisite's completion, not the old commit's
first-seen time. Tests, quality and security workflows stay enabled: only deploy workflows
are pinned off.

### Failure drill

`POST /api/roadrunner/lanes/{owner}/{name}/drill` `{"minutes": 1…120, "reason": "…", "kind":
"deploy" | "outage"}` (cicd admins, `ROADRUNNER_ADMINS`; `minutes: 0` ends it; logged as
`lane_drill`), or `gh rr mode drill -R Owner/name --kind outage|deploy --minutes N -m "why"`
(`POST /api/roadrunner/mode/drill`, GitHub-token admins too).

**`kind: outage`** (the `gh rr` default) simulates a Roadrunner outage for that one repo through
the real failover path: its switch goes off, the lane acts on a simulated health that is "down"
once the drill is `ROADRUNNER_DOWN_MINUTES` (5) old (same debounce as the real probe), falls back
(`fallback_cause: outage`, a `roadrunner_outage_fallback` event titled "Failover drill"; never a
fleet-wide `roadrunner_down`), and after the drill ends counts "health back" from its end, so it
returns `ROADRUNNER_FIRST_RESUME_MINUTES` later. No real infrastructure is touched.

**`kind: deploy`** (the original drill): until it ends the
watcher sets that repo's `ci_failsafe_deploy` **off**, so Roadrunner runs CI but deploys
nothing: the next push must fall back after 10 min, be dispatched to GitHub Actions and
observed as deployed. The one-way interlock and target serialization are not a cross-lane
exactly-once guarantee. An already-settled HEAD needs no fallback deploy: a switch-only
exercise proves switch restoration, not a fresh deployment. The drill also holds the fallback open; after it ends the switch is on
again and the repo resumes after the usual checks.

### Tables and API

- `watch_repo_lanes` — `repo`, `mode` (`roadrunner_first` | `gha_first`), `reason`,
  `updated_by/at`, `armed_at`, `fallback_since/sha/reason`, `fallback_cause` (`repo` | `outage` |
  `fleet` | `fleet_ci_red`), `held`, `drill_until/by/kind/since`, `last_check` (HEAD, verdict, lane).
- `watch_fleet` — one row: the fleet switch `mode` (`roadrunner` | `gha`), `reason`, `updated_by/at`.
- `watch_roadrunner_health` — one row: `down`, streaks, `bad_since`, `detail` (e.g. "4 of 4 agents
  online; 2 of 2 Dagger engines up"), and the same for provisioning-api (`platform_*`).
- `GET /api/roadrunner/lanes` — fleet switch, health, thresholds, every lane row with its pinned
  workflows, and the candidates. `GET /api/outage` marks each repo's `lane_mode` / `lane`.
- `GET|POST /api/roadrunner/mode`, `POST /api/roadrunner/mode/drill` — the deploy-mode switch
  ([below](#deploy-mode-switch-per-repo-and-fleet)).

### Lane intent (surviving a lost store)

The app deletes a `watch_repo_lanes` row only when its repo, no longer watched, graduates to
primary (`lane_retired`), so lanes of watched repos that disappear can only mean the store was lost. On 2026-11-11 a repo test suite run by an LMNOP worker inherited cicd's
`DATABASE_URL`, ran its migrations and then `TRUNCATE`d every table: ~196 Roadrunner-first
lanes, the pinned-workflow ledger and `roadrunner_repos` went with it, and the lane-disabled
deploy workflows were re-baselined as `disabled_manually`.

Every tick now snapshots the lanes, their pinned-workflow baselines, `roadrunner_repos` and the
fleet switch to `WATCH_INTENT_PATH` (a file on the app's disk, not the database) and, **before
anything is actuated**, compares the store with the last snapshot. When lanes of still-watched
repos are missing (≥ 3 and ≥ 10 % of the snapshot) it logs `lane_state_lost` (Slack) and
restores them through the store calls the API uses: baselines first, then the lane mode, the
held/fallback state, an empty `roadrunner_repos`, and a fleet switch back at its defaults.
`WATCH_INTENT_AUTORESTORE=false` (or a failed restore) aborts the tick instead, keeping the
snapshot. By hand: `python -m app.watcher restore-lanes [FILE] [--apply]` (takes the watcher lease).

## Deploy mode switch (per repo and fleet)

Two modes, one switch per repo and one for the whole fleet:

| mode | GitHub Actions deploy workflow | Roadrunner deploy (`ci_failsafe_deploy`) |
|---|---|---|
| **`gha`** | enabled (restored exactly from the ledger baseline) | off (the interlock deploys nothing) |
| **`roadrunner`** | disabled while Roadrunner deploys (automatic fallback re-enables it) | on |

```bash
gh rr mode                                   # fleet switch, health, failover, this checkout's repo
gh rr mode --all                             # every lane
gh rr mode gha -R Exowatt-Labs/x -m "why"    # one repo → GitHub Actions (gha_first)
gh rr mode roadrunner -R Exowatt-Labs/x      # one repo → Roadrunner-first (re-arms a held one)
gh rr mode gha --all -m "Woodpecker upgrade" --dry-run   # what would happen, nothing changes
gh rr mode gha --all -m "Woodpecker upgrade"             # asks you to type 'all' (or --yes)
gh rr mode roadrunner --all                              # fleet back; skipped lanes are listed
```

The same is the Failsafe page's **Roadrunner-first** panel (per-row **Switch back** /
**Roadrunner-first** / **Re-arm**, and **Fleet: GitHub Actions** / **Fleet: back to Roadrunner**
with a dry-run preview and a confirm dialog), and the API:
`POST /api/roadrunner/mode` `{"scope": "repo" | "all", "repo": "Owner/name", "mode": "gha" |
"roadrunner", "reason": "…", "dry_run": false, "confirm": true}` (`confirm` is required for a real
`scope: all`; `reason` for `gha`). Answers carry `changed`, `previous`, a per-repo `plan`,
`skipped` and `warnings`.

- **Per repo** = the lane setting (`gha_first` / `roadrunner_first`, the same rows and ledger as
  `PUT …/lanes`). `roadrunner` is refused for repos that are not eligible (above) and for the
  standalone-primary apps (their fallback is `PUT …/primary-fallback`).
- **Fleet `gha`** puts every Roadrunner-first lane on its GitHub Actions fallback
  (`fallback_cause: fleet`): Roadrunner's switch goes off at once, the GitHub Actions workflows are
  re-enabled from the ledger, an undeployed HEAD is dispatched once, and **auto-resume is off**
  until the fleet switch is `roadrunner` again — an outage recovery does not bring anything back.
  `gha_first` repos are untouched. AutoGen/unifi keep their `;after=` gates (they fall back and
  dispatch only with required CI verified).
- **Fleet `roadrunner`** re-arms: a lane the fleet moved returns at the next tick where HEAD is
  deployed and no GitHub Actions deploy is running (no 15-min wait), unless it is **held**, or its
  main CI is red (`blocked_ci`, or the HEAD's newest Roadrunner pipeline failed in a non-deploy
  workflow): those stay on GitHub Actions held (`fallback_cause: fleet_ci_red`,
  `lane_fleet_skipped` event) and are listed in `skipped`; re-arm each with
  `gh rr mode roadrunner -R …`. Lanes in their own fallback keep their own rules.
- **Idempotent**: switching to the mode a repo/the fleet already has changes and logs nothing
  (`changed: false`).
- **Audited**: `lane_mode` / `fleet_mode` events with actor (`email` or `github:<login>`), reason,
  from/to, and the fleet plan counts; per repo `roadrunner_fleet_fallback`.
- **Safe mid-deploy**: nothing is cancelled. A Roadrunner deploy already past its switch finishes,
  and a lane with a live Roadrunner deploy (`ci/failsafe-deploy` pending, pipeline running)
  waits for it before handing over (no dispatch while it runs). Disabling a workflow does not
  cancel a GitHub Actions run in progress. Switching one repo to `gha` with an undeployed HEAD
  warns that GitHub Actions will not deploy that HEAD by itself.

**Auth** (`backend/src/app/mode_auth.py`): `gh rr` sends your GitHub token (`gh auth token`) as
`Authorization: Bearer` — no gcloud, no browser. cicd asks GitHub `GET /user` and
`GET /user/memberships/orgs/{org}` with it (the default `gh auth login` scopes include
`read:org`): reads need an active membership of an `RR_API_ORGS` org (Exowatt-Labs,
Exowatt-EMS, Exowatt-ExoDyne, Exowatt-PhysicalAI, couplet-physical-ai, copper-browser);
**writes need a cicd admin** — a login in `ROADRUNNER_ADMIN_LOGINS` (default `astherath`), an owner of
`ROADRUNNER_ORG`, or an active member of `ROADRUNNER_ADMIN_TEAM` (`org/team`, optional). Cached
`RR_API_AUTH_TTL_S` under an HMAC of the token; never stored or logged. A browser session or a
Google ID token works too (admins: `ROADRUNNER_ADMINS` emails). Anyone who may read may
`dry_run`. Switchyard's `SWITCHYARD_READ_TOKEN` reads modes as a non-admin person
(`switchyard@service.exowatt.com`); it cannot write (see [Access](index.md#access)).

## Automatic failover

Each tick (once a minute) the watcher checks:

- **Roadrunner**: Woodpecker's API answers, at least one agent with capacity has been in contact
  within 90 s (or is busy), and — with `ENGINE_HOSTS` — at least one Dagger engine reports up (entries marked `;health=0`, the office Mac mini's VM, which yields to macOS builds, are shown on the Now page but never counted here).
- **Apps platform**: provisioning-api `GET /api/health` (`PROVISIONING_HEALTH_URL`,
  `http://provisioning-api.example.internal:8000/api/health`; liveness only).

Debounce (`app.watcher.lanes.debounce`): "down" only when **every** check has failed for
`ROADRUNNER_DOWN_MINUTES` (**5**) — at least `ROADRUNNER_DOWN_SAMPLES` (2) of them, and a gap of
more than 3 min between checks starts the streak over (the watcher itself was not running). One
good check resets it, so a flapping service never trips it. "Up" after `ROADRUNNER_UP_SAMPLES`
(3) good checks in a row.

- **Roadrunner down 5 min → failover**: one `roadrunner_down` alert (Slack when enabled), and
  every Roadrunner-first lane falls back (`fallback_cause: outage`, quiet per-repo
  `roadrunner_outage_fallback`): workflows re-enabled, undeployed HEADs dispatched. When it is up
  again (`roadrunner_up`), lanes return after 15 min of sustained health — unless the fleet switch
  says `gha`. This replaced the old 3-checks-in-a-row (≈3 min) rule; the per-repo rules (no
  deploy after 10 min, failed deploy, 20 min pending) are unchanged.
- **Apps platform down 5 min → alert only** (`apps_platform_down` / `apps_platform_up`). Failing
  over would not help: GitHub Actions' `deploy-app.yml` (the org reusable,
  `Exowatt-Labs/.github`) deploys through the **same** provisioning-api
  (`API_BASE: http://provisioning-api.example.internal:8000`), so both lanes fail together.
  While it is down no *new* per-repo fallback starts (it would fail the same way and count toward
  the hold); a deploy that failed meanwhile falls back once provisioning-api is back, and GitHub
  Actions deploys it then.
- **Test it** without breaking anything: the `outage` [failure drill](#failure-drill) on one repo
  (`gh rr mode drill -R … --minutes 8 -m "failover drill"`), and `gh rr mode` shows the live
  health, streak start and when it would fail over.

## Shared Mac mini yield

The office Mac mini is first the macOS agent `rr-macos-1` (`!tier=macos`, 1 slot) and second
the host of a Linux engine VM (a third Dagger engine VM next to 153/154: pull requests, push
CI and deploys, since 2026-12-03) whose two agents are `dagger-ci-mini-1` and
`dagger-ci-mini-2`. While the macOS agent runs a workflow, the mini's Linux agents take no new
work; once it is idle they take work again. Running workflows are never touched.

Each tick (`app.watcher.agent_yield`) the watcher reads `GET /api/agents` and
`GET /api/queue/info`. If `RR_YIELD_TO` is busy it adds the server-side filter
`"!rr-yield": "macos"` to every agent whose name starts with `RR_YIELD_AGENTS`; no task carries
that label, so those agents match nothing. When it is idle it removes the key. Each change is
`GET /api/agents/:id` then `PATCH` of the whole agent with only `filters` changed (the PATCH
replaces name, filters and `no_schedule` together); `no_schedule` and other filter keys are left
alone, and one log line (`agent_yield_changed`) is written per change.

- `RR_YIELD_AGENTS` (`dagger-ci-mini-`): agent name prefix. `RR_YIELD_TO` (`rr-macos-1`): the
  macOS agent's name. Either empty = off.
- Only agents that opted in with the server-side filter `"rr-shared-host": "mac-mini"` (set by
  proxmox-management's `provision-dagger-vm.sh`; no task carries that label, so it never
  changes scheduling) are ever changed; the 153/154 agents and the macOS agent are refused even
  if the prefix matches. Any read error changes nothing that tick; no PATCH when already in the
  right state.
- macOS agent not registered: nothing changes (it may still be running work; a resume could
  start a Linux workflow beside it). The tick logs `agent_yield_target_missing`.
- See it: `GET /api/agents` (admin token) shows `"!rr-yield": "macos"` in the yielded agents'
  `filters`; the watcher's `tick` log carries `agent yield: <name>: yield|resume` actions.
- Force it off: set `RR_YIELD_AGENTS: ""` in `app-manifest.yml` and deploy. That stops the
  watcher from touching the agents but does not undo a yield in effect at that moment: if an
  agent still shows `!rr-yield`, remove that key from its filters (Woodpecker admin → Agents, or
  GET + PATCH the full agent).

## Onboarding — one call

Prerequisite: the repo's pipeline files are on main (the app templates ship them) with the
real app name in `app-manifest.yml`, and its `CLAUDE.md`/`AGENTS.md` carries the `gh rr`
[agent note](#agent-note) (templates ship it too). Then a repo admin (the person who created the repo is
one) makes the bot an admin — **that grant is the whole request**:

```bash
gh api -X PUT repos/Exowatt-Labs/<name>/collaborators/exowatt-woodpecker-bot -f permission=admin
```

Within a minute the outage watcher's tick sees the grant (the bot's direct-admin repos) and
onboards the repo: **primary** for an app repo whose `deploy.yaml` is the Roadrunner-primary
kind, **ci** for a template repository (or a repo with only `ci.yaml`). It never touches a
repo whose `deploy.yaml` is gated on `ci_failsafe_deploy` (the GitHub Actions-primary kind).
Done = the bot's direct admin grant is gone again and `ci/woodpecker/*` statuses appear on
main; the deploy status links the Woodpecker pipeline, the same run is
`https://cicd.apps.exowatt.com/pipelines/<woodpecker repo id>/<number>`.

A repo that cannot go yet keeps its grant and is retried; each refusal is logged at most once an
hour per repo:

- **waiting** (`roadrunner_auto_waiting`): the app is not set up yet, i.e. `app-manifest.yml` still
  has a template placeholder name (`my-app`, …). The apps platform grants the bot admin on every new
  app repo at creation, so every fresh app waits here until its owner names it. Expected, so quiet:
  kept in `GET /api/outage/events`, left off the Failsafe page's event log and timeline, never alerted.
- **failed** (`roadrunner_auto_failed`, on the Failsafe page): any other refusal (no manifest, a
  failsafe-gated `deploy.yaml`, webhook problems, a GitHub/Woodpecker error for that repo).
- **skipped** (`roadrunner_auto_skipped`): nothing to put on Roadrunner (no `.woodpecker` files).

A tick reads at most 4 granted repos and onboards at most 2. New grants (no auto-onboarding event
in the last 2 h) go first; repos already waiting or refused take turns (round-robin by tick), so
any number of abandoned, never-named apps cannot starve a ready one: it is reached within
`ceil(waiting / 4)` minutes. The bot's grants are read from up to 10 pages of `/user/repos`.

The same onboarding is an API for people (explicit mode, status, offboarding). As a
signed-in Exowatt person (browser session, or on the VPN a Google ID token from
`gcloud auth print-identity-token` as `Authorization: Bearer`):

```bash
curl -fsS -X POST https://cicd.apps.exowatt.com/api/roadrunner/repos \
  -H "Authorization: Bearer $(gcloud auth print-identity-token)" \
  -H 'Content-Type: application/json' \
  -d '{"repo": "Exowatt-Labs/<name>"}'          # mode defaults to "primary", deploy to true
```

A cicd admin can make the same call with a GitHub token through
`POST /api/roadrunner/mode/primary` ([graduating](#graduating-a-watched-repo-to-primary)), or as `ci`
through `POST /api/roadrunner/mode/ci`.

What it does, idempotently, as `exowatt-woodpecker-bot`:

1. checks `.woodpecker/deploy.yaml` (primary: present and not gated on `ci_failsafe_deploy`)
   and that `app-manifest.yml` no longer carries a template placeholder name;
2. activates the repo in Woodpecker as the bot (Woodpecker creates the webhook to
   `ci.example.com`), or takes over an existing activation; sets
   `require_approval=forks`, `timeout=45`, `allow_pr=true`;
3. verifies the webhook (push + pull_request, active);
4. adds the `woodpecker-bot` team with **push** and removes the bot's own admin grant;
5. records the repo in `roadrunner_repos` (the watcher's inventory);
6. primary: starts a pipeline on main unless HEAD already has one — for a new app this is
   the **first deploy** — and returns its links (`pipeline.cicd_url`,
   `pipeline.woodpecker_url`).

Answers: `200` with `steps` and `warnings` (one of them when neither `CLAUDE.md` nor
`AGENTS.md` on the default branch mentions `gh rr` — see [Agent note](#agent-note)); `409 needs_admin_grant` with the exact `gh`
command; `422` for missing / failsafe-gated pipeline files or a placeholder manifest name.

`GET /api/roadrunner/repos` lists the inventory with each repo's last HEAD verdict.
`DELETE /api/roadrunner/repos/<owner>/<name>` deactivates the repo in Woodpecker (history
kept) and drops it from the inventory — the person who onboarded it, or a cicd admin
(`ROADRUNNER_ADMINS`). Removing the webhook needs the bot to be a repo admin again: grant it
(same `gh` command), then call `DELETE` right away; offboarding removes that grant again so the
watcher can't re-onboard the repo. (A grant on a repo that is still registered only re-verifies
it — it never starts a deploy.)

### Agent note

Onboarding is not done until the repo tells its agents where builds run. **Required step:** the
repo's most-read agent instructions file carries a `## CI/CD` section — an existing `CLAUDE.md`,
else `AGENTS.md`; if both exist, the one the other imports or points to (`CLAUDE.md` = `@AGENTS.md`
→ `AGENTS.md`), or both if they are independent; neither → create `CLAUDE.md`. Add it once (skip a
file whose `## CI/CD` section already names `gh rr`):

```markdown
## CI/CD

This repo builds and deploys on **Roadrunner** (Exowatt's Woodpecker + Dagger CI, `.woodpecker/`). Check builds with `gh rr status`, `gh rr watch`, `gh rr logs`, `gh rr rerun` (install: `gh extension install exowatt-oss/roadrunner && gh alias set rr roadrunner --clobber`) — `gh run` only sees GitHub Actions, which is just the automatic fallback here. Console: https://cicd.apps.exowatt.com.
```

A CI-only repo (mode `ci`, no Roadrunner deploy) says instead: *This repo runs its CI on
**Roadrunner** (Exowatt's Woodpecker + Dagger CI, `.woodpecker/`); it does not deploy from
there.* — then the same `gh rr` sentence, ending *`gh run` only sees GitHub Actions.* and the
console link. A docs-primary repo (Roadrunner publishes the docs site; no Roadrunner app deploy)
must not call GitHub Actions an *automatic* fallback — its `deploy-docs.yml` is a manual emergency
path only:

```markdown
## CI/CD

This repo builds and publishes its docs (https://<site>.docs.exowatt.com) on **Roadrunner** (Exowatt's Woodpecker + Dagger CI, `.woodpecker/`). Check builds with `gh rr status`, `gh rr watch`, `gh rr logs`, `gh rr rerun` (install: `gh extension install exowatt-oss/roadrunner && gh alias set rr roadrunner --clobber`) — `gh run` only sees GitHub Actions, where docs publishing is a manual emergency path only (`gh workflow run deploy-docs.yml --ref main` if the Roadrunner publish is down). Console: https://cicd.apps.exowatt.com.
```

A repo that both deploys an app on Roadrunner and publishes docs there keeps the deploy wording and
adds: *Docs publish on Roadrunner too; `deploy-docs.yml` is a manual emergency path, not an
automatic fallback.* Apps from the `app-template-*` repos already carry the equivalent note in
`CLAUDE.md`. **Check:** `grep -l 'gh rr' CLAUDE.md AGENTS.md` on `main`; the onboarding answer
warns when it finds none (`check_files` in `backend/src/app/roadrunner.py`; the auto path records
the warnings on the `roadrunner_onboarded` event).

## Why a bot token and not a GitHub App

The GitHub Apps we have (`exowatt-ci-failsafe`: actions, statuses, contents;
`exowatt-woodpecker-sweeper`: hooks, contents, pull requests) cannot add a team to a repo or
change collaborators. That needs **Administration: write** (repo) and **Members: read** (org),
which an owner of the App's org (Exowatt-EMS) must add in the GitHub UI and an Exowatt-Labs
owner must then approve on the installation. Even with it, the bot account would still need
admin on the repo for Woodpecker to create the webhook, and the API would need its own
proof that the caller administers the repo. The repo admin's one-line grant is that proof,
so onboarding uses the bot's own token (`GITHUB_BOT_TOKEN`, GitHub OAuth, scopes `repo` +
`read:org`; source file `~/.config/exowatt/ci/woodpecker-bot-github-token` on the operator
laptop; rotate by device flow signed in as the bot, then `set_app_env`).

## Build status for agents — `/api/rr` and `gh roadrunner`

`gh run` only sees GitHub Actions. For Roadrunner builds, agents and people use the gh
extension [`exowatt-oss/roadrunner`](https://github.com/exowatt-oss/roadrunner)
(`gh roadrunner status|watch|logs|rerun|cancel|setup|open|mode`, alias `gh rr`), which calls this API
(`gh rr mode` calls the [deploy-mode API](#deploy-mode-switch-per-repo-and-fleet)):

| Call | Needs | Answer |
|---|---|---|
| `GET /api/rr/status?repo=Owner/name[&sha=…\|&pr=N\|&branch=…]` | read | the commit's pipelines (newest first, max 8): workflows → steps with state, exit code, duration; `state` (`success`, `failure`, `running`, `pending`, `blocked`, `none`), the commit's `ci/woodpecker/*` + `ci/failsafe-deploy` statuses, the repo's Roadrunner `mode` (`primary`, `ci`, `roadrunner-first`, `failsafe`, `ci-only`) and `mode_note` (for a roadrunner-first repo it also says when the lane is in fallback or held on GitHub Actions), cicd + Woodpecker links. No target = the default branch's HEAD. In a `killed` pipeline, workflows and steps whose rows still say running/pending (ghosts, or an agent still stopping) are reported `killed`, timed up to the cancel. |
| `GET /api/rr/logs?repo=…[&pipeline=N][&step=name\|workflow/step\|id][&lines=200][&format=text]` | read | the tail of one step's log; default = the first failed step of the commit's newest pipeline (else the running step, else the last one). |
| `POST /api/rr/rerun` `{"repo": …, "pipeline": N}` (or `sha`/`pr`/`branch`) | write | restarts a finished pipeline (Woodpecker's Restart: a rerun of a push to main deploys again). |
| `POST /api/rr/cancel` `{"repo": …, "pipeline": N}` (or `sha`/`pr`/`branch`: the commit's newest running/pending pipeline, else its newest) | write | cancels a running or pending pipeline (Woodpecker's Cancel: every running/pending workflow is killed); answers `workflows` (the ones it stopped), `status` after (`killed`) and `still_marked_running`: workflow rows Woodpecker still says are running, either because their agent is stopping them or because they are ghosts (the agent dropped them without reporting, so the rows stay `running`). Woodpecker's 204 plus a killed pipeline is the success either way. A finished pipeline is `409 not_running`. This is how people and agents stop a wedged pipeline: Woodpecker's own UI is admin-only. |
| `POST /api/rr/setup` `{"repo": "Owner/name"}` | write | runs the repo's manual `.woodpecker/setup.yaml` pipeline on the default branch with `APP_SETUP=1` (and `CI_ROADRUNNER_TRIGGER=rr-setup`); refuses with `409 no_setup_pipeline` when the file is absent or `409 setup_running` when an equivalent run is already active. The platform-side setup is idempotent. |

App owners and their agents cannot log into Woodpecker by design, but setup is needed after adding
manifest capabilities such as `slack:` or `auth:`. Any user with GitHub write access can run the
idempotent platform-side re-setup with `gh rr setup Exowatt-Labs/<app>` (the sibling
`exowatt-oss/roadrunner` PR adds this command), or call the API directly:

```bash
curl -X POST -H "Authorization: Bearer $(gh auth token)" -H 'Content-Type: application/json' \
  -d '{"repo":"Exowatt-Labs/<app>"}' https://cicd.apps.exowatt.com/api/rr/setup
```

- **Auth:** the caller's own GitHub token, `Authorization: Bearer $(gh auth token)` (the edge's
  `api_auth: both` passes Bearer requests to the app). cicd asks GitHub `GET /user` +
  `GET /repos/{repo}` with it, keeps `{login, permission}` in memory for `RR_API_AUTH_TTL_S`
  (300 s; bad tokens 60 s) under an HMAC of the token with a per-process random key, and uses
  the token only for the caller's own GitHub reads (PR / branch → commit, commit statuses).
  It is never stored, logged, or returned. Woodpecker is read, restarted, cancelled and setup-triggered with cicd's own
  `WOODPECKER_TOKEN`. Setup also verifies `.woodpecker/setup.yaml` on the default branch with the caller's token. Repos outside `RR_API_ORGS` (Exowatt-Labs, Exowatt-EMS, Exowatt-ExoDyne, couplet-physical-ai, copper-browser)
  are refused before anything is looked up, and permission is checked before Woodpecker is asked.
  An old name of a transferred or renamed repo (e.g. `Exowatt-Labs/dodo-sim`, now
  `Exowatt-ExoDyne/dodo-sim`) works: cicd follows GitHub's redirect once, on the API host, and
  answers under the new name (refused if the new owner is outside `RR_API_ORGS`).
- **Rate limits** (per GitHub login, in memory): reads burst 60 then 1/s; reruns burst 5 then
  1/min; cancels burst 5 then 1/min (`RR_API_CANCEL_BURST`, `RR_API_CANCEL_PER_S`); setup shares
  the rerun limit. `429` carries
  `Retry-After`.
- **Audit:** Woodpecker sees only cicd's bot, so every rerun, cancel and setup is logged with the
  caller's GitHub login: `rr_rerun` / `rr_cancel` / `rr_setup` (`login`, `repo`, `pipeline`; a cancel also
  `was`, `workflows`, `commit`).
- **Errors** are `{"detail": {"error": <code>, "message": …}}`: `missing_token`/`bad_token`
  (401), `needs_write` (403), `no_access`, `not_roadrunner` (no active Woodpecker repo — it
  builds on GitHub Actions; use `gh run`), `unknown_ref`, `unknown_pr`, `unknown_step`,
  `unknown_pipeline`, `no_pipeline` (404), `still_running` (rerun), `not_running` (cancel, 409),
  `no_setup_pipeline`, `setup_running` (setup, 409),
  `rate_limited` (429), `woodpecker_refused`,
  `github_unavailable`/`woodpecker_unavailable` (502).
- Code: `backend/src/app/rr_api.py`, `routers/rr.py`; tests `tests/test_rr_api.py`.

## PR pipelines run the base config (Woodpecker configuration extension)

Woodpecker builds a pull request with the `.woodpecker/*.yaml` at the PR's commit, so by default
a PR defines the checks it is judged by. It can drop `cargo test` from its own `--run`, pin an
older ci-dagger, or delete a step, and its `ci/woodpecker/pr/*` statuses still read green.

cicd serves a [configuration extension](https://woodpecker-ci.org/docs/usage/extensions/configuration-extension)
at `POST /api/rr/v1/woodpecker/config` (`backend/src/app/wpconfig.py`):

| Request | Answer |
|---|---|
| `pull_request*` event, repo in `RR_API_ORGS`, base branch has a config, the PR's config differs from it | **200**: the base branch's config files. They are read at the base head commit with the exowatt-ci-failsafe App, or, for a repo the App's installation cannot see, with `GITHUB_BOT_TOKEN` (exowatt-woodpecker-bot, the identity Woodpecker itself fetches configs with), and stamped with a `# cicd (Roadrunner): pull request #N runs main's pipeline config (<sha>)` comment. |
| any other event (push, tag, cron, manual, deployment); a PR config identical to the base's; a base with no config (the onboarding PR) | **204**: keep the forge config. |
| GitHub unreachable, or neither identity can read the base branch | **502**: Woodpecker fails the pipeline creation (fail closed); restart it. Never the PR's own config. |
| no valid Woodpecker signature (RFC 9421 ed25519 over `@request-target` + `content-digest`, ≤ 5 min old) | **401**. |

The PR's **code** is still what gets built and tested. What comes from the base is only the
pipeline definition: steps, ci-dagger tag, `--run` and images.

**It is inert until Woodpecker is told to call it.** Enabling it needs these changes, outside
this repo:

1. **Woodpecker server** (CT 152, `/etc/woodpecker/woodpecker-server.env`; source of truth
   proxmox-management `deploy/woodpecker/woodpecker-server.env` + `provision-server-ct.sh`,
   then restart `woodpecker-server`):
   `WOODPECKER_EXTENSIONS_ALLOWED_HOSTS=192.0.2.10`. This is cicd.apps.exowatt.com and
   ci.dev.exowatt.com (NPMplus). The default, `external`, refuses private addresses, so
   without this setting every call fails.
2. **Which repos.** Pick one:
   - all repos: `WOODPECKER_CONFIG_EXTENSION_ENDPOINT=https://cicd.apps.exowatt.com/api/rr/v1/woodpecker/config`
     in the same env file;
   - per repo (repo admin): Woodpecker UI → repo → Settings → Extensions → Config extension
     endpoint = the URL above (API: `PATCH /api/repos/<id>` `{"config_extension_endpoint": "…"}`).

   Start per repo with a CI-only repo, then roll out.
3. **Optional:** pin the signing key on cicd with `WOODPECKER_EXTENSION_PUBLIC_KEY` (the PEM
   from `https://ci.dev.exowatt.com/api/signature/public-key`). Otherwise it is fetched once
   from `WOODPECKER_URL`.
4. **Branch protection** makes it binding. Without required `ci/woodpecker/pr/*` contexts on the
   base branch, a red PR still merges. As of 2026-10-26, e.g. bingo `main` has no protection or
   rulesets.

Trade-offs once enabled:
- cicd is on the pipeline-creation path of every event of an enabled repo (Woodpecker waits
  10 s and retries 3 times). Non-PR events get a 204 without a GitHub call.

Reliability (since 2026-10-27; the first incident was every Exowatt-EMS PR getting a 502 because
the App's EMS installation selected only 2 repos):
- **Two identities.** The App first, then the bot token. A repo is unreadable only if both fail.
- **Retries.** Transport errors, 429 and 5xx are retried (0.3 s, 1 s) inside one Woodpecker
  attempt (7 s budget, 3.5 s per GitHub call); access errors (401/403/404) go straight to the
  next identity.
- **Cache.** Base config files are cached by (repo, commit sha, config path) for 10 min. A
  commit's files never change; failures are never cached. The base head is looked up on every
  request, so a new commit on `main` takes effect immediately.
- **Audit.** `backend/scripts/wpconfig_audit.py` (read-only, run on the cicd CT; usage in its
  docstring) reads every active Woodpecker repo's base config once per identity and lists
  `APP-GAP` (only the bot can read it: add the repo to the App's installation) and `UNREADABLE`
  (every PR event of that repo fails). The log events are `wp_config`, `wp_config_fallback`
  (`via=bot`), `wp_config_retry` and `wp_config_failed`.
- A PR that changes `.woodpecker/**`, such as a ci-dagger pin bump, runs the base config. Its
  change first runs on the push to main after merge.

Still open after enabling:
- A PR controls the scripts and test code its pipeline runs (`Makefile`, `scripts/*.sh`,
  `build.rs`, the tests themselves). That is code review's job.
- With the `local` backend, PR jobs reach the Dagger engine socket. They can write any named
  cache volume and read `/etc/woodpecker/zot-ci-cache`. ci-dagger v0.9.0 verifies what its Rust
  and Verus paths consume; GOCACHE, `uv-cache-*` and `bun-cache-*` remain trusted. The fix is a
  push-only, event-scoped zot credential and per-repo (HMAC-namespaced) volume names, both
  Roadrunner infra changes.
- MBS (Merkle Build Service) already takes its template from the base branch's
  `.mbs/pipeline.json`, and its T2 runs cicd's own `mbs-verify.yaml` on `main`.

## PR host guard

Roadrunner's agents use Woodpecker's `local` backend: a step's `commands` run as the
`woodpecker` user **on the engine VM itself** (VM 153/154, or the office Mac mini's Lima VM), next to the agent token, the
dependency-cache credential, the native-PostgreSQL admin URL and both Dagger engine sockets. The
one sanctioned entry point there is `/usr/local/bin/ci-dagger` (proxmox-management
`deploy/woodpecker/ci-dagger`). For a `pull_request*` run it uses the PR engine, the read-only
cache identity, and a neutral working directory. Anything else in a PR step (`bash scripts/x.sh`,
`python3 tests/y.py`, a repo-local `dagger call -m ./ci`) runs pull-request checkout content
on the host, outside that isolation.

The config extension above therefore also checks **the config a PR actually runs**. That is
the base branch's config, the PR's own if it is identical, or the PR's own for the onboarding
PR. The check is `backend/src/app/wpguard.py` (tests in `tests/test_wpguard.py`). Every step
that can run for a `pull_request*` event must:

- use `image: bash` or `sh` (the image is the host shell on the local backend), with no
  `entrypoint`, no plugin steps and no `services`;
- contain only `ci-dagger vX.Y.Z <function> …` calls, or read-only inspection builtins (`grep`,
  `test`/`[`, `echo`, `printf`, `wc`, `head`, `tail`, `true`/`false`/`exit`) on files inside the
  checkout. These may be joined by `&&`, `||`, `;`, `|`, `if … fi` and `{ … }`;
- have no subshells, no `&`, no command substitution (`$$(…)` or backticks) outside single
  quotes, and no redirection except to `/dev/null` or between stdout and stderr;
- never substitute a PR-controlled Woodpecker variable at compile time, i.e.
  `$CI_COMMIT_MESSAGE` or `${CI_COMMIT_SOURCE_BRANCH}` written with one `$`. Use `$$VAR`, quoted;
- set no `environment` key that changes how the host shell or ci-dagger pick programs, the
  engine or the cache identity. That covers `PATH`, `HOME`, `BASH_ENV`, `LD_*`, `GIT_*`, `SSH_*`,
  `CI_*`, `WOODPECKER_*` and `_EXPERIMENTAL_DAGGER_*`. A step can override `CI_PIPELINE_EVENT`,
  and ci-dagger routes on it.

Work that needs a script belongs inside the Dagger call: `--run=…` of a toolchain primitive, or
`container-run --image=<digest> --run='bash scripts/x.sh'`. Steps that only make sense with host
credentials (an ssh deploy key, the trusted engine) run on `push`/`manual` to `main` only.

`RR_PR_HOST_GUARD` (cicd env) selects the mode:

| Mode | Effect |
|---|---|
| `off` | No check. |
| `warn` | Logs one `wp_pr_host_guard` event per finding (`repo`, `file`, `step`, `reason`) and serves the config unchanged. `wp_config` carries `guard_findings`. |
| `enforce` (default) | Also replaces each violating step with a step of the same name, `depends_on` and `when` that prints the reason and fails. The PR shows which step must move into Dagger, and every other step still runs. |

`enforce` is the default since 2026-10-27, when the fleet scan printed `guard_findings=0` (301
repos). An onboarding PR (no Roadrunner config on the base branch yet) is checked against its own
config, so a new repo's first `.woodpecker/` must already follow these rules.

**Fleet scan.** `backend/scripts/wpconfig_audit.py --guard` (on the cicd CT, read-only) prints
one `GUARD` line per finding in every active repo's base config. Under `enforce`, a finding is a
PR step that fails with its reason, so run the scan before tightening the rules. To roll back, set
`RR_PR_HOST_GUARD=warn` (or `off`) in the cicd env (platform-ops `set_app_env`, then restart); the
extension's base-config behaviour is unchanged either way. The guard fails open: an error inside it is logged as
`wp_pr_host_guard_error` and the extension answers as if the guard were off.
