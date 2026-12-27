"""MBS (Merkle Build Service) read views for the UI and CLI (CONTRACT-CHANGES C8): reject explanations, the
"Get started" checklist (CLI last-seen, SSO ↔ GitHub link), live progress, and the signer / multi-state filters.

Runs on the in-memory store and, with ``CICD_TEST_DATABASE_URL`` (native Postgres only), on ``PgStore``.
"""

from __future__ import annotations

from mbs import wire

from app.mbs import progress as P
from app.mbs import t2 as T2
from app.mbs.explain import explain, target
from tests.fixtures.mbs import world as W
from tests.test_mbs_flow import _frontier_nodes, _register_alice, _result, _upload, env, store  # noqa: F401

V = "/api/mbs/v1"
SSO = {"X-Auth-Request-Email": "dev@exowatt.com", "X-Auth-Request-User": "dev"}
CLI = {"User-Agent": "mbs/0.1.0"}


def test_explain_maps_every_code_to_a_fix():
    m = explain(
        "t2_mismatch",
        "rustc:bingo:opt-level=3 did not reproduce | differing outputs: ['$TARGET/release/deps/libbingo-1.rlib']",
        pr=61,
        ref=None,
    )
    assert m["title"] == "A node did not reproduce" and m["node"] == "rustc:bingo:opt-level=3"
    assert m["files"] == ["$TARGET/release/deps/libbingo-1.rlib"] and m["cmd"].endswith("mbs submit --pr 61")
    assert explain("pr_not_opted_in", "x", pr=9, ref=None)["cmd"] == "mbs pr optin 9"
    assert explain("signer_mismatch", "x", pr=None, ref="main")["cmd"].endswith("--ref main")
    # an unknown code still gets a readable title and a safe fallback
    u = explain("brand_new_code", "boom", pr=None, ref=None)
    assert u["title"] == "Brand new code" and u["fix"] and u["cmd"] is None and u["node"] is None
    assert target(None, None) == "--pr <N>"


