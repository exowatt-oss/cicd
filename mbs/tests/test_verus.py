"""Verus check nodes (CI-safe, no Verus/toolchain needed): the pinned zip's delivery and unpacking, the deterministic
output summary, and T2 replay of a recorded verus node (bit-exact, and a tampered output is t2_mismatch)."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import base64
import copy
import io
import json
import os
import shutil
import stat
import tempfile
import unittest
import zipfile

from mbs import common as C
from mbs import dagutil as D
from mbs import execnode as EX
from mbs import record as R
from mbs import t0 as T0

import synth

LOG = """note: automatically chose triggers for this expression:
   --> crates/bingo-core/src/search.rs:41:13
    |
41  |             forall|i: int| 0 <= i < s.len() ==> f(s[i])
    |             ^^^^^^
warning: unused variable: `x`
  --> crates/bingo-core/src/lib.rs:3:9
error: assertion failed
   --> crates/bingo-core/src/rank.rs:88:5
error: assertion failed
   --> crates/bingo-core/src/rank.rs:12:5
verification results:: 711 verified, 2 errors (12.04s)
"""


def verus_zip(files=None, top=EX.VERUS_TOP):
    files = files if files is not None else {"verus": (b"#!/bin/sh\necho verus\n", 0o755), "z3": (b"z3", 0o755),
                                             "vstd.vir": (b"vir", 0o600), "libvstd.rlib": (b"rlib", 0o644)}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo(top + "/"), b"")
        for name, (data, mode) in sorted(files.items()):
            zi = zipfile.ZipInfo(name if name.startswith(("/", "..")) or "/" in name else top + "/" + name)
            zi.external_attr = (stat.S_IFREG | mode) << 16
            z.writestr(zi, data)
    return buf.getvalue()


def template_for(data, **kw):
    return {"verus": dict({"version": "0.2026.10.23.32dede6", "asset_sha256": C.sha256_bytes(data)}, **kw)}


class SummaryTest(unittest.TestCase):
    def test_summary_keeps_the_verdict_and_sorted_diagnostics_without_timings(self):
        s = EX.verus_summary(LOG)
        self.assertEqual(s.splitlines(), ["verification results:: 711 verified, 2 errors",
                                          "error: assertion failed", "warning: unused variable: `x`"])
        # notes, source excerpts, diagnostic order (--num-threads) and timings do not matter
        shuffled = "\n".join(reversed(LOG.splitlines())).replace("(12.04s)", "(3.1s)")
        self.assertEqual(EX.verus_summary(shuffled + "\nnote: other trigger\n"), s)
        self.assertEqual(EX.summarize("verus", "verification results:: 713 verified, 0 errors\n"),
                         "verification results:: 713 verified, 0 errors")

    def test_a_different_verdict_is_a_different_summary(self):
        self.assertNotEqual(EX.verus_summary(LOG), EX.verus_summary(LOG.replace("711 verified", "712 verified")))
        self.assertEqual(EX.verus_summary("error: could not compile\n"), "error: could not compile")


class ZipTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mbs-verus-")
        self.data = verus_zip()
        self.tmpl = template_for(self.data, url="https://cicd.test/api/mbs/v1/artifacts/blob/x")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_sources_in_order_local_cas_then_blob_then_url(self):
        sha = self.tmpl["verus"]["asset_sha256"]
        cas = os.path.join(self.d, "cas")
        seen = []

        def fetch(url, **kw):
            seen.append(url)
            return self.data
        self.assertEqual(EX.verus_zip(self.tmpl, fetch=fetch, cas=cas), self.data)
        self.assertEqual(seen, ["https://cicd.test/api/mbs/v1/artifacts/blob/x"])
        self.assertEqual(EX.verus_zip(self.tmpl, fetch=fetch, blob=lambda s: self.data, cas=cas), self.data)
        self.assertEqual(len(seen), 1)                                   # the plan's CAS blob first
        C.CAS(cas).put_bytes(self.data)
        self.assertEqual(EX.verus_zip(self.tmpl, fetch=None, blob=None, cas=cas), self.data)
        self.assertEqual(len(seen), 1)                                   # then the local CAS
        self.assertTrue(sha)

    def test_wrong_bytes_everywhere_is_toolchain_drift(self):
        def bad_blob(s):
            raise ValueError("blob_hash: nope")
        with self.assertRaises(RuntimeError) as cm:
            EX.verus_zip(self.tmpl, fetch=lambda url, **kw: self.data + b"x", blob=bad_blob, cas=None)
        self.assertTrue(str(cm.exception).startswith("toolchain_drift:"))
        with self.assertRaises(RuntimeError):
            EX.verus_zip({"verus": {"version": "v"}}, fetch=lambda url, **kw: self.data, cas=None)

    def test_unpack_is_readable_by_the_jailed_uid_and_cached(self):
        dst = EX.ensure_verus(self.tmpl, os.path.join(self.d, "tools"), fetch=lambda url, **kw: self.data, cas=None)
        self.assertTrue(dst.endswith("/" + EX.VERUS_TOP))
        self.assertIn(self.tmpl["verus"]["asset_sha256"][:16], dst)
        mode = lambda f: stat.S_IMODE(os.stat(os.path.join(dst, f)).st_mode)  # noqa: E731
        self.assertEqual((mode("verus"), mode("vstd.vir"), mode("libvstd.rlib")), (0o755, 0o644, 0o644))
        self.assertEqual(EX.ensure_verus(self.tmpl, os.path.join(self.d, "tools"), fetch=None, cas=None), dst)

    def test_members_outside_the_top_directory_are_refused(self):
        for files in ({"../evil": (b"x", 0o755)}, {"other/verus": (b"x", 0o755)}):
            data = verus_zip(files)
            with self.assertRaises(RuntimeError):
                EX.unpack_verus(data, os.path.join(self.d, "u", "verus-x86-linux"))
        with self.assertRaises(RuntimeError):   # no verus binary
            EX.unpack_verus(verus_zip({"z3": (b"z", 0o755)}), os.path.join(self.d, "u2", "verus-x86-linux"))


class StageTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mbs-stage-")
        self.data = verus_zip()
        self.mirror = "https://github.com/Exowatt-Labs/bingo/releases/download/verus-dist/0.2026.10.23.32dede6/v.zip"
        self.tmpl = dict(template_for(self.data, url="https://cicd.test/blob", mirror=self.mirror),
                         checks=[{"kind": "verus"}])

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_internal_url_first_then_the_release_asset_with_a_token(self):
        cas = os.path.join(self.d, "cas")

        def down(url, **kw):
            raise OSError("no route")
        p = R.stage_verus(self.tmpl, cas, fetch=lambda url, **kw: self.data)
        self.assertEqual(p, C.CAS(cas).path(self.tmpl["verus"]["asset_sha256"]))
        os.unlink(p)
        seen = []

        def gh(url, accept):
            seen.append(url)
            if url.endswith("/releases/tags/verus-dist%2F0.2026.10.23.32dede6"):
                return json.dumps({"assets": [{"name": "v.zip", "id": 7}]}).encode()
            self.assertEqual(accept, "application/octet-stream")
            return self.data
        orig = R.github_release_asset
        R.github_release_asset = lambda url, token: orig(url, token, fetch=gh)
        try:
            self.assertTrue(R.stage_verus(self.tmpl, cas, fetch=down, token_fn=lambda: "t"))
        finally:
            R.github_release_asset = orig
        self.assertEqual(seen[-1], "https://api.github.com/repos/Exowatt-Labs/bingo/releases/assets/7")
        # already staged: no network
        self.assertTrue(R.stage_verus(self.tmpl, cas, fetch=None, token_fn=None))

    def test_a_corrupt_cas_entry_is_replaced_and_upstream_is_tried_without_url(self):
        cas = os.path.join(self.d, "cas")
        sha = self.tmpl["verus"]["asset_sha256"]
        p = C.CAS(cas).path(sha)
        os.makedirs(os.path.dirname(p))
        with open(p, "wb") as f:
            f.write(b"corrupt")
        seen = []

        def fetch(url, **kw):
            seen.append(url)
            return self.data
        tmpl = dict(self.tmpl, verus=dict(self.tmpl["verus"], url=None, mirror=None))
        self.assertEqual(R.stage_verus(tmpl, cas, fetch=fetch), p)
        self.assertEqual(seen, [EX.VERUS_URL.format(v="0.2026.10.23.32dede6")])
        self.assertEqual(C.sha256_file(p), sha)

    def test_no_source_is_a_clear_error_and_no_verus_check_needs_nothing(self):
        def down(url, **kw):
            raise OSError("no route")
        with self.assertRaises(R.RunError) as cm:
            R.stage_verus(dict(self.tmpl, verus=dict(self.tmpl["verus"], mirror=None)), os.path.join(self.d, "c"),
                          fetch=down)
        self.assertEqual(cm.exception.code, "toolchain_drift")
        self.assertIsNone(R.stage_verus(dict(self.tmpl, checks=[]), os.path.join(self.d, "c"), fetch=down))


class ToolBlobsTest(unittest.TestCase):
    def test_only_verus_nodes_need_the_zip(self):
        t = synth.TEMPLATE
        self.assertEqual(D.tool_blobs({"kind": "verus"}, t), [t["verus"]["asset_sha256"]])
        self.assertEqual(D.tool_blobs({"kind": "fmt"}, t), [])
        self.assertEqual(D.tool_blobs({"kind": "verus"}, {}), [])

    def test_t0b_asks_for_the_zip_only_when_a_verus_node_is_in_the_frontier(self):
        tmpl, tree, nodes, tok = synth.build()
        v = [n for n in nodes if n["kind"] == "verus"][0]
        r = T0.t0b(tok, tmpl, "ee" * 20, tree, nodes, frontier={v["key"]})
        self.assertEqual(r["blobs_needed"], [tmpl["verus"]["asset_sha256"]])


class ReplayTest(unittest.TestCase):
    """node_exec on a recorded verus node with a fake jail: same verdict -> ok; tampered output -> t2_mismatch."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mbs-replay-")
        self.data = verus_zip()
        tmpl, tree, nodes, tok = synth.build()
        self.tmpl = copy.deepcopy(tmpl)
        self.tmpl["verus"]["asset_sha256"] = C.sha256_bytes(self.data)
        self.node = [n for n in nodes if n["kind"] == "verus"][0]
        self.node = dict(self.node, status=0, summary="verification results:: 713 verified, 0 errors")
        self.node["output"] = D.node_output(self.node)
        self.orig = (EX.Prep.check_toolchain, EX.Prep.materialize)
        test = self

        def check_toolchain(prep, need_verus=False, verus_dir=None):
            test.vdir = verus_dir
            test.assertTrue(need_verus and os.path.isfile(os.path.join(verus_dir, "verus")))
        EX.Prep.check_toolchain = check_toolchain
        EX.Prep.materialize = lambda prep: None

    def tearDown(self):
        EX.Prep.check_toolchain, EX.Prep.materialize = self.orig
        shutil.rmtree(self.d, ignore_errors=True)

    def run_node(self, node, text, code=0):
        sha = self.tmpl["verus"]["asset_sha256"]
        spec = {"template": self.tmpl, "node": node, "blobs": {sha: "https://s3.test/cas/" + sha},
                "source": {"url": "https://s3.test/src"}, "crates": []}
        roots = {k: os.path.join(self.d, k) for k in ("src", "target", "cargo_home", "cache", "toolchain")}
        argvs = []

        def runner(argv, cwd, env, timeout, merge=False):
            argvs.append((argv, cwd, env))
            return code, text.encode(), b""

        def fetch(url, **kw):
            self.assertTrue(url.startswith("https://s3.test/cas/"))
            return self.data
        line = EX.node_exec(spec, runner=runner, fetch=fetch, roots=roots, verus_tools=os.path.join(self.d, "tools"))
        return line, argvs

    def test_same_verdict_replays_bit_exactly(self):
        line, argvs = self.run_node(self.node, LOG.replace("711 verified, 2 errors (12.04s)", "713 verified, 0 errors")
                                    .replace("error: assertion failed\n", "").replace("warning: unused variable: `x`\n",
                                                                                     ""))
        self.assertTrue(line["ok"], base64.b64decode(line["tail_b64"]))
        self.assertEqual(line["output"], self.node["output"])
        self.assertEqual(argvs[0][0][0], os.path.join(self.vdir, "verus"))
        self.assertEqual(argvs[0][2]["LC_ALL"], "C")

    def test_tampered_output_is_a_mismatch(self):
        bad = dict(self.node, output="00" * 32)
        line, _ = self.run_node(bad, "verification results:: 713 verified, 0 errors\n")
        self.assertEqual((line["ok"], line["err"]), (False, "t2_mismatch"))
        line, _ = self.run_node(self.node, "verification results:: 712 verified, 1 errors\n", code=1)
        self.assertEqual((line["ok"], line["err"]), (False, "t2_mismatch"))


if __name__ == "__main__":
    unittest.main()
