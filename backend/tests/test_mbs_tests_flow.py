"""MBS (Merkle Build Service) test runs end to end through HTTP: the base template's ``tests`` block yields a
``testlist`` and a ``test`` node, both verified like build nodes: an unseen one is re-run by T2 and must reproduce
before the submission is accepted and the node appended; a resubmission with the same keys is a ledger hit with no
T2 job. The submission detail and the ``mbs/verify`` status carry the tests summary. Rejects: ``t2_mismatch`` (a
test node that fails in T2), ``outcome_failing``, ``tests_mismatch``, ``tests_missing``. Runs on the in-memory store
and, with ``CICD_TEST_DATABASE_URL`` (native Postgres), on PgStore.
"""

from __future__ import annotations

import base64
import copy

import pytest
from fastapi.testclient import TestClient
from mbs import dagutil as D
from mbs import testnodes as TN
from mbs import wire

from app.main import app
from app.mbs import api_t0t1, poller
from app.mbs import t2 as T2
from tests.fixtures.mbs import world as W
from tests.test_mbs_flow import AUTH_SSO, _register_alice, _result, _upload, store  # noqa: F401 - store: fixture


@pytest.fixture()
def tenv(monkeypatch, store):  # noqa: F811 - the imported fixture
    monkeypatch.setattr(poller, "start", lambda app_, s: None)
    monkeypatch.setattr("app.mbs.auth.github_auth", W.fake_github_auth())
    h = W.TestsHead("aa" * 20)
    mbs = W.make_mbs(store, {h.head: h})
    with TestClient(app) as c:
        app.state.mbs = mbs
        try:
            yield c, mbs, h
        finally:
            del app.state.mbs


def _by(nodes, kind):
    return next(n for n in nodes if n["kind"] == kind)


def _submit(c, h, nodes=None, nonce="cd" * 16):
    r = c.post(
        "/api/mbs/v1/submissions", json=W.submission_body(h, nodes=nodes, nonce=nonce), headers=W.auth(W.ALICE_TOK)
    )
    assert r.status_code == 201, r.text
    return r.json()


def _frontier(c, sid, nodes, keys):
    by = {n["key"]: n for n in nodes}
    r = c.put(
        f"/api/mbs/v1/submissions/{sid}/frontier",
        content=wire.pack_frontier([by[k] for k in keys]),
        headers=W.auth(W.ALICE_TOK),
    )
    assert r.status_code == 200, r.text
    return r.json()


def _t2_round(c, mbs, h, s, nonce_job=1, bad=None, tail=None):
    """Frontier → blobs → seal → plan → MAC'd result for submission s; returns (plan, frontier stash)."""
    wp = mbs.wp
    fr = _frontier(c, s["id"], h.nodes, s["frontier_keys"])
    assert fr["state"] == "needs_blobs", fr
    stashed = api_t0t1.load_frontier(mbs, s["id"])
    _upload(c, mbs, fr["missing"], h.nodes)
    seal = c.post(f"/api/mbs/v1/submissions/{s['id']}/seal", headers=W.auth(W.ALICE_TOK)).json()
    job, secret = wp.job_token(nonce_job)
    assert seal["job"] == job
    plan = c.get(f"/api/mbs/v1/jobs/{job}/plan", headers=W.auth(f"mbsjob_{job}_{secret}")).json()
    res = _result(job, s["id"], stashed, bad=bad)
    if tail is not None:
        for x in res["nodes"]:
            if not x["ok"]:
                x["tail_b64"] = base64.b64encode(tail.encode()).decode()
    return fr, stashed, plan, res


