"""LMNOP's normalised view of a Woodpecker pipeline (pure; no I/O).

Two sources feed it: the live Woodpecker API (``GET /api/repos/{id}/pipelines/{n}``)
and the analytics collector's ``an_pipelines`` rows (compact workflow/step trees).
Both are mapped into the same frozen dataclasses so the analyzer never cares where
a run came from. Times are epoch seconds (float) or ``None``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.util import as_int, parse_time

# Pipeline states that are still moving: not judged yet.
UNFINISHED = {"pending", "running", "blocked", "created", "queued", "started"}
# Ended by a person or by cancel-previous: never blamed on the repo.
CANCELLED = {"killed", "canceled", "cancelled", "declined", "skipped"}
FAILED = {"failure", "error"}
# Events that run the default branch itself (``branch`` is the TARGET branch on a PR).
BRANCH_EVENTS = {"push", "manual", "cron", "deployment", "tag", "release"}


def _ts(value: Any) -> float | None:
    dt = parse_time(value)
    return dt.timestamp() if dt else None


def _epoch(value: Any) -> float | None:
    """Already-epoch (an_pipelines compact trees) or anything parse_time understands."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    return _ts(value)


@dataclass(frozen=True)
class Step:
    name: str
    state: str
    type: str | None = None
    exit_code: int | None = None
    started: float | None = None
    finished: float | None = None
    error: str | None = None
    id: int | None = None

    @property
    def duration_s(self) -> float | None:
        if self.started is None or self.finished is None or self.finished < self.started:
            return None
        return self.finished - self.started


@dataclass(frozen=True)
class Workflow:
    name: str
    state: str
    started: float | None = None
    finished: float | None = None
    steps: tuple[Step, ...] = ()

    @property
    def duration_s(self) -> float | None:
        if self.started is None or self.finished is None or self.finished < self.started:
            return None
        return self.finished - self.started


@dataclass(frozen=True)
class Pipeline:
    repo_id: int
    repo: str
    number: int
    status: str
    event: str | None = None
    branch: str | None = None
    commit: str | None = None
    ref: str | None = None
    refspec: str | None = None
    created: float | None = None
    started: float | None = None
    finished: float | None = None
    parent: int = 0
    workflows: tuple[Workflow, ...] = field(default_factory=tuple)
    errors: tuple[str, ...] = ()

    @property
    def unfinished(self) -> bool:
        return self.status in UNFINISHED

    @property
    def queue_s(self) -> float | None:
        if self.created is None or self.started is None or self.started < self.created:
            return None
        return self.started - self.created

    @property
    def head(self) -> str:
        """What a developer pushed: the PR head branch (refspec ``head:base``) or the branch."""
        if self.event == "pull_request" and self.refspec and ":" in self.refspec:
            return "pr:" + self.refspec.split(":", 1)[0]
        if self.event == "pull_request" and self.ref:
            return "pr:" + self.ref
        return f"{self.event or 'push'}:{self.branch or ''}"

    def on_branch(self, branch: str | None) -> bool:
        return bool(branch) and self.event in BRANCH_EVENTS and self.branch == branch


def from_woodpecker(repo_id: int, repo: str, p: dict[str, Any]) -> Pipeline:
    """Woodpecker v3 pipeline detail (with ``workflows[].children[]``) → Pipeline."""
    wfs = []
    for w in p.get("workflows") or []:
        steps = tuple(
            Step(
                name=str(s.get("name") or "step"),
                state=str(s.get("state") or "unknown"),
                type=s.get("type"),
                exit_code=as_int(s.get("exit_code")),
                started=_ts(s.get("started")),
                finished=_ts(s.get("finished")),
                error=(str(s.get("error")) if s.get("error") else None),
                id=as_int(s.get("id")),
            )
            for s in sorted(w.get("children") or [], key=lambda s: as_int(s.get("pid")) or 0)
        )
        wfs.append(
            Workflow(
                name=str(w.get("name") or "workflow"),
                state=str(w.get("state") or "unknown"),
                started=_ts(w.get("started")),
                finished=_ts(w.get("finished")),
                steps=steps,
            )
        )
    errs = tuple(
        str(e.get("message") if isinstance(e, dict) else e)[:300]
        for e in (p.get("errors") or [])
        if not (isinstance(e, dict) and e.get("is_warning"))  # deprecation/bad-habit notes, not errors
    )
    finished = _ts(p.get("finished"))
    if finished is None and str(p.get("status") or "") not in UNFINISHED:
        # Woodpecker leaves ``finished`` at 0 on a failed pipeline whose deploy
        # workflow was skipped; the last workflow's end is the pipeline's end.
        ends = [w.finished for w in wfs if w.finished]
        finished = max(ends) if ends else None
    return Pipeline(
        repo_id=repo_id,
        repo=repo,
        number=as_int(p.get("number")) or 0,
        status=str(p.get("status") or "unknown"),
        event=p.get("event"),
        branch=p.get("branch") or None,
        commit=p.get("commit") or None,
        ref=p.get("ref") or None,
        refspec=p.get("refspec") or None,
        created=_ts(p.get("created")),
        started=_ts(p.get("started")),
        finished=finished,
        parent=as_int(p.get("parent")) or 0,
        workflows=tuple(wfs),
        errors=errs,
    )


def from_store_row(row: dict[str, Any]) -> Pipeline:
    """An ``an_pipelines`` row (compact tree: n/s/t/a/f/id) → Pipeline.

    The compact tree has no exit codes, step errors or pipeline ``errors``; classification
    falls back to step type/state there (clone failures are still recognised; an errored
    pipeline with no step started reads as infra, see classify.outcome).
    """
    wfs = []
    for w in row.get("workflows") or []:
        steps = tuple(
            Step(
                name=str(s.get("n") or "step"),
                state=str(s.get("s") or "unknown"),
                type=s.get("t"),
                started=_epoch(s.get("a")),
                finished=_epoch(s.get("f")),
                id=as_int(s.get("id")),
            )
            for s in w.get("steps") or []
        )
        wfs.append(
            Workflow(
                name=str(w.get("n") or "workflow"),
                state=str(w.get("s") or "unknown"),
                started=_epoch(w.get("a")),
                finished=_epoch(w.get("f")),
                steps=steps,
            )
        )

    def t(key: str) -> float | None:
        v = row.get(key)
        return v.timestamp() if isinstance(v, datetime) else _epoch(v)

    return Pipeline(
        repo_id=as_int(row.get("repo_id")) or 0,
        repo=str(row.get("repo") or ""),
        number=as_int(row.get("number")) or 0,
        status=str(row.get("status") or "unknown"),
        event=row.get("event"),
        branch=row.get("branch"),
        commit=row.get("commit"),
        ref=row.get("ref"),
        refspec=row.get("refspec"),
        created=t("created"),
        started=t("started"),
        finished=t("finished"),
        workflows=tuple(wfs),
    )
