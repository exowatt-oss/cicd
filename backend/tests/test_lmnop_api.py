"""/api/lmnop/*: contract shapes (docs/lmnop-contract.md), the backronym endpoint, the
not-configured paths, and the GitHub App client's token caching (no network)."""

from __future__ import annotations

import base64
import os
import uuid
from datetime import UTC, datetime, timedelta

import httpx
import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.config import Settings
from app.lmnop import backronyms, service
from app.lmnop.github import LmnopGitHub, NotInstalled
from app.lmnop.store import LmnopStore
from app.routers import lmnop as lmnop_router
from tests.lmnop_fixtures import insert_run

SUMMARY_KEYS = {"enabled", "schedule", "next_run_at", "last_run", "window_days", "totals", "today", "github_app"}
RUN_KEYS = {
    "id",
    "started_at",
    "finished_at",
    "status",
    "trigger",
    "candidates",
    "prs_opened",
    "skipped",
    "model",
    "cost_usd",
    "summary",
}
FINDING_KEYS = {"repo", "kind", "score", "headline", "metrics", "sample_pipelines", "eligible_today", "blocked_reason"}
METRIC_KEYS = {
    "runs",
    "fail_rate",
    "flake_count",
    "p50_duration_s",
    "p95_duration_s",
    "queue_wait_p95_s",
    "ci_minutes",
    "worst_step",
}
PR_KEYS = {"repo", "number", "url", "title", "opened_at", "day", "state", "kinds", "run_id", "ci_state"}


def use(monkeypatch, **kw) -> Settings:
    s = Settings(app_env="local", environment="development", **kw)
    monkeypatch.setattr(lmnop_router, "get_settings", lambda: s)
    service.clear_cache()
    return s


# ----------------------------------------------------------------- demo mode (contract shapes)


def test_demo_shapes_match_the_contract(auth_client: TestClient, monkeypatch):
    use(monkeypatch, cicd_demo_mode=True, database_url="")
    s = auth_client.get("/api/lmnop/summary").json()
    assert SUMMARY_KEYS <= set(s)
    assert set(s["totals"]) >= {"runs", "prs_opened", "prs_merged", "repos_touched"}
    assert set(s["today"]) >= {"date", "prs_opened", "repos_with_pr_today"}
    assert s["github_app"] == {"configured": True, "slug": "exowatt-lmnop"}
    assert RUN_KEYS <= set(s["last_run"])

    runs = auth_client.get("/api/lmnop/runs?limit=2").json()["runs"]
    assert len(runs) == 2 and all(RUN_KEYS <= set(r) for r in runs)
    assert {r["status"] for r in runs} <= {"running", "succeeded", "failed", "partial"}

    d = auth_client.get(f"/api/lmnop/runs/{runs[0]['id']}").json()
    assert RUN_KEYS | {"findings", "prs", "log"} <= set(d)
    assert all(set(x) == {"at", "msg"} for x in d["log"])

    f = auth_client.get("/api/lmnop/findings?window_days=7").json()
    assert {"generated_at", "window_days", "findings"} <= set(f)
    for x in f["findings"]:
        assert FINDING_KEYS <= set(x) and METRIC_KEYS <= set(x["metrics"])
        assert x["kind"] in ("flaky", "failing", "slow", "queue_hog")
        assert x["blocked_reason"] in (None, "pr_opened_today", "open_pr_exists")
        assert x["eligible_today"] == (x["blocked_reason"] is None)
        assert all(set(p) >= {"number", "status", "url"} for p in x["sample_pipelines"])

    prs = auth_client.get("/api/lmnop/prs").json()["prs"]
    assert prs and all(PR_KEYS <= set(p) for p in prs)
    assert {p["state"] for p in prs} <= {"open", "merged", "closed"}


def test_auth_required(client: TestClient):
    assert client.get("/api/lmnop/summary").status_code == 401


# ----------------------------------------------------------------- backronym


