"""LMNOP analyzer: blame classification, flake detection, kinds and ranking (pure)."""

from __future__ import annotations

from app.lmnop import analyzer, classify
from app.lmnop.classify import LogSig, log_signature
from tests.lmnop_fixtures import (
    FORGE_502,
    FORGE_DEADLINE,
    GO_YAML_ERROR,
    MISSING_SECRET,
    NO_CONFIG,
    NO_DEFINITION,
    T0,
    YAML_ERROR,
    P,
    errored,
    pipeline,
)

R = "Exowatt-Labs/demo"
DEF = {R: "main"}


def stats(raws, sigs=None, repo=R):
    return analyzer.repo_stats([P(repo, r) for r in raws], default_branch="main", sigs=sigs)


# ----------------------------------------------------------------- classification


def test_outcomes_exclude_cancelled_infra_and_deploy_only():
    ok = P(R, pipeline(1, "success"))
    killed = P(R, pipeline(2, "killed"))
    clone = P(R, pipeline(3, "failure", clone_fail=True))
    deploy_only = P(R, pipeline(4, "failure", failing_step="", deploy="failure"))
    real = P(R, pipeline(5, "failure"))
    running = P(R, pipeline(6, "running"))
    assert classify.outcome(ok) == classify.SUCCESS
    assert classify.outcome(killed) == classify.CANCEL
    assert classify.outcome(clone) == classify.INFRA
    assert classify.outcome(deploy_only) == classify.DEPLOY
    assert classify.outcome(real) == classify.BLAMED
    assert classify.outcome(running) == classify.RUNNING


def test_infra_log_signature_unblames_a_step():
    p = P(R, pipeline(5, "failure"))
    (_, s) = classify.failed_steps(p)[0]
    assert classify.outcome(p, {s.id: LogSig(infra=True)}) == classify.INFRA
    assert classify.outcome(p, {s.id: LogSig(infra=False, tests=("t::x",))}) == classify.BLAMED


def test_failed_pipeline_with_zero_finished_is_judged():
    # Woodpecker leaves finished=0 when the deploy workflow was skipped after a CI failure.
    p = P(R, pipeline(9, "failure", finished_zero=True))
    assert p.finished is not None and not p.unfinished
    assert classify.outcome(p) == classify.BLAMED


def test_log_signature_parses_runners_and_infra():
    sig = log_signature(
        [
            "=========================== short test summary info ============================",
            "FAILED tests/test_display.py::test_top3 - AssertionError: assert ['US'] == ['US', 'Brazil']",
            "48  : ┆ [1m11s] | (fail) bot-wide socket broadcast > replays [38.51ms]",
            " FAIL  src/a.test.ts > suite > does a thing 12ms",
            "--- FAIL: TestWidget (0.01s)",
            "fatal: unable to access 'https://github.com/x/y.git/': Recv failure: Connection timed out",
        ]
    )
    assert sig.tests[0] == "tests/test_display.py::test_top3"
    assert "bot-wide socket broadcast > replays" in sig.tests
    assert "src/a.test.ts > suite > does a thing" in sig.tests
    assert "TestWidget" in sig.tests
    assert sig.infra is False  # failing tests win over a logged network blip
    assert log_signature(["Recv failure: Connection timed out", "exit status 128"]).infra is True
    assert log_signature(["\x1b[31mERROR: boom\x1b[0m"]) == LogSig()


def test_config_fetch_blips_are_infra_and_config_errors_are_blamed():
    """Pipelines that errored before any workflow existed (real 2026-11-09..11 shapes)."""
    for msg in (FORGE_502, NO_DEFINITION, FORGE_DEADLINE):
        assert classify.outcome(P(R, errored(1, msg))) == classify.INFRA, msg
    for err in (YAML_ERROR, GO_YAML_ERROR, MISSING_SECRET, NO_CONFIG):
        assert classify.outcome(P(R, errored(1, err))) == classify.BLAMED, err
    # A real config error next to a blip is still the repo's; a deprecation warning is not an error.
    assert classify.outcome(P(R, errored(1, FORGE_502, YAML_ERROR))) == classify.BLAMED
    assert classify.outcome(P(R, errored(1, FORGE_502, warnings=("secrets is deprecated",)))) == classify.INFRA
    # No errors recorded at all (and no workflows): nothing says the repo broke.
    assert classify.outcome(P(R, errored(1))) == classify.INFRA


