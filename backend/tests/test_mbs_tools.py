"""MBS (Merkle Build Service) pinned tool archives: the template's Verus zip is mirrored from an enabled repo's
``verus-dist/*`` release asset into the CAS on first request and served unauthenticated as a 307 to its CAS copy;
nothing else is reachable through it, and T0b does not ask the client to upload a mirrored archive."""

from __future__ import annotations

import gzip
import hashlib
import os
import uuid

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.conninfo import make_conninfo

from app.main import app
from app.mbs import poller, tools
from app.mbs import s3 as S3
from app.mbs.github import GitHubError, MbsGitHub
from app.mbs.memstore import MemStore
from tests.fixtures.mbs import world as W

PG = os.environ.get("CICD_TEST_DATABASE_URL")

ZIP = b"PK\x03\x04 pretend verus-x86-linux.zip" * 1000
SHA = hashlib.sha256(ZIP).hexdigest()


def _releases(digest: str = SHA, tag: str = "verus-dist/0.2026.10.23.32dede6"):
    return [
        {"tag_name": "v1.0.0", "assets": [{"id": 1, "name": "bingo", "digest": "sha256:" + "ab" * 32, "size": 3}]},
        {"tag_name": tag, "assets": [{"id": 42, "name": "verus.zip", "digest": "sha256:" + digest, "size": len(ZIP)}]},
    ]


@pytest.fixture(params=["mem", "pg"])
def store(request):
    if request.param == "mem":
        yield MemStore()
        return
    if not PG:
        pytest.skip("CICD_TEST_DATABASE_URL not set (native Postgres)")
    from app.mbs.store import PgStore

    name = f"mbs_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(PG, autocommit=True, connect_timeout=10) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    s = PgStore(make_conninfo(PG, dbname=name))
    s.migrate()
    yield s
    with psycopg.connect(PG, autocommit=True, connect_timeout=10) as c:
        c.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture()
def env(monkeypatch, store):
    monkeypatch.setattr(poller, "start", lambda app_, s: None)
    tools._index.clear()
    mbs = W.make_mbs(store)
    calls = {"list": 0, "download": 0}

    def releases(repo, **_kw):
        calls["list"] += 1
        return _releases(**calls.get("rel_kw", {}))

    def release_asset(repo, asset_id, max_bytes=0):
        calls["download"] += 1
        assert (repo, asset_id) == (W.REPO, 42)
        return calls.get("body", ZIP)

    mbs.gh.releases = releases
    mbs.gh.release_asset = release_asset
    with TestClient(app) as c:
        app.state.mbs = mbs
        try:
            yield c, mbs, calls
        finally:
            del app.state.mbs
            tools._index.clear()


def test_pinned_tool_is_mirrored_once_and_redirected(env):
    c, mbs, calls = env
    r = c.get(f"/api/mbs/v1/artifacts/blob/{SHA}", follow_redirects=False)
    assert r.status_code == 307, r.text
    assert r.headers["x-mbs-sha256"] == SHA
    assert S3.cas_key(SHA) in r.headers["location"]
    assert mbs.s3.get(S3.cas_key(SHA)) == ZIP
    row = [a for a in mbs.store.artifacts_by_sha(SHA) if a["kind"] == "tool"][0]
    assert row["repo"] == W.REPO and row["tree"] == "verus-dist/0.2026.10.23.32dede6/verus.zip"
    # served from the CAS copy afterwards: no second listing or download
    assert c.get(f"/api/mbs/v1/artifacts/blob/{SHA.upper()}", follow_redirects=False).status_code == 307
    assert calls == {"list": 1, "download": 1}
    # a tool row is not a release artifact
    assert mbs.store.artifact_get(W.REPO, "verus-dist/0.2026.10.23.32dede6/verus.zip") is None


@pytest.mark.parametrize(
    "case",
    ["unknown_sha", "not_a_tool_tag", "bytes_differ", "repo_disabled", "garbage"],
)
def test_only_pinned_tool_archives_are_served(env, case):
    c, mbs, calls = env
    sha = SHA
    if case == "unknown_sha":
        sha = "cd" * 32
    elif case == "not_a_tool_tag":
        calls["rel_kw"] = {"tag": "v2.0.0"}
    elif case == "bytes_differ":
        calls["body"] = ZIP + b"x"
    elif case == "repo_disabled":
        mbs.store.put_repo(W.REPO, False, "main", True, "admin@exowatt.com")
    elif case == "garbage":
        sha = "zz" * 32
    r = c.get(f"/api/mbs/v1/artifacts/blob/{sha}", follow_redirects=False)
    assert r.status_code == 404, (case, r.status_code, r.text)
    assert mbs.s3.get(S3.cas_key(SHA)) is None
    assert not [a for a in mbs.store.artifacts_by_sha(SHA) if a["kind"] == "tool"]


