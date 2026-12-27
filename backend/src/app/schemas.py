"""Response models. These are the browser-facing contract — never upstream
passthrough — so nothing secret (agent tokens, PATs) can leak by accident."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class UpstreamStatus(BaseModel):
    key: str
    label: str
    state: Literal["connected", "error", "unconfigured", "demo"]
    detail: str | None = None
    latency_ms: int | None = None
    checked_at: datetime
    env_hint: list[str] = Field(default_factory=list)


class Problem(BaseModel):
    upstream: str
    reason: str
    detail: str


class User(BaseModel):
    email: str
    name: str | None = None
    picture: str | None = None


# ----------------------------------------------------------------- runners


class RunnerJob(BaseModel):
    repo: str | None = None
    workflow: str | None = None
    job_name: str | None = None
    run_id: int | None = None
    job_id: int | None = None
    started_at: datetime | None = None
    run_url: str | None = None
    job_url: str | None = None


class Runner(BaseModel):
    name: str
    vmid: int | None = None
    node: str | None = None
    state: str
    job: RunnerJob | None = None
    created_at: datetime | None = None
    online_at: datetime | None = None
    age_s: float | None = None
    time_to_online_s: float | None = None
    reason: str | None = None


class RecentRun(BaseModel):
    name: str
    vmid: int | None = None
    repo: str | None = None
    workflow: str | None = None
    job_name: str | None = None
    run_id: int | None = None
    result: str | None = None
    delete_reason: str | None = None
    created_at: datetime | None = None
    deleted_at: datetime | None = None
    queued_at: datetime | None = None
    online_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    time_to_online_s: float | None = None
    queue_wait_s: float | None = None
    duration_s: float | None = None
    run_url: str | None = None


class ScaleSetInfo(BaseModel):
    name: str | None = None
    id: int | str | None = None
    group: str | None = None


class RunnerStats(BaseModel):
    total_available_jobs: int = 0
    total_assigned_jobs: int = 0
    total_running_jobs: int = 0


class RunnersSummary(BaseModel):
    counts: dict[str, int]
    desired: int | None = None
    capacity_max: int | None = None
    in_use: int = 0
    tto_p50_s: float | None = None
    tto_p95_s: float | None = None
    tto_samples: int = 0
    recent_success: int = 0
    recent_failed: int = 0
    recent_total: int = 0
    updated_at: datetime | None = None
    stale_s: float | None = None
    session_up: bool | None = None
    last_poll_ok: datetime | None = None
    version: str | None = None


class MetricSample(BaseModel):
    name: str
    labels: dict[str, str] = Field(default_factory=dict)
    value: float


class RunnersOut(BaseModel):
    upstream: UpstreamStatus
    problem: Problem | None = None
    scale_set: ScaleSetInfo | None = None
    summary: RunnersSummary | None = None
    stats: RunnerStats | None = None
    runners: list[Runner] = Field(default_factory=list)
    recent: list[RecentRun] = Field(default_factory=list)
    metrics: list[MetricSample] = Field(default_factory=list)
    metrics_problem: Problem | None = None


# ----------------------------------------------------------------- pipelines


class PipelineSummary(BaseModel):
    repo_id: int
    repo: str
    number: int
    status: str
    event: str | None = None
    # Target branch for pull requests (Woodpecker's `branch`), else the pushed branch.
    branch: str | None = None
    ref: str | None = None
    # Pull-request pipelines only: PR number and the head (source) branch.
    pr_number: int | None = None
    source_branch: str | None = None
    commit: str | None = None
    message: str | None = None
    author: str | None = None
    author_avatar: str | None = None
    created: datetime | None = None
    started: datetime | None = None
    finished: datetime | None = None
    duration_s: float | None = None
    forge_url: str | None = None
    commit_url: str | None = None
    woodpecker_url: str | None = None
    # What the run is (app.services.runkind): how it started and what it did.
    trigger: str | None = None  # webhook | watcher | reconcile | manual | cron | deployment
    kind: str | None = None  # first_deploy | deploy | watcher | reconcile | manual | cron | pr | push | tag
    # From the analytics collector once the run finished (None until then / without a DB).
    deploy_outcome: str | None = None  # deployed | skipped | off | failed | unknown
    ci_state: str | None = None  # cold | warm | cached | ran
    queue_s: float | None = None
    ci_s: float | None = None
    deploy_s: float | None = None


class RepoSummary(BaseModel):
    id: int
    full_name: str
    owner: str | None = None
    name: str | None = None
    forge_url: str | None = None
    active: bool = True
    last_pipeline: PipelineSummary | None = None
    # Failsafe lane: where this repo deploys and which GitHub workflow the watcher guards.
    target: str | None = None
    deploy_workflows: list[str] = Field(default_factory=list)
    watched: bool = False


class Step(BaseModel):
    id: int
    pid: int | None = None
    ppid: int | None = None
    name: str
    state: str
    type: str | None = None
    exit_code: int | None = None
    error: str | None = None
    started: datetime | None = None
    finished: datetime | None = None
    duration_s: float | None = None


class Workflow(BaseModel):
    id: int
    pid: int | None = None
    name: str
    state: str
    error: str | None = None
    started: datetime | None = None
    finished: datetime | None = None
    duration_s: float | None = None
    agent_id: int | None = None
    steps: list[Step] = Field(default_factory=list)


class PipelineDetail(PipelineSummary):
    workflows: list[Workflow] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class ReposOut(BaseModel):
    upstream: UpstreamStatus
    problem: Problem | None = None
    repos: list[RepoSummary] = Field(default_factory=list)


class PipelinesOut(BaseModel):
    upstream: UpstreamStatus
    problem: Problem | None = None
    repo: RepoSummary | None = None
    pipelines: list[PipelineSummary] = Field(default_factory=list)
    page: int = 1
    has_more: bool = False


class PipelineOut(BaseModel):
    upstream: UpstreamStatus
    problem: Problem | None = None
    repo: RepoSummary | None = None
    pipeline: PipelineDetail | None = None


class LogLine(BaseModel):
    line: int
    time: int | None = None
    text: str
    type: int | None = None


class StepLogsOut(BaseModel):
    problem: Problem | None = None
    lines: list[LogLine] = Field(default_factory=list)
    truncated: bool = False


class QueueOut(BaseModel):
    available: bool
    pending: int = 0
    waiting_on_deps: int = 0
    running: int = 0
    workers: int = 0
    paused: bool = False
    agents_online: int | None = None
    agents_total: int | None = None


# ----------------------------------------------------------------- traces


class TraceSummary(BaseModel):
    trace_id: str
    root_name: str | None = None
    service: str | None = None
    # `woodpecker.pipeline` resource attribute, when the producer stamped one.
    pipeline: str | None = None
    start: datetime | None = None
    duration_ms: float | None = None
    span_count: int | None = None


class SpanEvent(BaseModel):
    name: str
    offset_ms: float
    attributes: dict[str, str] = Field(default_factory=dict)


class Span(BaseModel):
    span_id: str
    parent_id: str | None = None
    name: str
    # Dagger call arguments decoded from `dagger.io/dag.call` (`["npm", "ci"]`).
    call: str | None = None
    service: str | None = None
    offset_ms: float
    duration_ms: float
    status: Literal["ok", "error", "unset"] = "unset"
    status_message: str | None = None
    cached: bool = False
    internal: bool = False
    passthrough: bool = False
    encapsulate: bool = False
    encapsulated: bool = False
    canceled: bool = False
    message: str | None = None
    attributes: dict[str, str] = Field(default_factory=dict)
    events: list[SpanEvent] = Field(default_factory=list)


class Trace(BaseModel):
    trace_id: str
    start: datetime
    duration_ms: float
    services: list[str] = Field(default_factory=list)
    resource: dict[str, str] = Field(default_factory=dict)
    spans: list[Span] = Field(default_factory=list)
    truncated: bool = False


class TraceSearchOut(BaseModel):
    upstream: UpstreamStatus
    problem: Problem | None = None
    query: str | None = None
    traces: list[TraceSummary] = Field(default_factory=list)


class TraceOut(BaseModel):
    upstream: UpstreamStatus
    problem: Problem | None = None
    trace: Trace | None = None


class SpanLog(BaseModel):
    span_id: str | None = None
    offset_ms: float | None = None
    stream: str | None = None
    text: str


class TraceLogsOut(BaseModel):
    upstream: UpstreamStatus
    problem: Problem | None = None
    logs: list[SpanLog] = Field(default_factory=list)
    truncated: bool = False


# ----------------------------------------------------------------- overview


class LaneHealth(BaseModel):
    key: Literal["runners", "pipelines"]
    state: Literal["healthy", "busy", "degraded", "down", "unconfigured"]
    headline: str
    detail: str | None = None


class Activity(BaseModel):
    lane: Literal["runners", "pipelines"]
    title: str
    repo: str | None = None
    status: str
    branch: str | None = None
    commit: str | None = None
    started: datetime | None = None
    finished: datetime | None = None
    duration_s: float | None = None
    route: str | None = None
    external_url: str | None = None


class PipelinesSummary(BaseModel):
    repos_active: int = 0
    running: int = 0
    pending: int = 0
    recent_success: int = 0
    recent_failed: int = 0
    recent_total: int = 0


class OverviewOut(BaseModel):
    upstreams: list[UpstreamStatus]
    lanes: list[LaneHealth]
    runners: RunnersSummary | None = None
    runner_stats: RunnerStats | None = None
    pipelines: PipelinesSummary | None = None
    queue: QueueOut | None = None
    activity: list[Activity] = Field(default_factory=list)
    generated_at: datetime


# ----------------------------------------------------------------- webhook health


class WebhookReconciler(BaseModel):
    role: str  # primary | secondary
    host: str
    alive: bool
    last_tick_at: datetime | None = None
    last_success_at: datetime | None = None
    github_ok: bool = False
    woodpecker_ok: bool = False
    standby: bool = False  # secondary waiting behind a live primary
    repos: int = 0


class WebhookRepoFailures(BaseModel):
    repo: str
    failed_24h: int
    deliveries_24h: int


class WebhookHealthOut(BaseModel):
    state: Literal["ok", "degraded", "down", "unknown", "unconfigured"]
    detail: str | None = None
    last_delivery_at: datetime | None = None
    deliveries_24h: int = 0
    failed_24h: int = 0
    redelivered_24h: int = 0
    reconciled_24h: int = 0
    missing_now: int = 0
    oldest_missing_s: int = 0
    reconcilers: list[WebhookReconciler] = Field(default_factory=list)
    failing_repos: list[WebhookRepoFailures] = Field(default_factory=list)


# ----------------------------------------------------------------- engines (Now page)


class EngineAgentOut(BaseModel):
    id: int
    name: str
    capacity: int = 0
    running: int = 0
    online: bool = False
    # Woodpecker "no_schedule": connected but taking no new work.
    paused: bool = False
    last_contact: datetime | None = None


class EngineTodayOut(BaseModel):
    pipelines: int = 0
    failed: int = 0
    # Busy slot minutes: every workflow's run time summed (parallel workflows each count).
    minutes: float = 0.0
    # Pipeline wall minutes: first workflow start to last workflow end, per pipeline.
    wall_minutes: float = 0.0
    # Workflows still running past engines.OPEN_WORKFLOW_MAX_S (capped there, not to now).
    hung: int = 0


class EngineHostOut(BaseModel):
    key: str
    label: str
    host: str
    nodename: str | None = None
    # False: the engine is known only from its Woodpecker agents (no node_exporter address).
    metrics: bool = True
    reachable: bool = False
    problem: str | None = None
    engine_active: bool | None = None
    engine_uptime_s: float | None = None
    # From the engine's textfile metrics, where the VM exports them.
    sessions: int | None = None
    execs: int | None = None
    engine_mem: float | None = None
    engine_mem_max: float | None = None
    oom_kills: int | None = None
    # Every kernel OOM kill on the VM (CI containers, engine, agents...) in the last 24 h / 7 d,
    # and the last one's unix time; None where the VM does not export them.
    vm_oom_kills_24h: int | None = None
    vm_oom_kills_7d: int | None = None
    last_oom_kill: float | None = None
    cache_entries: int | None = None
    agent_units: int | None = None
    cpu_pct: float | None = None
    iowait_pct: float | None = None
    ncpu: int | None = None
    load1: float | None = None
    mem_used: float | None = None
    mem_total: float | None = None
    disk_used: float | None = None
    disk_total: float | None = None
    # Engine cache size (exported metric, or its own mount's usage) and that mount's size.
    cache_bytes: float | None = None
    cache_total: float | None = None
    uptime_s: float | None = None
    agents: list[EngineAgentOut] = Field(default_factory=list)
    # Slots of this engine's online agents, and workflows running on them.
    slots: int = 0
    running: int = 0
    today: EngineTodayOut = Field(default_factory=EngineTodayOut)


class EngineQueueOut(BaseModel):
    available: bool = False
    pending: int = 0
    waiting_on_deps: int = 0
    running: int = 0
    idle_workers: int = 0
    capacity: int = 0
    paused: bool = False


class EnginesOut(BaseModel):
    generated_at: datetime
    since: datetime
    # ENGINE_HOSTS | ENGINE_NODE_EXPORTER_URL | default | demo
    source: str
    engines: list[EngineHostOut] = Field(default_factory=list)
    unassigned_agents: list[EngineAgentOut] = Field(default_factory=list)
    queue: EngineQueueOut = Field(default_factory=EngineQueueOut)
    today: EngineTodayOut = Field(default_factory=EngineTodayOut)
    problems: list[str] = Field(default_factory=list)


# ----------------------------------------------------------------- PR reviewer


class PrrOrg(BaseModel):
    org: str
    installation_id: int | None = None
    repos_covered: int | None = None
    cutoff: datetime | None = None


class PrrActive(BaseModel):
    """A review running now (started_at) or queued behind the wait/slots (ready_at)."""

    repo: str
    pr: int
    pr_url: str | None = None
    kind: str | None = None
    started_at: datetime | None = None
    ready_at: datetime | None = None


class PrrPoller(BaseModel):
    state: str = "unknown"
    last_poll_at: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None
    running: list[PrrActive] = Field(default_factory=list)
    queued: list[PrrActive] = Field(default_factory=list)


class PrrBudget(BaseModel):
    monthly_cap_usd: float | None = None
    spend_usd: float | None = None
    window_reset_at: datetime | None = None
    guard: str = "ok"


class PrrSkip(BaseModel):
    reason: str
    count: int


class PrrTotals(BaseModel):
    reviews_posted: int = 0
    billed_reviews: int = 0
    cost_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cached: int = 0
    inline_comments: int = 0
    skipped_total: int = 0
    # Sorted by count, largest first; zero counts kept so every reason is listed.
    skipped: list[PrrSkip] = Field(default_factory=list)


class PrrDay(BaseModel):
    date: str
    reviews: int = 0
    cost_usd: float = 0.0
    skipped: int = 0


class PrrRepo(BaseModel):
    repo: str
    url: str | None = None
    reviews: int = 0
    cost_usd: float = 0.0
    last_review_at: datetime | None = None


class PrrEngine(BaseModel):
    """The review engine the reviewer runs (Wingman v2 `v2_a57`, or legacy `sol_prod`)."""

    name: str
    label: str | None = None
    router: str | None = None
    router_status: str | None = None  # active | fallback_sol_lanes | disabled
    models: list[str] = Field(default_factory=list)
    kv_stagger_s: float | None = None
    graft_load_ms: float | None = None  # Graft ONNX session compile/load time; None when not loaded


class PrrRoutingTiers(BaseModel):
    """Reviews per Graft lane: T0 fast (Terra), T1 balanced (Sol), T2 parallel squad (Sol + Luna)."""

    T0: int = 0
    T1: int = 0
    T2: int = 0


class PrrRoutingSummary(BaseModel):
    """How the window's Wingman v2 reviews were routed (absent from reviewers before route telemetry)."""

    classified_reviews: int = 0
    graft_classified: int = 0
    fallback_reviews: int = 0
    tiers: PrrRoutingTiers = Field(default_factory=PrrRoutingTiers)
    # Graft CPU time per review; None when no review was scored by Graft.
    graft_cpu_ms_p50: float | None = None
    graft_cpu_ms_p95: float | None = None
    graft_cpu_ms_avg: float | None = None
    total_hunks: int = 0


