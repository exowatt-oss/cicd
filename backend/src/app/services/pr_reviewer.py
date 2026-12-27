"""PR reviewer stats for the PR Reviewer page.

The self-hosted AI PR reviewer (gh-pr-reviewer.apps.exowatt.com) exposes a small stats API:

- ``GET /api/v1/stats/summary?days=N`` (1..90): poller, budget, totals, daily, per repo.
- ``GET /api/v1/stats/reviews?limit=&before=&repo=``: the review feed, newest first,
  paginated by ``before`` (an ISO time; ``next_before`` in the answer).

Both are read server-side with ``PR_REVIEWER_STATS_TOKEN`` (the browser never sees it),
cached ~45 s by :class:`~app.upstreams.base.Upstream`, and mapped field by field into
``schemas.py`` models. When the reviewer is unreachable the page keeps the last good
answer for an hour, marked stale, and otherwise says plainly that the API is unavailable.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel

from app.schemas import (
    Problem,
    PrrActive,
    PrrBudget,
    PrrDay,
    PrrDerived,
    PrrEngine,
    PrReviewerReviewsOut,
    PrReviewerSummaryOut,
    PrrFindings,
    PrrModelBreakdown,
    PrrOrg,
    PrrPoller,
    PrrRepo,
    PrrReview,
    PrrReviewRoute,
    PrrRoutingSummary,
    PrrRoutingTiers,
    PrrSkip,
    PrrTotals,
    UpstreamStatus,
)
from app.services.status import snapshot
from app.upstreams.base import Upstream, UpstreamError
from app.upstreams.hub import Hub
from app.util import as_int, parse_time, quantile

SUMMARY_PATH = "/api/v1/stats/summary"
REVIEWS_PATH = "/api/v1/stats/reviews"

# The reviewer's skip reasons, in the contract's order; unknown ones are listed too.
SKIP_REASONS = (
    "draft",
    "bot",
    "lockfile_only",
    "merged_during_wait",
    "closed",
    "opted_out",
    "daily_cap",
    "too_large",
    "unchanged_diff",
)
STATUSES = ("posted", "skipped", "failed")
# Graft lanes: T0 fast (Terra), T1 balanced (Sol), T2 parallel squad (Sol workers + Luna).
TIERS = ("T0", "T1", "T2")

# p50s come from the feed: read at most this many pages of 100 per window.
P50_PAGES = 5
FEED_PAGE = 100
# A status-filtered feed page reads at most this many upstream pages to fill itself.
FILTER_PAGES = 4
# Keep serving the last good answer this long while the reviewer is down.
STALE_MAX_S = 3600.0

_last_good: dict[tuple[str, str], tuple[float, BaseModel]] = {}


def reset_cache() -> None:
    """Forget remembered answers (tests)."""
    _last_good.clear()


# ----------------------------------------------------------------- small parsers


def _s(v: Any, limit: int = 300) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s[:limit] if s else None


def _f(v: Any) -> float | None:
    try:
        if v is None or v == "" or isinstance(v, bool):
            return None
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _nn(v: Any) -> int | None:
    """A non-negative int, or None when missing or garbage (bools and infinities included)."""
    if isinstance(v, bool):
        return None
    try:
        i = as_int(v)
    except OverflowError:
        return None
    return i if i is not None and i >= 0 else None


def _n(v: Any) -> int:
    return _nn(v) or 0


def _fnn(v: Any) -> float | None:
    """A non-negative float, or None when missing or garbage."""
    x = _f(v)
    return x if x is not None and x >= 0 else None


def _url(v: Any) -> str | None:
    """Only http(s) links reach the browser (never javascript: or data:)."""
    s = _s(v, 2000)
    return s if s and s.lower().startswith(("https://", "http://")) else None


def _dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _list(v: Any) -> list[Any]:
    return v if isinstance(v, list) else []


def _pr_url(github_url: str, repo: str, pr: int) -> str:
    return f"{github_url}/{repo}/pull/{pr}"


# ----------------------------------------------------------------- mapping


def _active(raw: Any, github_url: str) -> PrrActive | None:
    r = _dict(raw)
    repo, pr = _s(r.get("repo")), as_int(r.get("pr"))
    if not repo or pr is None:
        return None
    return PrrActive(
        repo=repo,
        pr=pr,
        pr_url=_url(r.get("pr_url")) or _pr_url(github_url, repo, pr),
        kind=_s(r.get("kind"), 40),
        started_at=parse_time(r.get("started_at")),
        ready_at=parse_time(r.get("ready_at")),
    )


def _engine(raw: Any) -> PrrEngine | None:
    e = _dict(raw)
    name = _s(e.get("name"), 40)
    if not name:
        return None
    models = [m for m in (_s(x, 40) for x in _list(e.get("models"))) if m][:8]
    stagger = _f(e.get("kv_stagger_s"))
    return PrrEngine(
        name=name,
        label=_s(e.get("label"), 80),
        router=_s(e.get("router"), 80),
        router_status=_s(e.get("router_status"), 40),
        models=models,
        kv_stagger_s=stagger if stagger is not None and stagger >= 0 else None,
        graft_load_ms=_fnn(e.get("graft_load_ms")),
    )


def _tier(v: Any) -> str | None:
    s = _s(v, 8)
    return s.upper() if s and s.upper() in TIERS else None


def _routing(raw: Any) -> PrrRoutingSummary | None:
    """The summary's routing roll-up; None when the reviewer predates route telemetry."""
    r = _dict(raw)
    if not r:
        return None
    tiers = _dict(r.get("tiers"))
    return PrrRoutingSummary(
        classified_reviews=_n(r.get("classified_reviews")),
        graft_classified=_n(r.get("graft_classified")),
        fallback_reviews=_n(r.get("fallback_reviews")),
        tiers=PrrRoutingTiers(**{t: _n(tiers.get(t)) for t in TIERS}),
        graft_cpu_ms_p50=_fnn(r.get("graft_cpu_ms_p50")),
        graft_cpu_ms_p95=_fnn(r.get("graft_cpu_ms_p95")),
        graft_cpu_ms_avg=_fnn(r.get("graft_cpu_ms_avg")),
        total_hunks=_n(r.get("total_hunks")),
    )


