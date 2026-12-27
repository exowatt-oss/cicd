"""PR Reviewer page: the self-hosted AI PR reviewer's stats, read server-side."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query

from app.deps import get_current_user, get_hub
from app.schemas import PrReviewerReviewsOut, PrReviewerSummaryOut
from app.services import pr_reviewer
from app.upstreams.hub import Hub

router = APIRouter(prefix="/pr-reviewer", dependencies=[Depends(get_current_user)], tags=["pr-reviewer"])
HubDep = Annotated[Hub, Depends(get_hub)]


@router.get("/summary", response_model=PrReviewerSummaryOut)
async def get_summary(
    hub: HubDep,
    days: Annotated[int, Query(ge=1, le=90, description="Window in days")] = 30,
) -> PrReviewerSummaryOut:
    return await pr_reviewer.summary(hub, days)


@router.get("/reviews", response_model=PrReviewerReviewsOut)
async def get_reviews(
    hub: HubDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before: Annotated[str | None, Query(max_length=64, pattern=r"^[0-9A-Za-z:.+\-]+$")] = None,
    repo: Annotated[str | None, Query(max_length=200, pattern=r"^[A-Za-z0-9._\-]+/[A-Za-z0-9._\-]+$")] = None,
    status: Annotated[Literal["posted", "skipped", "failed"] | None, Query()] = None,
) -> PrReviewerReviewsOut:
    return await pr_reviewer.reviews(hub, limit=limit, before=before, repo=repo, status=status)
