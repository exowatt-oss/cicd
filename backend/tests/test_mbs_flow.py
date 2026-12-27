"""MBS (Merkle Build Service) end to end through HTTP: register a key → submit → frontier → blobs → seal → T2 →
accepted ledger + statuses + plan + artifacts; then a cached re-submit, a forged hit, a T2 mismatch and the retry.

Runs on the in-memory store and, with ``CICD_TEST_DATABASE_URL`` (native Postgres only), on ``PgStore`` in a
throwaway database.
"""

from __future__ import annotations

import base64
import gzip
import os
import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient
from mbs import common as MC
from mbs import dagutil as D
from mbs import execnode as EX
from mbs import wire
from psycopg.conninfo import make_conninfo

from app.main import app
from app.mbs import poller, sshsig
from app.mbs import t2 as T2
from app.mbs.ledger import verify_sth
from app.mbs.memstore import MemStore
from tests.fixtures.mbs import world as W

AUTH_SSO = {"X-Auth-Request-Email": "dev@exowatt.com", "X-Auth-Request-User": "dev"}
PG = os.environ.get("CICD_TEST_DATABASE_URL")


@pytest.fixture(params=["mem", "pg"])
def store(request):
    if request.param == "mem":
        yield MemStore()
        return
    if not PG:
        pytest.skip("CICD_TEST_DATABASE_URL not set (native Postgres)")
    from app.mbs.store import PgStore

    name = f"mbs_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(PG, autocommit=True, connect_timeout=10) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    s = PgStore(make_conninfo(PG, dbname=name))
    s.migrate()
    yield s
    with psycopg.connect(PG, autocommit=True, connect_timeout=10) as c:
        c.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture()
def env(monkeypatch, store):
    """(client, mbs, heads): the app with an MBS service on fakes and no background poller."""
    monkeypatch.setattr(poller, "start", lambda app_, s: None)
    monkeypatch.setattr("app.mbs.auth.github_auth", W.fake_github_auth())
    h1 = W.Head("aa" * 20)
    files2 = dict(W.sample.FILES)
    files2["backend/crates/app/src/main.rs"] = b'fn main() { println!("v2 {}", demo::f()); }\n'
    h2 = W.Head("cc" * 20, files2)
    mbs = W.make_mbs(store, {h1.head: h1, h2.head: h2})
    with TestClient(app) as c:
        app.state.mbs = mbs
        try:
            yield c, mbs, h1, h2
        finally:
            del app.state.mbs


def _register_alice(c):
    line = sshsig.public_key_of(W.ALICE_KEY).line + " alice@laptop"
    r = c.post("/api/mbs/v1/keys", json={"key": line}, headers=W.auth(W.ALICE_TOK))
    assert r.status_code == 201, r.text
    return r.json()


def _upload(c, mbs, missing, nodes):
    raw = W.blob_bytes(nodes)
    for m in missing:
        r = c.put(
            f"/api/mbs/v1/blobs/{m['sha256']}", content=gzip.compress(raw[m["sha256"]]), headers=W.auth(W.ALICE_TOK)
        )
        assert r.status_code == 204, r.text


def _frontier_nodes(h, keys):
    by = {n["key"]: n for n in h.nodes}
    return [by[k] for k in keys]


def _result(job, sub_id, nodes, *, bad: str | None = None):
    lines = []
    for n in nodes:
        ok = D.node_name(n) != bad
        lines.append(
            {
                "key": n["key"],
                "ok": ok,
                "output": n["output"] if ok else "00" * 32,
                "secs": 2.5,
                "exit": 0,
                "err": None if ok else "t2_mismatch",
                "tail_b64": "" if ok else base64.b64encode(b"error[E0308]: mismatched types").decode(),
            }
        )
    return {
        "job": job,
        "submission": sub_id,
        "nodes": lines,
        "wall_s": 12.0,
        "sum_s": 2.5 * len(nodes),
        "engine": "dagger-ci",
        "ci_dagger": "v0.8.0",
    }


