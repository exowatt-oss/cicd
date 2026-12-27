"""``python -m app.lmnop <cmd>`` — the LMNOP agent's only tools for state and PRs.

Run on the CT as ``uv run --frozen --directory /opt/cicd/backend python -m app.lmnop <cmd>``
(``agents/lmnop/bin/lmnop`` wraps exactly that). Exit codes: 0 ok, 1 error,
2 not configured / bad usage, 3 refused by the gate (skip that repo; never retry
another way), 4 ``tick-gate``: no run is due. Secrets never reach stdout except ``token``,
which prints only the installation token the caller asked for.

``tick-gate`` is not an agent command: ``agents/lmnop/bin/tick`` (the agent-cron unit's
ExecStart, every 15 minutes) runs it BEFORE any model call and starts the agent only when it
opened a run.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import stat
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import structlog

from app.config import Settings, get_settings
from app.lmnop import collect, gate, gitsafe
from app.lmnop import schedule as sched
from app.lmnop.github import GitHubError, LmnopGitHub, NotInstalled
from app.lmnop.store import COOLDOWN_REASONS, LmnopStore, utc_today
from app.lmnop.woodpecker import Woodpecker, WoodpeckerError

EXIT_OK, EXIT_ERR, EXIT_CONFIG, EXIT_REFUSED, EXIT_NOT_DUE = 0, 1, 2, 3, 4


class CliError(Exception):
    def __init__(self, msg: str, code: int = EXIT_ERR):
        super().__init__(msg)
        self.code = code


def _out(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def _store(settings: Settings) -> LmnopStore:
    dsn = settings.database_url.get_secret_value().strip()
    if not dsn:
        raise CliError("DATABASE_URL not configured", EXIT_CONFIG)
    s = LmnopStore(dsn)
    s.migrate()
    return s


def _gh(settings: Settings) -> LmnopGitHub:
    gh = LmnopGitHub.from_settings(settings)
    if gh is None:
        raise CliError("LMNOP GitHub App not configured (LMNOP_APP_ID / LMNOP_APP_KEY_B64)", EXIT_CONFIG)
    return gh


def _wp(settings: Settings) -> Woodpecker:
    token = settings.woodpecker_token.get_secret_value()
    if not settings.woodpecker_url or not token:
        raise CliError("WOODPECKER_URL / WOODPECKER_TOKEN not configured", EXIT_CONFIG)
    return Woodpecker(settings.woodpecker_url, token)


def _check_repo(repo: str) -> str:
    parts = repo.strip().split("/")
    if len(parts) != 2 or not all(parts):
        raise CliError(f"repo must be Owner/name, got {repo!r}", EXIT_CONFIG)
    return repo.strip()


# ---------------------------------------------------------------------- runs


def _run_id_env() -> int | None:
    """The run the tick gate opened for this agent process (agents/lmnop/bin/tick exports it)."""
    raw = os.environ.get("LMNOP_RUN_ID", "").strip()
    return int(raw) if raw.isdigit() else None


def _iso(dt: datetime | None) -> str | None:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def cmd_tick_gate(a: argparse.Namespace, settings: Settings) -> int:
    """The 15-minute schedule gate (no model). Due: open the run, print its id, exit 0.
    Not due: one line on stderr, exit 4. Anything else: an error exit (the tick fails
    visibly in systemd and the agent is not started)."""
    now = datetime.now(UTC)
    if not settings.lmnop_enabled:
        print("lmnop tick: switched off (LMNOP_ENABLED=false); not starting the agent", file=sys.stderr)
        return EXIT_NOT_DUE
    store = _store(settings)
    d, run = store.tick(
        enabled=True,
        window_days=settings.lmnop_window_days,
        model=settings.lmnop_model,
        now=now,
        stale_hours=settings.lmnop_run_stale_hours,
    )
    if run is None:
        st = store.schedule_state(now=now, stale_hours=settings.lmnop_run_stale_hours)
        nxt = st.next_run_at(now, tick_minutes=settings.lmnop_tick_minutes)
        print(
            f"lmnop tick: not due ({d.reason}; {sched.describe(st.schedule)}; next run {_iso(nxt) or 'none'})",
            file=sys.stderr,
        )
        return EXIT_NOT_DUE
    print(
        f"lmnop tick: run {run['id']} opened ({d.reason}, trigger {run['trigger']}); starting the agent",
        file=sys.stderr,
    )
    print(run["id"])
    return EXIT_OK


def cmd_run_start(a: argparse.Namespace, settings: Settings) -> int:
    """The agent's first step. Attaches to the run the tick gate opened; otherwise opens one
    only when due (cron) or on purpose (manual). Never starts a second run while one runs."""
    if not settings.lmnop_enabled:
        _out({"paused": True, "reason": "LMNOP_ENABLED=false"})
        return EXIT_OK
    store = _store(settings)
    run, how = store.run_start(
        trigger=a.trigger,
        window_days=a.window_days or settings.lmnop_window_days,
        model=settings.lmnop_model,
        run_id=_run_id_env(),
        stale_hours=settings.lmnop_run_stale_hours,
    )
    if run is None:
        st = store.schedule_state(stale_hours=settings.lmnop_run_stale_hours)
        nxt = st.next_run_at(datetime.now(UTC), tick_minutes=settings.lmnop_tick_minutes)
        if how == "paused":
            _out({"paused": True, "reason": "schedule paused in the LMNOP tab", "next_run_at": None})
        else:
            _out({"not_due": True, "reason": how, "schedule": sched.describe(st.schedule), "next_run_at": _iso(nxt)})
        return EXIT_OK
    _out(
        {
            "run_id": run["id"],
            "day": run["day"],
            "status": run["status"],
            "trigger": run["trigger"],
            "attached": how == "attached",
            # Kept for older prompts: a run is never "already done" any more (runs are per slot).
            "already_done": False,
            **_run_budget(run, settings),
        }
    )
    return EXIT_OK


# The agent writes its summary and calls run-finish in the last minutes before the hard stop.
FINISH_MARGIN = timedelta(minutes=5)


def _run_budget(run: dict, settings: Settings) -> dict[str, Any]:
    """How the agent splits the run (CLAUDE.md step 5): at most ``parallel`` repo workers at once,
    each time-boxed to ``repo_minutes`` and never past ``finish_by``; bin/tick kills the whole run
    at ``hard_stop_at`` (LMNOP_RUN_LIMIT after the run was opened)."""
    started = run.get("started_at")
    if not isinstance(started, datetime):
        started = datetime.now(UTC)
    hard = started + timedelta(seconds=settings.lmnop_run_limit_s)
    return {
        "parallel": settings.lmnop_parallel,
        "repo_minutes": settings.lmnop_repo_minutes,
        "started_at": _iso(started),
        "finish_by": _iso(max(started, hard - FINISH_MARGIN)),
        "hard_stop_at": _iso(hard),
    }


def cmd_schedule(a: argparse.Namespace, settings: Settings) -> int:
    """Read-only: the schedule and what the next tick would do. (Changes: the LMNOP tab.)"""
    store = _store(settings)
    now = datetime.now(UTC)
    st = store.schedule_state(now=now, stale_hours=settings.lmnop_run_stale_hours)
    d = st.decide(now, enabled=settings.lmnop_enabled)
    _out(
        {
            "schedule": sched.describe(st.schedule),
            "mode": st.schedule.mode,
            "every_hours": st.schedule.every_hours,
            "hour_utc": st.schedule.hour_utc,
            "weekday": st.schedule.weekday,
            "enabled": settings.lmnop_enabled,
            "updated_by": st.updated_by,
            "updated_at": _iso(st.updated_at),
            "run_requested_at": _iso(st.run_requested_at),
            "run_requested_by": st.run_requested_by,
            "running_run_id": st.running["id"] if st.running else None,
            "last_started_at": _iso(st.last_started_at),
            "next_tick_would": "start a run" if d.due else f"not start ({d.reason})",
            "next_run_at": _iso(
                st.next_run_at(now, enabled=settings.lmnop_enabled, tick_minutes=settings.lmnop_tick_minutes)
            ),
        }
    )
    return EXIT_OK


def cmd_run_log(a: argparse.Namespace, settings: Settings) -> int:
    store = _store(settings)
    if store.run(a.run_id) is None:
        raise CliError(f"run {a.run_id} not found")
    store.log(a.run_id, " ".join(a.message))
    return EXIT_OK


def cmd_run_finish(a: argparse.Namespace, settings: Settings) -> int:
    store = _store(settings)
    summary = _read_worker_file(a.summary_file) if a.summary_file else None
    row = store.finish_run(a.run_id, status=a.status, summary=summary, skipped=a.skipped)
    if row is None:
        raise CliError(f"run {a.run_id} not found")
    store.log(a.run_id, f"run-finish ({a.status})")
    _out({"run_id": row["id"], "status": row["status"], "finished_at": row["finished_at"]})
    return EXIT_OK


def cmd_post_run(a: argparse.Namespace, settings: Settings) -> int:
    """agent_runtime ``post_run`` hook: AGENT_RUN_* env → cost/model on this process's run
    (LMNOP_RUN_ID from the tick gate; else the newest run)."""
    store = _store(settings)
    rid = _run_id_env()
    run = store.run(rid) if rid is not None else None
    run = run or store.latest_run()
    if run is None:
        return EXIT_OK
    raw = os.environ.get("AGENT_RUN_COST_USD", "").strip()
    try:
        cost = float(raw) if raw else None
    except ValueError:
        cost = None
    failed = os.environ.get("AGENT_RUN_SUCCESS", "").strip().lower() == "false"
    store.record_cost(
        run["id"], cost_usd=cost, model=os.environ.get("AGENT_RUN_MODEL", "").strip() or None, failed=failed
    )
    if run["status"] == "running":
        err = os.environ.get("AGENT_RUN_ERROR", "").strip()
        store.log(run["id"], "agent run ended without run-finish" + (f": {err[:300]}" if err else ""))
    return EXIT_OK


# ---------------------------------------------------------------------- findings


def cmd_findings(a: argparse.Namespace, settings: Settings) -> int:
    store = None
    try:
        store = _store(settings)
    except CliError:
        store = None  # no DATABASE_URL: live Woodpecker reads, no ledger
    except Exception as e:  # noqa: BLE001 — an unreachable DB must not hide the findings
        print(f"lmnop: database unavailable ({type(e).__name__}); findings without the ledger", file=sys.stderr)
        store = None
    days = a.window_days or settings.lmnop_window_days
    now = datetime.now(UTC)
    rows = None
    if store is not None:
        from app.analytics.store import AnalyticsStore

        try:
            # No migrate(): the collector owns its schema; a missing table falls back to Woodpecker.
            an = AnalyticsStore(settings.database_url.get_secret_value())
            rows = an.pipelines(now - timedelta(days=days)) or None
        except Exception:  # noqa: BLE001 — live Woodpecker reads instead
            rows = None
    with _wp(settings) as wp:
        snap = collect.gather(settings, window_days=days, store=store, analytics_rows=rows, wp=wp, now=now)
    findings = snap.findings
    gh = LmnopGitHub.from_settings(settings)
    if gh is not None:
        findings = _github_eligibility(gh, findings)
    findings.sort(key=lambda f: (not f["eligible_today"], -f["score"]))
    if a.run_id and store is not None:
        store.save_findings(a.run_id, findings)
        eligible = {f["repo"] for f in findings if f["eligible_today"] and f.get("app_installed", True)}
        store.set_candidates(a.run_id, len(eligible))
        cooling = {f["repo"] for f in findings if f.get("blocked_reason") in COOLDOWN_REASONS}
        store.log(
            a.run_id,
            f"{len(findings)} findings over {days} days ({snap.source}); {len(eligible)} eligible repos"
            + (f"; {len(cooling)} in their review cooldown" if cooling else ""),
        )
    if a.json:
        _out(findings)
    else:
        _print_table(findings, snap)
    return EXIT_OK


def _github_eligibility(gh: LmnopGitHub, findings: list[dict]) -> list[dict]:
    """Drop archived repos; mark repos with an open LMNOP PR on GitHub (the ledger may not know it)."""
    out = []
    cache: dict[str, dict] = {}
    for f in findings:
        key = f["repo"].lower()
        if key not in cache:
            info: dict[str, Any] = {"app_installed": True}
            try:
                ri = gh.repo_info(f["repo"])
                info.update(archived=ri["archived"] or ri["disabled"], default_branch=ri["default_branch"])
                if gh.bot_prs(f["repo"], state="open", pages=1):
                    info["open"] = True
            except NotInstalled:
                info["app_installed"] = False
            except GitHubError as e:
                info["github_error"] = str(e)[:200]
            cache[key] = info
        info = cache[key]
        if info.get("archived"):
            continue
        f = dict(f)
        f["app_installed"] = info["app_installed"]
        if info.get("default_branch"):
            f["default_branch"] = info["default_branch"]
        # An open PR outranks a review cooldown (the ledger's own reasons stay as they are).
        if info.get("open") and (f["eligible_today"] or f.get("blocked_reason") in COOLDOWN_REASONS):
            f["eligible_today"], f["blocked_reason"] = False, "open_pr_exists"
        if not info["app_installed"]:
            f["eligible_today"] = False
        out.append(f)
    return out


def _print_table(findings: list[dict], snap: collect.Snapshot) -> None:
    print(
        f"# {len(findings)} findings · window {snap.window_days} d · {snap.pipelines} pipelines · source {snap.source}"
    )
    for f in findings:
        m = f["metrics"]
        flag = "ok " if f["eligible_today"] else (f["blocked_reason"] or "no-app")[:12]
        print(
            f"{f['score']:5.1f}  {f['kind']:9}  {flag:12}  {f['repo']:45}  runs={m['runs']:<3} "
            f"fail={m['fail_rate']:.0%} flakes={m['flake_count']} p95={m['p95_duration_s']}s "
            f"min={m['ci_minutes']} worst={m['worst_step']}  — {f['headline']}"
        )


# ---------------------------------------------------------------------- logs


def cmd_logs(a: argparse.Namespace, settings: Settings) -> int:
    repo = _check_repo(a.repo)
    with _wp(settings) as wp:
        r = wp.repo(repo)
        if not r:
            raise CliError(f"{repo} is not a Woodpecker repo")
        d = wp.pipeline(r["id"], a.pipeline)
        if not d:
            raise CliError(f"{repo} has no pipeline #{a.pipeline}")
        from app.lmnop.model import from_woodpecker

        p = from_woodpecker(r["id"], repo, d)
        if a.step:
            steps = [(w.name, s) for w in p.workflows for s in w.steps if s.name == a.step]
        else:
            from app.lmnop.classify import failed_steps

            steps = failed_steps(p) or failed_steps(p, ci_only=False)
        if not steps:
            print(f"# {repo}#{p.number} ({p.status}): no failing step" + (f" named {a.step!r}" if a.step else ""))
            return EXIT_OK
        print(
            f"# {repo}#{p.number} status={p.status} event={p.event} commit={p.commit} "
            f"url={collect.pipeline_url(settings, r['id'], p.number)}"
        )
        for wname, s in steps:
            lines = wp.step_log(r["id"], p.number, s.id) if s.id is not None else []
            shown = lines[-a.tail :] if a.tail > 0 else lines
            print(f"\n## {wname}/{s.name} state={s.state} exit={s.exit_code} lines={len(lines)} (last {len(shown)})")
            from app.analytics.classify import strip_ansi

            for line in shown:
                print(strip_ansi(line))
    return EXIT_OK


# ---------------------------------------------------------------------- GitHub


# git's own process environment: nothing of this process (no app credentials) but these.
_GIT_ENV_KEEP = ("PATH", "HOME", "LANG", "LC_ALL", "TZ")
WORK_ROOT_DEFAULT = "/var/tmp/lmnop"


def _sandboxed() -> bool:
    """This CLI process runs for the sandboxed worker (bin/lmnop-priv, as the app user)."""
    return os.environ.get("LMNOP_SANDBOXED") == "1"


def _work_root() -> Path:
    return Path(os.environ.get("LMNOP_WORK_ROOT") or WORK_ROOT_DEFAULT)


def _worker_path(raw: str, *, must_exist: bool) -> Path:
    """A directory or file the worker named. For the sandboxed worker it must lie under the work
    root (/var/tmp/lmnop), with no symlink anywhere on the way: this process holds the app's
    credentials and must never be pointed at the app's own files."""
    p = Path(os.path.abspath(raw))
    if not _sandboxed():
        return p
    root = Path(os.path.realpath(_work_root()))
    probe = p if must_exist else p.parent
    inside = probe == root or str(probe).startswith(f"{root}/")
    if p == root or not inside or os.path.realpath(probe) != str(probe):
        raise CliError(f"{raw}: must be a path under {root} (no symlinks)", EXIT_REFUSED)
    return p