def test_unknown_shas_cost_one_cached_listing(env):
    c, _, calls = env
    for i in range(5):
        assert c.get(f"/api/mbs/v1/artifacts/blob/{i:02d}" + "e" * 62, follow_redirects=False).status_code == 404
    assert calls["list"] == 1 and calls["download"] == 0


def test_declared_reads_the_template_pin():
    assert tools.declared({"verus": {"asset_sha256": SHA.upper()}}) == [SHA]
    assert tools.declared({"verus": {"asset_sha256": "nope"}}) == []
    assert tools.declared({}) == [] and tools.declared(None) == []


def test_release_asset_follows_the_signed_redirect_without_credentials():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.host, req.headers.get("authorization"), req.headers.get("accept")))
        if req.url.host == "api.github.com":
            return httpx.Response(302, headers={"location": "https://objects.githubusercontent.com/x?sig=1"})
        return httpx.Response(200, content=ZIP)

    gh = MbsGitHub(
        app_auth=lambda repo: {"Authorization": "Bearer app"},
        http=httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False),
    )
    assert gh.release_asset("o/r", 42) == ZIP
    assert seen[0] == ("api.github.com", "Bearer app", "application/octet-stream")
    assert seen[1][:2] == ("objects.githubusercontent.com", None)


def test_a_client_uploaded_gzip_copy_is_served_raw(env):
    c, mbs, calls = env
    mbs.s3.put(S3.cas_key(SHA), gzip.compress(ZIP, 1), "application/octet-stream")
    assert c.get(f"/api/mbs/v1/artifacts/blob/{SHA}", follow_redirects=False).status_code == 307
    assert mbs.s3.get(S3.cas_key(SHA)) == ZIP
    assert calls["download"] == 0


@pytest.mark.parametrize("stored", [b"not it", gzip.compress(ZIP, 1)[:40] + b"\xff" * 64])
def test_a_corrupt_cas_copy_is_replaced_from_the_release(env, stored):
    c, mbs, calls = env
    mbs.s3.put(S3.cas_key(SHA), stored, "application/octet-stream")
    assert c.get(f"/api/mbs/v1/artifacts/blob/{SHA}", follow_redirects=False).status_code == 307
    assert mbs.s3.get(S3.cas_key(SHA)) == ZIP
    assert calls["download"] == 1


def test_a_gzip_copy_uploaded_after_mirroring_is_normalized_again(env):
    c, mbs, calls = env
    assert c.get(f"/api/mbs/v1/artifacts/blob/{SHA}", follow_redirects=False).status_code == 307
    mbs.s3.put(S3.cas_key(SHA), gzip.compress(ZIP, 1), "application/octet-stream")  # a late client upload
    assert c.get(f"/api/mbs/v1/artifacts/blob/{SHA}", follow_redirects=False).status_code == 307
    assert mbs.s3.get(S3.cas_key(SHA)) == ZIP
    assert calls["download"] == 1
    assert len([a for a in mbs.store.artifacts_by_sha(SHA) if a["kind"] == "tool"]) == 1


def test_a_failing_download_is_a_miss_not_a_500(env):
    c, mbs, calls = env

    def boom(repo, asset_id, max_bytes=0):
        raise GitHubError("release asset: HTTP 404", 404)

    mbs.gh.release_asset = boom
    assert c.get(f"/api/mbs/v1/artifacts/blob/{SHA}", follow_redirects=False).status_code == 404
    assert tools.ensure(mbs, SHA) is None


def test_a_failing_listing_keeps_the_last_index_for_another_ttl(env, monkeypatch):
    c, mbs, calls = env
    assert c.get(f"/api/mbs/v1/artifacts/blob/{'cd' * 32}", follow_redirects=False).status_code == 404
    clock = [tools.time.monotonic() + tools.LIST_TTL_S + 1]
    monkeypatch.setattr(tools.time, "monotonic", lambda: clock[0])

    def down(repo, **_kw):
        calls["list"] += 1
        raise GitHubError("HTTP 502", 502)

    mbs.gh.releases = down
    assert c.get(f"/api/mbs/v1/artifacts/blob/{SHA}", follow_redirects=False).status_code == 307  # last listing
    for i in range(3):
        assert c.get(f"/api/mbs/v1/artifacts/blob/{i:02d}" + "f" * 62, follow_redirects=False).status_code == 404
    assert calls["list"] == 2


