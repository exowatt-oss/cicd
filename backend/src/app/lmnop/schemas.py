"""The /api/lmnop browser contract (docs/lmnop-contract.md). Fields may be ADDED,
never renamed or removed — the frontend builds against these shapes."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, Field

Kind = Literal["flaky", "failing", "slow", "queue_hog"]
RunStatus = Literal["running", "succeeded", "failed", "partial"]
ScheduleMode = Literal["paused", "every_n_hours", "daily", "weekly"]


class RunSummary(BaseModel):
    id: int
    started_at: datetime
    finished_at: datetime | None = None
    status: RunStatus
    trigger: Literal["cron", "manual"]
    candidates: int = 0
    prs_opened: int = 0
    skipped: int = 0
    model: str | None = None
    cost_usd: float | None = None
    summary: str | None = None
    # additive
    day: date | None = None
    window_days: int | None = None
    slot_at: datetime | None = None  # the schedule slot a scheduled run covers
    requested_by: str | None = None  # who pressed "Run now" (trigger = manual)


class Totals(BaseModel):
    runs: int = 0
    prs_opened: int = 0
    prs_merged: int = 0
    repos_touched: int = 0
    # additive: PRs refresh-prs closed because they were stuck (close_reason set)
    prs_closed_stuck: int = 0


class Today(BaseModel):
    date: date
    prs_opened: int = 0
    repos_with_pr_today: list[str] = Field(default_factory=list)


class GitHubAppState(BaseModel):
    configured: bool
    slug: str


class Summary(BaseModel):
    # LMNOP runs on its own: the LMNOP_ENABLED switch is on and the schedule is not paused.
    enabled: bool
    # The schedule (from the LMNOP tab) as an equivalent cron, UTC; "" when paused.
    schedule: str
    # When a run starts next: the next slot, or the next 15-minute tick when one is due now.
    next_run_at: datetime | None = None
    last_run: RunSummary | None = None
    window_days: int
    totals: Totals
    today: Today
    github_app: GitHubAppState
    # additive: why parts of the page are empty ("database not configured" …)
    problems: list[str] = Field(default_factory=list)
    # additive (run schedule): the same values GET /schedule returns
    schedule_mode: ScheduleMode = "daily"
    schedule_description: str = ""
    switched_off: bool = False  # LMNOP_ENABLED=false: nothing runs, not even "Run now"
    run_requested_at: datetime | None = None
    run_requested_by: str | None = None
    next_tick_at: datetime | None = None
    tick_minutes: int = 15
    # additive (parallel runs): repo workers at once, and each one's time box
    parallel: int = 2
    repo_minutes: int = 25
    run_minutes: int = 45


class Metrics(BaseModel):
    runs: int
    fail_rate: float
    flake_count: int
    p50_duration_s: float | None = None
    p95_duration_s: float | None = None
    queue_wait_p95_s: float | None = None
    ci_minutes: float
    worst_step: str | None = None
    # additive detail
    failures: int | None = None
    infra_failures: int | None = None
    deploy_failures: int | None = None
    branch_runs: int | None = None
    branch_fail_rate: float | None = None
    branch_red_streak: int | None = None
    top_failing_tests: list[str] = Field(default_factory=list)


class SamplePipeline(BaseModel):
    number: int
    status: str
    url: str


class Flake(BaseModel):
    number: int
    reason: str
    detail: str


class Finding(BaseModel):
    repo: str
    kind: Kind
    score: float
    headline: str
    metrics: Metrics
    sample_pipelines: list[SamplePipeline] = Field(default_factory=list)
    eligible_today: bool
    blocked_reason: (
        Literal["pr_opened_today", "open_pr_exists", "reviewed_recently", "closed_stuck_recently"] | None
    ) = None
    # additive
    repo_id: int | None = None
    pain: float | None = None
    flakes: list[Flake] = Field(default_factory=list)


class FindingsOut(BaseModel):
    generated_at: datetime
    window_days: int
    findings: list[Finding]
    # additive
    source: str | None = None
    problem: str | None = None


class Pr(BaseModel):
    repo: str
    number: int | None = None
    url: str | None = None
    title: str
    opened_at: datetime
    day: date
    state: Literal["open", "merged", "closed"]
    kinds: list[str] = Field(default_factory=list)
    run_id: int | None = None
    ci_state: Literal["success", "failure", "pending"] | None = None
    # additive
    branch: str | None = None
    closed_at: datetime | None = None
    # Set when refresh-prs closed it as stuck: conflict | red_ci | stale (docs/lmnop.md rule 6).
    close_reason: Literal["conflict", "red_ci", "stale"] | None = None


class LogLine(BaseModel):
    at: datetime
    msg: str


class RunDetail(RunSummary):
    findings: list[Finding] = Field(default_factory=list)
    prs: list[Pr] = Field(default_factory=list)
    log: list[LogLine] = Field(default_factory=list)


class RunsOut(BaseModel):
    runs: list[RunSummary]


class PrsOut(BaseModel):
    prs: list[Pr]


class Backronym(BaseModel):
    index: int
    text: str
    words: list[str]


# ----------------------------------------------------------------- run schedule


class ScheduleIn(BaseModel):
    """PUT /api/lmnop/schedule. ``weekday``: 0 = Monday … 6 = Sunday. Fields a mode does not
    use keep their value (so switching back restores them)."""

    mode: ScheduleMode
    every_hours: Literal[1, 2, 3, 4, 6, 8, 12] = 6
    hour_utc: int = Field(default=9, ge=0, le=23)
    weekday: int = Field(default=0, ge=0, le=6)


class ScheduleEvent(BaseModel):
    at: datetime
    actor: str
    action: str  # schedule | run_now | cancel_run_now
    detail: dict = Field(default_factory=dict)


class ScheduleOut(BaseModel):
    mode: ScheduleMode
    every_hours: int
    hour_utc: int
    weekday: int
    description: str  # "Every 6 hours" · "Daily at 09:00 UTC" · "Weekly on Mon at 09:00 UTC" · "Paused"
    cron: str  # the equivalent cron (UTC); "" when paused
    enabled: bool  # LMNOP_ENABLED (the hard switch on top of the schedule)
    next_run_at: datetime | None = None
    next_slot_at: datetime | None = None  # the next scheduled slot, ignoring catch-up/requests
    next_tick_at: datetime
    tick_minutes: int
    due: bool = False  # the next tick starts a run
    running_run_id: int | None = None  # a run is in progress (nothing else starts meanwhile)
    run_requested_at: datetime | None = None
    run_requested_by: str | None = None
    updated_by: str | None = None
    updated_at: datetime | None = None
    can_edit: bool = False  # the caller is an LMNOP admin (LMNOP_ADMIN_EMAILS)
    history: list[ScheduleEvent] = Field(default_factory=list)  # newest first
    problem: str | None = None  # why the schedule can't be read/changed (no database …)
