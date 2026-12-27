"""MBS (Merkle Build Service) identities (CONTRACT §2): one dependency routes by bearer shape.

* ``Bearer mbsjob_<job uuid>_<secret 32 hex>`` → T2 job (read-only: plan, pyz, blob proxy). The DB holds
  ``sha256(secret)``; valid while the job is ``dispatched``/``running`` and at most 2 h old.
* GitHub token shape (``mode_auth.GITHUB_TOKEN_RE``) → ``mode_auth.github_auth().actor()`` (GET /user + active
  membership of an ``RR_API_ORGS`` org, cached by HMAC of the token). Actor id ``github:<login>``.
* else platform SSO (``deps.get_current_user``); admin iff the e-mail is in ``ROADRUNNER_ADMINS``.

Tokens are never logged.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Request

from app.config import get_settings
from app.deps import get_current_user
from app.mbs.service import err
from app.mode_auth import GITHUB_TOKEN_RE, github_auth

JOB_RE = re.compile(r"^mbsjob_([0-9a-fA-F-]{32,36})_([0-9a-f]{32})$")
JOB_MAX_AGE = timedelta(hours=2)


@dataclass(frozen=True)
class MbsActor:
    id: str  # e-mail, "github:<login>" or "job:<uuid>"
    via: str  # "sso" | "github" | "job"
    admin: bool
    login: str | None = None
    email: str | None = None
    token: str | None = None  # the caller's GitHub token (reads fall back to it without the App)
    job: str | None = None

    def __repr__(self) -> str:  # never print the token
        return f"MbsActor(id={self.id!r}, via={self.via!r}, admin={self.admin})"


def _bearer(request: Request) -> str:
    scheme, _, tok = (request.headers.get("authorization") or "").partition(" ")
    return tok.strip() if scheme.lower() in ("bearer", "token") else ""


def job_actor(mbs, tok: str) -> MbsActor:
    m = JOB_RE.match(tok)
    if not m:
        raise err(401, "bad_job_token", "malformed MBS job token")
    job = mbs.store.job_get(m.group(1))
    secret_sha = hashlib.sha256(m.group(2).encode()).hexdigest()
    if job is None or not hmac.compare_digest(job["secret_sha256"], secret_sha):
        raise err(401, "bad_job_token", "unknown MBS job or wrong secret")
    created = job["created_at"]
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    if job["state"] not in ("dispatched", "running") or datetime.now(UTC) - created > JOB_MAX_AGE:
        raise err(401, "job_expired", "this MBS job is finished or older than 2 h")
    return MbsActor(id=f"job:{job['id']}", via="job", admin=False, job=job["id"])


def resolve_actor(request: Request, mbs) -> MbsActor:
    tok = _bearer(request)
    if tok.startswith("mbsjob_"):
        return job_actor(mbs, tok)
    if tok and GITHUB_TOKEN_RE.match(tok):
        a = github_auth().actor(tok)
        login = a.id.split(":", 1)[1]
        return MbsActor(id=a.id, via="github", admin=a.admin, login=login, token=tok)
    user = get_current_user(request)
    s = get_settings()
    admins = {x.strip().lower() for x in s.roadrunner_admins.split(",") if x.strip()}
    email = (user.email or "").lower()
    return MbsActor(id=email, via="sso", admin=email in admins, email=email)


def require_person(a: MbsActor) -> None:
    if a.via == "job":
        raise err(403, "forbidden", "MBS job tokens may only read the job plan, the CLI and blobs")


def require_github(a: MbsActor) -> None:
    if a.via != "github":
        raise err(
            403,
            "github_token_required",
            "this call needs your GitHub identity: `Authorization: Bearer $(gh auth token)` (the mbs CLI does this)",
        )


def require_admin(a: MbsActor) -> None:
    """Repo opt-in writes: a cicd admin, signed in (``ROADRUNNER_ADMINS`` e-mails) or by GitHub token (the same
    policy as `gh rr mode` writes: ``ROADRUNNER_ADMIN_LOGINS``, an owner of ``ROADRUNNER_ORG`` or an active member of
    ``ROADRUNNER_ADMIN_TEAM``), so `mbs repo enable` works from the CLI as well as the MBS page."""
    if a.via not in ("sso", "github") or not a.admin:
        how = (
            "ROADRUNNER_ADMIN_LOGINS, an owner of the org, or ROADRUNNER_ADMIN_TEAM"
            if a.via == "github"
            else "ROADRUNNER_ADMINS"
        )
        raise err(403, "needs_admin", f"{a.id} may list MBS repos; opting a repo in or out is for cicd admins ({how})")
