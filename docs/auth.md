# Authentication

There is no in-app login and no session. People arrive already signed in, or they are the
local operator.

`CICD_AUTH_MODE`:

| Mode | What happens | Use for |
| --- | --- | --- |
| `forwarded` (default) | The request must carry `X-Auth-Request-Email` from a forward-auth proxy, else 401. | anything on a network |
| `none` | Every request is `operator@localhost`. | one operator, reachable only over a VPN or loopback |

`CICD_SIGN_IN_URL` and `CICD_SIGN_OUT_URL` point at the proxy's sign-in and sign-out endpoints;
the 401 body carries the first and the UI's "Sign out" the second. Leave them empty with mode
`none`.

## Forward-auth proxy

Any proxy that authenticates and then sets `X-Auth-Request-Email` works: oauth2-proxy behind
nginx `auth_request`, Authelia, Pomerium, Traefik forwardAuth. `deploy/oauth2-proxy.cfg` and
`deploy/nginx.conf` are a working pair for GitHub or Google (or both) as the identity source.

Set the proxy to send the headers only after it has authenticated, and **never** let clients
reach the app directly in this mode — anyone who can set a header can name anyone.
`X-Auth-Request-User` and `X-Auth-Request-Preferred-Username` are used for the display
name when present.

## Admins

Reads are for everyone who signs in. These writes are restricted to the emails in
`ROADRUNNER_ADMINS` (comma-separated) and to a signed-in person rather than a service identity:
lane changes, failure drills, failsafe overrides, LMNOP scheduling and its "Run now", and MBS
repo enrolment. Set it or nobody can change a lane:

```bash
ROADRUNNER_ADMINS=you@example.com,teammate@example.com
```

## Service identities

- `SERVICE_READ_TOKEN` — bearer token for a dashboard or another service that only reads. It
  authenticates `GET`/`HEAD` as a non-bot reader; any other method falls through to normal
  auth. Empty disables it.
- `/api/rr/v1/*`, `/api/roadrunner/*` and MBS also accept a caller's own GitHub token, and
  `/api/rr/v1/woodpecker/config` authenticates by Woodpecker's ed25519 request signature
  (`WOODPECKER_CONFIG_PUBKEY`). These paths are what the `gh rr` CLI and Woodpecker use, so
  they work without a browser session.
- `/api/healthz`, `/api/readyz`, `/api/mbs/v1/version` and MBS release artifacts are
  unauthenticated by design; `app-manifest.yml` lists the same paths under
  `allow_paths_unauthenticated` if you deploy through a platform that wants them declared.

## Local development

`DEV_BYPASS_AUTH=true` makes every request `DEV_BYPASS_EMAIL` and is forced off when
`APP_ENV=prod`. The test suite runs with it off and sends `X-Auth-Request-Email` like the proxy
would.