def _read_worker_file(raw: str, limit: int = 1 << 20) -> str:
    """Text of a file the worker wrote (a PR body, a run summary): never through a symlink."""
    p = _worker_path(raw, must_exist=True)
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError as e:
        raise CliError(f"{raw}: cannot open ({e.strerror})", EXIT_REFUSED) from None
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise CliError(f"{raw}: not a regular file", EXIT_REFUSED)
        data = f.read(limit + 1)
    if len(data) > limit:
        raise CliError(f"{raw}: larger than {limit} bytes", EXIT_REFUSED)
    return data.decode("utf-8")


def _git_env(token: str) -> dict[str, str]:
    """git auth through env only (nothing in argv, nothing in .git/config). The clone is shared
    with the LMNOP worker identity (group ``lmnop``, docs/lmnop.md "Sandbox"), so git may operate
    on a tree another uid touched last (``safe.directory``)."""
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = {k: os.environ[k] for k in _GIT_ENV_KEEP if k in os.environ}
    env.update(
        GIT_TERMINAL_PROMPT="0",
        GIT_CONFIG_COUNT="2",
        GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
        GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {basic}",
        GIT_CONFIG_KEY_1="safe.directory",
        GIT_CONFIG_VALUE_1="*",
    )
    return env


def _git(args: list[str], env: dict[str, str], cwd: str | None = None) -> None:
    r = subprocess.run(  # noqa: S603
        ["git", *args], env=env, cwd=cwd, capture_output=True, text=True, check=False, timeout=600
    )
    if r.returncode != 0:
        # git never echoes the extraheader; still, keep only the tail of stderr.
        raise CliError(f"git {args[0]} failed: {r.stderr.strip()[-600:]}")
    if r.stdout.strip():
        print(r.stdout.strip()[-2000:])


