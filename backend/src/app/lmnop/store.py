"""LMNOP state in the app's Postgres (same DSN and pooler rules as the watcher and
the analytics collector: short explicit transactions, no session ``SET``, no
prepared statements, transaction-scoped advisory locks only).

Tables (created idempotently by :meth:`LmnopStore.migrate`):

* ``lmnop_settings``  — the run schedule (one row, set from the console's LMNOP tab) and a
  pending "Run now" request. :mod:`app.lmnop.schedule` has the slot rules.
* ``lmnop_settings_log`` — who changed the schedule / asked for a run, and when.
* ``lmnop_runs``      — one row per agent run, opened by the tick gate (or ``run-start``)
  under the ``lmnop:run-start`` advisory lock, so two ticks can never both start one.
* ``lmnop_run_log``   — the run's timeline (what the agent did, in its words); repo workers'
  no-PR verdicts in it drive the review cooldown (:meth:`LmnopStore.review_cooldowns`).
* ``lmnop_findings``  — the ranked analyzer snapshot each run worked from.
* ``lmnop_prs``       — the PR ledger. ``UNIQUE (repo, day)`` (plus a case-insensitive
  unique index) makes "at most one LMNOP PR per repo per UTC day" a database rule,
  not just an agent promise.
* ``lmnop_log_sigs``  — per failing step: infra-or-not + failing test ids parsed from
  its (immutable) log, so the analyzer reads each log once.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.lmnop import schedule as sched
from app.lmnop.classify import LogSig
from app.watcher.store import normalise_dsn

SCHEMA = """
CREATE TABLE IF NOT EXISTS lmnop_runs (
    id           bigserial PRIMARY KEY,
    day          date NOT NULL,
    trigger      text NOT NULL DEFAULT 'cron',
    status       text NOT NULL DEFAULT 'running',
    started_at   timestamptz NOT NULL DEFAULT now(),
    finished_at  timestamptz,
    window_days  integer NOT NULL DEFAULT 7,
    candidates   integer NOT NULL DEFAULT 0,
    skipped      integer NOT NULL DEFAULT 0,
    model        text,
    cost_usd     double precision,
    summary      text,
    CONSTRAINT lmnop_runs_status CHECK (status IN ('running', 'succeeded', 'failed', 'partial')),
    CONSTRAINT lmnop_runs_trigger CHECK (trigger IN ('cron', 'manual'))
);
CREATE INDEX IF NOT EXISTS lmnop_runs_day_idx ON lmnop_runs (day DESC, id DESC);

CREATE TABLE IF NOT EXISTS lmnop_run_log (
    id      bigserial PRIMARY KEY,
    run_id  bigint NOT NULL REFERENCES lmnop_runs (id) ON DELETE CASCADE,
    at      timestamptz NOT NULL DEFAULT now(),
    msg     text NOT NULL
);
CREATE INDEX IF NOT EXISTS lmnop_run_log_run_idx ON lmnop_run_log (run_id, id);

CREATE TABLE IF NOT EXISTS lmnop_findings (
    run_id  bigint NOT NULL REFERENCES lmnop_runs (id) ON DELETE CASCADE,
    rank    integer NOT NULL,
    repo    text NOT NULL,
    kind    text NOT NULL,
    score   double precision NOT NULL,
    data    jsonb NOT NULL,
    PRIMARY KEY (run_id, repo, kind)
);

CREATE TABLE IF NOT EXISTS lmnop_prs (
    id          bigserial PRIMARY KEY,
    repo        text NOT NULL,
    day         date NOT NULL,
    run_id      bigint REFERENCES lmnop_runs (id) ON DELETE SET NULL,
    number      integer,
    url         text,
    title       text NOT NULL DEFAULT '',
    branch      text,
    head_sha    text,
    kinds       text[] NOT NULL DEFAULT '{}',
    state       text NOT NULL DEFAULT 'open',
    ci_state    text,
    opened_at   timestamptz NOT NULL DEFAULT now(),
    closed_at   timestamptz,
    updated_at  timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT lmnop_prs_repo_day UNIQUE (repo, day),
    CONSTRAINT lmnop_prs_state CHECK (state IN ('open', 'merged', 'closed'))
);
CREATE UNIQUE INDEX IF NOT EXISTS lmnop_prs_repo_day_ci ON lmnop_prs (lower(repo), day);
CREATE INDEX IF NOT EXISTS lmnop_prs_open_idx ON lmnop_prs (lower(repo)) WHERE state = 'open';

