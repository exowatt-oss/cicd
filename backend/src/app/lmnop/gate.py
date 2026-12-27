"""THE gate: the only sanctioned way an LMNOP PR gets opened.

Rules (any one refuses, exit code 3 in the CLI):

* ``pr_opened_today``  — the ledger already has a PR for (repo, today UTC), or GitHub
  shows an LMNOP-bot PR on the repo created today (UTC).
* ``open_pr_exists``   — an LMNOP PR on the repo is still open (ledger or GitHub).
* ``excluded`` / ``archived`` / ``bad_branch`` / ``unknown_run``.

The check and the create run inside ONE Postgres transaction holding a per-repo
transaction-scoped advisory lock (the platform's transaction pooler forbids session
locks); the ledger row is inserted before GitHub is asked to create the PR, so a
failed create rolls the claim back, and ``UNIQUE (repo, day)`` backs the rule even if
the lock were bypassed.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import psycopg

from app.config import LMNOP_ALWAYS_EXCLUDED
from app.lmnop import backronyms
from app.lmnop.analyzer import KINDS
from app.lmnop.github import LmnopGitHub, created_day
from app.lmnop.store import LmnopStore, repo_lock_key, utc_today

BRANCH_PREFIX = "lmnop/"
MAX_BODY = 60000


class Refused(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass
class Opened:
    repo: str
    number: int
    url: str
    day: str
    ledger_id: int


def _title(title: str) -> str:
    t = " ".join(title.split())[:200]
    return t if t.upper().startswith("LMNOP") else f"LMNOP: {t}"


def _body(body: str, run_id: int) -> str:
    b = body.rstrip()
    if f"LMNOP run #{run_id}" not in b:
        sig = backronyms.pick(rng=random.Random(run_id))["text"]
        b += f"\n\n---\n<sub>Opened by LMNOP run #{run_id} · {sig}</sub>"
    if len(b) > MAX_BODY:
        b = b[: MAX_BODY - 40] + "\n\n…(truncated by the LMNOP gate)"
    return b


def open_pr(
    store: LmnopStore,
    gh: LmnopGitHub,
    *,
    run_id: int,
    repo: str,
    branch: str,
    title: str,
    body: str,
    kinds: list[str],
    excluded: set[str],
    now: datetime | None = None,
) -> Opened:
    now = now or datetime.now(UTC)
    day = utc_today(now)
    excluded = {e.strip().lower() for e in excluded} | LMNOP_ALWAYS_EXCLUDED
    if store.run(run_id) is None:
        raise Refused("unknown_run", f"run {run_id} does not exist")
    bad = [k for k in kinds if k not in KINDS]
    if bad:
        raise Refused("bad_kind", ", ".join(bad))
    if repo.strip().lower() in excluded:
        raise Refused("excluded", f"{repo} is on LMNOP_EXCLUDE_REPOS")
    if not branch.startswith(BRANCH_PREFIX) or len(branch) <= len(BRANCH_PREFIX):
        raise Refused("bad_branch", f"head branch must start with {BRANCH_PREFIX!r}")

    info = gh.repo_info(repo)
    canonical = info["full_name"]
    if canonical.lower() in excluded:
        raise Refused("excluded", f"{canonical} is on LMNOP_EXCLUDE_REPOS")
    if info["archived"] or info["disabled"]:
        raise Refused("archived", f"{canonical} is archived")
    if branch == info["default_branch"]:
        raise Refused("bad_branch", "never the default branch")

    try:
        with store.tx() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (repo_lock_key(canonical),))
            cur.execute(
                "SELECT day, state, url FROM lmnop_prs WHERE lower(repo) = lower(%s) AND (day = %s OR state = 'open')",
                (canonical, day),
            )
            for row in cur.fetchall():
                if row["day"] == day:
                    raise Refused("pr_opened_today", row.get("url") or "")
                raise Refused("open_pr_exists", row.get("url") or "")
            # GitHub is the source of truth too: a PR the ledger never saw still counts.
            open_bot = gh.bot_prs(canonical, state="open")
            if open_bot:
                raise Refused("open_pr_exists", open_bot[0].get("html_url", ""))
            for pr in gh.bot_prs(canonical, state="all", pages=1):
                if created_day(pr) == day.isoformat():
                    raise Refused("pr_opened_today", pr.get("html_url", ""))
            cur.execute(
                """INSERT INTO lmnop_prs (repo, day, run_id, title, branch, kinds, state, opened_at)
                   VALUES (%s, %s, %s, %s, %s, %s, 'open', %s) RETURNING id""",
                (canonical, day, run_id, _title(title), branch, list(dict.fromkeys(kinds)), now),
            )
            ledger_id = cur.fetchone()["id"]
            pr: dict[str, Any] = gh.create_pr(
                canonical, head=branch, base=info["default_branch"], title=_title(title), body=_body(body, run_id)
            )
            cur.execute(
                "UPDATE lmnop_prs SET number = %s, url = %s, head_sha = %s, updated_at = now() WHERE id = %s",
                (pr.get("number"), pr.get("html_url"), (pr.get("head") or {}).get("sha"), ledger_id),
            )
    except psycopg.errors.UniqueViolation as e:
        raise Refused("pr_opened_today", "ledger unique (repo, day)") from e
    return Opened(
        repo=canonical,
        number=int(pr.get("number") or 0),
        url=str(pr.get("html_url") or ""),
        day=day.isoformat(),
        ledger_id=ledger_id,
    )