def test_submit_to_ledger_and_back(env):
    c, mbs, h1, h2 = env
    gh, wp = mbs.gh, mbs.wp
    key = _register_alice(c)
    assert key["source"] == "mbs" and key["can_revoke"] and key["fingerprint"].startswith("SHA256:")
    # same key again: idempotent 200; someone else: 409
    line = sshsig.public_key_of(W.ALICE_KEY).line
    assert c.post("/api/mbs/v1/keys", json={"key": line}, headers=W.auth(W.ALICE_TOK)).status_code == 200
    r = c.post("/api/mbs/v1/keys", json={"key": line}, headers=W.auth(W.BOB_TOK))
    assert r.status_code == 409 and r.json()["detail"]["error"] == "key_in_use"

    # ---- 1st submission: empty ledger → everything is frontier
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1), headers=W.auth(W.ALICE_TOK))
    assert r.status_code == 201, r.text
    s1 = r.json()
    assert s1["state"] == "needs_frontier" and s1["hits"] == 0
    assert sorted(s1["frontier_keys"]) == sorted(n["key"] for n in h1.nodes)
    sid = s1["id"]
    # only the submitter drives it; SSO users read it
    bundle = wire.pack_frontier(_frontier_nodes(h1, s1["frontier_keys"]))
    assert (
        c.put(f"/api/mbs/v1/submissions/{sid}/frontier", content=bundle, headers=W.auth(W.BOB_TOK)).status_code == 403
    )
    r = c.put(
        f"/api/mbs/v1/submissions/{sid}/frontier",
        content=bundle,
        headers={**W.auth(W.ALICE_TOK), "Content-Type": "application/gzip"},
    )
    assert r.status_code == 200, r.text
    fr = r.json()
    assert fr["state"] == "needs_blobs" and fr["missing"]
    assert all(m["url"].startswith("mem://PUT/cas/") for m in fr["missing"])
    # sealing before the upload names what is missing
    r = c.post(f"/api/mbs/v1/submissions/{sid}/seal", headers=W.auth(W.ALICE_TOK))
    assert r.status_code == 409 and r.json()["detail"]["error"] == "blobs_missing"
    # a blob that does not hash to its name is refused by the proxy
    r = c.put(
        f"/api/mbs/v1/blobs/{fr['missing'][0]['sha256']}", content=gzip.compress(b"nope"), headers=W.auth(W.ALICE_TOK)
    )
    assert r.status_code == 400 and r.json()["detail"]["error"] == "blob_hash"
    _upload(c, mbs, fr["missing"], h1.nodes)
    r = c.post(f"/api/mbs/v1/submissions/{sid}/seal", headers=W.auth(W.ALICE_TOK))
    assert r.status_code == 200, r.text
    seal = r.json()
    assert seal["state"] == "verifying" and seal["job"]
    assert len(wp.created) == 1 and wp.created[0]["repo_id"] == 42
    job, secret = wp.job_token(1)
    assert job == seal["job"]
    # source tarball staged for the job
    assert mbs.s3.head(f"src/{W.REPO}/{h1.tree.blob_id('')}.tar.gz")

    # ---- the job reads its plan (job token only)
    tok = f"mbsjob_{job}_{secret}"
    r = c.get(f"/api/mbs/v1/jobs/{job}/plan", headers=W.auth(tok))
    assert r.status_code == 200, r.text
    plan = r.json()
    assert plan["submission"] == sid and len(plan["nodes"]) == len(h1.nodes)
    assert plan["shared"]["submission"] == sid  # ci-dagger echoes it into the MAC'd result
    assert plan["executor"]["url"].endswith("/api/mbs/v1/cli/mbs-exec.py")
    assert plan["shared"]["source"]["tree"] == h1.tree.blob_id("") and plan["parallel"] == 8
    assert plan["mem_percent"] == 50  # ci-dagger v0.9.0 --mem-percent=0 takes it from the plan
    assert {c_["name"] for c_ in plan["shared"]["crates"]} >= {"itoa", "serde"}
    pe = next(e for e in plan["nodes"] if e["node"]["kind"] == "plan")
    assert pe["plan_index"] and pe["jobs"] == 8
    app_e = next(e for e in plan["nodes"] if D.node_name(e["node"]) == "rustc:app:opt-level=3")
    assert set(app_e["blobs"]) >= set(D.node_blobs(app_e["node"]))
    # upstream crates' sources ride along (rustc re-reads them; their files change the crate hash)
    up = plan["shared"]["upstream"]
    assert up["registry"].startswith("$CARGO_HOME/registry/src/")
    app_sets = [up["sets"][s] for s in EX.upstream_sids(app_e["node"], up)]
    assert any("crate" in s for s in app_sets) and any("ws" in s for s in app_sets)
    ws_ids = {p: oid for s in app_sets for p, oid in s.get("ws", [])}
    assert ws_ids and all(h1.tree.blob_id(p) == oid for p, oid in ws_ids.items())
    assert c.get(f"/api/mbs/v1/jobs/{job}/plan", headers=W.auth(f"mbsjob_{job}_{'0' * 32}")).status_code == 401
    assert c.get(f"/api/mbs/v1/jobs/{job}/plan", headers=W.auth(W.ALICE_TOK)).status_code == 403
    # a job token cannot submit or list
    assert c.get("/api/mbs/v1/submissions", headers=W.auth(tok)).status_code == 403

    # ---- T2: a forged MBS-RESULT line (wrong MAC) is ignored; the real one is accepted
    res = _result(job, sid, h1.nodes)
    wp.finish(1, res)
    wp.logs[1].insert(1, f"MBS-RESULT {job} 1/1 {'A' * 40} {'0' * 32}")
    T2.poll_once(mbs)
    d = c.get(f"/api/mbs/v1/submissions/{sid}", headers=AUTH_SSO).json()
    assert d["state"] == "accepted", d
    assert d["sth"]["size"] == len(h1.nodes) and d["tiers"]["t2_wall_ms"] == 12000
    assert d["release"]["deployable"] is True and d["woodpecker"]["number"] == 1
    assert [s[1] for s in gh.statuses] == ["pending", "success"]

    # ---- ledger: signed head, membership + consistency proofs check out with the shared library
    sth = c.get("/api/mbs/v1/log", headers=AUTH_SSO).json()
    assert sth["size"] == len(h1.nodes) and verify_sth(sth["pubkey"], sth)
    keys = ",".join(n["key"] for n in h1.nodes[:5])
    pr = c.get(f"/api/mbs/v1/log/proof?keys={keys}", headers=AUTH_SSO).json()
    known = {i: MC.leaf_hash(MC.kv_leaf(k, o)) for i, (k, o) in zip(pr["indices"], pr["leaves"], strict=True)}
    assert MC.verify_multiproof(pr["root"], pr["size"], known, pr["proof"])
    node = c.get(f"/api/mbs/v1/nodes/{h1.nodes[0]['key']}", headers=AUTH_SSO).json()
    assert node["body"]["key"] == h1.nodes[0]["key"] and node["submissions"][0]["id"] == sid

    # ---- artifacts: unauthenticated, content-addressed
    anon = TestClient(app)
    rel = anon.get(f"/api/mbs/v1/artifacts/{W.REPO}/tree/{h1.tree.blob_id('')}/release")
    assert rel.status_code == 200, rel.text
    blob = anon.get(rel.json()["url"])
    assert blob.status_code == 200 and blob.content == b"elf:app"
    assert anon.get(f"/api/mbs/v1/artifacts/{W.REPO}/tree/{'f' * 40}/release").status_code == 404

    # ---- 2nd submission of the same tree: all hits, accepted without T2
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1, nonce="ef" * 16), headers=W.auth(W.ALICE_TOK))
    s2 = r.json()
    assert s2["state"] == "accepted" and s2["hits"] == len(h1.nodes) and s2["frontier_keys"] == []
    assert len(wp.created) == 1 and c.get("/api/mbs/v1/log", headers=AUTH_SSO).json()["size"] == len(h1.nodes)

    # ---- forged output for a node the ledger already holds → T1 ledger_conflict
    forged = [dict(n) for n in h1.nodes]
    victim = next(n for n in forged if D.node_name(n) == "rustc:itoa:opt-level=3")
    victim["outputs"] = {p: "ab" * 32 for p in victim["outputs"]}
    victim["output"] = D.node_output(victim)
    r = c.post(
        "/api/mbs/v1/submissions",
        json=W.submission_body(h1, nodes=forged, nonce="01" * 16),
        headers=W.auth(W.ALICE_TOK),
    )
    assert r.json()["state"] == "rejected" and r.json()["reject"]["code"] == "ledger_conflict"
    assert gh.statuses[-1][1] == "failure"

    # ---- new head (app source changed): small frontier; T2 says one node did not reproduce
    gh.pr_head = h2.head
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h2), headers=W.auth(W.ALICE_TOK))
    s3 = r.json()
    assert s3["state"] == "needs_frontier" and 0 < len(s3["frontier_keys"]) < len(h2.nodes)
    fr = c.put(
        f"/api/mbs/v1/submissions/{s3['id']}/frontier",
        content=wire.pack_frontier(_frontier_nodes(h2, s3["frontier_keys"])),
        headers=W.auth(W.ALICE_TOK),
    ).json()
    _upload(c, mbs, fr["missing"], h2.nodes)
    seal = c.post(f"/api/mbs/v1/submissions/{s3['id']}/seal", headers=W.auth(W.ALICE_TOK)).json()
    job3, _ = wp.job_token(2)
    assert seal["job"] == job3
    wp.finish(2, _result(job3, s3["id"], _frontier_nodes(h2, s3["frontier_keys"]), bad="rustc:app:opt-level=3"))
    T2.poll_once(mbs)
    d = c.get(f"/api/mbs/v1/submissions/{s3['id']}", headers=AUTH_SSO).json()
    assert d["state"] == "rejected" and d["reject"]["code"] == "t2_mismatch" and "E0308" in d["reject"]["message"]
    nodes = c.get(f"/api/mbs/v1/submissions/{s3['id']}/nodes", headers=AUTH_SSO).json()["nodes"]
    assert any(n["st"] == "mismatch" for n in nodes) and any(n["st"] == "hit" for n in nodes)
    assert c.get("/api/mbs/v1/log", headers=AUTH_SSO).json()["size"] == len(h1.nodes)  # nothing appended

    # ---- same head again: a garbled result is retried once, then the submission errors
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h2, nonce="02" * 16), headers=W.auth(W.ALICE_TOK))
    s4 = r.json()
    fr = c.put(
        f"/api/mbs/v1/submissions/{s4['id']}/frontier",
        content=wire.pack_frontier(_frontier_nodes(h2, s4["frontier_keys"])),
        headers=W.auth(W.ALICE_TOK),
    ).json()
    assert fr["state"] == "needs_blobs" and fr["missing"] == []  # blobs already stored by s3
    c.post(f"/api/mbs/v1/submissions/{s4['id']}/seal", headers=W.auth(W.ALICE_TOK))
    job4, _ = wp.job_token(3)
    wp.finish(3, _result(job4, s4["id"], _frontier_nodes(h2, s4["frontier_keys"])), garbled=True)
    T2.poll_once(mbs)
    assert len(wp.created) == 4  # retry dispatched
    assert c.get(f"/api/mbs/v1/submissions/{s4['id']}", headers=AUTH_SSO).json()["state"] == "verifying"
    wp.finish(4, None)
    T2.poll_once(mbs)
    d = c.get(f"/api/mbs/v1/submissions/{s4['id']}", headers=AUTH_SSO).json()
    assert d["state"] == "error" and d["reject"]["code"] == "t2_error"

    # ---- listing filters + summary shapes
    subs = c.get(f"/api/mbs/v1/submissions?repo={W.REPO}&pr=7", headers=AUTH_SSO).json()
    assert [s["id"] for s in subs][:1] == [s4["id"]] and len(subs) == 5
    heads = c.get("/api/mbs/v1/log/heads?limit=50", headers=AUTH_SSO).json()
    assert heads[0]["size"] == len(h1.nodes) and heads == sorted(heads, key=lambda x: -x["size"])


