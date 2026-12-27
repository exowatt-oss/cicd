"""A small fixed LMNOP dataset for CICD_DEMO_MODE (local visual QA only; never prod)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.config import Settings
from app.lmnop.schemas import (
    Finding,
    FindingsOut,
    GitHubAppState,
    LogLine,
    Pr,
    PrsOut,
    RunDetail,
    RunsOut,
    RunSummary,
    Summary,
    Today,
    Totals,
)


def _anchor(now: datetime | None = None) -> datetime:
    now = (now or datetime.now(UTC)).astimezone(UTC)
    nine = now.replace(hour=9, minute=0, second=0, microsecond=0)
    return nine if nine <= now else nine - timedelta(days=1)


def _finding(
    repo: str,
    rid: int,
    kind: str,
    score: float,
    headline: str,
    *,
    runs: int,
    fail_rate: float,
    flakes: int,
    p50: float,
    p95: float,
    minutes: float,
    worst: str | None,
    nums: list[int],
    blocked: str | None = None,
) -> Finding:
    return Finding.model_validate(
        {
            "repo": repo,
            "kind": kind,
            "score": score,
            "headline": headline,
            "metrics": {
                "runs": runs,
                "fail_rate": fail_rate,
                "flake_count": flakes,
                "p50_duration_s": p50,
                "p95_duration_s": p95,
                "queue_wait_p95_s": 6.0,
                "ci_minutes": minutes,
                "worst_step": worst,
            },
            "sample_pipelines": [
                {
                    "number": n,
                    "status": "failure" if kind in ("flaky", "failing") else "success",
                    "url": f"https://ci.dev.exowatt.com/repos/{rid}/pipeline/{n}",
                }
                for n in nums
            ],
            "eligible_today": blocked is None,
            "blocked_reason": blocked,
            "repo_id": rid,
        }
    )


def _findings() -> list[Finding]:
    return [
        _finding(
            "Exowatt-Labs/simulink-systemmodel-dashboard",
            61,
            "failing",
            92.0,
            "default branch red for its last 27 runs; fails 77% of 35 runs",
            runs=35,
            fail_rate=0.77,
            flakes=0,
            p50=10,
            p95=24,
            minutes=16.2,
            worst="python",
            nums=[58, 57, 56],
        ),
        _finding(
            "Exowatt-Labs/forca",
            288,
            "slow",
            50.2,
            "CI takes 20 min (p50), 24 min p95 over 4 green runs",
            runs=11,
            fail_rate=0.64,
            flakes=0,
            p50=1194,
            p95=1414,
            minutes=214.8,
            worst="test",
            nums=[16, 13],
        ),
        _finding(
            "Exowatt-Labs/phi",
            120,
            "failing",
            23.8,
            "default branch fails 25% of 8 runs; 9/22 runs fail overall",
            runs=22,
            fail_rate=0.41,
            flakes=0,
            p50=98,
            p95=139,
            minutes=43.8,
            worst="build-check-test",
            nums=[39, 24, 22],
            blocked="pr_opened_today",
        ),
        _finding(
            "Exowatt-Labs/inventory-management",
            77,
            "queue_hog",
            20.1,
            "306 agent-minutes in the window, 9% of the whole fleet",
            runs=33,
            fail_rate=0.06,
            flakes=0,
            p50=480,
            p95=516,
            minutes=306.4,
            worst="backend",
            nums=[90, 88],
        ),
        _finding(
            "Exowatt-Labs/fluxbots",
            54,
            "flaky",
            12.5,
            "2 flakes in 23 runs: 2 fail→pass on the same commit",
            runs=23,
            fail_rate=0.22,
            flakes=2,
            p50=103,
            p95=139,
            minutes=100.8,
            worst="ci",
            nums=[78, 62],
            blocked="open_pr_exists",
        ),
    ]


def _runs(now: datetime | None = None) -> list[RunSummary]:
    a = _anchor(now)
    return [
        RunSummary(
            id=3,
            started_at=a,
            finished_at=a + timedelta(minutes=74),
            status="succeeded",
            trigger="cron",
            candidates=5,
            prs_opened=2,
            skipped=3,
            model="claude-opus",
            cost_usd=6.41,
            day=a.date(),
            window_days=7,
            summary="## LMNOP run #3\n\n- **phi**: fixed the stale shrinkwrap check (PR opened)\n"
            "- **fluxbots**: made the socket broadcast test deterministic (PR opened)\n"
            "- forca, simulink, inventory-management: skipped (open PR / needs an org secret)",
        ),
        RunSummary(
            id=2,
            started_at=a - timedelta(days=1),
            finished_at=a - timedelta(days=1) + timedelta(minutes=41),
            status="partial",
            trigger="cron",
            candidates=4,
            prs_opened=1,
            skipped=3,
            model="claude-opus",
            cost_usd=3.02,
            day=(a - timedelta(days=1)).date(),
            window_days=7,
            summary="Stopped early: gateway budget reached.",
        ),
        RunSummary(
            id=1,
            started_at=a - timedelta(days=2),
            finished_at=a - timedelta(days=2) + timedelta(minutes=55),
            status="succeeded",
            trigger="manual",
            candidates=3,
            prs_opened=1,
            skipped=2,
            model="claude-opus",
            cost_usd=4.87,
            day=(a - timedelta(days=2)).date(),
            window_days=7,
            summary="First run.",
        ),
    ]


def _prs(now: datetime | None = None) -> list[Pr]:
    a = _anchor(now)
    return [
        Pr(
            repo="Exowatt-Labs/phi",
            number=412,
            url="https://github.com/Exowatt-Labs/phi/pull/412",
            title="LMNOP: regenerate the coding-agent shrinkwrap in CI instead of failing",
            opened_at=a + timedelta(minutes=30),
            day=a.date(),
            state="open",
            kinds=["failing"],
            run_id=3,
            ci_state="pending",
            branch="lmnop/demo-phi",
        ),
        Pr(
            repo="Exowatt-Labs/fluxbots",
            number=81,
            url="https://github.com/Exowatt-Labs/fluxbots/pull/81",
            title="LMNOP: deterministic socket broadcast replay test",
            opened_at=a + timedelta(minutes=62),
            day=a.date(),
            state="open",
            kinds=["flaky"],
            run_id=3,
            ci_state="success",
            branch="lmnop/demo-fluxbots",
        ),
        Pr(
            repo="Exowatt-Labs/exocup",
            number=17,
            url="https://github.com/Exowatt-Labs/exocup/pull/17",
            title="LMNOP: freeze the clock in test_display",
            opened_at=a - timedelta(days=1, minutes=-20),
            day=(a - timedelta(days=1)).date(),
            state="merged",
            kinds=["failing", "flaky"],
            run_id=2,
            ci_state="success",
        ),
        Pr(
            repo="Exowatt-Labs/inventory-management",
            number=95,
            url="https://github.com/Exowatt-Labs/inventory-management/pull/95",
            title="LMNOP: split the golden-workflow suite across xdist workers",
            opened_at=a - timedelta(days=2, minutes=-15),
            day=(a - timedelta(days=2)).date(),
            state="closed",
            kinds=["queue_hog"],
            run_id=1,
            ci_state="failure",
            closed_at=a - timedelta(days=1, minutes=-22),
            close_reason="red_ci",
        ),
    ]


def summary(settings: Settings, now: datetime) -> Summary:
    runs = _runs(now)
    prs = _prs(now)
    today = [p.repo for p in prs if p.day == now.astimezone(UTC).date()]
    nxt = _anchor(now) + timedelta(days=1)
    return Summary(
        enabled=settings.lmnop_enabled,
        schedule="0 9 * * *",  # replaced by the (in-memory, demo) schedule in service.summary
        next_run_at=nxt,
        last_run=runs[0],
        window_days=settings.lmnop_window_days,
        totals=Totals(
            runs=len(runs),
            prs_opened=len(prs),
            prs_merged=sum(p.state == "merged" for p in prs),
            prs_closed_stuck=sum(p.close_reason is not None for p in prs),
            repos_touched=len({p.repo for p in prs}),
        ),
        today=Today(date=now.astimezone(UTC).date(), prs_opened=len(today), repos_with_pr_today=today),
        github_app=GitHubAppState(configured=True, slug=settings.lmnop_app_slug),
        problems=["demo data (CICD_DEMO_MODE)"],
    )


def summary_last_started(now: datetime) -> datetime:
    """When the newest demo run started (the schedule's catch-up reference)."""
    return _runs(now)[0].started_at


def runs(limit: int) -> RunsOut:
    return RunsOut(runs=_runs()[:limit])


def run_detail(run_id: int) -> RunDetail | None:
    for r in _runs():
        if r.id == run_id:
            a = r.started_at
            return RunDetail(
                **r.model_dump(),
                findings=_findings(),
                prs=[p for p in _prs() if p.run_id == run_id],
                log=[
                    LogLine(at=a, msg="run-start (cron)"),
                    LogLine(at=a + timedelta(minutes=1), msg="5 findings, 3 eligible repos"),
                    LogLine(at=a + timedelta(minutes=30), msg="phi: PR opened"),
                    LogLine(at=a + timedelta(minutes=62), msg="fluxbots: PR opened"),
                ],
            )
    return None


def prs(limit: int) -> PrsOut:
    return PrsOut(prs=_prs()[:limit])


def findings(settings: Settings, window_days: int, now: datetime) -> FindingsOut:
    return FindingsOut(generated_at=now, window_days=window_days, findings=_findings(), source="demo")