def _refuse_excluded(repo: str, settings: Settings) -> None:
    """LMNOP never touches an excluded repo (LMNOP_EXCLUDE_REPOS + LMNOP_ALWAYS_EXCLUDED),
    whatever the case of the name."""
    if repo.strip().lower() in settings.lmnop_excluded:
        raise CliError(f"{repo} is excluded (LMNOP_EXCLUDE_REPOS): LMNOP never touches it", EXIT_REFUSED)


def cmd_token(a: argparse.Namespace, settings: Settings) -> int:
    repo = _check_repo(a.repo)
    _refuse_excluded(repo, settings)
    print(_gh(settings).token(repo))
    return EXIT_OK


def cmd_git_identity(a: argparse.Namespace, settings: Settings) -> int:
    repo = _check_repo(a.repo)
    _refuse_excluded(repo, settings)
    _out(_gh(settings).bot_identity(repo))
    return EXIT_OK


def cmd_clone(a: argparse.Namespace, settings: Settings) -> int:
    repo = _check_repo(a.repo)
    _refuse_excluded(repo, settings)
    gh = _gh(settings)
    info = gh.repo_info(repo)
    _refuse_excluded(info["full_name"], settings)
    if info["archived"] or info["disabled"]:
        raise CliError(f"{repo} is archived", EXIT_REFUSED)
    dest = str(_worker_path(a.dir, must_exist=False))
    env = _git_env(gh.token(repo))
    # Group-shared (the worker identity edits and commits, this app user pushes); no hooks ever run.
    _git(
        [
            "clone",
            "--no-tags",
            f"--depth={a.depth}",
            "--config=core.sharedRepository=group",
            "--config=core.hooksPath=/dev/null",
            f"https://github.com/{info['full_name']}.git",
            dest,
        ],
        env,
    )
    ident = gh.bot_identity(repo)
    _git(["config", "user.name", ident["name"]], env, cwd=dest)
    _git(["config", "user.email", ident["email"]], env, cwd=dest)
    _out({"dir": dest, "repo": info["full_name"], "default_branch": info["default_branch"], "author": ident})
    return EXIT_OK


