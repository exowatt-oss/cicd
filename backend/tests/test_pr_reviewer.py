"""PR Reviewer page: the gh-pr-reviewer stats client (auth, mapping, caching, degraded states)
against recorded fixtures of the /api/v1/stats contract, and the browser-facing routes."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.services import pr_reviewer as P
from app.upstreams.hub import build_hub

FIX = Path(__file__).parent / "fixtures" / "pr_reviewer"
TOKEN = "prr-test-token-not-real-0123456789"
NOW = datetime(2026, 10, 7, 20, 30, tzinfo=UTC)


def _load(name: str) -> dict:
    return json.loads((FIX / name).read_text())


class FakeReviewer:
    """Answers like gh-pr-reviewer; `mode` switches it into a failure."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.mode = "ok"

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        if self.mode == "down":
            raise httpx.ConnectError("connection refused", request=req)
        if self.mode == "404":
            return httpx.Response(404, json={"detail": "Not Found"})
        if self.mode == "500":
            return httpx.Response(500, text="boom")
        if self.mode == "401":
            return httpx.Response(401, json={"detail": "bad token"})
        if req.url.path == "/api/v1/stats/summary":
            return httpx.Response(200, json=_load("summary_7d.json"))
        if req.url.path == "/api/v1/stats/reviews":
            page = "reviews_page2.json" if req.url.params.get("before") else "reviews_page1.json"
            return httpx.Response(200, json=_load(page))
        return httpx.Response(404)

    def paths(self, path: str) -> list[httpx.Request]:
        return [c for c in self.calls if c.url.path == path]


@pytest.fixture(autouse=True)
def _fresh() -> None:
    P.reset_cache()


def _hub(fake: FakeReviewer, **kw):
    settings = {
        "app_env": "local",
        "environment": "development",
        "cicd_demo_mode": False,
        "pr_reviewer_url": "https://prr.example.invalid/",
        "pr_reviewer_stats_token": TOKEN,
        **kw,
    }
    return build_hub(Settings(**settings), transport=httpx.MockTransport(fake.handler))


def _run(coro_fn):
    async def go():
        return await coro_fn()

    return asyncio.run(go())


def test_summary_sends_bearer_and_maps_the_contract() -> None:
    fake = FakeReviewer()

    async def go():
        hub = _hub(fake)
        try:
            return await P.summary(hub, 7, now=NOW)
        finally:
            await hub.aclose()

    out = _run(go)
    (call,) = fake.paths(P.SUMMARY_PATH)
    assert str(call.url) == "https://prr.example.invalid/api/v1/stats/summary?days=7"
    assert all(c.headers["Authorization"] == f"Bearer {TOKEN}" for c in fake.calls)

    assert out.problem is None and not out.stale and out.upstream.state == "connected"
    assert (out.version, out.model, out.effort) == ("0.9.3", "sol", "xhigh")
    assert [(o.org, o.repos_covered) for o in out.orgs] == [("Exowatt-Labs", 96), ("Exowatt-EMS", 23)]
    assert out.poller and out.poller.state == "running"
    assert out.poller.last_error == "InternalServerError: gateway temporarily unavailable"
    assert out.poller.last_error_at == datetime(2026, 10, 7, 20, 25, tzinfo=UTC)
    assert out.poller.running[0].pr_url == "https://github.com/exowatt-oss/cicd/pull/41"
    assert out.poller.queued[0].ready_at == datetime(2026, 10, 7, 20, 33, 10, tzinfo=UTC)
    assert out.budget and out.budget.guard == "ok" and out.budget.monthly_cap_usd == 400
    t = out.totals
    assert t and t.reviews_posted == 40 and t.skipped_total == 24
    assert [s.reason for s in t.skipped[:3]] == ["bot", "draft", "merged_during_wait"]
    assert {s.reason for s in t.skipped} == set(P.SKIP_REASONS)
    assert [r.repo for r in out.by_repo] == ["exowatt-oss/cicd", "Exowatt-Labs/bingo", "Exowatt-EMS/cloud-ems-ui"]
    assert out.by_repo[0].url == "https://github.com/exowatt-oss/cicd"
    assert [d.date for d in out.daily][-1] == "2026-10-07"


