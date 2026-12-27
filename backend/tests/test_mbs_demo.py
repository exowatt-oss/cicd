"""MBS (Merkle Build Service) demo mode (CICD_DEMO_MODE, no database): the seeded PoC world is internally
consistent (every signed tree head verifies, consecutive heads are provably append-only), the UI shapes hold, and
the tamper sandbox runs the real T0/T1 code to the documented reject codes.
"""

from __future__ import annotations

import hashlib
import io
import zipfile

import pytest
from fastapi.testclient import TestClient
from mbs import common as MC
from mbs import token as TK

from app.config import get_settings
from app.main import app
from app.mbs import sample, sshsig
from app.mbs.ledger import _ts, verify_sth

AUTH = {"X-Auth-Request-Email": "dev@exowatt.com", "X-Auth-Request-User": "dev"}
ADMIN = {"X-Auth-Request-Email": "admin@exowatt.com", "X-Auth-Request-User": "admin"}
V = "/api/mbs/v1"


@pytest.fixture()
def c(monkeypatch):
    monkeypatch.setattr(get_settings(), "roadrunner_admins", "admin@exowatt.com")
    with TestClient(app) as client:
        assert app.state.mbs.demo
        yield client


def test_demo_world_is_consistent(c):
    ov = c.get(f"{V}/overview", headers=AUTH).json()
    assert ov["log"]["size"] == 1239 and ov["totals"]["submissions"] == 10 and ov["demo"] is True
    sth = c.get(f"{V}/log", headers=AUTH).json()
    assert verify_sth(sth["pubkey"], sth) and sth["root"] == ov["log"]["root"]
    assert c.get(f"{V}/version", headers=AUTH).json()["log_pubkey"] == sth["pubkey"]
    # every stored head is signed, and each is a prefix of the next
    mbs = app.state.mbs
    rows = mbs.store.tree_heads(limit=100)
    for r in rows:
        assert verify_sth(
            sth["pubkey"], {"size": r["size"], "root": r["root"], "timestamp": _ts(r["ts"]), "signature": r["sig"]}
        )
    heads = c.get(f"{V}/log/heads?limit=50", headers=AUTH).json()
    assert [h["size"] for h in heads] == [r["size"] for r in rows][:50]
    older = c.get(f"{V}/log/heads?limit=2&before={heads[0]['size']}", headers=AUTH).json()
    assert older[0]["size"] == heads[1]["size"]
    for new, old in zip(heads, heads[1:], strict=False):
        if old["size"] == 0:
            continue
        p = c.get(f"{V}/log/consistency?first={old['size']}&second={new['size']}", headers=AUTH).json()
        assert MC.verify_consistency(old["size"], new["size"], old["root"], new["root"], p["proof"])
    # submissions: 6 accepted, 3 attacks rejected with their codes, 1 still in T2; plain array (UI shape)
    subs = c.get(f"{V}/submissions?limit=50", headers=AUTH).json()
    assert isinstance(subs, list) and len(subs) == 10
    codes = {}
    for s in subs:
        d = c.get(f"{V}/submissions/{s['id']}", headers=AUTH).json()
        if d["state"] == "rejected":
            codes[d["pr"]] = d["reject"]["code"]
            assert d["reject"]["title"] and d["reject"]["fix"]
        elif d["state"] == "verifying":
            p = c.get(f"{V}/submissions/{s['id']}/progress", headers=AUTH).json()
            assert p["t2"]["job"] == "running" and p["t2"]["est_ms"] and p["t2"]["expected_slowest"]
        else:
            assert d["state"] == "accepted" and d["sth"]["size"] <= 1239 and d["tiers"]["total_ms"]
    assert codes == {62: "t2_mismatch", 63: "checks_missing", 64: "head_mismatch"}
    # the dev-bypass session is linked to the demo signer: the checklist has a login and is complete
    setup = c.get(f"{V}/me/setup", headers=AUTH).json()
    assert setup["login"] == "astherath" and setup["linked"] == "email" and setup["done"] == 5
    acc = next(s for s in subs if s["state"] == "accepted" and s["frontier"] > 0)
    nodes = c.get(f"{V}/submissions/{acc['id']}/nodes", headers=AUTH).json()
    assert len(nodes["nodes"]) == acc["nodes"] and {n["st"] for n in nodes["nodes"]} <= {"hit", "ok"}
    # a node: body + every submission that used it; membership proof against the STH
    leaf = c.get(f"{V}/log/leaves?start=5&limit=1", headers=AUTH).json()[0]
    node = c.get(f"{V}/nodes/{leaf['key']}", headers=AUTH).json()
    assert node["idx"] == 5 and node["out"] == leaf["out"] and node["submissions"]
    assert c.get(f"{V}/nodes/{leaf['key'][:12]}", headers=AUTH).json() == node  # C6: prefix from /nodes rows
    assert c.get(f"{V}/nodes/{leaf['key'][:11]}", headers=AUTH).status_code == 400
    pr = c.get(f"{V}/log/proof?keys={leaf['key']}", headers=AUTH).json()
    lh = MC.leaf_hash(MC.kv_leaf(leaf["key"], leaf["out"]))
    assert MC.verify_multiproof(sth["root"], sth["size"], {5: lh}, pr["proof"])
    assert c.get(f"{V}/nodes/{'0' * 64}", headers=AUTH).status_code == 404