def test_setup_checklist_progress_and_filters(env, monkeypatch):  # noqa: F811 - fixture
    c, mbs, h1, _h2 = env
    monkeypatch.setattr(P, "_seen", {})
    monkeypatch.setattr(P, "_spawn", lambda fn, *a: fn(*a))  # the e-mail lookup runs inline

    # ---- nobody linked yet: the SSO user sees the open checklist (repo is opted in by the fixture)
    s = c.get(f"{V}/me/setup", headers=SSO).json()
    assert s["login"] is None and s["linked"] is None and s["done"] == 1 and s["total"] == 5
    assert [x["id"] for x in s["steps"] if x["done"]] == ["repo"]
    # a browser-only `?login=` override (remembered by the UI)
    s = c.get(f"{V}/me/setup?login=@{W.ALICE}", headers=SSO).json()
    assert s["login"] == W.ALICE and s["linked"] == "param"
    assert c.get(f"{V}/me/setup?login=no/slashes", headers=SSO).status_code == 422

    # ---- the CLI (UA mbs/<v>) registers a key: the last-seen record ticks "cli" and links the e-mail
    _register_alice(c)  # TestClient UA: not the CLI, does not count
    assert mbs.store.client_get(W.ALICE) is None
    me = c.get(f"{V}/me/mbs", headers={**W.auth(W.ALICE_TOK), **CLI}).json()
    assert me["login"] == W.ALICE
    row = mbs.store.client_get(W.ALICE)
    assert row["version"] == "0.1.0" and row["email"] == f"{W.ALICE}@exowatt.com"
    s = c.get(f"{V}/me/setup", headers=W.auth(W.ALICE_TOK)).json()
    assert s["linked"] == "token" and {x["id"]: x["done"] for x in s["steps"]} == {
        "cli": True,
        "key": True,
        "repo": True,
        "submit": False,
        "accepted": False,
    }
    # the SSO session whose e-mail the CLI reported is linked to the same login
    sso_alice = {"X-Auth-Request-Email": f"{W.ALICE}@exowatt.com", "X-Auth-Request-User": "alice"}
    assert c.get(f"{V}/me/setup", headers=sso_alice).json()["linked"] == "email"
    assert c.get(f"{V}/me/mbs", headers=sso_alice).json()["login"] == W.ALICE

    # ---- a submission: progress through T0/T1, the frontier wait, T2 and the verdict
    sid = c.post(f"{V}/submissions", json=W.submission_body(h1), headers=W.auth(W.ALICE_TOK)).json()["id"]
    p = c.get(f"{V}/submissions/{sid}/progress", headers=SSO).json()
    assert not p["terminal"] and p["t2"] is None
    assert {x["id"]: x["state"] for x in p["stages"]} == {
        "t0a": "done",
        "t1": "done",
        "t0b": "active",
        "upload": "pending",
        "t2": "pending",
        "ledger": "pending",
    }
    keys = c.get(f"{V}/submissions/{sid}", headers=SSO).json()
    nodes = _frontier_nodes(h1, [n["key"] for n in h1.nodes])
    for i, n in enumerate(nodes):
        n["secs_local"] = float(i + 1)
    fr = c.put(f"{V}/submissions/{sid}/frontier", content=wire.pack_frontier(nodes), headers=W.auth(W.ALICE_TOK))
    assert fr.status_code == 200, fr.text
    _upload(c, mbs, fr.json()["missing"], h1.nodes)
    assert c.post(f"{V}/submissions/{sid}/seal", headers=W.auth(W.ALICE_TOK)).json()["state"] == "verifying"
    p = c.get(f"{V}/submissions/{sid}/progress", headers=SSO).json()
    t2 = p["t2"]
    assert [x["state"] for x in p["stages"]][-2:] == ["active", "pending"]
    assert t2["total"] == len(h1.nodes) and t2["job"] == "queued" and t2["done"] is None and t2["attempt"] == 1
    longest = float(len(nodes))
    assert t2["est_ms"] == (max(longest, sum(range(1, len(nodes) + 1)) / 8) + P.T2_OVERHEAD_S) * 1000
    assert t2["expected_slowest"][0]["secs"] == longest and len(t2["expected_slowest"]) == 5
    names = [x["name"] for x in t2["expected_slowest"]]
    assert len(set(names)) == len(names)  # every row distinguishable
    assert P._label({"kind": "rustc", "cmd": {"args": ["--crate-name", "bingo", "--test"]}}) == "rustc bingo (test)"
    assert (
        P._label({"kind": "rustc", "cmd": {"args": ["--crate-name=bingo", "--crate-type", "lib"]}})
        == "rustc bingo (lib)"
    )
    assert t2["pipeline"]["number"] == 1
    job, _ = mbs.wp.job_token(1)
    mbs.wp.finish(1, _result(job, sid, h1.nodes))
    T2.poll_once(mbs)
    p = c.get(f"{V}/submissions/{sid}/progress", headers=SSO).json()
    assert p["terminal"] and {x["state"] for x in p["stages"]} == {"done"}
    assert p["t2"]["done"] == p["t2"]["ok"] == len(h1.nodes) and p["t2"]["failed"] == 0
    assert c.get(f"{V}/submissions/{'0' * 8}-0000-0000-0000-{'0' * 12}/progress", headers=SSO).status_code == 404
    assert keys["state"] == "needs_frontier"

    s = c.get(f"{V}/me/setup", headers=W.auth(W.ALICE_TOK)).json()
    assert s["done"] == 5 and s["latest"]["id"] == sid
    assert next(x for x in s["steps"] if x["id"] == "accepted")["ref"] == sid

    # ---- a rejection carries the plain explanation
    forged = [dict(n) for n in h1.nodes]
    forged[0]["outputs"] = {k: "ab" * 32 for k in forged[0]["outputs"]}
    from mbs import dagutil as D

    forged[0]["output"] = D.node_output(forged[0])
    bad = c.post(
        f"{V}/submissions", json=W.submission_body(h1, nodes=forged, nonce="01" * 16), headers=W.auth(W.ALICE_TOK)
    ).json()
    d = c.get(f"{V}/submissions/{bad['id']}", headers=SSO).json()
    assert d["reject"]["code"] == "ledger_conflict" and d["reject"]["title"] and d["reject"]["fix"]
    assert d["reject"]["cmd"].endswith("--pr 7")
    p = c.get(f"{V}/submissions/{bad['id']}/progress", headers=SSO).json()
    assert [x["state"] for x in p["stages"]] == ["done", "failed", "skipped", "skipped", "skipped", "skipped"]

    # ---- list filters: signer (case-insensitive) and comma-separated states
    mine = c.get(f"{V}/submissions?signer={W.ALICE.upper()}", headers=SSO).json()
    assert {x["id"] for x in mine} == {sid, bad["id"]}
    assert c.get(f"{V}/submissions?signer=bob-dev", headers=SSO).json() == []
    both = c.get(f"{V}/submissions?state=rejected,error", headers=SSO).json()
    assert [x["id"] for x in both] == [bad["id"]]
    assert len(c.get(f"{V}/submissions?state=accepted,rejected", headers=SSO).json()) == 2


