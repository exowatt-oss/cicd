"""LMNOP merges its own PRs only when CI is green on a head that contains the base branch, and
closes the ones that are stuck (conflict / red for a day / open for days)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.config import Settings
from app.lmnop.cli import _automerge, _close_comment, _red_since, _stuck_reason
from app.lmnop.github import GitHubError


class FakeGh:
    def __init__(self, behind: int = 0, refuse: str | None = None, update_error: str | None = None):
        self.behind, self.refuse, self.update_error = behind, refuse, update_error
        self.calls: list[tuple] = []

    def behind_by(self, repo, base, sha):
        self.calls.append(("behind_by", base, sha))
        return self.behind

    def update_branch(self, repo, number, sha):
        self.calls.append(("update_branch", number, sha))
        if self.update_error:
            raise GitHubError(self.update_error)

    def merge_pr(self, repo, number, sha):
        if self.refuse:
            raise GitHubError(self.refuse)
        self.calls.append(("merge", number, sha))
        return "squash"


ROW = {"repo": "Exowatt-Labs/x", "number": 7}
PR = {"base": {"ref": "main"}, "mergeable": True, "draft": False}
CONFLICT = "PUT /repos/Exowatt-Labs/x/pulls/7/update-branch: HTTP 422 merge conflict between base and head"


@pytest.mark.parametrize(
    ("behind", "ci", "pr", "update_error", "outcome", "last"),
    [
        (0, "success", PR, None, "merged", ("merge", 7, "abc")),  # green + up to date: merge at that head
        (0, "failure", PR, None, "open", ("behind_by", "main", "abc")),  # red: never
        (0, "pending", PR, None, "open", ("behind_by", "main", "abc")),  # still running: wait
        (0, None, PR, None, "open", ("behind_by", "main", "abc")),  # no CI at all: never
        (3, "success", PR, None, "open", ("update_branch", 7, "abc")),  # stale green: update, CI reruns
        # conflicting: Update branch is tried first; it fails → conflict (the caller closes the PR)
        (3, "success", {**PR, "mergeable": False}, CONFLICT, "conflict", ("update_branch", 7, "abc")),
        # GitHub's mergeable flag not computed yet, update-branch says conflict → conflict
        (3, "failure", {**PR, "mergeable": None}, CONFLICT, "conflict", ("update_branch", 7, "abc")),
        # update-branch refused for another reason (e.g. permissions): left open, not a conflict
        (3, "success", PR, "HTTP 403 Resource not accessible", "open", ("update_branch", 7, "abc")),
        # mergeable=false but update-branch went through (stale flag): open, CI reruns
        (3, "success", {**PR, "mergeable": False}, None, "open", ("update_branch", 7, "abc")),
        (0, "success", {**PR, "draft": True}, None, "open", None),  # drafts are left alone
    ],
)
def test_automerge_decisions(behind, ci, pr, update_error, outcome, last):
    gh = FakeGh(behind, update_error=update_error)
    assert _automerge(gh, ROW, pr, "abc", ci) == outcome
    assert (gh.calls[-1] if gh.calls else None) == last


def test_github_refusal_leaves_pr_open():
    gh = FakeGh(refuse="PUT merge: HTTP 405 At least 1 approving review is required")
    assert _automerge(gh, ROW, PR, "abc", "success") == "open"


def test_automerge_off_writes_nothing_but_still_reports_conflicts():
    gh = FakeGh(3)
    assert _automerge(gh, ROW, {**PR, "mergeable": False}, "abc", "success", automerge=False) == "conflict"
    assert _automerge(gh, ROW, PR, "abc", "success", automerge=False) == "open"
    assert _automerge(FakeGh(0), ROW, PR, "abc", "success", automerge=False) == "open"
    assert all(c[0] == "behind_by" for c in gh.calls)


# ----------------------------------------------------------------- stuck PRs

NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
S = Settings(app_env="local", environment="development")
YOUNG = {**PR, "created_at": (NOW - timedelta(hours=5)).isoformat()}


@pytest.mark.parametrize(
    ("row", "pr", "outcome", "ci", "red_since", "reason"),
    [
        ({}, YOUNG, "conflict", "success", None, "conflict"),
        ({}, YOUNG, "open", "failure", NOW - timedelta(hours=25), "red_ci"),
        ({}, YOUNG, "open", "failure", NOW - timedelta(hours=23), None),  # red, but not for a day yet
        ({}, YOUNG, "open", "pending", None, None),
        ({}, {**PR, "created_at": (NOW - timedelta(days=3, minutes=1)).isoformat()}, "open", "success", None, "stale"),
        ({}, {**PR, "created_at": (NOW - timedelta(days=2, hours=23)).isoformat()}, "open", "pending", None, None),
        # no created_at from GitHub: the ledger's opened_at counts
        ({"opened_at": NOW - timedelta(days=4)}, PR, "open", None, None, "stale"),
        # a draft: a person took it over
        ({}, {**YOUNG, "draft": True}, "conflict", "failure", NOW - timedelta(days=2), None),
        # LMNOP closed it once and a person reopened it: never closed twice
        ({"close_reason": "conflict"}, YOUNG, "conflict", "failure", NOW - timedelta(days=2), None),
    ],
)
def test_stuck_reason(row, pr, outcome, ci, red_since, reason):
    assert _stuck_reason(S, row, pr, outcome, ci, red_since, NOW) == reason


def test_stuck_reason_switch_and_thresholds():
    off = Settings(app_env="local", environment="development", lmnop_close_stuck=False)
    assert _stuck_reason(off, {}, YOUNG, "conflict", "failure", NOW - timedelta(days=9), NOW) is None
    short = Settings(app_env="local", environment="development", lmnop_close_red_hours=2, lmnop_close_open_days=0.1)
    assert _stuck_reason(short, {}, YOUNG, "open", "failure", NOW - timedelta(hours=3), NOW) == "red_ci"
    assert _stuck_reason(short, {}, YOUNG, "open", "success", None, NOW) == "stale"


def test_red_since_tracks_the_current_head():
    t0 = NOW - timedelta(hours=30)
    red = {"head_sha": "abc", "ci_state": "failure", "ci_red_since": t0}
    assert _red_since(red, "abc", "failure", NOW) == t0  # same head, still red: the clock keeps running
    assert _red_since(red, "def", "failure", NOW) == NOW  # a new head (pushed / branch updated): restart
    assert _red_since({**red, "ci_state": "pending"}, "abc", "failure", NOW) == NOW  # red again after a rerun
    assert _red_since(red, "abc", "success", NOW) is None
    assert _red_since({}, "abc", "failure", NOW) == NOW


def test_close_comment_says_why_and_what_next():
    body = _close_comment(S, "red_ci", base="main", branch="lmnop/2026-11-06-x")
    assert "red on its current head for more than 24 hours" in body
    assert "`lmnop/2026-11-06-x` is deleted" in body and "next LMNOP run redoes the fix" in body
    assert "never closes a PR twice" in body
    assert "conflicts with `develop`" in _close_comment(S, "conflict", base="develop", branch=None)
    assert "open for more than 3 days" in _close_comment(S, "stale", base="main", branch=None)
