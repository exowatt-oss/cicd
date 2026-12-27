"""Read-only views for the MBS (Merkle Build Service) UI and CLI (CONTRACT-CHANGES C8).

* ``record_client`` — the "CLI connected" fact behind the setup checklist: a throttled upsert of
  ``mbs_clients`` for every request from the ``mbs`` CLI (User-Agent ``mbs/<v>``, or ``mbs-rs/<v>`` for the native
  binary) with a GitHub token.
* ``setup`` — the five-step "Get started" checklist for one GitHub login.
* ``progress`` — where a submission is right now: stages, T2 job state, elapsed and a time-based estimate.

Nothing here changes a submission, a job or the ledger.
"""

from __future__ import annotations

import re
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any

import structlog

from app.mbs import schemas as S
from app.mbs.service import Mbs, iso
from app.mbs.store import TERMINAL as TERMINAL_STATES

log = structlog.get_logger("mbs")

SEEN_EVERY_S = 60.0
EMAIL_EVERY_S = 86400.0
T2_OVERHEAD_S = 60.0
UA_RE = re.compile(r"^mbs(-rs)?/(\S+)")  # the zipapp CLI (mbs/<v>) or the native binary (mbs-rs/<v>)

_seen: dict[str, float] = {}
_seen_lock = threading.Lock()
_est: OrderedDict[str, tuple[float | None, list[dict]]] = OrderedDict()
_est_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(v: Any) -> datetime | None:
    if not isinstance(v, datetime):
        return None
    return v if v.tzinfo else v.replace(tzinfo=UTC)


# ------------------------------------------------------------------ CLI last-seen
def record_client(mbs: Mbs, login: str | None, token: str | None, user_agent: str | None) -> None:
    """Best effort; never raises. Only the ``mbs`` CLI counts (``curl`` fetching install.sh does not)."""
    m = UA_RE.match(user_agent or "")
    if not login or not m:
        return
    k = login.lower()
    t = time.monotonic()
    with _seen_lock:
        if t - _seen.get(k, -1e9) < SEEN_EVERY_S:
            return
        _seen[k] = t
    try:
        mbs.store.client_seen(k, (("rs-" if m.group(1) else "") + m.group(2))[:40])
        row = mbs.store.client_get(k) or {}
    except Exception as e:  # noqa: BLE001 - a bookkeeping write must never fail the request
        log.warning("mbs_client_seen_failed", login=k, error=str(e)[:200])
        return
    checked = _aware(row.get("email_checked_at"))
    if mbs.gh is not None and token and (checked is None or (_now() - checked).total_seconds() > EMAIL_EVERY_S):
        _spawn(_lookup_email, mbs, k, token)


def _spawn(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True, name="mbs-client-email").start()


def _lookup_email(mbs: Mbs, login: str, token: str) -> None:
    from app.mbs.keys import EXOWATT_DOMAINS

    try:
        orgs = [o.strip() for o in mbs.settings.rr_api_orgs.split(",") if o.strip()]
        found = mbs.gh.exowatt_emails(login, token, orgs, EXOWATT_DOMAINS)
        mbs.store.client_set_email(login, found[0] if found else None)
    except Exception as e:  # noqa: BLE001
        log.warning("mbs_client_email_failed", login=login, error=str(e)[:200])


def linked_login(mbs: Mbs, actor) -> tuple[str | None, str | None]:
    """(login, how) for the caller: the token's login, or the login linked to the SSO e-mail."""
    if actor.via == "github" and actor.login:
        return actor.login, "token"
    email = (actor.email or "").lower()
    if not email:
        return None, None
    try:
        row = mbs.store.client_by_email(email)
        if row:
            return row["login"], "email"
        keys = mbs.store.keys_list(email=email)
        if keys:
            return keys[0]["login"], "email"
        login = _login_by_commits(mbs, email)
        if login:
            return login, "email"
    except Exception as e:  # noqa: BLE001
        log.warning("mbs_link_failed", error=str(e)[:200])
    return None, None


_by_email: dict[str, tuple[float, str | None]] = {}
_by_email_lock = threading.Lock()
BY_EMAIL_TTL_S = 3600


def _login_by_commits(mbs: Mbs, email: str) -> str | None:
    """GitHub-verified e-mail → login via commit search, cached an hour per e-mail (hits and misses)."""
    if mbs.gh is None or not hasattr(mbs.gh, "login_for_email"):
        return None
    t = time.monotonic()
    with _by_email_lock:
        hit = _by_email.get(email)
        if hit and t - hit[0] < BY_EMAIL_TTL_S:
            return hit[1]
    repo = next((r["repo"] for r in mbs.store.repos() if r.get("enabled")), None)
    try:
        login = mbs.gh.login_for_email(email, repo)
    except Exception as e:  # noqa: BLE001 - a lookup that fails is retried after the TTL
        log.warning("mbs_login_by_commits_failed", error=str(e)[:200])
        login = None
    with _by_email_lock:
        _by_email[email] = (t, login)
        while len(_by_email) > 512:
            _by_email.pop(next(iter(_by_email)))
    return login


