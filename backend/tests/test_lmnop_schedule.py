"""LMNOP's run schedule: slot math and the due decision (pure), the settings row, the tick gate's
advisory-lock race and the running guard (native Postgres via CICD_TEST_DATABASE_URL; each test
creates and drops its own database), and the /api/lmnop/schedule + run-now endpoints (admin vs
read-only). Never Docker."""

from __future__ import annotations

import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.lmnop import schedule as sched
from app.lmnop import service
from app.lmnop.schedule import Schedule
from app.lmnop.store import LmnopStore, RunInProgress
from app.routers import lmnop as lmnop_router
from tests.lmnop_fixtures import insert_run

BASE = os.environ.get("CICD_TEST_DATABASE_URL")
needs_pg = pytest.mark.skipif(not BASE, reason="CICD_TEST_DATABASE_URL not set (native PostgreSQL required)")


def utc(*a: int) -> datetime:
    return datetime(*a, tzinfo=UTC)


# 2026-10-26 is a Monday.
MON_1430 = utc(2026, 10, 26, 14, 30)

EVERY = lambda n: Schedule(mode="every_n_hours", every_hours=n)  # noqa: E731
DAILY = lambda h: Schedule(mode="daily", hour_utc=h)  # noqa: E731
WEEKLY = lambda wd, h: Schedule(mode="weekly", weekday=wd, hour_utc=h)  # noqa: E731
PAUSED = Schedule(mode="paused")


# ----------------------------------------------------------------- slot math (pure)


@pytest.mark.parametrize(
    ("s", "now", "latest", "nxt"),
    [
        (EVERY(1), MON_1430, utc(2026, 10, 26, 14), utc(2026, 10, 26, 15)),
        (EVERY(6), MON_1430, utc(2026, 10, 26, 12), utc(2026, 10, 26, 18)),
        (EVERY(8), MON_1430, utc(2026, 10, 26, 8), utc(2026, 10, 26, 16)),
        (EVERY(12), utc(2026, 10, 26, 23, 59), utc(2026, 10, 26, 12), utc(2026, 10, 27, 0)),  # across midnight
        (EVERY(6), utc(2026, 10, 26, 0, 0), utc(2026, 10, 26, 0), utc(2026, 10, 26, 6)),  # exactly on a slot
        (DAILY(9), MON_1430, utc(2026, 10, 26, 9), utc(2026, 10, 27, 9)),
        (DAILY(9), utc(2026, 10, 26, 8, 59), utc(2026, 10, 25, 9), utc(2026, 10, 26, 9)),
        (DAILY(0), utc(2026, 10, 26, 0, 0, 1), utc(2026, 10, 26, 0), utc(2026, 10, 27, 0)),
        (WEEKLY(0, 9), MON_1430, utc(2026, 10, 26, 9), utc(2026, 11, 2, 9)),  # Monday after the slot
        (WEEKLY(0, 15), MON_1430, utc(2026, 10, 19, 15), utc(2026, 10, 26, 15)),  # Monday before the slot
        (WEEKLY(4, 9), MON_1430, utc(2026, 10, 23, 9), utc(2026, 10, 30, 9)),  # Friday
        (WEEKLY(6, 23), MON_1430, utc(2026, 10, 25, 23), utc(2026, 11, 1, 23)),  # Sunday, wraps the week
    ],
)
def test_slots(s, now, latest, nxt):
    assert sched.latest_slot(s, now) == latest
    assert sched.next_slot(s, now) == nxt
    assert latest <= now < nxt


def test_slots_are_utc_whatever_the_input_zone():
    # A non-UTC aware time is converted; DST is irrelevant (everything is UTC).
    from zoneinfo import ZoneInfo

    ny = datetime(2026, 11, 1, 1, 30, tzinfo=ZoneInfo("America/New_York"))  # the DST-ending night
    assert sched.latest_slot(DAILY(5), ny) == utc(2026, 11, 1, 5)
    assert sched.next_slot(EVERY(1), ny) == utc(2026, 11, 1, 6)
    with pytest.raises(ValueError):
        sched.latest_slot(DAILY(5), datetime(2026, 11, 1, 1, 30))


def test_paused_has_no_slots_and_ticks():
    assert sched.latest_slot(PAUSED, MON_1430) is None and sched.next_slot(PAUSED, MON_1430) is None
    assert sched.next_tick(utc(2026, 10, 26, 14, 30)) == utc(2026, 10, 26, 14, 45)
    assert sched.next_tick(utc(2026, 10, 26, 14, 44, 59)) == utc(2026, 10, 26, 14, 45)
    assert sched.next_tick(utc(2026, 10, 26, 23, 50)) == utc(2026, 10, 27, 0, 0)