def test_summary_derived_figures() -> None:
    fake = FakeReviewer()

    async def go():
        hub = _hub(fake)
        try:
            return await P.summary(hub, 7, now=NOW)
        finally:
            await hub.aclose()

    d = _run(go).derived
    assert d is not None
    assert d.cost_per_review == pytest.approx(4.2 / 42)  # mean over billed reviews
    # p50s: posted reviews inside the window only (the 2026-09-20 one is older than 7 days).
    assert (d.cost_per_review_p50, d.latency_p50_s, d.wait_p50_s) == (0.10, 295.0, 20.0)
    assert d.p50_sample == 3 and d.p50_complete
    # Live since 2026-10-04 (first day with reviews), not the 7-day window start.
    assert d.run_rate_days == pytest.approx(3.85, abs=0.01)
    assert d.projected_monthly_usd == pytest.approx(4.2 / d.run_rate_days * 30)
    assert d.copilot_estimate_usd == pytest.approx(0.43 * 40)
    assert d.saving_usd == pytest.approx(0.43 * 40 - 4.2)
    assert d.comments_per_review == pytest.approx(96 / 40)
    assert len(fake.paths(P.REVIEWS_PATH)) == 2  # paged back past the window start, then stopped


def test_responses_are_cached_and_coalesced() -> None:
    fake = FakeReviewer()

    async def go(**kw):
        hub = _hub(fake, **kw)
        try:
            await asyncio.gather(P.summary(hub, 7, now=NOW), P.summary(hub, 7, now=NOW))
            await P.summary(hub, 7, now=NOW)
            await P.reviews(hub, limit=50)
            await P.reviews(hub, limit=50)
        finally:
            await hub.aclose()

    asyncio.run(go())
    assert len(fake.paths(P.SUMMARY_PATH)) == 1
    assert len([c for c in fake.paths(P.REVIEWS_PATH) if c.url.params.get("limit") == "50"]) == 1

    fake.calls.clear()
    asyncio.run(go(pr_reviewer_cache_ttl_s=0))
    assert len(fake.paths(P.SUMMARY_PATH)) == 3  # TTL 0: every read goes upstream


@pytest.mark.parametrize(
    ("mode", "reason", "needle"),
    [
        ("404", "http", "isn't deployed yet"),
        ("500", "http", "HTTP 500"),
        ("401", "auth", "rejected the credentials"),
        ("down", "unreachable", "unreachable"),
    ],
)
def test_degraded_when_the_reviewer_is_down(mode: str, reason: str, needle: str) -> None:
    fake = FakeReviewer()
    fake.mode = mode

    async def go():
        hub = _hub(fake)
        try:
            return await P.summary(hub, 30), await P.reviews(hub)
        finally:
            await hub.aclose()

    s, r = _run(go)
    for out in (s, r):
        assert out.problem and out.problem.reason == reason and needle in out.problem.detail
        assert out.upstream.state == "error" and not out.stale
    assert s.totals is None and s.days == 30 and r.reviews == []


def test_last_good_answer_is_served_stale() -> None:
    fake = FakeReviewer()

    async def go():
        hub = _hub(fake, pr_reviewer_cache_ttl_s=0)
        try:
            ok = await P.summary(hub, 7, now=NOW)
            fake.mode = "500"
            return ok, await P.summary(hub, 7, now=NOW)
        finally:
            await hub.aclose()

    ok, stale = _run(go)
    assert not ok.stale and stale.stale
    assert stale.problem and stale.problem.reason == "http"
    assert stale.totals == ok.totals and stale.upstream.state == "error"


def test_unconfigured_never_calls_out() -> None:
    fake = FakeReviewer()

    async def go(**kw):
        hub = _hub(fake, **kw)
        try:
            return await P.summary(hub, 7), await P.reviews(hub)
        finally:
            await hub.aclose()

    s, r = _run(lambda: go(pr_reviewer_url="", pr_reviewer_stats_token=""))
    assert s.upstream.state == "unconfigured" and s.problem and s.problem.reason == "unconfigured"
    assert "PR_REVIEWER_URL" in s.upstream.env_hint and r.problem and r.problem.reason == "unconfigured"
    s, _ = _run(lambda: go(pr_reviewer_stats_token=""))
    assert s.upstream.env_hint == ["PR_REVIEWER_STATS_TOKEN"]
    assert fake.calls == []