CREATE TABLE IF NOT EXISTS lmnop_log_sigs (
    step_id   bigint PRIMARY KEY,
    repo_id   integer NOT NULL,
    number    integer NOT NULL,
    infra     boolean NOT NULL,
    tests     text[] NOT NULL DEFAULT '{}',
    seen_at   timestamptz NOT NULL DEFAULT now()
);

-- The run schedule: exactly one row. Created with the default (daily at 09:00 UTC) and
-- updated_at = the first migrate, so a fresh install starts at its next slot. Slots older
-- than updated_at never count (a changed schedule starts at its next slot, no catch-up).
CREATE TABLE IF NOT EXISTS lmnop_settings (
    id                smallint PRIMARY KEY DEFAULT 1,
    mode              text NOT NULL DEFAULT 'daily',
    every_hours       integer NOT NULL DEFAULT 6,
    hour_utc          integer NOT NULL DEFAULT 9,
    weekday           integer NOT NULL DEFAULT 0,
    updated_by        text NOT NULL DEFAULT 'default',
    updated_at        timestamptz NOT NULL DEFAULT now(),
    run_requested_at  timestamptz,
    run_requested_by  text,
    CONSTRAINT lmnop_settings_single CHECK (id = 1),
    CONSTRAINT lmnop_settings_mode CHECK (mode IN ('paused', 'every_n_hours', 'daily', 'weekly')),
    CONSTRAINT lmnop_settings_every CHECK (every_hours IN (1, 2, 3, 4, 6, 8, 12)),
    CONSTRAINT lmnop_settings_hour CHECK (hour_utc BETWEEN 0 AND 23),
    CONSTRAINT lmnop_settings_weekday CHECK (weekday BETWEEN 0 AND 6)
);
INSERT INTO lmnop_settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS lmnop_settings_log (
    id      bigserial PRIMARY KEY,
    at      timestamptz NOT NULL DEFAULT now(),
    actor   text NOT NULL,
    action  text NOT NULL,
    detail  jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS lmnop_settings_log_at_idx ON lmnop_settings_log (at DESC, id DESC);

DO $$ BEGIN  -- checked first: an ALTER would take an exclusive lock on every 15-minute tick
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema()
                   AND table_name = 'lmnop_runs' AND column_name = 'slot_at') THEN
        ALTER TABLE lmnop_runs ADD COLUMN slot_at timestamptz, ADD COLUMN requested_by text;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS lmnop_runs_started_idx ON lmnop_runs (started_at DESC);

-- refresh-prs closes stuck LMNOP PRs (conflict / red CI for a day / open for days) and says why;
-- ci_red_since = when the current head was first seen red (reset when the head or CI changes).
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = current_schema()
                   AND table_name = 'lmnop_prs' AND column_name = 'close_reason') THEN
        ALTER TABLE lmnop_prs ADD COLUMN close_reason text, ADD COLUMN ci_red_since timestamptz;
    END IF;
