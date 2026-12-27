"""Builders behind /api/lmnop/* (sync; the router runs them in a worker thread).

Everything degrades instead of failing: no DATABASE_URL → empty runs/PRs with a
``problems`` note; no LMNOP App → ``github_app.configured = false``; no Woodpecker
→ empty findings with ``problem``. In demo mode (local visual QA only) the pages
get a small fixed dataset.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

import structlog

from app.config import Settings
from app.lmnop import collect, demo
from app.lmnop import schedule as sched
from app.lmnop.schemas import (
    Finding,
    FindingsOut,
    GitHubAppState,
    LogLine,
    Pr,
    PrsOut,
    RunDetail,
    RunsOut,
    RunSummary,
    ScheduleEvent,
    ScheduleIn,
    ScheduleOut,
    Summary,
    Today,
    Totals,
)
from app.lmnop.store import LmnopStore, RunInProgress, ScheduleState, utc_today

log = structlog.get_logger("lmnop.api")

_FINDINGS: dict[int, tuple[float, FindingsOut]] = {}
_FINDINGS_LOCK = threading.Lock()


@lru_cache
def _store(dsn: str) -> LmnopStore:
    s = LmnopStore(dsn)
    s.migrate()
    return s


def maybe_store(settings: Settings) -> LmnopStore | None:
    dsn = settings.database_url.get_secret_value().strip()
    if not dsn:
        return None
    try:
        return _store(dsn)
    except Exception as e:  # noqa: BLE001 — the page renders without the ledger
        log.warning("lmnop_store_unavailable", error=type(e).__name__)
        return None


def app_configured(settings: Settings) -> bool:
    return bool(settings.lmnop_app_id.strip() and settings.lmnop_app_key_b64.get_secret_value().strip())


def run_summary(row: dict[str, Any], prs_opened: int) -> RunSummary:
    return RunSummary(
        id=row["id"],
        started_at=row["started_at"],
        finished_at=row.get("finished_at"),
        status=row["status"],
        trigger=row["trigger"],
        candidates=row.get("candidates") or 0,
        prs_opened=prs_opened,
        skipped=row.get("skipped") or 0,
        model=row.get("model"),
        cost_usd=row.get("cost_usd"),
        summary=row.get("summary"),
        day=row.get("day"),
        window_days=row.get("window_days"),
        slot_at=row.get("slot_at"),
        requested_by=row.get("requested_by"),
    )


def pr_out(row: dict[str, Any]) -> Pr:
    ci = row.get("ci_state")
    reason = row.get("close_reason")
    return Pr(
        repo=row["repo"],
        number=row.get("number"),
        url=row.get("url"),
        title=row.get("title") or "",
        opened_at=row["opened_at"],
        day=row["day"],
        state=row["state"],
        kinds=list(row.get("kinds") or []),
        run_id=row.get("run_id"),
        ci_state=ci if ci in ("success", "failure", "pending") else None,
        branch=row.get("branch"),
        closed_at=row.get("closed_at") if row["state"] != "open" else None,
        close_reason=reason if row["state"] == "closed" and reason in ("conflict", "red_ci", "stale") else None,
    )


def _pr_counts(store: LmnopStore) -> dict[int, int]:
    with store.tx() as cur:
        cur.execute("SELECT run_id, count(*) AS n FROM lmnop_prs WHERE run_id IS NOT NULL GROUP BY run_id")
        return {r["run_id"]: int(r["n"]) for r in cur.fetchall()}


def summary(settings: Settings, now: datetime | None = None) -> Summary:
    now = now or datetime.now(UTC)
    store = maybe_store(settings)
    problems: list[str] = []
    last = None
    totals = Totals()
    today = Today(date=utc_today(now))
    if store is None:
        if settings.cicd_demo_mode:
            return _with_schedule(demo.summary(settings, now), settings, _demo_state(now), now)
        problems.append("DATABASE_URL not configured: no run history or PR ledger yet")
    else:
        try:
            row = store.latest_run()
            counts = _pr_counts(store)
            last = run_summary(row, counts.get(row["id"], 0)) if row else None
            totals = Totals(**store.totals())
            today = Today(**store.today(utc_today(now)))
        except Exception as e:  # noqa: BLE001
            problems.append(f"database unavailable ({type(e).__name__})")
    st, problem = _state(settings, store, now)
    if problem and store is not None and not any(p.startswith("database unavailable") for p in problems):
        problems.append(problem)
    if not app_configured(settings):
        problems.append("LMNOP GitHub App not configured (LMNOP_APP_ID / LMNOP_APP_KEY_B64): no PRs can be opened")
    out = Summary(
        enabled=settings.lmnop_enabled,
        schedule="",
        last_run=last,
        window_days=settings.lmnop_window_days,
        totals=totals,
        today=today,
        github_app=GitHubAppState(configured=app_configured(settings), slug=settings.lmnop_app_slug),
        problems=problems,
    )
    return _with_schedule(out, settings, st, now)


def _with_schedule(out: Summary, settings: Settings, st: ScheduleState, now: datetime) -> Summary:
    """Fill the summary's schedule fields from the stored schedule (the LMNOP tab's setting)."""
    s = st.schedule
    nxt = st.next_run_at(now, enabled=settings.lmnop_enabled, tick_minutes=settings.lmnop_tick_minutes)
    return out.model_copy(
        update={
            "enabled": settings.lmnop_enabled and s.mode != "paused",
            "schedule": sched.cron(s),
            "next_run_at": nxt,
            "schedule_mode": s.mode,
            "schedule_description": sched.describe(s),
            "switched_off": not settings.lmnop_enabled,
            "run_requested_at": st.run_requested_at,
            "run_requested_by": st.run_requested_by,
            "next_tick_at": sched.next_tick(now, settings.lmnop_tick_minutes),
            "tick_minutes": settings.lmnop_tick_minutes,
            "parallel": settings.lmnop_parallel,
            "repo_minutes": settings.lmnop_repo_minutes,
            "run_minutes": max(1, round(settings.lmnop_run_limit_s / 60)),
        }
    )


def runs(settings: Settings, limit: int) -> RunsOut:
    store = maybe_store(settings)
    if store is None:
        return demo.runs(limit) if settings.cicd_demo_mode else RunsOut(runs=[])
    try:
        counts = _pr_counts(store)
        return RunsOut(runs=[run_summary(r, counts.get(r["id"], 0)) for r in store.runs(limit)])
    except Exception as e:  # noqa: BLE001
        log.warning("lmnop_runs_failed", error=type(e).__name__)
        return RunsOut(runs=[])


def run_detail(settings: Settings, run_id: int) -> RunDetail | None:
    store = maybe_store(settings)
    if store is None:
        return demo.run_detail(run_id) if settings.cicd_demo_mode else None
    row = store.run(run_id)
    if row is None:
        return None
    prs = store.prs(run_id=run_id)
    base = run_summary(row, len(prs))
    findings = []
    for f in store.findings(run_id):
        try:
            findings.append(Finding.model_validate(f))
        except ValueError:
            continue
    return RunDetail(
        **base.model_dump(),
        findings=findings,
        prs=[pr_out(p) for p in prs],
        log=[LogLine(at=r["at"], msg=r["msg"]) for r in store.run_log(run_id)],
    )


def prs(settings: Settings, limit: int) -> PrsOut:
    store = maybe_store(settings)
    if store is None:
        return demo.prs(limit) if settings.cicd_demo_mode else PrsOut(prs=[])
    try:
        return PrsOut(prs=[pr_out(p) for p in store.prs(limit)])
    except Exception as e:  # noqa: BLE001
        log.warning("lmnop_prs_failed", error=type(e).__name__)
        return PrsOut(prs=[])


def _analytics_rows(settings: Settings, since: datetime) -> list[dict] | None:
    dsn = settings.database_url.get_secret_value().strip()
    if not dsn:
        return None
    try:
        from app.routers.analytics import _store as analytics_store  # the router's migrated singleton

        rows = analytics_store(dsn).pipelines(since)
    except Exception as e:  # noqa: BLE001 — fall back to live Woodpecker reads
        log.warning("lmnop_analytics_rows_failed", error=type(e).__name__)
        return None
    return rows or None


def compute_findings(settings: Settings, window_days: int, now: datetime | None = None) -> FindingsOut:
    from app.lmnop.woodpecker import Woodpecker, WoodpeckerError

    now = now or datetime.now(UTC)
    if settings.cicd_demo_mode:
        return demo.findings(settings, window_days, now)
    token = settings.woodpecker_token.get_secret_value()
    wp = None
    if settings.woodpecker_url and token:
        try:
            wp = Woodpecker(settings.woodpecker_url, token)
        except WoodpeckerError:
            wp = None
    try:
        snap = collect.gather(
            settings,
            window_days=window_days,
            store=maybe_store(settings),
            analytics_rows=_analytics_rows(settings, now - timedelta(days=window_days)),
            wp=wp,
            now=now,
        )
    finally:
        if wp is not None:
            wp.close()
    return FindingsOut(
        generated_at=snap.generated_at,
        window_days=snap.window_days,
        findings=[Finding.model_validate(f) for f in snap.findings],
        source=snap.source,
        problem=snap.problem,
    )


def findings(settings: Settings, window_days: int) -> FindingsOut:
    """Live analyzer output, cached ``LMNOP_FINDINGS_TTL_S`` per window (one compute at a time)."""
    now = time.monotonic()
    hit = _FINDINGS.get(window_days)
    if hit and hit[0] > now:
        return hit[1]
    with _FINDINGS_LOCK:
        hit = _FINDINGS.get(window_days)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        out = compute_findings(settings, window_days)
        _FINDINGS[window_days] = (time.monotonic() + settings.lmnop_findings_ttl_s, out)
        return out


def clear_cache() -> None:
    _FINDINGS.clear()


# ----------------------------------------------------------------- run schedule


class ScheduleError(Exception):
    """An HTTP-mappable refusal: 403 not an admin, 409 a run is in progress / switched off,
    503 no database."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def is_admin(settings: Settings, user: Any) -> bool:
    if user is None or getattr(user, "is_bot", False):
        return False
    return (getattr(user, "email", "") or "").strip().lower() in settings.lmnop_admins