def cmd_push_branch(a: argparse.Namespace, settings: Settings) -> int:
    repo = _check_repo(a.repo)
    if not a.branch.startswith(gate.BRANCH_PREFIX) or len(a.branch) <= len(gate.BRANCH_PREFIX):
        raise CliError(f"branch must start with {gate.BRANCH_PREFIX!r}", EXIT_REFUSED)
    _refuse_excluded(repo, settings)
    gh = _gh(settings)
    info = gh.repo_info(repo)
    _refuse_excluded(info["full_name"], settings)
    if a.branch == info["default_branch"]:
        raise CliError("never the default branch", EXIT_REFUSED)
    clone = str(_worker_path(a.dir, must_exist=True))
    env = _git_env(gh.token(repo))
    # Plain (never forced) push of HEAD to the lmnop/ branch, to an explicit URL (never the
    # clone's remotes), with the hardened config.
    _git(
        [
            *gitsafe.GIT_HARDEN,
            "push",
            "--no-verify",
            f"https://github.com/{info['full_name']}.git",
            f"HEAD:refs/heads/{a.branch}",
        ],
        env,
        cwd=clone,
    )
    _out({"pushed": a.branch, "repo": info["full_name"]})
    return EXIT_OK


def cmd_open_pr(a: argparse.Namespace, settings: Settings) -> int:
    repo = _check_repo(a.repo)
    _refuse_excluded(repo, settings)
    store = _store(settings)
    gh = _gh(settings)
    body = _read_worker_file(a.body_file)
    try:
        opened = gate.open_pr(
            store,
            gh,
            run_id=a.run_id,
            repo=repo,
            branch=a.branch,
            title=a.title,
            body=body,
            kinds=a.kind or [],
            excluded=settings.lmnop_excluded,
        )
    except gate.Refused as e:
        if store.run(a.run_id) is not None:
            store.log(a.run_id, f"{repo}: open-pr refused ({e.reason}) {e.detail}".strip())
        print(json.dumps({"refused": e.reason, "detail": e.detail}), file=sys.stderr)
        return EXIT_REFUSED
    store.log(a.run_id, f"{opened.repo}: PR #{opened.number} opened {opened.url}")
    print(opened.url)
    return EXIT_OK


