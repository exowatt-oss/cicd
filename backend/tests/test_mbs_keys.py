"""MBS (Merkle Build Service) signing keys: SSHSIG interop with OpenSSH and the B1 key-registration API."""

from __future__ import annotations

import shutil
import subprocess

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.mbs import poller, sshsig
from tests.fixtures.mbs import world as W

AUTH_SSO = {"X-Auth-Request-Email": "dev@exowatt.com", "X-Auth-Request-User": "dev"}
AUTH_ADMIN = {"X-Auth-Request-Email": "admin@exowatt.com", "X-Auth-Request-User": "admin"}
MSG = b'{"v":"mbs/1","x":1}'


def _keys():
    return {
        "ed25519": ed25519.Ed25519PrivateKey.generate(),
        "ecdsa": ec.generate_private_key(ec.SECP256R1()),
        "rsa3072": rsa.generate_private_key(public_exponent=65537, key_size=3072),
    }


@pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="needs OpenSSH ssh-keygen")
def test_sshsig_matches_openssh(tmp_path):
    for name, k in _keys().items():
        pk = sshsig.public_key_of(k)
        priv = tmp_path / name
        priv.write_bytes(
            k.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH, serialization.NoEncryption()
            )
        )
        priv.chmod(0o600)
        msg = tmp_path / "msg"
        msg.write_bytes(MSG)
        # OpenSSH signs → we verify
        subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-q", "-f", str(priv), "-n", sshsig.NAMESPACE, str(msg)],
            check=True,
            timeout=30,
            stdin=subprocess.DEVNULL,
        )
        armored = (tmp_path / "msg.sig").read_text()
        assert sshsig.verify(armored, MSG, [pk]).fingerprint == pk.fingerprint
        with pytest.raises(sshsig.SshSigError) as e:
            sshsig.verify(armored, MSG + b" ", [pk])
        assert e.value.code == "sig_invalid"
        with pytest.raises(sshsig.SshSigError) as e:
            sshsig.verify(armored, MSG, [pk], namespace="git")
        assert e.value.code == "sig_invalid"
        # we sign → OpenSSH verifies
        (tmp_path / "msg.sig").write_text(sshsig.sign(k, MSG))
        (tmp_path / "allowed").write_text(f"dev@exowatt.com {pk.line}\n")
        subprocess.run(
            [
                "ssh-keygen",
                "-Y",
                "verify",
                "-f",
                str(tmp_path / "allowed"),
                "-I",
                "dev@exowatt.com",
                "-n",
                sshsig.NAMESPACE,
                "-s",
                str(tmp_path / "msg.sig"),
            ],
            input=MSG,
            check=True,
            timeout=30,
            capture_output=True,
        )
        (tmp_path / "msg.sig").unlink()


def test_sshsig_rejects_weak_and_unknown_keys():
    weak = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(sshsig.SshSigError) as e:
        sshsig.parse_public_key(sshsig.public_key_of(weak).line)
    assert e.value.code == "sig_key_type"
    with pytest.raises(sshsig.SshSigError) as e:
        sshsig.parse_public_key("sk-ssh-ed25519@openssh.com AAAAGnNrLXNzaC1lZDI1NTE5QG9wZW5zc2guY29tAAAAIA== x")
    assert e.value.code == "sig_key_type"
    a, b = ed25519.Ed25519PrivateKey.generate(), ed25519.Ed25519PrivateKey.generate()
    with pytest.raises(sshsig.SshSigError) as e:
        sshsig.verify(sshsig.sign(a, MSG), MSG, [sshsig.public_key_of(b)])
    assert e.value.code == "sig_unknown_key"


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setattr(poller, "start", lambda app_, s: None)
    monkeypatch.setattr("app.mbs.auth.github_auth", W.fake_github_auth())
    monkeypatch.setattr(get_settings(), "roadrunner_admins", "admin@exowatt.com")
    h = W.Head("aa" * 20)
    mbs = W.make_mbs(heads={h.head: h})
    with TestClient(app) as c:
        app.state.mbs = mbs
        try:
            yield c, mbs, h
        finally:
            del app.state.mbs