def _default_state(now: datetime) -> ScheduleState:
    # Effective from now: with nothing stored there is nothing to catch up on.
    return ScheduleState(
        schedule=sched.DEFAULT,
        updated_by=None,
        updated_at=now,
        run_requested_at=None,
        run_requested_by=None,
        last_started_at=None,
        running=None,
    )


# CICD_DEMO_MODE only (local visual QA, never prod): an in-memory schedule the page can edit.
_DEMO: dict[str, Any] = {}
_DEMO_LOCK = threading.Lock()


def _demo_state(now: datetime) -> ScheduleState:
    with _DEMO_LOCK:
        if not _DEMO:
            _DEMO.update(schedule=sched.DEFAULT, updated_by="default", updated_at=now - timedelta(days=3), req=None)
        last = demo.summary_last_started(now)
        req = _DEMO["req"]
        return ScheduleState(
            schedule=_DEMO["schedule"],
            updated_by=_DEMO["updated_by"],
            updated_at=_DEMO["updated_at"],
            run_requested_at=req[0] if req else None,
            run_requested_by=req[1] if req else None,
            last_started_at=last,
            running=None,
        )


def _state(settings: Settings, store: LmnopStore | None, now: datetime) -> tuple[ScheduleState, str | None]:
    if store is None:
        if settings.cicd_demo_mode:
            return _demo_state(now), None
        return _default_state(now), "DATABASE_URL not configured: the schedule can't be stored"
    try:
        return store.schedule_state(now=now, stale_hours=settings.lmnop_run_stale_hours), None
    except Exception as e:  # noqa: BLE001 — render the default, say why
        log.warning("lmnop_schedule_unavailable", error=type(e).__name__)
        return _default_state(now), f"database unavailable ({type(e).__name__}): showing the default schedule"


