"""The real ``mbs`` CLI client (cli-verifier's ``mbs.client`` / ``mbs.doctor``, OpenSSH signing) against a live
uvicorn of this app on localhost: doctor → keys register → submit (seal, POST, frontier, blob upload falling back to
the authenticated proxy, seal) → T2 → ``mbs status`` sees it accepted; a re-submit of the same tree is all hits.
"""

from __future__ import annotations

import io
import shutil
import socket
import subprocess
import threading
import time

import pytest
import uvicorn
from mbs import client as CL
from mbs import common as MC
from mbs import dagutil as D
from mbs import doctor, record, wire

from app.main import app
from app.mbs import poller
from app.mbs import t2 as T2
from tests.fixtures.mbs import world as W

pytestmark = pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="needs OpenSSH ssh-keygen")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def live(monkeypatch, tmp_path):
    monkeypatch.setattr(poller, "start", lambda app_, s: None)
    monkeypatch.setattr("app.mbs.auth.github_auth", W.fake_github_auth())
    h = W.Head("aa" * 20)
    mbs = W.make_mbs(heads={h.head: h})
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(200):
        if srv.started:
            break
        time.sleep(0.05)
    assert srv.started
    app.state.mbs = mbs
    # the CLI's world: signing key on disk, gh token in env, cache dir, server URL
    key = tmp_path / "id_ed25519"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "alice@laptop", "-f", str(key)],
        check=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )
    monkeypatch.setenv("MBS_SIGNING_KEY", str(key))
    monkeypatch.setenv("GH_TOKEN", W.ALICE_TOK)
    monkeypatch.setenv("MBS_LOGIN", W.ALICE)
    monkeypatch.setenv("MBS_URL", f"http://127.0.0.1:{port}")
    monkeypatch.setattr(record, "CACHE", str(tmp_path / "cache"))
    try:
        yield mbs, h, tmp_path, key
    finally:
        srv.should_exit = True
        th.join(timeout=10)
        del app.state.mbs


def _run_dir(tmp_path, h, nonce):
    """What `mbs run` leaves behind for `mbs submit`: summary.json (pending token), nodes.bin, the frontier bundle
    of all nodes, and every output blob in the local CAS."""
    rd = tmp_path / f"run-{nonce}"
    rd.mkdir()
    tok = W.sample.token_for(h.template, h.template_blob, h.tree, h.nodes, head=h.head, signer=W.ALICE)
    tok.update(repo=W.REPO, nonce=nonce)
    tok.pop("pr", None), tok.pop("ref", None)
    MC.write_json(str(rd / "summary.json"), {"pending_token": tok})
    (rd / "nodes.bin").write_bytes(wire.pack_nodes(D.pairs_of(h.nodes)))
    (rd / "frontier-all.json.gz").write_bytes(wire.pack_frontier(h.nodes))
    cas = MC.CAS(str(tmp_path / "cache" / "cas"))
    for raw in W.blob_bytes(h.nodes).values():
        cas.put_bytes(raw)
    return str(rd)


def test_cli_against_live_server(live):
    mbs, h, tmp_path, key = live
    cl = CL.Client()
    # doctor before registration: server reachable, same tooling, key not yet registered
    res = {name: ok for name, ok, *_ in doctor.checks(cl)}
    assert res["server"] is True and res["key registered"] is False
    pub = (tmp_path / "id_ed25519.pub").read_text().strip()
    r = cl.post("/keys", {"key": pub, "title": "laptop"})
    assert r["source"] == "mbs" and r["login"] == W.ALICE
    assert {name: ok for name, ok, *_ in doctor.checks(cl)}["key registered"] is True

    out = io.StringIO()
    rc = CL.submit(_run_dir(tmp_path, h, "c1" * 16), pr=7, wait=False, client=cl, out=out)
    assert rc == 0, out.getvalue()
    assert "VERIFYING" in out.getvalue() and len(mbs.wp.created) == 1
    # every blob reached the store through the proxy fallback (mem:// presigned URLs are unreachable)
    assert all(mbs.s3.head(f"cas/{sha}") for sha in W.blob_bytes(h.nodes))
    job, _ = mbs.wp.job_token(1)
    sid = mbs.store.job_get(job)["submission_id"]
    mbs.wp.finish(
        1,
        {
            "job": job,
            "submission": sid,
            "wall_s": 9.0,
            "sum_s": 30.0,
            "nodes": [
                {
                    "key": n["key"],
                    "ok": True,
                    "output": n["output"],
                    "secs": 0.5,
                    "exit": 0,
                    "err": None,
                    "tail_b64": "",
                }
                for n in h.nodes
            ],
        },
    )
    T2.poll_once(mbs)
    out = io.StringIO()
    assert CL.finish(cl, sid, wait=True, timeout=30, out=out) == 0
    assert "ACCEPTED" in out.getvalue() and "release" in out.getvalue()

    # same tree again (new nonce): all ledger hits, accepted with no T2 job
    out = io.StringIO()
    assert CL.submit(_run_dir(tmp_path, h, "c2" * 16), pr=7, wait=True, timeout=30, client=cl, out=out) == 0
    assert f"{len(h.nodes)} ledger hits, 0 frontier" in out.getvalue() and len(mbs.wp.created) == 1
