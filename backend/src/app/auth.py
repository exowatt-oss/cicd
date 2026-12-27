"""Browser identity.

``CICD_AUTH_MODE``:

* ``forwarded`` (default): a forward-auth proxy in front of the console (oauth2-proxy,
  Authelia, Pomerium, nginx/auth_request, ...) signs people in and sets
  ``X-Auth-Request-Email`` (optional ``X-Auth-Request-User``, ``...-Preferred-Username``).
  Requests without it get a 401 carrying ``CICD_SIGN_IN_URL`` when set. Only ever expose the
  console through that proxy in this mode: the headers are trusted as-is.
* ``none``: every request is the local operator ``operator@localhost``. Use it for a
  single-operator install on a private network or behind a VPN.

Agents and scripts authenticate to ``/api/rr/*``, ``/api/roadrunner/*`` and MBS with their own
GitHub token instead (``app.mode_auth``, ``app.mbs.auth``). There is no in-app login: the
console is read-only over the CI systems and never stores a session.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, Request

from app.config import get_settings

OPERATOR_EMAIL = "operator@localhost"
EMAIL_HEADER = "x-auth-request-email"
USER_HEADER = "x-auth-request-user"
NAME_HEADER = "x-auth-request-preferred-username"


@dataclass(frozen=True)
class User:
    email: str
    name: str | None = None
    user_id: str | None = None
    picture: str | None = None
    # Service identities never pass for a person (lane changes, drills, overrides).
    is_bot: bool = False
    # A GitHub-actor form of the same person, and the bearer token it came from, when one was set.
    actor: object | None = None
    bearer_token: str | None = None


def require_user(request: Request) -> User:
    """The request's person, or a 401."""
    s = get_settings()
    if s.dev_bypass_auth and not s.is_prod:
        return User(email=s.dev_bypass_email, name=s.dev_bypass_name, user_id="dev-bypass")
    if s.auth_mode == "none":
        return User(email=OPERATOR_EMAIL, name="Operator", user_id="operator")
    email = (request.headers.get(EMAIL_HEADER) or "").strip()
    if not email:
        detail: dict = {"error": "not_signed_in", "message": "Sign in through the console's auth proxy."}
        if s.sign_in_url:
            detail["sign_in_url"] = s.sign_in_url
        raise HTTPException(401, detail)
    login = (request.headers.get(USER_HEADER) or "").strip() or None
    name = (request.headers.get(NAME_HEADER) or "").strip() or login
    return User(email=email, name=name, user_id=login or email)


def logout_url(redirect_to: str | None = None) -> str | None:
    """Where "Sign out" sends the browser: ``CICD_SIGN_OUT_URL`` (the proxy's sign-out
    endpoint) with ``redirect_to`` appended when it takes a ``rd`` parameter. None when unset."""
    s = get_settings()
    if not s.sign_out_url:
        return None
    if not redirect_to:
        return s.sign_out_url
    sep = "&" if "?" in s.sign_out_url else "?"
    return f"{s.sign_out_url}{sep}rd={redirect_to}"
