# cicd

One place to see your CI: runs, steps, logs and Dagger traces, the runners that carry them,
the GitHub Actions outage failsafe, lanes, insights, the PR reviewer's budget, MBS, and the
`gh rr` API.

The browser only ever talks to this app. The FastAPI backend calls every upstream
server-side, with tokens in its own environment, and serves the React app. If an upstream is
not configured the page says "not connected yet" rather than erroring, so you can connect
them one at a time, or none: `CICD_DEMO_MODE=true` serves sample data with no CI at all.

## Read this first

1. [Deploy](deploy.md) — one host, Postgres, a reverse proxy.
2. [Authentication](auth.md) — forward-auth proxy or single-operator mode.
3. [Configure](configure.md) — the upstreams, one section each.
4. [Run it](run.md) — services, upgrades, backups.

Then the feature docs: [Outage watcher](outage-watcher.md), [Insights](insights.md),
[Roadrunner onboarding](roadrunner.md), [PR reviewer](pr-reviewer.md), [MBS](mbs.md),
[LMNOP](lmnop.md) and its [API contract](lmnop-contract.md), [macOS agents](macos.md).

## What each page is for

| Page | What it reads | What it is for |
| --- | --- | --- |
| Now | Woodpecker pipelines, scale-set state | what is running, queued, or red on main right now |
| Runs / run story | Woodpecker pipelines, Tempo, Loki | what a run did, step by step, with its trace and logs |
| Repositories | Woodpecker repos | per-repo history and deploy outcomes |
| Failsafe | githubstatus.com, GitHub Actions, Woodpecker | handing deploys to your own CI while Actions is down |
| Lanes | the lane ledger | Roadrunner-first, primary or CI-only, and the failure drills |
| Insights | run history, runner events | timing and lane mix, and what the two lanes cost you |
| PR reviewer | the reviewer's stats API | what the reviewer is doing and what it costs |
| MBS | its own database and object store | verified, content-addressed build artifacts |

## Design rules

Neutral surfaces, one accent for "reached production", status as icon plus label, no
horizontal scrollbars, light/dark/system. Semantic tokens only — never raw hex in a page.