def _route(raw: Any) -> PrrReviewRoute | None:
    """One review's routing decision; None when absent or without a known tier."""
    r = _dict(raw)
    tier = _tier(r.get("tier"))
    if tier is None:
        return None
    p = _f(r.get("p_chunk"))
    models = [m for m in (_s(x, 40) for x in _list(r.get("models"))) if m][:8]
    return PrrReviewRoute(
        tier=tier,
        source=_s(r.get("source"), 40),
        p_chunk=p if p is not None and 0 <= p <= 1 else None,
        hunks=_nn(r.get("hunks")),
        cpu_ms=_fnn(r.get("cpu_ms")),
        workers=_nn(r.get("workers")),
        models=models,
    )


def _by_model(raw: Any) -> list[PrrModelBreakdown]:
    rows = []
    for m in _list(raw):
        m = _dict(m)
        name = _s(m.get("model"), 60)
        if name:
            rows.append(
                PrrModelBreakdown(
                    model=name,
                    calls=_n(m.get("calls")),
                    cost_usd=max(_f(m.get("cost_usd")) or 0.0, 0.0),
                    tokens_in=_n(m.get("tokens_in")),
                    tokens_out=_n(m.get("tokens_out")),
                    tokens_cached=_n(m.get("tokens_cached")),
                )
            )
    rows.sort(key=lambda r: (-r.cost_usd, -r.calls, r.model))
    return rows[:20]


