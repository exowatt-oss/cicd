"""Shared fixtures. No database: the app is a read-only proxy over CI upstreams.

Auth runs the real `app.auth` path in forwarded mode so `X-Auth-Request-Email` stands in for
the auth proxy.
"""

from __future__ import annotations

import os

os.environ.setdefault("APP_ENV", "local")
os.environ.setdefault("ENVIRONMENT", "development")
os.environ.setdefault("DEV_BYPASS_AUTH", "false")
os.environ.setdefault("CICD_DEMO_MODE", "true")

from collections.abc import Generator  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

AUTH = {"X-Auth-Request-Email": "dev@exowatt.com", "X-Auth-Request-User": "dev"}


@pytest.fixture()
def client() -> Generator[TestClient, None, None]:
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def auth_client(client: TestClient) -> TestClient:
    client.headers.update(AUTH)
    return client