def test_review_feed_mapping_filters_and_cursor() -> None:
    fake = FakeReviewer()

    async def go():
        hub = _hub(fake)
        try:
            page = await P.reviews(hub, limit=4, repo="Exowatt-Labs/bingo")
            posted = await P.reviews(hub, limit=50, status="posted")
            return page, posted
        finally:
            await hub.aclose()

    page, posted = _run(go)
    first = fake.paths(P.REVIEWS_PATH)[0]
    assert first.url.params["limit"] == "4" and first.url.params["repo"] == "Exowatt-Labs/bingo"
    assert "status" not in first.url.params  # not in the contract: filtered here
    assert [r.id for r in page.reviews] == ["1041", "1040"]  # the repo filter is enforced here too
    assert page.next_before == "2026-10-07T16:33:00Z"
    by_id = {r.id: r for r in page.reviews}
    assert by_id["1041"].skip_reason == "bot" and by_id["1041"].cost_usd is None
    assert by_id["1040"].review_url is None  # javascript: links never reach the browser
    assert by_id["1040"].findings and by_id["1040"].findings.suggestions == 2
    # A status filter reads older pages until the page fills (bounded) and keeps the reviewer's cursor.
    assert [r.id for r in posted.reviews] == ["1042", "1040", "1038", "1001"]
    assert posted.next_before is None


def test_token_never_leaves_the_backend() -> None:
    fake = FakeReviewer()

    async def go():
        hub = _hub(fake)
        try:
            return await P.summary(hub, 7, now=NOW), await P.reviews(hub)
        finally:
            await hub.aclose()

    s, r = _run(go)
    blob = s.model_dump_json() + r.model_dump_json()
    assert TOKEN not in blob
    settings = Settings(pr_reviewer_url="https://x.invalid", pr_reviewer_stats_token=TOKEN)
    assert TOKEN not in repr(settings) and TOKEN not in settings.model_dump_json()


# ----------------------------------------------------------------- routes (demo upstream)


def test_routes_require_auth(client: TestClient) -> None:
    assert client.get("/api/pr-reviewer/summary").status_code == 401
    assert client.get("/api/pr-reviewer/reviews").status_code == 401


def test_routes_serve_the_demo_reviewer(auth_client: TestClient) -> None:
    r = auth_client.get("/api/pr-reviewer/summary", params={"days": 30})
    assert r.status_code == 200
    body = r.json()
    assert body["upstream"]["state"] == "demo" and body["problem"] is None
    assert body["totals"]["reviews_posted"] > 0 and body["derived"]["copilot_usd_per_review"] == 1.26
    assert body["engine"]["name"] == "v2_a57" and body["engine"]["label"] == "Wingman v2 (A57)"
    assert {m["model"] for m in body["by_model"]} == {"sol", "terra", "luna"}
    assert [o["org"] for o in body["orgs"]] == ["Exowatt-Labs", "Exowatt-EMS", "Exowatt-PhysicalAI", "Exowatt-ExoDyne"]
    placeholder = body["orgs"][-1]
    assert placeholder["installation_id"] is None and placeholder["repos_covered"] is None
    assert 0 < body["derived"]["cache_hit_pct"] < 100
    assert all("_calls" not in r for r in auth_client.get("/api/pr-reviewer/reviews").json()["reviews"])
    assert len(body["daily"]) == 30
    # Wingman v2 routing telemetry: a recovered poller error, Graft load time and the lane split.
    poller = body["poller"]
    assert poller["last_error"] and poller["last_error_at"] < poller["last_poll_at"]
    assert body["engine"]["graft_load_ms"] > 0
    routing = body["routing"]
    assert routing["classified_reviews"] == routing["graft_classified"] + routing["fallback_reviews"] > 0
    assert sum(routing["tiers"].values()) == routing["classified_reviews"]
    assert 0 < routing["graft_cpu_ms_p50"] <= routing["graft_cpu_ms_p95"]

    rows: list[dict] = []
    params: dict = {"limit": 100}
    for _ in range(8):  # back past the Wingman v2 switch-over (V2_DAYS)
        page = auth_client.get("/api/pr-reviewer/reviews", params=params).json()
        rows += page["reviews"]
        if not page["next_before"]:
            break
        params = {"limit": 100, "before": page["next_before"]}
    routed = [r for r in rows if r["route"]]
    assert {r["route"]["tier"] for r in routed} == {"T0", "T1", "T2"}
    assert {r["engine"] for r in rows} == {"v2_a57", "sol_prod"}
    assert any(r["engine"] == "v2_a57" and r["status"] == "posted" and r["route"] is None for r in rows)
    lanes = {r["route"]["tier"]: r["route"]["models"] for r in routed if r["route"]["source"] == "graft_v2"}
    assert lanes == {"T0": ["terra"], "T1": ["sol"], "T2": ["sol", "luna"]}
    assert all(r["route"] is None for r in rows if r["status"] == "skipped" or r["engine"] == "sol_prod")

    feed = auth_client.get("/api/pr-reviewer/reviews", params={"limit": 20}).json()
    assert len(feed["reviews"]) == 20 and feed["next_before"]
    older = auth_client.get("/api/pr-reviewer/reviews", params={"limit": 20, "before": feed["next_before"]}).json()
    assert older["reviews"] and older["reviews"][0]["id"] not in {x["id"] for x in feed["reviews"]}
    failed = auth_client.get("/api/pr-reviewer/reviews", params={"status": "failed"}).json()
    assert failed["reviews"] and {x["status"] for x in failed["reviews"]} == {"failed"}


