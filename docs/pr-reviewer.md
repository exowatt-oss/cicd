# PR Reviewer

The **PR Reviewer** page (`/pr-reviewer`) tracks Exowatt's self-hosted AI pull-request reviewer,
[gh-pr-reviewer](https://github.com/exowatt-oss/gh-pr-reviewer) (app:
<https://gh-pr-reviewer.apps.exowatt.com>, docs: <https://gh-pr-reviewer.docs.exowatt.com>).
It answers four questions: is the reviewer polling, what is it reviewing right now, what does it
cost (against its monthly budget and against the GitHub Copilot baseline), and what did it say on
each pull request.

## What the page shows

Two tabs, kept in `?tab=overview|details` (Overview by default; switching replaces the history
entry).

### Overview

For people who don't run the reviewer:

- **Headline** — a status pill (*Polling · Wingman v2* with the Graft mark), coverage
  (*3 orgs · 133 repos*, placeholder orgs left out), live work (*N running · M queued*), the
  monthly budget meter, and a *Poller failing* line **only** while the poller is failing now: no
  `last_poll_at`, or a `last_error_at` at or after `last_poll_at`. An error followed by a good
  poll is history and stays on Details.
- **Four KPIs** — reviews posted (inline comments per review), total spend (average per review,
  KV-cache hit share), estimated saving vs Copilot (% cheaper at the `$1.26/review` basis), and
  Graft router latency (p50 classify time and the ONNX session load time; *Sol lanes* while Graft
  is in fallback; *—* until routed reviews arrive).
- **Graft routing** — Incoming PRs → Graft v2 L14 on the CPU → the three lanes (T0 Fast Lane,
  Terra-medium; T1 Balanced Lane, Sol-medium; T2 Parallel Squad, 2–3× Sol-medium + Luna-medium)
  with each lane's reviews and share, plus spend by model. Without route telemetry it shows the
  architecture and says *Per-PR routing breakdown populates as new Wingman v2 reviews complete*.
  Nothing moves except a live dot while a review is really running. The router reads
  *Graft v2 L14 · active*, or calmly *Graft fallback · Sol lanes*.
- **Review volume and daily spend**, and **Recent PR journeys**: the latest 15 reviews (skips
  left out) as PR → `[Graft 24 ms · p=0.81] → T2 · Parallel Squad → Sol Luna` → findings,
  review time, cache share and cost. A review without a route only names its engine
  (*Wingman v2*, *Sol-high (v1)*); a fallback reads *Sol lanes*.

### Details

Everything, for whoever runs it:

- **Status strip** — poller state and last poll (a poll older than 5 minutes reads *Not polling*
  whatever the state says), the latest poller/review error with its relative timestamp (a later
  successful review clears a review error, without hiding unrelated discovery errors), model and
  reasoning effort, version, the orgs covered with their repo
  counts and go-live cutoffs (a placeholder org with no installation and no coverage, e.g. a rename
  placeholder, is listed quietly as *placeholder · no app*; a recovered poller error reads
  *Recovered: … · 28m ago* in the muted tone, red only while failing); the Graft fallback note;
  the monthly budget meter (spend vs cap, the 90 % tick where new full
  reviews start to wait, the reset date and the guard: *Accepting reviews*, *Full reviews paused*,
  *All reviews paused*); and the reviews running now and queued behind the 5-minute wait.
- **KPIs** for the selected window (7, 30 or 90 days): reviews posted, spend, mean and p50 cost per
  review, projected monthly spend, the Copilot-equivalent cost and the saving, inline comments,
  PRs skipped, and the p50 review time.
- **Charts** — reviews and spend per UTC day, PRs skipped by reason, top repositories by spend.
- **Reviews** — every review newest first: when, repo#PR (links to the PR and to the posted
  review), title and author, kind (full / incremental / on demand), its route when the reviewer
  sends one (*T2 Squad 24 ms*, *Sol lanes*, or the engine name), findings by severity, cost,
  wait and review time, and the result (posted / skipped with its reason / failed). Filter by repo
  and result; page back with *Older*.