def parse_summary(raw: dict[str, Any], days: int, github_url: str, upstream: UpstreamStatus) -> PrReviewerSummaryOut:
    poller = _dict(raw.get("poller"))
    budget = _dict(raw.get("budget"))
    totals = _dict(raw.get("totals"))

    skipped_raw = _dict(totals.get("skipped"))
    skipped = {k: 0 for k in SKIP_REASONS}
    for k, v in skipped_raw.items():
        if isinstance(k, str) and k.strip():
            skipped[k.strip()[:60]] = _n(v)
    order = {k: i for i, k in enumerate(SKIP_REASONS)}
    skips = sorted(
        (PrrSkip(reason=k, count=v) for k, v in skipped.items()),
        key=lambda s: (-s.count, order.get(s.reason, len(order)), s.reason),
    )

    orgs = []
    for o in _list(raw.get("orgs")):
        o = _dict(o)
        name = _s(o.get("org"), 100)
        if name:
            orgs.append(
                PrrOrg(
                    org=name,
                    installation_id=as_int(o.get("installation_id")),
                    repos_covered=as_int(o.get("repos_covered")),
                    cutoff=parse_time(o.get("cutoff")),
                )
            )

    daily = []
    for d in _list(raw.get("daily")):
        d = _dict(d)
        date = _s(d.get("date"), 10)
        if date:
            daily.append(
                PrrDay(
                    date=date,
                    reviews=_n(d.get("reviews")),
                    cost_usd=_f(d.get("cost_usd")) or 0.0,
                    skipped=_n(d.get("skipped")),
                )
            )
    daily.sort(key=lambda d: d.date)

    repos = []
    for r in _list(raw.get("by_repo")):
        r = _dict(r)
        name = _s(r.get("repo"), 200)
        if name:
            repos.append(
                PrrRepo(
                    repo=name,
                    url=f"{github_url}/{name}",
                    reviews=_n(r.get("reviews")),
                    cost_usd=_f(r.get("cost_usd")) or 0.0,
                    last_review_at=parse_time(r.get("last_review_at")),
                )
            )
    repos.sort(key=lambda r: (-r.cost_usd, -r.reviews, r.repo))

    return PrReviewerSummaryOut(
        upstream=upstream,
        days=days,
        generated_at=parse_time(raw.get("generated_at")),
        version=_s(raw.get("version"), 80),
        model=_s(raw.get("model"), 120),
        effort=_s(raw.get("effort"), 40),
        orgs=orgs,
        poller=PrrPoller(
            state=_s(poller.get("state"), 40) or "unknown",
            last_poll_at=parse_time(poller.get("last_poll_at")),
            last_error=_s(poller.get("last_error"), 500),
            last_error_at=parse_time(poller.get("last_error_at")),
            running=[a for a in (_active(x, github_url) for x in _list(poller.get("running"))) if a],
            queued=[a for a in (_active(x, github_url) for x in _list(poller.get("queued"))) if a],
        )
        if poller
        else None,
        budget=PrrBudget(
            monthly_cap_usd=_f(budget.get("monthly_cap_usd")),
            spend_usd=_f(budget.get("spend_usd")),
            window_reset_at=parse_time(budget.get("window_reset_at")),
            guard=_s(budget.get("guard"), 40) or "ok",
        )
        if budget
        else None,
        totals=PrrTotals(
            reviews_posted=_n(totals.get("reviews_posted")),
            billed_reviews=_n(totals.get("billed_reviews")),
            cost_usd=_f(totals.get("cost_usd")) or 0.0,
            tokens_in=_n(totals.get("tokens_in")),
            tokens_out=_n(totals.get("tokens_out")),
            tokens_cached=_n(totals.get("tokens_cached")),
            inline_comments=_n(totals.get("inline_comments")),
            skipped_total=sum(s.count for s in skips),
            skipped=skips,
        ),
        daily=daily,
        by_repo=repos,
        engine=_engine(raw.get("engine")),
        by_model=_by_model(raw.get("by_model")),
        routing=_routing(raw.get("routing")),
    )


def parse_review(raw: Any, github_url: str) -> PrrReview | None:
    r = _dict(raw)
    repo, pr = _s(r.get("repo"), 200), as_int(r.get("pr"))
    if not repo or pr is None:
        return None
    fnd = r.get("findings")
    findings = None
    if isinstance(fnd, dict):
        findings = PrrFindings(
            critical=_n(fnd.get("critical")),
            major=_n(fnd.get("major")),
            minor=_n(fnd.get("minor")),
            suggestions=_n(fnd.get("suggestions")),
        )
    head = _s(r.get("head_sha"), 64)
    return PrrReview(
        id=_s(r.get("id"), 100) or f"{repo}#{pr}@{head or '?'}",
        repo=repo,
        pr=pr,
        pr_title=_s(r.get("pr_title"), 300),
        pr_url=_url(r.get("pr_url")) or _pr_url(github_url, repo, pr),
        author=_s(r.get("author"), 100),
        kind=_s(r.get("kind"), 40),
        head_sha=head,
        ready_at=parse_time(r.get("ready_at")),
        started_at=parse_time(r.get("started_at")),
        finished_at=parse_time(r.get("finished_at")),
        wait_s=_f(r.get("wait_s")),
        latency_s=_f(r.get("latency_s")),
        cost_usd=_f(r.get("cost_usd")),
        tokens_in=as_int(r.get("tokens_in")),
        tokens_out=as_int(r.get("tokens_out")),
        tokens_cached=as_int(r.get("tokens_cached")),
        findings=findings,
        status=_s(r.get("status"), 40) or "unknown",
        skip_reason=_s(r.get("skip_reason"), 60),
        review_url=_url(r.get("review_url")),
        engine=_s(r.get("engine"), 40),
        route=_route(r.get("route")),
    )