@pytest.mark.parametrize(
    "query",
    [
        {"days": 0},
        {"days": 91},
    ],
)
def test_summary_rejects_bad_windows(auth_client: TestClient, query: dict) -> None:
    assert auth_client.get("/api/pr-reviewer/summary", params=query).status_code == 422


@pytest.mark.parametrize(
    "query",
    [
        {"status": "bogus"},
        {"repo": "no-slash"},
        {"repo": "a/b/c"},
        {"limit": 101},
        {"before": "2026-10-07T16:33:00Z&x=1"},
    ],
)
def test_reviews_rejects_bad_params(auth_client: TestClient, query: dict) -> None:
    assert auth_client.get("/api/pr-reviewer/reviews", params=query).status_code == 422


def test_maps_the_live_reviewers_shape() -> None:
    """As gh-pr-reviewer answered on 2026-10-07: integer ids, model already named, an org
    without an installation, and no findings / queue wait reported."""
    review = P.parse_review(
        {
            "id": 171,
            "repo": "Exowatt-Labs/reports",
            "pr": 117,
            "kind": "incremental",
            "ready_at": None,
            "started_at": "2026-10-07T21:37:33+00:00",
            "finished_at": "2026-10-07T21:38:56+00:00",
            "wait_s": None,
            "latency_s": 83.0,
            "cost_usd": 0.103939,
            "findings": None,
            "status": "posted",
            "skip_reason": None,
            "review_url": "https://github.com/Exowatt-Labs/reports/pull/117#issuecomment-6047242696",
        },
        "https://github.com",
    )
    assert review is not None
    assert (review.id, review.findings, review.wait_s, review.latency_s) == ("171", None, None, 83.0)
    assert review.pr_url == "https://github.com/Exowatt-Labs/reports/pull/117"

    raw = _load("summary_7d.json") | {
        "model": "GPT-6.1 Sol",
        "orgs": [
            {"org": "Exowatt-Labs", "installation_id": 1688, "repos_covered": 323, "cutoff": "2026-10-07T18:38:54Z"},
            {"org": "Exowatt-EMS", "installation_id": None, "repos_covered": None, "cutoff": None},
        ],
        "daily": [
            {"date": "2026-10-06", "reviews": 0, "cost_usd": 0.0, "skipped": 0},
            {"date": "2026-10-07", "reviews": 147, "cost_usd": 20.77, "skipped": 28},
        ],
    }
    from app.schemas import UpstreamStatus

    up = UpstreamStatus(key="pr_reviewer", label="PR reviewer", state="connected", checked_at=NOW)
    out = P.parse_summary(raw, 30, "https://github.com", up)
    assert out.model == "GPT-6.1 Sol"
    ems = out.orgs[1]
    assert (ems.org, ems.installation_id, ems.repos_covered, ems.cutoff) == ("Exowatt-EMS", None, None, None)
    # Live since this morning (first active day; the Labs cutoff is later): floored at one day.
    d = P.derive(out, raw, None, True, datetime(2026, 10, 7, 21, 48, tzinfo=UTC))
    assert d.run_rate_days == 1.0


def _up():
    from app.schemas import UpstreamStatus

    return UpstreamStatus(key="pr_reviewer", label="PR reviewer", state="connected", checked_at=NOW)