def test_describe_cron_and_validation():
    assert sched.describe(PAUSED) == "Paused" and sched.cron(PAUSED) == ""
    assert sched.describe(EVERY(1)) == "Every hour" and sched.cron(EVERY(1)) == "0 * * * *"
    assert sched.describe(EVERY(6)) == "Every 6 hours" and sched.cron(EVERY(6)) == "0 */6 * * *"
    assert sched.describe(DAILY(9)) == "Daily at 09:00 UTC" and sched.cron(DAILY(9)) == "0 9 * * *"
    assert sched.describe(WEEKLY(0, 9)) == "Weekly on Mon at 09:00 UTC" and sched.cron(WEEKLY(0, 9)) == "0 9 * * 1"
    assert sched.cron(WEEKLY(6, 21)) == "0 21 * * 0"  # cron's Sunday is 0
    assert sched.DEFAULT == DAILY(9)  # today's behaviour
    for bad in (
        Schedule(mode="hourly"),
        Schedule(mode="every_n_hours", every_hours=5),
        Schedule(hour_utc=24),
        Schedule(weekday=7),
    ):
        with pytest.raises(ValueError):
            bad.validate()


def _decide(s, now, **kw):
    base = {"effective_from": None, "last_started_at": None, "run_requested": False, "running": False}
    return sched.decide(s, now, **{**base, **kw})


def test_decide():
    now = MON_1430
    # scheduled: the latest slot (14:00) passed and nothing started since
    d = _decide(EVERY(1), now, last_started_at=utc(2026, 10, 26, 13, 0, 5))
    assert d.due and d.reason == "scheduled" and d.trigger == "cron" and d.slot == utc(2026, 10, 26, 14)
    # a run started at/after the slot covers it
    assert not _decide(EVERY(1), now, last_started_at=utc(2026, 10, 26, 14, 0, 3)).due
    # catch-up: four missed slots → due once; once a run started, not due until the next slot
    d = _decide(EVERY(1), now, last_started_at=utc(2026, 10, 26, 9, 0))
    assert d.due and d.slot == utc(2026, 10, 26, 14)
    assert not _decide(EVERY(1), now + timedelta(minutes=15), last_started_at=now).due
    assert _decide(EVERY(1), utc(2026, 10, 26, 15, 0, 1), last_started_at=now).due
    # a schedule changed after the slot starts at its next slot (no surprise catch-up)
    assert _decide(EVERY(6), now, effective_from=utc(2026, 10, 26, 14, 10)).reason == "not_due"
    assert _decide(EVERY(6), utc(2026, 10, 26, 18, 0, 1), effective_from=utc(2026, 10, 26, 14, 10)).due
    # paused: only an explicit request runs
    assert _decide(PAUSED, now).reason == "paused"
    d = _decide(PAUSED, now, run_requested=True)
    assert d.due and d.reason == "requested" and d.trigger == "manual" and d.slot is None
    # a fresh running run blocks everything, requests included; the kill switch beats all
    assert _decide(EVERY(1), now, running=True, run_requested=True).reason == "running"
    assert _decide(EVERY(1), now, run_requested=True, enabled=False).reason == "switched_off"


def test_next_run_at():
    now = MON_1430
    kw = {"effective_from": utc(2026, 10, 1), "last_started_at": utc(2026, 10, 26, 9, 0, 2), "run_requested": False}
    assert sched.next_run_at(DAILY(9), now, running=False, **kw) == utc(2026, 10, 27, 9)
    # due now (a slot to catch up, or a request): the next 15-minute tick
    assert sched.next_run_at(EVERY(1), now, running=False, **kw) == utc(2026, 10, 26, 14, 45)
    assert sched.next_run_at(DAILY(9), now, running=False, **{**kw, "run_requested": True}) == utc(2026, 10, 26, 14, 45)
    assert sched.next_run_at(PAUSED, now, running=False, **kw) is None
    assert sched.next_run_at(DAILY(9), now, running=False, enabled=False, **kw) is None
    assert sched.next_run_at(DAILY(9), now, running=True, **kw) == utc(2026, 10, 27, 9)