# ------------------------------------------------------------------ setup checklist
def setup(mbs: Mbs, actor, login_param: str | None = None) -> S.SetupOut:
    if login_param and actor.via != "github":
        login, how = login_param.strip().lstrip("@"), "param"
    else:
        login, how = linked_login(mbs, actor)
    repos = [r["repo"] for r in mbs.store.repos() if r.get("enabled")]
    steps: dict[str, S.SetupStep] = {
        i: S.SetupStep(id=i, done=False) for i in ("cli", "key", "repo", "submit", "accepted")
    }
    if repos:
        steps["repo"] = S.SetupStep(id="repo", done=True, detail=", ".join(r.split("/")[-1] for r in repos))
    latest = None
    if login:
        c = mbs.store.client_get(login)
        if c:
            steps["cli"] = S.SetupStep(
                id="cli",
                done=True,
                at=iso(c.get("last_seen")),
                detail=f"mbs {c['version']}" if c.get("version") else None,
            )
        keys = mbs.store.keys_active(login)
        if keys:
            k = max(keys, key=lambda r: _aware(r.get("created_at")) or _now())
            steps["key"] = S.SetupStep(id="key", done=True, at=iso(k.get("created_at")), detail=k["fingerprint"])
        elif mbs.gh is not None:
            try:
                gk = mbs.gh.signing_keys(login, user_token=actor.token)
                if gk:
                    steps["key"] = S.SetupStep(id="key", done=True, detail="GitHub signing key")
            except Exception:  # noqa: BLE001 - GitHub is optional here
                pass
        mine = mbs.store.sub_list(signer=login, limit=1)
        if mine:
            latest = mbs.summary(mine[0])
            steps["submit"] = S.SetupStep(id="submit", done=True, at=latest.created_at, ref=latest.id)
        acc = mbs.store.sub_list(signer=login, state="accepted", limit=1)
        if acc:
            steps["accepted"] = S.SetupStep(
                id="accepted", done=True, at=iso(acc[0].get("finished_at")), ref=acc[0]["id"]
            )
    out = list(steps.values())
    return S.SetupOut(
        login=login,
        linked=how if login else None,
        steps=out,
        done=sum(1 for s in out if s.done),
        total=len(out),
        repos=repos,
        latest=latest,
    )


# ------------------------------------------------------------------ live progress
STAGES = ("t0a", "t1", "t0b", "upload", "t2", "ledger")
_MS_FIELD = {"t0a": "t0_ms", "t1": "t1_ms", "t0b": "t0b_ms", "upload": "upload_ms", "t2": "t2_wall_ms"}
_ACTIVE_AT = {"needs_frontier": "t0b", "needs_blobs": "upload", "verifying": "t2"}
_JOB = {"dispatched": "queued", "running": "running", "done": "done", "failed": "failed"}


def _failed_stage(r: dict) -> str:
    tier = (r.get("reject_tier") or "").upper()
    if tier == "T0A":
        return "t0a"
    if tier == "T0B":
        return "t0b"
    if tier == "T0":
        return "t0b" if r.get("t1_ms") is not None else "t0a"
    if tier == "T1":
        return "t1"
    if tier in ("UPLOAD", "BLOBS"):
        return "upload"
    if tier == "T2":
        return "t2"
    for s in STAGES[:-1]:
        if r.get(_MS_FIELD[s]) is None:
            return s
    return "ledger"


def _label(n: dict) -> str:
    """A node name a person can tell apart: `rustc bingo (lib)` / `(bin)` / `(test)` rather than the DAG's
    `rustc:bingo:<first -C flag>`, which is the same for every unit of a crate."""
    from mbs import dagutil as D

    kind = n.get("kind") or "?"
    args = list((n.get("cmd") or {}).get("args") or [])
    crate = D.arg_value(args, "--crate-name")
    if kind in ("rustc", "clippy") and crate:
        unit = "test" if "--test" in args else D.arg_value(args, "--crate-type") or ""
        return f"{kind} {crate}" + (f" ({unit})" if unit else "")
    try:
        return D.node_name(n)
    except (KeyError, TypeError):
        return kind


def _named(pairs: list[tuple[dict, float]]) -> list[dict]:
    seen: dict[str, int] = {}
    out = []
    for n, s in pairs:
        name = _label(n)
        seen[name] = seen.get(name, 0) + 1
        out.append(
            {"name": name if seen[name] == 1 else f"{name} #{seen[name]}", "kind": n.get("kind") or "?", "secs": s}
        )
    return out