def test_legacy_summary_without_engine_or_by_model() -> None:
    raw = _load("summary_7d.json")
    assert "engine" not in raw and "by_model" not in raw
    out = P.parse_summary(raw, 7, "https://github.com", _up())
    assert out.engine is None and out.by_model == []
    d = P.derive(out, raw, None, True, NOW)
    assert d.cache_hit_pct == 40.0  # 840k cached of 2.1M in
    zero = P.parse_summary(raw | {"totals": {}}, 7, "https://github.com", _up())
    assert P.derive(zero, raw, None, True, NOW).cache_hit_pct is None


def test_v2_summary_maps_engine_and_by_model() -> None:
    raw = _load("summary_7d.json") | {
        "model": "Wingman v2 (A57)",
        "effort": "medium",
        "engine": {
            "name": "v2_a57",
            "label": "Wingman v2 (A57)",
            "router": "Graft v2 L14 CPU",
            "router_status": "fallback_sol_lanes",
            "models": ["sol", "terra", "luna", None, ""],
            "kv_stagger_s": 1.5,
        },
        "by_model": [
            {
                "model": "luna",
                "calls": 40,
                "cost_usd": 0.12,
                "tokens_in": 400_000,
                "tokens_out": 9_000,
                "tokens_cached": 200_000,
            },
            {
                "model": "sol",
                "calls": 30,
                "cost_usd": 3.5,
                "tokens_in": 1_500_000,
                "tokens_out": 90_000,
                "tokens_cached": 600_000,
            },
            {"model": "terra", "calls": "12", "cost_usd": "0.4", "tokens_in": -5},
            {"model": None, "calls": 3},
            "junk",
        ],
    }
    out = P.parse_summary(raw, 7, "https://github.com", _up())
    e = out.engine
    assert e is not None
    assert (e.name, e.label, e.router, e.router_status) == (
        "v2_a57",
        "Wingman v2 (A57)",
        "Graft v2 L14 CPU",
        "fallback_sol_lanes",
    )
    assert e.models == ["sol", "terra", "luna"] and e.kv_stagger_s == 1.5
    assert [(m.model, m.calls) for m in out.by_model] == [("sol", 30), ("terra", 12), ("luna", 40)]
    assert out.by_model[1].cost_usd == 0.4 and out.by_model[1].tokens_in == 0
    assert (out.model, out.effort) == ("Wingman v2 (A57)", "medium")
    # a malformed engine block is dropped, not an error
    bad = P.parse_summary(raw | {"engine": {"label": "x"}, "by_model": {"x": 1}}, 7, "https://github.com", _up())
    assert bad.engine is None and bad.by_model == []


ROUTING = {
    "classified_reviews": 42,
    "graft_classified": 35,
    "fallback_reviews": 7,
    "tiers": {"T0": 11, "T1": 8, "T2": 23},
    "graft_cpu_ms_p50": 24.8,
    "graft_cpu_ms_p95": 48.2,
    "graft_cpu_ms_avg": 27.1,
    "total_hunks": 318,
}


def test_routing_telemetry_maps_summary_and_reviews() -> None:
    raw = _load("summary_7d.json") | {
        "engine": {
            "name": "v2_a57",
            "router": "Graft v2 L14 CPU",
            "router_status": "active",
            "models": ["sol", "terra", "luna"],
            "graft_load_ms": 412.7,
        },
        "routing": ROUTING,
    }
    out = P.parse_summary(raw, 7, "https://github.com", _up())
    assert out.engine and out.engine.graft_load_ms == 412.7
    r = out.routing
    assert r is not None
    assert (r.classified_reviews, r.graft_classified, r.fallback_reviews, r.total_hunks) == (42, 35, 7, 318)
    assert (r.tiers.T0, r.tiers.T1, r.tiers.T2) == (11, 8, 23)
    assert (r.graft_cpu_ms_p50, r.graft_cpu_ms_p95, r.graft_cpu_ms_avg) == (24.8, 48.2, 27.1)
    assert out.model_dump(mode="json")["routing"]["tiers"] == {"T0": 11, "T1": 8, "T2": 23}

    base = {"id": 9, "repo": "exowatt-oss/cicd", "pr": 41, "status": "posted"}
    routed = P.parse_review(
        base
        | {
            "engine": "v2_a57",
            "route": {
                "tier": "T2",
                "source": "graft_v2",
                "p_chunk": 0.74,
                "hunks": 6,
                "cpu_ms": 23.4,
                "workers": 3,
                "models": ["sol", "luna", None, ""],
                "secret": "never passed through",
            },
        },
        "https://github.com",
    )
    assert routed and routed.engine == "v2_a57" and routed.route
    assert routed.route.model_dump() == {
        "tier": "T2",
        "source": "graft_v2",
        "p_chunk": 0.74,
        "hunks": 6,
        "cpu_ms": 23.4,
        "workers": 3,
        "models": ["sol", "luna"],
    }
    fallback = P.parse_review(
        base
        | {
            "engine": "v2_a57",
            "route": {"tier": "t1", "source": "fallback_no_hunks", "p_chunk": None, "hunks": 0, "cpu_ms": None},
        },
        "https://github.com",
    )
    assert fallback and fallback.route
    assert (fallback.route.tier, fallback.route.source, fallback.route.p_chunk, fallback.route.cpu_ms) == (
        "T1",
        "fallback_no_hunks",
        None,
        None,
    )
    assert fallback.route.hunks == 0 and fallback.route.workers is None and fallback.route.models == []