def test_errored_with_workflows_but_no_step_started_is_infra():
    raw = pipeline(1, "error")
    for w in raw["workflows"]:
        w["state"], w["started"], w["finished"] = "error", 0, 0
        for s in w["children"]:
            s["state"], s["started"], s["finished"], s["exit_code"] = "skipped", 0, 0, 0
    assert classify.outcome(P(R, raw)) == classify.INFRA
    # Once a step ran, an error with no failed step is still blamed.
    raw["workflows"][0]["children"][0].update(state="success", started=T0, finished=T0 + 3)
    assert classify.outcome(P(R, raw)) == classify.BLAMED


def test_share_api_blips_do_not_make_a_failing_repo():
    """share-api #49/#50 (commit 3d25757) errored on a forge 502; the next run of it passed."""
    sha = "3d25757c79ac7a6e51a086401310bd38be83aaa6"
    raws = [
        pipeline(48, "success", at=0),
        errored(49, FORGE_502, commit=sha, at=600),
        errored(50, FORGE_502, commit=sha, event="cron", at=620),
        errored(51, NO_DEFINITION, commit=sha, at=800),
        pipeline(52, "success", commit=sha, at=1200),
    ]
    st = stats(raws)
    assert (st.blamed, st.infra, st.branch_blamed, st.flake_count) == (0, 3, 0, 0)
    # Prod reads an_pipelines rows, which keep no ``errors``: same verdict, no finding.
    from app.analytics.collect import pipeline_row
    from app.lmnop.model import from_store_row

    stored = [from_store_row(pipeline_row(7, R, r)) for r in raws]
    assert analyzer.analyze(stored, default_branches=DEF) == []


# ----------------------------------------------------------------- flakes


def test_same_commit_fail_then_pass_is_a_flake():
    st = stats(
        [
            pipeline(1, "failure", commit="a" * 40, at=0),
            pipeline(2, "success", commit="a" * 40, at=600, parent=1),
            pipeline(3, "failure", commit="b" * 40, at=1200),
            pipeline(4, "success", commit="b" * 40, at=1800),
            pipeline(5, "success", commit="c" * 40, at=2400),
        ]
    )
    assert st.flake_count == 2
    assert {f.reason for f in st.flakes} == {"same_commit"}
    # Flakes are not "failing": the branch failures were fixed by a rerun.
    assert st.branch_blamed == 2 and st.branch_persistent == 0


def test_a_fix_commit_is_not_a_flake():
    st = stats([pipeline(1, "failure", at=0), pipeline(2, "success", at=600)])
    assert st.flake_count == 0


def test_intermittent_test_on_the_same_head():
    raws = [pipeline(1, "failure", at=0), pipeline(2, "success", at=600), pipeline(3, "failure", at=1200)]
    ps = [P(R, r) for r in raws]
    sigs = {}
    for p in (ps[0], ps[2]):
        (_, s) = classify.failed_steps(p)[0]
        sigs[s.id] = LogSig(tests=("tests/test_ws.py::test_roundtrip",))
    st = analyzer.repo_stats(ps, default_branch="main", sigs=sigs)
    assert [(f.number, f.reason) for f in st.flakes] == [(3, "intermittent_test")]
    assert st.failing_tests["tests/test_ws.py::test_roundtrip"] == 2


def test_pr_failures_do_not_count_against_the_default_branch():
    st = stats(
        [
            pipeline(1, "failure", event="pull_request", refspec="feat/x:main", at=0),
            pipeline(2, "success", at=600),
        ]
    )
    assert st.branch_runs == 1 and st.branch_blamed == 0 and st.blamed == 1


# ----------------------------------------------------------------- kinds + ranking