def schedule_out(
    settings: Settings,
    st: ScheduleState,
    now: datetime,
    *,
    can_edit: bool,
    history: list[dict] | None = None,
    problem: str | None = None,
) -> ScheduleOut:
    s = st.schedule
    d = st.decide(now, enabled=settings.lmnop_enabled)
    return ScheduleOut(
        mode=s.mode,
        every_hours=s.every_hours,
        hour_utc=s.hour_utc,
        weekday=s.weekday,
        description=sched.describe(s),
        cron=sched.cron(s),
        enabled=settings.lmnop_enabled,
        next_run_at=st.next_run_at(now, enabled=settings.lmnop_enabled, tick_minutes=settings.lmnop_tick_minutes),
        next_slot_at=sched.next_slot(s, now),
        next_tick_at=sched.next_tick(now, settings.lmnop_tick_minutes),
        tick_minutes=settings.lmnop_tick_minutes,
        due=d.due,
        running_run_id=st.running["id"] if st.running else None,
        run_requested_at=st.run_requested_at,
        run_requested_by=st.run_requested_by,
        updated_by=st.updated_by,
        updated_at=st.updated_at,
        can_edit=can_edit and problem is None,
        history=[ScheduleEvent.model_validate(h) for h in (history or [])],
        problem=problem,
    )


