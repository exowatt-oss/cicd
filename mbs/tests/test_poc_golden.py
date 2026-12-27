"""Golden tests on the Build Ledger PoC's recorded bingo runs (skipped when the PoC data is absent, e.g. CI).

* node_key / node_output recompute identically for every recorded node (PoC model == MBS model);
* dag_root v1 recomputes identically twice; T0 accepts the honest exp-b DAG;
* every PoC attack (out/attacks.json) maps to a §19 code; the T0-tier ones are re-run here."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import copy
import json
import os
import unittest

import pocdata as P
from mbs import common as C
from mbs import dagutil as D
from mbs import t0 as T0
from mbs import wire as W

# PoC attack -> (tier, §19 code, where v1 enforces it)
ATTACK_MAP = {
    "forged_output_naive": ("T0", "output_payload", "mbs.t0.t0b"),
    "forged_output_frontier": ("T2", "t2_mismatch", "node-exec re-execution"),
    "forged_output_claimed_member": ("T1", "ledger_conflict", "backend ledger lookup (key present, other output)"),
    "proof_sibling_altered": ("T1", "ledger_conflict", "server-side proofs; verify_multiproof rejects (test_common)"),
    "proof_wrong_ledger_size": ("T1", "ledger_conflict", "server uses its own STH size; clients cannot send proofs"),
    "swapped_cas_blob": ("T2", "blob_hash", "node-exec re-hashes every gunzipped blob"),
    "weaker_clippy_naive": ("T0", "plan", "mbs.t0.t0b"),
    "weaker_clippy_plan_forged": ("T2", "t2_mismatch", "plan node replay"),
    "missing_required_check": ("T0", "checks_missing", "mbs.t0.t0b"),
    "token_for_other_commit": ("T0", "head_mismatch", "backend: PR head == token.head"),
    "token_retargeted_tree": ("T0", "inputs", "mbs.t0.t0b over the claimed head tree"),
    "token_tree_mismatch": ("T0", "tree_mismatch", "backend: commit tree == token.tree"),
    "wrong_signer": ("T0", "sig_unknown_key", "backend: SSHSIG vs allowed signers of the login"),
    "dev_key_as_trusted_signer": ("T0", "signer_mismatch", "backend: token.signer == bearer login"),
}


@unittest.skipUnless(P.available("exp-b"), "PoC data not present")
class PocGolden(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tok, cls.nodes = P.load_run("exp-b")
        cls.tmpl = P.v1_template(cls.nodes, cls.tok)
        cls.v1 = P.v1_token(cls.tok, cls.nodes, cls.tmpl)
        cls.tree = P.head_tree(cls.tok)
        cls.blob = P.template_blob()

    def test_keys_outputs_identical(self):
        for n in self.nodes:
            self.assertEqual(D.node_key(n), n["key"], n.get("name"))
            self.assertEqual(D.node_output(n), n["output"], n.get("name"))

    def test_dag_roots(self):
        self.assertEqual(D.dag_root_poc(self.nodes), self.tok["dag_root"])     # PoC variant reproduces
        a = W.dag_root(D.pairs_of(self.nodes))
        b = W.dag_root(W.unpack_nodes(W.pack_nodes(D.pairs_of(self.nodes))))
        self.assertEqual(a, b)
        self.assertEqual(D.outcome_root(self.nodes), self.tok["outcome_root"])
        self.assertEqual(len(W.pack_nodes(D.pairs_of(self.nodes))), 64 * 1177)

    def test_seed_dag_root_twice(self):
        if not P.available("seed"):
            self.skipTest("no seed run")
        _, seed = P.load_run("seed")
        self.assertEqual(len(seed), 1177)
        self.assertEqual(D.dag_root(seed), D.dag_root(copy.deepcopy(seed)))
        for n in seed[:200]:
            self.assertEqual(D.node_key(n), n["key"])

    def test_t0_accepts_honest(self):
        T0.check_token_static(self.v1, self.tmpl, D.pairs_of(self.nodes))
        r = T0.t0b(self.v1, self.tmpl, self.blob, self.tree, self.nodes)
        self.assertEqual(sum(r["kinds"].values()), 1177)
        self.assertLess(r["ms"], 5000)

    def reject(self, nodes, tok=None, tree=None):
        tok = tok or dict(self.v1, dag_root=D.dag_root(nodes), outcome_root=D.outcome_root(nodes), nodes=len(nodes))
        with self.assertRaises(T0.Reject) as cm:
            T0.check_token_static(tok, self.tmpl, D.pairs_of(nodes))
            T0.t0b(tok, self.tmpl, self.blob, tree or self.tree, nodes)
        return cm.exception

    def test_attack_forged_output_naive(self):
        nodes = copy.deepcopy(self.nodes)
        n = [x for x in nodes if x["key"] == self.tok["release"]["node"]][0]
        n["outputs"][self.tok["release"]["path"]] = C.sha256_bytes(b"backdoored")
        self.assertEqual(self.reject(nodes).code, ATTACK_MAP["forged_output_naive"][1])

    def test_attack_missing_check(self):
        nodes = [n for n in self.nodes if n.get("name") != "verus:bingo-core"]
        self.assertEqual(self.reject(nodes).code, ATTACK_MAP["missing_required_check"][1])

    def test_attack_weaker_clippy_naive(self):
        if not P.available("atk-weak"):
            self.skipTest("no atk-weak run")
        _, weak = P.load_run("atk-weak")
        self.assertEqual(self.reject(weak).code, ATTACK_MAP["weaker_clippy_naive"][1])

    def test_attack_retargeted_tree(self):
        from mbs.tree import GitTree
        other = GitTree(P.REPO, "exp/c")
        tok = dict(self.v1, head=other.commit, tree=other.tree)
        self.assertEqual(self.reject(self.nodes, tok=tok, tree=other).code, ATTACK_MAP["token_retargeted_tree"][1])

    def test_attack_forged_frontier_passes_t0(self):
        nodes = copy.deepcopy(self.nodes)
        n = [x for x in nodes if x["key"] == self.tok["release"]["node"]][0]
        fake = C.sha256_bytes(b"#!/bin/sh\necho backdoored bingo\n")
        n["outputs"][self.tok["release"]["path"]] = fake
        n["output"] = D.node_output(n)
        tok = dict(self.v1, release=dict(self.v1["release"], sha256=fake), dag_root=D.dag_root(nodes),
                   outcome_root=D.outcome_root(nodes))
        r = T0.t0b(tok, self.tmpl, self.blob, self.tree, nodes, frontier={n["key"]})
        self.assertIn(fake, r["blobs_needed"])   # T2 re-executes it and rejects (t2_mismatch)

    def test_attack_map_covers_poc(self):
        path = os.path.join(P.POC, "out", "attacks.json")
        with open(path) as f:
            attacks = json.load(f)
        names = {a["name"] for a in attacks}
        self.assertEqual(names, set(ATTACK_MAP))
        self.assertTrue(all(a["rejected"] for a in attacks))
        for a in attacks:
            self.assertEqual(a["stage"], ATTACK_MAP[a["name"]][0] if a["name"] not in (
                "proof_sibling_altered", "proof_wrong_ledger_size", "forged_output_claimed_member") else "T1")


if __name__ == "__main__":
    unittest.main()