class PrrModelBreakdown(BaseModel):
    model: str
    calls: int = 0
    cost_usd: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    tokens_cached: int = 0


class PrrDerived(BaseModel):
    """Figures the page shows that the reviewer does not send directly."""

    cost_per_review: float | None = None  # mean over billed reviews
    cost_per_review_p50: float | None = None  # from the reviews feed (see p50_sample)
    latency_p50_s: float | None = None
    wait_p50_s: float | None = None
    p50_sample: int = 0  # posted reviews the p50s are drawn from
    p50_complete: bool = True  # False when the window holds more reviews than were read
    run_rate_days: float | None = None  # days of the window the reviewer was live
    projected_monthly_usd: float | None = None
    copilot_usd_per_review: float | None = None
    copilot_estimate_usd: float | None = None
    saving_usd: float | None = None  # copilot estimate - actual cost (negative = costs more)
    comments_per_review: float | None = None
    cache_hit_pct: float | None = None  # cached share of input tokens, percent


class PrReviewerSummaryOut(BaseModel):
    upstream: UpstreamStatus
    problem: Problem | None = None
    # True when the reviewer is unreachable and this is the last good answer.
    stale: bool = False
    fetched_at: datetime | None = None
    days: int
    generated_at: datetime | None = None
    version: str | None = None
    model: str | None = None
    effort: str | None = None
    orgs: list[PrrOrg] = Field(default_factory=list)
    poller: PrrPoller | None = None
    budget: PrrBudget | None = None
    totals: PrrTotals | None = None
    daily: list[PrrDay] = Field(default_factory=list)
    by_repo: list[PrrRepo] = Field(default_factory=list)
    engine: PrrEngine | None = None
    by_model: list[PrrModelBreakdown] = Field(default_factory=list)
    routing: PrrRoutingSummary | None = None
    derived: PrrDerived | None = None


