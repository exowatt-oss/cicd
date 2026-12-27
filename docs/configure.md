# Configure

Every upstream is optional. An unset URL renders as "not connected yet" on its page, and the
app never fails to start because of one. Connect them in the order of the sections below; each
one is independent.

Environment is read from the process environment, or from `.env` in the working directory.
Production reads `/etc/cicd/cicd.env` (see [deploy.md](deploy.md)). `_url` settings that point
at a host are also listed in the manifest's `env:`, and secrets in its `secrets:`.

## Core

| Variable | Meaning |
| --- | --- |
| `APP_ENV` | `prod` (default) or `local`. `local` allows `DEV_BYPASS_AUTH` and demo mode. |
| `PUBLIC_URL` | The console's external URL. Links in rows, PRs and MBS artifacts are built from it. |
| `DATABASE_URL` | Postgres for the watcher, lanes, MBS and LMNOP. Without it those pages say "not configured"; everything else still works. |
| `LOG_LEVEL` | `INFO` by default. JSON logs on stdout. |
| `CORS_ORIGINS` | JSON list; only needed if the SPA is served from another origin. |
| `CICD_DEMO_MODE` | `true` serves built-in sample upstreams that speak the real wire formats. |

## Woodpecker (runs, pipelines, logs)

`WOODPECKER_URL` is the server's REST API base, `WOODPECKER_PUBLIC_URL` the browser-facing one
used in links, and `WOODPECKER_TOKEN` a token with read access. The watcher needs admin rights
to create pipelines and to set the `ci_failsafe_deploy` variable. Without a token the Pipelines
pages are read-limited to what the unauthenticated API returns.

`WOODPECKER_CONFIG_PUBKEY` is the base64 ed25519 public key of the server, for the config
extension that serves a pull request the base branch's pipeline config; `WOODPECKER_CONFIG_HOST`
optionally pins the PR host the extension answers for.

## Tempo and Loki (traces and step output)

`TEMPO_URL` (OTLP JSON API) and `LOKI_URL` provide the trace waterfall and the per-span output.
`TRACE_SERVICE_NAMES` is the comma-separated service names to match (default
`dagger-woodpecker,dagger-gha`). Without both, the run story shows pipeline steps and Woodpecker
step logs only.

## Runners

`SCALESET_URL` + `SCALESET_TOKEN` point at the scale-set controller: `GET /api/state` and
`GET /metrics` (Bearer). This powers the Runners page and the capacity numbers. Any other
controller serving those two shapes works; `ENGINE_NODE_EXPORTER_URL` and `WEBHOOK_METRICS_URLS`
add the engine and webhook health panels.

`GITHUB_BOT_TOKEN` is an OAuth token (`repo`, `read:org`) of the machine account that onboards
repos to your CI and reads their settings; `ROADRUNNER_BOT_LOGIN` is its login.
`GITHUB_API_URL` defaults to `api.github.com` (set it for GitHub Enterprise).

## Failsafe (GitHub Actions outage watcher)

A GitHub App on your organisation with `actions: write`, `statuses: write`, `contents: read`,
its id in `FAILSAFE_APP_ID` and its private key, base64-encoded on one line, in
`FAILSAFE_APP_KEY_B64`. `WATCH_REPOS` (`WATCH_REPOS_2`, … up to `WATCH_REPOS_20`) is the
comma-separated list of `owner/name` to watch. `SLACK_BOT_TOKEN` plus `SLACK_ENABLED=true`
turns on alerts in `SLACK_CHANNEL`; it starts in `SLACK_DRY_RUN=true`. See [outage-watcher.md](outage-watcher.md).

## Lanes

`ROADRUNNER_ADMINS` is the comma-separated allowlist of admins for lane changes, drills and
overrides. `ROADRUNNER_DRILL_MAX_MINUTES` caps a drill (default 120, 480 max).

## PR reviewer

`PR_REVIEWER_URL` + `PR_REVIEWER_STATS_TOKEN` (Bearer) point at a running
[gh-pr-reviewer](https://github.com/exowatt-oss/gh-pr-reviewer) stats API. The page is read only;
the reviewer itself is deployed separately.

## MBS

`S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY`, `S3_BUCKET` (any S3-compatible
store, path-style) and `MBS_S3_PUBLIC_ENDPOINT` for the presigned URLs clients fetch from.
Release artifacts are additionally signed with a key pair you set on the CLI side. Inert until a
repo is enabled on the MBS page. See [mbs.md](mbs.md).

## LMNOP (the CI-fixing agent)

A second GitHub App (`contents: write`, `pull_requests: write`, `checks: read`), id in
`LMNOP_APP_ID`, key base64 in `LMNOP_APP_KEY_B64`; `LMNOP_APP_SLUG` for links. The agent runs
from `agents/lmnop/` on the same host (it uses the Claude Agent SDK, so it needs
`ANTHROPIC_API_KEY` or a gateway base URL in the agent's own environment) and asks `LMNOP_MODEL`
for the work. `LMNOP_ADMIN_EMAILS` may schedule it and press "Run
now". Its Python dependencies resolve from the reference deployment's package index (the
`[[tool.uv.index]]` in the root `pyproject.toml`), because `agent-runtime` is published there;
the console itself needs nothing but PyPI. See [lmnop.md](lmnop.md).

## Optional extras

- `SWITCHYARD_READ_TOKEN` — see [auth.md](auth.md#service-identities). The name is historical.
- `PROVISIONING_HEALTH_URL` — an extra row on Now, for whatever platform provisions the app.
- The rest of the `LMNOP_*` tuning (cooldown, parallelism, PR close rules) — see the settings
  docstring in `backend/src/app/config.py`.