def cmd_verify(a: argparse.Namespace, settings: Settings) -> int:
    """Run the clone's own CI steps (or one targeted command in a step's toolchain) in Dagger on the
    Roadrunner engine VMs (app.lmnop.verify). The only way LMNOP executes repository code."""
    from app.lmnop import verify

    repo = _check_repo(a.repo)
    _refuse_excluded(repo, settings)
    clone = _worker_path(a.dir, must_exist=True)
    timeout_min = a.timeout or settings.lmnop_verify_timeout_min
    if not 1 <= timeout_min <= 60:
        raise CliError("--timeout is 1-60 minutes", EXIT_REFUSED)
    try:
        plan = verify.build_plan(clone, repo, workflow=a.workflow, step=a.step, cmd=a.cmd, config=a.config)
        src = verify.source_tarball(clone)
    except verify.VerifyRefused as e:
        raise CliError(f"verify refused: {e}", EXIT_REFUSED) from None
    print(f"# lmnop verify {repo} @ {plan.sha[:12]} · {plan.config_source}")
    for st in plan.steps:
        calls = "; ".join(f"ci-dagger {' '.join(c[:2])}" for c in st.commands)
        print(f"#   step {st.name}: {calls}" + (" (targeted --cmd)" if a.cmd else ""))
    for name, why in plan.skipped:
        print(f"#   skipped {name}: {why}")
    print(
        f"#   source: {len(src) >> 10} KiB tarball · time limit {timeout_min} min"
        " · runs on the Roadrunner Dagger engine"
    )
    sys.stdout.flush()
    try:
        out = verify.run(settings, plan, src, timeout_s=timeout_min * 60, log_tail=a.tail)
    except verify.VerifyRefused as e:
        raise CliError(f"verify refused: {e}", EXIT_REFUSED) from None
    except WoodpeckerError as e:
        raise CliError(f"verify: Woodpecker: {e}") from None
    for line in out.lines:
        print(line)
    print(f"# result: {out.status} · {out.url}")
    rid = _run_id_env()
    if rid is not None:
        try:
            store = _store(settings)
            if store.run(rid) is not None:
                what = a.step or "all steps"
                store.log(rid, f"{repo}: verify {what}{' --cmd' if a.cmd else ''}: {out.status} {out.url}")
        except Exception:  # noqa: BLE001 - the timeline is best effort; the verdict is the exit code
            pass
    return out.code