class PrrFindings(BaseModel):
    critical: int = 0
    major: int = 0
    minor: int = 0
    suggestions: int = 0


class PrrReviewRoute(BaseModel):
    """One review's Graft routing decision (rolled up across its chunks)."""

    tier: str  # T0 | T1 | T2
    source: str | None = None  # graft_v2 | fallback_no_hunks | fallback_unavailable | fallback_error
    p_chunk: float | None = None  # Graft's score; None on a fallback
    hunks: int | None = None
    cpu_ms: float | None = None
    workers: int | None = None
    models: list[str] = Field(default_factory=list)


class PrrReview(BaseModel):
    id: str
    repo: str
    pr: int
    pr_title: str | None = None
    pr_url: str | None = None
    author: str | None = None
    kind: str | None = None
    head_sha: str | None = None
    ready_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    wait_s: float | None = None
    latency_s: float | None = None
    cost_usd: float | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_cached: int | None = None
    findings: PrrFindings | None = None
    status: str = "unknown"
    skip_reason: str | None = None
    review_url: str | None = None
    engine: str | None = None  # v2_a57 | sol_prod; None from reviewers that predate it
    route: PrrReviewRoute | None = None


class PrReviewerReviewsOut(BaseModel):
    upstream: UpstreamStatus
    problem: Problem | None = None
    stale: bool = False
    reviews: list[PrrReview] = Field(default_factory=list)
    next_before: str | None = None
