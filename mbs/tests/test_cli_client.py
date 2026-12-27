"""doctor / sign / client against a local fake MBS server (no network, no Docker)."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import base64
import gzip
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from mbs import client as CL
from mbs import common as C
from mbs import dagutil as D
from mbs import doctor
from mbs import record as R
from mbs import sign
from mbs import token as T
from mbs import wire

import synth

HAVE_SSH = shutil.which("ssh-keygen") is not None


class Doctor(unittest.TestCase):
    def test_binfmt(self):
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "qemu-x86_64")
            self.assertEqual(doctor.binfmt_state(p), "missing")
            e = doctor.emulation("Linux", "aarch64", p)
            self.assertFalse(e["ok"])
            self.assertIn("tonistiigi/binfmt --install amd64", e["fix"])
            with open(p, "w") as f:
                f.write("enabled\ninterpreter /usr/bin/qemu-x86_64\n")
            self.assertTrue(doctor.emulation("Linux", "aarch64", p)["ok"])
            with open(p, "w") as f:
                f.write("disabled\n")
            self.assertFalse(doctor.emulation("Linux", "aarch64", p)["ok"])
        finally:
            shutil.rmtree(d, ignore_errors=True)
        self.assertEqual(doctor.emulation("Linux", "x86_64")["mode"], "native")
        self.assertIn("Rosetta", doctor.emulation("Darwin", "arm64")["mode"])
        self.assertFalse(doctor.emulation("Windows", "AMD64")["ok"] is False)  # amd64 machine = native


@unittest.skipUnless(HAVE_SSH, "ssh-keygen missing")
class Sign(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.key = os.path.join(self.d, "k")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "t", "-f", self.key], check=True,
                       timeout=30, stdin=subprocess.DEVNULL)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_sign_verify(self):
        p = os.path.join(self.d, "token.json")
        with open(p, "wb") as f:
            f.write(b'{"v":"mbs/1"}')
        sig = sign.sign_file(p, self.key)
        self.assertIn("BEGIN SSH SIGNATURE", sig)
        pub = sign.public_key(self.key)
        self.assertTrue(sign.verify_file(p, p + ".sig", pub))
        with open(p, "wb") as f:
            f.write(b'{"v":"mbs/2"}')
        self.assertFalse(sign.verify_file(p, p + ".sig", pub))
        out = subprocess.run(["ssh-keygen", "-lf", self.key + ".pub"], capture_output=True, timeout=30).stdout.decode()
        self.assertEqual(out.split()[1], sign.fingerprint(pub))
        self.assertEqual(sign.key_type_ok("sk-ssh-ed25519@openssh.com AAAA")[0], False)


class FakeMBS(BaseHTTPRequestHandler):
    state = {}

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n)

    def do_GET(self):
        s = self.state
        if self.path == "/api/mbs/v1/version":
            return self._json(200, {"version": "1.0.0", "protocol": "mbs/1", "tooling_digest": D.tooling_digest()})
        if self.path.startswith("/api/mbs/v1/submissions/"):
            s["polls"] = s.get("polls", 0) + 1
            st = "verifying" if s["polls"] < 2 else "accepted"
            return self._json(200, {"id": "s1", "repo": "Exowatt-Labs/demo", "pr": 7, "head": "aa" * 20, "state": st,
                                    "tiers": {"t0a_ms": 3, "t1_ms": 1, "t0b_ms": 5, "t2_wall_ms": 1500},
                                    "nodes": 7, "hits": 5, "frontier": 2})
        return self._json(404, {"detail": {"error": "nope", "message": self.path}})

    def do_POST(self):
        s = self.state
        b = json.loads(self._body() or b"{}")
        if self.path == "/api/mbs/v1/submissions":
            assert self.headers["Authorization"] == "Bearer ghtok"
            tok = T.parse_token(base64.b64decode(b["token_b64"]))
            pairs = wire.unpack_nodes(base64.b64decode(b["nodes_bin_b64"]))
            assert wire.dag_root(pairs) == tok["dag_root"]
            s["token"], s["sig"] = tok, b["sig"]
            return self._json(201, {"id": "s1", "state": "needs_frontier", "hits": len(pairs) - 2,
                                    "frontier_keys": [k for k, _ in pairs[:2]]})
        if self.path == "/api/mbs/v1/submissions/s1/seal":
            return self._json(200, {"state": "verifying", "job": "j1"})
        return self._json(404, {"detail": {"error": "nope", "message": self.path}})

    def do_PUT(self):
        s = self.state
        body = self._body()
        if self.path == "/api/mbs/v1/submissions/s1/frontier":
            nodes = wire.unpack_frontier(body)
            s["frontier"] = nodes
            need = sorted({b for n in nodes for b in D.node_blobs(n)})
            port = self.server.server_address[1]
            return self._json(200, {"state": "needs_blobs", "missing": [
                {"sha256": h, "url": "http://127.0.0.1:%d/s3/cas/%s?X-Amz-Signature=x" % (port, h)} for h in need]})
        if self.path.startswith("/s3/cas/"):
            h = self.path.split("/")[3].split("?")[0]
            raw = gzip.decompress(body)
            assert C.sha256_bytes(raw) == h
            s.setdefault("blobs", []).append(h)
            self.send_response(200)
            self.send_header("ETag", '"e"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        return self._json(404, {"detail": {"error": "nope", "message": self.path}})


@unittest.skipUnless(HAVE_SSH, "ssh-keygen missing")
class ClientFlow(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.key = os.path.join(self.d, "k")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "t", "-f", self.key], check=True,
                       timeout=30, stdin=subprocess.DEVNULL)
        FakeMBS.state = {}
        self.srv = HTTPServer(("127.0.0.1", 0), FakeMBS)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.old_cache = R.CACHE
        R.CACHE = os.path.join(self.d, "cache")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        R.CACHE = self.old_cache
        shutil.rmtree(self.d, ignore_errors=True)

    def test_submit_wait(self):
        tmpl, tree, nodes, tok = synth.build()
        cas = C.CAS(os.path.join(R.CACHE, "cas"))
        for n in nodes:   # the outputs the recorder would have put in the local CAS
            for p, h in (n.get("outputs") or {}).items():
                data = b"rlib-bytes" if "libdemo" in p else b"elf-bytes"
                self.assertEqual(cas.put_bytes(data), h)
        run_dir = os.path.join(self.d, "run")
        os.makedirs(run_dir)
        pending = dict(tok, pr=None)
        R.write_run(run_dir, b"", nodes, {"pending_token": pending})
        out = io.StringIO()
        cl = CL.Client(url="http://127.0.0.1:%d" % self.srv.server_address[1], token="ghtok")
        rc = CL.submit(run_dir, pr=7, wait=True, timeout=60, client=cl, out=out, key=self.key)
        self.assertEqual(rc, 0, out.getvalue())
        st = FakeMBS.state
        self.assertEqual(st["token"]["pr"], 7)
        self.assertEqual(len(st["frontier"]), 2)
        self.assertTrue(sign.verify_file(os.path.join(run_dir, "token.json"), os.path.join(run_dir, "token.json.sig"),
                                         sign.public_key(self.key)))
        self.assertIn("ACCEPTED", out.getvalue())
        self.assertEqual(sorted(st.get("blobs", [])),
                         sorted({b for n in st["frontier"] for b in D.node_blobs(n)}))

    def test_outdated_client(self):
        class Old(FakeMBS):
            def do_GET(self):
                return self._json(200, {"tooling_digest": "00" * 32})
        srv = HTTPServer(("127.0.0.1", 0), Old)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            cl = CL.Client(url="http://127.0.0.1:%d" % srv.server_address[1], token="t")
            with self.assertRaises(CL.ApiError) as cm:
                CL.submit(self.d, pr=1, client=cl, out=io.StringIO(), key=self.key)
            self.assertEqual((cm.exception.code, cm.exception.exit_code), ("client_outdated", 2))
        finally:
            srv.shutdown()
            srv.server_close()

    def test_unreachable(self):
        cl = CL.Client(url="http://127.0.0.1:9", token="t", timeout=5)
        with self.assertRaises(CL.ApiError) as cm:
            cl.get("/version", auth=False)
        self.assertEqual(cm.exception.exit_code, 3)



class FakeRepos(BaseHTTPRequestHandler):
    """GET/PUT /repos the way cicd answers them; only `admin-tok` may change a repo."""
    repos = {}
    puts = []

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/api/mbs/v1/repos":
            return self._json(200, list(self.repos.values()))
        return self._json(404, {"detail": {"error": "nope", "message": self.path}})

    def do_PUT(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n))
        repo = self.path[len("/api/mbs/v1/repos/"):]
        if self.headers["Authorization"] != "Bearer admin-tok":
            return self._json(403, {"detail": {"error": "needs_admin", "message": "github:bob may list MBS repos"}})
        FakeRepos.puts.append((repo, body))
        row = dict(body, repo=repo, has_template=repo.endswith("/bingo"), updated_by="github:alice",
                   updated_at=None, stats={"submissions_30d": 0, "accepted_30d": 0})
        FakeRepos.repos[repo] = row
        return self._json(200, row)


class RepoCmd(unittest.TestCase):
    def setUp(self):
        FakeRepos.repos = {"Exowatt-Labs/bingo": {
            "repo": "Exowatt-Labs/bingo", "enabled": True, "base_branch": "main", "artifact_deploy": True,
            "has_template": True, "updated_by": "farce@exowatt.com", "updated_at": None,
            "stats": {"submissions_30d": 14, "accepted_30d": 4}}}
        FakeRepos.puts = []
        self.srv = HTTPServer(("127.0.0.1", 0), FakeRepos)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.env = {k: os.environ.get(k) for k in ("MBS_URL", "GH_TOKEN")}
        os.environ["MBS_URL"] = "http://127.0.0.1:%d" % self.srv.server_address[1]
        self.tok = "admin-tok"
        self.old_gh = sign.gh_token
        sign.gh_token = lambda: self.tok

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        sign.gh_token = self.old_gh
        for k, v in self.env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def run_cli(self, *argv):
        from contextlib import redirect_stderr, redirect_stdout
        from mbs import cli
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_list(self):
        rc, out, _ = self.run_cli("repo", "list")
        self.assertEqual(rc, 0)
        self.assertIn("Exowatt-Labs/bingo", out)
        self.assertIn("enabled", out)
        rc, out, _ = self.run_cli("repo", "list", "--json")
        self.assertEqual(json.loads(out)[0]["repo"], "Exowatt-Labs/bingo")

    def test_enable_new_repo_defaults_and_template_note(self):
        rc, out, err = self.run_cli("repo", "enable", "Exowatt-Labs/hypergoose")
        self.assertEqual(rc, 0, err)
        self.assertEqual(FakeRepos.puts, [("Exowatt-Labs/hypergoose",
                                           {"enabled": True, "base_branch": "main", "artifact_deploy": False})])
        self.assertIn("opted in", out)
        self.assertIn("no .mbs/pipeline.json yet", out)

    def test_disable_keeps_base_and_artifact_deploy(self):
        rc, out, err = self.run_cli("repo", "disable", "Exowatt-Labs/bingo")
        self.assertEqual(rc, 0, err)
        self.assertEqual(FakeRepos.puts, [("Exowatt-Labs/bingo",
                                           {"enabled": False, "base_branch": "main", "artifact_deploy": True})])
        self.assertIn("opted out", out)

    def test_disable_unknown_repo_is_a_no_op(self):
        rc, out, _ = self.run_cli("repo", "disable", "Exowatt-Labs/nothing")
        self.assertEqual((rc, FakeRepos.puts), (0, []))
        self.assertIn("not opted in", out)

    def test_flags(self):
        rc, _, err = self.run_cli("repo", "enable", "Exowatt-Labs/x", "--base", "develop", "--artifact-deploy")
        self.assertEqual(rc, 0, err)
        self.assertEqual(FakeRepos.puts[-1][1], {"enabled": True, "base_branch": "develop", "artifact_deploy": True})

    def test_non_admin_is_refused_with_exit_2(self):
        self.tok = "bob-tok"
        rc, _, err = self.run_cli("repo", "enable", "Exowatt-Labs/hypergoose")
        self.assertEqual(rc, 2)
        self.assertIn("needs_admin", err)
        self.assertEqual(FakeRepos.puts, [])

    def test_bad_slug_is_usage(self):
        rc, _, err = self.run_cli("repo", "enable", "hypergoose")
        self.assertEqual(rc, 2)
        self.assertIn("OWNER/NAME", err)


if __name__ == "__main__":
    unittest.main()
