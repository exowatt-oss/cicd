"""LMNOP's analyzer: which repos hurt Roadrunner the most (pure; no I/O).

Input: every Woodpecker pipeline of the window (:class:`~app.lmnop.model.Pipeline`),
each repo's default branch, and optional failing-step log signatures. Output: ranked
:class:`Finding` rows, one per (repo, kind) that clears its threshold.

Rules (kept deliberately simple; ``docs/lmnop.md`` has the reasoning and the live
calibration):

* Only **blamed** failures count (see :mod:`app.lmnop.classify`): cancelled runs,
  deploy-only failures and infra failures (clone/network/engine) are excluded.
* **flaky** — ``flake_count`` ≥ 2 where a flake is (a) the same commit SHA failing
  and then passing (rerun / restart / re-push), or (b) the same test failing again
  on the same head (branch / PR) after that head went green in between.
* **failing** — the default branch is red (its last ≥ 2 judged runs failed), or the
  default branch fails ≥ 20 % of its judged runs (≥ 2 failures), or ≥ 3 blamed
  failures at ≥ 50 % overall. Failures that were flakes (a) do not count here.
* **slow** — ≥ 3 green runs and CI wall time p50 ≥ 10 min or p95 ≥ 15 min.
* **queue_hog** — ≥ 300 agent-minutes and ≥ 7 % of the whole fleet's agent-minutes.

Score: each kind has a "pain" estimate in developer/agent minutes, squashed to
0-100 by ``100·(1 − e^(−pain/250))`` so scores are comparable across days.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from app.config import LMNOP_ALWAYS_EXCLUDED
from app.lmnop import classify
from app.lmnop.classify import BLAMED, CANCEL, DEPLOY, INFRA, RUNNING, SUCCESS, LogSig
from app.lmnop.model import Pipeline
from app.util import quantile

FLAKY = "flaky"
FAILING = "failing"
SLOW = "slow"
QUEUE_HOG = "queue_hog"
KINDS = (FLAKY, FAILING, SLOW, QUEUE_HOG)

PAIN_SCALE = 250.0


@dataclass(frozen=True)
class Thresholds:
    flaky_min: int = 2
    branch_fail_rate: float = 0.20
    branch_fail_min: int = 2
    red_streak: int = 2
    fail_rate: float = 0.50
    fail_min: int = 3
    slow_min_runs: int = 3
    slow_p50_s: float = 600.0
    slow_p95_s: float = 900.0
    hog_min_minutes: float = 300.0
    hog_share: float = 0.07


@dataclass
class FlakeEvent:
    number: int
    reason: str  # "same_commit" | "intermittent_test"
    detail: str


@dataclass
class RepoStats:
    repo: str
    repo_id: int
    default_branch: str | None = None
    runs: int = 0  # judged: success + blamed
    success: int = 0
    blamed: int = 0
    infra: int = 0
    deploy: int = 0
    cancelled: int = 0
    unfinished: int = 0
    branch_runs: int = 0
    branch_blamed: int = 0
    branch_flaked: int = 0  # default-branch failures that passed on a rerun of the same commit
    red_streak: int = 0  # trailing blamed runs on the default branch
    branch_last_blamed_at: float | None = None  # created (epoch s) of the newest blamed default-branch run
    flakes: list[FlakeEvent] = field(default_factory=list)
    durations: list[float] = field(default_factory=list)
    queue_waits: list[float] = field(default_factory=list)
    agent_s: float = 0.0
    failed_step_counts: Counter = field(default_factory=Counter)
    step_durations: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    failing_tests: Counter = field(default_factory=Counter)
    samples: dict[str, list[tuple[int, str]]] = field(default_factory=lambda: defaultdict(list))

    @property
    def fail_rate(self) -> float:
        return round(self.blamed / self.runs, 3) if self.runs else 0.0

    @property
    def branch_fail_rate(self) -> float:
        return round(self.branch_blamed / self.branch_runs, 3) if self.branch_runs else 0.0

    @property
    def persistent_failures(self) -> int:
        """Blamed failures that were not fixed by simply rerunning the same commit."""
        return self.blamed - sum(1 for f in self.flakes if f.reason == "same_commit")

    @property
    def branch_persistent(self) -> int:
        return self.branch_blamed - self.branch_flaked

    @property
    def flake_count(self) -> int:
        return len(self.flakes)

    @property
    def ci_minutes(self) -> float:
        return round(self.agent_s / 60.0, 1)

    def p(self, values: list[float], q: float) -> float | None:
        v = quantile(values, q)
        return round(v, 1) if v is not None else None

    @property
    def worst_step(self) -> str | None:
        if self.failed_step_counts:
            return self.failed_step_counts.most_common(1)[0][0]
        slowest = [(quantile(v, 0.95) or 0.0, k) for k, v in self.step_durations.items() if v]
        return max(slowest)[1] if slowest else None

    def metrics(self) -> dict:
        return {
            "runs": self.runs,
            "fail_rate": self.fail_rate,
            "flake_count": self.flake_count,
            "p50_duration_s": self.p(self.durations, 0.5),
            "p95_duration_s": self.p(self.durations, 0.95),
            "queue_wait_p95_s": self.p(self.queue_waits, 0.95),
            "ci_minutes": self.ci_minutes,
            "worst_step": self.worst_step,
            # Additive detail (contract allows extra fields).
            "failures": self.blamed,
            "infra_failures": self.infra,
            "deploy_failures": self.deploy,
            "branch_runs": self.branch_runs,
            "branch_fail_rate": self.branch_fail_rate,
            "branch_red_streak": self.red_streak,
            "top_failing_tests": [t for t, _ in self.failing_tests.most_common(5)],
        }


@dataclass
class Finding:
    repo: str
    repo_id: int
    kind: str
    score: float
    pain: float
    headline: str
    stats: RepoStats
    sample_numbers: list[tuple[int, str]]


def _ci_wall(p: Pipeline) -> float | None:
    starts = [w.started for w in p.workflows if classify.is_ci_workflow(w.name) and w.started]
    ends = [w.finished for w in p.workflows if classify.is_ci_workflow(w.name) and w.finished]
    if starts and ends and max(ends) >= min(starts):
        return max(ends) - min(starts)
    if p.started and p.finished and p.finished >= p.started:
        return p.finished - p.started
    return None


def _agent_seconds(p: Pipeline) -> float:
    total = 0.0
    for w in p.workflows:
        d = w.duration_s
        if d:
            total += d
    return total


def repo_stats(
    pipelines: Iterable[Pipeline],
    *,
    default_branch: str | None,
    sigs: dict[int, LogSig] | None = None,
) -> RepoStats | None:
    rows = sorted(pipelines, key=lambda p: (p.created or 0.0, p.number))
    if not rows:
        return None
    st = RepoStats(repo=rows[0].repo, repo_id=rows[0].repo_id, default_branch=default_branch)
    judged: list[tuple[Pipeline, str]] = []
    for p in rows:
        o = classify.outcome(p, sigs)
        if o == RUNNING:
            st.unfinished += 1
            continue
        st.agent_s += _agent_seconds(p)
        if p.queue_s is not None:
            st.queue_waits.append(p.queue_s)
        if o == CANCEL:
            st.cancelled += 1
            continue
        if o == INFRA:
            st.infra += 1
            continue
        if o == DEPLOY:
            st.deploy += 1
            # The CI part passed: it still is a judged green CI run.
            o = SUCCESS
        judged.append((p, o))
        st.runs += 1
        if o == SUCCESS:
            st.success += 1
            d = _ci_wall(p)
            if d is not None:
                st.durations.append(d)
            for w in p.workflows:
                if not classify.is_ci_workflow(w.name):
                    continue
                for s in w.steps:
                    if s.duration_s is not None and s.type != "clone" and s.name != "clone":
                        st.step_durations[s.name].append(s.duration_s)
        else:
            st.blamed += 1
            st.samples[FAILING].append((p.number, p.status))
            for _, s in classify.failed_steps(p):
                if s.type != "clone" and s.name != "clone":
                    st.failed_step_counts[s.name] += 1
            for t in classify.failing_tests(p, sigs):
                st.failing_tests[t] += 1
        if p.on_branch(default_branch):
            st.branch_runs += 1
            if o == BLAMED:
                st.branch_blamed += 1
                st.red_streak += 1
                if p.created is not None:
                    st.branch_last_blamed_at = p.created
            else:
                st.red_streak = 0
    st.flakes = _flakes(judged, sigs)
    same_commit = {f.number for f in st.flakes if f.reason == "same_commit"}
    st.branch_flaked = sum(
        1 for p, o in judged if o == BLAMED and p.number in same_commit and p.on_branch(default_branch)
    )
    st.samples[FLAKY] = [(f.number, "failure") for f in st.flakes]
    slowest = sorted(((d, p.number) for p, o in judged if o == SUCCESS for d in [_ci_wall(p)] if d), reverse=True)
    st.samples[SLOW] = [(n, "success") for _, n in slowest[:5]]
    return st


def _flakes(judged: list[tuple[Pipeline, str]], sigs: dict[int, LogSig] | None) -> list[FlakeEvent]:
    out: list[FlakeEvent] = []
    seen: set[int] = set()
    # (a) same commit: a blamed failure followed by a green run of the same SHA.
    by_sha: dict[str, list[tuple[Pipeline, str]]] = defaultdict(list)
    for p, o in judged:
        if p.commit:
            by_sha[p.commit].append((p, o))
    for sha, runs in by_sha.items():
        for i, (p, o) in enumerate(runs):
            if o == BLAMED and any(o2 == SUCCESS for _, o2 in runs[i + 1 :]) and p.number not in seen:
                seen.add(p.number)
                out.append(FlakeEvent(p.number, "same_commit", f"{sha[:8]} failed in #{p.number}, then passed"))
    # (b) intermittent test: the same test fails again on a head that went green in between.
    last_fail: dict[tuple[str, str], int] = {}  # (head, test) -> index of its last failure
    for i, (p, o) in enumerate(judged):
        if o != BLAMED:
            continue
        for t in sorted(classify.failing_tests(p, sigs)):
            j = last_fail.get((p.head, t))
            if j is not None and p.number not in seen:
                if any(o2 == SUCCESS and p2.head == p.head for p2, o2 in judged[j + 1 : i]):
                    seen.add(p.number)
                    out.append(FlakeEvent(p.number, "intermittent_test", t))
            last_fail[(p.head, t)] = i
    return out


def _pain(st: RepoStats, kind: str, fleet_agent_s: float) -> float:
    p50 = (quantile(st.durations, 0.5) or 0.0) / 60.0
    p95 = (quantile(st.durations, 0.95) or 0.0) / 60.0
    if kind == FLAKY:
        # Every flake is a rerun plus someone reading a red build that was not theirs.
        return st.flake_count * (15.0 + p50)
    if kind == FAILING:
        pr_blamed = max(0, st.persistent_failures - st.branch_persistent)
        return st.branch_persistent * 20.0 + pr_blamed * 4.0 + (90.0 if st.red_streak >= 2 else 0.0)
    if kind == SLOW:
        # Minutes waited beyond a 5-minute CI, per judged run (p95 tail weighs in).
        return st.runs * (max(0.0, p50 - 5.0) + 0.25 * max(0.0, p95 - p50))
    if kind == QUEUE_HOG:
        share = st.agent_s / fleet_agent_s if fleet_agent_s else 0.0
        return st.ci_minutes * share * 2.0
    return 0.0


def score(pain: float) -> float:
    return round(100.0 * (1.0 - math.exp(-max(0.0, pain) / PAIN_SCALE)), 1)


def _kinds(st: RepoStats, fleet_agent_s: float, th: Thresholds) -> list[str]:
    out = []
    if st.flake_count >= th.flaky_min:
        out.append(FLAKY)
    branch_rate = st.branch_persistent / st.branch_runs if st.branch_runs else 0.0
    rate = st.persistent_failures / st.runs if st.runs else 0.0
    if (
        st.red_streak >= th.red_streak
        or (st.branch_persistent >= th.branch_fail_min and branch_rate >= th.branch_fail_rate)
        or (st.persistent_failures >= th.fail_min and rate >= th.fail_rate)
    ):
        out.append(FAILING)
    p50 = quantile(st.durations, 0.5) or 0.0
    p95 = quantile(st.durations, 0.95) or 0.0
    if len(st.durations) >= th.slow_min_runs and (p50 >= th.slow_p50_s or p95 >= th.slow_p95_s):
        out.append(SLOW)
    share = st.agent_s / fleet_agent_s if fleet_agent_s else 0.0
    if st.ci_minutes >= th.hog_min_minutes and share >= th.hog_share:
        out.append(QUEUE_HOG)
    return out


def _mins(s: float | None) -> str:
    if s is None:
        return "?"
    return f"{s / 60:.0f} min" if s >= 90 else f"{s:.0f} s"


def headline(st: RepoStats, kind: str, fleet_agent_s: float) -> str:
    if kind == FLAKY:
        same = sum(1 for f in st.flakes if f.reason == "same_commit")
        tests = st.flake_count - same
        bits = []
        if same:
            bits.append(f"{same} fail→pass on the same commit")
        if tests:
            bits.append(f"{tests} intermittent test failure{'s' if tests != 1 else ''}")
        return f"{st.flake_count} flakes in {st.runs} runs: " + "; ".join(bits)
    if kind == FAILING:
        if st.red_streak >= 2:
            return f"default branch red for its last {st.red_streak} runs; fails {st.fail_rate:.0%} of {st.runs} runs"
        if st.branch_blamed:
            return (
                f"default branch fails {st.branch_fail_rate:.0%} of {st.branch_runs} runs; "
                f"{st.blamed}/{st.runs} runs fail overall"
            )
        return f"fails {st.fail_rate:.0%} of {st.runs} runs ({st.blamed} failures)"
    if kind == SLOW:
        return (
            f"CI takes {_mins(quantile(st.durations, 0.5))} (p50), "
            f"{_mins(quantile(st.durations, 0.95))} p95 over {len(st.durations)} green runs"
        )
    if kind == QUEUE_HOG:
        share = st.agent_s / fleet_agent_s if fleet_agent_s else 0.0
        return f"{st.ci_minutes:.0f} agent-minutes in the window, {share:.0%} of the whole fleet"
    return kind


def analyze(
    pipelines: Iterable[Pipeline],
    *,
    default_branches: dict[str, str | None],
    sigs: dict[int, LogSig] | None = None,
    exclude: Iterable[str] = (),
    thresholds: Thresholds | None = None,
) -> list[Finding]:
    """Ranked findings (score desc, then repo) for every repo/kind over its threshold."""
    th = thresholds or Thresholds()
    excluded = {e.strip().lower() for e in exclude if e.strip()} | LMNOP_ALWAYS_EXCLUDED
    by_repo: dict[str, list[Pipeline]] = defaultdict(list)
    for p in pipelines:
        by_repo[p.repo].append(p)
    stats = []
    for repo, rows in by_repo.items():
        st = repo_stats(rows, default_branch=default_branches.get(repo) or "main", sigs=sigs)
        if st:
            stats.append(st)
    fleet_agent_s = sum(s.agent_s for s in stats)
    out: list[Finding] = []
    for st in stats:
        if st.repo.lower() in excluded:
            continue
        for kind in _kinds(st, fleet_agent_s, th):
            pain = _pain(st, kind, fleet_agent_s)
            samples = st.samples.get(kind) or st.samples.get(FAILING) or []
            if kind == QUEUE_HOG:
                samples = st.samples.get(SLOW) or []
            out.append(
                Finding(
                    repo=st.repo,
                    repo_id=st.repo_id,
                    kind=kind,
                    score=score(pain),
                    pain=round(pain, 1),
                    headline=headline(st, kind, fleet_agent_s),
                    stats=st,
                    sample_numbers=list(dict.fromkeys(samples))[-5:][::-1],
                )
            )
    out.sort(key=lambda f: (-f.score, -f.pain, f.repo, KINDS.index(f.kind)))
    return out