def test_kinds_scores_and_ranking():
    pipes = []
    # flaky repo: 3 same-commit flakes
    for i in range(3):
        sha = f"{i:x}" * 40
        pipes += [
            P("o/flaky", pipeline(10 + 2 * i, "failure", commit=sha[:40], at=i * 1000)),
            P("o/flaky", pipeline(11 + 2 * i, "success", commit=sha[:40], at=i * 1000 + 300)),
        ]
    # red default branch: last 4 pushes failed
    pipes += [P("o/red", pipeline(1, "success", at=0))]
    pipes += [P("o/red", pipeline(n, "failure", at=n * 100)) for n in range(2, 6)]
    # slow: 4 green runs of 25 min
    pipes += [P("o/slow", pipeline(n, "success", ci=1500, at=n * 100)) for n in range(1, 5)]
    # infra-only noise repo: never a finding
    pipes += [P("o/noise", pipeline(n, "failure", clone_fail=True, at=n)) for n in range(1, 6)]
    # excluded repo with a red branch
    pipes += [P("Exowatt-Labs/PhiFactory", pipeline(n, "failure", at=n)) for n in range(1, 5)]
    found = analyzer.analyze(pipes, default_branches={}, exclude=["exowatt-labs/phifactory"])
    kinds = {(f.repo, f.kind) for f in found}
    assert ("o/flaky", "flaky") in kinds
    assert ("o/red", "failing") in kinds
    assert ("o/slow", "slow") in kinds
    assert ("o/flaky", "failing") not in kinds
    assert not any(f.repo in ("o/noise", "Exowatt-Labs/PhiFactory") for f in found)
    assert [f.score for f in found] == sorted((f.score for f in found), reverse=True)
    assert all(0.0 <= f.score <= 100.0 for f in found)
    red = next(f for f in found if f.repo == "o/red")
    assert red.stats.red_streak == 4 and "red for its last 4 runs" in red.headline
    assert red.stats.worst_step == "test"
    assert [n for n, _ in red.sample_numbers][:2] == [5, 4]  # newest first


def test_queue_hog_needs_volume_and_share():
    big = [P("o/big", pipeline(n, "success", ci=1200, at=n * 10)) for n in range(1, 21)]  # 400+ agent-min
    small = [P("o/small", pipeline(n, "success", ci=60, at=n * 10)) for n in range(1, 21)]
    found = analyzer.analyze(big + small, default_branches={})
    hog = [f for f in found if f.kind == "queue_hog"]
    assert [f.repo for f in hog] == ["o/big"]
    m = hog[0].stats.metrics()
    assert m["ci_minutes"] >= 300 and m["runs"] == 20
    assert set(m) >= {
        "runs",
        "fail_rate",
        "flake_count",
        "p50_duration_s",
        "p95_duration_s",
        "queue_wait_p95_s",
        "ci_minutes",
        "worst_step",
    }


def test_score_is_monotonic_and_bounded():
    assert analyzer.score(0) == 0.0
    assert analyzer.score(100) < analyzer.score(500) < analyzer.score(5000) <= 100.0


def test_analytics_rows_and_live_details_agree():
    """an_pipelines rows (the collector's compact tree) classify like live Woodpecker details."""
    from app.analytics.collect import pipeline_row
    from app.lmnop.model import from_store_row

    raws = [
        pipeline(1, "success"),
        pipeline(2, "failure", finished_zero=True),
        pipeline(3, "failure", clone_fail=True),
        pipeline(4, "failure", failing_step="", deploy="failure"),
        pipeline(5, "failure", event="pull_request", refspec="feat/x:main"),
        errored(6, FORGE_502),
        errored(7, NO_DEFINITION),
    ]
    for raw in raws:
        live = P(R, raw)
        stored = from_store_row(pipeline_row(7, R, raw))
        assert classify.outcome(stored) == classify.outcome(live), raw["number"]
        assert stored.head == live.head
        assert [s.id for _, s in classify.failed_steps(stored)] == [s.id for _, s in classify.failed_steps(live)]