def test_settings_defaults():
    s = Settings(app_env="local", environment="development")
    assert s.lmnop_admin_emails == "" and s.lmnop_admins == set()
    assert s.lmnop_tick_minutes == 15 and s.lmnop_run_stale_hours == 1 and s.lmnop_enabled is True
    assert s.lmnop_automerge is True
    s2 = Settings(app_env="local", environment="development", lmnop_admin_emails=" A@x.com, b@x.com ,")
    assert s2.lmnop_admins == {"a@x.com", "b@x.com"}
    person = SimpleNamespace(email="A@X.com", is_bot=False)
    assert service.is_admin(s2, person)
    assert not service.is_admin(s2, SimpleNamespace(email="a@x.com", is_bot=True))
    assert not service.is_admin(s2, SimpleNamespace(email="c@x.com", is_bot=False))
    assert not service.is_admin(s2, None)


# ----------------------------------------------------------------- store (native Postgres)


@pytest.fixture()
def dsn():
    name = f"cicd_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    yield BASE.rsplit("/", 1)[0] + "/" + name
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture()
def store(dsn):
    s = LmnopStore(dsn)
    s.migrate()
    return s


def _tick(store, now, enabled=True):
    return store.tick(enabled=enabled, window_days=7, model="claude-opus", now=now)


def _effective(store, when: datetime) -> None:
    with store.tx() as cur:
        cur.execute("UPDATE lmnop_settings SET updated_at = %s WHERE id = 1", (when,))


@needs_pg
def test_settings_default_row_and_migrate_is_idempotent(store):
    before = datetime.now(UTC)
    st = store.schedule_state()
    assert st.schedule == sched.DEFAULT and st.updated_by == "default"
    assert st.updated_at <= datetime.now(UTC) and st.run_requested_at is None and st.running is None
    store.set_schedule(EVERY(6), actor="a@x.com")
    store.migrate()  # a redeploy never resets the setting
    st = store.schedule_state()
    assert st.schedule == EVERY(6) and st.updated_by == "a@x.com" and st.updated_at >= before
    with store.tx() as cur, pytest.raises(psycopg.errors.CheckViolation):
        cur.execute("UPDATE lmnop_settings SET every_hours = 5")


@needs_pg
def test_upgrade_from_the_pre_schedule_schema(store):
    # What production has before this change: no settings tables, lmnop_runs without the new columns.
    with store.tx() as cur:
        cur.execute("DROP TABLE lmnop_settings, lmnop_settings_log")
        cur.execute("ALTER TABLE lmnop_runs DROP COLUMN slot_at, DROP COLUMN requested_by")
        cur.execute(
            "INSERT INTO lmnop_runs (day, trigger, status, window_days, started_at) "
            "VALUES ('2026-10-25', 'cron', 'succeeded', 7, '2026-10-25T09:00:05Z')"
        )
    store.migrate()
    store.migrate()
    st = store.schedule_state()
    assert st.schedule == sched.DEFAULT and st.last_started_at == utc(2026, 10, 25, 9, 0, 5)
    assert store.latest_run()["slot_at"] is None and store.latest_run()["requested_by"] is None
    # the deploy itself is the effective-from time: no catch-up run for a slot before it
    assert _tick(store, datetime.now(UTC))[1] is None


@needs_pg
def test_fresh_install_waits_for_its_next_slot(store):
    now = datetime.now(UTC)
    d, run = _tick(store, now)
    assert run is None and d.reason == "not_due"  # today's 09:00 is older than the install
    nxt = store.schedule_state(now=now).next_run_at(now)
    assert nxt == sched.next_slot(sched.DEFAULT, now)


@needs_pg
def test_tick_opens_one_run_per_slot(store):
    _effective(store, utc(2026, 10, 1))
    store.set_schedule(EVERY(6), actor="a@x.com", now=utc(2026, 10, 26, 11))
    d, run = _tick(store, utc(2026, 10, 26, 11, 45))
    assert run is None  # 06:00 predates the change; next slot 12:00
    d, run = _tick(store, utc(2026, 10, 26, 12, 0, 4))
    assert d.reason == "scheduled" and run["trigger"] == "cron" and run["slot_at"] == utc(2026, 10, 26, 12)
    assert run["status"] == "running" and run["requested_by"] is None
    assert store.run_log(run["id"])[0]["msg"].startswith("run opened by the scheduler: scheduled slot 2026-10-26 12:00")
    # the same slot never runs twice: running, then finished
    assert _tick(store, utc(2026, 10, 26, 12, 15))[0].reason == "running"
    store.finish_run(run["id"], status="succeeded", summary="ok")
    assert _tick(store, utc(2026, 10, 26, 17, 45))[0].reason == "not_due"
    d, run2 = _tick(store, utc(2026, 10, 26, 18, 0, 2))
    assert run2 and run2["id"] != run["id"]
    # several runs on one UTC day are fine now (the per-repo PR rule is the ledger's, unchanged)
    assert run2["day"] == run["day"]