def _automerge(gh: LmnopGitHub, row: dict, pr: dict, sha: str, ci: str | None, *, automerge: bool = True) -> str:
    """LMNOP merges its own PRs once they are proven: green CI on a head that contains the
    current base branch. Behind the base (or conflicting) → "Update branch" first (CI reruns on
    the fresh merge, the next refresh merges it). Red/pending CI or a GitHub refusal (e.g. branch
    protection wanting a human review) leave the PR open.

    Returns ``"merged"`` (merged now), ``"conflict"`` (GitHub reports a conflict with the base and
    Update branch could not resolve it: the caller closes the PR) or ``"open"``. With
    ``automerge=False`` nothing is written to GitHub; a reported conflict is still ``"conflict"``."""
    tag = f"{row['repo']}#{row['number']}"
    if pr.get("draft"):
        return "open"
    base = (pr.get("base") or {}).get("ref") or "main"
    conflicting = pr.get("mergeable") is False
    try:
        behind = gh.behind_by(row["repo"], base, sha)
    except GitHubError as e:
        print(f"automerge {tag}: compare failed: {e}", file=sys.stderr)
        return "open"
    if behind > 0 or conflicting:
        if not automerge:
            return "conflict" if conflicting else "open"
        try:
            gh.update_branch(row["repo"], row["number"], sha)
        except GitHubError as e:
            if conflicting or "conflict" in str(e).lower():
                print(f"automerge {tag}: conflicts with {base}; update-branch failed: {e}", file=sys.stderr)
                return "conflict"
            print(f"automerge {tag}: branch not updated: {e}", file=sys.stderr)
            return "open"
        print(f"automerge {tag}: behind {base}, branch updated; merges once CI is green", file=sys.stderr)
        return "open"
    if not automerge or ci != "success":
        return "open"
    try:
        method = gh.merge_pr(row["repo"], row["number"], sha)
    except GitHubError as e:
        print(f"automerge {tag}: not merged: {e}", file=sys.stderr)
        return "open"
    print(f"automerge {tag}: merged ({method}) at {sha[:7]}", file=sys.stderr)
    return "merged"


# Why refresh-prs closed an LMNOP PR (lmnop_prs.close_reason; the console and docs/lmnop.md use
# the same keys).
CLOSE_REASONS = {
    "conflict": "it conflicts with `{base}` and GitHub's Update branch could not merge `{base}` into it",
    "red_ci": "CI has been red on its current head for more than {red_hours:g} hours",
    "stale": "it has been open for more than {open_days:g} days without merging",
}


