# Run it

Day two operations. Deployment is in [deploy.md](deploy.md).

## Logs

`journalctl -u cicd -f` — JSON, with the request path and the upstream on errors. Tokens are
`SecretStr`, so a traceback never prints one.

## Backups

Two things are state:

- the database (`pg_dump -Fc cicd > cicd-$(date +%F).dump`, nightly, off-host), which holds the
  watcher's samples and audit log, the lane ledger, MBS's ledger and LMNOP's runs;
- the MBS bucket, if you use MBS — content-addressed blobs and source tarballs.

Everything else is rebuilt from Woodpecker, GitHub and Tempo on demand. A restored database
without the bucket only loses MBS artifact bodies.

## What to watch

`/api/health` per upstream; the Now page's failing-main lines; the Failsafe page's state. If
the database goes away the app keeps serving pipelines and runs and marks the stateful pages
"not configured" — that is a degraded, not broken, console.

## Tuning

- The watcher paces its own GitHub reads against the App's rate budget (a per-owner token
  bucket) and reads repos on a small thread pool. `WATCH_GH_MAX_RPS` (default 12, max 15) and
  `WATCH_GH_RESERVE` (default 3000 calls) are the throttle; lower them on a small App budget.
- `WATCH_REPOS` beyond 20 lists: `WATCH_REPOS_2` … `WATCH_REPOS_20`, each a comma-separated
  `owner/name=pipeline-file` list.
- LMNOP memory: it runs the Claude Agent SDK as a subprocess per repo. Keep
  `LMNOP_PARALLEL` at 2 and the host at 4 GiB if you enable it.

## Turning things off

Each integration is off when its variables are empty. `SLACK_DRY_RUN=true` (the default) logs
alerts instead of sending them. `LMNOP_ENABLED=false` stops the agent's schedule without
uninstalling the timer. The failsafe has a mode switch on its page
(off / observe / armed) and `WATCH_ACTUATE=false` keeps it observing without ever touching
Woodpecker or GitHub. An empty `WATCH_REPOS` watches nothing.
