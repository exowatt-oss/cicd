"""The open-pr gate and the LMNOP store on native Postgres (CICD_TEST_DATABASE_URL, e.g.
postgresql://<you>@127.0.0.1:5433/cicd_lmnop_test; each test creates and drops its own DB).
GitHub is a fake; nothing leaves the machine. Never Docker."""

from __future__ import annotations

import os
import threading
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from app.config import Settings
from app.lmnop import cli, gate
from app.lmnop.github import GitHubError
from app.lmnop.store import LmnopStore
from tests.lmnop_fixtures import insert_run

BASE = os.environ.get("CICD_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not BASE, reason="CICD_TEST_DATABASE_URL not set (native PostgreSQL required)")

NOW = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)
TODAY = NOW.date()
REPO = "Exowatt-Labs/bingo"
EXCL = {"exowatt-labs/phifactory"}


@pytest.fixture()
def dsn():
    name = f"cicd_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    url = BASE.rsplit("/", 1)[0] + "/" + name
    yield url
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture()
def store(dsn):
    s = LmnopStore(dsn)
    s.migrate()
    s.migrate()  # idempotent
    return s


class FakeGH:
    def __init__(self):
        self.slug = "exowatt-lmnop"
        self.bot_login = "exowatt-lmnop[bot]"
        self.archived = False
        self.default_branch = "main"
        self.open: list[dict] = []
        self.all: list[dict] = []
        self.created: list[dict] = []
        self.fail_create = False
        self.create_delay = 0.0
        self.renamed_to: str | None = None
        self.lock = threading.Lock()

    def repo_info(self, repo):
        return {
            "full_name": self.renamed_to or repo,
            "archived": self.archived,
            "disabled": False,
            "default_branch": self.default_branch,
        }

    def bot_prs(self, repo, *, state="open", pages=3):
        with self.lock:
            return list(self.open if state == "open" else self.all)

    def create_pr(self, repo, *, head, base, title, body):
        time.sleep(self.create_delay)
        if self.fail_create:
            raise GitHubError("POST /pulls: HTTP 422 No commits between main and lmnop/x")
        with self.lock:
            n = 100 + len(self.created)
            pr = {
                "number": n,
                "html_url": f"https://github.com/{repo}/pull/{n}",
                "head": {"sha": "f" * 40},
                "created_at": NOW.isoformat(),
                "title": title,
                "body": body,
                "base": base,
                "headref": head,
            }
            self.created.append(pr)
            self.open.append(pr)
            self.all.insert(0, pr)
            return pr


def run_id(store, day_offset=0):
    return insert_run(store, now=NOW + timedelta(days=day_offset))["id"]


def open_(store, gh, rid, repo=REPO, branch="lmnop/2026-10-25-fix", now=NOW, **kw):
    return gate.open_pr(
        store,
        gh,
        run_id=rid,
        repo=repo,
        branch=branch,
        title="fix flaky ws test",
        body="## Why\nevidence",
        kinds=kw.pop("kinds", ["flaky"]),
        excluded=EXCL,
        now=now,
        **kw,
    )


# ----------------------------------------------------------------- gate


def test_open_then_same_day_refused_by_ledger(store):
    gh = FakeGH()
    rid = run_id(store)
    opened = open_(store, gh, rid)
    assert opened.url.endswith("/pull/100") and opened.day == TODAY.isoformat()
    pr = gh.created[0]
    assert pr["title"].startswith("LMNOP: ")
    assert f"LMNOP run #{rid}" in pr["body"] and "LMNOP " in pr["body"].split("·")[-1]
    rows = store.prs()
    assert [(r["repo"], r["day"], r["number"], r["state"], r["kinds"]) for r in rows] == [
        (REPO, TODAY, 100, "open", ["flaky"])
    ]
    # GitHub forgets (e.g. PR closed + list empty) — the ledger alone still refuses today.
    gh.open.clear()
    gh.all.clear()
    with pytest.raises(gate.Refused) as e:
        open_(store, gh, rid, branch="lmnop/2026-10-25-other")
    assert e.value.reason == "pr_opened_today"
    assert len(gh.created) == 1