def _parse_ts(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _red_since(row: dict, sha: str | None, ci: str | None, now: datetime) -> datetime | None:
    """When this head was first seen red: kept while the head and the red state hold, else reset."""
    if ci != "failure" or not sha:
        return None
    prev = row.get("ci_red_since")
    if prev and row.get("head_sha") == sha and row.get("ci_state") == "failure":
        return prev
    return now


def _stuck_reason(
    settings: Settings, row: dict, pr: dict, outcome: str, ci: str | None, red_since: datetime | None, now: datetime
) -> str | None:
    """Why an open LMNOP PR should be closed now, or None. Never a draft (a person took it over)
    and never a PR LMNOP already closed once (a person reopened it on purpose)."""
    if not settings.lmnop_close_stuck or pr.get("draft") or row.get("close_reason"):
        return None
    if outcome == "conflict":
        return "conflict"
    if ci == "failure" and red_since and now - red_since >= timedelta(hours=settings.lmnop_close_red_hours):
        return "red_ci"
    opened = _parse_ts(pr.get("created_at")) or row.get("opened_at")
    if opened and now - opened >= timedelta(days=settings.lmnop_close_open_days):
        return "stale"
    return None


def _close_comment(settings: Settings, reason: str, *, base: str, branch: str | None) -> str:
    why = CLOSE_REASONS[reason].format(
        base=base, red_hours=settings.lmnop_close_red_hours, open_days=settings.lmnop_close_open_days
    )
    gone = f"The branch `{branch}` is deleted. " if branch else ""
    hours = settings.lmnop_review_cooldown_hours
    when = f"after a {hours:g}-hour cooldown (sooner if `{base}` goes red again)" if hours > 0 else "at once"
    return (
        f"**LMNOP is closing this PR:** {why}.\n\n"
        "LMNOP keeps at most one open PR per repository, so a stuck one would block every new fix "
        f"here. {gone}The repository is eligible again {when}; then the next LMNOP run redoes the fix on the "
        f"current `{base}` if the finding is still there (at most one new LMNOP PR per repo per UTC day).\n\n"
        "To keep this change instead, restore the branch and reopen the PR: LMNOP never closes a PR twice."
    )


def _close_stuck(gh: LmnopGitHub, settings: Settings, row: dict, pr: dict, reason: str) -> None:
    """Comment, close, delete the lmnop/ branch. Only the close must succeed (it raises)."""
    repo, number = row["repo"], row["number"]
    head, base_obj = pr.get("head") or {}, pr.get("base") or {}
    base = base_obj.get("ref") or "main"
    branch = head.get("ref") or row.get("branch")
    head_repo = ((head.get("repo") or {}).get("full_name") or "").lower()
    base_repo = ((base_obj.get("repo") or {}).get("full_name") or "").lower()
    own_branch = bool(branch and branch.startswith(gate.BRANCH_PREFIX)) and (
        not head_repo or not base_repo or head_repo == base_repo
    )
    try:
        gh.comment(repo, number, _close_comment(settings, reason, base=base, branch=branch if own_branch else None))
    except GitHubError as e:
        print(f"close {repo}#{number}: comment failed (closing anyway): {e}", file=sys.stderr)
    gh.close_pr(repo, number)
    if own_branch:
        try:
            gh.delete_branch(repo, branch)
        except GitHubError as e:
            print(f"close {repo}#{number}: branch {branch} not deleted: {e}", file=sys.stderr)
    print(f"close {repo}#{number}: closed ({reason})", file=sys.stderr)


def cmd_refresh_prs(a: argparse.Namespace, settings: Settings) -> int:
    """PR state + head CI from GitHub; merges proven LMNOP PRs and closes stuck ones (docs/lmnop.md
    rule 5-6). One refresh at a time: the 15-minute task and the agent's call may overlap."""
    store = _store(settings)
    gh = LmnopGitHub.from_settings(settings)
    if gh is None:
        _out({"refreshed": 0, "skipped": "LMNOP GitHub App not configured"})
        return EXIT_OK
    with store.refresh_lock() as got:
        if not got:
            _out({"refreshed": 0, "skipped": "another refresh-prs is running"})
            return EXIT_OK
        return _refresh(store, gh, settings, recheck_days=a.recheck_days)


def _refresh(store: LmnopStore, gh: LmnopGitHub, settings: Settings, *, recheck_days: int) -> int:
    rows = store.open_prs()
    since = utc_today() - timedelta(days=recheck_days)
    rows += [r for r in store.prs(500) if r["state"] != "open" and r["day"] >= since and r.get("number")]
    rid = _run_id_env()
    run_id = rid if rid is not None and store.run(rid) is not None else None
    done, errors = 0, 0
    merged: list[str] = []
    closed: list[dict[str, str]] = []
    for row in rows:
        if not row.get("number"):
            continue
        try:
            pr = gh.pr(row["repo"], row["number"])
            if pr is None:
                continue
            now = datetime.now(UTC)
            state = "merged" if pr.get("merged_at") else ("closed" if pr.get("state") == "closed" else "open")
            sha = (pr.get("head") or {}).get("sha")
            ci = gh.ci_state(row["repo"], sha) if sha else None
            closed_at = pr.get("merged_at") or pr.get("closed_at")
            red_since = _red_since(row, sha, ci, now) if state == "open" else None
            extra: dict[str, Any] = {}
            if state == "open" and sha:
                outcome = _automerge(gh, row, pr, sha, ci, automerge=settings.lmnop_automerge)
                if outcome == "merged":
                    state, closed_at = "merged", now.isoformat()
                    merged.append(pr.get("html_url") or f"{row['repo']}#{row['number']}")
                else:
                    reason = _stuck_reason(settings, row, pr, outcome, ci, red_since, now)
                    if reason:
                        _close_stuck(gh, settings, row, pr, reason)
                        state, closed_at = "closed", now.isoformat()
                        extra["close_reason"] = reason
                        url = pr.get("html_url") or row.get("url") or f"{row['repo']}#{row['number']}"
                        closed.append({"pr": url, "reason": reason})
                        if run_id is not None:
                            store.log(run_id, f"{row['repo']}: closed stuck LMNOP PR #{row['number']} ({reason}) {url}")
            store.update_pr(
                row["id"],
                state=state,
                ci_state=ci,
                head_sha=sha,
                title=pr.get("title") or row["title"],
                closed_at=closed_at,
                ci_red_since=red_since,
                **extra,
            )
            done += 1
        except GitHubError as e:
            errors += 1
            print(f"{row['repo']}#{row['number']}: {e}", file=sys.stderr)
    _out({"refreshed": done, "errors": errors, "merged": merged, "closed": closed})
    return EXIT_OK if not errors or done else EXIT_ERR


# ---------------------------------------------------------------------- main


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.lmnop", description="LMNOP agent CLI (docs/lmnop.md)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser(
        "run-start", help="attach to the run the tick opened (cron: else only when due; manual: open one)"
    )
    s.add_argument("--trigger", choices=["cron", "manual"], default="cron")
    s.add_argument("--window-days", type=int, default=None)
    s.set_defaults(fn=cmd_run_start)

    s = sub.add_parser("tick-gate", help="the 15-minute schedule gate (bin/tick); exit 0 + run id = due, 4 = not due")
    s.set_defaults(fn=cmd_tick_gate)

    s = sub.add_parser("schedule", help="show the run schedule and what the next tick would do (read-only)")
    s.set_defaults(fn=cmd_schedule)

    s = sub.add_parser("findings", help="ranked findings (eligible first)")
    s.add_argument("--window-days", type=int, default=None)
    s.add_argument("--json", action="store_true")
    s.add_argument("--run-id", type=int, default=None, help="also snapshot them on this run")
    s.set_defaults(fn=cmd_findings)

    s = sub.add_parser("logs", help="failing step logs of one pipeline")
    s.add_argument("repo")
    s.add_argument("pipeline", type=int)
    s.add_argument("--step", default=None)
    s.add_argument("--tail", type=int, default=400)
    s.set_defaults(fn=cmd_logs)

    s = sub.add_parser("token", help="installation token for the repo's owner (stdout only)")
    s.add_argument("repo")
    s.set_defaults(fn=cmd_token)

    s = sub.add_parser("git-identity", help="the LMNOP bot's git author name/email")
    s.add_argument("repo")
    s.set_defaults(fn=cmd_git_identity)

    s = sub.add_parser("clone", help="shallow clone as the LMNOP bot (token never written to disk)")
    s.add_argument("repo")
    s.add_argument("dir")
    s.add_argument("--depth", type=int, default=50)
    s.set_defaults(fn=cmd_clone)

    s = sub.add_parser("push-branch", help="push HEAD to an lmnop/ branch (never forced, never default)")
    s.add_argument("dir")
    s.add_argument("repo")
    s.add_argument("branch")
    s.set_defaults(fn=cmd_push_branch)

    s = sub.add_parser(
        "verify",
        help="run the clone's Roadrunner CI steps (or --cmd, one targeted command in a step's toolchain) "
        "in Dagger on the engine VMs; the only way to execute repository code",
    )
    s.add_argument("dir")
    s.add_argument("repo")
    s.add_argument("--workflow", default="ci", help=".woodpecker/<workflow>.yaml (default ci)")
    s.add_argument("--step", default=None, help="only this step (required with --cmd when several)")
    s.add_argument("--cmd", default=None, help="targeted command, run instead of the step's checks/scripts/--run")
    s.add_argument(
        "--config",
        choices=["base", "worktree"],
        default="base",
        help="workflow file from the base branch (what PR CI runs; default) or the clone's working tree",
    )
    s.add_argument("--timeout", type=int, default=None, help="minutes (default LMNOP_VERIFY_TIMEOUT_MIN, max 60)")
    s.add_argument("--tail", type=int, default=400, help="output lines kept per failing step")
    s.set_defaults(fn=cmd_verify)

    s = sub.add_parser("open-pr", help="THE gate: one LMNOP PR per repo per UTC day, one open at a time")
    s.add_argument("--run-id", type=int, required=True)
    s.add_argument("--repo", required=True)
    s.add_argument("--branch", required=True)
    s.add_argument("--title", required=True)
    s.add_argument("--body-file", required=True)
    s.add_argument("--kind", action="append", choices=["flaky", "failing", "slow", "queue_hog"])
    s.set_defaults(fn=cmd_open_pr)

    s = sub.add_parser("run-log", help="append to the run's timeline")
    s.add_argument("--run-id", type=int, required=True)
    s.add_argument("message", nargs="+")
    s.set_defaults(fn=cmd_run_log)

    s = sub.add_parser("run-finish", help="close the run with the agent's markdown summary")
    s.add_argument("--run-id", type=int, required=True)
    s.add_argument("--status", choices=["succeeded", "partial", "failed"], required=True)
    s.add_argument("--summary-file", default=None)
    s.add_argument("--skipped", type=int, default=None)
    s.set_defaults(fn=cmd_run_finish)

    s = sub.add_parser(
        "refresh-prs",
        help="PR state + head CI state from GitHub; merges LMNOP PRs that are green and up to date, "
        "closes stuck ones (conflict, red CI for a day, open for days)",
    )
    s.add_argument("--recheck-days", type=int, default=3, help="also recheck closed/merged PRs this recent")
    s.set_defaults(fn=cmd_refresh_prs)

    s = sub.add_parser("post-run", help="agent_runtime post_run hook (AGENT_RUN_* env)")
    s.set_defaults(fn=cmd_post_run)
    return p


def _settings_from_env() -> Settings:
    """Settings for this CLI process. When it runs for the sandboxed worker (bin/lmnop-priv, via
    sudo as the app user with a reset environment), LMNOP_CLI_ENV_FILE names the app's env file:
    it is read here, in this short-lived process, and never reaches the worker."""
    env_file = os.environ.get("LMNOP_CLI_ENV_FILE", "").strip()
    if env_file and Path(env_file).is_file():
        return Settings(_env_file=env_file)  # type: ignore[call-arg]
    return get_settings()


def main(argv: list[str] | None = None, settings: Settings | None = None) -> int:
    args = build_parser().parse_args(argv)
    # stdout is the agent's data channel (JSON, URLs, tokens): logs go to stderr.
    if not structlog.is_configured():
        structlog.configure(logger_factory=structlog.PrintLoggerFactory(sys.stderr))
    settings = settings or _settings_from_env()
    try:
        return int(args.fn(args, settings))
    except CliError as e:
        print(f"lmnop: {e}", file=sys.stderr)
        return e.code
    except (GitHubError, WoodpeckerError) as e:
        print(f"lmnop: {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_ERR