def _review_time(r: dict[str, Any]) -> datetime | None:
    return parse_time(r.get("finished_at")) or parse_time(r.get("started_at")) or parse_time(r.get("ready_at"))


# ----------------------------------------------------------------- derived figures


def derive(
    out: PrReviewerSummaryOut,
    raw: dict[str, Any],
    feed: list[dict[str, Any]] | None,
    complete: bool,
    now: datetime,
) -> PrrDerived:
    t = out.totals or PrrTotals()
    billed = t.billed_reviews or t.reviews_posted
    d = PrrDerived(
        cost_per_review=(t.cost_usd / billed) if billed else None,
        comments_per_review=(t.inline_comments / t.reviews_posted) if t.reviews_posted else None,
        cache_hit_pct=round(t.tokens_cached / t.tokens_in * 100, 1) if t.tokens_in > 0 else None,
    )

    if feed is not None:
        posted = [r for r in feed if _s(r.get("status")) == "posted"]
        d.p50_sample = len(posted)
        d.p50_complete = complete
        d.cost_per_review_p50 = quantile([c for r in posted if (c := _f(r.get("cost_usd"))) is not None and c > 0], 0.5)
        d.latency_p50_s = quantile([x for r in posted if (x := _f(r.get("latency_s"))) is not None and x >= 0], 0.5)
        d.wait_p50_s = quantile([x for r in posted if (x := _f(r.get("wait_s"))) is not None and x >= 0], 0.5)

    # Run rate over the part of the window the reviewer was actually live: a 30-day
    # window over a week-old reviewer must not divide a week's spend by 30.
    window_start = now - timedelta(days=out.days)
    starts = [o.cutoff for o in out.orgs if o.cutoff]
    first_day = next((x.date for x in out.daily if x.reviews or x.cost_usd or x.skipped), None)
    if first_day and (ft := parse_time(first_day)):
        starts.append(ft)
    live_since = max(window_start, min(starts)) if starts else window_start
    span_days = max(1.0, (now - live_since).total_seconds() / 86400)
    d.run_rate_days = round(min(span_days, float(out.days)), 2)
    d.projected_monthly_usd = t.cost_usd / d.run_rate_days * 30

    baseline = _f(_dict(raw.get("copilot_baseline")).get("usd_per_review"))
    if baseline is not None and baseline >= 0:
        d.copilot_usd_per_review = baseline
        d.copilot_estimate_usd = baseline * t.reviews_posted
        d.saving_usd = d.copilot_estimate_usd - t.cost_usd
    return d


# ----------------------------------------------------------------- fetch + degrade


def _problem(exc: UpstreamError) -> Problem:
    if exc.reason == "http" and exc.status_code == 404:
        detail = "The reviewer's stats API isn't deployed yet (HTTP 404 from /api/v1/stats)."
    else:
        detail = exc.detail
    return Problem(upstream=exc.upstream, reason=exc.reason, detail=detail)


def _remember(up: Upstream, key: str, out: BaseModel) -> None:
    _last_good[(up.base_url, key)] = (time.monotonic(), out.model_copy(deep=True))
    if len(_last_good) > 256:
        oldest = min(_last_good, key=lambda k: _last_good[k][0])
        _last_good.pop(oldest, None)


def _degraded[T: BaseModel](up: Upstream, key: str, exc: UpstreamError, empty: T) -> T:
    """The last good answer (marked stale) when there is a recent one, else `empty`."""
    prob = _problem(exc)
    status = snapshot(up, detail=prob.detail)
    hit = _last_good.get((up.base_url, key))
    if hit and exc.reason != "unconfigured" and time.monotonic() - hit[0] <= STALE_MAX_S:
        return hit[1].model_copy(update={"stale": True, "problem": prob, "upstream": status}, deep=True)  # type: ignore[return-value]
    return empty.model_copy(update={"problem": prob, "upstream": status})  # type: ignore[return-value]


