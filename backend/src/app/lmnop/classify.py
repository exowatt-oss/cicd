"""Who is to blame for a red pipeline (pure; unit-tested on real log shapes).

Only failures the repo itself can fix count against it. Everything else is
excluded from LMNOP's blame:

* **cancelled** — killed / canceled / declined pipelines (cancel-previous, a person).
* **deploy**    — only a deploy workflow failed (``failsafe-deploy``, ``deploy``…). Those
  are the platform's provisioning path ("deployed Git SHA differs", provisioning-api
  errors), not the repo's CI.
* **infra**     — only clone steps failed, or the failing step's log shows a network /
  registry / Dagger-engine / runner problem (:data:`INFRA_PATTERNS`), or the pipeline
  errored before any step started without a config error (:data:`CONFIG_INFRA_PATTERNS`).

``blamed`` failures are the rest: a CI step (tests, build, lint) exited non-zero, or
the pipeline config itself errored (YAML/compiler/linter errors, a missing secret).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.analytics.classify import is_deploy_step, strip_ansi
from app.analytics.collect import is_deploy_workflow
from app.lmnop.model import CANCELLED, FAILED, Pipeline, Step

SUCCESS = "success"
BLAMED = "failure"
INFRA = "infra"
DEPLOY = "deploy"
CANCEL = "cancelled"
RUNNING = "unfinished"

STEP_FAILED = {"failure", "error"}

# A failing step whose log matches any of these failed for reasons outside the repo.
INFRA_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        r"Recv failure: Connection (timed out|reset)",
        r"unable to access 'https://github\.com/",
        r"could not read Username for 'https://github\.com'",
        r"Could not resolve host",
        r"TLS handshake timeout",
        r"i/o timeout",
        r"connection reset by peer",
        r"HTTP/2 stream \d+ was not closed cleanly",
        r"\b(502|503|504) (Bad Gateway|Service Unavailable|Gateway Time-?out)\b",
        r"failed to connect to (the )?(dagger )?engine",
        r"dagger engine .*(unavailable|not running|lost)",
        r"buildkit.*(connection|closed|unavailable)",
        r"agent (was )?lost",
        r"no space left on device",
        r"toomanyrequests|rate limit exceeded for (pulls|docker)",
        r"ERR_PNPM_META_FETCH_FAIL|ETIMEDOUT|ECONNRESET|EAI_AGAIN|socket hang up",
        r"OOMKilled|Killed\s+signal 9|exit code 137",
    )
]

# Pipeline ``errors`` that mean Woodpecker could not fetch the config, not that the config is
# wrong. Real shape (2026-11-09..11 outage, 186 of 197 errored pipelines across all repos): status
# ``error``, no workflows, one ``generic`` error below; a later run of the same commit passed.
# Real config errors in the same sample stay blamed: ``compiler`` "yaml: …" / "go-yaml load
# error …", ``secret "x" not found``, "configFetcher: fallback did not find config".
CONFIG_INFRA_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        r"^could not load config from forge: failed to fetch config via http",
        r"^could not load config from forge: .*(context deadline exceeded|timeout|connection (reset|refused))",
        r"^pipeline definition not found$",
    )
]

# Failing test identifiers, per runner (pytest, vitest/jest, bun, go test, cargo).
_TEST_PATTERNS = [
    re.compile(r"^FAILED\s+(?P<id>\S+::\S+)"),  # pytest short summary
    re.compile(r"^ERROR\s+(?P<id>\S+::\S+)"),  # pytest setup/teardown error
    re.compile(r"^\s*(?:FAIL|×|✗)\s+(?P<id>\S+\.(?:test|spec)\.[cm]?[jt]sx?\s+>\s+.+?)(?:\s+\d+m?s)?$"),  # vitest
    re.compile(r"^\s*●\s+(?P<id>.+?\s+›\s+.+)$"),  # jest
    re.compile(r"^\s*\(fail\)\s+(?P<id>.+?)(?:\s+\[[\d.]+m?s\])?$"),  # bun test
    re.compile(r"^--- FAIL: (?P<id>\S+)"),  # go test
    re.compile(r"^test (?P<id>\S+) \.\.\. FAILED$"),  # cargo test
]
# Woodpecker/Dagger prefixes before the runner's own text: "48  : ┆ [1m31s] | ".
_PREFIX = re.compile(r"^\s*\d+\s*:\s*(?:┆\s*)*(?:\[[^\]]*\]\s*\|\s?)?")


def is_ci_workflow(name: str) -> bool:
    return not is_deploy_workflow(name)


def failed_steps(p: Pipeline, *, ci_only: bool = True) -> list[tuple[str, Step]]:
    """(workflow name, step) for every step that failed on its own (not a sibling cancel)."""
    out = []
    for w in p.workflows:
        if ci_only and not is_ci_workflow(w.name):
            continue
        for s in w.steps:
            if s.state in STEP_FAILED and not (ci_only and is_deploy_step(s.name)):
                out.append((w.name, s))
    return out


def _infra_step(s: Step) -> bool:
    if s.type == "clone" or s.name == "clone":
        return True
    return bool(s.error) and any(p.search(s.error) for p in INFRA_PATTERNS)


@dataclass(frozen=True)
class LogSig:
    """What one failing step's log says: infra or not, and which tests failed."""

    infra: bool = False
    tests: tuple[str, ...] = ()


