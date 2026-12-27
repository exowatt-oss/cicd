"""Env-driven settings. Defaults assume **production**; `.env` overrides locally.

Every upstream (scale-set controller, Woodpecker, Tempo, Loki) is optional: an
unset URL means "not connected yet" and the UI says so instead of failing.
Tokens are `SecretStr` and never leave the backend.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# WATCH_REPOS_2 … WATCH_REPOS_20 (each a Settings field below).
WATCH_REPOS_CONTINUATIONS = 19

# Repos LMNOP never analyses, clones, verifies, pushes to or opens a PR on, whatever
# LMNOP_EXCLUDE_REPOS says (lowercase). ExoLoop was excluded after the 2026-11-11 incident (its
# conftest TRUNCATEd cicd's DB from a host-side pytest); the sandbox (#78/#79: Dagger-only verify,
# unprivileged worker, exec guard, DB firewall) removed that root cause, so it is allowed again.
LMNOP_ALWAYS_EXCLUDED = frozenset({"exowatt-labs/phifactory"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(Path(__file__).resolve().parents[3] / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # -------- Core --------
    app_env: str = Field(default="prod")
    environment: str = Field(default="production")
    app_base_url: str = Field(default="")
    log_level: str = Field(default="INFO")

    # -------- Auth (app.auth) --------
    # `forwarded` = trust the forward-auth proxy's X-Auth-Request-Email (the default, and the
    # only safe mode on a network); `none` = everyone is the local operator.
    auth_mode: Literal["forwarded", "none"] = Field(default="forwarded")
    # The proxy's sign-in / sign-out endpoints, for the 401 and the Sign out button.
    sign_in_url: str = Field(default="")
    sign_out_url: str = Field(default="")
    # Local-dev shortcut: forced off in prod.
    dev_bypass_auth: bool = Field(default=False)
    dev_bypass_email: str = Field(default="dev@localhost")
    dev_bypass_name: str = Field(default="Dev User")
    # Read-only service identity for a dashboard or bot: `Authorization: Bearer <token>` on
    # GET/HEAD authenticates as a non-bot reader (app.deps); any other method falls through to
    # the normal auth (401). Empty = disabled.
    switchyard_read_token: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)

    # -------- Demo fixtures (local dev / visual QA only; hard-disabled in prod) --------
    cicd_demo_mode: bool = Field(default=False)

    # -------- Upstreams --------
    # pve-scaleset controller (VM 151): `GET /api/state` + `GET /metrics`, Bearer token.
    scaleset_url: str = Field(default="")
    scaleset_token: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)

    # Woodpecker server REST API (CT 152) + a read-mostly personal access token.
    woodpecker_url: str = Field(default="")
    woodpecker_token: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)
    # Browser-facing Woodpecker UI base for "open in Woodpecker" links (optional).
    woodpecker_public_url: str = Field(default="")

    # Tempo HTTP API (CT 143) — Dagger spans arrive via the OTel collector.
    tempo_url: str = Field(default="http://observability.example.internal:3200")
    # Loki — Dagger's OTLP logs (per-span stdout/stderr) land here via the collector.
    loki_url: str = Field(default="http://loki.example.internal:3100")
    # service.name values Dagger runs export under (comma-separated).
    trace_service_names: str = Field(default="dagger-woodpecker,dagger-gha")

    github_url: str = Field(default="https://github.com")

    # -------- PR reviewer (gh-pr-reviewer.apps.exowatt.com; PR Reviewer page) --------
    # Its stats API: `GET /api/v1/stats/summary` + `/api/v1/stats/reviews`, Bearer token.
    pr_reviewer_url: str = Field(default="")
    pr_reviewer_stats_token: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)
    # The stats move slowly (a review takes minutes); one upstream read per window.
    pr_reviewer_cache_ttl_s: float = Field(default=45, ge=0, le=600)

    # -------- Outage watcher (app.watcher) --------
    # Platform-provisioned Postgres (manifest `services: [postgres]`), via the lab
    # transaction pooler: no session SET, no prepared statements.
    database_url: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)
    github_api_url: str = Field(default="https://api.github.com")
    statuspage_url: str = Field(default="https://www.githubstatus.com")
    # GitHub App exowatt-ci-failsafe (actions:write, statuses:write, contents:read).
    # The installation id is optional: installations of other orgs (the app is
    # installable on Exowatt-EMS and Exowatt-Labs) are looked up per repo owner.
    failsafe_app_id: str = Field(default="")
    failsafe_installation_id: str = Field(default="")
    # PEM, base64-encoded (env files are one line per key).
    failsafe_app_key_b64: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)
    # Enabled repos: "Owner/name=deploy.yml[|other-deploy.yml][;ignore=glob|…][;after=tests.yml]",
    # comma-separated (app.watcher.rules.parse_watch_repos).
    # Each repo needs its Woodpecker twin activated (secret ci_failsafe_deploy is
    # created on first use) and the GitHub App installed on it.
    watch_repos: str = Field(default="Exowatt-EMS/cloud-ems-ui=ecr-image.yml")
    # Continuations of WATCH_REPOS (WATCH_REPOS_2 … WATCH_REPOS_20), same syntax,
    # appended to it in order at load: app-platform caps a manifest env value at
    # 1024 characters. Empty ones are skipped.
    watch_repos_2: str = Field(default="")
    watch_repos_3: str = Field(default="")
    watch_repos_4: str = Field(default="")
    watch_repos_5: str = Field(default="")
    watch_repos_6: str = Field(default="")
    watch_repos_7: str = Field(default="")
    watch_repos_8: str = Field(default="")
    watch_repos_9: str = Field(default="")
    watch_repos_10: str = Field(default="")
    watch_repos_11: str = Field(default="")
    watch_repos_12: str = Field(default="")
    watch_repos_13: str = Field(default="")
    watch_repos_14: str = Field(default="")
    watch_repos_15: str = Field(default="")
    watch_repos_16: str = Field(default="")
    watch_repos_17: str = Field(default="")
    watch_repos_18: str = Field(default="")
    watch_repos_19: str = Field(default="")
    watch_repos_20: str = Field(default="")
    # Explicit default-branch exceptions; WATCH_REPOS entries remain unchanged.
    # Syntax: "Owner/name=master,…". Without this a repo with a stale main
    # branch could be watched on the wrong SHA and handed off incorrectly.
    watch_branch_overrides: str = Field(default="")
    # false = observe only: sample, trip/clear and log, but never touch Woodpecker
    # secrets, pipelines or GitHub runs (local dev, tests).
    watch_actuate: bool = Field(default=False)
    watch_trip_samples: int = Field(default=3, ge=1, le=30)
    watch_clear_minutes: float = Field(default=15, ge=1, le=240)
    watch_missing_run_minutes: float = Field(default=10, ge=1, le=240)
    watch_stuck_queued_minutes: float = Field(default=15, ge=1, le=240)
    # Runs queued longer than this are GitHub zombies, ignored by the stuck-queue probe.
    watch_stuck_queued_max_hours: float = Field(default=24, ge=1, le=24 * 30)
    # Failsafe on: a Woodpecker workflow accepted by an agent whose steps never
    # started after this long is lost → the watcher creates a new pipeline.
    watch_deploy_stall_minutes: float = Field(default=5, ge=1, le=60)
    watch_sample_retention_days: int = Field(default=30, ge=1, le=365)
    # Any override (force_on, force_off, force_on_outage) returns to auto this long
    # after it was set: a forgotten drill must not pin the lane (or keep GitHub
    # Actions deploy workflows disabled) indefinitely.
    watch_override_max_hours: float = Field(default=3, ge=0.25, le=72)
    # Per-repo GitHub reads of a tick run on this many threads (one shared App client). The
    # installation's hourly budget is shared with ci-dagger's interlock: requests run at most
    # WATCH_GH_MAX_RPS, are paced at the sustainable rate once a minute's allowance is spent,
    # and stop at WATCH_GH_RESERVE remaining (sources._Budget). A tick gives up paced reads
    # after WATCH_TICK_READ_SECONDS (the next tick continues).
    watch_gh_workers: int = Field(default=12, ge=1, le=32)
    # Lane intent (app.watcher.intent): a snapshot of the deploy lanes written by every tick
    # outside the database. When lanes of watched repos disappear from the store (it was
    # truncated or replaced), the tick restores them from it (or, with autorestore off, refuses
    # to actuate). Empty = off (tests, local dev).
    watch_intent_path: str = Field(default="")
    watch_intent_autorestore: bool = Field(default=True)
    watch_gh_max_rps: float = Field(default=12, ge=0.5, le=15)
    watch_gh_reserve: int = Field(default=3000, ge=0, le=12000)
    watch_tick_read_seconds: float = Field(default=240, ge=30, le=900)

    # -------- Slack notifier (app 'CICD App', bot token) --------
    slack_bot_token: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)
    slack_channel: str = Field(default="")
    # Off until #ci-alerts exists and Felipe approves posting. dry_run renders the
    # message into the event log instead of sending it.
    slack_enabled: bool = Field(default=False)
    slack_dry_run: bool = Field(default=True)

    # -------- Analytics (app.analytics; Fleet / Timing / Lanes / Runner / Engine pages) --------
    # The collector (scheduled task `analytics-collect`, every minute) keeps 30+ days of
    # Woodpecker pipelines, Dagger trace counts, runner VMs, GitHub Actions runs and
    # engine-host samples in the app's Postgres.
    analytics_enabled: bool = Field(default=True)
    analytics_retention_days: int = Field(default=35, ge=31, le=365)
    # Whole Dagger traces read from Tempo per minute, strictly one at a time.
    analytics_trace_budget: int = Field(default=10, ge=0, le=60)
    # node-exporter on the Dagger engine VM (VM 153): CPU, memory, disk, engine unit.
    engine_node_exporter_url: str = Field(default="")
    # Every Dagger engine VM of the lane, comma-separated `[label=]host[:port][;agents=prefix]`
    # (app.services.engines.parse_engine_hosts), e.g. "VM 153=192.0.2.18,VM 154=192.0.2.19".
    # The Now page reads each engine's node_exporter (+ its dagger-engine.prom textfile) live;
    # the analytics collector samples every one per minute into samples.data.engines.<key>.
    # Empty: ENGINE_NODE_EXPORTER_URL, else VM 153 alone.
    engine_hosts: str = Field(default="")
    # wp-reconciler (webhook reconciler) metrics: the node_exporters of CT 152 (primary) and
    # VM 153 (secondary), comma-separated. Failsafe page → Webhook health.
    webhook_metrics_urls: str = Field(default="http://192.0.2.17:9100/metrics,http://192.0.2.18:9100/metrics")
    # Woodpecker agent slots: 2 engine VMs x 2 agents x MAX_WORKFLOWS=5 (2026-10-07);
    # /api/queue/info wins when known.
    woodpecker_slots: int = Field(default=20, ge=1, le=200)
    # Optional GitHub Actions workflow classification overrides:
    # "Owner/name=ci:a.yml|b.yml;deploy:c.yml;ignore:d.yml, …" (defaults are by file name).
    analytics_gha_workflows: str = Field(default="")
    # Failsafe deploy target per repo for the console ("Owner/name=provisioning|ecr-ssm|ecr-ecs|cdk|compose,…");
    # defaults live in app.services.runkind (deploy-app.yml repos → provisioning-api).
    repo_targets: str = Field(default="")

    # -------- Roadrunner onboarding (app.roadrunner; POST /api/roadrunner/repos) --------
    # GitHub token of the machine user exowatt-woodpecker-bot (OAuth, scopes repo + read:org).
    # It only acts on a repo once a repo admin has made the bot an admin there: it then adds
    # the woodpecker-bot team (push), checks the webhook, and drops its own admin grant.
    github_bot_token: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)
    roadrunner_org: str = Field(default="Exowatt-Labs")
    # Other orgs whose repos may be onboarded (each has a roadrunner_team_slug team); the admin
    # grant path (auto-onboarding) stays roadrunner_org only.
    roadrunner_extra_orgs: str = Field(default="Exowatt-ExoDyne")
    roadrunner_bot_login: str = Field(default="exowatt-woodpecker-bot")
    roadrunner_team_slug: str = Field(default="woodpecker-bot")
    roadrunner_hook_host: str = Field(default="ci.example.com")
    # Org-level Woodpecker secrets a Roadrunner-primary repo needs (reported if missing).
    roadrunner_org_secrets: str = Field(default="provisioning_api_key,gh_failsafe_app_key")
    # A primary repo's main HEAD with no Roadrunner deploy (ci/failsafe-deploy) after this
    # long is an alert; a deploy still pending after roadrunner_stuck_minutes is one too.
    roadrunner_missing_deploy_minutes: float = Field(default=20, ge=2, le=240)
    roadrunner_stuck_minutes: float = Field(default=60, ge=10, le=600)
    # -------- Roadrunner-first watched repos (app.watcher.lanes; watch_repo_lanes) --------
    # Fall back to GitHub Actions when a HEAD has no Roadrunner deploy this long after the push
    # (or its deploy failed, or has been pending roadrunner_first_stuck_minutes).
    roadrunner_first_fallback_minutes: float = Field(default=10, ge=2, le=120)
    roadrunner_first_stuck_minutes: float = Field(default=20, ge=5, le=240)
    # Leave the fallback (disable GitHub Actions again) no sooner than this after it started.
    roadrunner_first_resume_minutes: float = Field(default=15, ge=1, le=240)
    # This many fallbacks of one repo within 24 h hold it on GitHub Actions until re-armed.
    roadrunner_first_hold_after: int = Field(default=3, ge=1, le=20)
    # Automatic failover: Roadrunner (Woodpecker server/agents, Dagger engines) is "down" once
    # every health check (one per tick) has failed for roadrunner_down_minutes in a row — and at
    # least roadrunner_down_samples checks; then every Roadrunner-first lane falls back to
    # GitHub Actions. "Up" again after roadrunner_up_samples good checks in a row; lanes return
    # roadrunner_first_resume_minutes after that (sustained health).
    roadrunner_down_minutes: float = Field(default=5, ge=1, le=60)
    roadrunner_down_samples: int = Field(default=2, ge=1, le=30)
    roadrunner_up_samples: int = Field(default=3, ge=1, le=60)
    # The apps platform's provisioning-api, which Roadrunner deploys through. GitHub Actions'
    # deploy-app.yml deploys through it too, so its outage is alerted (same 5-min debounce),
    # never failed over: no new per-repo fallback starts while it is down. Empty = not probed
    # (production: http://provisioning-api.example.internal:8000/api/health, app-manifest).
    provisioning_health_url: str = Field(default="")
    # Shared Mac mini yield (app.watcher.agent_yield): while the macOS agent named rr_yield_to
    # runs a workflow, the agents whose names start with rr_yield_agents (and that carry the
    # `rr-shared-host: mac-mini` opt-in filter) take no new work (filter `!rr-yield: macos`);
    # idle again → removed. Either empty = off.
    rr_yield_agents: str = Field(default="")
    rr_yield_to: str = Field(default="")
    # Who may flip deploy modes with a GitHub token (POST /api/roadrunner/mode; gh rr mode):
    # these GitHub logins, owners of roadrunner_org, and active members of roadrunner_admin_team
    # ("org/team-slug", optional). Signed-in people: roadrunner_admins (emails).
    roadrunner_admin_logins: str = Field(default="astherath")
    roadrunner_admin_team: str = Field(default="")
    # Failure drill (POST …/lanes/{repo}/drill): longest allowed.
    roadrunner_drill_max_minutes: int = Field(default=120, ge=5, le=480)
    # Who may offboard any repo (besides the person who onboarded it). Comma-separated emails.
    roadrunner_admins: str = Field(default="")
    # Absolute base of this console, for run links in API answers.
    public_url: str = Field(default="https://cicd.apps.exowatt.com")

    # -------- Agent build-status API (app.rr_api; /api/rr/*, the gh roadrunner extension) --------
    # Callers send their own GitHub token; cicd checks repo read/write with it and caches the
    # answer this long (in memory, keyed by an HMAC of the token — never the token).
    # Orgs whose repos the agent API serves (and whose members may read deploy modes).
    rr_api_orgs: str = Field(default="Exowatt-Labs,Exowatt-EMS,Exowatt-ExoDyne,Exowatt-PhysicalAI")
    rr_api_auth_ttl_s: float = Field(default=300, ge=0, le=3600)
    # Woodpecker configuration extension (app.wpconfig, POST /api/rr/v1/woodpecker/config): the
    # server's ed25519 signing key as PEM; empty = fetched once from WOODPECKER_URL/api/signature/public-key.
    woodpecker_extension_public_key: str = Field(default="")
    # PR host guard (app.wpguard) on the config a pull request runs: a PR step may only call
    # `ci-dagger` on the engine VM host. off | warn (log wp_pr_host_guard, serve unchanged) |
    # enforce (replace each violating step with one that explains and fails). Enforce since the
    # fleet scan (scripts/wpconfig_audit.py --guard) printed guard_findings=0 on 2026-10-27.
    rr_pr_host_guard: Literal["off", "warn", "enforce"] = Field(default="enforce")
    # Per GitHub user: status/logs reads (token bucket), reruns, and cancels.
    rr_api_read_burst: float = Field(default=60, ge=1)
    rr_api_read_per_s: float = Field(default=1.0, gt=0)
    rr_api_rerun_burst: float = Field(default=5, ge=1)
    rr_api_rerun_per_s: float = Field(default=1 / 60, gt=0)
    rr_api_cancel_burst: float = Field(default=5, ge=1)
    rr_api_cancel_per_s: float = Field(default=1 / 60, gt=0)

    # -------- LMNOP (app.lmnop; the daily CI-fixing agent, docs/lmnop.md) --------
    # GitHub App the agent opens PRs as (bot login `<slug>[bot]`). Installations are looked
    # up per repo owner. An empty id or key reads as "not configured": the API still renders.
    lmnop_app_id: str = Field(default="")
    lmnop_app_key_b64: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)
    lmnop_app_slug: str = Field(default="exowatt-lmnop")
    # Never analysed for PRs, never touched (comma list, case-insensitive). The repos in
    # LMNOP_ALWAYS_EXCLUDED are excluded on top of this, whatever the env says.
    lmnop_exclude_repos: str = Field(default="Exowatt-Labs/phifactory")
    # Hard kill switch on top of the schedule: false makes the tick gate and `run-start` refuse
    # every run (scheduled or "Run now"); the agent never starts.
    lmnop_enabled: bool = Field(default=True)
    # The schedule itself lives in Postgres (lmnop_settings, set from the LMNOP tab). These
    # e-mails (SSO, comma list) may change it and press "Run now"; everyone else reads.
    lmnop_admin_emails: str = Field(default="")
    # agent-cron@lmnop.timer fires every this many minutes (app-manifest `*/15 * * * *`); the
    # gate (agents/lmnop/bin/tick) starts the agent only when a run is due. Display only.
    lmnop_tick_minutes: int = Field(default=15, ge=1, le=60)
    # A 'running' run with no start/log activity for this long is dead (runs are hard-capped at
    # 45 min by agents/lmnop/bin/tick): the gate closes it as failed and stops treating it as in
    # progress.
    lmnop_run_stale_hours: float = Field(default=1, gt=0, le=48)
    # refresh-prs merges LMNOP's own PRs once CI is green on a head containing the base branch.
    lmnop_automerge: bool = Field(default=True)
    # refresh-prs closes (comment + delete the lmnop/ branch) LMNOP PRs that are stuck, so the
    # one-open-PR-per-repo rule can't block a repo forever: conflicting after an update-branch
    # attempt, red CI on the same head for lmnop_close_red_hours, or open lmnop_close_open_days.
    lmnop_close_stuck: bool = Field(default=True)
    lmnop_close_red_hours: float = Field(default=24.0, gt=0)
    lmnop_close_open_days: float = Field(default=3.0, gt=0)
    # Review cooldown (docs/lmnop.md rule 7): a repo a worker reviewed without opening a PR, or whose
    # LMNOP PR refresh-prs closed as stuck, is not eligible for this many hours (sooner when its
    # default branch goes red again with newer evidence). 0 = off.
    lmnop_review_cooldown_hours: float = Field(default=72.0, ge=0, le=720)
    # A run fans out one sub-agent per picked repo, at most this many at once (agents/lmnop/
    # CLAUDE.md step 5), each time-boxed to lmnop_repo_minutes. run-start hands both to the agent.
    lmnop_parallel: int = Field(default=2, ge=1, le=8)
    lmnop_repo_minutes: int = Field(default=25, ge=5, le=60)
    # The hard per-run cap agents/lmnop/bin/tick enforces (`timeout`, same env var and syntax:
    # a number with an optional s/m/h suffix). run-start turns it into the run's deadline.
    lmnop_run_limit: str = Field(default="45m")
    # Mirrors agents/lmnop/manifest.yml (shown by /api/lmnop/summary).
    lmnop_model: str = Field(default="claude-opus")
    lmnop_window_days: int = Field(default=7, ge=1, le=30)
    # /api/lmnop/findings caches the live analyzer this long.
    lmnop_findings_ttl_s: float = Field(default=600.0, ge=0)
    # `lmnop verify` (app.lmnop.verify): the repo whose trusted `.woodpecker/lmnop-verify.yaml` (on
    # main) runs a clone's CI steps in Dagger on the engine VMs, and the default time limit.
    lmnop_verify_repo: str = Field(default="exowatt-oss/cicd")
    lmnop_verify_branch: str = Field(default="main")
    lmnop_verify_timeout_min: int = Field(default=20, ge=1, le=60)

    # -------- MBS (Merkle Build Service; app.mbs, /api/mbs/v1/*) --------
    mbs_enabled: bool = Field(default=True)
    # Presigned URLs for clients and Dagger engines (the CT itself talks to S3_ENDPOINT_URL).
    mbs_s3_public_endpoint: str = Field(default="https://s3.example.com")
    mbs_s3_region: str = Field(default="us-east-1")
    # The Woodpecker repo whose trusted `.woodpecker/mbs-verify.yaml` (on main) runs T2 jobs.
    mbs_woodpecker_repo: str = Field(default="exowatt-oss/cicd")
    mbs_woodpecker_branch: str = Field(default="main")
    # Node containers per T2 job (ci-dagger v0.9.0 --parallel; halved after a killed run, floor 3) and the share
    # of the engine VM's RAM all of them may reserve together (--mem-percent: per-node cgroup limits, heavy
    # nodes alone). 8 at once with no memory bound swapped VM 153 (16 vCPU / 24 GiB, shared) on 2026-10-26.
    mbs_t2_parallel: int = Field(default=4, ge=1, le=64)
    mbs_t2_mem_percent: int = Field(default=50, ge=10, le=80)
    mbs_job_timeout_s: int = Field(default=7200, ge=60, le=6 * 3600)
    mbs_node_timeout_s: int = Field(default=1800, ge=30, le=6 * 3600)
    mbs_poll_interval_s: float = Field(default=3.0, ge=0.5, le=120)
    # The stdlib `mbs` package served as the CLI zipapp (repo-relative to backend/).
    mbs_cli_src: str = Field(default="../mbs/src")
    mbs_skill_path: str = Field(default="../mbs/skill/use-mbs/SKILL.md")
    # GitHub ssh_signing_keys cache (fresh) and the stale copy used while GitHub errors.
    mbs_signing_keys_ttl_s: float = Field(default=600, ge=0, le=86400)
    mbs_signing_keys_stale_s: float = Field(default=86400, ge=0, le=7 * 86400)
    # Platform-injected S3 bucket (manifest `services: [postgres, minio]`).
    s3_endpoint_url: str = Field(default="")
    s3_access_key_id: str = Field(default="")
    s3_secret_access_key: SecretStr = Field(default=SecretStr(""), repr=False, exclude=True)
    s3_bucket: str = Field(default="")

    upstream_timeout_s: float = Field(default=6.0)
    # Short server-side cache so N open browsers polling every few seconds
    # cost the upstreams one request per window, not N.
    cache_ttl_s: float = Field(default=2.5)

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])

    @model_validator(mode="after")
    def _prod_guards(self) -> Settings:
        if self.is_prod:
            self.dev_bypass_auth = False
            self.cicd_demo_mode = False
        for name in (
            "scaleset_url",
            "woodpecker_url",
            "woodpecker_public_url",
            "tempo_url",
            "loki_url",
            "github_url",
            "pr_reviewer_url",
            "github_api_url",
            "statuspage_url",
            "engine_node_exporter_url",
            "engine_hosts",
            "rr_yield_agents",
            "rr_yield_to",
            "public_url",
            "mbs_s3_public_endpoint",
            "s3_endpoint_url",
        ):
            setattr(self, name, getattr(self, name).strip().rstrip("/"))
        conts = [f"watch_repos_{n}" for n in range(2, WATCH_REPOS_CONTINUATIONS + 2)]
        parts = (self.watch_repos, *(getattr(self, c) for c in conts))
        self.watch_repos = ",".join(x.strip() for x in parts if x.strip())
        for c in conts:
            setattr(self, c, "")
        return self

    @property
    def is_prod(self) -> bool:
        return self.environment == "production" or self.app_env == "prod"

    @property
    def lmnop_run_limit_s(self) -> float:
        """LMNOP_RUN_LIMIT in seconds (coreutils `timeout` syntax; bad values → 45 min)."""
        raw = self.lmnop_run_limit.strip().lower()
        mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}.get(raw[-1:], None)
        try:
            n = float(raw[:-1] if mult else raw) * (mult or 1)
        except ValueError:
            return 2700.0
        return n if n > 0 else 2700.0

    @property
    def lmnop_excluded(self) -> set[str]:
        env = {r.strip().lower() for r in self.lmnop_exclude_repos.split(",") if r.strip()}
        return env | LMNOP_ALWAYS_EXCLUDED

    @property
    def lmnop_admins(self) -> set[str]:
        return {e.strip().lower() for e in self.lmnop_admin_emails.split(",") if e.strip()}

    @property
    def service_names(self) -> list[str]:
        return [s.strip() for s in self.trace_service_names.split(",") if s.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