def test_backronym_never_returns_not(auth_client: TestClient):
    n = len(backronyms.entries())
    assert n >= 40
    for not_ in range(n):
        for _ in range(5):
            b = auth_client.get(f"/api/lmnop/backronym?not={not_}").json()
            assert b["index"] != not_
            assert b["words"][0] == "LMNOP" and b["text"].startswith("LMNOP ")
            assert set(b) == {"index", "text", "words"}
    assert auth_client.get("/api/lmnop/backronym").status_code == 200


def test_every_backronym_is_recursive():
    for i, e in enumerate(backronyms.entries()):
        assert e["words"][0] == "LMNOP", i
        assert " ".join(e["words"]) == e["text"] or e["text"].startswith(" ".join(e["words"])), i


# ----------------------------------------------------------------- not configured


def test_not_configured_renders(auth_client: TestClient, monkeypatch):
    use(monkeypatch, cicd_demo_mode=False, database_url="", woodpecker_url="", lmnop_app_id="", lmnop_app_key_b64="")
    r = auth_client.get("/api/lmnop/summary")
    assert r.status_code == 200
    s = r.json()
    assert s["github_app"]["configured"] is False and s["last_run"] is None
    assert s["totals"] == {"runs": 0, "prs_opened": 0, "prs_merged": 0, "prs_closed_stuck": 0, "repos_touched": 0}
    assert any("DATABASE_URL" in p for p in s["problems"])
    assert s["next_run_at"].endswith("09:00:00Z") or "T09:00:00" in s["next_run_at"]
    assert auth_client.get("/api/lmnop/runs").json() == {"runs": []}
    assert auth_client.get("/api/lmnop/prs").json() == {"prs": []}
    assert auth_client.get("/api/lmnop/runs/1").status_code == 404
    f = auth_client.get("/api/lmnop/findings").json()
    assert f["findings"] == [] and "WOODPECKER" in (f["problem"] or "")


def test_unreachable_database_still_renders(auth_client: TestClient, monkeypatch):
    use(monkeypatch, cicd_demo_mode=False, database_url="postgresql://nobody@127.0.0.1:1/none", woodpecker_url="")
    assert auth_client.get("/api/lmnop/summary").status_code == 200
    assert auth_client.get("/api/lmnop/runs").json() == {"runs": []}


def test_paused_has_no_next_run(auth_client: TestClient, monkeypatch):
    use(monkeypatch, cicd_demo_mode=False, database_url="", lmnop_enabled=False)
    s = auth_client.get("/api/lmnop/summary").json()
    assert s["enabled"] is False and s["next_run_at"] is None


# ----------------------------------------------------------------- DB-backed API

BASE = os.environ.get("CICD_TEST_DATABASE_URL")


@pytest.fixture()
def dsn():
    name = f"cicd_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    yield BASE.rsplit("/", 1)[0] + "/" + name
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.mark.skipif(not BASE, reason="CICD_TEST_DATABASE_URL not set (native PostgreSQL required)")
def test_store_backed_api(auth_client: TestClient, monkeypatch, dsn):
    st = LmnopStore(dsn)
    st.migrate()
    run = insert_run(st, now=datetime.now(UTC), trigger="cron")
    st.save_findings(
        run["id"],
        [
            {
                "repo": "o/r",
                "kind": "flaky",
                "score": 40.0,
                "headline": "h",
                "eligible_today": True,
                "blocked_reason": None,
                "metrics": {
                    "runs": 3,
                    "fail_rate": 0.3,
                    "flake_count": 2,
                    "p50_duration_s": 1,
                    "p95_duration_s": 2,
                    "queue_wait_p95_s": 1,
                    "ci_minutes": 3,
                    "worst_step": "test",
                },
                "sample_pipelines": [{"number": 1, "status": "failure", "url": "u"}],
            }
        ],
    )
    st.log(run["id"], "hello")
    with st.tx() as cur:
        cur.execute(
            """INSERT INTO lmnop_prs (repo, day, run_id, number, url, title, kinds, ci_state)
                       VALUES ('o/r', current_date, %s, 5, 'https://github.com/o/r/pull/5', 'LMNOP: x', '{flaky}',
                               'pending')""",
            (run["id"],),
        )
    st.finish_run(run["id"], status="succeeded", summary="## ok")
    use(monkeypatch, cicd_demo_mode=False, database_url=dsn, woodpecker_url="")
    s = auth_client.get("/api/lmnop/summary").json()
    assert s["last_run"]["id"] == run["id"] and s["last_run"]["prs_opened"] == 1
    assert s["totals"]["prs_opened"] == 1 and s["today"]["repos_with_pr_today"] == ["o/r"]
    d = auth_client.get(f"/api/lmnop/runs/{run['id']}").json()
    assert d["findings"][0]["repo"] == "o/r" and d["prs"][0]["number"] == 5 and d["prs"][0]["ci_state"] == "pending"
    assert [x["msg"] for x in d["log"]] == ["hello"]
    assert auth_client.get("/api/lmnop/prs").json()["prs"][0]["kinds"] == ["flaky"]


