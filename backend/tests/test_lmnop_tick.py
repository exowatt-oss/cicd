"""agents/lmnop/bin/tick end to end — the agent-cron unit's ExecStart (app-manifest `command:`):
the real script, the real `bin/lmnop tick-gate` (backend venv, `uv run --frozen`) and native
Postgres, with only `sudo` (the switch to the sandboxed `lmnop` worker user, bin/as-worker) faked:
it records the call instead of starting Claude. Proves a non-due tick never reaches the agent
runtime (so no model call), a due one starts exactly the agent runtime from the agent directory,
as the worker user, with LMNOP_RUN_ID, and a missing sandbox fails the run closed. Needs bash, uv
and CICD_TEST_DATABASE_URL. Never Docker."""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest

from app.lmnop.store import LmnopStore
from tests.lmnop_fixtures import insert_run

BASE = os.environ.get("CICD_TEST_DATABASE_URL")
REPO = Path(__file__).resolve().parents[2]
TICK = REPO / "agents" / "lmnop" / "bin" / "tick"
REAL_UV = shutil.which("uv")
AS_WORKER = str(TICK.parent / "as-worker")
AGENT_ARGV = "-m agent_runtime.handlers.cron --name lmnop"

pytestmark = pytest.mark.skipif(
    not (BASE and REAL_UV and shutil.which("bash")),
    reason="needs CICD_TEST_DATABASE_URL (native PostgreSQL), bash and uv",
)

FAKE_SUDO = """#!/usr/bin/env bash
# Stands in for `sudo -n -u lmnop -- <agent>/bin/as-worker <command…>`: records the call (the
# preflight `true` too) instead of switching users; FAKE_SANDBOX_FAIL=1 fails the preflight the way
# bin/as-worker does when bin/sandbox-check finds a missing layer.
[ "$1" = -n ] && [ "$2" = -u ] && [ "$4" = -- ] || { echo "fake sudo: unexpected $*" >&2; exit 64; }
user="$3"; shift 4
cmd="$1"; shift
if [ "$1" = true ]; then
  if [ -n "${FAKE_SANDBOX_FAIL:-}" ]; then
    echo "FAIL  can open a TCP connection to postgresql.example.internal:5432 (database firewall missing)" >&2
    exit 3
  fi
  exit 0
fi
printf '%s|%s|%s|%s|%s\\n' "$PWD" "${LMNOP_RUN_ID:-}" "$user" "$cmd" "$*" >> "$AGENT_MARK"
printf '%s\\n' "${LMNOP_PARALLEL:-unset}" >> "$AGENT_MARK.env"
exit 0
"""


@pytest.fixture()
def dsn():
    name = f"cicd_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    yield BASE.rsplit("/", 1)[0] + "/" + name
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture()
def env(tmp_path: Path, dsn: str) -> dict[str, str]:
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "sudo").write_text(FAKE_SUDO)
    (fake / "sudo").chmod(0o755)
    e = {k: v for k, v in os.environ.items() if not k.startswith(("LMNOP_", "VIRTUAL_ENV"))}
    e.update(
        PATH=f"{fake}:{e['PATH']}",
        AGENT_MARK=str(tmp_path / "agent-launches"),
        AGENT_NAME="lmnop",
        AGENT_TRIGGER="cron",
        APP_ENV="local",
        ENVIRONMENT="development",
        DATABASE_URL=dsn,
    )
    return e


def tick(env: dict[str, str], **extra: str) -> subprocess.CompletedProcess:
    # The unit runs `/bin/bash -c ./bin/tick` from WorkingDirectory=/opt/cicd/agents/lmnop.
    return subprocess.run(  # noqa: S603
        ["/bin/bash", "-c", "./bin/tick"],
        cwd=TICK.parent.parent,
        env={**env, **extra},
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )


def launches(env: dict[str, str]) -> list[list[str]]:
    p = Path(env["AGENT_MARK"])
    return [line.split("|") for line in p.read_text().splitlines()] if p.exists() else []