def test_open_pr_from_an_earlier_day_blocks(store):
    gh = FakeGH()
    open_(store, gh, run_id(store, -2), now=NOW - timedelta(days=2))
    gh.all[0]["created_at"] = (NOW - timedelta(days=2)).isoformat()
    gh.open.clear()  # GitHub has nothing open; the ledger still says open
    with pytest.raises(gate.Refused) as e:
        open_(store, gh, run_id(store))
    assert e.value.reason == "open_pr_exists"
    # Once the ledger knows it merged, the repo is eligible again.
    store.update_pr(store.prs()[0]["id"], state="merged")
    assert open_(store, gh, run_id(store)).number == 101


def test_github_open_pr_blocks_even_without_ledger(store):
    gh = FakeGH()
    gh.open = [{"number": 7, "html_url": "https://github.com/x/pull/7", "created_at": "2026-10-20T09:00:00Z"}]
    with pytest.raises(gate.Refused) as e:
        open_(store, gh, run_id(store))
    assert e.value.reason == "open_pr_exists"
    assert store.prs() == [] and gh.created == []


def test_github_pr_created_today_blocks(store):
    gh = FakeGH()
    gh.all = [{"number": 8, "html_url": "u", "state": "closed", "created_at": "2026-10-25T09:05:00Z"}]
    with pytest.raises(gate.Refused) as e:
        open_(store, gh, run_id(store))
    assert e.value.reason == "pr_opened_today"
    gh.all = [{"number": 8, "html_url": "u", "state": "closed", "created_at": "2026-10-24T23:59:00Z"}]
    assert open_(store, gh, run_id(store)).number == 100  # yesterday (UTC) does not count


def test_failed_create_rolls_back_the_claim(store):
    gh = FakeGH()
    gh.fail_create = True
    with pytest.raises(GitHubError):
        open_(store, gh, run_id(store))
    assert store.prs() == []
    gh.fail_create = False
    assert open_(store, gh, run_id(store)).number == 100


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"repo": "Exowatt-Labs/PhiFactory"}, "excluded"),
        ({"branch": "main"}, "bad_branch"),
        ({"branch": "fix/x"}, "bad_branch"),
        ({"kinds": ["vibes"]}, "bad_kind"),
    ],
)
def test_static_refusals(store, kw, reason):
    with pytest.raises(gate.Refused) as e:
        open_(store, FakeGH(), run_id(store), **kw)
    assert e.value.reason == reason


def test_archived_unknown_run_and_renamed(store):
    gh = FakeGH()
    gh.archived = True
    with pytest.raises(gate.Refused) as e:
        open_(store, gh, run_id(store))
    assert e.value.reason == "archived"
    with pytest.raises(gate.Refused) as e:
        open_(store, FakeGH(), 999_999)
    assert e.value.reason == "unknown_run"
    gh = FakeGH()
    gh.renamed_to = "Exowatt-Labs/Bingo2"
    assert open_(store, gh, run_id(store)).repo == "Exowatt-Labs/Bingo2"
    with pytest.raises(gate.Refused):  # the old name maps onto the same canonical repo
        open_(store, gh, run_id(store), branch="lmnop/again")


def test_unique_repo_day_is_a_database_rule(store):
    rid = run_id(store)
    with store.tx() as cur:
        cur.execute("INSERT INTO lmnop_prs (repo, day, run_id) VALUES (%s, %s, %s)", (REPO, TODAY, rid))
    with pytest.raises(psycopg.errors.UniqueViolation):
        with store.tx() as cur:
            cur.execute("INSERT INTO lmnop_prs (repo, day, run_id) VALUES (%s, %s, %s)", (REPO, TODAY, rid))
    with pytest.raises(psycopg.errors.UniqueViolation):  # case-insensitive too
        with store.tx() as cur:
            cur.execute("INSERT INTO lmnop_prs (repo, day, run_id) VALUES (%s, %s, %s)", (REPO.lower(), TODAY, rid))