def test_t0_rejections(env):
    c, mbs, h1, _ = env
    _register_alice(c)
    gh = mbs.gh
    # signature by an unregistered key: refused with 400, nothing recorded, no status
    other = sshsig.sign.__globals__["ed25519"].Ed25519PrivateKey.generate()
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1, key=other), headers=W.auth(W.ALICE_TOK))
    assert r.status_code == 400 and r.json()["detail"]["error"] == "sig_unknown_key"
    # caller is not the signer
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1), headers=W.auth(W.BOB_TOK))
    assert r.json()["reject"]["code"] == "signer_mismatch"
    # PR not labelled
    gh.labels = []
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1), headers=W.auth(W.ALICE_TOK))
    assert r.json()["reject"]["code"] == "pr_not_opted_in"
    gh.labels = ["mbs"]
    # token for another commit
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1, head="ab" * 20), headers=W.auth(W.ALICE_TOK))
    assert r.json()["reject"]["code"] == "head_mismatch"
    # failing local run
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1, all_pass=False), headers=W.auth(W.ALICE_TOK))
    assert r.json()["reject"]["code"] == "outcome_failing"
    # the nodes do not hash to the signed dag_root
    body = W.submission_body(h1)
    body["nodes_bin_b64"] = base64.b64encode(wire.pack_nodes(D.pairs_of(h1.nodes[1:]))).decode()
    r = c.post("/api/mbs/v1/submissions", json=body, headers=W.auth(W.ALICE_TOK))
    assert r.json()["reject"]["code"] == "dag_root"
    # SSO cannot submit (GitHub identity required); garbage token is a 400
    assert c.post("/api/mbs/v1/submissions", json=W.submission_body(h1), headers=AUTH_SSO).status_code == 403
    bad = dict(W.submission_body(h1), token_b64=base64.b64encode(b"{}").decode())
    r = c.post("/api/mbs/v1/submissions", json=bad, headers=W.auth(W.ALICE_TOK))
    assert r.status_code == 400 and r.json()["detail"]["error"] == "bad_token"
    # repo not opted in → 403
    mbs.store.put_repo(W.REPO, False, "main", False, "admin@exowatt.com")
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1), headers=W.auth(W.ALICE_TOK))
    assert r.status_code == 403 and r.json()["detail"]["error"] == "repo_not_opted_in"
    assert [s for s in gh.statuses if s[1] == "pending"] == []
    assert all(s[1] == "failure" for s in gh.statuses)  # only verified-signer rejections post statuses


