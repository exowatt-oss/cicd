"""Overview: both lanes' health, the queue, and the latest activity in one call."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

from app.schemas import (
    Activity,
    LaneHealth,
    OverviewOut,
    PipelinesSummary,
    PipelineSummary,
    QueueOut,
    RunnersOut,
    UpstreamStatus,
)
from app.services.pipelines import feed, list_repos, queue_info
from app.services.runners import load_runners
from app.services.status import probe_all
from app.upstreams.base import UpstreamError
from app.upstreams.hub import Hub

STALE_AFTER_S = 180


def _fmt_s(s: float | None) -> str | None:
    if s is None:
        return None
    if s < 60:
        return f"{s:.0f}s"
    return f"{s / 60:.1f}m"


def runners_lane(status: UpstreamStatus, r: RunnersOut | None) -> LaneHealth:
    if status.state == "unconfigured":
        return LaneHealth(key="runners", state="unconfigured", headline="Not connected yet", detail=status.detail)
    if r is None or r.problem or r.summary is None:
        return LaneHealth(
            key="runners",
            state="down",
            headline="Controller unreachable",
            detail=(r.problem.detail if r and r.problem else status.detail),
        )
    s, st = r.summary, r.stats
    waiting = st.total_available_jobs if st else 0
    cap = s.capacity_max
    used = f"{s.in_use} of {cap} runners in use" if cap else f"{s.in_use} runners in use"
    bits = []
    if waiting:
        bits.append(f"{waiting} job{'s' if waiting != 1 else ''} waiting")
    if s.tto_p50_s is not None:
        bits.append(f"online in {_fmt_s(s.tto_p50_s)} (p50)")
    detail = " · ".join(bits) or None
    if s.session_up is False:
        return LaneHealth(
            key="runners",
            state="degraded",
            headline="Scale-set session is down",
            detail="The controller can't long-poll GitHub for jobs; new jobs will queue.",
        )
    if s.stale_s is not None and s.stale_s > STALE_AFTER_S:
        return LaneHealth(
            key="runners",
            state="degraded",
            headline="Controller state is stale",
            detail=f"Last update {_fmt_s(s.stale_s)} ago",
        )
    if waiting and cap and s.in_use >= cap:
        return LaneHealth(key="runners", state="busy", headline=f"At capacity — {used}", detail=detail)
    if s.counts.get("busy", 0) or s.counts.get("provisioning", 0):
        return LaneHealth(key="runners", state="busy", headline=used, detail=detail)
    idle = s.counts.get("idle", 0)
    headline = f"{idle} idle runner{'s' if idle != 1 else ''} ready" if idle else "Scaled to zero — ready for jobs"
    return LaneHealth(key="runners", state="healthy", headline=headline, detail=detail)


def pipelines_lane(
    status: UpstreamStatus,
    summary: PipelinesSummary | None,
    queue: QueueOut | None,
    latest: PipelineSummary | None,
    problem_detail: str | None,
) -> LaneHealth:
    if status.state == "unconfigured":
        return LaneHealth(key="pipelines", state="unconfigured", headline="Not connected yet", detail=status.detail)
    if summary is None:
        return LaneHealth(
            key="pipelines", state="down", headline="Woodpecker unreachable", detail=problem_detail or status.detail
        )
    if queue and queue.agents_total is not None and queue.agents_online == 0:
        return LaneHealth(
            key="pipelines",
            state="degraded",
            headline="No agents online",
            detail=f"{queue.agents_total} registered, none checked in recently",
        )
    if queue and queue.paused:
        return LaneHealth(key="pipelines", state="degraded", headline="Queue paused", detail=None)
    if summary.running or summary.pending:
        parts = []
        if summary.running:
            parts.append(f"{summary.running} running")
        if summary.pending:
            parts.append(f"{summary.pending} pending")
        return LaneHealth(
            key="pipelines",
            state="busy",
            headline=" · ".join(parts).capitalize(),
            detail=f"{summary.repos_active} active repos",
        )
    if summary.repos_active == 0:
        return LaneHealth(
            key="pipelines",
            state="healthy",
            headline="Connected — no repositories activated yet",
            detail="Activate a repository in Woodpecker to start running pipelines.",
        )
    detail = f"{summary.repos_active} active repo{'s' if summary.repos_active != 1 else ''}"
    if latest:
        detail += f" · last pipeline {latest.status}"
    return LaneHealth(key="pipelines", state="healthy", headline="Idle", detail=detail)


def _workflow_file(workflow: str | None) -> str | None:
    """`.github/workflows/tests.yml@refs/...` → `tests.yml`."""
    if not workflow:
        return None
    return workflow.split("@", 1)[0].rsplit("/", 1)[-1] or workflow


def _with_workflow(repo: str | None, workflow: str | None) -> str | None:
    wf = _workflow_file(workflow)
    return " · ".join(x for x in (repo, wf) if x) or None


def _activity(r: RunnersOut | None, items: list[PipelineSummary]) -> list[Activity]:
    out: list[Activity] = []
    if r and not r.problem:
        for run in r.runners:
            if run.job:
                out.append(
                    Activity(
                        lane="runners",
                        title=run.job.job_name or _workflow_file(run.job.workflow) or run.name,
                        repo=_with_workflow(run.job.repo, run.job.workflow if run.job.job_name else None),
                        status="running",
                        started=run.job.started_at,
                        external_url=run.job.job_url or run.job.run_url,
                    )
                )
        for rec in [x for x in r.recent if x.run_id or x.repo][:15]:
            out.append(
                Activity(
                    lane="runners",
                    title=rec.job_name or _workflow_file(rec.workflow) or rec.name,
                    repo=_with_workflow(rec.repo, rec.workflow if rec.job_name else None),
                    status=rec.result or "unknown",
                    started=rec.started_at or rec.queued_at,
                    finished=rec.finished_at,
                    duration_s=rec.duration_s,
                    external_url=rec.run_url,
                )
            )
    for p in items[:20]:
        out.append(
            Activity(
                lane="pipelines",
                title=f"#{p.number} {p.message or ''}".strip(),
                repo=p.repo,
                status=p.status,
                branch=p.source_branch or p.branch,
                commit=p.commit,
                started=p.started or p.created,
                finished=p.finished,
                duration_s=p.duration_s,
                route=f"/pipelines/{p.repo_id}/{p.number}",
                external_url=p.woodpecker_url or p.forge_url,
            )
        )
    epoch = datetime.min.replace(tzinfo=UTC)
    out.sort(key=lambda a: a.started or epoch, reverse=True)
    return out[:20]


async def build_overview(hub: Hub) -> OverviewOut:
    statuses, runners, repos = await asyncio.gather(probe_all(hub), load_runners(hub), list_repos(hub))
    by_key = {s.key: s for s in statuses}

    items: list[PipelineSummary] = []
    queue: QueueOut | None = None
    psummary: PipelinesSummary | None = None
    wp_problem = repos.problem.detail if repos.problem else None
    if not repos.problem:
        feed_res, queue_res = await asyncio.gather(feed(hub), queue_info(hub), return_exceptions=True)
        if isinstance(feed_res, list):
            items = feed_res
        elif isinstance(feed_res, UpstreamError):
            # Feed is a convenience; fall back to each repo's last pipeline.
            items = [r.last_pipeline for r in repos.repos if r.last_pipeline]
        elif isinstance(feed_res, BaseException):
            raise feed_res
        if isinstance(queue_res, QueueOut):
            queue = queue_res
        epoch = datetime.min.replace(tzinfo=UTC)
        items.sort(key=lambda p: p.created or p.started or epoch, reverse=True)
        day_ago = datetime.now(UTC) - timedelta(days=1)
        recent = [p for p in items if (p.created or epoch) >= day_ago]
        psummary = PipelinesSummary(
            repos_active=len(repos.repos),
            running=sum(1 for p in items if p.status == "running"),
            pending=sum(1 for p in items if p.status in ("pending", "blocked")),
            recent_success=sum(1 for p in recent if p.status == "success"),
            recent_failed=sum(1 for p in recent if p.status in ("failure", "error", "killed")),
            recent_total=sum(1 for p in recent if p.status not in ("running", "pending", "blocked")),
        )
        if queue and queue.available:
            psummary.running = max(psummary.running, queue.running)
            psummary.pending = max(psummary.pending, queue.pending + queue.waiting_on_deps)

    lanes = [
        runners_lane(by_key["scaleset"], runners),
        pipelines_lane(by_key["woodpecker"], psummary, queue, items[0] if items else None, wp_problem),
    ]
    # Prefer the fresh snapshots from the data calls over the probe results.
    statuses = [
        runners.upstream if s.key == "scaleset" else (repos.upstream if s.key == "woodpecker" else s) for s in statuses
    ]
    return OverviewOut(
        upstreams=statuses,
        lanes=lanes,
        runners=runners.summary,
        runner_stats=runners.stats,
        pipelines=psummary,
        queue=queue,
        activity=_activity(runners, items),
        generated_at=datetime.now(UTC),
    )