def test_test_nodes_are_verified_by_t2_then_ledger_hits(tenv):
    c, mbs, h = tenv
    gh, wp = mbs.gh, mbs.wp
    _register_alice(c)
    test, tl = _by(h.nodes, "test"), _by(h.nodes, "testlist")

    # ---- 1st submission: the empty ledger makes everything frontier, the test node included
    s1 = _submit(c, h)
    assert s1["state"] == "needs_frontier" and {test["key"], tl["key"]} <= set(s1["frontier_keys"])
    fr, stashed, plan, res = _t2_round(c, mbs, h, s1)
    # no attested path: the test node stays in the frontier, T2 gets its executable and its fixture
    assert test["key"] in {n["key"] for n in stashed} and tl["key"] in {n["key"] for n in stashed}
    exe_sha = tl["inputs"][0]["sha"]
    fx_sha = next(i["sha256"] for i in test["inputs"] if i["t"] == "fixture")
    assert {exe_sha, fx_sha} <= {m["sha256"] for m in fr["missing"]}  # no mirror configured: the client uploads it
    rows = {n["name"]: n for n in c.get(f"/api/mbs/v1/submissions/{s1['id']}/nodes", headers=AUTH_SSO).json()["nodes"]}
    assert rows["test:e2e"]["st"] == "frontier" and rows["testlist:e2e"]["st"] == "frontier"
    kinds = [e["node"]["kind"] for e in plan["nodes"]]
    assert kinds.count("test") == 1 and kinds.count("testlist") == 1 and len(kinds) == len(h.nodes)
    te = next(e for e in plan["nodes"] if e["node"]["kind"] == "test")
    assert {exe_sha, fx_sha} <= set(te["blobs"])
    assert te["services"] == ["postgres"] and te["timeout_s"] >= 900 + 900
    assert te["testlist"] == {"status": 0, "tests": tl["tests"], "ignored": tl["ignored"]}
    assert D.node_output({"kind": "testlist", **te["testlist"]}) == tl["output"]
    # not accepted before T2 reproduces the test node
    d = c.get(f"/api/mbs/v1/submissions/{s1['id']}", headers=AUTH_SSO).json()
    assert d["state"] == "verifying" and d["tests"]["runs"][0]["test_proof"] == "t2"
    assert c.get(f"/api/mbs/v1/nodes/{test['key']}", headers=AUTH_SSO).status_code == 404
    wp.finish(1, res)
    T2.poll_once(mbs)
    d = c.get(f"/api/mbs/v1/submissions/{s1['id']}", headers=AUTH_SSO).json()
    assert d["state"] == "accepted", d
    assert d["frontier"] == len(h.nodes)
    t = d["tests"]
    assert (t["expected"], t["passed"]) == (2, 2) and "attested_by" not in t
    run = t["runs"][0]
    assert run["names"] == W.LISTED and run["ignored"] == 1 and run["services"] == ["postgres"]
    assert (run["testlist_proof"], run["test_proof"]) == ("t2", "t2")
    assert run["test"] == test["key"] and run["testlist"] == tl["key"]
    assert run["spec"] == TN.run_spec_hash(h.template, h.template["tests"]["runs"][0])
    assert t["root"] == D.dag_root([test])
    rows = {n["name"]: n for n in c.get(f"/api/mbs/v1/submissions/{s1['id']}/nodes", headers=AUTH_SSO).json()["nodes"]}
    assert rows["test:e2e"]["st"] == "ok"
    desc = gh.statuses[-1][2]
    assert gh.statuses[-1][1] == "success" and desc.endswith("· tests 2/2 re-run"), desc
    assert len(desc) <= 140 and "signed by" not in desc
    # the ledger holds every reproduced node, the test node included
    size = c.get("/api/mbs/v1/log", headers=AUTH_SSO).json()["size"]
    assert size == len(h.nodes)
    assert c.get(f"/api/mbs/v1/nodes/{tl['key']}", headers=AUTH_SSO).status_code == 200
    assert c.get(f"/api/mbs/v1/nodes/{test['key']}", headers=AUTH_SSO).status_code == 200

    # ---- same tree again: every node, the test node included, is a ledger hit: accepted with no T2 job
    s2 = _submit(c, h, nonce="ef" * 16)
    assert s2["state"] == "accepted" and s2["frontier_keys"] == [], s2
    d = c.get(f"/api/mbs/v1/submissions/{s2['id']}", headers=AUTH_SSO).json()
    assert d["state"] == "accepted" and d["frontier"] == 0 and d["hits"] == len(h.nodes)
    assert (d["tests"]["runs"][0]["test_proof"], d["tests"]["passed"]) == ("ledger", 2)
    assert len(wp.created) == 1 and c.get("/api/mbs/v1/log", headers=AUTH_SSO).json()["size"] == size
    assert gh.statuses[-1][2].endswith("· tests 2/2 (ledger)"), gh.statuses[-1][2]