# ------------------------------------------------------------------ test fixtures (template ``tests.fixtures``)
FX = b"\x7fELF previous hypergoose" * 100
FX_SHA = hashlib.sha256(FX).hexdigest()


@pytest.fixture(autouse=False)
def offline(monkeypatch):
    """No test reaches the internet: a public fetch that is not stubbed fails."""

    def boom(url, max_bytes=0):
        raise AssertionError(f"unexpected network fetch of {url}")

    monkeypatch.setattr(tools, "_https_get", boom)


def test_fixture_from_a_github_release_of_an_enabled_repo(env, offline):
    _c, mbs, calls = env
    seen = []

    def releases(repo, **_kw):
        calls["list"] += 1
        return [{"tag_name": "fixtures/1", "assets": [{"id": 7, "name": "prev", "size": len(FX)}]}]

    def release_asset(repo, asset_id, max_bytes=0):
        seen.append((repo, asset_id))
        return FX

    mbs.gh.releases, mbs.gh.release_asset = releases, release_asset
    fx = {"sha256": FX_SHA, "mirror": f"https://github.com/{W.REPO}/releases/download/fixtures/1/prev"}
    assert tools.ensure_fixture(mbs, FX_SHA, fx, W.REPO)
    assert mbs.s3.get(S3.cas_key(FX_SHA)) == FX and seen == [(W.REPO, 7)]
    assert tools.ensure_fixture(mbs, FX_SHA, fx, W.REPO) and seen == [(W.REPO, 7)]  # in the CAS: no second fetch


def test_fixture_refusals_fall_back_to_the_client(env, monkeypatch):
    _c, mbs, _calls = env
    # a release of a repo MBS does not serve is not fetched with the server's credentials; its public download URL
    # is tried like any URL (here: refused, the host is not public)
    monkeypatch.setattr(tools, "_public_https", lambda url: False)
    fx = {"sha256": FX_SHA, "mirror": "https://github.com/someone/else/releases/download/t/prev"}
    assert not tools.ensure_fixture(mbs, FX_SHA, fx, W.REPO)
    # http, loopback and private addresses are never fetched (no requests into the lab network)
    monkeypatch.undo()
    for url in (
        "http://127.0.0.1:8765/prev",
        "https://127.0.0.1/prev",
        "https://192.0.2.3/prev",
        "https://user:pw@example.com/prev",
    ):
        assert not tools._public_https(url), url
        assert not tools.ensure_fixture(mbs, FX_SHA, {"sha256": FX_SHA, "url": url}, W.REPO)
    # wrong bytes are never stored
    monkeypatch.setattr(tools, "_https_get", lambda url, max_bytes=0: b"other bytes")
    assert not tools.ensure_fixture(mbs, FX_SHA, {"sha256": FX_SHA, "url": "https://example.com/prev"}, W.REPO)
    assert mbs.s3.head(S3.cas_key(FX_SHA)) is None
    monkeypatch.setattr(tools, "_https_get", lambda url, max_bytes=0: FX)
    assert tools.ensure_fixture(mbs, FX_SHA, {"sha256": FX_SHA, "url": "https://example.com/prev"}, W.REPO)
    assert mbs.s3.get(S3.cas_key(FX_SHA)) == FX


def test_t0b_does_not_ask_for_a_mirrored_fixture(env, monkeypatch):
    """A test fixture the server can fetch is not in the client's upload list (the Verus zip rule, for fixtures)."""
    from tests.test_mbs_flow import _register_alice
    from tests.test_mbs_tests_flow import _submit

    c, mbs, _calls = env
    monkeypatch.setattr("app.mbs.auth.github_auth", W.fake_github_auth())
    h = W.TestsHead("aa" * 20)
    mbs.gh.heads[h.head] = h
    mbs.gh.pr_head = h.head
    fx_sha = h.template["tests"]["fixtures"]["previous_bin"]["sha256"]
    got = []
    monkeypatch.setattr(tools, "ensure_fixture", lambda m, sha, fx, repo: got.append((sha, repo)) or True)
    _register_alice(c)
    s = _submit(c, h)
    by = {n["key"]: n for n in h.nodes}
    from mbs import wire

    r = c.put(
        f"/api/mbs/v1/submissions/{s['id']}/frontier",
        content=wire.pack_frontier([by[k] for k in s["frontier_keys"]]),
        headers=W.auth(W.ALICE_TOK),
    )
    assert r.status_code == 200, r.text
    missing = {m["sha256"] for m in r.json()["missing"]}
    assert got == [(fx_sha, W.REPO)] and fx_sha not in missing and missing