@needs_pg
def test_catch_up_runs_once(store):
    _effective(store, utc(2026, 10, 1))
    store.set_schedule(EVERY(1), actor="a@x.com", now=utc(2026, 10, 26, 2))
    insert_run(store, now=utc(2026, 10, 26, 3, 0, 5), status="succeeded")
    # the CT was down 03:00 → 09:40: six missed slots, one catch-up run
    d, run = _tick(store, utc(2026, 10, 26, 9, 40))
    assert run and run["slot_at"] == utc(2026, 10, 26, 9)
    store.finish_run(run["id"], status="succeeded", summary="ok")
    assert _tick(store, utc(2026, 10, 26, 9, 45))[1] is None
    assert _tick(store, utc(2026, 10, 26, 10, 0, 1))[1] is not None


@needs_pg
def test_paused_and_switched_off(store):
    store.set_schedule(PAUSED, actor="a@x.com")
    now = datetime.now(UTC) + timedelta(days=2)
    assert _tick(store, now)[0].reason == "paused"
    store.request_run(actor="a@x.com", now=now)
    assert _tick(store, now, enabled=False)[0].reason == "switched_off"  # the env kill switch wins
    assert store.schedule_state(now=now).run_requested_at is not None  # …and keeps the request
    d, run = _tick(store, now)
    assert d.reason == "requested" and run["trigger"] == "manual" and run["requested_by"] == "a@x.com"


@needs_pg
def test_run_request_is_consumed_exactly_once_under_concurrent_ticks(store):
    now = datetime.now(UTC)
    st = store.request_run(actor="a@x.com", now=now)
    assert st.run_requested_by == "a@x.com"
    assert store.request_run(actor="b@x.com", now=now).run_requested_by == "a@x.com"  # idempotent
    results: list = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(_tick(store, now + timedelta(seconds=1)))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    opened = [r for _, r in results if r is not None]
    assert len(opened) == 1 and opened[0]["trigger"] == "manual"
    assert sorted(d.reason for d, r in results if r is None) == ["running"] * 7
    assert store.schedule_state(now=now).run_requested_at is None
    with store.tx() as cur:
        cur.execute("SELECT count(*) AS n FROM lmnop_runs")
        assert cur.fetchone()["n"] == 1


@needs_pg
def test_concurrent_due_ticks_start_one_scheduled_run(store):
    _effective(store, utc(2026, 10, 1))
    store.set_schedule(DAILY(9), actor="a@x.com", now=utc(2026, 10, 2))
    results: list = []
    barrier = threading.Barrier(6)

    def worker():
        barrier.wait()
        results.append(_tick(store, utc(2026, 10, 26, 9, 0, 1)))

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len([r for _, r in results if r is not None]) == 1


@needs_pg
def test_running_guard_request_refused_and_stale_run_closed(store):
    now = datetime.now(UTC)
    run = insert_run(store, now=now - timedelta(hours=2))
    with pytest.raises(RunInProgress):
        store.request_run(actor="a@x.com", now=now)
    st = store.schedule_state(now=now)
    assert st.running["id"] == run["id"]
    # a timeline line keeps a long run fresh; 6 h of silence makes it dead
    store.log(run["id"], "still working", at=now - timedelta(minutes=5))
    assert store.schedule_state(now=now + timedelta(hours=5)).running is not None
    later = now + timedelta(hours=7)
    assert store.schedule_state(now=later).running is None  # reads never close anything
    st = store.request_run(actor="a@x.com", now=later)
    d, new = _tick(store, later)
    assert d.reason == "requested" and new is not None
    old = store.run(run["id"])
    assert old["status"] == "failed" and store.run_log(run["id"])[-1]["msg"].startswith("closed by the scheduler")


@needs_pg
def test_run_start_attaches_to_the_ticks_run(store):
    store.request_run(actor="a@x.com")
    d, run = _tick(store, datetime.now(UTC))
    got, how = store.run_start(trigger="cron", window_days=7, model=None, run_id=run["id"])
    assert how == "attached" and got["id"] == run["id"]
    got, how = store.run_start(trigger="cron", window_days=7, model=None)  # no hint: the fresh running run
    assert how == "attached" and got["id"] == run["id"]
    store.finish_run(run["id"], status="succeeded", summary="ok")
    got, how = store.run_start(trigger="cron", window_days=7, model=None, run_id=run["id"])
    assert got is None and how == "not_due"


