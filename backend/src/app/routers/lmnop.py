"""LMNOP API (docs/lmnop-contract.md): the CI-fixing agent's runs, findings, PR ledger, the
recursive backronym, and its run schedule. Same SSO/Bearer auth as the rest of /api. Reads are
for everyone; the only writes are the schedule and "Run now", for LMNOP admins
(LMNOP_ADMIN_EMAILS). The agent itself writes through the CLI on the CT, never through HTTP."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from app.auth import User as PlatformUser
from app.config import get_settings
from app.deps import get_current_user
from app.lmnop import backronyms, service
from app.lmnop.schemas import (
    Backronym,
    FindingsOut,
    PrsOut,
    RunDetail,
    RunsOut,
    ScheduleIn,
    ScheduleOut,
    Summary,
)

router = APIRouter(prefix="/lmnop", dependencies=[Depends(get_current_user)], tags=["lmnop"])

User = Annotated[PlatformUser, Depends(get_current_user)]


@router.get("/summary", response_model=Summary)
async def get_summary() -> Summary:
    return await run_in_threadpool(service.summary, get_settings())


@router.get("/runs", response_model=RunsOut)
async def get_runs(limit: Annotated[int, Query(ge=1, le=200)] = 30) -> RunsOut:
    return await run_in_threadpool(service.runs, get_settings(), limit)


@router.get("/runs/{run_id}", response_model=RunDetail)
async def get_run(run_id: int) -> RunDetail:
    out = await run_in_threadpool(service.run_detail, get_settings(), run_id)
    if out is None:
        raise HTTPException(status_code=404, detail=f"run {run_id} not found")
    return out


@router.get("/findings", response_model=FindingsOut)
async def get_findings(window_days: Annotated[int, Query(ge=1, le=30)] = 7) -> FindingsOut:
    return await run_in_threadpool(service.findings, get_settings(), window_days)


@router.get("/prs", response_model=PrsOut)
async def get_prs(limit: Annotated[int, Query(ge=1, le=500)] = 100) -> PrsOut:
    return await run_in_threadpool(service.prs, get_settings(), limit)


@router.get("/backronym", response_model=Backronym)
async def get_backronym(not_: Annotated[int | None, Query(alias="not")] = None) -> Backronym:
    return Backronym(**backronyms.pick(not_))


# ----------------------------------------------------------------- run schedule


async def _schedule_call(fn, *args) -> ScheduleOut:
    try:
        return await run_in_threadpool(fn, get_settings(), *args)
    except service.ScheduleError as e:
        raise HTTPException(status_code=e.status, detail=e.message) from None


@router.get("/schedule", response_model=ScheduleOut)
async def get_schedule(user: User) -> ScheduleOut:
    """The schedule, its next run, a pending "Run now", recent changes, and ``can_edit``."""
    return await _schedule_call(service.get_schedule, user)


@router.put("/schedule", response_model=ScheduleOut, responses={403: {"description": "not an LMNOP admin"}})
async def put_schedule(body: ScheduleIn, user: User) -> ScheduleOut:
    """Replace the schedule (LMNOP admins; audited). Takes effect from its next slot."""
    return await _schedule_call(service.set_schedule, user, body)


@router.post(
    "/run-now",
    response_model=ScheduleOut,
    responses={403: {"description": "not an LMNOP admin"}, 409: {"description": "a run is in progress / switched off"}},
)
async def post_run_now(user: User) -> ScheduleOut:
    """Ask for a run at the next 15-minute tick (LMNOP admins; audited). Idempotent."""
    return await _schedule_call(service.run_now, user)


@router.delete("/run-now", response_model=ScheduleOut, responses={403: {"description": "not an LMNOP admin"}})
async def delete_run_now(user: User) -> ScheduleOut:
    """Withdraw a pending "Run now" before the tick picks it up (LMNOP admins; audited)."""
    return await _schedule_call(service.cancel_run_now, user)
