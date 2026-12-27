"""refresh-prs closes stuck LMNOP PRs and the repo becomes eligible again (native Postgres via
CICD_TEST_DATABASE_URL; GitHub is a fake). Also: the run budget run-start hands the agent, and
CLI state calls being safe from parallel repo workers. Never Docker."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta

import pytest

from app.config import Settings
from app.lmnop import cli, gate
from app.lmnop.github import GitHubError
from app.lmnop.store import LmnopStore, utc_today
from tests.lmnop_fixtures import insert_run
from tests.test_lmnop_gate import BASE, EXCL, FakeGH
from tests.test_lmnop_gate import dsn as dsn  # noqa: F401 — native fixture; no Docker
from tests.test_lmnop_gate import store as store  # noqa: F401

pytestmark = pytest.mark.skipif(not BASE, reason="CICD_TEST_DATABASE_URL not set (native PostgreSQL required)")

REPO = "Exowatt-Labs/phi"


class RefreshGH(FakeGH):
    """FakeGH (the gate's) + what refresh-prs reads and writes."""

    def __init__(self):
        super().__init__()
        self.prs: dict[int, dict] = {}
        self.ci: dict[str, str | None] = {}
        self.behind = 0
        self.update_error: str | None = None
        self.writes: list[tuple] = []

    def add(self, number, *, created, sha="a" * 40, mergeable=True, state="open", branch=None, draft=False):
        self.prs[number] = {
            "number": number,
            "html_url": f"https://github.com/{REPO}/pull/{number}",
            "state": state,
            "merged_at": None,
            "closed_at": None,
            "draft": draft,
            "mergeable": mergeable,
            "created_at": created.isoformat(),
            "title": f"LMNOP: fix {number}",
            "head": {"sha": sha, "ref": branch or f"lmnop/{created.date()}-fix", "repo": {"full_name": REPO}},
            "base": {"ref": "main", "repo": {"full_name": REPO}},
        }
        return self.prs[number]

    def pr(self, repo, number):
        return self.prs.get(number)

    def ci_state(self, repo, sha):
        return self.ci.get(sha)

    def behind_by(self, repo, base, sha):
        return self.behind

    def update_branch(self, repo, number, sha):
        self.writes.append(("update_branch", number))
        if self.update_error:
            raise GitHubError(self.update_error)

    def merge_pr(self, repo, number, sha):
        self.writes.append(("merge", number))
        self.prs[number].update(state="closed", merged_at=datetime.now(UTC).isoformat())
        return "squash"

    def comment(self, repo, number, body):
        self.writes.append(("comment", number, body))

    def close_pr(self, repo, number):
        self.writes.append(("close", number))
        self.prs[number].update(state="closed", closed_at=datetime.now(UTC).isoformat())
        with self.lock:
            self.open = [p for p in self.open if p.get("number") != number]

    def delete_branch(self, repo, branch):
        self.writes.append(("delete_branch", branch))


def _settings(dsn, **kw):
    return Settings(
        app_env="local",
        environment="development",
        database_url=dsn,
        lmnop_app_id="1",
        lmnop_app_key_b64="eA==",
        **kw,
    )


def _ledger(store, number, *, day, opened_at, run_id, branch, repo=REPO, head_sha="a" * 40):
    with store.tx() as cur:
        cur.execute(
            """INSERT INTO lmnop_prs (repo, day, run_id, number, url, title, branch, head_sha, kinds, state, opened_at)
               VALUES (%s, %s, %s, %s, %s, 'LMNOP: x', %s, %s, '{failing}', 'open', %s) RETURNING id""",
            (repo, day, run_id, number, f"https://github.com/{repo}/pull/{number}", branch, head_sha, opened_at),
        )
        return cur.fetchone()["id"]


def _row(store, number):
    return next(r for r in store.prs(500) if r["number"] == number)


def _refresh(dsn, monkeypatch, gh, capsys, **kw):
    monkeypatch.setattr(cli.LmnopGitHub, "from_settings", classmethod(lambda cls, s, **k: gh))
    assert cli.main(["refresh-prs"], settings=_settings(dsn, **kw)) == cli.EXIT_OK
    return json.loads(capsys.readouterr().out)


@pytest.fixture(autouse=True)
def _no_run_env(monkeypatch):
    monkeypatch.delenv("LMNOP_RUN_ID", raising=False)


# ----------------------------------------------------------------- the phi#126 deadlock


def test_conflicting_pr_is_closed_and_the_repo_is_eligible_again(store, dsn, monkeypatch, capsys):
    now = datetime.now(UTC)
    today = utc_today(now)
    rid = insert_run(store, now=now - timedelta(days=4))["id"]
    gh = RefreshGH()
    opened = now - timedelta(days=1)  # young: only the conflict rule applies
    gh.add(126, created=opened, mergeable=False, branch="lmnop/2026-11-06-shrinkwrap")
    gh.open = [gh.prs[126]]
    gh.behind = 12
    gh.update_error = "HTTP 422 merge conflict between base and head"
    _ledger(
        store, 126, day=today - timedelta(days=1), opened_at=opened, run_id=rid, branch="lmnop/2026-11-06-shrinkwrap"
    )
    # Before: the open PR blocks the repo, and the gate refuses a new one.
    assert store.ledger_blocks(today) == {REPO.lower(): "open_pr_exists"}

    out = _refresh(dsn, monkeypatch, gh, capsys)
    assert out["closed"] == [{"pr": f"https://github.com/{REPO}/pull/126", "reason": "conflict"}]
    kinds = [w[0] for w in gh.writes]
    assert kinds == ["update_branch", "comment", "close", "delete_branch"]  # update tried first
    assert "conflicts with `main`" in gh.writes[1][2]
    assert gh.writes[3] == ("delete_branch", "lmnop/2026-11-06-shrinkwrap")
    row = _row(store, 126)
    assert row["state"] == "closed" and row["close_reason"] == "conflict" and row["closed_at"] is not None

    # After: nothing blocks the repo (the PR was opened on an earlier day), and the gate opens a
    # fresh PR today.
    assert store.ledger_blocks(today) == {}
    run2 = insert_run(store, now=now)["id"]
    fresh = gate.open_pr(
        store, gh, run_id=run2, repo=REPO, branch="lmnop/fresh", title="t", body="b", kinds=["failing"], excluded=EXCL
    )
    assert fresh.number >= 100 and store.ledger_blocks(today) == {REPO.lower(): "pr_opened_today"}

    # A later refresh rechecks the closed PR but never rewrites its reason, and never comments again.
    n = len(gh.writes)
    _refresh(dsn, monkeypatch, gh, capsys)
    assert _row(store, 126)["close_reason"] == "conflict"
    assert not [w for w in gh.writes[n:] if w[0] in ("comment", "close")]


def test_pr_closed_the_day_it_opened_blocks_only_that_day(store, dsn, monkeypatch, capsys):
    now = datetime.now(UTC)
    today = utc_today(now)
    rid = insert_run(store, now=now)["id"]
    gh = RefreshGH()
    gh.add(7, created=now - timedelta(hours=1), mergeable=False)
    gh.behind, gh.update_error = 1, "HTTP 422 merge conflict"
    _ledger(store, 7, day=today, opened_at=now - timedelta(hours=1), run_id=rid, branch="lmnop/x")
    assert _refresh(dsn, monkeypatch, gh, capsys)["closed"][0]["reason"] == "conflict"
    # The one-PR-per-repo-per-UTC-day rule still holds today (a database rule)...
    assert store.ledger_blocks(today) == {REPO.lower(): "pr_opened_today"}
    # ...but a closed PR never blocks a later day.
    assert store.ledger_blocks(today + timedelta(days=1)) == {}


def test_red_ci_for_a_day_closes(store, dsn, monkeypatch, capsys):
    now = datetime.now(UTC)
    rid = insert_run(store, now=now)["id"]
    gh = RefreshGH()
    gh.add(8, created=now - timedelta(hours=30))
    gh.ci["a" * 40] = "failure"
    pid = _ledger(store, 8, day=utc_today(now), opened_at=now - timedelta(hours=30), run_id=rid, branch="lmnop/y")
    # First refresh: red is noted, nothing closed (we have only just seen it red).
    out = _refresh(dsn, monkeypatch, gh, capsys)
    assert out["closed"] == [] and _row(store, 8)["ci_red_since"] is not None
    first_seen = _row(store, 8)["ci_red_since"]
    _refresh(dsn, monkeypatch, gh, capsys)
    assert _row(store, 8)["ci_red_since"] == first_seen  # same head, still red: the clock keeps running
    # 25 h later (simulated by moving the first sighting back):
    store.update_pr(pid, ci_red_since=now - timedelta(hours=25))
    out = _refresh(dsn, monkeypatch, gh, capsys)
    assert out["closed"][0]["reason"] == "red_ci"
    assert "red on its current head for more than 24 hours" in next(w[2] for w in gh.writes if w[0] == "comment")
    assert _row(store, 8)["state"] == "closed" and _row(store, 8)["close_reason"] == "red_ci"


def test_red_clock_restarts_on_a_new_head(store, dsn, monkeypatch, capsys):
    now = datetime.now(UTC)
    rid = insert_run(store, now=now)["id"]
    gh = RefreshGH()
    gh.add(9, created=now - timedelta(hours=40), sha="b" * 40)
    gh.ci["b" * 40] = "failure"
    pid = _ledger(store, 9, day=utc_today(now), opened_at=now - timedelta(hours=40), run_id=rid, branch="lmnop/z")
    store.update_pr(pid, ci_red_since=now - timedelta(hours=30), ci_state="failure", head_sha="c" * 40)
    out = _refresh(dsn, monkeypatch, gh, capsys)  # the head moved (c… → b…): red since now, not 30 h
    assert out["closed"] == [] and _row(store, 9)["state"] == "open"


def test_open_for_three_days_closes_but_green_up_to_date_merges(store, dsn, monkeypatch, capsys):
    now = datetime.now(UTC)
    rid = insert_run(store, now=now - timedelta(days=4))["id"]
    gh = RefreshGH()
    old = now - timedelta(days=3, hours=2)
    gh.add(10, created=old, sha="d" * 40)  # CI pending forever (e.g. waiting for a review)
    gh.ci["d" * 40] = "pending"
    _ledger(store, 10, day=utc_today(old), opened_at=old, run_id=rid, branch="lmnop/old", head_sha="d" * 40)
    gh.add(11, created=old, sha="e" * 40)  # just as old, but green and up to date: merged, not closed
    gh.ci["e" * 40] = "success"
    _ledger(
        store,
        11,
        day=utc_today(old),
        opened_at=old,
        run_id=rid,
        branch="lmnop/ok",
        repo="Exowatt-Labs/other",
        head_sha="e" * 40,
    )
    out = _refresh(dsn, monkeypatch, gh, capsys)
    assert out["closed"] == [{"pr": f"https://github.com/{REPO}/pull/10", "reason": "stale"}]
    assert len(out["merged"]) == 1 and _row(store, 11)["state"] == "merged" and _row(store, 11)["close_reason"] is None
    assert _row(store, 10)["close_reason"] == "stale"


def test_drafts_reopened_prs_and_the_switch_are_left_alone(store, dsn, monkeypatch, capsys):
    now = datetime.now(UTC)
    rid = insert_run(store, now=now - timedelta(days=5))["id"]
    gh = RefreshGH()
    old = now - timedelta(days=5)
    gh.add(20, created=old, draft=True)
    _ledger(store, 20, day=utc_today(old), opened_at=old, run_id=rid, branch="lmnop/draft")
    gh.add(21, created=old)
    pid = _ledger(store, 21, day=utc_today(old) + timedelta(days=1), opened_at=old, run_id=rid, branch="lmnop/re")
    store.update_pr(pid, close_reason="stale")  # LMNOP closed it once; a person reopened it
    # Switched off: even a 5-day-old PR stays open.
    gh.add(22, created=old)
    _ledger(store, 22, day=utc_today(old) + timedelta(days=2), opened_at=old, run_id=rid, branch="lmnop/off")
    out = _refresh(dsn, monkeypatch, gh, capsys, lmnop_close_stuck=False)
    assert out["closed"] == []
    out = _refresh(dsn, monkeypatch, gh, capsys)
    assert out["closed"] == [{"pr": f"https://github.com/{REPO}/pull/22", "reason": "stale"}]
    assert _row(store, 20)["state"] == "open" and _row(store, 21)["state"] == "open"


def test_close_logs_on_the_agents_run_and_survives_a_failed_comment(store, dsn, monkeypatch, capsys):
    now = datetime.now(UTC)
    rid = insert_run(store, now=now)["id"]
    gh = RefreshGH()
    old = now - timedelta(days=4)
    gh.add(30, created=old)
    _ledger(store, 30, day=utc_today(old), opened_at=old, run_id=rid, branch="lmnop/c")

    def broken_comment(repo, number, body):
        raise GitHubError("HTTP 403 comment refused")

    gh.comment = broken_comment
    monkeypatch.setenv("LMNOP_RUN_ID", str(rid))
    out = _refresh(dsn, monkeypatch, gh, capsys)
    assert out["closed"][0]["reason"] == "stale" and ("close", 30) in gh.writes
    assert any("closed stuck LMNOP PR #30 (stale)" in r["msg"] for r in store.run_log(rid))


def test_a_failed_close_is_an_error_and_leaves_the_ledger_open(store, dsn, monkeypatch, capsys):
    now = datetime.now(UTC)
    rid = insert_run(store, now=now)["id"]
    gh = RefreshGH()
    old = now - timedelta(days=4)
    gh.add(31, created=old)
    _ledger(store, 31, day=utc_today(old), opened_at=old, run_id=rid, branch="lmnop/c")

    def broken_close(repo, number):
        raise GitHubError("HTTP 403 Resource not accessible by integration")

    gh.close_pr = broken_close
    monkeypatch.setattr(cli.LmnopGitHub, "from_settings", classmethod(lambda cls, s, **k: gh))
    assert cli.main(["refresh-prs"], settings=_settings(dsn)) == cli.EXIT_ERR
    assert json.loads(capsys.readouterr().out)["errors"] == 1
    assert _row(store, 31)["state"] == "open" and _row(store, 31)["close_reason"] is None


def test_one_refresh_at_a_time(store, dsn, monkeypatch, capsys):
    gh = RefreshGH()
    with store.refresh_lock() as got:
        assert got
        out = _refresh(dsn, monkeypatch, gh, capsys)
        assert out == {"refreshed": 0, "skipped": "another refresh-prs is running"}
    assert "skipped" not in _refresh(dsn, monkeypatch, gh, capsys)


# ----------------------------------------------------------------- parallel runs


def test_run_start_hands_the_agent_its_budget(store, dsn, capsys, monkeypatch):
    s = _settings(dsn, lmnop_parallel=6, lmnop_repo_minutes=20, lmnop_run_limit="1h")
    assert cli.main(["run-start", "--trigger", "manual"], settings=s) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["parallel"] == 6 and out["repo_minutes"] == 20
    started = datetime.fromisoformat(out["started_at"].replace("Z", "+00:00"))
    assert datetime.fromisoformat(out["hard_stop_at"].replace("Z", "+00:00")) - started == timedelta(hours=1)
    assert datetime.fromisoformat(out["finish_by"].replace("Z", "+00:00")) - started == timedelta(minutes=55)


@pytest.mark.parametrize(("raw", "secs"), [("45m", 2700), ("2h", 7200), ("900", 900), ("30s", 30), ("x", 2700)])
def test_run_limit_parsing(raw, secs):
    assert Settings(app_env="local", environment="development", lmnop_run_limit=raw).lmnop_run_limit_s == secs


class PerRepoGH(FakeGH):
    def bot_prs(self, repo, *, state="open", pages=3):
        return [p for p in super().bot_prs(repo, state=state, pages=pages) if f"/{repo}/pull/" in p["html_url"]]


def test_parallel_workers_state_calls(store, dsn):
    """Parallel repo workers each run the CLI (migrate + run-log, open-pr) at the same time: no lost
    lines, no lock errors, and the per-repo gate still gives each repo exactly one PR."""
    rid = insert_run(store, now=datetime.now(UTC))["id"]
    gh = PerRepoGH()
    errors: list[BaseException] = []
    opened: list[str] = []

    def worker(i: int) -> None:
        try:
            s = LmnopStore(dsn)
            for j in range(5):
                s.migrate()
                s.log(rid, f"repo{i}: step {j}")
            repo = f"Exowatt-Labs/r{i % 4}"  # two workers race on each repo
            try:
                o = gate.open_pr(
                    s, gh, run_id=rid, repo=repo, branch=f"lmnop/w{i}", title="t", body="b", kinds=[], excluded=EXCL
                )
                opened.append(o.repo)
            except gate.Refused:
                pass
        except BaseException as e:  # noqa: BLE001 — surfaced below
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors
    assert sorted(opened) == [f"Exowatt-Labs/r{k}" for k in range(4)]
    assert sum(1 for r in store.run_log(rid) if ": step " in r["msg"]) == 40
