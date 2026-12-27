"""pve-scaleset controller adapter (contract: reports/ci-failsafe-2026-10-05/CONTRACT.md).

`GET /api/state` → runners, recent runs, GitHub job stats.
`GET /metrics`   → Prometheus samples (optional; failure here never hides state).
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from app.schemas import (
    MetricSample,
    RecentRun,
    Runner,
    RunnerJob,
    RunnersOut,
    RunnersSummary,
    RunnerStats,
    ScaleSetInfo,
    UpstreamStatus,
)
from app.services.status import problem, snapshot
from app.upstreams.base import UpstreamError
from app.upstreams.hub import Hub
from app.util import as_int, histogram_quantile, parse_prometheus, parse_time, quantile, seconds_between

RUNNER_STATES = ("provisioning", "idle", "busy", "deleting")
OK_RESULTS = {"success", "succeeded"}
FAIL_RESULTS = {"failure", "failed"}
_METRIC_PREFIXES = ("pvescaleset_", "gh_")


def _g(d: dict[str, Any] | None, *keys: str) -> Any:
    """First present key — tolerate camelCase and snake_case producers."""
    if not isinstance(d, dict):
        return None
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return None


def github_run_url(github: str, repo: str | None, run_id: int | None, job_id: int | None = None) -> str | None:
    if not repo or "/" not in repo or not run_id:
        return None
    url = f"{github}/{repo}/actions/runs/{run_id}"
    return f"{url}/job/{job_id}" if job_id else url


def parse_state(raw: dict[str, Any], github: str, upstream: UpstreamStatus, now: datetime | None = None) -> RunnersOut:
    now = now or datetime.now(UTC)
    ss = _g(raw, "scaleSet", "scale_set") or {}
    stats_raw = _g(raw, "stats") or {}
    cap = _g(raw, "capacity") or {}
    session = _g(raw, "session") or {}

    runners: list[Runner] = []
    for r in _g(raw, "runners") or []:
        job_raw = _g(r, "job")
        job = None
        if isinstance(job_raw, dict):
            repo = _g(job_raw, "repo")
            run_id = as_int(_g(job_raw, "runId", "run_id"))
            job_id = as_int(_g(job_raw, "jobId", "job_id"))
            job = RunnerJob(
                repo=repo or None,
                workflow=_g(job_raw, "workflow") or None,
                job_name=_g(job_raw, "jobName", "job_name") or None,
                run_id=run_id,
                job_id=job_id,
                started_at=parse_time(_g(job_raw, "startedAt", "started_at")),
                run_url=github_run_url(github, repo, run_id),
                job_url=github_run_url(github, repo, run_id, job_id),
            )
        created = parse_time(_g(r, "createdAt", "created_at"))
        online = parse_time(_g(r, "onlineAt", "online_at"))
        runners.append(
            Runner(
                name=str(_g(r, "name") or "?"),
                vmid=as_int(_g(r, "vmid")),
                node=_g(r, "node"),
                state=str(_g(r, "state") or "unknown").lower(),
                job=job,
                created_at=created,
                online_at=online,
                age_s=seconds_between(created, now),
                time_to_online_s=seconds_between(created, online),
                reason=_g(r, "reason") or None,
            )
        )
    order = {s: i for i, s in enumerate(("busy", "idle", "provisioning", "deleting"))}
    runners.sort(key=lambda r: (order.get(r.state, 9), r.vmid or 0))

    recent: list[RecentRun] = []
    for e in _g(raw, "recent") or []:
        queued = parse_time(_g(e, "queuedAt", "queued_at"))
        created = parse_time(_g(e, "createdAt", "created_at"))
        online = parse_time(_g(e, "onlineAt", "online_at"))
        started = parse_time(_g(e, "startedAt", "started_at"))
        finished = parse_time(_g(e, "finishedAt", "finished_at"))
        deleted = parse_time(_g(e, "deletedAt", "deleted_at"))
        repo = _g(e, "repo") or None
        run_id = as_int(_g(e, "runId", "run_id")) or None
        # The controller reports reserve → online; older producers only give timestamps.
        tto = _g(e, "timeToOnlineSeconds", "time_to_online_seconds")
        tto_s = (
            float(tto)
            if isinstance(tto, (int, float))
            else (seconds_between(created, online) if created else seconds_between(queued, online))
        )
        recent.append(
            RecentRun(
                name=str(_g(e, "name") or "?"),
                vmid=as_int(_g(e, "vmid")),
                repo=repo,
                workflow=_g(e, "workflow") or None,
                job_name=_g(e, "jobName", "job_name") or None,
                run_id=run_id,
                result=(str(_g(e, "result")).lower() if _g(e, "result") else None),
                delete_reason=_g(e, "deleteReason", "delete_reason") or None,
                created_at=created,
                deleted_at=deleted,
                queued_at=queued,
                online_at=online,
                started_at=started,
                finished_at=finished,
                time_to_online_s=tto_s,
                queue_wait_s=seconds_between(queued, started),
                duration_s=seconds_between(started, finished),
                run_url=github_run_url(github, repo, run_id),
            )
        )
    epoch = datetime.min.replace(tzinfo=UTC)
    recent.sort(
        key=lambda r: r.finished_at or r.deleted_at or r.started_at or r.created_at or r.queued_at or epoch,
        reverse=True,
    )

    counts = {s: 0 for s in RUNNER_STATES}
    for r in runners:
        counts[r.state] = counts.get(r.state, 0) + 1
    tto = [r.time_to_online_s for r in recent if r.time_to_online_s is not None]
    finished_runs = [r for r in recent if r.result in OK_RESULTS | FAIL_RESULTS | {"canceled", "cancelled"}]
    updated = parse_time(_g(raw, "updatedAt", "updated_at"))

    summary = RunnersSummary(
        counts=counts,
        desired=as_int(_g(raw, "desired")),
        capacity_max=as_int(_g(cap, "max")),
        in_use=counts.get("provisioning", 0) + counts.get("idle", 0) + counts.get("busy", 0),
        tto_p50_s=quantile(tto, 0.5),
        tto_p95_s=quantile(tto, 0.95),
        tto_samples=len(tto),
        recent_success=sum(1 for r in finished_runs if r.result in OK_RESULTS),
        recent_failed=sum(1 for r in finished_runs if r.result in FAIL_RESULTS),
        recent_total=len(finished_runs),
        updated_at=updated,
        stale_s=seconds_between(updated, now),
        session_up=(session.get("up") if isinstance(session.get("up"), bool) else None),
        last_poll_ok=parse_time(_g(session, "lastPollOk", "last_poll_ok")),
        version=_g(raw, "version"),
    )
    return RunnersOut(
        upstream=upstream,
        scale_set=ScaleSetInfo(name=_g(ss, "name"), id=_g(ss, "id"), group=_g(ss, "group")),
        summary=summary,
        stats=RunnerStats(
            total_available_jobs=as_int(_g(stats_raw, "totalAvailableJobs", "total_available_jobs")) or 0,
            total_assigned_jobs=as_int(_g(stats_raw, "totalAssignedJobs", "total_assigned_jobs")) or 0,
            total_running_jobs=as_int(_g(stats_raw, "totalRunningJobs", "total_running_jobs")) or 0,
        ),
        runners=runners,
        recent=recent[:50],
    )


def parse_metrics(text: str) -> tuple[list[MetricSample], dict[str, list[tuple[float, float]]]]:
    """Keep controller-relevant samples; return histogram buckets separately."""
    samples: list[MetricSample] = []
    buckets: dict[str, list[tuple[float, float]]] = {}
    for name, labels, value in parse_prometheus(text):
        if not name.startswith(_METRIC_PREFIXES):
            continue
        if name.endswith("_bucket") and "le" in labels:
            le = labels["le"]
            buckets.setdefault(name[: -len("_bucket")], []).append(
                (float("inf") if le in ("+Inf", "Inf") else float(le), value)
            )
            continue
        samples.append(MetricSample(name=name, labels=labels, value=value))
    return samples, buckets


async def load_runners(hub: Hub) -> RunnersOut:
    up = hub.scaleset
    state_res, metrics_res = await asyncio.gather(
        up.get_json("/api/state"), up.get_text("/metrics", ttl=10), return_exceptions=True
    )
    if isinstance(state_res, UpstreamError):
        return RunnersOut(upstream=snapshot(up, detail=state_res.detail), problem=problem(state_res))
    if isinstance(state_res, BaseException):
        raise state_res

    out = parse_state(state_res if isinstance(state_res, dict) else {}, hub.settings.github_url, snapshot(up))
    if isinstance(metrics_res, UpstreamError):
        out.metrics_problem = problem(metrics_res)
    elif isinstance(metrics_res, str):
        samples, buckets = parse_metrics(metrics_res)
        out.metrics = samples
        hist = buckets.get("pvescaleset_time_to_online_seconds")
        if out.summary and out.summary.tto_samples == 0 and hist:
            out.summary.tto_p50_s = histogram_quantile(0.5, hist)
            out.summary.tto_p95_s = histogram_quantile(0.95, hist)
    return out
