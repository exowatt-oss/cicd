"""Switchyard's read-only service identity (SWITCHYARD_READ_TOKEN; app.deps.get_current_user).

GET/HEAD with exactly that Bearer = the non-bot, non-admin reader switchyard@service.exowatt.com;
every other method with it falls through to the platform check and is rejected. DB-backed mode
cases need CICD_TEST_DATABASE_URL (native Postgres)."""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app import deps, mode_auth
from app.config import get_settings
from app.mode_auth import GITHUB_TOKEN_RE
from tests.test_lanes_api import lane_settings as lane_settings  # noqa: F401 — pytest fixture
from tests.test_mode_api import mode_env as mode_env  # noqa: F401 — pytest fixture

TOKEN = "sy_read_" + "Q2xhdWRlLXN3aXRjaHlhcmQtcmVhZC10b2tlbi0wMDA"  # 43 base64url chars
SVC_EMAIL = "service-reader@service.localhost"


def H(tok: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture()
def svc_token(monkeypatch):
    monkeypatch.setenv("SWITCHYARD_READ_TOKEN", TOKEN)
    get_settings.cache_clear()
    yield TOKEN
    monkeypatch.delenv("SWITCHYARD_READ_TOKEN")
    get_settings.cache_clear()


@pytest.fixture()
def no_svc_token(monkeypatch):
    monkeypatch.delenv("SWITCHYARD_READ_TOKEN", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _request(method: str, headers: dict[str, str]) -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "method": method, "path": "/api/auth/me", "headers": raw, "query_string": b""})


def test_token_shape_is_not_a_github_token():
    assert len(TOKEN) == len("sy_read_") + 43
    assert not GITHUB_TOKEN_RE.match(TOKEN)


def test_setting_is_secret(svc_token):
    s = get_settings()
    assert s.switchyard_read_token.get_secret_value() == TOKEN
    assert TOKEN not in repr(s) and "switchyard_read_token" not in s.model_dump()


def test_get_with_token_is_the_service_reader(client, svc_token):
    r = client.get("/api/auth/me", headers=H())
    assert r.status_code == 200, r.text
    assert r.json()["email"] == SVC_EMAIL
    assert r.json()["name"] == "Service reader"
    # An ordinary SSO-gated read (demo upstreams) works too.
    assert client.get("/api/overview", headers=H()).status_code == 200


@pytest.mark.parametrize("method", ["GET", "HEAD", "get", "head"])
def test_dependency_get_and_head(svc_token, method):
    user = deps.get_current_user(_request(method, H()))
    assert (user.email, user.name, user.user_id) == (SVC_EMAIL, "Service reader", "svc:reader")
    assert not user.is_bot and user.actor is None and user.bearer_token is None


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def test_dependency_other_methods_fall_through(svc_token, method):
    with pytest.raises(HTTPException) as e:
        deps.get_current_user(_request(method, H()))
    assert e.value.status_code == 401


@pytest.mark.parametrize(
    "headers",
    [
        H("sy_read_wrong"),
        H(TOKEN + "x"),
        H(TOKEN[:-1]),
        {"Authorization": f"Token {TOKEN}"},
        {"Authorization": TOKEN},
        {},
    ],
    ids=["wrong", "longer", "shorter", "token-scheme", "no-scheme", "none"],
)
def test_wrong_or_missing_token_is_401(client, svc_token, headers):
    assert client.get("/api/auth/me", headers=headers).status_code == 401


def test_token_unset_is_401(client, no_svc_token):
    assert client.get("/api/auth/me", headers=H()).status_code == 401
    with pytest.raises(HTTPException) as e:
        deps.get_current_user(_request("GET", H()))
    assert e.value.status_code == 401


def test_empty_bearer_never_matches_unset_token(client, no_svc_token):
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer "}).status_code == 401


WRITES = [
    ("post", "/api/roadrunner/mode", {"scope": "all", "mode": "gha", "reason": "switchyard write"}),
    ("post", "/api/roadrunner/mode/drill", {"repo": "Exowatt-Labs/sun-room", "kind": "gha_down", "minutes": 10}),
    ("post", "/api/roadrunner/repos", {"repo": "Exowatt-Labs/sun-room"}),
    ("delete", "/api/roadrunner/repos/Exowatt-Labs/sun-room", None),
    ("put", "/api/roadrunner/lanes/Exowatt-Labs/sun-room", {"mode": "gha_first", "reason": "switchyard write"}),
    ("put", "/api/roadrunner/primary-fallback/Exowatt-Labs/sun-room", {"mode": "gha_first", "reason": "sw write"}),
    ("post", "/api/roadrunner/lanes/Exowatt-Labs/sun-room/drill", {"minutes": 10, "reason": "switchyard write"}),
    ("post", "/api/outage/override", {"mode": "auto", "reason": "switchyard write"}),
    ("put", "/api/lmnop/schedule", {"enabled": False}),
    ("post", "/api/lmnop/run-now", None),
    ("delete", "/api/lmnop/run-now", None),
    ("put", "/api/mbs/v1/repos/Exowatt-Labs/sun-room", {"enabled": True}),
    ("post", "/api/mbs/v1/keys", {"public_key": "ssh-ed25519 AAAA", "name": "x"}),
]


@pytest.mark.parametrize(("method", "url", "body"), WRITES, ids=[f"{m} {u}" for m, u, _ in WRITES])
def test_writes_with_token_are_rejected(client, svc_token, method, url, body):
    kw = {"json": body} if body is not None else {}
    r = client.request(method.upper(), url, headers=H(), **kw)
    assert r.status_code == 401, (r.status_code, r.text)


def test_mode_actor_is_a_non_admin_person(svc_token, monkeypatch):
    s = get_settings().model_copy(update={"roadrunner_admins": f"admin@example.com,{SVC_EMAIL}"})
    monkeypatch.setattr(mode_auth, "get_settings", lambda: s)
    monkeypatch.setattr(mode_auth, "github_auth", lambda: pytest.fail("Switchyard token must not go to GitHub"))
    a = mode_auth.mode_actor(_request("GET", H()))
    assert (a.id, a.via) == (SVC_EMAIL, "sso")
    # Even listed as an admin it can never reach a write: writes don't authenticate at all.
    with pytest.raises(HTTPException) as e:
        mode_auth.mode_actor(_request("POST", H()))
    assert e.value.status_code == 401


def test_mode_get_without_db_is_not_403(client, svc_token):
    r = client.get("/api/roadrunner/mode", headers=H())
    assert r.status_code not in (401, 403), r.text  # 200 with a database, 503 without one


def test_mode_read_and_write_with_db(client, svc_token, mode_env):  # noqa: F811
    s, ticks = mode_env
    r = client.get("/api/roadrunner/mode", headers=H(), params={"repo": "Exowatt-Labs/sun-room"})
    assert r.status_code == 200, r.text
    r = client.post("/api/roadrunner/mode", headers=H(), json={"scope": "all", "mode": "gha", "reason": "x" * 10})
    assert r.status_code == 401, r.text
    assert ticks == []
