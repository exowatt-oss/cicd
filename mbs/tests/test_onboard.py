"""`mbs setup` / `mbs watch` against a local fake MBS server (no network, no Docker, never prompts)."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import argparse
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from mbs import client as CL
from mbs import dagutil as D
from mbs import onboard
from mbs import sign

HAVE_SSH = shutil.which("ssh-keygen") is not None
P = "/api/mbs/v1"


class Fake(BaseHTTPRequestHandler):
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

    def do_GET(self):
        s = self.state
        s.setdefault("ua", set()).add(self.headers.get("User-Agent"))
        path = self.path
        if path == P + "/version":
            return self._json(200, {"version": "1.0.0", "tooling_digest": s.get("digest", D.tooling_digest())})
        if path.startswith(P + "/keys"):
            return self._json(200, {"login": "alice", "keys": s.get("keys", [])})
        if path == P + "/repos":
            return self._json(200, [{"repo": "Exowatt-Labs/demo", "enabled": True, "base_branch": "main"}])
        if path == P + "/me/setup":
            done = {"cli": True, "key": bool(s.get("keys")), "repo": True, "submit": False, "accepted": False}
            steps = [{"id": k, "done": v} for k, v in done.items()]
            return self._json(200, {"login": "alice", "steps": steps, "done": sum(done.values()), "total": 5})
        if path.startswith(P + "/submissions?"):
            s["list"] = path
            return self._json(200, [{"id": "s1"}])
        if path.endswith("/progress"):
            if s.get("no_progress"):
                return self._json(404, {"detail": "Not Found"})
            seq = s["progress"]
            i = min(s.get("pi", 0), len(seq) - 1)
            s["pi"] = i + 1
            return self._json(200, seq[i])
        if path.startswith(P + "/submissions/"):
            s["di"] = s.get("di", 0) + 1
            return self._json(200, s["detail"] if s["di"] > 1 or not s.get("detail0") else s["detail0"])
        return self._json(404, {"detail": {"error": "nope", "message": path}})

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == P + "/keys":
            self.state.setdefault("posted", []).append(body)
            self.state["keys"] = [{"fingerprint": sign.fingerprint(body["key"])}]
            return self._json(201, {"fingerprint": sign.fingerprint(body["key"]), "login": "alice"})
        return self._json(404, {"detail": {"error": "nope", "message": self.path}})


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        Fake.state = {}
        self.srv = HTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.cl = CL.Client(url="http://127.0.0.1:%d" % self.srv.server_address[1], token="ghtok")

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.d, ignore_errors=True)


def _checks(**_kw):
    return [("python", True, "3.12", "", 2), ("docker", True, "linux/amd64", "", 2),
            ("amd64", True, "native", "", 2), ("github", True, "logged in as alice", "gh auth login", 2)]


@unittest.skipUnless(HAVE_SSH, "ssh-keygen missing")
class Setup(Base):
    def run_setup(self, **kw):
        out = io.StringIO()
        with mock.patch("mbs.doctor.checks", _checks), \
                mock.patch.object(sign, "gh_token", lambda *a, **k: "ghtok"), \
                mock.patch.object(sign, "gh_login", lambda *a, **k: "alice"), \
                mock.patch.object(onboard, "_git_repo", lambda: (self.d, "Exowatt-Labs/demo")), \
                mock.patch.object(onboard, "_pr_here", lambda: (7, ["mbs"])):
            rc = onboard.setup(client=self.cl, out=out, update=False, key=os.path.join(self.d, "ssh", "id_ed25519"),
                               **kw)
        return rc, out.getvalue()

    def test_creates_key_registers_once_and_is_idempotent(self):
        os.makedirs(os.path.join(self.d, ".mbs"))
        open(os.path.join(self.d, ".mbs", "pipeline.json"), "w").close()
        rc, out = self.run_setup()
        self.assertEqual(rc, 0, out)
        self.assertTrue(os.path.exists(os.path.join(self.d, "ssh", "id_ed25519.pub")))
        self.assertIn("created", out)
        self.assertIn("registered SHA256:", out)
        self.assertIn("Get started (", out)
        self.assertIn("mbs setup: ready", out)
        self.assertEqual(len(Fake.state["posted"]), 1)
        self.assertEqual(Fake.state["ua"], {"mbs/%s" % onboard.__version__})  # the CLI identifies itself
        rc, out = self.run_setup()
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(Fake.state["posted"]), 1)  # already registered: nothing posted
        self.assertNotIn("created", out)

    def test_reports_what_to_fix(self):
        Fake.state["digest"] = "00" * 32
        rc, out = self.run_setup(generate=False)
        self.assertEqual(rc, 2, out)
        self.assertIn("mbs self-update", out)
        self.assertIn("ssh-keygen -t ed25519", out)  # no key and --no-keygen: the fix, not a new key
        self.assertIn(".mbs/pipeline.json", out)
        self.assertIn("fix the items above", out)

    def test_unreachable_server(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.srv = HTTPServer(("127.0.0.1", 0), Fake)  # tearDown target; this test's client points at the old port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        rc, out = self.run_setup()
        self.assertEqual(rc, 3, out)
        self.assertIn("cicd unreachable", out)


def _args(**kw):
    d = {"id": "s1", "pr": None, "interval": 0, "timeout": 60, "once": False}
    d.update(kw)
    return argparse.Namespace(**d)


def _stage(states):
    ids = ["t0a", "t1", "t0b", "upload", "t2", "ledger"]
    return [{"id": i, "state": st, "ms": 100.0 if st == "done" else None} for i, st in zip(ids, states)]


class Watch(Base):
    def test_follows_to_the_verdict(self):
        live = {"state": "verifying", "terminal": False, "elapsed_ms": 70_000,
                "stages": _stage(["done"] * 4 + ["active", "pending"]),
                "t2": {"total": 14, "done": None, "job": "running", "attempt": 1, "elapsed_ms": 30_000,
                       "est_ms": 270_000, "pipeline": {"number": 431, "url": "https://ci/431"}}}
        Fake.state.update(
            progress=[live, live, dict(live, state="accepted", terminal=True, stages=_stage(["done"] * 6),
                                       t2=dict(live["t2"], done=14, ok=14, failed=0))],
            detail={"id": "s1", "repo": "Exowatt-Labs/demo", "pr": 7, "head": "aa" * 20, "state": "accepted"})
        out = io.StringIO()
        rc = onboard.watch(_args(), client=self.cl, out=out, sleep=lambda s: None)
        text = out.getvalue()
        self.assertEqual(rc, 0, text)
        self.assertIn("/mbs/submissions/s1", text)
        self.assertEqual(text.count("VERIFYING"), 1)  # not a tty: a line only when something changed
        self.assertIn("T2 30.0 s / ≈4m30s", text)
        self.assertIn("running · https://ci/431", text)
        self.assertIn("14 reproduced", text)
        self.assertIn("ACCEPTED", text)

    def test_reject_prints_the_fix(self):
        done = {"state": "rejected", "terminal": True, "stages": _stage(["done", "failed"] + ["skipped"] * 4)}
        Fake.state.update(progress=[done], detail={
            "id": "s1", "repo": "Exowatt-Labs/demo", "pr": 7, "head": "aa" * 20, "state": "rejected",
            "reject": {"tier": "T1", "code": "ledger_conflict", "message": "node x", "title": "Output conflicts",
                       "fix": "Record clean and resubmit.", "cmd": "mbs run --clean && mbs submit --pr 7"}})
        out = io.StringIO()
        rc = onboard.watch(_args(), client=self.cl, out=out, sleep=lambda s: None)
        text = out.getvalue()
        self.assertEqual(rc, 1, text)
        self.assertIn("fix: Record clean and resubmit.", text)
        self.assertIn("run: mbs run --clean && mbs submit --pr 7", text)

    def test_old_server_and_resolve_by_signer(self):
        Fake.state.update(no_progress=True, detail0={"id": "s1", "state": "verifying"},
                          detail={"id": "s1", "repo": "r", "head": "aa" * 20, "state": "error"})
        out = io.StringIO()
        with mock.patch.object(sign, "gh_login", lambda *a, **k: "alice"), \
                mock.patch("mbs.common.git", side_effect=OSError("not a repo")):
            rc = onboard.watch(_args(id=None, once=True), client=self.cl, out=out, sleep=lambda s: None)
        self.assertIn("signer=alice", Fake.state["list"])
        self.assertEqual(rc, 0, out.getvalue())  # --once on a live submission: just the snapshot


if __name__ == "__main__":
    unittest.main()
