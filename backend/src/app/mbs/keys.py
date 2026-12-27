"""MBS (Merkle Build Service) signing keys (DECISIONS-ORCH B1, CONTRACT-CHANGES C1/C3).

``allowed_signers(login)`` = active rows of ``mbs_signing_keys`` for the login ∪ the login's GitHub SSH *signing*
keys (``GET /users/<login>/ssh_signing_keys``, cached 10 min, stale ≤ 24 h on GitHub errors). Developers without a
GitHub signing key register one with ``mbs keys register`` (``POST /keys``, GitHub-token auth).
"""

from __future__ import annotations

import structlog

from app.mbs import schemas as S
from app.mbs import sshsig
from app.mbs.auth import MbsActor, require_github
from app.mbs.service import Mbs, err, iso

log = structlog.get_logger("mbs.keys")
EXOWATT_DOMAINS = ("@exowatt.com",)


def _out(row: dict, can_revoke: bool) -> S.KeyOut:
    return S.KeyOut(
        id=row["id"],
        login=row["login"],
        key_type=row["key_type"],
        fingerprint=row["fingerprint"],
        title=row.get("title"),
        source="mbs",
        created_at=iso(row.get("created_at")),
        revoked_at=iso(row.get("revoked_at")),
        can_revoke=can_revoke and row.get("revoked_at") is None,
    )


def may_revoke(actor: MbsActor, row: dict) -> bool:
    if actor.via == "job":
        return False
    if actor.admin:
        return True
    if actor.via == "github" and actor.login and actor.login.lower() == row["login"].lower():
        return True
    return bool(actor.via == "sso" and actor.email and (row.get("email") or "").lower() == actor.email.lower())


def github_keys(mbs: Mbs, login: str, user_token: str | None = None) -> list[sshsig.PublicKey]:
    if mbs.gh is None:
        return []
    out = []
    for k in mbs.gh.signing_keys(login, user_token=user_token):
        try:
            out.append(sshsig.parse_public_key(k["key"]))
        except sshsig.SshSigError:
            continue
    return out


def allowed_signers(mbs: Mbs, login: str, user_token: str | None = None) -> list[sshsig.PublicKey]:
    keys = []
    for r in mbs.store.keys_active(login):
        try:
            keys.append(sshsig.parse_public_key(r["key"]))
        except sshsig.SshSigError:
            continue
    try:
        keys += github_keys(mbs, login, user_token)
    except Exception as e:  # noqa: BLE001 - GitHub down and no cached copy: registered keys still work
        log.warning("github_signing_keys_unavailable", login=login, error=type(e).__name__)
    return keys


def register(mbs: Mbs, actor: MbsActor, body: S.KeyIn) -> tuple[S.KeyOut, bool]:
    require_github(actor)
    line = (body.key or body.public_key or "").strip()
    if not line:
        raise err(400, "bad_request", "body needs `key`: one OpenSSH public key line (`ssh-ed25519 AAAA… comment`)")
    try:
        pk = sshsig.parse_public_key(line)
    except sshsig.SshSigError as e:
        raise err(400, e.code, e.message) from None
    login = actor.login or ""
    others = [r for r in mbs.store.key_active_by_fp(pk.fingerprint) if r["login"].lower() != login.lower()]
    if others:
        raise err(409, "key_in_use", f"{pk.fingerprint} is registered to another GitHub login; revoke it there first")
    email = None
    if mbs.gh is not None and actor.token:
        orgs = [o.strip() for o in mbs.settings.rr_api_orgs.split(",") if o.strip()]
        try:
            found = mbs.gh.exowatt_emails(login, actor.token, orgs, EXOWATT_DOMAINS)
            email = found[0] if found else None
        except Exception:  # noqa: BLE001 - best effort
            email = None
    title = (body.title or pk.comment or "").strip()[:100] or None
    row, created = mbs.store.keys_add(
        {
            "login": login,
            "key": pk.line,
            "key_type": pk.key_type,
            "fingerprint": pk.fingerprint,
            "title": title,
            "email": email,
            "created_by": actor.id,
        }
    )
    log.info("key_registered" if created else "key_already_registered", login=login, fingerprint=pk.fingerprint)
    return _out(row, True), created


def listing(mbs: Mbs, actor: MbsActor, login: str | None) -> S.KeysOut:
    if actor.via == "job":
        raise err(403, "forbidden", "job tokens cannot list keys")
    rows: list[dict]
    who: str | None = None
    if login:
        own = actor.via == "github" and actor.login and actor.login.lower() == login.lower()
        if not own and not actor.admin:
            raise err(403, "forbidden", "listing another login's keys is for cicd admins")
        rows, who = mbs.store.keys_list(login=login), login
    elif actor.via == "github":
        rows, who = mbs.store.keys_list(login=actor.login), actor.login
    elif actor.admin:
        rows = mbs.store.keys_list()
        mine = [r for r in rows if (r.get("email") or "").lower() == (actor.email or "")]
        who = mine[0]["login"] if mine else None
    else:
        rows = mbs.store.keys_list(email=actor.email or "")
        who = rows[0]["login"] if rows else None
    keys = [_out(r, may_revoke(actor, r)) for r in rows]
    if who:
        try:
            for k in mbs.gh.signing_keys(who, user_token=actor.token) if mbs.gh is not None else []:
                try:
                    pk = sshsig.parse_public_key(k["key"])
                    kt = pk.key_type
                    fp = pk.fingerprint
                except sshsig.SshSigError as e:
                    kt, fp = (k["key"].split(" ", 1)[0] if k.get("key") else "?"), f"unsupported: {e.code}"
                keys.append(
                    S.KeyOut(
                        id=None,
                        login=who,
                        key_type=kt,
                        fingerprint=fp,
                        title=k.get("title"),
                        source="github",
                        created_at=k.get("created_at"),
                        revoked_at=None,
                        can_revoke=False,
                    )
                )
        except Exception as e:  # noqa: BLE001 - GitHub keys are informational here
            log.warning("github_signing_keys_unavailable", login=who, error=type(e).__name__)
    return S.KeysOut(login=who, admin=actor.admin, keys=keys)


def revoke(mbs: Mbs, actor: MbsActor, key_id: str) -> dict | None:
    row = mbs.store.key_get(key_id)
    if row is None:
        raise err(404, "not_found", f"no registered MBS signing key {key_id}")
    if not may_revoke(actor, row):
        return None
    return mbs.store.key_revoke(key_id, actor.id)