def test_concurrent_gates_open_exactly_one_pr(store):
    gh = FakeGH()
    gh.create_delay = 0.3  # the advisory lock must cover check + create
    rid = run_id(store)
    results: list[object] = []

    def go(i):
        try:
            results.append(open_(store, gh, rid, branch=f"lmnop/2026-10-25-{i}"))
        except gate.Refused as e:
            results.append(e.reason)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(gh.created) == 1
    assert sorted(r for r in results if isinstance(r, str)) == ["pr_opened_today"] * 3
    assert len(store.prs()) == 1


def test_cli_open_pr_exit_codes(store, dsn, tmp_path: Path, monkeypatch, capsys):
    gh = FakeGH()
    monkeypatch.setattr(cli.LmnopGitHub, "from_settings", classmethod(lambda cls, s, **kw: gh))
    s = Settings(
        app_env="local", environment="development", database_url=dsn, lmnop_app_id="1", lmnop_app_key_b64="eA=="
    )
    rid = run_id(store)
    body = tmp_path / "body.md"
    body.write_text("## Why\nx\n")
    args = [
        "open-pr",
        "--run-id",
        str(rid),
        "--repo",
        REPO,
        "--branch",
        "lmnop/2026-10-25-x",
        "--title",
        "t",
        "--body-file",
        str(body),
        "--kind",
        "failing",
    ]
    assert cli.main(args, settings=s) == cli.EXIT_OK
    assert capsys.readouterr().out.strip().startswith("https://github.com/Exowatt-Labs/bingo/pull/")
    assert cli.main(args, settings=s) == cli.EXIT_REFUSED
    err = capsys.readouterr().err
    assert '"refused": "pr_opened_today"' in err or '"refused": "open_pr_exists"' in err
    log = [r["msg"] for r in store.run_log(rid)]
    assert any("PR #100 opened" in m for m in log) and any("open-pr refused" in m for m in log)


# ----------------------------------------------------------------- store


def test_post_run_hook_records_cost_and_closes_a_dangling_run(store, dsn, monkeypatch):
    other = insert_run(store, now=datetime.now(UTC) - timedelta(minutes=5), trigger="cron")
    run = insert_run(store, now=datetime.now(UTC), trigger="cron")
    # The tick gate hands the agent process its run id: the hook closes exactly that run.
    monkeypatch.setenv("LMNOP_RUN_ID", str(other["id"]))
    monkeypatch.setenv("AGENT_RUN_COST_USD", "0.5")
    monkeypatch.setenv("AGENT_RUN_SUCCESS", "true")
    s0 = Settings(app_env="local", environment="development", database_url=dsn)
    assert cli.main(["post-run"], settings=s0) == 0
    assert store.run(other["id"])["status"] == "partial" and store.run(run["id"])["status"] == "running"
    assert store.run(other["id"])["cost_usd"] == pytest.approx(0.5)
    monkeypatch.delenv("LMNOP_RUN_ID")
    # Without LMNOP_RUN_ID: the newest run.
    monkeypatch.setenv("AGENT_RUN_COST_USD", "3.25")
    monkeypatch.setenv("AGENT_RUN_SUCCESS", "false")
    monkeypatch.setenv("AGENT_RUN_MODEL", "claude-opus")
    s = Settings(app_env="local", environment="development", database_url=dsn)
    assert cli.main(["post-run"], settings=s) == 0
    row = store.run(run["id"])
    assert row["cost_usd"] == pytest.approx(3.25) and row["status"] == "failed" and row["finished_at"]
    # a finished run keeps its status; cost accumulates
    store.finish_run(run["id"], status="succeeded", summary="ok")
    monkeypatch.setenv("AGENT_RUN_SUCCESS", "true")
    assert cli.main(["post-run"], settings=s) == 0
    row = store.run(run["id"])
    assert row["status"] == "succeeded" and row["cost_usd"] == pytest.approx(6.5)


