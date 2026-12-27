"""Gather the window's pipelines, read failing-step logs once, run the analyzer.

Pipelines come from the analytics collector's ``an_pipelines`` (Postgres, kept
current every minute) when the app has a database, else straight from Woodpecker
(slower: one detail GET per pipeline). Repo default branches and step logs always
come from Woodpecker (GET only). Log signatures are cached in ``lmnop_log_sigs``
(logs of finished pipelines never change).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from app.config import Settings
from app.lmnop import analyzer, classify
from app.lmnop.classify import LogSig
from app.lmnop.model import Pipeline, from_store_row, from_woodpecker
from app.lmnop.store import LmnopStore, utc_today
from app.lmnop.woodpecker import Woodpecker, WoodpeckerError

log = structlog.get_logger("lmnop.collect")

MAX_LOG_READS = 400

# Manual pipelines on the verify repo (cicd) that only run an LMNOP verify job or an MBS T2 job
# (.woodpecker/lmnop-verify.yaml, mbs-verify.yaml) execute OTHER repos' code: their failures are
# not cicd's CI health and must not become cicd findings.
JOB_WORKFLOWS = frozenset({"lmnop-verify", "mbs-verify"})


def is_job_pipeline(p: Pipeline) -> bool:
    return bool(p.workflows) and all(w.name in JOB_WORKFLOWS for w in p.workflows)


@dataclass
class Snapshot:
    generated_at: datetime
    window_days: int
    findings: list[dict[str, Any]]
    source: str
    repos: int = 0
    pipelines: int = 0
    logs_read: int = 0
    problem: str | None = None
    stats: dict[str, analyzer.RepoStats] = field(default_factory=dict)


def pipeline_url(settings: Settings, repo_id: int, number: int) -> str:
    base = (settings.woodpecker_public_url or settings.woodpecker_url or "https://ci.dev.exowatt.com").rstrip("/")
    return f"{base}/repos/{repo_id}/pipeline/{number}"


def finding_dict(settings: Settings, f: analyzer.Finding, *, blocked: str | None) -> dict[str, Any]:
    return {
        "repo": f.repo,
        "kind": f.kind,
        "score": f.score,
        "headline": f.headline,
        "metrics": f.stats.metrics(),
        "sample_pipelines": [
            {"number": n, "status": s, "url": pipeline_url(settings, f.repo_id, n)} for n, s in f.sample_numbers
        ],
        "eligible_today": blocked is None,
        "blocked_reason": blocked,
        # Additive fields (contract: add, never rename).
        "repo_id": f.repo_id,
        "pain": f.pain,
        "flakes": [{"number": e.number, "reason": e.reason, "detail": e.detail} for e in f.stats.flakes[:10]],
    }


def still_cooling(cool: tuple[str, datetime] | None, st: analyzer.RepoStats) -> str | None:
    """The review-cooldown reason that still holds for a repo (``LmnopStore.review_cooldowns``), or
    None. Lifted early when the default branch is red now (red streak ≥ ``Thresholds.red_streak``)
    with a blamed default-branch run created after the verdict / the stuck close."""
    if cool is None:
        return None
    reason, at = cool
    last = st.branch_last_blamed_at
    if st.red_streak >= analyzer.Thresholds().red_streak and last is not None and last > at.timestamp():
        return None
    return reason


def _cooldowns(settings: Settings, store: LmnopStore | None, now: datetime) -> dict[str, tuple[str, datetime]]:
    hours = settings.lmnop_review_cooldown_hours
    if store is None or hours <= 0:
        return {}
    try:
        return store.review_cooldowns(now - timedelta(hours=hours))
    except Exception as e:  # noqa: BLE001 — fail open: no cooldown (a repo is just reviewed again)
        log.warning("lmnop_cooldown_unavailable", error=type(e).__name__)
        return {}


def _from_woodpecker(wp: Woodpecker, repos: list[dict], since: float) -> list[Pipeline]:
    def one_repo(r: dict) -> list[tuple[int, str, int]]:
        try:
            return [(r["id"], r["full_name"], int(p["number"])) for p in wp.pipelines_since(r["id"], since)]
        except WoodpeckerError as e:
            log.warning("lmnop_repo_pipelines_failed", repo=r.get("full_name"), error=str(e))
            return []

    todo = [t for chunk in wp.map(one_repo, repos) for t in chunk]

    def detail(t: tuple[int, str, int]) -> Pipeline | None:
        rid, name, num = t
        try:
            d = wp.pipeline(rid, num)
        except WoodpeckerError:
            return None
        return from_woodpecker(rid, name, d) if d else None

    return [p for p in wp.map(detail, todo) if p is not None]


def _read_sigs(wp: Woodpecker | None, store: LmnopStore | None, pipes: list[Pipeline]) -> tuple[dict[int, LogSig], int]:
    wanted: dict[int, Pipeline] = {}
    for p in pipes:
        if p.status not in ("failure", "error"):
            continue
        for _, s in classify.failed_steps(p):
            if s.id is not None and s.type != "clone" and s.name != "clone":
                wanted[s.id] = p
    sigs: dict[int, LogSig] = {}
    if store is not None:
        try:
            sigs = store.log_sigs(list(wanted))
        except Exception as e:  # noqa: BLE001 — cache only; fall through to reading logs
            log.warning("lmnop_sig_cache_failed", error=type(e).__name__)
    missing = [sid for sid in wanted if sid not in sigs][:MAX_LOG_READS]
    if wp is None or not missing:
        return sigs, 0

    def read(sid: int) -> tuple[int, LogSig | None]:
        p = wanted[sid]
        try:
            return sid, classify.log_signature(wp.step_log(p.repo_id, p.number, sid))
        except WoodpeckerError:
            return sid, None

    fresh = [(sid, sig) for sid, sig in wp.map(read, missing) if sig is not None]
    sigs.update(fresh)
    if store is not None and fresh:
        try:
            store.put_log_sigs([(sid, wanted[sid].repo_id, wanted[sid].number, sig) for sid, sig in fresh])
        except Exception as e:  # noqa: BLE001
            log.warning("lmnop_sig_cache_write_failed", error=type(e).__name__)
    return sigs, len(fresh)


def gather(
    settings: Settings,
    *,
    window_days: int | None = None,
    store: LmnopStore | None = None,
    analytics_rows: list[dict] | None = None,
    wp: Woodpecker | None = None,
    blocked: dict[str, str] | None = None,
    now: datetime | None = None,
) -> Snapshot:
    """Analyze the window. ``analytics_rows`` (an_pipelines rows) skips the per-pipeline
    Woodpecker reads; ``blocked`` maps lower(repo) → blocked_reason (from the ledger
    and, in the CLI, from GitHub's open LMNOP PRs). Repos it leaves eligible may still be in
    their review cooldown (``reviewed_recently`` / ``closed_stuck_recently``)."""
    now = now or datetime.now(UTC)
    days = window_days or settings.lmnop_window_days
    since = now - timedelta(days=days)
    t0 = time.monotonic()
    repos: list[dict] = []
    problem = None
    if wp is not None:
        try:
            repos = wp.repos()
        except WoodpeckerError as e:
            problem = f"Woodpecker: {e}"
    defaults = {r["full_name"]: r.get("default_branch") or "main" for r in repos}
    active = {r["full_name"] for r in repos}
    if analytics_rows is not None:
        pipes = [from_store_row(r) for r in analytics_rows]
        if active:
            pipes = [p for p in pipes if p.repo in active]
        source = "analytics"
    elif wp is not None and repos:
        pipes = _from_woodpecker(wp, repos, since.timestamp())
        source = "woodpecker"
    else:
        return Snapshot(now, days, [], "none", problem=problem or "WOODPECKER_URL / WOODPECKER_TOKEN not configured")
    pipes = [p for p in pipes if (p.created is None or p.created >= since.timestamp()) and not is_job_pipeline(p)]
    for p in pipes:
        defaults.setdefault(p.repo, "main")
    sigs, n_logs = _read_sigs(wp, store, pipes)
    found = analyzer.analyze(pipes, default_branches=defaults, sigs=sigs, exclude=settings.lmnop_excluded)
    if blocked is None and store is not None:
        try:
            blocked = store.ledger_blocks(utc_today(now))
        except Exception as e:  # noqa: BLE001 — eligibility falls back to "eligible"; the gate re-checks
            log.warning("lmnop_ledger_unavailable", error=type(e).__name__)
    blocked = blocked or {}
    cooling = _cooldowns(settings, store, now)
    rows = [
        finding_dict(
            settings, f, blocked=blocked.get(f.repo.lower()) or still_cooling(cooling.get(f.repo.lower()), f.stats)
        )
        for f in found
    ]
    log.info(
        "lmnop_gathered",
        source=source,
        pipelines=len(pipes),
        findings=len(rows),
        logs_read=n_logs,
        seconds=round(time.monotonic() - t0, 1),
    )
    stats = {f.repo: f.stats for f in found}
    return Snapshot(
        now,
        days,
        rows,
        source,
        repos=len(defaults),
        pipelines=len(pipes),
        logs_read=n_logs,
        problem=problem,
        stats=stats,
    )