def get_schedule(settings: Settings, user: Any, now: datetime | None = None) -> ScheduleOut:
    now = now or datetime.now(UTC)
    store = maybe_store(settings)
    st, problem = _state(settings, store, now)
    history: list[dict] = []
    if store is not None and problem is None:
        try:
            history = store.settings_log(8)
        except Exception as e:  # noqa: BLE001
            log.warning("lmnop_settings_log_failed", error=type(e).__name__)
    return schedule_out(settings, st, now, can_edit=is_admin(settings, user), history=history, problem=problem)


def _writable(settings: Settings, user: Any) -> LmnopStore | None:
    """The store to write to (None in demo mode); raises ScheduleError otherwise."""
    if not is_admin(settings, user):
        raise ScheduleError(403, "only LMNOP admins (LMNOP_ADMIN_EMAILS) can change the schedule or start a run")
    store = maybe_store(settings)
    if store is None and not settings.cicd_demo_mode:
        raise ScheduleError(503, "DATABASE_URL not configured: the schedule can't be stored")
    return store


def set_schedule(settings: Settings, user: Any, body: ScheduleIn, now: datetime | None = None) -> ScheduleOut:
    now = now or datetime.now(UTC)
    store = _writable(settings, user)
    new = sched.Schedule(mode=body.mode, every_hours=body.every_hours, hour_utc=body.hour_utc, weekday=body.weekday)
    try:
        new.validate()
    except ValueError as e:
        raise ScheduleError(422, str(e)) from None
    if store is None:  # demo mode
        with _DEMO_LOCK:
            if sched.describe(_DEMO["schedule"]) != sched.describe(new):
                _DEMO.update(schedule=new, updated_by=user.email, updated_at=now)
        return get_schedule(settings, user, now)
    store.set_schedule(new, actor=user.email, now=now, stale_hours=settings.lmnop_run_stale_hours)
    log.info("lmnop_schedule_changed", actor=user.email, schedule=sched.describe(new))
    return get_schedule(settings, user, now)


def run_now(settings: Settings, user: Any, now: datetime | None = None) -> ScheduleOut:
    now = now or datetime.now(UTC)
    store = _writable(settings, user)
    if not settings.lmnop_enabled:
        raise ScheduleError(409, "LMNOP is switched off (LMNOP_ENABLED=false): nothing can run")
    if store is None:  # demo mode
        _demo_state(now)
        with _DEMO_LOCK:
            _DEMO["req"] = _DEMO["req"] or (now, user.email)
        return get_schedule(settings, user, now)
    try:
        store.request_run(actor=user.email, now=now, stale_hours=settings.lmnop_run_stale_hours)
    except RunInProgress as e:
        raise ScheduleError(409, f"run {e.run_id} is still in progress; nothing else starts until it ends") from None
    log.info("lmnop_run_requested", actor=user.email)
    return get_schedule(settings, user, now)


def cancel_run_now(settings: Settings, user: Any, now: datetime | None = None) -> ScheduleOut:
    now = now or datetime.now(UTC)
    store = _writable(settings, user)
    if store is None:  # demo mode
        _demo_state(now)
        with _DEMO_LOCK:
            _DEMO["req"] = None
        return get_schedule(settings, user, now)
    store.cancel_run_request(actor=user.email, now=now, stale_hours=settings.lmnop_run_stale_hours)
    return get_schedule(settings, user, now)