END $$;
"""

# migrate() runs on every CLI call, and SCHEMA's CREATE INDEX IF NOT EXISTS takes a SHARE lock on
# each table even when the index exists: with parallel repo workers that would make every
# `run-log` wait behind every other worker's migrate. When every table and every later-added
# column is already there, migrate does nothing. Keep this probe in step with SCHEMA.
_TABLES = (
    "lmnop_runs",
    "lmnop_run_log",
    "lmnop_findings",
    "lmnop_prs",
    "lmnop_log_sigs",
    "lmnop_settings",
    "lmnop_settings_log",
    "lmnop_runs_started_idx",
)
_ADDED_COLUMNS = (
    ("lmnop_runs", "slot_at"),
    ("lmnop_runs", "requested_by"),
    ("lmnop_prs", "close_reason"),
    ("lmnop_prs", "ci_red_since"),
)
SCHEMA_PROBE = (
    "SELECT "
    + " AND ".join(f"to_regclass('{t}') IS NOT NULL" for t in _TABLES)
    + " AND (SELECT count(*) FROM information_schema.columns WHERE table_schema = current_schema() AND ("
    + " OR ".join(f"(table_name = '{t}' AND column_name = '{c}')" for t, c in _ADDED_COLUMNS)
    + f")) = {len(_ADDED_COLUMNS)} AS ok"
)

RUN_COLS = (
    "id, day, trigger, status, started_at, finished_at, window_days, candidates, skipped, model, cost_usd, summary, "
    "slot_at, requested_by"
)
PR_COLS = (
    "id, repo, day, run_id, number, url, title, branch, head_sha, kinds, state, ci_state, opened_at, closed_at, "
    "close_reason, ci_red_since"
)
SETTINGS_COLS = "mode, every_hours, hour_utc, weekday, updated_by, updated_at, run_requested_at, run_requested_by"
RUN_START_LOCK = "SELECT pg_advisory_xact_lock(hashtext('lmnop:run-start'))"
REFRESH_LOCK = "SELECT pg_try_advisory_xact_lock(hashtext('lmnop:refresh-prs')) AS got"

# Review cooldown (docs/lmnop.md rule 7), read from lines repo workers already write to the run log
# (agents/lmnop/CLAUDE.md step 5a): "<Owner/name>: starting (<kinds>)" first, and for a repo they
# leave without a PR a verdict "<Owner/name>: no PR — <why>" (older runs: "…: skipped, <why>").
# A verdict counts only for a repo a worker started in the same run, so the main agent's own
# "<repo>: skipped (not eligible / out of time)" lines never start or renew a cooldown.
COOLDOWN_REASONS = ("reviewed_recently", "closed_stuck_recently")
_LOG_REPO = r"^\s*(?P<repo>[\w.-]+/[\w.-]+)\s*:\s*"
VERDICT_RE = re.compile(_LOG_REPO + r"(?:no[ _-]?PR|skipped)\b", re.IGNORECASE)
STARTED_RE = re.compile(_LOG_REPO + r"starting\b", re.IGNORECASE)
# How long before the window a verdict's "starting" line may be (a run is capped at 45 min).
_RUN_SPAN = timedelta(hours=1)


def verdict_repo(msg: str) -> str | None:
    """lower(repo) when ``msg`` is a worker's no-PR verdict, else None."""
    m = VERDICT_RE.match(msg)
    return m["repo"].lower() if m else None


class RunInProgress(Exception):
    """A fresh run is still going: nothing new may start (or be requested) now."""

    def __init__(self, run_id: int):
        super().__init__(f"run {run_id} is still in progress")
        self.run_id = run_id


@dataclass(frozen=True)
class ScheduleState:
    """The settings row plus what the slot logic needs from ``lmnop_runs``."""

    schedule: sched.Schedule
    updated_by: str | None
    updated_at: datetime | None
    run_requested_at: datetime | None
    run_requested_by: str | None
    last_started_at: datetime | None
    running: dict | None  # the fresh 'running' run, if any

    def decide(self, now: datetime, *, enabled: bool = True) -> sched.Decision:
        return sched.decide(
            self.schedule,
            now,
            effective_from=self.updated_at,
            last_started_at=self.last_started_at,
            run_requested=self.run_requested_at is not None,
            running=self.running is not None,
            enabled=enabled,
        )

    def next_run_at(self, now: datetime, *, enabled: bool = True, tick_minutes: int = 15) -> datetime | None:
        return sched.next_run_at(
            self.schedule,
            now,
            effective_from=self.updated_at,
            last_started_at=self.last_started_at,
            run_requested=self.run_requested_at is not None,
            running=self.running is not None,
            enabled=enabled,
            tick_minutes=tick_minutes,
        )


def _schedule_of(row: dict) -> sched.Schedule:
    return sched.Schedule(
        mode=row["mode"], every_hours=row["every_hours"], hour_utc=row["hour_utc"], weekday=row["weekday"]
    )


