"""Identity + hub dependencies.

Browser identity comes from the forward-auth proxy and lands in ``app.auth`` (``CICD_AUTH_MODE``).
There is no in-app login and no session: this app is a read-only console over CI systems.

Service readers: ``SERVICE_READ_TOKEN`` (Bearer, GET/HEAD only) authenticates server-to-server
reads as a non-bot person. Any other method carrying it falls through to the normal check, which
rejects it.
"""

from __future__ import annotations

import hmac

from fastapi import Request

from app.auth import User as PlatformUser
from app.auth import require_user as platform_require_user
from app.config import get_settings
from app.upstreams.hub import Hub

SERVICE_READ_METHODS = frozenset({"GET", "HEAD"})
SERVICE_READER = PlatformUser(email="service-reader@service.localhost", name="Service reader", user_id="svc:reader")


def _service_reader(request: Request, token: str) -> PlatformUser | None:
    """The service read identity iff this is a GET/HEAD carrying exactly its Bearer token."""
    if not token or request.method.upper() not in SERVICE_READ_METHODS:
        return None
    scheme, _, presented = (request.headers.get("authorization") or "").partition(" ")
    if scheme.lower() != "bearer":
        return None
    if hmac.compare_digest(presented.strip().encode(), token.encode()):
        return SERVICE_READER
    return None


def get_current_user(request: Request) -> PlatformUser:
    """Signed-in person, or 401. DEV_BYPASS_AUTH is local-only (off in prod)."""
    settings = get_settings()
    svc = _service_reader(request, settings.switchyard_read_token.get_secret_value())
    if svc is not None:
        return svc
    return platform_require_user(request)


def get_hub(request: Request) -> Hub:
    return request.app.state.hub
