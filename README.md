# cicd

A calm, self-hosted console for a Woodpecker + Dagger CI installation: every pipeline, run,
step log and Dagger trace in one place, with the fleet and the runners that carry them. It also
hosts the GitHub Actions outage failsafe, the `gh rr` API, an AI PR reviewer's stats, a build
cache verification service (MBS) and an optional agent that fixes red CI on a schedule.

The app is a FastAPI backend plus a React single-page frontend. The backend proxies every
upstream server-side, so the browser never sees a token. Everything is optional: an unset
upstream renders "not connected yet" instead of failing, and `CICD_DEMO_MODE=true` serves
realistic sample data with no CI next to it.

Created at [Exowatt](https://exowatt.com). Licensed [Apache-2.0](LICENSE).

## What it does

- **Now** — live runs, queue, agent capacity, failing main lines, today's activity.
- **Runs, run story, waterfall** — each pipeline with steps, durations and step logs, plus the
  Dagger trace for every step (nested spans, cached vs executed) when Tempo and Loki are set.
- **Repositories** — per-repo history and deploy outcomes.
- **Failsafe** — watches githubstatus.com and your own GitHub Actions traffic and, when Actions
  is down, fails deploys over to Roadrunner and back again. Slack alerts, drills, and a backtest
  against real incident history.
- **Lanes** — make a repo Roadrunner-first, primary or CI-only, with durable intent that
  survives a wiped database.
- **Insights** — timing, lane mix, runners, engine health, and a cost and speed comparison
  against Actions.
- **PR reviewer** — poller, budget, queue, spend and every review of a self-hosted AI reviewer.
- **MBS** — content-addressed build artifacts with a Merkle ledger of verified work.
- **LMNOP** — an optional scheduled agent that opens a fix PR for a red main line.
- **`/api/rr/v1/...`** — status, logs, rerun, cancel (the [`gh rr`](https://github.com/exowatt-oss/roadrunner)
  CLI talks to it) and the signed Woodpecker config extension, authorized with the caller's own
  GitHub token.

## Quick start with sample data

```bash
cp .env.example .env          # CICD_DEMO_MODE=true: no CI needed
task install
task dev:backend              # http://localhost:8000
task dev:frontend             # http://localhost:5173 (proxies /api)
```

`task lint` and `task test` run the checks. The backend tests need a Postgres for the watcher
and MBS suites (`CICD_TEST_DATABASE_URL`); they create and drop a throwaway database.

## Deploy

One host, Python 3.12, Node 20+, Postgres, and a reverse proxy that signs people in. Full
steps: [docs/deploy.md](docs/deploy.md), then [docs/configure.md](docs/configure.md) for the
upstreams you want to connect, and [docs/auth.md](docs/auth.md) for identity.

```bash
git clone https://github.com/exowatt-oss/cicd.git && cd cicd
cp .env.example .env && $EDITOR .env        # CICD_DEMO_MODE=false
task install && task build                  # frontend/dist is what the backend serves
sudo ./deploy/install.sh                    # systemd unit, database, env file
```

The console is meant to sit behind oauth2-proxy (or any forward-auth proxy) on a private
network. Auth mode `none` is for a single operator behind a VPN.

## Configuration

Everything is environment variables; see [`.env.example`](.env.example) and
[docs/configure.md](docs/configure.md). Nothing is required: connect the upstreams you run.

## Repository layout

| Path | What it holds |
| --- | --- |
| `backend/src/app/` | FastAPI app: upstream proxies, watcher, lanes, MBS, LMNOP, the `gh rr` API |
| `frontend/src/` | React SPA (Vite, TanStack Query, semantic colour tokens, light/dark) |
| `docs/` | Operator docs |
| `deploy/` | systemd unit, nginx and oauth2-proxy examples, install script |
| `agents/lmnop/` | the optional CI-fixing agent (systemd, sandbox, CLI) |
| `mbs/` | MBS client and shared verification library |
| `infra/macos-agent/` | installer for a macOS Woodpecker agent with release signing |

## License

[Apache-2.0](LICENSE). See [NOTICE](NOTICE).

## Contributing

See [CONTRIBUTING](https://github.com/exowatt-oss/.github/blob/main/CONTRIBUTING.md).
Commits are signed off (`git commit -s`); no CLA.

## Security

Report privately with [GitHub advisories](https://github.com/exowatt-oss/cicd/security/advisories/new)
or security@exowatt.com. See the [security policy](https://github.com/exowatt-oss/.github/blob/main/SECURITY.md).