def utc_today(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).astimezone(UTC).date()


def repo_lock_key(repo: str) -> str:
    return "lmnop:" + repo.strip().lower()


class LmnopStore:
    def __init__(self, dsn: str):
        self.dsn = normalise_dsn(dsn)

    @contextmanager
    def tx(self) -> Iterator[psycopg.Cursor]:
        with psycopg.connect(self.dsn, prepare_threshold=None, connect_timeout=8, row_factory=dict_row) as conn:
            with conn.transaction(), conn.cursor() as cur:
                yield cur

    def migrate(self) -> None:
        with self.tx() as cur:
            cur.execute(SCHEMA_PROBE)
            if (cur.fetchone() or {}).get("ok"):
                return
        with self.tx() as cur:
            # Concurrent first runs (web + CLI) must not race the CREATEs.
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('lmnop:migrate'))")
            cur.execute(SCHEMA)

    # ------------------------------------------------------------------ schedule + run start
    #
    # Every path that may start a run (the 15-minute tick gate, the agent's run-start, a
    # "Run now" request) runs under the same transaction-scoped advisory lock and decides
    # from one consistent ScheduleState, so two ticks can never both start a run and a
    # request is consumed exactly once.

    def _state(self, cur: psycopg.Cursor, now: datetime, stale_hours: float, *, close_stale: bool) -> ScheduleState:
        cur.execute(f"SELECT {SETTINGS_COLS} FROM lmnop_settings WHERE id = 1 FOR UPDATE")
        row = cur.fetchone()
        if row is None:  # deleted by hand: back to the default, effective now
            cur.execute(f"INSERT INTO lmnop_settings (id, updated_at) VALUES (1, %s) RETURNING {SETTINGS_COLS}", (now,))
            row = cur.fetchone()
        cur.execute("SELECT max(started_at) AS t FROM lmnop_runs")
        last = (cur.fetchone() or {}).get("t")
        # Heartbeat = the newest of the run's start and its last timeline line.
        cur.execute(
            f"""SELECT {RUN_COLS},
                       GREATEST(started_at, COALESCE(
                           (SELECT max(l.at) FROM lmnop_run_log l WHERE l.run_id = r.id), started_at)) AS heartbeat
                FROM lmnop_runs r WHERE status = 'running' ORDER BY id DESC"""
        )
        running = None
        cutoff = now - timedelta(hours=stale_hours)
        for r in cur.fetchall():
            if r["heartbeat"] > cutoff:
                running = running or dict(r)
            elif close_stale:
                # Longer than any run may take (bin/tick caps runs at 45 min): the process is gone.
                cur.execute(
                    "UPDATE lmnop_runs SET status = 'failed', finished_at = %s WHERE id = %s AND status = 'running'",
                    (now, r["id"]),
                )
                cur.execute(
                    "INSERT INTO lmnop_run_log (run_id, at, msg) VALUES (%s, %s, %s)",
                    (r["id"], now, f"closed by the scheduler: no activity for {stale_hours:g} h"),
                )
        return ScheduleState(
            schedule=_schedule_of(row),
            updated_by=row["updated_by"],
            updated_at=row["updated_at"],
            run_requested_at=row["run_requested_at"],
            run_requested_by=row["run_requested_by"],
            last_started_at=last,
            running=running,
        )

    def _open_run(
        self,
        cur: psycopg.Cursor,
        st: ScheduleState,
        d: sched.Decision,
        *,
        now: datetime,
        window_days: int,
        model: str | None,
        via: str,
    ) -> dict:
        requested_by = st.run_requested_by if d.reason == "requested" else None
        cur.execute(
            f"""INSERT INTO lmnop_runs (day, trigger, window_days, model, started_at, slot_at, requested_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING {RUN_COLS}""",
            (utc_today(now), d.trigger or "manual", window_days, model, now, d.slot, requested_by),
        )
        run = dict(cur.fetchone())
        if d.reason == "requested":
            cur.execute("UPDATE lmnop_settings SET run_requested_at = NULL, run_requested_by = NULL WHERE id = 1")
            asked = st.run_requested_at.astimezone(UTC).strftime("%H:%M UTC") if st.run_requested_at else "?"
            msg = f"run opened by the {via}: Run now, requested by {requested_by or 'someone'} at {asked}"
        elif d.reason == "forced":
            msg = f"run opened by {via} (manual, outside the schedule)"
        else:
            slot = d.slot.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC") if d.slot else "?"
            msg = f"run opened by the {via}: scheduled slot {slot} ({sched.describe(st.schedule)})"
        cur.execute("INSERT INTO lmnop_run_log (run_id, at, msg) VALUES (%s, %s, %s)", (run["id"], now, msg))
        return run

    def schedule_state(self, *, now: datetime | None = None, stale_hours: float = 6) -> ScheduleState:
        now = now or datetime.now(UTC)
        with self.tx() as cur:
            return self._state(cur, now, stale_hours, close_stale=False)

    def tick(
        self,
        *,
        enabled: bool,
        window_days: int,
        model: str | None,
        now: datetime | None = None,
        stale_hours: float = 6,
    ) -> tuple[sched.Decision, dict | None]:
        """The 15-minute gate (no model involved): open a run when one is due."""
        now = now or datetime.now(UTC)
        with self.tx() as cur:
            cur.execute(RUN_START_LOCK)
            st = self._state(cur, now, stale_hours, close_stale=True)
            d = st.decide(now, enabled=enabled)
            if not d.due:
                return d, None
            return d, self._open_run(cur, st, d, now=now, window_days=window_days, model=model, via="scheduler")

    def run_start(
        self,
        *,
        trigger: str,
        window_days: int,
        model: str | None,
        run_id: int | None = None,
        now: datetime | None = None,
        stale_hours: float = 6,
    ) -> tuple[dict | None, str]:
        """The agent's ``run-start``: ``(run, "attached")`` to the run the gate opened (or any
        fresh running run); with no such run, ``trigger="manual"`` opens one outside the
        schedule and ``"cron"`` opens one only when due — else ``(None, reason)``."""
        now = now or datetime.now(UTC)
        with self.tx() as cur:
            cur.execute(RUN_START_LOCK)
            st = self._state(cur, now, stale_hours, close_stale=True)
            run = None
            if run_id is not None:
                cur.execute(f"SELECT {RUN_COLS} FROM lmnop_runs WHERE id = %s AND status = 'running'", (run_id,))
                hit = cur.fetchone()
                run = dict(hit) if hit else None
            run = run or st.running
            if run is not None:
                cur.execute(
                    "INSERT INTO lmnop_run_log (run_id, at, msg) VALUES (%s, %s, %s)",
                    (run["id"], now, f"run-start ({trigger}): agent attached"),
                )
                run.pop("heartbeat", None)
                return run, "attached"
            if trigger == "manual":
                d = sched.Decision(True, "forced", "manual")
            else:
                d = st.decide(now)
                if not d.due:
                    return None, d.reason
            return self._open_run(cur, st, d, now=now, window_days=window_days, model=model, via="run-start"), "opened"

    def set_schedule(
        self, new: sched.Schedule, *, actor: str, now: datetime | None = None, stale_hours: float = 6
    ) -> ScheduleState:
        """Replace the schedule (audited). Saving what is already in effect writes nothing, so
        it never moves the effective-from time."""
        new.validate()
        now = now or datetime.now(UTC)
        with self.tx() as cur:
            cur.execute(RUN_START_LOCK)
            st = self._state(cur, now, stale_hours, close_stale=False)
            if sched.describe(st.schedule) == sched.describe(new):
                return st
            cur.execute(
                """UPDATE lmnop_settings SET mode = %s, every_hours = %s, hour_utc = %s, weekday = %s,
                       updated_by = %s, updated_at = %s WHERE id = 1""",
                (new.mode, new.every_hours, new.hour_utc, new.weekday, actor, now),
            )
            self._audit(
                cur,
                actor,
                "schedule",
                {"from": sched.describe(st.schedule), "to": sched.describe(new), "schedule": asdict(new)},
                now,
            )
            return self._state(cur, now, stale_hours, close_stale=False)

    def request_run(self, *, actor: str, now: datetime | None = None, stale_hours: float = 6) -> ScheduleState:
        """Ask for a run ("Run now"): the next tick (≤ 15 min) opens it. Idempotent while one is pending;
        refused (:class:`RunInProgress`) while a run is going."""
        now = now or datetime.now(UTC)
        with self.tx() as cur:
            cur.execute(RUN_START_LOCK)
            st = self._state(cur, now, stale_hours, close_stale=False)
            if st.running is not None:
                raise RunInProgress(st.running["id"])
            if st.run_requested_at is not None:
                return st
            cur.execute(
                "UPDATE lmnop_settings SET run_requested_at = %s, run_requested_by = %s WHERE id = 1", (now, actor)
            )
            self._audit(cur, actor, "run_now", {}, now)
            return self._state(cur, now, stale_hours, close_stale=False)

    def cancel_run_request(self, *, actor: str, now: datetime | None = None, stale_hours: float = 6) -> ScheduleState:
        now = now or datetime.now(UTC)
        with self.tx() as cur:
            cur.execute(RUN_START_LOCK)
            st = self._state(cur, now, stale_hours, close_stale=False)
            if st.run_requested_at is None:
                return st
            cur.execute("UPDATE lmnop_settings SET run_requested_at = NULL, run_requested_by = NULL WHERE id = 1")
            self._audit(cur, actor, "cancel_run_now", {"requested_by": st.run_requested_by}, now)
            return self._state(cur, now, stale_hours, close_stale=False)

    def _audit(self, cur: psycopg.Cursor, actor: str, action: str, detail: dict, now: datetime) -> None:
        cur.execute(
            "INSERT INTO lmnop_settings_log (at, actor, action, detail) VALUES (%s, %s, %s, %s)",
            (now, actor, action, Jsonb(detail)),
        )

    def settings_log(self, limit: int = 20) -> list[dict]:
        with self.tx() as cur:
            cur.execute(
                "SELECT at, actor, action, detail FROM lmnop_settings_log ORDER BY at DESC, id DESC LIMIT %s", (limit,)
            )
            return [dict(r) for r in cur.fetchall()]

    # ------------------------------------------------------------------ runs

    def run(self, run_id: int) -> dict | None:
        with self.tx() as cur:
            cur.execute(f"SELECT {RUN_COLS} FROM lmnop_runs WHERE id = %s", (run_id,))
            row = cur.fetchone()
            return dict(row) if row else None

    def runs(self, limit: int = 30) -> list[dict]:
        with self.tx() as cur:
            cur.execute(f"SELECT {RUN_COLS} FROM lmnop_runs ORDER BY id DESC LIMIT %s", (limit,))
            return [dict(r) for r in cur.fetchall()]

    def latest_run(self, day: date | None = None) -> dict | None:
        with self.tx() as cur:
            if day is None:
                cur.execute(f"SELECT {RUN_COLS} FROM lmnop_runs ORDER BY id DESC LIMIT 1")
            else:
                cur.execute(f"SELECT {RUN_COLS} FROM lmnop_runs WHERE day = %s ORDER BY id DESC LIMIT 1", (day,))
            row = cur.fetchone()
            return dict(row) if row else None

    def finish_run(self, run_id: int, *, status: str, summary: str | None, skipped: int | None = None) -> dict | None:
        with self.tx() as cur:
            cur.execute(
                f"""UPDATE lmnop_runs SET status = %s, finished_at = now(),
                        summary = COALESCE(%s, summary), skipped = COALESCE(%s, skipped)
                    WHERE id = %s RETURNING {RUN_COLS}""",
                (status, summary, skipped, run_id),
            )
            row = cur.fetchone()
            return dict(row) if row else None

    def record_cost(self, run_id: int, *, cost_usd: float | None, model: str | None, failed: bool) -> None:
        """The runtime's post-run hook: cost + model; a run the agent never finished
        is closed here (``failed`` when the SDK run failed, else ``partial``)."""
        with self.tx() as cur:
            cur.execute(
                """UPDATE lmnop_runs SET
                       cost_usd = COALESCE(cost_usd, 0) + COALESCE(%s, 0),
                       model = COALESCE(NULLIF(%s, ''), model),
                       status = CASE WHEN status = 'running' THEN %s ELSE status END,
                       finished_at = CASE WHEN status = 'running' THEN now() ELSE finished_at END
                   WHERE id = %s""",
                (cost_usd, model or "", "failed" if failed else "partial", run_id),
            )

    def set_candidates(self, run_id: int, candidates: int) -> None:
        with self.tx() as cur:
            cur.execute("UPDATE lmnop_runs SET candidates = %s WHERE id = %s", (candidates, run_id))

    def log(self, run_id: int, msg: str, *, at: datetime | None = None) -> None:
        with self.tx() as cur:
            cur.execute(
                "INSERT INTO lmnop_run_log (run_id, at, msg) VALUES (%s, COALESCE(%s, now()), %s)",
                (run_id, at, msg[:4000]),
            )

    def run_log(self, run_id: int) -> list[dict]:
        with self.tx() as cur:
            cur.execute("SELECT at, msg FROM lmnop_run_log WHERE run_id = %s ORDER BY id", (run_id,))
            return [dict(r) for r in cur.fetchall()]

    # ------------------------------------------------------------------ findings

    def save_findings(self, run_id: int, findings: list[dict[str, Any]]) -> None:
        with self.tx() as cur:
            cur.execute("DELETE FROM lmnop_findings WHERE run_id = %s", (run_id,))
            for rank, f in enumerate(findings, start=1):
                cur.execute(
                    """INSERT INTO lmnop_findings (run_id, rank, repo, kind, score, data)
                       VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                    (run_id, rank, f["repo"], f["kind"], f["score"], Jsonb(json.loads(json.dumps(f, default=str)))),
                )

    def findings(self, run_id: int) -> list[dict]:
        with self.tx() as cur:
            cur.execute("SELECT data FROM lmnop_findings WHERE run_id = %s ORDER BY rank", (run_id,))
            return [r["data"] for r in cur.fetchall()]

    # ------------------------------------------------------------------ PR ledger

    def prs(self, limit: int = 100, *, run_id: int | None = None) -> list[dict]:
        with self.tx() as cur:
            if run_id is None:
                cur.execute(f"SELECT {PR_COLS} FROM lmnop_prs ORDER BY opened_at DESC, id DESC LIMIT %s", (limit,))
            else:
                cur.execute(f"SELECT {PR_COLS} FROM lmnop_prs WHERE run_id = %s ORDER BY id", (run_id,))
            return [dict(r) for r in cur.fetchall()]

    def open_prs(self) -> list[dict]:
        with self.tx() as cur:
            cur.execute(f"SELECT {PR_COLS} FROM lmnop_prs WHERE state = 'open' ORDER BY id")
            return [dict(r) for r in cur.fetchall()]

    def ledger_blocks(self, day: date) -> dict[str, str]:
        """lower(repo) → blocked_reason for every repo the ledger blocks today."""
        out: dict[str, str] = {}
        with self.tx() as cur:
            cur.execute("SELECT lower(repo) AS r, day, state FROM lmnop_prs WHERE day = %s OR state = 'open'", (day,))
            for row in cur.fetchall():
                if row["day"] == day:
                    out[row["r"]] = "pr_opened_today"
                else:
                    out.setdefault(row["r"], "open_pr_exists")
        return out

    def review_cooldowns(self, since: datetime) -> dict[str, tuple[str, datetime]]:
        """lower(repo) → (blocked_reason, when) for every repo LMNOP looked at since ``since`` and
        left without a PR to show: a worker's no-PR verdict on the run log (``reviewed_recently``)
        or an LMNOP PR refresh-prs closed as stuck (``closed_stuck_recently``). Newest event wins."""
        with self.tx() as cur:
            cur.execute(
                "SELECT run_id, at, msg FROM lmnop_run_log WHERE at >= %s AND msg ILIKE ANY(%s)",
                (since - _RUN_SPAN, ["%starting%", "%no%pr%", "%skipped%"]),
            )
            lines = cur.fetchall()
            cur.execute(
                """SELECT lower(repo) AS r, closed_at FROM lmnop_prs
                   WHERE close_reason IS NOT NULL AND closed_at >= %s""",
                (since,),
            )
            closed = cur.fetchall()
        started = {(r["run_id"], m["repo"].lower()) for r in lines if (m := STARTED_RE.match(r["msg"]))}
        events = [(c["r"], "closed_stuck_recently", c["closed_at"]) for c in closed]
        for row in lines:
            repo = verdict_repo(row["msg"])
            if repo and row["at"] >= since and (row["run_id"], repo) in started:
                events.append((repo, "reviewed_recently", row["at"]))
        out: dict[str, tuple[str, datetime]] = {}
        for repo, reason, at in events:
            if repo not in out or at > out[repo][1]:
                out[repo] = (reason, at)
        return out

    def update_pr(self, pr_id: int, **fields: Any) -> None:
        allowed = {
            "state",
            "ci_state",
            "closed_at",
            "head_sha",
            "title",
            "url",
            "number",
            "close_reason",
            "ci_red_since",
        }
        sets = {k: v for k, v in fields.items() if k in allowed}
        if not sets:
            return
        cols = ", ".join(f"{k} = %s" for k in sets)
        with self.tx() as cur:
            cur.execute(f"UPDATE lmnop_prs SET {cols}, updated_at = now() WHERE id = %s", (*sets.values(), pr_id))

    @contextmanager
    def refresh_lock(self) -> Iterator[bool]:
        """One refresh-prs at a time (the 15-minute lmnop-refresh task and the agent's own call may
        overlap): yields False when another holds it. Transaction-scoped (the pooler forbids session
        locks), so the transaction stays open, idle, while the caller talks to GitHub."""
        with self.tx() as cur:
            cur.execute(REFRESH_LOCK)
            yield bool((cur.fetchone() or {}).get("got"))

    def totals(self) -> dict[str, int]:
        with self.tx() as cur:
            cur.execute(
                """SELECT (SELECT count(*) FROM lmnop_runs) AS runs,
                          count(*) AS prs_opened,
                          count(*) FILTER (WHERE state = 'merged') AS prs_merged,
                          count(*) FILTER (WHERE state = 'closed' AND close_reason IS NOT NULL) AS prs_closed_stuck,
                          count(DISTINCT lower(repo)) AS repos_touched
                   FROM lmnop_prs"""
            )
            row = cur.fetchone() or {}
            keys = ("runs", "prs_opened", "prs_merged", "prs_closed_stuck", "repos_touched")
            return {k: int(row.get(k) or 0) for k in keys}

    def today(self, day: date) -> dict:
        with self.tx() as cur:
            cur.execute("SELECT repo FROM lmnop_prs WHERE day = %s ORDER BY opened_at", (day,))
            repos = [r["repo"] for r in cur.fetchall()]
        return {"date": day.isoformat(), "prs_opened": len(repos), "repos_with_pr_today": repos}

    # ------------------------------------------------------------------ log signatures

    def log_sigs(self, step_ids: list[int]) -> dict[int, LogSig]:
        if not step_ids:
            return {}
        with self.tx() as cur:
            cur.execute("SELECT step_id, infra, tests FROM lmnop_log_sigs WHERE step_id = ANY(%s)", (step_ids,))
            return {r["step_id"]: LogSig(infra=r["infra"], tests=tuple(r["tests"] or ())) for r in cur.fetchall()}

    def put_log_sigs(self, rows: list[tuple[int, int, int, LogSig]]) -> None:
        if not rows:
            return
        with self.tx() as cur:
            for step_id, repo_id, number, sig in rows:
                cur.execute(
                    """INSERT INTO lmnop_log_sigs (step_id, repo_id, number, infra, tests)
                       VALUES (%s, %s, %s, %s, %s) ON CONFLICT (step_id) DO NOTHING""",
                    (step_id, repo_id, number, sig.infra, list(sig.tests)),
                )
            cur.execute("DELETE FROM lmnop_log_sigs WHERE seen_at < now() - interval '45 days'")
