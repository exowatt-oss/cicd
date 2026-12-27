"""MBS (Merkle Build Service) time-saved view (CONTRACT-CHANGES C9): the How it works walkthrough's numbers.

The rows mirror bingo's real Roadrunner history around PR #64 (pipelines 57–75, 2026-10-26/28): the PR ran only
``frontend`` (22 s), the same tree on main ran every check (176 s), deploys compiled in 157–266 s and pulled the
verified binary in 70–81 s. Runs on the in-memory store and, with ``CICD_TEST_DATABASE_URL`` (native Postgres
only), on ``PgStore``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from app.mbs import savings as SV
from tests.fixtures.mbs import world as W
from tests.test_mbs_flow import env, store  # noqa: F401

V = "/api/mbs/v1"
SSO = {"X-Auth-Request-Email": "dev@exowatt.com", "X-Auth-Request-User": "dev"}
T0 = datetime(2026, 10, 26, 2, 23, tzinfo=UTC)
CHECKS = ("no-python", "rust", "verus", "frontend")


def _row(number, commit, *, event="push", branch="main", at, ci=None, deploy=None, steps=CHECKS, status="success"):
    a = int(at.timestamp())
    wfs = []
    if ci is not None:
        st = [{"n": "clone", "s": "success", "a": a, "f": a + 2}]
        st += [{"n": s, "s": "success", "a": a + 2, "f": a + 2 + int(ci) - 4} for s in steps]
        wfs.append({"n": "ci", "s": "success", "a": a, "f": a + int(ci), "steps": st})
    if deploy is not None:
        d0 = a + int(ci or 0)
        wfs.append(
            {
                "n": "deploy",
                "s": "success",
                "a": d0,
                "f": d0 + int(deploy),
                "steps": [{"n": "failsafe-deploy", "s": "success", "a": d0 + 2, "f": d0 + int(deploy)}],
            }
        )
    return {
        "repo_id": 75,
        "number": number,
        "repo": W.REPO,
        "event": event,
        "status": status,
        "branch": branch,
        "commit": commit,
        "created": at,
        "started": at,
        "ci_s": float(ci) if ci is not None else None,
        "deploy_s": float(deploy) if deploy is not None else None,
        "workflows": wfs,
    }


def _shift(w: dict, by: timedelta) -> dict:
    d = int(by.total_seconds())
    steps = [{**s, "a": s["a"] + d, "f": s["f"] + d} for s in w["steps"]]
    return {**w, "a": w["a"] + d, "f": w["f"] + d, "steps": steps}


def _c(ch: str) -> str:
    return ch * 40


# commit → tree; PR #64's head d8… and the squash-merge aa… share tree t64
TREES = {_c("a"): "t64", _c("d"): "t64", _c("5"): "t57", _c("6"): "t59", _c("7"): "t70", _c("8"): "t75"}
TREES.update({_c("b"): "t43", _c("e"): "t51"})
ROWS = [
    _row(43, _c("b"), at=T0 - timedelta(minutes=3), ci=20, deploy=167),  # before MBS started: not counted
    _row(51, _c("e"), at=T0 + timedelta(hours=4, minutes=28), ci=211, deploy=70),  # pulled (#61's binary)
    _row(57, _c("5"), at=T0 + timedelta(hours=12, minutes=30), ci=6, deploy=266),
    _row(59, _c("6"), at=T0 + timedelta(hours=12, minutes=39), ci=5, deploy=157),
    _row(
        62,
        _c("d"),
        event="pull_request",
        branch="mbs-pr",
        at=T0 + timedelta(hours=13, minutes=33),
        ci=22,
        steps=("frontend",),
    ),
    _row(63, _c("a"), at=T0 + timedelta(hours=13, minutes=42), ci=176, deploy=81),  # pulled (#64's binary)
    _row(70, _c("7"), at=T0 + timedelta(days=1, hours=4, minutes=48), ci=112, deploy=170),
    _row(75, _c("8"), at=T0 + timedelta(days=1, hours=23, minutes=8), ci=165, deploy=174),
    _row(76, _c("9"), at=T0 + timedelta(days=2), ci=30, deploy=200, status="failure"),  # failed: ignored
]
ARTIFACTS = {  # tree → verified release, stored before the deploy of that tree
    "t51": {"created_at": T0 + timedelta(hours=4, minutes=27)},
    "t64": {"created_at": T0 + timedelta(hours=13, minutes=40)},
    "t59": {"created_at": T0 + timedelta(hours=12, minutes=50)},  # stored after #59 deployed: still a compile
}
SUB64 = {
    "id": "84d24bba-0000-0000-0000-000000000000",
    "repo": W.REPO,
    "pr": 64,
    "head": _c("d"),
    "tree": "t64",
    "base_ref": "main",
    "state": "accepted",
}
SEED = {"id": "eab65f8d-0000", "nodes": 1183, "t2_wall_ms": 732920.0, "t2_sum_ms": 5807000.0}


def _compute(sub, rows=ROWS, **kw):
    return SV.compute(
        sub,
        rows,
        tree_of=TREES.get,
        artifact_of=ARTIFACTS.get,
        era_start=T0,
        full_rebuild=SEED,
        base_url="https://cicd.example",
        **kw,
    )


def test_same_tree_ci_and_deploy_are_measured():
    s = _compute(SUB64)
    assert s.available and s.problem is None and s.since == "2026-10-26T02:23:00Z"
    # the PR's own Roadrunner run skipped the checks MBS covers
    assert s.ci.mbs.number == 62 and s.ci.mbs.secs == 22 and [x.name for x in s.ci.mbs.steps] == ["clone", "frontend"]
    assert s.ci.mbs.url == "https://cicd.example/pipelines/75/62"
    # the same tree on main ran all of them; no estimate needed
    assert s.ci.full.number == 63 and s.ci.full.secs == 176 and s.ci.typical is None
    assert {x.name for x in s.ci.full.steps} == {"clone", *CHECKS}
    # this tree's deploy pulled the verified binary
    assert s.deploy.this.number == 63 and s.deploy.this.secs == 81 and s.deploy.pulled is True
    assert [x.name for x in s.deploy.this.steps] == ["failsafe-deploy"]
    # compile median: #57 266, #59 157 (artifact came later), #70 170, #75 174; #43 predates MBS, #76 failed
    assert s.deploy.compile.runs == [57, 59, 70, 75] and s.deploy.compile.median_s == 172.0
    assert s.deploy.compile.n == 4 and s.deploy.compile.p90_s is None
    assert s.deploy.pull.runs == [51, 63] and s.deploy.pull.median_s == 75.5
    assert s.full_rebuild.nodes == 1183 and s.full_rebuild.t2_wall_ms == 732920.0


def test_unmerged_run_falls_back_to_typical_and_rejected_never_claims_a_deploy():
    unmerged = {**SUB64, "id": "x1", "head": _c("d"), "tree": "t-new"}
    s = _compute(unmerged)
    assert s.ci.mbs.secs == 22 and s.ci.full is None
    # pushes since MBS started that ran more than `frontend` (all of them here): #51 #57 #59 #63 #70 #75
    assert s.ci.typical.runs == [51, 57, 59, 63, 70, 75] and s.ci.typical.median_s == 138.5
    assert s.ci.typical.p90_s == 211.0
    assert s.deploy.this is None and s.deploy.pulled is None

    rejected = {**SUB64, "id": "3b068ee9", "state": "rejected"}
    r = _compute(rejected)
    assert r.ci.full.secs == 176 and r.deploy.this is None and r.deploy.pulled is None
    # a branch (no PR) submission has no PR run to compare
    main = {**SUB64, "id": "m", "pr": None, "ref": "main", "head": _c("a")}
    assert _compute(main).ci.mbs is None and _compute(main).ci.full.number == 63


def test_work_prices_every_box_from_scratch():
    nodes = [
        {"key": "a", "kind": "rustc", "st": "hit", "secs": None},
        {"key": "b", "kind": "rustc", "st": "ok", "secs": 4.0},
        {"key": "c", "kind": "verus", "st": "mismatch", "secs": 9.0},  # rejected: never entered the ledger
        {"key": "d", "kind": "fmt", "st": "hit", "secs": None},  # in the ledger without a recorded duration
    ]
    facts = {
        "a": {"repo": "o/r", "submission_id": "s0", "secs": 30.0, "local": None},
        "b": {"repo": "o/r", "submission_id": "s1", "secs": 4.0, "local": 12.0},
        "d": {"repo": "o/other", "submission_id": "s0", "secs": None, "local": None},
    }
    subs = {
        "s0": {"repo": "o/r", "ref": "main", "created_at": T0},
        "s1": {"repo": "o/r", "pr": 9, "created_at": T0 + timedelta(hours=1)},
    }
    w = SV.work({"id": "s1"}, nodes, facts, subs.get)
    assert w.boxes == 4 and w.timed == 3 and w.secs == 43.0 and w.rerun == 2 and w.rerun_secs == 13.0
    assert w.local_secs == 12.0
    by = {x.kind: x for x in w.kinds}
    assert (
        by["rustc"].secs == 34.0 and by["verus"].secs == 9.0 and by["fmt"].timed == 0 and by["fmt"].local_secs is None
    )
    assert [(o.submission, o.boxes, o.ref, o.pr) for o in w.origins] == [("s0", 2, "main", None), ("s1", 1, None, 9)]
    assert SV.work({"id": "x"}, [], {}, subs.get) is None


def test_no_history_is_reported_not_invented():
    s = _compute(SUB64, rows=None)
    assert not s.available and s.problem and s.ci.mbs is None and s.deploy.compile is None
    assert s.full_rebuild.nodes == 1183  # MBS's own numbers still show
    assert SV.spread([]) is None
    sp = SV.spread([(1, 10.0), (2, 20.0), (3, 30.0), (4, 40.0), (5, 50.0)])
    assert sp.median_s == 30 and sp.p90_s == 50 and sp.n == 5


def test_savings_endpoint(env, monkeypatch):  # noqa: F811 - fixture
    c, mbs, _h1, _h2 = env
    SV._memo.clear()
    SV._trees.clear()
    sid = str(uuid.uuid4())
    common = {
        "repo": W.REPO,
        "base_ref": "main",
        "base_commit": "00" * 20,
        "template_blob": "tb",
        "pipeline_root": "pr",
        "signer": W.ALICE,
        "actor": f"github:{W.ALICE}",
        "token": {},
        "token_sha256": "ts",
        "sig": "sig",
    }
    mbs.store.sub_insert(
        {
            **common,
            "id": sid,
            "pr": 64,
            "head": _c("d"),
            "tree": "t64",
            "state": "accepted",
            "nodes": 1184,
            "hits": 1168,
            "frontier": 16,
            "created_at": T0 + timedelta(hours=13, minutes=34),
        }
    )
    seed = str(uuid.uuid4())
    mbs.store.sub_insert(
        {
            **common,
            "id": seed,
            "ref": "main",
            "head": _c("0"),
            "tree": "t-seed",
            "state": "accepted",
            "nodes": 1183,
            "hits": 0,
            "frontier": 1183,
            "t2_wall_ms": 732920.0,
            "created_at": T0,
        }
    )
    # PgStore stamps the artifact with now(): Roadrunner's rows sit after it, so the deploy of t64 pulled
    mbs.store.artifact_put(
        {
            "repo": W.REPO,
            "tree": "t64",
            "sha256": "d5" * 32,
            "size": 1,
            "path": "a/b",
            "template_blob": "tb",
            "submission_id": sid,
        }
    )
    later = datetime.now(UTC) + timedelta(hours=1) - T0
    rows = [
        {
            **r,
            "created": r["created"] + later,
            "started": r["started"] + later,
            "workflows": [_shift(w, later) for w in r["workflows"]],
        }
        for r in ROWS
    ]
    asked: list[str] = []

    def commit_tree(repo, sha, **_kw):
        asked.append(sha)
        return TREES.get(sha)

    monkeypatch.setattr(mbs.gh, "commit_tree", commit_tree)
    seen: list[datetime] = []
    monkeypatch.setattr(SV, "history", lambda _settings, since: seen.append(since) or rows)

    # the ledger: the seed verified k1..k4, this PR re-ran k5 (C10 work)
    k = {i: f"{i:02x}" * 32 for i in range(1, 6)}
    kinds = {1: "rustc", 2: "rustc", 3: "clippy", 4: "plan", 5: "verus"}
    secs = {1: 10.0, 2: 20.0, 3: 5.0, 4: 40.0, 5: 9.5}
    mbs.store.subnodes_insert(
        seed,
        [
            {"key": k[i], "output": "o" * 64, "name": f"n{i}", "kind": kinds[i], "st": "ok", "secs": secs[i]}
            for i in (1, 2, 3, 4)
        ],
    )
    mbs.store.subnodes_insert(
        sid,
        [
            {"key": k[i], "output": "o" * 64, "name": f"n{i}", "kind": kinds[i], "st": "hit", "secs": None}
            for i in (1, 2, 3)
        ]
        + [{"key": k[5], "output": "o" * 64, "name": "n5", "kind": "verus", "st": "ok", "secs": 9.5}],
    )
    mbs.store.leaves_insert(
        [
            {
                "idx": j,
                "key": k[i],
                "out": "o" * 64,
                "kind": kinds[i],
                "name": f"n{i}",
                "repo": W.REPO,
                "submission_id": s_,
            }
            for j, (i, s_) in enumerate([(1, seed), (2, seed), (3, seed), (4, seed), (5, sid)])
        ]
    )
    mbs.store.nodes_put([(k[1], {"secs_local": 70.0}, "o"), (k[2], {"secs_local": 140}, "o"), (k[3], {"x": 1}, "o")])
    facts = mbs.store.box_facts([k[1], k[3], k[5], "ff" * 32])
    assert set(facts) == {k[1], k[3], k[5]}
    assert facts[k[1]] == {"repo": W.REPO, "submission_id": seed, "secs": 10.0, "local": 70.0}
    assert facts[k[3]]["local"] is None and facts[k[5]]["submission_id"] == sid and facts[k[5]]["secs"] == 9.5

    r = c.get(f"{V}/submissions/{sid}/savings", headers=SSO)
    assert r.status_code == 200, r.text
    s = r.json()
    w = s["work"]
    # every box once from scratch = 10 + 20 + 5 + 9.5 (k4 is the seed's, not in this DAG); only k5 re-ran
    assert w["boxes"] == 4 and w["timed"] == 4 and w["secs"] == 44.5 and w["rerun"] == 1 and w["rerun_secs"] == 9.5
    assert w["local_secs"] == 210.0
    assert [(x["kind"], x["boxes"], x["secs"], x["rerun"]) for x in w["kinds"]] == [
        ("rustc", 2, 30.0, 0),
        ("verus", 1, 9.5, 1),
        ("clippy", 1, 5.0, 0),
    ]
    assert [(o["submission"], o["boxes"], o["ref"], o["pr"]) for o in w["origins"]] == [
        (seed, 3, "main", None),
        (sid, 1, None, 64),
    ]
    # cadence: the successful deploys in the window read (#76 failed)
    assert s["deploy"]["cadence"]["deploys"] == 7 and s["deploy"]["cadence"]["days"] > 0
    assert s["available"] and s["ci"]["mbs"]["secs"] == 22 and s["ci"]["full"]["secs"] == 176
    assert s["deploy"]["this"]["number"] == 63 and s["deploy"]["pulled"] is True
    assert s["full_rebuild"]["submission"] == seed and s["full_rebuild"]["nodes"] == 1183
    # the window starts a day before the repo's first MBS submission; PR heads never need a tree lookup
    assert seen == [T0 - timedelta(days=1)] and _c("d") not in asked and _c("a") in asked
    # memoised: a second read neither re-reads history nor asks GitHub again
    n = len(asked)
    assert c.get(f"{V}/submissions/{sid}/savings", headers=SSO).json() == s
    assert len(seen) == 1 and len(asked) == n

    # no analytics database: an honest "unavailable", never made-up numbers
    SV._memo.clear()
    monkeypatch.setattr(SV, "history", lambda _settings, since: None)
    u = c.get(f"{V}/submissions/{sid}/savings", headers=SSO).json()
    assert u["available"] is False and u["ci"] == {"mbs": None, "full": None, "typical": None}
    assert c.get(f"{V}/submissions/{uuid.uuid4()}/savings", headers=SSO).status_code == 404
    assert c.get(f"{V}/submissions/{sid}/savings").status_code == 401
