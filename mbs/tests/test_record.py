"""Recorder host side: docker invocation, source sync, DAG/token building (golden on the PoC's recorded nodes)."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import pocdata as P
from mbs import common as C
from mbs import dagutil as D
from mbs import record as R
from mbs import t0 as T0
from mbs import token as T
from mbs import wire


class DockerArgv(unittest.TestCase):
    def test_shape(self):
        a = R.docker_argv("rust@sha256:" + "a" * 64, "Exowatt-Labs/bingo", "/h/src", "/h/run", "/h/cas", "/h/mbs.pyz",
                          name="mbs-run-x")
        s = " ".join(a)
        self.assertEqual(a[:3], ["docker", "run", "--rm"])
        self.assertIn("--platform linux/amd64", s)
        for v in ("/h/src:/mbs/src:ro", "mbs-target-Exowatt-Labs__bingo:/mbs/target", "mbs-cargo:/mbs/cargo",
                  "mbs-tools:/mbs/tools", "/h/cas:/mbs/cas", "/h/run:/mbs/run", "/h/mbs.pyz:/mbs/mbs.pyz:ro"):
            self.assertIn(v, a)
        self.assertEqual(a[-5:], ["rust@sha256:" + "a" * 64, "python3", "/mbs/mbs.pyz", "record",
                                  "/mbs/run/record-config.json"])
        self.assertTrue(a[a.index("--name") + 1].startswith("mbs-"))
        self.assertNotIn("--ulimit", a)
        q = R.docker_argv("img", "o/r", "/s", "/r", "/c", "/p", emulated=True)
        self.assertEqual(q[q.index("--ulimit") + 1], "stack=-1:-1")
        self.assertNotIn("-it", a)
        self.assertNotIn("-t", a)


class SyncTree(unittest.TestCase):
    def test_mtimes_preserved(self):
        d = tempfile.mkdtemp()
        try:
            repo, dest = os.path.join(d, "r"), os.path.join(d, "dest")
            env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                       GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
            run = lambda *a: subprocess.run(a, cwd=repo, env=env, check=True, capture_output=True, timeout=60)  # noqa
            os.makedirs(repo)
            run("git", "init", "-q")
            for n, t in (("a.txt", "a"), ("b.txt", "b"), ("c.txt", "c")):
                with open(os.path.join(repo, n), "w") as f:
                    f.write(t)
            run("git", "add", "-A")
            run("git", "commit", "-qm", "1")
            self.assertEqual(R.sync_tree(repo, "HEAD", dest), 3)
            old = os.stat(os.path.join(dest, "a.txt")).st_mtime_ns
            time.sleep(0.02)
            with open(os.path.join(repo, "b.txt"), "w") as f:
                f.write("B")
            os.unlink(os.path.join(repo, "c.txt"))
            run("git", "commit", "-qam", "2")
            self.assertEqual(R.sync_tree(repo, "HEAD", dest), 2)
            self.assertEqual(os.stat(os.path.join(dest, "a.txt")).st_mtime_ns, old)
            self.assertFalse(os.path.exists(os.path.join(dest, "c.txt")))
            with open(os.path.join(dest, "b.txt")) as f:
                self.assertEqual(f.read(), "B")
        finally:
            shutil.rmtree(d, ignore_errors=True)


class Pyz(unittest.TestCase):
    def test_build_and_run(self):
        d = tempfile.mkdtemp()
        try:
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            out = R.build_pyz(os.path.join(here, "src", "mbs"), os.path.join(d, "mbs.pyz"))
            with open(out, "rb") as f:
                b1 = f.read()
            R.build_pyz(os.path.join(here, "src", "mbs"), out)
            with open(out, "rb") as f:
                self.assertEqual(b1, f.read())          # deterministic
            p = subprocess.run([sys.executable, out, "version"], capture_output=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn(b"mbs 1.0.0", p.stdout)
            p = subprocess.run([sys.executable, out, "keys"], capture_output=True, timeout=60)
            self.assertEqual(p.returncode, 2)
        finally:
            shutil.rmtree(d, ignore_errors=True)


def raw_from_poc(nodes):
    """What `mbs record` would have written for the PoC recording (records + checks + digests)."""
    recs, checks = [], {}
    for n in nodes:
        if n["kind"] in D.CARGO_KINDS:
            r = {k: n[k] for k in ("kind", "cmd", "cmd_hash", "status")}
            if n["kind"] == "build-run":
                r.update(out_dir=n["out_dir"], files=n["files"], stdout=n["stdout"])
            else:
                r.update({k: n[k] for k in ("crate", "outputs", "depinfo", "depinfo_path", "depinfo_files",
                                            "env_deps", "build_script_compile")})
            r["secs"] = n.get("secs_local")
            recs.append(r)
        elif n["kind"] in D.CHECK_KINDS:
            checks[n["name"]] = [n["status"], n.get("summary", ""), n.get("secs_local", 0)]
    plan = [n for n in nodes if n["kind"] == "plan"][0]
    verus = [n for n in nodes if n["kind"] == "verus"][0]
    ht = [n["hosttools"] for n in nodes if n.get("hosttools")][0]
    return {"records": recs, "checks": checks, "stage_status": {"clippy": 0, "build": 0, "release": 0},
            "digests": {"toolchain_id": plan["toolchain"], "host_toolchain": "ab" * 32, "hosttools": ht,
                        "verus": verus["extra"]["verus"]}, "errors": [], "timings": {}}


@unittest.skipUnless(P.available("exp-b"), "PoC data not present")
class BuildDagGolden(unittest.TestCase):
    def test_reproduces_poc_dag(self):
        tok, nodes = P.load_run("exp-b")
        tmpl = P.v1_template(nodes, tok)
        tree = P.head_tree(tok)
        t = time.time()
        built, errors = R.build_dag(raw_from_poc(nodes), tmpl, P.template_blob(), tree)
        secs = time.time() - t
        self.assertEqual(errors, [])
        self.assertEqual(len(built), 1177)
        self.assertEqual(sorted(D.pairs_of(built)), sorted(D.pairs_of(nodes)))
        self.assertEqual(D.dag_root(built), D.dag_root(nodes))
        self.assertLess(secs, 30)
        raw = raw_from_poc(nodes)
        rel = R.release_of(tmpl, built, None)
        self.assertEqual((rel["sha256"], rel["node"]), (tok["release"]["sha256"], tok["release"]["node"]))
        tk = R.make_token(slug="Exowatt-Labs/bingo", pr=57, ref=None, head=tok["head"], tree_id=tok["tree"],
                          base_ref="main", base_commit=tok["base_commit"], template=tmpl,
                          template_blob=P.template_blob(), digests=dict(raw["digests"],
                                                                         host_toolchain=tmpl["toolchain"]
                                                                         ["host_toolchain"]),
                          nodes=built, release=dict(rel, size=1), signer="astherath")
        rawtok = T.build_token(tk)
        self.assertLessEqual(len(rawtok), 1536)
        T0.check_token_static(T.parse_token(rawtok), tmpl, D.pairs_of(built))
        T0.t0b(tk, tmpl, P.template_blob(), tree, built)
        d = tempfile.mkdtemp()
        try:
            R.write_run(d, rawtok, built, {"x": 1})
            with open(os.path.join(d, "nodes.bin"), "rb") as f:
                self.assertEqual(wire.dag_root(wire.unpack_nodes(f.read())), tk["dag_root"])
            with open(os.path.join(d, "frontier-all.json.gz"), "rb") as f:
                self.assertEqual(len(wire.unpack_frontier(f.read())), 1177)
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_failing_stage_marks_plan(self):
        tok, nodes = P.load_run("exp-b")
        tmpl = P.v1_template(nodes, tok)
        raw = raw_from_poc(nodes)
        raw["stage_status"]["clippy"] = 101
        built, _ = R.build_dag(raw, tmpl, P.template_blob(), P.head_tree(tok))
        self.assertEqual([n["status"] for n in built if n["kind"] == "plan"], [1])


class DigestsCLI(unittest.TestCase):
    def test_cas_roundtrip(self):
        d = tempfile.mkdtemp()
        try:
            cas = C.CAS(d)
            h = cas.put_bytes(b"x" * 10)
            self.assertEqual(cas.get_bytes(h), b"x" * 10)
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