def log_signature(lines: Iterable[str]) -> LogSig:
    infra = False
    tests: list[str] = []
    for raw in lines:
        line = strip_ansi(raw).rstrip()
        if not infra and any(p.search(line) for p in INFRA_PATTERNS):
            infra = True
        body = _PREFIX.sub("", line, count=1)
        for pat in _TEST_PATTERNS:
            m = pat.match(body)
            if m:
                tid = re.sub(r"\s+-\s+.*$", "", m.group("id")).strip()[:300]
                if tid and tid not in tests:
                    tests.append(tid)
                break
    # A run that reports failing tests failed on its tests even if a network blip was logged.
    return LogSig(infra=infra and not tests, tests=tuple(tests[:50]))


def outcome(p: Pipeline, sigs: dict[int, LogSig] | None = None) -> str:
    """One of SUCCESS / BLAMED / INFRA / DEPLOY / CANCEL / RUNNING.

    ``sigs`` maps step id → :class:`LogSig` for failing steps whose logs were read;
    a step whose log is infra-only (and named no failing test) is not blamed.
    """
    if p.unfinished:
        return RUNNING
    if p.status in CANCELLED:
        return CANCEL
    if p.status == "success":
        return SUCCESS
    if p.status not in FAILED:
        return CANCEL
    ci_failed = failed_steps(p)
    if not ci_failed:
        if any(s.state in STEP_FAILED for w in p.workflows for s in w.steps):
            return DEPLOY  # only deploy steps failed
        # status failure/error with no failed step. A config error (YAML, compiler, linter,
        # missing secret) is the repo's.
        if not all(any(r.search(e) for r in CONFIG_INFRA_PATTERNS) for e in p.errors):
            return BLAMED
        if p.workflows and all(w.state in CANCELLED or w.state == "success" for w in p.workflows):
            return CANCEL
        # Errored before any step ran, on a config-fetch blip or with no errors recorded.
        # an_pipelines rows keep no ``errors``, so there a config error reads as infra too:
        # conservative on real data (187 of 197 such pipelines were fetch blips; the other
        # 10 were broken YAML / missing secrets that their authors fixed within minutes).
        if not any(s.started for w in p.workflows for s in w.steps):
            return INFRA
        return BLAMED
    sigs = sigs or {}
    for _, s in ci_failed:
        sig = sigs.get(s.id) if s.id is not None else None
        if _infra_step(s) or (sig is not None and sig.infra):
            continue
        return BLAMED
    return INFRA


def failing_tests(p: Pipeline, sigs: dict[int, LogSig] | None) -> set[str]:
    out: set[str] = set()
    for _, s in failed_steps(p):
        sig = (sigs or {}).get(s.id) if s.id is not None else None
        if sig:
            out.update(sig.tests)
    return out
