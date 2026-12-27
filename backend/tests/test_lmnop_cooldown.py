"""The review cooldown (docs/lmnop.md rule 7): a repo a worker reviewed without a PR, or whose LMNOP
PR refresh-prs closed as stuck, is not eligible for LMNOP_REVIEW_COOLDOWN_HOURS unless its default
branch is red again with newer evidence. Pure tests first; the store's query on native Postgres
(CICD_TEST_DATABASE_URL, the gate tests' fixtures). Never Docker."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from app.analytics.collect import pipeline_row
from app.config import Settings
from app.lmnop import analyzer, cli, collect
from app.lmnop.store import STARTED_RE, verdict_repo
from tests.lmnop_fixtures import T0, P, insert_run, pipeline
from tests.test_lmnop_gate import BASE
from tests.test_lmnop_gate import dsn as dsn  # noqa: F401 — native fixture; no Docker
from tests.test_lmnop_gate import store as store  # noqa: F401

needs_pg = pytest.mark.skipif(not BASE, reason="CICD_TEST_DATABASE_URL not set (native PostgreSQL required)")

# Real run-log lines from prod (2026-11-13).
VERDICTS = {
    "Exowatt-Labs/forca: no PR - main failures (292/30-32) were single different vitest tests flaking "
    "under engine load, already addressed on main...": "exowatt-labs/forca",
    "Exowatt-Labs/intern-program: no PR — backend failure (test_product_definition, #45/#46) already "
    "fixed on main by 41b992d; ...": "exowatt-labs/intern-program",
    "Exowatt-Labs/PhiCad: no PR. flaky: #30's failing test ... does not exist on master ...": "exowatt-labs/phicad",
    "Exowatt-ExoDyne/robo-weld: skipped, already fixed on main: #1-#3 were the CI bring-up ...": (
        "exowatt-exodyne/robo-weld"
    ),
    "Exowatt-Labs/p3-watch: skipped — all 7 runs end in status 'error' before any step starts ...": (
        "exowatt-labs/p3-watch"
    ),
    "Exowatt-EMS/site-controller: no PR - failures are engine/infra, not repo code: ...": (
        "exowatt-ems/site-controller"
    ),
    # the fixed format the prompt asks for now, and separators/case it may come with
    "Exowatt-Labs/bingo: no PR — flaky test already fixed on main": "exowatt-labs/bingo",
    "Exowatt-Labs/bingo: No PR: infra": "exowatt-labs/bingo",
    "Exowatt-Labs/bingo: SKIPPED. infra": "exowatt-labs/bingo",
    "Exowatt-Labs/bingo: no PR, no provable cause": "exowatt-labs/bingo",
}
NOT_VERDICTS = [
    "Exowatt-Labs/lightspeed: starting (failing)",
    "Exowatt-Labs/ExoLoop: verify backend: passed https://ci.dev.exowatt.com/repos/1/pipeline/2",
    "Exowatt-Labs/ExoLoop: PR #40 opened https://github.com/Exowatt-Labs/ExoLoop/pull/40",
    "out of time (<15 min before finish_by after wave 6): 35 eligible repos skipped (next run)",
    "not eligible: Exowatt-Labs/phi (open_pr_exists), Exowatt-Labs/forca (reviewed_recently)",
    "Skipped as platform-side (engine/infra): Exowatt-Labs/a, Exowatt-Labs/b",
    "Exowatt-Labs/x: open-pr refused (open_pr_exists) PR #3 is still open",
    "Exowatt-Labs/x: timed out (verify)",
    "Exowatt-Labs/x: worker failed",
    "Exowatt-Labs/x: closed stuck LMNOP PR #4 (red_ci) https://github.com/Exowatt-Labs/x/pull/4",
    "Exowatt-Labs/x: no PRs were needed? starting over",
]


def test_verdict_parser_on_real_run_log_lines():
    for msg, repo in VERDICTS.items():
        assert verdict_repo(msg) == repo, msg
    for msg in NOT_VERDICTS:
        assert verdict_repo(msg) is None, msg
    m = STARTED_RE.match("Exowatt-Labs/lightspeed: starting (failing)")
    assert m and m["repo"] == "Exowatt-Labs/lightspeed"


def test_analyzer_records_the_newest_blamed_default_branch_run():
    pipes = [P("o/r", pipeline(1, "failure", at=0)), P("o/r", pipeline(2, "success", at=100))]
    pipes += [P("o/r", pipeline(3, "failure", at=200)), P("o/r", pipeline(4, "failure", at=300))]
    pipes += [P("o/r", pipeline(5, "failure", event="pull_request", refspec="feat/x:main", at=400))]
    st = analyzer.repo_stats(pipes, default_branch="main")
    assert st.red_streak == 2 and st.branch_last_blamed_at == T0 + 300  # the PR failure is not the branch's


def _stats(red_streak: int, last: float | None) -> analyzer.RepoStats:
    return analyzer.RepoStats(repo="o/r", repo_id=1, red_streak=red_streak, branch_last_blamed_at=last)


def test_cooldown_lifts_only_for_a_red_branch_with_newer_evidence():
    at = datetime.fromtimestamp(T0 + 1000, UTC)
    cool = ("reviewed_recently", at)
    assert collect.still_cooling(None, _stats(5, T0 + 2000)) is None
    assert collect.still_cooling(cool, _stats(0, None)) == "reviewed_recently"
    assert collect.still_cooling(cool, _stats(3, T0 + 900)) == "reviewed_recently"  # red, but old evidence
    assert collect.still_cooling(cool, _stats(1, T0 + 2000)) == "reviewed_recently"  # one red run is no streak
    assert collect.still_cooling(cool, _stats(2, T0 + 2000)) is None  # red now, after the verdict
    assert collect.still_cooling(("closed_stuck_recently", at), _stats(2, T0 + 2000)) is None


# ----------------------------------------------------------------- gather (the findings' eligibility)

NOW = datetime.fromtimestamp(T0 + 2 * 86400, UTC)
RED = "Exowatt-Labs/red"  # default branch red: last 4 runs (T0+200 … T0+500) failed
FLAKY = "Exowatt-Labs/flaky"  # 3 same-commit flakes; never red


def _rows() -> list[dict]:
    raws = [(RED, pipeline(1, "success", at=0))] + [(RED, pipeline(n, "failure", at=n * 100)) for n in range(2, 6)]
    for i in range(3):
        sha = f"{i:x}" * 40
        raws += [(FLAKY, pipeline(10 + 2 * i, "failure", commit=sha, at=i * 1000))]
        raws += [(FLAKY, pipeline(11 + 2 * i, "success", commit=sha, at=i * 1000 + 300))]
    return [pipeline_row(7 if r == RED else 8, r, raw) for r, raw in raws]


class FakeStore:
    """What gather reads from LmnopStore."""

    def __init__(self, cool=None, ledger=None, fail=False):
        self.cool, self.ledger, self.fail = cool or {}, ledger or {}, fail
        self.since: datetime | None = None

    def log_sigs(self, step_ids):
        return {}

    def put_log_sigs(self, rows):
        pass

    def ledger_blocks(self, day):
        return dict(self.ledger)

    def review_cooldowns(self, since):
        self.since = since
        if self.fail:
            raise psycopg.OperationalError("connection refused")
        return dict(self.cool)


def _blocked(store, **kw) -> dict[str, str | None]:
    s = Settings(app_env="local", environment="development", **kw)
    snap = collect.gather(s, store=store, analytics_rows=_rows(), wp=None, now=NOW)
    out = {f["repo"]: f["blocked_reason"] for f in snap.findings}
    assert all(f["eligible_today"] == (f["blocked_reason"] is None) for f in snap.findings)
    assert set(out) == {RED, FLAKY}
    return out


def _at(offset_s: float) -> datetime:
    return datetime.fromtimestamp(T0 + offset_s, UTC)


def test_gather_blocks_repos_in_their_cooldown():
    st = FakeStore(cool={"exowatt-labs/flaky": ("reviewed_recently", _at(3000))})
    assert _blocked(st) == {RED: None, FLAKY: "reviewed_recently"}
    assert st.since == NOW - timedelta(hours=72)
    # closed as stuck after main's last red run: still cooling
    st = FakeStore(cool={"exowatt-labs/red": ("closed_stuck_recently", _at(86400))})
    assert _blocked(st) == {RED: "closed_stuck_recently", FLAKY: None}


def test_gather_reopens_early_when_main_is_red_with_newer_runs():
    # verdict at T0+250: main's newest blamed run (#5, T0+500) came after it, red streak 4
    st = FakeStore(
        cool={"exowatt-labs/red": ("reviewed_recently", _at(250)), "exowatt-labs/flaky": ("reviewed_recently", _at(1))}
    )
    assert _blocked(st) == {RED: None, FLAKY: "reviewed_recently"}  # flaky has no red branch: keeps cooling


def test_existing_reasons_win_over_the_cooldown():
    st = FakeStore(
        cool={
            "exowatt-labs/red": ("reviewed_recently", _at(86400)),
            "exowatt-labs/flaky": ("reviewed_recently", _at(1)),
        },
        ledger={"exowatt-labs/red": "open_pr_exists", "exowatt-labs/flaky": "pr_opened_today"},
    )
    assert _blocked(st) == {RED: "open_pr_exists", FLAKY: "pr_opened_today"}


def test_cooldown_query_failure_fails_open_and_zero_disables():
    st = FakeStore(cool={"exowatt-labs/flaky": ("reviewed_recently", _at(3000))}, fail=True)
    assert _blocked(st) == {RED: None, FLAKY: None}
    st = FakeStore(cool={"exowatt-labs/flaky": ("reviewed_recently", _at(3000))})
    assert _blocked(st, lmnop_review_cooldown_hours=0) == {RED: None, FLAKY: None}
    assert st.since is None  # not even asked
    # an unreachable database: no ledger, no cooldown, findings still come out
    from app.lmnop.store import LmnopStore

    assert _blocked(LmnopStore("postgresql://nobody@127.0.0.1:1/none")) == {RED: None, FLAKY: None}


class OpenPrGH:
    def repo_info(self, repo):
        return {"full_name": repo, "archived": False, "disabled": False, "default_branch": "main"}

    def bot_prs(self, repo, *, state="open", pages=3):
        return [{"number": 1}] if repo == RED else []


def test_an_open_pr_on_github_outranks_the_cooldown():
    fs = [
        {"repo": RED, "eligible_today": False, "blocked_reason": "reviewed_recently"},
        {"repo": FLAKY, "eligible_today": False, "blocked_reason": "closed_stuck_recently"},
    ]
    out = {f["repo"]: f["blocked_reason"] for f in cli._github_eligibility(OpenPrGH(), fs)}
    assert out == {RED: "open_pr_exists", FLAKY: "closed_stuck_recently"}


def test_close_comment_mentions_the_cooldown():
    s = Settings(app_env="local", environment="development")
    assert "eligible again after a 72-hour cooldown" in cli._close_comment(s, "red_ci", base="main", branch=None)
    off = Settings(app_env="local", environment="development", lmnop_review_cooldown_hours=0)
    assert "eligible again at once" in cli._close_comment(off, "red_ci", base="main", branch=None)


# ----------------------------------------------------------------- the store's query (native Postgres)


def _log(store, run_id: int, at: datetime, *msgs: str) -> None:
    for m in msgs:
        store.log(run_id, m, at=at)


def _closed(store, repo: str, *, closed_at: datetime, reason: str | None, run_id: int, day_offset: int) -> None:
    with store.tx() as cur:
        cur.execute(
            """INSERT INTO lmnop_prs (repo, day, run_id, number, state, opened_at, closed_at, close_reason)
               VALUES (%s, %s, %s, 1, 'closed', %s, %s, %s)""",
            (repo, (closed_at - timedelta(days=day_offset)).date(), run_id, closed_at, closed_at, reason),
        )


@needs_pg
def test_store_reads_worker_verdicts_from_the_run_log(store):  # noqa: F811
    now = datetime.now(UTC)
    since = now - timedelta(hours=72)
    rid = insert_run(store, now=now - timedelta(hours=10))["id"]
    t = now - timedelta(hours=10) + timedelta(minutes=20)
    _log(
        store,
        rid,
        t,
        "Exowatt-Labs/forca: starting (failing)",
        "Exowatt-Labs/forca: no PR - main failures (292/30-32) were single different vitest tests flaking",
        "Exowatt-Labs/lightspeed: starting (failing)",
        "Exowatt-Labs/lightspeed: timed out (verify)",
        "Exowatt-Labs/ExoLoop: starting (flaky)",
        "Exowatt-Labs/ExoLoop: PR #40 opened https://github.com/Exowatt-Labs/ExoLoop/pull/40",
        # the main agent's own skip lines: no worker started these repos in this run
        "Exowatt-Labs/bingo: skipped (reviewed_recently)",
        "out of time (<15 min before finish_by after wave 6): 35 eligible repos skipped",
    )
    # robo-weld: started in another run, so this run's verdict is not a worker's
    other = insert_run(store, now=now - timedelta(hours=9))["id"]
    _log(store, other, t, "Exowatt-ExoDyne/robo-weld: starting (failing)")
    _log(store, rid, t, "Exowatt-ExoDyne/robo-weld: skipped, already fixed on main")
    # expired: reviewed 73 h ago
    old = insert_run(store, now=now - timedelta(hours=73, minutes=20))["id"]
    _log(
        store,
        old,
        now - timedelta(hours=73),
        "Exowatt-EMS/site-controller: starting (failing)",
        "Exowatt-EMS/site-controller: no PR - failures are engine/infra, not repo code",
    )
    # started just before the window, verdict just inside it: counts
    edge = insert_run(store, now=since - timedelta(minutes=30))["id"]
    _log(store, edge, since - timedelta(minutes=20), "Exowatt-Labs/PhiCad: starting (flaky)")
    _log(store, edge, since + timedelta(minutes=5), "Exowatt-Labs/PhiCad: no PR. flaky: #30's test is gone")

    got = store.review_cooldowns(since)
    assert {k: v[0] for k, v in got.items()} == {
        "exowatt-labs/forca": "reviewed_recently",
        "exowatt-labs/phicad": "reviewed_recently",
    }
    assert got["exowatt-labs/forca"][1] == t
    # after the window has passed, nothing is cooling
    assert store.review_cooldowns(now + timedelta(hours=1)) == {}


@needs_pg
def test_store_closed_stuck_prs_and_newest_event_wins(store):  # noqa: F811
    now = datetime.now(UTC)
    since = now - timedelta(hours=72)
    rid = insert_run(store, now=now - timedelta(hours=30))["id"]
    _closed(
        store, "Exowatt-Labs/project-emu", closed_at=now - timedelta(hours=5), reason="red_ci", run_id=rid, day_offset=2
    )
    _closed(store, "Exowatt-Labs/human", closed_at=now - timedelta(hours=5), reason=None, run_id=rid, day_offset=2)
    _closed(store, "Exowatt-Labs/old", closed_at=now - timedelta(hours=80), reason="stale", run_id=rid, day_offset=4)
    # phi: its PR was closed as conflicting 20 h ago, then a worker reviewed it without a PR 2 h ago
    _closed(store, "Exowatt-Labs/phi", closed_at=now - timedelta(hours=20), reason="conflict", run_id=rid, day_offset=3)
    later = insert_run(store, now=now - timedelta(hours=2, minutes=10))["id"]
    _log(
        store,
        later,
        now - timedelta(hours=2),
        "Exowatt-Labs/phi: starting (failing)",
        "Exowatt-Labs/phi: no PR — infra",
    )
    got = store.review_cooldowns(since)
    assert {k: v[0] for k, v in got.items()} == {
        "exowatt-labs/project-emu": "closed_stuck_recently",
        "exowatt-labs/phi": "reviewed_recently",
    }
    assert got["exowatt-labs/project-emu"][1] == now - timedelta(hours=5)


@needs_pg
def test_gather_with_the_real_store(store):  # noqa: F811
    # NOW-relative timestamps: the fixtures' pipelines live around T0.
    rid = insert_run(store, now=_at(86400 - 600))["id"]
    _log(store, rid, _at(86400), f"{FLAKY}: starting (flaky)", f"{FLAKY}: no PR — tests flake under engine load")
    _log(store, rid, _at(86400), f"{RED}: starting (failing)", f"{RED}: no PR — already fixed on main")
    assert _blocked(store) == {RED: "reviewed_recently", FLAKY: "reviewed_recently"}
    # the red repo's verdict predates its newest red run → reopened early
    with store.tx() as cur:
        cur.execute("UPDATE lmnop_run_log SET at = %s WHERE msg LIKE %s", (_at(250), f"{RED}:%"))
    assert _blocked(store) == {RED: None, FLAKY: "reviewed_recently"}
    # an open LMNOP PR still says so
    with store.tx() as cur:
        cur.execute(
            "INSERT INTO lmnop_prs (repo, day, run_id, state) VALUES (%s, %s, %s, 'open')",
            (FLAKY, (NOW - timedelta(days=1)).date(), rid),
        )
    assert _blocked(store) == {RED: None, FLAKY: "open_pr_exists"}
    # 0 = off
    with store.tx() as cur:
        cur.execute("DELETE FROM lmnop_prs")
    assert _blocked(store, lmnop_review_cooldown_hours=0) == {RED: None, FLAKY: None}


@needs_pg
def test_findings_logs_how_many_repos_are_cooling(store, dsn, monkeypatch, capsys):  # noqa: F811
    import json

    rid = insert_run(store, now=datetime.now(UTC))["id"]
    rows = [
        {"repo": RED, "kind": "failing", "score": 50.0, "eligible_today": False, "blocked_reason": "reviewed_recently"},
        {"repo": FLAKY, "kind": "flaky", "score": 40.0, "eligible_today": True, "blocked_reason": None},
    ]
    snap = collect.Snapshot(datetime.now(UTC), 7, rows, "analytics")

    class NoWoodpecker:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(cli, "_wp", lambda settings: NoWoodpecker())
    monkeypatch.setattr(cli.collect, "gather", lambda *a, **kw: snap)
    s = Settings(app_env="local", environment="development", database_url=dsn, lmnop_app_id="")
    assert cli.main(["findings", "--json", "--run-id", str(rid)], settings=s) == cli.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert [(f["repo"], f["blocked_reason"]) for f in out] == [(FLAKY, None), (RED, "reviewed_recently")]
    assert store.run_log(rid)[-1]["msg"] == (
        "2 findings over 7 days (analytics); 1 eligible repos; 1 in their review cooldown"
    )
    assert store.run(rid)["candidates"] == 1


def test_gather_ignores_verify_job_pipelines():
    """LMNOP verify / MBS T2 jobs run other repos' code on the verify repo: never its findings."""
    rows = _rows()
    for n in range(40, 46):  # six red manual lmnop-verify / mbs-verify pipelines on a third repo
        raw = pipeline(n, "failure", event="manual", at=n * 10, deploy=None)
        raw["workflows"][0]["name"] = "lmnop-verify" if n % 2 else "mbs-verify"
        rows.append(pipeline_row(9, "exowatt-oss/cicd", raw))
    s = Settings(app_env="local", environment="development")
    snap = collect.gather(s, store=FakeStore(), analytics_rows=rows, wp=None, now=NOW)
    assert {f["repo"] for f in snap.findings} == {RED, FLAKY}
    assert snap.pipelines == len(_rows())
