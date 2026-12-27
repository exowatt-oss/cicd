# Deploy

The app is one Python process serving an API and a compiled SPA, plus a Postgres for the
watcher, lanes and MBS. It is meant for a private network behind a forward-auth proxy.

Sizing: 2 vCPU and 2 GiB is enough for a fleet of a few dozen repos; LMNOP is the memory
heaviest part of the app, so give it 4 GiB if you enable it.

## Prerequisites

- Debian 12 or Ubuntu 24.04, Python 3.12, Node 20+, git, nginx (or any reverse proxy).
- Postgres 15+, on the same host or reachable over the network.
- [uv](https://docs.astral.sh/uv/) for the backend, `task` (optional, the Taskfile is a thin
  wrapper — the commands below work without it).

## Steps

1. **User and tree**

   ```bash
   sudo useradd --system --create-home --home-dir /opt/cicd --shell /usr/sbin/nologin cicd
   sudo -u cicd git clone https://github.com/exowatt-oss/cicd.git /opt/cicd/app
   ```

2. **Database**

   ```bash
   sudo -u postgres createuser cicd --pwprompt
   sudo -u postgres createdb cicd --owner cicd
   ```

   Put the connection string in `/etc/cicd/cicd.env` (see step 4) as `DATABASE_URL`.
   Tables are created idempotently by the app on first use; there is nothing to migrate by
   hand. If you put PgBouncer in front, use session mode — the watcher and MBS use advisory
   locks.

3. **Build**

   ```bash
   sudo -u cicd sh -c 'cd /opt/cicd/app/backend && uv sync --frozen'
   sudo -u cicd sh -c 'cd /opt/cicd/app/frontend && npm ci && npm run build'
   ```

   `frontend/dist` is served by the backend from the repo root. Rebuild and restart on every
   upgrade (below).

4. **Environment**

   ```bash
   sudo install -d -m 0750 /etc/cicd
   sudo cp /opt/cicd/app/.env.example /etc/cicd/cicd.env
   sudo chown root:cicd /etc/cicd/cicd.env && sudo chmod 0640 /etc/cicd/cicd.env
   sudo -e /etc/cicd/cicd.env
   ```

   At minimum: `CICD_DEMO_MODE=false`, `DEV_BYPASS_AUTH=false`, `PUBLIC_URL`,
   `DATABASE_URL`. Everything else is per [configure.md](configure.md). Secrets in this file
   are read once per start; the file is the deployment's whole secret store.

5. **Service**

   ```bash
   sudo cp /opt/cicd/app/deploy/cicd.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now cicd
   curl -fsS http://127.0.0.1:8000/api/healthz
   ```

   The unit runs uvicorn on `127.0.0.1:8000` as the `cicd` user with
   `EnvironmentFile=/etc/cicd/cicd.env`, a 1 GiB memory ceiling and journald logging.

6. **Proxy and SSO**

   Copy `deploy/nginx.conf` and `deploy/oauth2-proxy.cfg` into place, edit the host name and
   the OAuth client, and read [auth.md](auth.md) before opening the port to anyone. The proxy
   sets `X-Auth-Request-Email`; the app trusts it and never asks for a password itself.

7. **Firewall**

   Only 443 from your network (or VPN) to the proxy, and Postgres from the app host. Never
   publish the app port directly: in the default auth mode the identity header is trusted as
   is.

## Upgrades

```bash
sudo -u cicd git -C /opt/cicd/app pull
sudo -u cicd sh -c 'cd /opt/cicd/app/backend && uv sync --frozen'
sudo -u cicd sh -c 'cd /opt/cicd/app/frontend && npm ci && npm run build'
sudo systemctl restart cicd
```

Take a database dump first if you use the watcher or MBS (see [run.md](run.md)); the upgrade
is normally a no-op, but those two are the state you cannot rebuild from CI.

## Health

`/api/healthz` and `/api/readyz` are liveness and readiness (no upstream calls, no auth);
`/api/health` reports each configured upstream and the database. Point the proxy's upstream
checks at `/api/healthz`, and your monitoring at `/api/health`.

## Running somewhere else

Containers are fine too: the app is stateless apart from `frontend/dist`, Postgres and the S3
bucket MBS uses. Build with `task build`, then run
`uv run --directory backend uvicorn app.main:app --host 0.0.0.0 --port 8000` behind the same
proxy setup. Keep the working directory at the repo root so `frontend/dist` resolves.