TAMPERS = {
    "none": ("accepted", None),
    "forged_output": ("rejected", "t2_mismatch"),
    "claimed_member": ("rejected", "ledger_conflict"),
    "proof_sibling": ("rejected", "ledger_conflict"),
    "wrong_signer": ("rejected", "sig_unknown_key"),
    "missing_check": ("rejected", "checks_missing"),
    "weaker_clippy": ("rejected", "plan"),
    "other_commit": ("rejected", "head_mismatch"),
}


def test_tamper_sandbox(c):
    for tamper, (state, code) in TAMPERS.items():
        d = c.post(f"{V}/demo/verify", json={"tamper": tamper}, headers=AUTH).json()
        assert d["state"] == state and d["demo"] is True, (tamper, d)
        assert (d["reject"] or {}).get("code") == code
        assert d["steps"][-1]["ok"] is (code is None)
    assert c.post(f"{V}/demo/verify", json={"tamper": "rm -rf"}, headers=AUTH).status_code == 422


def test_try_token(c):
    mbs = app.state.mbs
    t, tb, tree, nodes = sample.build_sample()
    tok = sample.token_for(t, tb, tree, nodes, head="aa" * 20, signer="astherath")
    tok["repo"] = "Exowatt-Labs/bingo"
    raw = TK.build_token(tok)
    sig = sshsig.sign(sample.DEV_KEY, raw)
    r = c.post(f"{V}/try/token", json={"token_json": raw.decode(), "sig": sig}, headers=AUTH).json()
    assert r["ok"] is False and {x["code"] for x in r["checks"] if not x["ok"]} == {"sig_unknown_key"}
    pk = sshsig.public_key_of(sample.DEV_KEY)
    mbs.store.keys_add(
        {
            "login": "astherath",
            "key": pk.line,
            "key_type": pk.key_type,
            "fingerprint": pk.fingerprint,
            "created_by": "test",
        }
    )
    r = c.post(f"{V}/try/token", json={"token_json": raw.decode(), "sig": sig}, headers=AUTH).json()
    assert r["ok"] is True and all(set(x) == {"name", "ok", "code", "message"} for x in r["checks"])
    r = c.post(
        f"{V}/try/token", json={"token_json": raw.decode().replace(",", ", ", 1), "sig": sig}, headers=AUTH
    ).json()
    assert r["ok"] is False and r["checks"][0]["code"] == "bad_token"


def test_every_endpoint_needs_an_identity(c):
    """Unauthenticated → 401 everywhere except the public /version and the artifact downloads."""
    import re

    seen = 0
    for path, ops in app.openapi()["paths"].items():
        if not path.startswith(V) or path == f"{V}/version" or path.startswith(f"{V}/artifacts"):
            continue
        url = re.sub(r"\{[^}]+\}", "x", path)
        for m in ops:
            got = c.request(m.upper(), url)
            assert got.status_code == 401, (m, path, got.status_code)
            seen += 1
    assert seen >= 29


