"""T0 on the synthetic workspace (CI-safe): honest DAG passes; tampering maps to §19 codes."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import copy
import unittest

from mbs import dagutil as D
from mbs import t0 as T0
from mbs.common import sha256_bytes

import synth


class T0Tests(unittest.TestCase):
    def setUp(self):
        self.tmpl, self.tree, self.nodes, self.tok = synth.build()
        self.blob = "ee" * 20

    def run_t0(self, tok=None, nodes=None, tmpl=None, tree=None):
        tok = tok or self.tok
        nodes = nodes if nodes is not None else self.nodes
        tmpl = tmpl or self.tmpl
        T0.check_token_static(tok, tmpl, D.pairs_of(nodes))
        return T0.t0b(tok, tmpl, self.blob, tree or self.tree, nodes)

    def code(self, **kw):
        with self.assertRaises(T0.Reject) as cm:
            self.run_t0(**kw)
        return cm.exception.code

    def test_honest(self):
        r = self.run_t0()
        self.assertEqual(r["kinds"], {"rustc": 2, "guard": 1, "fmt": 2, "verus": 1, "plan": 1})
        self.assertEqual(r["release"], self.tok["release"])
        self.assertEqual(len(r["blobs_needed"]), 3)
        self.assertIn(self.tmpl["verus"]["asset_sha256"], r["blobs_needed"])      # the verus node's pinned zip
        fr = T0.t0b(self.tok, self.tmpl, self.blob, self.tree, self.nodes, frontier={self.tok["release"]["node"]})
        self.assertEqual(sorted(fr["blobs_needed"] + [self.tmpl["verus"]["asset_sha256"]]),
                         sorted(r["blobs_needed"]))   # bin output + rlib input

    def test_platform(self):
        self.assertEqual(self.code(tok=dict(self.tok, platform="linux/arm64")), "platform_unsupported")

    def test_toolchain_not_allowed(self):
        tc = dict(self.tok["toolchain"], host_toolchain="99" * 32)
        self.assertEqual(self.code(tok=dict(self.tok, toolchain=tc)), "toolchain_not_allowed")

    def test_outcome_failing(self):
        tmpl, tree, nodes, tok = synth.build(check_status=1)
        self.assertEqual(self.code(tok=tok, nodes=nodes), "outcome_failing")
        self.assertEqual(self.code(tok=dict(tok, all_pass=True), nodes=nodes), "outcome_failing")

    def test_dag_root(self):
        self.assertEqual(self.code(tok=dict(self.tok, dag_root="00" * 32)), "dag_root")
        self.assertEqual(self.code(tok=dict(self.tok, nodes=99)), "dag_root")

    def test_template_unknown_key(self):
        self.assertEqual(self.code(tmpl=dict(self.tmpl, tests=[])), "template_unknown_key")

    def test_unsupported_kind(self):
        tmpl = copy.deepcopy(self.tmpl)
        tmpl["checks"].append({"name": "npm", "kind": "npm", "inputs": [], "cwd": "", "cmd": ["npm", "test"]})
        self.assertEqual(self.code(tmpl=tmpl), "unsupported_kind")

    def test_forged_output_naive(self):
        nodes = copy.deepcopy(self.nodes)
        rel = [n for n in nodes if n["key"] == self.tok["release"]["node"]][0]
        rel["outputs"][self.tok["release"]["path"]] = sha256_bytes(b"backdoored")
        self.assertEqual(self.code(nodes=nodes), "output_payload")

    def test_forged_output_consistent_passes_t0(self):
        """PoC attack 2 is caught by T2 (re-execution), not T0: T0 must accept and ask for the blob."""
        nodes = copy.deepcopy(self.nodes)
        rel = [n for n in nodes if n["key"] == self.tok["release"]["node"]][0]
        fake = sha256_bytes(b"backdoor")
        rel["outputs"][self.tok["release"]["path"]] = fake
        rel["output"] = D.node_output(rel)
        tok = synth.reseal(dict(self.tok, release=dict(self.tok["release"], sha256=fake)), nodes)
        r = self.run_t0(tok=tok, nodes=nodes)
        self.assertIn(fake, r["blobs_needed"])

    def test_key_payload(self):
        nodes = copy.deepcopy(self.nodes)
        nodes[0]["cmd"]["args"].append("-Cdebug-assertions=off")
        nodes[0]["cmd_hash"] = D.H(nodes[0]["cmd"])
        self.assertEqual(self.code(nodes=nodes, tok=synth.reseal(self.tok, nodes)), "key_payload")

    def test_forbidden_flag(self):
        nodes = copy.deepcopy(self.nodes)
        n = nodes[0]
        n["cmd"]["args"] += ["--cap-lints=warn"]
        n["cmd_hash"] = D.H(n["cmd"])
        n["key"] = D.node_key(n)
        self.assertEqual(self.code(nodes=nodes, tok=synth.reseal(self.tok, nodes)), "forbidden_flag")

    def test_inputs_retargeted_tree(self):
        files = dict(synth.FILES)
        files["backend/crates/demo/src/lib.rs"] = b"pub fn f() -> u32 { 2 }\n"
        other = synth.listing(files)
        self.assertEqual(self.code(tree=other, tok=dict(self.tok, tree=other.blob_id(""))), "inputs")

    def test_missing_check(self):
        nodes = [n for n in self.nodes if n.get("name") != "verus:demo"]
        self.assertEqual(self.code(nodes=nodes, tok=synth.reseal(self.tok, nodes)), "checks_missing")

    def test_checks_differ(self):
        nodes = copy.deepcopy(self.nodes)
        g = [n for n in nodes if n["kind"] == "guard"][0]
        g["cmd"]["args"] = ["true"]
        g["key"] = D.node_key(g)
        self.assertEqual(self.code(nodes=nodes, tok=synth.reseal(self.tok, nodes)), "checks_differ")

    def test_weaker_stage_plan(self):
        """Dev ran a weaker template (PoC attack 7): honest plan node -> plan mismatch."""
        nodes = copy.deepcopy(self.nodes)
        p = [n for n in nodes if n["kind"] == "plan"][0]
        p["cmd"]["stages"] = [["build", "--locked"]]
        p["key"] = D.node_key(p)
        self.assertEqual(self.code(nodes=nodes, tok=synth.reseal(self.tok, nodes)), "plan")

    def test_plan_cmd_set(self):
        nodes = copy.deepcopy(self.nodes)
        p = [n for n in nodes if n["kind"] == "plan"][0]
        p["cmds"] = p["cmds"][:1]
        p["output"] = D.node_output(p)
        p["key"] = D.node_key(p)
        self.assertEqual(self.code(nodes=nodes, tok=synth.reseal(self.tok, nodes)), "plan")

    def test_release(self):
        lib = [n for n in self.nodes if n.get("crate") == "demo"][0]
        p, s = sorted(lib["outputs"].items())[0]
        tok = dict(self.tok, release={"path": p, "sha256": s, "node": lib["key"], "size": 1})
        self.assertEqual(self.code(tok=tok), "release")
        self.assertEqual(self.code(tok=dict(self.tok, release=None)), "release")

    def test_requires_missing(self):
        tmpl = copy.deepcopy(self.tmpl)
        tmpl["requires"].append("clippy")
        self.assertEqual(self.code(tmpl=tmpl), "requires_missing")

    def test_cycle(self):
        nodes = copy.deepcopy(self.nodes)
        lib = [n for n in nodes if n.get("crate") == "demo"][0]
        app = [n for n in nodes if n.get("crate") == "app"][0]
        # make demo depend on app's output too (and re-key everything consistently)
        lib["cmd"]["args"] += ["--extern", "app=" + sorted(app["outputs"])[0]]
        lib["cmd_hash"] = D.H(lib["cmd"])
        with self.assertRaises(T0.Reject) as cm:
            T0.t0b(synth.reseal(self.tok, nodes), self.tmpl, self.blob, self.tree, nodes)
        self.assertIn(cm.exception.code, ("key_payload", "cycle", "inputs"))


if __name__ == "__main__":
    unittest.main()