def test_t0_server_side_codes(env, monkeypatch):
    """The §19 codes the server (not the shared library) decides, each through the HTTP API."""
    from app.mbs import api_t0t1

    c, mbs, h1, h2 = env
    _register_alice(c)
    gh = mbs.gh

    def post(body):
        return c.post("/api/mbs/v1/submissions", json=body, headers=W.auth(W.ALICE_TOK))

    def code(r):
        j = r.json()
        return j["detail"]["error"] if r.status_code >= 400 else j["reject"]["code"]

    # a signature over another token (same key): sig_invalid, refused before anything is recorded
    a, b = W.submission_body(h1, nonce="a1" * 16), W.submission_body(h1, nonce="b1" * 16)
    r = post(dict(b, sig=a["sig"]))
    assert r.status_code == 400 and code(r) == "sig_invalid"
    assert code(post(W.submission_body(h1, tree="ab" * 20))) == "tree_mismatch"
    assert code(post(W.submission_body(h1, template_blob="cd" * 20))) == "template_changed"
    assert code(post(W.submission_body(h1, pipeline_root="ef" * 32))) == "pipeline_root"
    gh.base_ref = "release"
    assert code(post(W.submission_body(h1))) == "base_mismatch"
    gh.base_ref = "main"
    real_file_at = gh.file_at
    monkeypatch.setattr(gh, "file_at", lambda *a, **k: None)
    assert code(post(W.submission_body(h1))) == "repo_not_opted_in"
    monkeypatch.setattr(gh, "file_at", lambda *a, **k: (h1.template_blob, b"not json"))
    assert code(post(W.submission_body(h1))) == "template_unknown_key"
    monkeypatch.setattr(gh, "file_at", real_file_at)

    # frontier payloads: a node that does not hash to its key / output
    s = post(W.submission_body(h1)).json()
    nodes = _frontier_nodes(h1, s["frontier_keys"])
    bad = [dict(n) for n in nodes]
    bad[0]["output"] = "00" * 32
    r = c.put(
        f"/api/mbs/v1/submissions/{s['id']}/frontier", content=wire.pack_frontier(bad), headers=W.auth(W.ALICE_TOK)
    )
    assert r.json()["state"] == "rejected" and r.json()["reject"]["code"] in ("output_payload", "key_payload")
    s = post(W.submission_body(h1, nonce="c3" * 16)).json()
    r = c.put(f"/api/mbs/v1/submissions/{s['id']}/frontier", content=b"\x1f\x8bnot gzip", headers=W.auth(W.ALICE_TOK))
    assert r.json()["reject"]["code"] == "output_payload"
    # a GitHub tree listing that was truncated: tree_too_large
    api_t0t1.TREES._d.clear()
    real_tree = gh.tree
    monkeypatch.setattr(gh, "tree", lambda *a, **k: dict(real_tree(*a, **k), truncated=True))
    s = post(W.submission_body(h1, nonce="c4" * 16)).json()
    r = c.put(
        f"/api/mbs/v1/submissions/{s['id']}/frontier", content=wire.pack_frontier(nodes), headers=W.auth(W.ALICE_TOK)
    )
    assert r.json()["reject"]["code"] == "tree_too_large"
    monkeypatch.setattr(gh, "tree", real_tree)
    api_t0t1.TREES._d.clear()

    # a newer head on the same PR supersedes the open submission; the old one can no longer move
    old = post(W.submission_body(h1, nonce="c5" * 16)).json()
    gh.pr_head = h2.head
    assert post(W.submission_body(h2)).json()["state"] == "needs_frontier"
    d = c.get(f"/api/mbs/v1/submissions/{old['id']}", headers=AUTH_SSO).json()
    assert d["state"] == "superseded"
    r = c.put(
        f"/api/mbs/v1/submissions/{old['id']}/frontier", content=wire.pack_frontier(nodes), headers=W.auth(W.ALICE_TOK)
    )
    assert r.status_code == 409