@needs_pg
def test_schedule_changes_are_audited_and_noop_saves_are_not(store):
    t0 = utc(2026, 10, 26, 10)
    store.set_schedule(EVERY(6), actor="a@x.com", now=t0)
    st = store.set_schedule(EVERY(6), actor="b@x.com", now=t0 + timedelta(hours=1))
    assert st.updated_by == "a@x.com" and st.updated_at == t0  # nothing changed: nothing moves
    store.set_schedule(WEEKLY(2, 7), actor="b@x.com", now=t0 + timedelta(hours=2))
    store.request_run(actor="b@x.com", now=t0 + timedelta(hours=3))
    store.cancel_run_request(actor="a@x.com", now=t0 + timedelta(hours=4))
    store.cancel_run_request(actor="a@x.com", now=t0 + timedelta(hours=5))  # nothing pending: not logged
    log = store.settings_log()
    assert [(e["action"], e["actor"]) for e in log] == [
        ("cancel_run_now", "a@x.com"),
        ("run_now", "b@x.com"),
        ("schedule", "b@x.com"),
        ("schedule", "a@x.com"),
    ]
    assert log[2]["detail"]["from"] == "Every 6 hours" and log[2]["detail"]["to"] == "Weekly on Wed at 07:00 UTC"
    with pytest.raises(ValueError):
        store.set_schedule(Schedule(mode="every_n_hours", every_hours=7), actor="a@x.com")


# ----------------------------------------------------------------- API


ADMIN = "dev@exowatt.com"  # conftest's signed-in user


def use(monkeypatch, **kw) -> Settings:
    s = Settings(app_env="local", environment="development", **kw)
    monkeypatch.setattr(lmnop_router, "get_settings", lambda: s)
    service.clear_cache()
    return s


SCHEDULE_KEYS = {
    "mode",
    "every_hours",
    "hour_utc",
    "weekday",
    "description",
    "cron",
    "enabled",
    "next_run_at",
    "next_tick_at",
    "tick_minutes",
    "run_requested_at",
    "run_requested_by",
    "updated_by",
    "updated_at",
    "can_edit",
}


def test_schedule_without_a_database_is_read_only(auth_client: TestClient, monkeypatch):
    use(monkeypatch, cicd_demo_mode=False, database_url="", lmnop_admin_emails=ADMIN)
    g = auth_client.get("/api/lmnop/schedule").json()
    assert SCHEDULE_KEYS <= set(g)
    assert g["mode"] == "daily" and g["description"] == "Daily at 09:00 UTC" and g["cron"] == "0 9 * * *"
    assert g["can_edit"] is False and "DATABASE_URL" in g["problem"]
    assert g["next_run_at"].endswith("09:00:00Z")
    r = auth_client.put("/api/lmnop/schedule", json={"mode": "every_n_hours", "every_hours": 6})
    assert r.status_code == 503


def test_schedule_writes_need_an_admin(auth_client: TestClient, monkeypatch):
    use(monkeypatch, cicd_demo_mode=True, database_url="", lmnop_admin_emails="farce@exowatt.com")
    g = auth_client.get("/api/lmnop/schedule").json()
    assert g["can_edit"] is False and g["problem"] is None
    for method, path, body in (
        ("put", "/api/lmnop/schedule", {"mode": "daily", "hour_utc": 3}),
        ("post", "/api/lmnop/run-now", None),
        ("delete", "/api/lmnop/run-now", None),
    ):
        r = getattr(auth_client, method)(path, **({"json": body} if body else {}))
        assert r.status_code == 403, (method, path)
        assert "LMNOP admins" in r.json()["detail"]


def test_schedule_validation(auth_client: TestClient, monkeypatch):
    use(monkeypatch, cicd_demo_mode=True, database_url="", lmnop_admin_emails=ADMIN)
    for body in (
        {"mode": "hourly"},
        {"mode": "every_n_hours", "every_hours": 5},
        {"mode": "daily", "hour_utc": 24},
        {"mode": "weekly", "weekday": 7},
    ):
        assert auth_client.put("/api/lmnop/schedule", json=body).status_code == 422, body