def _upstream(hub: Hub) -> Upstream:
    if hub.pr_reviewer is not None:
        return hub.pr_reviewer
    return Upstream(
        key="pr_reviewer",
        label="PR reviewer",
        base_url="",
        client=hub.client,
        env_hint=("PR_REVIEWER_URL", "PR_REVIEWER_STATS_TOKEN"),
        requires_token=True,
    )


def _unconfigured(up: Upstream) -> UpstreamError | None:
    if up.configured:
        return None
    hint = ", ".join(up.missing or list(up.env_hint))
    return UpstreamError(up.key, "unconfigured", f"Waiting for {hint} to be configured.")


async def _window_feed(up: Upstream, since: datetime) -> tuple[list[dict[str, Any]] | None, bool]:
    """Feed rows back to `since` (newest first), at most P50_PAGES pages; None if unreadable."""
    rows: list[dict[str, Any]] = []
    before: str | None = None
    try:
        for _ in range(P50_PAGES):
            params: dict[str, Any] = {"limit": FEED_PAGE}
            if before:
                params["before"] = before
            page = _dict(await up.get_json(REVIEWS_PATH, params))
            items = [x for x in _list(page.get("reviews")) if isinstance(x, dict)]
            for r in items:
                t = _review_time(r)
                if t and t < since:
                    return rows, True
                rows.append(r)
            before = _s(page.get("next_before"), 64)
            if not before or not items:
                return rows, True
    except UpstreamError:
        return None, True
    return rows, False


async def summary(hub: Hub, days: int, now: datetime | None = None) -> PrReviewerSummaryOut:
    days = max(1, min(90, int(days)))
    key = f"summary:{days}"
    up = _upstream(hub)
    pending = _unconfigured(up)
    if pending is not None:
        return PrReviewerSummaryOut(upstream=snapshot(up), problem=_problem(pending), days=days)

    empty = PrReviewerSummaryOut(upstream=snapshot(up), days=days)
    try:
        raw = await up.get_json(SUMMARY_PATH, {"days": days})
    except UpstreamError as exc:
        return _degraded(up, key, exc, empty)
    if not isinstance(raw, dict):
        bad = UpstreamError(up.key, "invalid", "The reviewer returned an unexpected summary.")
        return _degraded(up, key, bad, empty)

    now = now or datetime.now(UTC)
    out = parse_summary(raw, days, hub.settings.github_url, snapshot(up))
    feed, complete = await _window_feed(up, now - timedelta(days=days))
    out.derived = derive(out, raw, feed, complete, now)
    out.upstream = snapshot(up)  # after the feed reads, so it reflects them too
    out.fetched_at = now
    _remember(up, key, out)
    return out


async def reviews(
    hub: Hub,
    *,
    limit: int = 50,
    before: str | None = None,
    repo: str | None = None,
    status: str | None = None,
) -> PrReviewerReviewsOut:
    limit = max(1, min(100, int(limit)))
    key = f"reviews:{limit}:{before}:{repo}:{status}"
    up = _upstream(hub)
    pending = _unconfigured(up)
    if pending is not None:
        return PrReviewerReviewsOut(upstream=snapshot(up), problem=_problem(pending))

    github_url = hub.settings.github_url
    out_rows: list[PrrReview] = []
    cursor = before
    next_before: str | None = None
    try:
        # Unfiltered: one upstream page. Status-filtered: keep reading older pages until
        # the page is full (bounded), so "Failed" isn't a near-empty page. Whole upstream
        # pages only, so `next_before` is always the reviewer's own cursor.
        for _ in range(FILTER_PAGES if status else 1):
            params: dict[str, Any] = {"limit": FEED_PAGE if status else limit}
            if cursor:
                params["before"] = cursor
            if repo:
                params["repo"] = repo
            page = await up.get_json(REVIEWS_PATH, params)
            if not isinstance(page, dict):
                raise UpstreamError(up.key, "invalid", "The reviewer returned an unexpected review feed.")
            for x in _list(page.get("reviews")):
                r = parse_review(x, github_url)
                if r and (not repo or r.repo == repo) and (not status or r.status == status):
                    out_rows.append(r)
            next_before = _s(page.get("next_before"), 64)
            cursor = next_before
            if not next_before or len(out_rows) >= limit:
                break
    except UpstreamError as exc:
        return _degraded(up, key, exc, PrReviewerReviewsOut(upstream=snapshot(up)))

    out = PrReviewerReviewsOut(upstream=snapshot(up), reviews=out_rows, next_before=next_before)
    _remember(up, key, out)
    return out