def test_record_client_is_throttled_and_cli_only(env, monkeypatch):  # noqa: F811 - fixture
    _c, mbs, _h1, _h2 = env
    monkeypatch.setattr(P, "_seen", {})
    monkeypatch.setattr(P, "_spawn", lambda fn, *a: None)
    P.record_client(mbs, "Alice-Dev", "tok", "curl/8.5")
    assert mbs.store.client_get("alice-dev") is None
    P.record_client(mbs, "Alice-Dev", "tok", "mbs/0.1.0")
    first = mbs.store.client_get("alice-dev")
    assert first["version"] == "0.1.0"
    P.record_client(mbs, "alice-dev", "tok", "mbs/0.2.0")  # within the throttle window: no write
    assert mbs.store.client_get("alice-dev")["version"] == "0.1.0"
    monkeypatch.setattr(P, "_seen", {})
    P.record_client(mbs, "alice-dev", "tok", "mbs/0.2.0 (linux)")
    row = mbs.store.client_get("ALICE-DEV")
    assert row["version"] == "0.2.0" and row["first_seen"] == first["first_seen"]
    monkeypatch.setattr(P, "_seen", {})
    P.record_client(mbs, "bob", "tok", "mbs-rs/0.1.1")  # the native binary counts too
    assert mbs.store.client_get("bob")["version"] == "rs-0.1.1"


def test_sso_links_by_commit_author_email(env, monkeypatch):  # noqa: F811 - fixture
    """No Exowatt e-mail on the GitHub account (GitHub hides it): the SSO e-mail still links through the logins
    GitHub attributes that commit author e-mail to (it does so only for a verified e-mail); cached per e-mail."""
    c, mbs, _h1, _h2 = env
    calls = []

    class GH:
        def login_for_email(self, email, repo):
            calls.append((email, repo))
            return "carol-x" if email == "carol@exowatt.com" else None

    monkeypatch.setattr(P, "_by_email", {})
    monkeypatch.setattr(mbs, "gh", GH())
    carol = {"X-Auth-Request-Email": "carol@exowatt.com", "X-Auth-Request-User": "carol"}
    s = c.get(f"{V}/me/setup", headers=carol).json()
    assert s["login"] == "carol-x" and s["linked"] == "email"
    assert c.get(f"{V}/me/mbs", headers=carol).json()["login"] == "carol-x"
    assert calls == [("carol@exowatt.com", W.REPO)]  # one search, then the cache
    assert c.get(f"{V}/me/setup", headers=SSO).json()["login"] is None  # a miss is cached too
    c.get(f"{V}/me/setup", headers=SSO)
    assert len(calls) == 2