- **By repository** — reviews, spend, cost per review and last review for every repo.
- **How it works** — who gets reviewed, how to opt out, how to re-run a review.

The Now page carries a one-line PR Reviewer card (running reviews, reviews today, 30-day spend,
and the budget guard when it is not accepting reviews).

## Derived figures

The reviewer's summary is mapped as sent; a few figures are computed by cicd:

| Figure | How |
|---|---|
| Per review (mean) | `totals.cost_usd / totals.billed_reviews` (every billed run, failed ones included) |
| Per review p50, review time p50, wait p50 | from the review feed's posted reviews inside the window (at most 500 read; the tile says so when the window holds more) |
| Projected / month | window spend ÷ days the reviewer was live in the window × 30. "Live since" is the later of the window start and the earliest org cutoff / first active day, so a week-old reviewer is not divided by 30 days |
| Copilot estimate, saving | `copilot_baseline.usd_per_review × reviews_posted`, minus actual spend. A negative saving is shown as *More than Copilot* |

## Route telemetry

Additive fields from gh-pr-reviewer, all optional (older reviewers send none of them, and the page
falls back honestly instead of inventing numbers):

| Field | Meaning |
|---|---|
| `engine.graft_load_ms` | Graft ONNX session compile/load time, ms; null when not loaded |
| `routing` (summary) | `classified_reviews`, `graft_classified`, `fallback_reviews`, `tiers.{T0,T1,T2}`, `graft_cpu_ms_{p50,p95,avg}` (null without Graft-scored reviews), `total_hunks` |
| `engine`, `route` (each review) | `v2_a57` / `sol_prod`; `route` = `{tier, source, p_chunk, hunks, cpu_ms, workers, models}` or null. `source` is `graft_v2` or a `fallback_*` reason |

cicd whitelists these fields, drops a route without a known tier, and maps missing or malformed
values to null.

## Data source

| | |
|---|---|
| Upstream | `GET /api/v1/stats/summary?days=N` (1–90) and `GET /api/v1/stats/reviews?limit=&before=&repo=` |
| Auth | `Authorization: Bearer $PR_REVIEWER_STATS_TOKEN`, attached server-side only; the browser never sees it |
| Config | env `PR_REVIEWER_URL` (manifest), runtime secret `PR_REVIEWER_STATS_TOKEN` |
| Cache | `PR_REVIEWER_CACHE_TTL_S` (default 45 s), identical concurrent requests coalesced |
| Browser API | `GET /api/pr-reviewer/summary?days=` and `GET /api/pr-reviewer/reviews?limit=&before=&repo=&status=` (SSO / Bearer, whitelisted fields only; links are http(s) only) |

`status` is filtered by cicd (the reviewer's feed has no status filter): a filtered page reads up
to four upstream pages of 100 to fill itself and always hands back the reviewer's own `before`
cursor.

### When the reviewer is down

- URL or token unset → *PR reviewer isn't connected yet*, naming the missing variable.
- HTTP 404 from `/api/v1/stats` → *Reviewer API unavailable: the stats API isn't deployed yet*.
- Unreachable, timeout, 5xx, rejected token → *Reviewer API unavailable* with the reason. If cicd
  read the reviewer successfully within the last hour, the page keeps showing that answer under a
  "showing figures from …" banner instead of going blank.

The "How it works" panel is always shown, so the opt-out instructions survive an outage.

## Local development

`CICD_DEMO_MODE=true` serves a sample reviewer (`backend/src/app/demo_pr_reviewer.py`) that speaks
the stats contract: 38 days of reviews across Exowatt-Labs, Exowatt-EMS and Exowatt-PhysicalAI
repos (single-model Sol-high before Wingman v2, routes only on the last ~2 days, a few Sol-lane
fallbacks), one running and one queued review, a placeholder org and a recovered poller error. Contract fixtures for the tests live in `backend/tests/fixtures/pr_reviewer/`.