def test_register_list_revoke(env):
    c, mbs, h = env
    gh_key = ed25519.Ed25519PrivateKey.generate()
    mbs.gh.keys[W.ALICE] = [sshsig.public_key_of(gh_key).line]
    line = sshsig.public_key_of(W.ALICE_KEY).line + " alice@laptop"
    r = c.post("/api/mbs/v1/keys", json={"public_key": line, "title": "laptop"}, headers=W.auth(W.ALICE_TOK))
    assert r.status_code == 201
    kid = r.json()["id"]
    assert c.post("/api/mbs/v1/keys", json={"key": line}, headers=AUTH_SSO).status_code == 403  # GitHub token only
    weak = sshsig.public_key_of(rsa.generate_private_key(public_exponent=65537, key_size=2048)).line
    r = c.post("/api/mbs/v1/keys", json={"key": weak}, headers=W.auth(W.ALICE_TOK))
    assert r.status_code == 400 and r.json()["detail"]["error"] == "sig_key_type"

    # alice (GitHub token): her registered key + her GitHub signing key (read-only)
    got = c.get("/api/mbs/v1/keys", headers=W.auth(W.ALICE_TOK)).json()
    assert got["login"] == W.ALICE and got["register_cmd"] == "mbs keys register"
    src = {k["source"]: k for k in got["keys"]}
    assert src["mbs"]["can_revoke"] and src["mbs"]["title"] == "laptop"
    assert src["github"]["id"] is None and src["github"]["can_revoke"] is False
    # SSO: the key is matched by the verified exowatt e-mail recorded at registration
    assert c.get("/api/mbs/v1/keys", headers=AUTH_SSO).json()["keys"] == []
    adm = c.get("/api/mbs/v1/keys", headers=AUTH_ADMIN).json()
    assert adm["admin"] is True and [k["id"] for k in adm["keys"] if k["source"] == "mbs"] == [kid]
    # bob cannot list or revoke alice's key
    assert c.get(f"/api/mbs/v1/keys?login={W.ALICE}", headers=W.auth(W.BOB_TOK)).status_code == 403
    r = c.delete(f"/api/mbs/v1/keys/{kid}", headers=W.auth(W.BOB_TOK))
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    assert c.delete("/api/mbs/v1/keys/00000000-0000-0000-0000-000000000000", headers=AUTH_ADMIN).status_code == 404

    # the registered key signs; once revoked (by an admin, in the UI) it no longer does
    ok = c.post("/api/mbs/v1/submissions", json=W.submission_body(h), headers=W.auth(W.ALICE_TOK))
    assert ok.status_code == 201 and ok.json()["state"] == "needs_frontier"
    assert c.delete(f"/api/mbs/v1/keys/{kid}", headers=AUTH_ADMIN).status_code == 204
    r = c.post("/api/mbs/v1/submissions", json=W.submission_body(h, nonce="99" * 16), headers=W.auth(W.ALICE_TOK))
    assert r.status_code == 400 and r.json()["detail"]["error"] == "sig_unknown_key"
    revoked = next(k for k in c.get("/api/mbs/v1/keys", headers=W.auth(W.ALICE_TOK)).json()["keys"] if k["id"] == kid)
    assert revoked["revoked_at"] and revoked["can_revoke"] is False
    # the GitHub signing key still works
    r = c.post(
        "/api/mbs/v1/submissions", json=W.submission_body(h, key=gh_key, nonce="98" * 16), headers=W.auth(W.ALICE_TOK)
    )
    assert r.status_code == 201
    # revoked keys can be registered again (new row)
    assert c.post("/api/mbs/v1/keys", json={"key": line}, headers=W.auth(W.ALICE_TOK)).status_code == 201