def test_ledger_blocks_totals_and_today(store):
    rid = run_id(store)
    with store.tx() as cur:
        cur.execute(
            """INSERT INTO lmnop_prs (repo, day, run_id, state) VALUES
               ('o/a', %s, %s, 'open'), ('o/b', %s, %s, 'open'), ('o/c', %s, %s, 'merged')""",
            (TODAY, rid, TODAY - timedelta(days=3), rid, TODAY - timedelta(days=2), rid),
        )
    assert store.ledger_blocks(TODAY) == {"o/a": "pr_opened_today", "o/b": "open_pr_exists"}
    assert store.totals() == {"runs": 1, "prs_opened": 3, "prs_merged": 1, "prs_closed_stuck": 0, "repos_touched": 3}
    assert store.today(TODAY) == {"date": TODAY.isoformat(), "prs_opened": 1, "repos_with_pr_today": ["o/a"]}
    assert isinstance(TODAY, date)


def test_cli_run_lifecycle(store, dsn, tmp_path: Path, capsys, monkeypatch):
    import json as _json

    monkeypatch.delenv("LMNOP_RUN_ID", raising=False)
    s = Settings(app_env="local", environment="development", database_url=dsn)
    paused = Settings(app_env="local", environment="development", database_url=dsn, lmnop_enabled=False)
    assert cli.main(["run-start"], settings=paused) == 0
    assert _json.loads(capsys.readouterr().out) == {"paused": True, "reason": "LMNOP_ENABLED=false"}
    # A fresh install's schedule (daily 09:00) starts at its next slot: a cron run-start
    # with no run opened by the tick is not due, and says so (the agent stops).
    assert cli.main(["run-start", "--trigger", "cron"], settings=s) == 0
    nd = _json.loads(capsys.readouterr().out)
    assert nd["not_due"] is True and nd["reason"] == "not_due" and nd["schedule"] == "Daily at 09:00 UTC"
    assert nd["next_run_at"].endswith("T09:00:00Z")
    # manual: opens a run outside the schedule; a second run-start attaches to it
    assert cli.main(["run-start", "--trigger", "manual"], settings=s) == 0
    first = _json.loads(capsys.readouterr().out)
    assert first["already_done"] is False and first["status"] == "running" and first["attached"] is False
    rid = first["run_id"]
    assert cli.main(["run-start", "--trigger", "cron"], settings=s) == 0
    again = _json.loads(capsys.readouterr().out)
    assert again["run_id"] == rid and again["attached"] is True
    assert cli.main(["run-log", "--run-id", str(rid), "looking", "at", "forca"], settings=s) == 0
    summary = tmp_path / "s.md"
    summary.write_text("## LMNOP run\n- forca: skipped\n")
    assert (
        cli.main(
            [
                "run-finish",
                "--run-id",
                str(rid),
                "--status",
                "partial",
                "--summary-file",
                str(summary),
                "--skipped",
                "1",
            ],
            settings=s,
        )
        == 0
    )
    capsys.readouterr()
    # finished: nothing to attach to, and no slot is due
    assert cli.main(["run-start", "--trigger", "cron"], settings=s) == 0
    assert _json.loads(capsys.readouterr().out)["not_due"] is True
    row = store.run(rid)
    assert row["status"] == "partial" and row["skipped"] == 1 and row["summary"].startswith("## LMNOP run")
    msgs = [r["msg"] for r in store.run_log(rid)]
    assert msgs[0].startswith("run opened by run-start (manual")
    assert msgs[1:] == ["run-start (cron): agent attached", "looking at forca", "run-finish (partial)"]
    assert cli.main(["run-log", "--run-id", "424242", "x"], settings=s) == cli.EXIT_ERR