def _estimate(mbs: Mbs, sub_id: str, parallel: int) -> tuple[float | None, list[dict]]:
    """(estimated T2 wall ms, the 5 slowest frontier nodes by local time) from the frontier bundle; cached."""
    with _est_lock:
        if sub_id in _est:
            _est.move_to_end(sub_id)
            return _est[sub_id]

    from app.mbs.api_t0t1 import load_frontier

    est: float | None = None
    slow: list[dict] = []
    try:
        nodes = load_frontier(mbs, sub_id)
        secs = [(float(n.get("secs_local") or 0), n) for n in nodes]
        if secs:
            total = sum(s for s, _ in secs)
            longest = max(s for s, _ in secs)
            if total > 0:
                est = (max(longest, total / max(1, parallel)) + T2_OVERHEAD_S) * 1000
            secs.sort(key=lambda x: -x[0])
            slow = _named([(n, s) for s, n in secs[:5] if s > 0])
    except Exception as e:  # noqa: BLE001 - the estimate is decoration
        log.warning("mbs_estimate_failed", sub=sub_id, error=str(e)[:200])
    with _est_lock:
        _est[sub_id] = (est, slow)
        while len(_est) > 64:
            _est.popitem(last=False)
    return est, slow


def progress(mbs: Mbs, r: dict) -> S.ProgressOut:
    now = _now()
    state = r["state"]
    terminal = state in TERMINAL_STATES
    created = _aware(r.get("created_at"))
    finished = _aware(r.get("finished_at"))
    elapsed = ((finished or now) - created).total_seconds() * 1000 if created else None

    stages: list[S.StageOut] = []
    failed = _failed_stage(r) if state in ("rejected", "error") else None
    active = _ACTIVE_AT.get(state)
    no_t2 = int(r.get("frontier") or 0) == 0 and state not in ("needs_frontier",)
    seen_stop = False
    for s in STAGES:
        ms = r.get(_MS_FIELD[s]) if s in _MS_FIELD else None
        if seen_stop:
            st = "skipped" if terminal else "pending"
        elif failed == s:
            st, seen_stop = "failed", True
        elif active == s:
            st, seen_stop = "active", True
        elif s == "ledger":
            st = "done" if state == "accepted" else ("skipped" if terminal else "pending")
        elif s in ("upload", "t2") and no_t2 and (terminal or state == "verifying"):
            st = "skipped"
        elif ms is not None:
            st = "done"
        elif state == "superseded":
            st, seen_stop = "skipped", True
        else:
            st = "done" if state == "accepted" else "pending"
        stages.append(S.StageOut(id=s, state=st, ms=ms))

    t2 = None
    total = int(r.get("frontier") or 0)
    if total and state not in ("needs_frontier",):
        parallel = int(getattr(mbs.settings, "mbs_t2_parallel", 4) or 4)
        jobs = mbs.store.jobs_for(r["id"])
        job = jobs[-1] if jobs else None
        started = _aware(job.get("created_at")) if job else None
        if terminal:
            nodes = [n for n in mbs.store.subnodes_get(r["id"]) if n["st"] != "hit"]
            ok = sum(1 for n in nodes if n["st"] == "ok")
            bad = sum(1 for n in nodes if n["st"] in ("mismatch", "error"))
            done = ok + bad if (ok + bad) else None
            t2_elapsed = r.get("t2_wall_ms") or (
                ((_aware(job.get("finished_at")) or finished or now) - started).total_seconds() * 1000
                if started
                else None
            )
            rows = sorted((n for n in nodes if n.get("secs") is not None), key=lambda n: -(n["secs"] or 0))[:5]
            slow = [S.SlowNode(name=n["name"], kind=n["kind"], secs=float(n["secs"])) for n in rows]
            est = None
            eta = 0.0 if done else None
            ok_v, bad_v = (ok, bad) if done else (None, None)
        else:
            est, slow_raw = _estimate(mbs, r["id"], parallel)
            slow = [S.SlowNode(**x) for x in slow_raw]
            t2_elapsed = (now - started).total_seconds() * 1000 if started and state == "verifying" else None
            eta = max(0.0, est - t2_elapsed) if est is not None and t2_elapsed is not None else est
            done = ok_v = bad_v = None
        wp = (job or {}).get("wp_number")
        t2 = S.T2Progress(
            total=total,
            done=done,
            ok=ok_v,
            failed=bad_v,
            job=_JOB.get((job or {}).get("state") or "") if job else None,
            attempt=int(job["attempt"]) if job and job.get("attempt") is not None else None,
            started_at=iso(started) if started else None,
            elapsed_ms=round(t2_elapsed, 1) if t2_elapsed is not None else None,
            est_ms=round(est, 1) if est is not None else None,
            eta_ms=round(eta, 1) if eta is not None else None,
            parallel=parallel,
            expected_slowest=slow,
            pipeline=S.WoodpeckerRef(number=int(wp), url=mbs.wp_url(int(wp))) if wp is not None else None,
        )
    return S.ProgressOut(
        id=r["id"],
        state=state,
        terminal=terminal,
        now=iso(now),
        elapsed_ms=round(elapsed, 1) if elapsed is not None else None,
        stages=stages,
        t2=t2,
    )