def test_test_node_failing_in_t2_is_t2_mismatch_naming_the_test(tenv):
    c, mbs, h = tenv
    gh, wp = mbs.gh, mbs.wp
    _register_alice(c)
    s = _submit(c, h)
    tail = "tests did not pass in T2 (1 of 1 repetitions failed): journeys::j2_upgrade"
    _, _, _, res = _t2_round(c, mbs, h, s, bad="test:e2e", tail=tail)
    wp.finish(1, res)
    T2.poll_once(mbs)
    d = c.get(f"/api/mbs/v1/submissions/{s['id']}", headers=AUTH_SSO).json()
    assert d["state"] == "rejected" and d["reject"]["code"] == "t2_mismatch", d
    assert "test:e2e did not reproduce" in d["reject"]["message"] and "journeys::j2_upgrade" in d["reject"]["message"]
    assert d["reject"]["node"] == "test:e2e" and d["reject"]["title"] == "A test run failed when cicd re-ran it"
    rows = {n["name"]: n for n in c.get(f"/api/mbs/v1/submissions/{s['id']}/nodes", headers=AUTH_SSO).json()["nodes"]}
    assert rows["test:e2e"]["st"] == "mismatch"
    assert gh.statuses[-1][1] == "failure"
    assert c.get("/api/mbs/v1/log", headers=AUTH_SSO).json()["size"] == 0  # nothing appended


def test_tests_mismatch_and_missing(tenv):
    c, mbs, h = tenv
    _register_alice(c)
    # the developer claims a pass under a weaker run spec (one journey only), every hash recomputed
    forged = copy.deepcopy(h.nodes)
    t = _by(forged, "test")
    weak = copy.deepcopy(h.template)
    weak["tests"]["runs"][0]["filter"] = ["journeys::j1_signup"]
    t["cmd"]["spec"] = TN.run_spec_hash(weak, weak["tests"]["runs"][0])
    t["output"], t["key"] = D.node_output(t), D.node_key(t)
    s = _submit(c, h, nodes=forged)
    fr = _frontier(c, s["id"], forged, s["frontier_keys"])
    assert fr["state"] == "rejected" and fr["reject"]["code"] == "tests_mismatch", fr
    d = c.get(f"/api/mbs/v1/submissions/{s['id']}", headers=AUTH_SSO).json()
    assert d["reject"]["title"] == "Test result does not match the required tests" and d["reject"]["cmd"]
    assert mbs.gh.statuses[-1][1] == "failure" and mbs.gh.statuses[-1][2].startswith("MBS ✗ T0: ")

    # a pass hash for another (shorter) list than the testlist node it names
    forged = copy.deepcopy(h.nodes)
    TN.finish_testlist(_by(forged, "testlist"), 0, ["journeys::j1_signup"], [])
    s = _submit(c, h, nodes=forged, nonce="01" * 16)
    fr = _frontier(c, s["id"], forged, s["frontier_keys"])
    assert fr["reject"]["code"] == "tests_mismatch", fr

    # the run's test node left out (the template requires it)
    nodes = [n for n in h.nodes if n["kind"] != "test"]
    s = _submit(c, h, nodes=nodes, nonce="02" * 16)
    fr = _frontier(c, s["id"], nodes, s["frontier_keys"])
    assert fr["state"] == "rejected" and fr["reject"]["code"] == "tests_missing", fr


def test_failing_tests_are_outcome_failing(tenv):
    c, mbs, h = tenv
    _register_alice(c)
    failing = W.TestsHead(h.head, passed=False)
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(failing), headers=W.auth(W.ALICE_TOK))
    assert r.json()["state"] == "rejected" and r.json()["reject"]["code"] == "outcome_failing"


def test_status_description_stays_under_github_limit():
    run = {"expected": 1234, "test_proof": "t2"}
    tests = {"passed": 1234, "expected": 1234, "runs": [run]}
    long = "MBS ✓ 12345 nodes · 12000 ledger · 345 re-run · 1234 s"
    out = T2.status_description(long, tests)
    assert out.endswith("· tests 1234/1234 re-run") and len(out) <= 140
    run["test_proof"] = "ledger"
    assert T2.status_description(long, tests).endswith("· tests 1234/1234 (ledger)")
    tests["runs"] = [{"expected": 7, "test_proof": "t2"}, {"expected": 1227, "test_proof": "ledger"}]
    assert T2.status_description(long, tests).endswith("· tests 1234/1234 (7 re-run)")
    out = T2.status_description(long + " " * 60, tests)
    assert len(out) <= 140 and "tests 1234/1234" in out and "re-run)" not in out
    assert T2.status_description(long, None) == long
    for t in (tests, None):
        assert "signed by" not in T2.status_description(long, t)