def test_tick_starts_the_agent_only_when_a_run_is_due(env: dict[str, str], dsn: str):
    store = LmnopStore(dsn)
    store.migrate()

    # 1. Fresh install, no slot due: exit 0, the agent runtime is never launched.
    r = tick(env)
    assert r.returncode == 0, r.stderr
    assert "lmnop tick: not due (not_due; Daily at 09:00 UTC" in r.stderr
    assert launches(env) == [] and r.stdout == ""

    # 2. "Run now": the gate opens the run, then execs the platform's default command
    #    from the agent directory, handing over the run id.
    store.request_run(actor="farce@exowatt.com")
    r = tick(env)
    assert r.returncode == 0, r.stderr
    [(cwd, run_id, user, worker, argv)] = launches(env)
    assert Path(cwd) == TICK.parent.parent
    assert (user, worker) == ("lmnop", AS_WORKER)
    python, rest = argv.split(" ", 1)
    assert rest == AGENT_ARGV and Path(python).resolve() == (REPO / ".venv" / "bin" / "python").resolve()
    run = store.run(int(run_id))
    assert run["status"] == "running" and run["trigger"] == "manual" and run["requested_by"] == "farce@exowatt.com"
    assert store.schedule_state().run_requested_at is None

    # 3. While that run is going, ticks start nothing.
    r = tick(env)
    assert r.returncode == 0 and "not due (running" in r.stderr and len(launches(env)) == 1

    # 4. The kill switch: nothing, even with a request pending.
    store.finish_run(int(run_id), status="succeeded", summary="ok")
    store.request_run(actor="farce@exowatt.com")
    r = tick(env, LMNOP_ENABLED="false")
    assert r.returncode == 0 and "switched off" in r.stderr and len(launches(env)) == 1

    # 5. Gate failure (database unreachable): the tick fails visibly and starts nothing.
    r = tick(env, DATABASE_URL="postgresql://nobody@127.0.0.1:1/none")
    assert r.returncode != 0 and "not starting the agent" in r.stderr and len(launches(env)) == 1


def test_a_due_slot_starts_one_run_and_the_next_tick_none(env: dict[str, str], dsn: str):
    store = LmnopStore(dsn)
    store.migrate()
    with store.tx() as cur:  # the schedule has been in effect for a while, last run long ago
        cur.execute("UPDATE lmnop_settings SET mode = 'every_n_hours', every_hours = 1, updated_at = '2026-01-01Z'")
    insert_run(store, now=datetime(2026, 1, 1, tzinfo=UTC), status="succeeded")
    assert tick(env).returncode == 0
    [(_, run_id, _user, _worker, _argv)] = launches(env)
    run = store.run(int(run_id))
    assert run["trigger"] == "cron" and run["slot_at"] is not None
    store.finish_run(run["id"], status="succeeded", summary="ok")
    r = tick(env)  # same hour: the slot is covered
    assert r.returncode == 0 and "not due (not_due; Every hour" in r.stderr and len(launches(env)) == 1


def _cgroup(tmp_path: Path, slice_max: str) -> dict[str, str]:
    """A fake cgroup tree: lmnop.slice (slice_max) > agent-cron@lmnop.service (the platform's 7.4 GiB)."""
    fs = tmp_path / "cgroup"
    unit = fs / "lmnop.slice" / "agent-cron@lmnop.service"
    unit.mkdir(parents=True)
    (fs / "lmnop.slice" / "memory.max").write_text(slice_max + "\n")
    (unit / "memory.max").write_text("7988051968\n")
    self_ = tmp_path / "self-cgroup"
    self_.write_text("0::/lmnop.slice/agent-cron@lmnop.service\n")
    return {"LMNOP_CGROUP_FS": str(fs), "LMNOP_CGROUP_SELF": str(self_)}


@pytest.mark.parametrize(
    ("slice_max", "parallel", "capped"),
    [
        ("3221225472", "unset", True),  # lmnop.slice installed: the configured parallelism stands
        ("max", "1", False),  # no cap anywhere on the path (only the CT-sized unit cap): serial
    ],
)
def test_the_resource_guard(env: dict[str, str], dsn: str, tmp_path: Path, slice_max, parallel, capped):
    store = LmnopStore(dsn)
    store.migrate()
    store.request_run(actor="farce@exowatt.com")
    r = tick(env, **_cgroup(tmp_path, slice_max))
    assert r.returncode == 0, r.stderr
    [(_, run_id, _user, _worker, _argv)] = launches(env)
    [par] = Path(env["AGENT_MARK"] + ".env").read_text().splitlines()
    assert par == parallel
    log = [m["msg"] for m in store.run_log(int(run_id))]
    if capped:
        assert "memory cap 3072 MiB" in r.stderr and not any("no LMNOP memory cap" in m for m in log)
    else:
        assert "no LMNOP memory cap" in r.stderr and any("working one repo at a time" in m for m in log)


def test_a_missing_sandbox_fails_the_run_closed(env: dict[str, str], dsn: str):
    store = LmnopStore(dsn)
    store.migrate()
    store.request_run(actor="farce@exowatt.com")
    r = tick(env, FAKE_SANDBOX_FAIL="1")
    assert r.returncode == 3 and "sandbox check failed; not starting the agent" in r.stderr
    assert launches(env) == []
    [run] = store.runs()
    assert run["status"] == "failed"
    assert any("database firewall missing" in m["msg"] for m in store.run_log(run["id"]))
