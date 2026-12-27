"""LMNOP's run schedule (pure; no I/O). Set from the console's LMNOP tab, stored in
``lmnop_settings`` (:mod:`app.lmnop.store`), and read every 15 minutes by the tick gate
(``python -m app.lmnop tick-gate``, run by ``agents/lmnop/bin/tick``) BEFORE any model call.

Everything is UTC (no DST). Slots are on the hour:

* ``every_n_hours`` — at every hour divisible by N, counted from 00:00 UTC (N divides 24,
  so the cadence is regular across midnight);
* ``daily`` — at ``hour_utc``;
* ``weekly`` — on ``weekday`` (0 = Monday … 6 = Sunday) at ``hour_utc``;
* ``paused`` — no slots (an explicit "Run now" still runs).

A run is **due** when it was requested ("Run now") and not consumed yet, or when the latest
slot is in the past, came after the schedule was last changed (a new schedule starts at its
next slot instead of catching up on the old one), and no run has started at or after it.
Several missed slots collapse into one catch-up run. A run that is still going (and fresh)
blocks everything.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

Mode = Literal["paused", "every_n_hours", "daily", "weekly"]
MODES: tuple[str, ...] = ("paused", "every_n_hours", "daily", "weekly")
EVERY_HOURS: tuple[int, ...] = (1, 2, 3, 4, 6, 8, 12)
WEEKDAYS: tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


@dataclass(frozen=True)
class Schedule:
    mode: str = "daily"
    every_hours: int = 6
    hour_utc: int = 9
    weekday: int = 0  # 0 = Monday (Python's weekday())

    def validate(self) -> Schedule:
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        if self.every_hours not in EVERY_HOURS:
            raise ValueError(f"every_hours must be one of {', '.join(map(str, EVERY_HOURS))}")
        if not 0 <= self.hour_utc <= 23:
            raise ValueError("hour_utc must be 0-23")
        if not 0 <= self.weekday <= 6:
            raise ValueError("weekday must be 0-6 (0 = Monday)")
        return self


DEFAULT = Schedule()


def _utc(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("naive datetime")
    return now.astimezone(UTC)


def latest_slot(s: Schedule, now: datetime) -> datetime | None:
    """The most recent slot at or before ``now`` (None when paused)."""
    now = _utc(now)
    hour = now.replace(minute=0, second=0, microsecond=0)
    if s.mode == "every_n_hours":
        return hour.replace(hour=(now.hour // s.every_hours) * s.every_hours)
    if s.mode == "daily":
        cand = hour.replace(hour=s.hour_utc)
        return cand if cand <= now else cand - timedelta(days=1)
    if s.mode == "weekly":
        cand = hour.replace(hour=s.hour_utc) - timedelta(days=(now.weekday() - s.weekday) % 7)
        return cand if cand <= now else cand - timedelta(days=7)
    return None


def next_slot(s: Schedule, now: datetime) -> datetime | None:
    """The first slot strictly after ``now`` (None when paused)."""
    now = _utc(now)
    last = latest_slot(s, now)
    if last is None:
        return None
    step = {
        "every_n_hours": timedelta(hours=s.every_hours),
        "daily": timedelta(days=1),
        "weekly": timedelta(days=7),
    }[s.mode]
    return last + step


def next_tick(now: datetime, minutes: int = 15) -> datetime:
    """When the next ``*/minutes`` systemd tick fires (the gate runs a few seconds later)."""
    now = _utc(now)
    base = now.replace(minute=0, second=0, microsecond=0)
    k = now.minute // minutes + 1
    return base + timedelta(minutes=k * minutes)


def hhmm(hour: int) -> str:
    return f"{hour:02d}:00"


def describe(s: Schedule) -> str:
    """Human form: Paused · Every hour · Every 6 hours · Daily at 09:00 UTC · Weekly on Mon at 09:00 UTC."""
    if s.mode == "paused":
        return "Paused"
    if s.mode == "every_n_hours":
        return "Every hour" if s.every_hours == 1 else f"Every {s.every_hours} hours"
    if s.mode == "daily":
        return f"Daily at {hhmm(s.hour_utc)} UTC"
    return f"Weekly on {WEEKDAYS[s.weekday]} at {hhmm(s.hour_utc)} UTC"


def cron(s: Schedule) -> str:
    """The equivalent 5-field cron (UTC) for display; "" when paused. (Cron's DOW: 0 = Sunday.)"""
    if s.mode == "every_n_hours":
        return "0 * * * *" if s.every_hours == 1 else f"0 */{s.every_hours} * * *"
    if s.mode == "daily":
        return f"0 {s.hour_utc} * * *"
    if s.mode == "weekly":
        return f"0 {s.hour_utc} * * {(s.weekday + 1) % 7}"
    return ""


@dataclass(frozen=True)
class Decision:
    due: bool
    reason: str  # requested | scheduled | running | paused | switched_off | not_due
    trigger: str | None = None  # cron | manual (when due)
    slot: datetime | None = None  # the slot a scheduled run covers


def decide(
    s: Schedule,
    now: datetime,
    *,
    effective_from: datetime | None,
    last_started_at: datetime | None,
    run_requested: bool,
    running: bool,
    enabled: bool = True,
) -> Decision:
    """Should a run start now? Pure; the store calls it under the run-start advisory lock.

    ``effective_from`` — when the schedule was last changed (slots before it never count);
    ``last_started_at`` — the newest run's start; ``running`` — a fresh run is still going.
    """
    now = _utc(now)
    if not enabled:
        return Decision(False, "switched_off")
    if running:
        return Decision(False, "running")
    if run_requested:
        # Covers the current slot too: the run starts after it, so it won't run twice.
        return Decision(True, "requested", "manual")
    if s.mode == "paused":
        return Decision(False, "paused")
    slot = latest_slot(s, now)
    if slot is None:
        return Decision(False, "not_due")
    if effective_from is not None and slot < _utc(effective_from):
        return Decision(False, "not_due")
    if last_started_at is not None and _utc(last_started_at) >= slot:
        return Decision(False, "not_due")
    return Decision(True, "scheduled", "cron", slot)


def next_run_at(
    s: Schedule,
    now: datetime,
    *,
    effective_from: datetime | None,
    last_started_at: datetime | None,
    run_requested: bool,
    running: bool,
    enabled: bool = True,
    tick_minutes: int = 15,
) -> datetime | None:
    """What the console counts down to: the next tick when a run is due now (requested, or a
    slot still to catch up), else the next slot; None when switched off or paused."""
    now = _utc(now)
    if not enabled:
        return None
    d = decide(
        s,
        now,
        effective_from=effective_from,
        last_started_at=last_started_at,
        run_requested=run_requested,
        running=running,
    )
    if d.due:
        return next_tick(now, tick_minutes)
    if s.mode == "paused":
        return None
    return next_slot(s, now)