def test_one_pending_one_terminal_status_per_submission(env, capsys, caplog):
    """Exactly one `pending` and one terminal mbs/verify status per verified submission; no tokens in logs."""
    c, mbs, h1, _ = env
    gh, wp = mbs.gh, mbs.wp
    _register_alice(c)
    s = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1), headers=W.auth(W.ALICE_TOK)).json()
    fr = c.put(
        f"/api/mbs/v1/submissions/{s['id']}/frontier", content=wire.pack_frontier(h1.nodes), headers=W.auth(W.ALICE_TOK)
    ).json()
    _upload(c, mbs, fr["missing"], h1.nodes)
    c.post(f"/api/mbs/v1/submissions/{s['id']}/seal", headers=W.auth(W.ALICE_TOK))
    job, secret = wp.job_token(1)
    wp.finish(1, _result(job, s["id"], h1.nodes))
    T2.poll_once(mbs)
    T2.poll_once(mbs)  # a second poll after the verdict posts nothing new
    assert [st for _, st, _ in gh.statuses] == ["pending", "success"]
    # all-hit re-submit: accepted at once, one terminal status, no pending
    gh.statuses.clear()
    c.post("/api/mbs/v1/submissions", json=W.submission_body(h1, nonce="d1" * 16), headers=W.auth(W.ALICE_TOK))
    assert [st for _, st, _ in gh.statuses] == ["success"]
    cap = capsys.readouterr()
    logs = cap.out + cap.err + caplog.text
    assert "mbs" in logs  # the flow did log
    for secret_text in (W.ALICE_TOK, secret, f"mbsjob_{job}_{secret}"):
        assert secret_text not in logs