def test_demo_mode_schedule_is_editable_in_memory(auth_client: TestClient, monkeypatch):
    use(monkeypatch, cicd_demo_mode=True, database_url="", lmnop_admin_emails=ADMIN)
    try:
        r = auth_client.put("/api/lmnop/schedule", json={"mode": "weekly", "weekday": 4, "hour_utc": 16})
        assert r.status_code == 200 and r.json()["description"] == "Weekly on Fri at 16:00 UTC"
        s = auth_client.get("/api/lmnop/summary").json()
        assert s["schedule"] == "0 16 * * 5" and s["schedule_description"] == "Weekly on Fri at 16:00 UTC"
        assert auth_client.post("/api/lmnop/run-now").json()["run_requested_by"] == ADMIN
        assert auth_client.delete("/api/lmnop/run-now").json()["run_requested_at"] is None
    finally:
        service._DEMO.clear()


@needs_pg
def test_schedule_api_end_to_end(auth_client: TestClient, monkeypatch, dsn):
    LmnopStore(dsn).migrate()
    use(monkeypatch, cicd_demo_mode=False, database_url=dsn, woodpecker_url="", lmnop_admin_emails=ADMIN)
    g = auth_client.get("/api/lmnop/schedule").json()
    assert g["can_edit"] is True and g["mode"] == "daily" and g["updated_by"] == "default" and g["history"] == []
    s = auth_client.get("/api/lmnop/summary").json()
    assert s["enabled"] is True and s["schedule"] == "0 9 * * *" and s["schedule_mode"] == "daily"
    assert s["schedule_description"] == "Daily at 09:00 UTC" and s["switched_off"] is False

    r = auth_client.put("/api/lmnop/schedule", json={"mode": "every_n_hours", "every_hours": 6, "hour_utc": 9})
    assert r.status_code == 200
    out = r.json()
    assert out["description"] == "Every 6 hours" and out["updated_by"] == ADMIN
    assert out["history"][0]["action"] == "schedule" and out["history"][0]["actor"] == ADMIN
    s = auth_client.get("/api/lmnop/summary").json()
    assert s["schedule"] == "0 */6 * * *" and s["schedule_description"] == "Every 6 hours"
    nxt = datetime.fromisoformat(s["next_run_at"].replace("Z", "+00:00"))
    assert nxt.hour % 6 == 0 and nxt.minute == 0 and nxt > datetime.now(UTC)

    # Run now: queued for the next tick; the summary counts down to the tick
    r = auth_client.post("/api/lmnop/run-now")
    assert r.status_code == 200 and r.json()["run_requested_by"] == ADMIN and r.json()["due"] is True
    s = auth_client.get("/api/lmnop/summary").json()
    assert s["run_requested_by"] == ADMIN and s["next_run_at"] == s["next_tick_at"]
    assert auth_client.delete("/api/lmnop/run-now").json()["run_requested_at"] is None

    # paused: no next run, `enabled` false (old clients show "Paused")
    out = auth_client.put("/api/lmnop/schedule", json={"mode": "paused"}).json()
    assert out["description"] == "Paused" and out["cron"] == "" and out["next_run_at"] is None
    s = auth_client.get("/api/lmnop/summary").json()
    assert s["enabled"] is False and s["schedule"] == "" and s["next_run_at"] is None

    # a run in progress: Run now is refused with 409
    insert_run(LmnopStore(dsn), now=datetime.now(UTC))
    r = auth_client.post("/api/lmnop/run-now")
    assert r.status_code == 409 and "in progress" in r.json()["detail"]
    assert auth_client.get("/api/lmnop/schedule").json()["running_run_id"] is not None

    # the env kill switch: nothing runs, not even Run now
    use(
        monkeypatch,
        cicd_demo_mode=False,
        database_url=dsn,
        woodpecker_url="",
        lmnop_admin_emails=ADMIN,
        lmnop_enabled=False,
    )
    assert auth_client.post("/api/lmnop/run-now").status_code == 409
    s = auth_client.get("/api/lmnop/summary").json()
    assert s["switched_off"] is True and s["enabled"] is False and s["next_run_at"] is None

    # a non-admin reads the same schedule, read-only
    use(monkeypatch, cicd_demo_mode=False, database_url=dsn, woodpecker_url="", lmnop_admin_emails="x@exowatt.com")
    g = auth_client.get("/api/lmnop/schedule").json()
    assert g["can_edit"] is False and g["mode"] == "paused" and len(g["history"]) >= 4
    assert auth_client.put("/api/lmnop/schedule", json={"mode": "daily"}).status_code == 403