# ----------------------------------------------------------------- GitHub App client


def _pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


def test_github_app_installation_and_token_caching():
    calls: list[str] = []
    expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(f"{req.method} {req.url.path}")
        if req.url.path == "/repos/Exowatt-Labs/a/installation" or req.url.path == "/repos/Exowatt-Labs/b/installation":
            return httpx.Response(200, json={"id": 11})
        if req.url.path == "/repos/Nope/x/installation":
            return httpx.Response(404, json={"message": "Not Found"})
        if req.url.path == "/app/installations/11/access_tokens":
            return httpx.Response(201, json={"token": "ghs_secret", "expires_at": expires})
        if req.url.path == "/repos/Exowatt-Labs/a/pulls":
            assert req.headers["authorization"] == "Bearer ghs_secret"
            return httpx.Response(
                200,
                json=[
                    {"number": 1, "user": {"login": "exowatt-lmnop[bot]"}},
                    {"number": 2, "user": {"login": "someone"}},
                ],
            )
        return httpx.Response(404)

    gh = LmnopGitHub("https://api.github.test", "123", _pem(), "exowatt-lmnop", transport=httpx.MockTransport(handler))
    assert gh.token("Exowatt-Labs/a") == "ghs_secret"
    assert gh.token("Exowatt-Labs/b") == "ghs_secret"  # same owner: cached installation + token
    assert calls.count("POST /app/installations/11/access_tokens") == 1
    assert calls.count("GET /repos/Exowatt-Labs/a/installation") == 1
    assert [p["number"] for p in gh.bot_prs("Exowatt-Labs/a")] == [1]
    with pytest.raises(NotInstalled):
        gh.token("Nope/x")


def test_github_token_refreshes_near_expiry():
    n = {"mint": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/installation"):
            return httpx.Response(200, json={"id": 5})
        n["mint"] += 1
        soon = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()  # inside the 5-min margin
        return httpx.Response(201, json={"token": f"t{n['mint']}", "expires_at": soon})

    gh = LmnopGitHub("https://api.github.test", "1", _pem(), "s", transport=httpx.MockTransport(handler))
    assert gh.token("o/r") == "t1" and gh.token("o/r") == "t2"


def test_github_from_settings_unconfigured_and_ci_state():
    assert LmnopGitHub.from_settings(Settings(lmnop_app_id="", lmnop_app_key_b64="")) is None
    pem_b64 = base64.b64encode(_pem().encode()).decode()

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/installation"):
            return httpx.Response(200, json={"id": 5})
        if req.url.path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "t", "expires_at": "2099-01-01T00:00:00Z"})
        if req.url.path.endswith("/status"):
            return httpx.Response(200, json={"total_count": 1, "state": "success"})
        if req.url.path.endswith("/check-runs"):
            return httpx.Response(200, json={"check_runs": [{"status": "in_progress"}]})
        return httpx.Response(404)

    gh = LmnopGitHub.from_settings(
        Settings(lmnop_app_id="9", lmnop_app_key_b64=pem_b64), transport=httpx.MockTransport(handler)
    )
    assert gh is not None and gh.bot_login == "exowatt-lmnop[bot]"
    assert gh.ci_state("o/r", "abc") == "pending"