def test_resubmit_reuses_stored_blobs_and_big_plan_hoists_urls(env, monkeypatch):
    """A re-submission does not re-upload blobs an earlier (never accepted) submission stored; a frontier with
    more blob references than PLAN_INLINE_BLOB_REFS ships each presigned URL once in shared["blobs"]."""
    c, mbs, h1, _h2 = env
    wp = mbs.wp
    _register_alice(c)

    def submit():
        r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1), headers=W.auth(W.ALICE_TOK))
        assert r.status_code == 201, r.text
        s = r.json()
        bundle = wire.pack_frontier(_frontier_nodes(h1, s["frontier_keys"]))
        r = c.put(
            f"/api/mbs/v1/submissions/{s['id']}/frontier",
            content=bundle,
            headers={**W.auth(W.ALICE_TOK), "Content-Type": "application/gzip"},
        )
        assert r.status_code == 200, r.text
        return s["id"], r.json()

    sid1, fr1 = submit()
    assert fr1["missing"]
    _upload(c, mbs, fr1["missing"], h1.nodes)
    assert c.post(f"/api/mbs/v1/submissions/{sid1}/seal", headers=W.auth(W.ALICE_TOK)).json()["state"] == "verifying"

    monkeypatch.setattr(T2, "PLAN_INLINE_BLOB_REFS", 0)
    job, secret = wp.job_token(1)
    plan = c.get(f"/api/mbs/v1/jobs/{job}/plan", headers=W.auth(f"mbsjob_{job}_{secret}")).json()
    shared = plan["shared"]["blobs"]
    assert all("blobs" not in e for e in plan["nodes"])
    for e in plan["nodes"]:
        assert set(D.node_blobs(e["node"])) <= set(shared)

    # the same head again (the first never reached acceptance): nothing to upload, seal goes straight to T2
    sid2, fr2 = submit()
    assert fr2["state"] == "needs_blobs" and fr2["missing"] == []
    r = c.post(f"/api/mbs/v1/submissions/{sid2}/seal", headers=W.auth(W.ALICE_TOK))
    assert r.status_code == 200 and r.json()["state"] == "verifying", r.text


def test_t2_log_read_failure_is_retried_not_a_verdict(env, monkeypatch):
    """A Woodpecker log read that fails (timeout on a huge log, a 502) leaves the job running; the next pass
    reads the log and finalizes normally."""
    from app.watcher.sources import WoodpeckerError

    c, mbs, h1, _h2 = env
    wp = mbs.wp
    _register_alice(c)
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1), headers=W.auth(W.ALICE_TOK))
    sid = r.json()["id"]
    bundle = wire.pack_frontier(_frontier_nodes(h1, r.json()["frontier_keys"]))
    fr = c.put(
        f"/api/mbs/v1/submissions/{sid}/frontier",
        content=bundle,
        headers={**W.auth(W.ALICE_TOK), "Content-Type": "application/gzip"},
    ).json()
    _upload(c, mbs, fr["missing"], h1.nodes)
    seal = c.post(f"/api/mbs/v1/submissions/{sid}/seal", headers=W.auth(W.ALICE_TOK)).json()
    job, _secret = wp.job_token(1)
    wp.finish(1, _result(job, sid, h1.nodes))
    real = wp.step_logs
    calls = {"n": 0}

    def flaky(*a):
        calls["n"] += 1
        if calls["n"] == 1:
            raise WoodpeckerError("GET /repos/61/logs/1/1001: ReadTimeout")
        return real(*a)

    monkeypatch.setattr(wp, "step_logs", flaky)
    T2.poll_once(mbs)
    assert c.get(f"/api/mbs/v1/submissions/{sid}", headers=AUTH_SSO).json()["state"] == "verifying"
    assert len(wp.created) == 1  # no retry pipeline for a read failure
    T2.poll_once(mbs)
    d = c.get(f"/api/mbs/v1/submissions/{sid}", headers=AUTH_SSO).json()
    assert d["state"] == "accepted" and seal["job"] == job, d