def test_legacy_payloads_without_routing_telemetry() -> None:
    """A reviewer from before route telemetry: no routing, no route, no engine per review, no load time."""
    raw = _load("summary_7d.json") | {"engine": {"name": "v2_a57", "router_status": "fallback_sol_lanes"}}
    out = P.parse_summary(raw, 7, "https://github.com", _up())
    assert out.routing is None and out.engine and out.engine.graft_load_ms is None
    assert P.parse_summary(raw | {"routing": None}, 7, "https://github.com", _up()).routing is None
    for page in ("reviews_page1.json", "reviews_page2.json"):
        for x in _load(page)["reviews"]:
            r = P.parse_review(x, "https://github.com")
            assert r is not None and r.route is None and r.engine is None


@pytest.mark.parametrize(
    "routing",
    ["junk", [], 3, {}],
)
def test_garbage_routing_is_dropped(routing: object) -> None:
    raw = _load("summary_7d.json") | {"routing": routing, "engine": {"name": "v2_a57", "graft_load_ms": "slow"}}
    out = P.parse_summary(raw, 7, "https://github.com", _up())
    assert out.routing is None and out.engine and out.engine.graft_load_ms is None


def test_garbage_routing_fields_degrade_to_defaults() -> None:
    raw = _load("summary_7d.json") | {
        "engine": {"name": "v2_a57", "graft_load_ms": -5},
        "routing": {
            "classified_reviews": "x",
            "graft_classified": -3,
            "fallback_reviews": True,
            "tiers": {"T0": "4", "T1": None, "T9": 7},
            "graft_cpu_ms_p50": "nan",
            "graft_cpu_ms_p95": -1,
            "graft_cpu_ms_avg": float("inf"),
            "total_hunks": float("inf"),
        },
    }
    out = P.parse_summary(raw, 7, "https://github.com", _up())
    r = out.routing
    assert r is not None and out.engine and out.engine.graft_load_ms is None
    assert (r.classified_reviews, r.graft_classified, r.fallback_reviews, r.total_hunks) == (0, 0, 0, 0)
    assert r.tiers.model_dump() == {"T0": 4, "T1": 0, "T2": 0}
    assert (r.graft_cpu_ms_p50, r.graft_cpu_ms_p95, r.graft_cpu_ms_avg) == (None, None, None)


@pytest.mark.parametrize(
    "route",
    [
        None,
        "T2",
        [],
        {},
        {"tier": "T7", "source": "graft_v2"},
        {"tier": None, "source": "graft_v2"},
    ],
)
def test_garbage_route_is_dropped(route: object) -> None:
    r = P.parse_review({"repo": "a/b", "pr": 1, "route": route, "engine": 7}, "https://github.com")
    assert r is not None and r.route is None and r.engine == "7"


def test_route_fields_are_bounded() -> None:
    r = P.parse_review(
        {
            "repo": "a/b",
            "pr": 1,
            "route": {"tier": "T0", "p_chunk": 1.7, "hunks": -2, "cpu_ms": "fast", "workers": "3", "models": "sol"},
        },
        "https://github.com",
    )
    assert r and r.route
    assert (r.route.p_chunk, r.route.hunks, r.route.cpu_ms, r.route.workers, r.route.models) == (
        None,
        None,
        None,
        3,
        [],
    )