def test_meta_endpoints_and_auth(c):
    assert c.get(f"{V}/overview").status_code == 401
    v = c.get(f"{V}/version").json()  # public: the CLI checks it before it has a token
    assert v["protocol"] == "mbs/1" and v["tooling_digest"] and v["log_pubkey"]
    r = c.get(f"{V}/cli/mbs.pyz", headers=AUTH)
    assert (
        r.status_code == 200 and r.headers["x-mbs-sha256"] == hashlib.sha256(r.content).hexdigest() == v["pyz_sha256"]
    )
    names = zipfile.ZipFile(io.BytesIO(r.content.split(b"\n", 1)[1])).namelist()
    assert "__main__.py" in names and "mbs/cli.py" in names and "mbs/dagutil.py" in names
    sk = c.get(f"{V}/skill", headers=AUTH).json()
    assert "----- BEGIN SKILL.md -----\n" + sk["skill_md"] in sk["setup_prompt"]
    assert "gh auth token" in sk["install_cmd"] and "/api/mbs/v1/cli/install.sh" in sk["install_cmd"]
    assert "gh auth token" in c.get(f"{V}/cli/install.sh", headers=AUTH).text
    assert "mbs setup" in sk["setup_prompt"] and "Exowatt-Labs/mbs/contents/install.sh" in sk["setup_prompt"]
    me = c.get(f"{V}/me/mbs", headers=ADMIN).json()
    assert me == {"admin": True, "email": "admin@exowatt.com", "login": None}
    body = {"enabled": True, "base_branch": "main", "artifact_deploy": False}
    r = c.put(f"{V}/repos/exowatt-oss/cicd", json=body, headers=AUTH)
    assert r.status_code == 403 and r.json()["detail"]["error"] == "needs_admin"
    r = c.put(f"{V}/repos/exowatt-oss/cicd", json=body, headers=ADMIN)
    assert r.status_code == 200 and r.json()["enabled"] is True and r.json()["updated_by"] == "admin@exowatt.com"
    assert c.put(f"{V}/repos/someone/else", json=body, headers=ADMIN).status_code == 400
    # the CLI (`mbs repo enable`) sends a GitHub token: cicd admins by login may opt repos in too, others may not
    from tests.fixtures.mbs import world as W

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("app.mbs.auth.github_auth", W.fake_github_auth(admins={W.ALICE}))
        r = c.put(f"{V}/repos/Exowatt-Labs/hypergoose", json=body, headers=W.auth(W.BOB_TOK))
        assert r.status_code == 403 and r.json()["detail"]["error"] == "needs_admin"
        assert "ROADRUNNER_ADMIN_LOGINS" in r.json()["detail"]["message"]
        r = c.put(f"{V}/repos/Exowatt-Labs/hypergoose", json=body, headers=W.auth(W.ALICE_TOK))
        assert r.status_code == 200 and r.json()["enabled"] is True and r.json()["updated_by"] == f"github:{W.ALICE}"
        listed = c.get(f"{V}/repos", headers=W.auth(W.BOB_TOK)).json()
        assert any(x["repo"] == "Exowatt-Labs/hypergoose" and x["enabled"] for x in listed)
        off = dict(body, enabled=False)
        r = c.put(f"{V}/repos/Exowatt-Labs/hypergoose", json=off, headers=W.auth(W.ALICE_TOK))
        assert r.status_code == 200 and r.json()["enabled"] is False
    # artifacts need no identity (allow-listed path); demo artifacts have metadata but no stored bytes
    acc = next(s for s in c.get(f"{V}/submissions", headers=AUTH).json() if s["state"] == "accepted")
    d = c.get(f"{V}/submissions/{acc['id']}", headers=AUTH).json()
    r = c.get(f"{V}/artifacts/Exowatt-Labs/bingo/tree/{d['tree']}/release")
    assert r.status_code == 200 and r.json()["sha256"] == d["release"]["sha256"]