def test_t2_killed_pipeline_is_retried_as_infra(env, monkeypatch):
    """A killed/canceled T2 pipeline (no result) is infrastructure: the same plan is re-dispatched up to
    MAX_KILLED_RETRIES times at a lower --parallel, without spending the one retry a garbled result gets; the third
    kill errors the submission. The first dispatch also lifts the cicd repo's 45-min Woodpecker timeout (which
    killed cicd #102 at 2699 s) to the T2 job timeout, once."""
    monkeypatch.setattr(T2, "_TIMEOUT_OK", set())
    c, mbs, h1, _h2 = env
    wp = mbs.wp
    _register_alice(c)

    def submit(nonce):
        r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1, nonce=nonce), headers=W.auth(W.ALICE_TOK))
        sid = r.json()["id"]
        fr = c.put(
            f"/api/mbs/v1/submissions/{sid}/frontier",
            content=wire.pack_frontier(_frontier_nodes(h1, r.json()["frontier_keys"])),
            headers={**W.auth(W.ALICE_TOK), "Content-Type": "application/gzip"},
        ).json()
        _upload(c, mbs, fr["missing"], h1.nodes)
        assert c.post(f"/api/mbs/v1/submissions/{sid}/seal", headers=W.auth(W.ALICE_TOK)).status_code == 200
        return sid

    def parallel(n):
        job, secret = wp.job_token(n)
        return c.get(f"/api/mbs/v1/jobs/{job}/plan", headers=W.auth(f"mbsjob_{job}_{secret}")).json()["parallel"]

    def state(sid):
        return c.get(f"/api/mbs/v1/submissions/{sid}", headers=AUTH_SSO).json()

    # three kills are the end: t2_error naming the kills, no fourth pipeline
    sid0 = submit("a0" * 16)
    for n in (1, 2, 3):
        wp.kill(n)
        T2.poll_once(mbs)
    assert len(wp.created) == 3
    assert wp.patched == [{"timeout": 120}] and wp.timeout == 120  # once, not per dispatch
    assert [e["detail"] for e in mbs.store.events() if e["action"] == "wp_timeout_raised"] == [
        {"before": 45, "after": 120}
    ]
    d = state(sid0)
    assert d["state"] == "error" and d["reject"]["code"] == "t2_error" and "killed 3 times" in d["reject"]["message"]

    # killed twice, then a garbled result (its own retry), then the real result: accepted
    sid = submit("a1" * 16)
    assert parallel(4) == 8
    wp.kill(4)
    T2.poll_once(mbs)
    assert len(wp.created) == 5 and state(sid)["state"] == "verifying" and parallel(5) == 4
    wp.kill(5, "canceled")
    T2.poll_once(mbs)
    assert len(wp.created) == 6 and state(sid)["state"] == "verifying" and parallel(6) == 3
    job6, _ = wp.job_token(6)
    wp.finish(6, _result(job6, sid, h1.nodes), garbled=True)
    T2.poll_once(mbs)
    assert len(wp.created) == 7 and state(sid)["state"] == "verifying"
    job7, _ = wp.job_token(7)
    wp.finish(7, _result(job7, sid, h1.nodes))
    T2.poll_once(mbs)
    d = state(sid)
    assert d["state"] == "accepted" and d["woodpecker"]["number"] == 7, d
    jobs = mbs.store.jobs_for(sid)
    assert [(j["result"] or {}).get("infra") for j in jobs] == ["killed", "killed", None, None]
    assert [e["detail"]["kills"] for e in mbs.store.events(sub_id=sid) if e["action"] == "t2_killed_retry"] == [2, 1]


def test_t2_result_not_yet_flushed_is_reread_not_retried(env, monkeypatch):
    """cicd #138: Woodpecker reported the pipeline finished, the poller read the step log 1 s later before the signed
    MBS-RESULT tail was flushed, and burned the one retry (#139, ~190 s). A finished pipeline without a result is
    re-read while it finished < RESULT_SETTLE_S ago (or its log is still growing), bounded by RESULT_SETTLE_MAX_S."""
    from datetime import timedelta

    monkeypatch.setattr(T2, "_SETTLE", {})
    c, mbs, h1, _h2 = env
    wp = mbs.wp
    _register_alice(c)

    def submit(nonce):
        r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1, nonce=nonce), headers=W.auth(W.ALICE_TOK))
        sid = r.json()["id"]
        fr = c.put(
            f"/api/mbs/v1/submissions/{sid}/frontier",
            content=wire.pack_frontier(_frontier_nodes(h1, r.json()["frontier_keys"])),
            headers={**W.auth(W.ALICE_TOK), "Content-Type": "application/gzip"},
        ).json()
        _upload(c, mbs, fr["missing"], h1.nodes)
        assert c.post(f"/api/mbs/v1/submissions/{sid}/seal", headers=W.auth(W.ALICE_TOK)).status_code == 200
        return sid

    def state(sid):
        return c.get(f"/api/mbs/v1/submissions/{sid}", headers=AUTH_SSO).json()

    # the wait is bounded: a result that never appears is declared missing once the pipeline is RESULT_SETTLE_MAX_S
    # old, and a log that stops growing past RESULT_SETTLE_S is not waited on any longer
    sid2 = submit("b1" * 16)
    wp.finish(1, None, ago=1.0)
    real_now = T2._now
    shift = {"s": 0.0}
    monkeypatch.setattr(T2, "_now", lambda: real_now() + timedelta(seconds=shift["s"]))
    T2.poll_once(mbs)
    assert state(sid2)["state"] == "verifying" and len(wp.created) == 1
    shift["s"] = 40.0
    wp.logs[1] = [*wp.logs[1], "still writing"]  # grew since the last read: keep waiting
    T2.poll_once(mbs)
    assert len(wp.created) == 1
    T2.poll_once(mbs)  # same size, past RESULT_SETTLE_S: missing → the one retry
    assert len(wp.created) == 2 and state(sid2)["state"] == "verifying"
    shift["s"] = 0.0
    wp.finish(2, None, ago=1.0)
    T2.poll_once(mbs)
    assert len(wp.created) == 2
    shift["s"] = T2.RESULT_SETTLE_MAX_S + 1
    wp.logs[2] = [*wp.logs[2], "x"]  # growing does not extend the wait past the bound
    T2.poll_once(mbs)
    d = state(sid2)
    assert d["state"] == "error" and d["reject"]["code"] == "t2_error" and len(wp.created) == 2, d
    monkeypatch.setattr(T2, "_now", real_now)

    # finished 1 s ago, the result tail not flushed yet: no verdict, no retry pipeline
    sid = submit("b0" * 16)
    job, _ = wp.job_token(3)
    wp.finish(3, _result(job, sid, h1.nodes), ago=1.0)
    full = wp.logs[3]
    wp.logs[3] = full[:1]
    assert T2.poll_once(mbs)["finished"] == 0
    assert state(sid)["state"] == "verifying" and len(wp.created) == 3
    # the next pass sees the flushed tail and accepts on the same pipeline
    wp.logs[3] = full
    T2.poll_once(mbs)
    d = state(sid)
    assert d["state"] == "accepted" and d["woodpecker"]["number"] == 3 and len(wp.created) == 3, d
    assert T2._SETTLE == {}


def test_upload_ms_is_the_blob_window_not_negative(env, monkeypatch):
    """'upload -256 ms' / '-651 ms': upload_ms was (now - created_at) - t0 - t1 - t0b, but T0a runs before the row
    is created, so a slow T0a pushed it below zero. It is now the time from the server asking for blobs to the seal;
    the once-only migration adds t0_ms back to rows written with the old formula."""
    from datetime import timedelta

    from app.mbs import api_t0t1 as A

    c, mbs, h1, _h2 = env
    _register_alice(c)
    real_now = A._now
    shift = {"s": 0.0}
    monkeypatch.setattr(A, "_now", lambda: real_now() + timedelta(seconds=shift["s"]))
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h1), headers=W.auth(W.ALICE_TOK))
    sid = r.json()["id"]
    fr = c.put(
        f"/api/mbs/v1/submissions/{sid}/frontier",
        content=wire.pack_frontier(_frontier_nodes(h1, r.json()["frontier_keys"])),
        headers={**W.auth(W.ALICE_TOK), "Content-Type": "application/gzip"},
    ).json()
    mbs.store.sub_update(sid, t0_ms=5000.0)  # a T0a slower than the whole upload (the -651 ms case)
    _upload(c, mbs, fr["missing"], h1.nodes)
    shift["s"] = 1.5
    assert c.post(f"/api/mbs/v1/submissions/{sid}/seal", headers=W.auth(W.ALICE_TOK)).status_code == 200
    up = c.get(f"/api/mbs/v1/submissions/{sid}", headers=AUTH_SSO).json()["tiers"]["upload_ms"]
    assert 1500 <= up < 1500 + 5000, up

    # a row from before blobs_asked_at: old formula without T0a, never negative
    legacy = dict(mbs.store.sub_get(sid))
    legacy["meta"] = {k: v for k, v in legacy["meta"].items() if k != "blobs_asked_at"}
    legacy["created_at"] = real_now() + timedelta(seconds=30)  # database clock ahead of the app's
    assert A._upload_ms(legacy) == 0.0

    if hasattr(mbs.store, "_c"):  # PgStore: the once-only repair of rows written with the old formula
        with mbs.store._c(None) as cur:
            cur.execute("UPDATE mbs_submissions SET upload_ms = -651, t0_ms = 1700 WHERE id = %s", (sid,))
            cur.execute("DELETE FROM mbs_config WHERE k = 'upload_ms_t0a_fix'")
        mbs.store.migrate()
        mbs.store.migrate()  # idempotent: applied once
        assert mbs.store.sub_get(sid)["upload_ms"] == 1049.0
