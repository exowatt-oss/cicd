"""Test runs as MBS nodes (template `tests` block): template rules, testlist/test key + output encodings, the O(1)
pass-hash check at T0 (accept, tests_mismatch, tests_missing), the frontier split, libtest parsing/judging, the T2
re-listing, the recorder's derivation, fixtures, the local result cache and the native PostgreSQL service."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import copy
import gzip
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest

from mbs import common as C
from mbs import dagutil as D
from mbs import execnode as X
from mbs import record as R
from mbs import jail as J
from mbs import pgsock as PS
from mbs import services as SV
from mbs import t0 as T0
from mbs import testnodes as TN
from mbs.common import H, sha256_bytes

import synth

PREV = b"\x7fELF previous binary"
TESTS = {
    "stage": {"name": "test-build", "args": ["test", "--workspace", "--locked", "--offline", "--no-run",
                                             "--message-format=json-render-diagnostics"]},
    "fixtures": {"previous_bin": {"sha256": sha256_bytes(PREV), "url": "https://cicd.test/blob/prev",
                                  "mode": "0755"}},
    "runs": [{"name": "unit", "package": "demo", "target": "demo", "filter": [], "exact": False,
              "args": ["--test-threads=2"], "env": {"PREV": "$FIXTURE/previous_bin"}, "repeat": 2,
              "concurrency": 2, "timeout": 60}],
}
UNIT_EXE = "$TARGET/debug/deps/demo-89abcdef01234567"
UNIT_ELF = b"demo test harness"
LISTED = ["tests::a", "tests::b"]
IGNORED = ["tests::slow"]


def test_unit(crate="demo", elf=UNIT_ELF):
    args = ["--crate-name", crate, "--edition=2024", "crates/%s/src/lib.rs" % crate, "--test", "-C", "opt-level=0",
            "--out-dir", "$TARGET/debug/deps"]
    cmd = {"tool": "rustc", "args": args, "env": {"CARGO_MANIFEST_DIR": "$WS/crates/" + crate,
                                                  "CARGO_PKG_NAME": crate}, "cwd": "$WS"}
    return {"kind": "rustc", "cmd": cmd, "cmd_hash": H(cmd), "crate": crate, "status": 0,
            "outputs": {UNIT_EXE: sha256_bytes(elf)}, "depinfo": "", "depinfo_path": None,
            "depinfo_files": ["crates/%s/src/lib.rs" % crate], "env_deps": {}, "build_script_compile": False,
            "name": "rustc:%s:opt-level=0" % crate}


def rekey(n):
    n["output"] = D.node_output(n)
    n["key"] = D.node_key(n)
    return n


def with_tests(tests=TESTS, run=None, requires=("test-build", "testlist:*", "test:*")):
    tmpl = copy.deepcopy(synth.TEMPLATE)
    tmpl["tests"] = copy.deepcopy(tests)
    if run:
        tmpl["tests"]["runs"][0].update(run)
    tmpl["requires"] = tmpl["requires"] + list(requires)
    return tmpl


def build(tmpl=None, listed=LISTED, ignored=IGNORED, passed=True, elf=UNIT_ELF):
    """-> (template, tree, nodes, token): synth's honest DAG + the test-build unit + testlist + test nodes."""
    tmpl = tmpl or with_tests()
    _, tree, nodes, _ = synth.build(template=tmpl)
    cargo = [n for n in nodes if n["kind"] in D.CARGO_KINDS]
    unit = test_unit(elf=elf)
    unit["output"] = D.node_output(unit)
    info = D.workspace_info(tree, tmpl)
    pin = D.plan_inputs(tree, tmpl)
    res = D.InputResolver(tmpl, info["lock"], D.git_ids_for(tree, tmpl, cargo + [unit]), cargo + [unit], pin)
    errors = []
    res.fill(unit, errors, D.template_toolchain_ids(tmpl), synth.HT)
    assert not errors, errors
    unit["key"] = D.node_key(unit)
    cargo.append(unit)
    plan = next(n for n in nodes if n["kind"] == "plan")
    plan["cmds"] = sorted(n["cmd_hash"] for n in cargo)
    rekey(plan)
    r = tmpl["tests"]["runs"][0]
    tl = TN.testlist_skeleton(tmpl, r, cargo, synth.TC, synth.HT)
    TN.finish_testlist(tl, 0, listed, ignored)
    tl["key"] = D.node_key(tl)
    t = TN.test_skeleton(tmpl, r, tree, cargo, tl, synth.TC, synth.HT)
    TN.finish_test(t, 0 if passed else 1, None if passed else {"tests": ["tests::b"], "reps": 2, "failed_reps": 1})
    t["key"] = D.node_key(t)
    out = cargo + [n for n in nodes if n["kind"] not in D.CARGO_KINDS] + [tl, t]
    return tmpl, tree, out, synth.token_for(tmpl, tree, out)


def by_name(nodes, name):
    return next(n for n in nodes if n.get("name") == name)


class TemplateRules(unittest.TestCase):
    def test_valid_and_optional(self):
        T0.validate_template(with_tests())
        T0.validate_template(copy.deepcopy(synth.TEMPLATE))
        self.assertIsNone(TN.tests_block(synth.TEMPLATE))
        self.assertEqual(D.cargo_stages(synth.TEMPLATE), synth.TEMPLATE["stages"])
        self.assertEqual(D.cargo_stages(with_tests())[-1]["name"], "test-build")

    def test_rejects(self):
        def bad(mut):
            t = with_tests()
            mut(t["tests"])
            with self.assertRaises(T0.Reject) as cm:
                T0.validate_template(t)
            self.assertEqual(cm.exception.code, "template_unknown_key")
            return cm.exception.message
        self.assertIn("unknown key", bad(lambda x: x.update(extra=1)))
        self.assertIn("--no-run", bad(lambda x: x["stage"].update(args=["test", "--workspace"])))
        self.assertIn("already a template stage", bad(lambda x: x["stage"].update(name="build")))
        self.assertIn("non-empty", bad(lambda x: x.update(runs=[])))
        self.assertIn("duplicate", bad(lambda x: x["runs"].append(copy.deepcopy(x["runs"][0]))))
        self.assertIn("not allowed", bad(lambda x: x["runs"][0].update(args=["--nocapture"])))
        self.assertIn("not allowed", bad(lambda x: x["runs"][0].update(args=["--format", "json"])))
        self.assertIn("unknown fixture", bad(lambda x: x["runs"][0]["env"].update(Y="$FIXTURE/nope")))
        self.assertIn("services lacks", bad(lambda x: x["runs"][0]["env"].update(DB="$PG_ADMIN_URL")))
        self.assertIn("reserved", bad(lambda x: x["runs"][0]["env"].update(MBS_X="1")))
        self.assertIn("subset", bad(lambda x: x["runs"][0].update(services=["redis"])))
        self.assertIn("repeat", bad(lambda x: x["runs"][0].update(repeat=0)))
        self.assertIn("sha256", bad(lambda x: x["fixtures"]["previous_bin"].update(sha256="ab")))
        self.assertIn("mode", bad(lambda x: x["fixtures"]["previous_bin"].update(mode="0777")))
        self.assertIn("rustc.keep", bad(lambda x: x["runs"][0].update(kind="lib")))
        self.assertIn("start with", bad(lambda x: x["runs"][0].update(filter=["--exact"])))

    def test_existing_dag_is_byte_for_byte_unchanged(self):
        # golden values from the tooling before test nodes existed (origin/main 2d8fa58)
        _, _, nodes, _ = synth.build()
        self.assertEqual(D.dag_root(nodes), "31a1ada8753a90e2b237fce35e9cb14da934911855b9267b1740af858c169eb2")
        self.assertEqual(H(D.pairs_of(nodes)), "70c0cdc284bb3bb9155ef0fc665cfc1b4833352c0c5ce5c9281ca35db984f4d1")
        self.assertEqual(by_name(nodes, "plan")["key"][:16], "a8cc7d331483cf4c")


class Encodings(unittest.TestCase):
    def setUp(self):
        self.tmpl, self.tree, self.nodes, self.tok = build()
        self.tl, self.t = by_name(self.nodes, "testlist:unit"), by_name(self.nodes, "test:unit")

    def test_same_selection_in_two_runs_gives_distinct_keys(self):
        # e.g. a journey repeated 20x serially and 10x with 4 processes: both list the same tests
        _, tree, nodes, _ = synth.build(template=self.tmpl)
        cargo = [n for n in self.nodes if n["kind"] in D.CARGO_KINDS]
        r = TN.runs(self.tmpl)[0]
        keys = []
        for name in ("serial", "concurrent"):
            tl = TN.testlist_skeleton(self.tmpl, dict(r, name=name), cargo, synth.TC, synth.HT)
            TN.finish_testlist(tl, 0, LISTED, IGNORED)
            keys.append(D.node_key(tl))
        self.assertNotEqual(keys[0], keys[1])

    def test_testlist_output(self):
        body = json.dumps({"ignored": IGNORED, "status": 0, "tests": LISTED}, separators=(",", ":"), sort_keys=True)
        self.assertEqual(self.tl["output"], hashlib.sha256(body.encode()).hexdigest())
        self.assertEqual(self.tl["cmd"], {"tool": "libtest-list", "run": "unit", "exe": UNIT_EXE,
                                          "cwd": "$WS/crates/demo", "select": []})
        self.assertEqual(self.tl["inputs"], [{"t": "file", "path": UNIT_EXE, "sha": sha256_bytes(UNIT_ELF)}])
        self.assertEqual(self.tl["key"], H({"kind": "testlist", "cmd": self.tl["cmd"], "inputs": self.tl["inputs"],
                                            "toolchain": synth.TC, "hosttools": synth.HT, "extra": None}))

    def test_pass_output_is_one_hash(self):
        spec = TN.run_spec_hash(self.tmpl, self.tmpl["tests"]["runs"][0])
        raw = ('["mbs-test-pass/1","%s","%s"]' % (self.tl["output"], spec)).encode()
        self.assertEqual(self.t["output"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(self.t["cmd"]["spec"], spec)
        kinds = [i["t"] for i in self.t["inputs"]]
        self.assertEqual(kinds, ["file", "testlist", "fixture", "git"])
        self.assertEqual(self.t["extra"], {"image": self.tmpl["image"]})

    def test_run_spec_hash_covers_what_runs(self):
        base = TN.run_spec_hash(self.tmpl, self.tmpl["tests"]["runs"][0])
        same = with_tests(run={"about": "prose does not count"})
        self.assertEqual(TN.run_spec_hash(same, same["tests"]["runs"][0]), base)
        for run in ({"filter": ["tests::a"]}, {"exact": True}, {"args": ["--test-threads=1"]}, {"repeat": 1},
                    {"env": {"PREV": "x"}}, {"timeout": 61}, {"concurrency": 1}):
            t = with_tests(run=run)
            self.assertNotEqual(TN.run_spec_hash(t, t["tests"]["runs"][0]), base, run)
        t = with_tests()
        t["tests"]["fixtures"]["previous_bin"]["sha256"] = "00" * 32
        self.assertNotEqual(TN.run_spec_hash(t, t["tests"]["runs"][0]), base)
        t = with_tests()
        t["tests"]["stage"]["args"] = t["tests"]["stage"]["args"] + ["--release"]
        self.assertNotEqual(TN.run_spec_hash(t, t["tests"]["runs"][0]), base)

    def test_keys_follow_the_executable(self):
        _, _, other, _ = build(elf=b"other harness")
        self.assertNotEqual(by_name(other, "testlist:unit")["key"], self.tl["key"])
        self.assertNotEqual(by_name(other, "test:unit")["key"], self.t["key"])

    def test_selection_and_expected_set(self):
        r = {"filter": ["tests::"], "exact": True, "args": ["--skip", "slow", "--test-threads=3"]}
        self.assertEqual(TN.list_selection(r), ["tests::", "--exact", "--skip", "slow"])
        self.assertEqual(TN.run_argv(r), ["tests::", "--exact", "--skip", "slow", "--test-threads", "3", "--format",
                                          "pretty", "--color", "never"])
        lst = {"tests": ["a", "b"], "ignored": ["c"]}
        self.assertEqual(TN.expected_set(lst, {}), ["a", "b"])
        self.assertEqual(TN.expected_set(lst, {"args": ["--ignored"]}), ["c"])
        self.assertEqual(TN.expected_set(lst, {"args": ["--include-ignored"]}), ["a", "b", "c"])


class T0WithTests(unittest.TestCase):
    blob = "ee" * 20

    def setUp(self):
        self.tmpl, self.tree, self.nodes, self.tok = build()

    def t0(self, nodes=None, tok=None, tmpl=None, frontier=None):
        nodes = nodes if nodes is not None else self.nodes
        tok = tok or synth.reseal(self.tok, nodes)
        T0.check_token_static(tok, tmpl or self.tmpl, D.pairs_of(nodes))
        return T0.t0b(tok, tmpl or self.tmpl, self.blob, self.tree, nodes, frontier=frontier)

    def code(self, **kw):
        with self.assertRaises(T0.Reject) as cm:
            self.t0(**kw)
        return cm.exception.code

    def test_accept_and_summary(self):
        r = self.t0(tok=self.tok)
        self.assertEqual(r["kinds"]["testlist"], 1)
        self.assertEqual(r["kinds"]["test"], 1)
        s = r["tests"]
        self.assertEqual((s["expected"], s["passed"]), (2, 2))
        run = s["runs"][0]
        self.assertEqual(run["names"], LISTED)
        self.assertEqual((run["ignored"], run["repeat"], run["concurrency"]), (1, 2, 2))
        t = by_name(self.nodes, "test:unit")
        self.assertEqual(s["root"], D.dag_root([t]))
        self.assertIsNone(run["testlist_proof"])
        r2 = self.t0(tok=self.tok, frontier={n["key"] for n in self.nodes if n["kind"] in ("test", "testlist")})
        self.assertEqual(r2["tests"]["runs"][0]["testlist_proof"], "t2")
        r3 = self.t0(tok=self.tok, frontier={t["key"]})
        self.assertEqual(r3["tests"]["runs"][0]["testlist_proof"], "ledger")

    def test_test_nodes_are_frontier_nodes(self):
        # no attested path: an unseen test node stays in the frontier and T2 gets its executable + fixtures
        t, tl = by_name(self.nodes, "test:unit"), by_name(self.nodes, "testlist:unit")
        self.assertFalse(hasattr(TN, "split_frontier"))
        need = self.t0(tok=self.tok, frontier={t["key"]})["blobs_needed"]
        self.assertEqual(need, [sha256_bytes(UNIT_ELF), sha256_bytes(PREV)])
        need = self.t0(tok=self.tok, frontier={tl["key"]})["blobs_needed"]
        self.assertEqual(need, [sha256_bytes(UNIT_ELF)])    # T2 re-lists the verified executable
        r = self.t0(tok=self.tok, frontier={t["key"]})["tests"]["runs"][0]
        self.assertEqual((r["test_proof"], r["testlist_proof"]), ("t2", "ledger"))
        r = self.t0(tok=self.tok, frontier=set())["tests"]["runs"][0]
        self.assertEqual((r["test_proof"], r["testlist_proof"]), ("ledger", "ledger"))

    def test_forged_pass_hash_is_tests_mismatch(self):
        nodes = copy.deepcopy(self.nodes)
        t = by_name(nodes, "test:unit")
        t["output"] = TN.pass_output(t["inputs"][1]["output"], "00" * 32)
        t["key"] = D.node_key(t)
        self.assertEqual(self.code(nodes=nodes), "output_payload")   # naive: the output is re-derived
        # consistent forgery: the dev claims a weaker run spec (fewer tests selected) and re-hashes everything
        nodes = copy.deepcopy(self.nodes)
        t = by_name(nodes, "test:unit")
        weak = with_tests(run={"filter": ["tests::a"]})
        t["cmd"]["spec"] = TN.run_spec_hash(weak, weak["tests"]["runs"][0])
        rekey(t)
        self.assertEqual(self.code(nodes=nodes), "tests_mismatch")

    def test_pass_for_another_list_is_tests_mismatch(self):
        nodes = copy.deepcopy(self.nodes)
        tl = by_name(nodes, "testlist:unit")
        TN.finish_testlist(tl, 0, ["tests::a"], [])     # list rewritten, test node still claims the old list
        self.assertEqual(self.code(nodes=nodes), "tests_mismatch")

    def test_consistent_forged_list_passes_t0_and_is_left_to_t2(self):
        # a shorter list re-hashed end to end is structurally fine: the testlist node is in the frontier and T2
        # re-lists the verified executable (ExecTestlist below); a ledger hit would conflict at T1
        _, _, nodes, tok = build(listed=["tests::a"])
        r = T0.t0b(tok, self.tmpl, self.blob, self.tree, nodes)
        self.assertEqual(r["tests"]["expected"], 1)
        self.assertNotEqual(by_name(nodes, "testlist:unit")["output"], by_name(self.nodes, "testlist:unit")["output"])
        self.assertEqual(by_name(nodes, "testlist:unit")["key"], by_name(self.nodes, "testlist:unit")["key"])

    def test_missing_nodes_are_tests_missing(self):
        for drop in ("test:unit", "testlist:unit"):
            nodes = [n for n in self.nodes if n.get("name") != drop]
            self.assertEqual(self.code(nodes=nodes), "tests_missing", drop)

    def test_test_nodes_without_a_tests_block(self):
        tmpl = copy.deepcopy(self.tmpl)
        del tmpl["tests"]
        tmpl["requires"] = synth.TEMPLATE["requires"]
        self.assertEqual(self.code(tmpl=tmpl), "tests_mismatch")

    def test_requires_patterns(self):
        tmpl = with_tests(requires=("test-build", "testlist:unit", "test:unit"))
        _, _, nodes, tok = build(tmpl)
        self.assertTrue(T0.t0b(tok, tmpl, self.blob, self.tree, nodes)["tests"])
        tmpl = with_tests(requires=("test:other",))
        _, _, nodes, tok = build(tmpl)
        with self.assertRaises(T0.Reject) as cm:
            T0.t0b(tok, tmpl, self.blob, self.tree, nodes)
        self.assertEqual(cm.exception.code, "requires_missing")

    def test_failing_run_is_outcome_failing(self):
        _, _, nodes, tok = build(passed=False)
        self.assertFalse(tok["all_pass"])
        t = by_name(nodes, "test:unit")
        self.assertEqual(t["output"], H({"status": 1, "failure": t["failure"]}))
        self.assertEqual(TN.failing_names(t), ["tests::b"])
        with self.assertRaises(T0.Reject) as cm:
            T0.check_token_static(tok, self.tmpl, D.pairs_of(nodes))
        self.assertEqual(cm.exception.code, "outcome_failing")

    def test_executable_not_built_is_tests_mismatch(self):
        nodes = [n for n in self.nodes if "--test" not in (n.get("cmd") or {}).get("args", [])]
        plan = by_name(nodes, "plan")
        plan["cmds"] = sorted(n["cmd_hash"] for n in nodes if n["kind"] in D.CARGO_KINDS)
        rekey(plan)
        self.assertEqual(self.code(nodes=nodes), "tests_mismatch")


TERSE = b"tests::a: test\ntests::b: test\ntests::slow: test\nbench_x: benchmark\n\n3 tests, 1 benchmark\n"
TERSE_IGN = b"tests::slow: test\n"


def pretty(ok=("tests::a", "tests::b"), failed=(), ignored=("tests::slow",)):
    lines = ["", "running %d tests" % (len(ok) + len(failed) + len(ignored))]
    lines += ["test %s ... ok" % n for n in ok] + ["test %s ... FAILED" % n for n in failed]
    lines += ["test %s ... ignored, needs a db" % n for n in ignored]
    lines += ["", "test result: %s. %d passed; %d failed; %d ignored; 0 measured; 0 filtered out; finished in 0.01s"
              % ("FAILED" if failed else "ok", len(ok), len(failed), len(ignored))]
    return "\n".join(lines)


class ParseAndJudge(unittest.TestCase):
    def test_list(self):
        self.assertEqual(TN.parse_list(TERSE.decode()), ["bench_x", "tests::a", "tests::b", "tests::slow"])
        calls = []

        def runner(argv, cwd, env, timeout):
            calls.append(argv)
            return 0, TERSE_IGN if "--ignored" in argv else TERSE, b""
        st, tests, ign = TN.list_tests("/x/demo-1", "/w", ["tests::", "--exact"], runner)
        self.assertEqual((st, tests, ign), (0, ["bench_x", "tests::a", "tests::b"], ["tests::slow"]))
        self.assertEqual(calls[1], ["/x/demo-1", "--list", "--format", "terse", "--ignored", "tests::", "--exact"])

    def test_run(self):
        r = TN.parse_run(pretty(failed=("tests::b",), ok=("tests::a",)))
        self.assertEqual((r["ok"], r["failed"], r["ignored"], r["summary"]),
                         (["tests::a"], ["tests::b"], ["tests::slow"], "FAILED"))

    def rep(self, text, exit_=0, **kw):
        return dict(TN.parse_run(text), exit=exit_, **kw)

    def test_judge(self):
        exp = ["tests::a", "tests::b"]
        self.assertEqual(TN.judge(exp, [self.rep(pretty()), self.rep(pretty())]), (0, None))
        st, f = TN.judge(exp, [self.rep(pretty()), self.rep(pretty(ok=("tests::a",), failed=("tests::b",)), 101)])
        self.assertEqual((st, f["tests"], f["failed_reps"], f["detail"][0]["rep"]), (1, ["tests::b"], 1, 2))
        st, f = TN.judge(exp, [self.rep(pretty(ok=("tests::a",)))])            # one silently not run
        self.assertEqual((st, f["detail"][0]["missing"]), (1, ["tests::b"]))
        st, f = TN.judge(exp, [self.rep(pretty(ok=("tests::a", "tests::b", "tests::c")))])
        self.assertEqual((st, f["detail"][0]["unexpected"]), (1, ["tests::c"]))
        self.assertEqual(TN.judge(exp, [self.rep(pretty(), exit_=1)])[0], 1)
        self.assertEqual(TN.judge(exp, [self.rep(pretty(), timeout=True)])[0], 1)
        self.assertEqual(TN.judge(exp, [])[0], 1)


class ExecTestlist(unittest.TestCase):
    """T2 `node-exec` re-lists the verified executable in the jail: the honest claim matches, a forged one does not."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mbs-tl-")
        self.tmpl, _, self.nodes, _ = build()
        self.orig = X.Prep.check_toolchain
        X.Prep.check_toolchain = lambda self, *a, **k: None

    def tearDown(self):
        X.Prep.check_toolchain = self.orig
        shutil.rmtree(self.d, ignore_errors=True)

    def exec(self, node):
        seen = []

        def runner(argv, cwd, env, timeout, merge=False):
            seen.append((argv, env))
            with open(argv[0], "rb") as f:
                assert f.read() == UNIT_ELF
            return 0, TERSE_IGN if "--ignored" in argv else b"tests::a: test\ntests::b: test\ntests::slow: test\n", b""
        spec = {"node": node, "template": self.tmpl, "blobs": {sha256_bytes(UNIT_ELF): "https://s3/x"}}
        roots = {k: os.path.join(self.d, k) for k in ("target", "cargo_home", "src", "cache")}
        roots["toolchain"] = os.path.join(self.d, "tc")
        res = X.node_exec(spec, runner=runner, fetch=lambda url: gzip.compress(UNIT_ELF), roots=roots)
        return res, seen

    def test_honest_and_forged(self):
        tl = by_name(self.nodes, "testlist:unit")
        res, seen = self.exec(tl)
        self.assertTrue(res["ok"], res)
        self.assertEqual(seen[0][1], TN.LIST_ENV)
        forged = copy.deepcopy(tl)
        TN.finish_testlist(forged, 0, ["tests::a"], ["tests::slow"])
        res, _ = self.exec(forged)
        self.assertFalse(res["ok"])
        self.assertEqual(res["err"], "t2_mismatch")
        import base64
        self.assertIn("tests::b", base64.b64decode(res["tail_b64"]).decode())


class Recorder(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mbs-rec-")
        self.tmpl, self.tree, self.nodes, self.tok = build()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_recorder_derivation_passes_the_server_check(self):
        cargo = [n for n in self.nodes if n["kind"] in D.CARGO_KINDS]
        raw = {"digests": {"toolchain_id": synth.TC, "hosttools": synth.HT}, "stage_status": {"test-build": 0},
               "testlists": {"unit": {"exe": UNIT_EXE, "exe_sha": sha256_bytes(UNIT_ELF), "status": 0,
                                      "tests": LISTED, "ignored": IGNORED, "secs": 0.1}}}
        errors = []
        tls = R.testlist_nodes(raw, self.tmpl, cargo, errors)
        self.assertEqual(errors, [])
        base = [n for n in self.nodes if n["kind"] not in D.TEST_KINDS]
        reps = [dict(TN.parse_run(pretty()), exit=0, secs=1.0)] * 2
        ts = R.test_nodes(self.tmpl, self.tree, base + tls, raw["digests"], {"unit": {"reps": reps, "secs": 2.0}})
        self.assertEqual([n["key"] for n in tls + ts],
                         [by_name(self.nodes, "testlist:unit")["key"], by_name(self.nodes, "test:unit")["key"]])
        nodes = base + tls + ts
        tok = synth.token_for(self.tmpl, self.tree, nodes)
        self.assertTrue(tok["all_pass"])
        self.assertEqual(T0.t0b(tok, self.tmpl, "ee" * 20, self.tree, nodes)["tests"]["passed"], 2)
        # a failing repetition: all_pass false, the test named
        bad = [reps[0], dict(TN.parse_run(pretty(ok=("tests::a",), failed=("tests::b",))), exit=101)]
        ts = R.test_nodes(self.tmpl, self.tree, base + tls, raw["digests"], {"unit": {"reps": bad}})
        self.assertEqual(ts[0]["status"], 1)
        self.assertEqual(TN.failing_names(ts[0]), ["tests::b"])
        self.assertFalse(synth.token_for(self.tmpl, self.tree, base + tls + ts)["all_pass"])
        summ = R.tests_summary(self.tmpl, base + tls + ts)
        self.assertEqual((summ[0]["expected"], summ[0]["failing"]), (2, ["tests::b"]))
        # a cached pass for the same key is reused without results
        ts = R.test_nodes(self.tmpl, self.tree, base + tls, raw["digests"], {}, cached={ts[0]["key"]: {"secs": 3}})
        self.assertEqual((ts[0]["status"], ts[0]["cached"]), (0, True))

    def test_wrong_executable_is_an_error(self):
        cargo = [n for n in self.nodes if n["kind"] in D.CARGO_KINDS]
        raw = {"digests": {"toolchain_id": synth.TC, "hosttools": synth.HT}, "stage_status": {"test-build": 0},
               "testlists": {"unit": {"exe": UNIT_EXE, "exe_sha": "00" * 32, "status": 0, "tests": [], "ignored": []}}}
        errors = []
        tls = R.testlist_nodes(raw, self.tmpl, cargo, errors)
        self.assertEqual(tls[0]["status"], 1)
        self.assertIn("not the DAG's", errors[0])

    def test_cache_roundtrip(self):
        k = "ab" * 32
        self.assertIsNone(R._test_cache_get(self.d, k))
        R._test_cache_put(self.d, k, {"secs": 1.5})
        self.assertEqual(R._test_cache_get(self.d, k)["secs"], 1.5)
        self.assertIsNone(R._test_cache_get(self.d, "cd" * 32))

    def test_fixtures_staged_by_sha256(self):
        cas, dest = os.path.join(self.d, "cas"), os.path.join(self.d, "fx")
        got = R.stage_fixtures(self.tmpl, cas, dest, fetch=lambda url, **kw: PREV)
        p = got["previous_bin"]
        self.assertEqual(C.sha256_file(p), sha256_bytes(PREV))
        self.assertTrue(os.access(p, os.X_OK))
        self.assertEqual(R.stage_fixtures(self.tmpl, cas, dest, fetch=None), got)      # CAS hit: no network
        t = copy.deepcopy(self.tmpl)
        t["tests"]["fixtures"]["previous_bin"]["sha256"] = "00" * 32
        with self.assertRaises(R.RunError) as cm:
            R.stage_fixtures(t, cas, dest, fetch=lambda url, **kw: PREV)
        self.assertEqual(cm.exception.code, "fixture_unavailable")

    def test_docker_argv_for_the_test_container(self):
        a = R.docker_argv("img", "o/r", "/s", "/r", "/c", "/p", extra=["--env-file", "/r/tests.env"],
                          cmd=["python3", "/mbs/mbs.pyz", "record-tests", "/mbs/run/tests-config.json"])
        self.assertEqual(a[-6:], ["/r/tests.env", "img", "python3", "/mbs/mbs.pyz", "record-tests",
                                  "/mbs/run/tests-config.json"])
        self.assertNotIn("MBS_PG_ADMIN_URL", " ".join(a))     # the password never reaches argv

    def test_repetitions_run_concurrently_and_are_parsed(self):
        exe = os.path.join(self.d, "demo-1")
        with open(exe, "w") as f:
            f.write("#!/bin/sh\n[ -n \"$TMPDIR\" ] && [ -d \"$TMPDIR\" ] || exit 9\n"
                    "printf 'running 2 tests\\ntest tests::a ... ok\\ntest tests::b ... ok\\n\\n"
                    "test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\\n'\n"
                    "echo \"$PREV\" > \"$OUT/$$\"\n")
        os.chmod(exe, 0o755)
        out = os.path.join(self.d, "out")
        os.makedirs(out)
        if os.geteuid() == 0:
            # as root the local runner drops to uid 65534 (as in T2): it must reach the executable and write OUT
            os.chmod(self.d, 0o755)
            os.chmod(out, 0o777)
        r = dict(self.tmpl["tests"]["runs"][0], env={"PREV": "$FIXTURE/previous_bin", "OUT": out}, repeat=3,
                 concurrency=2)
        rt = C.Roots(TARGET=self.d, WS=self.d)
        ent = {"exe": "$TARGET/demo-1", "cwd": "$WS", "sha": C.sha256_file(exe)}
        res = R.run_repetitions(self.tmpl, r, ent, rt, "/nonexistent-toolchain", None, logdir=self.d,
                                fixture_dir="/mbs/fixtures")
        self.assertEqual(len(res["reps"]), 3)
        self.assertEqual(TN.judge(LISTED, res["reps"]), (0, None))
        self.assertEqual(len(os.listdir(out)), 3)
        with open(os.path.join(out, os.listdir(out)[0])) as f:
            self.assertEqual(f.read().strip(), "/mbs/fixtures/previous_bin")
        self.assertTrue(os.path.exists(os.path.join(self.d, "test-unit-3.log")))
        ent["sha"] = "00" * 32     # the executable on disk is not the DAG's: nothing runs
        bad = R.run_repetitions(self.tmpl, r, ent, rt, "/x", None, logdir=self.d)
        self.assertIn("not the one the DAG names", bad["error"])

    def test_test_env_substitutes(self):
        nr = TN.norm_run(self.tmpl, dict(self.tmpl["tests"]["runs"][0], env={"A": "$PG_ADMIN_URL", "B": "$FIXTURE/x"},
                                         services=["postgres"]))
        env = TN.test_env(nr, "/tc", "/mbs/src/w/crates/demo", "/mbs/target/debug/deps/demo-1", "postgresql://u@h/p",
                          "/mbs/fixtures", "/tmp/x")
        self.assertEqual((env["A"], env["B"], env["TMPDIR"]), ("postgresql://u@h/p", "/mbs/fixtures/x", "/tmp/x"))


class StatusOutput(unittest.TestCase):
    def test_print_detail_shows_the_tests(self):
        from mbs import client as CL
        d = {"id": "s1", "repo": "o/r", "pr": 7, "head": "aa" * 20, "state": "accepted", "nodes": 10, "hits": 8,
             "frontier": 1, "tests": {"expected": 7, "passed": 7, "root": "ab" * 32,
                                        "runs": [{"name": "e2e", "expected": 7, "passed": 7, "target": "e2e",
                                                  "repeat": 1, "testlist_proof": "t2", "test_proof": "t2",
                                                  "names": ["j%d" % i for i in range(1, 8)]}]}}
        buf = io.StringIO()
        CL.print_detail(d, buf)
        s = buf.getvalue()
        self.assertIn("tests 7/7 passed, verified by cicd", s)
        self.assertIn("test:e2e 7 tests e2e x1: re-run by T2, list: re-run by T2 · j1, j2", s)
        for word in ("attest", "signed by"):
            self.assertNotIn(word, s)
        d["state"] = "verifying"
        buf = io.StringIO()
        CL.print_detail(d, buf)
        self.assertIn("tests ?/7 claimed, verified by re-running them (T2) or the ledger", buf.getvalue())


class Services(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mbs-svc-")

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_endpoints(self):
        e = SV.endpoint({"DOCKER_HOST": "unix:///Users/x/.colima/mbs/docker.sock"}, system="Darwin")
        self.assertEqual((e["listen"], e["host"], e["docker_args"]),
                         ("127.0.0.1", "host.docker.internal", ["--add-host=host.docker.internal:192.0.2.52"]))
        e = SV.endpoint({"DOCKER_HOST": "unix:///Users/x/.orbstack/run/docker.sock"}, system="Darwin")
        self.assertEqual((e["listen"], e["docker_args"]), ("127.0.0.1", []))
        e = SV.endpoint({"MBS_DOCKER_NETWORK": "host"}, system="Linux")
        self.assertEqual((e["listen"], e["host"]), ("127.0.0.1", "127.0.0.1"))
        orig = SV._bridge_gateway
        SV._bridge_gateway = lambda: "192.0.2.72"
        try:
            e = SV.endpoint({}, system="Linux")
        finally:
            SV._bridge_gateway = orig
        self.assertEqual((e["listen"], e["docker_args"]),
                         ("192.0.2.72", ["--add-host=host.docker.internal:host-gateway"]))
        e = SV.endpoint({"DOCKER_HOST": "unix:///x/colima/docker.sock", "MBS_PG_HOST": "192.0.2.2",
                         "MBS_PG_LISTEN": "0.0.0.0"}, system="Darwin")
        self.assertEqual((e["listen"], e["host"]), ("0.0.0.0", "192.0.2.2"))

    def test_no_binaries_is_a_config_error_with_the_fix(self):
        orig = SV.PG_SEARCH
        SV.PG_SEARCH = ()
        try:
            self.assertIsNone(SV.find_pg_bin({"PATH": self.d}))
            fake = os.path.join(self.d, "pg")
            os.makedirs(fake)
            for b in ("initdb", "pg_ctl", "postgres"):
                with open(os.path.join(fake, b), "w") as f:
                    f.write("#!/bin/sh\n")
                os.chmod(os.path.join(fake, b), 0o755)
            self.assertEqual(SV.find_pg_bin({"PATH": fake}), fake)
            self.assertEqual(SV.find_pg_bin({"MBS_PG_BIN": fake}), fake)
            orig_find = SV.find_pg_bin
            SV.find_pg_bin = lambda env=None: None
            try:
                with self.assertRaises(SV.ServiceError) as cm:
                    SV.NativePostgres(self.d, ep={"listen": "127.0.0.1", "host": "127.0.0.1", "docker_args": []})
            finally:
                SV.find_pg_bin = orig_find
        finally:
            SV.PG_SEARCH = orig
        self.assertEqual((cm.exception.code, cm.exception.exit_code), ("services_unavailable", 2))
        self.assertIn("never runs a database container", cm.exception.message)
        self.assertIn("postgresql", cm.exception.message)

    @unittest.skipUnless(SV.find_pg_bin(), "no native PostgreSQL binaries on this host")
    def test_native_cluster_starts_and_is_deleted(self):
        pg = SV.NativePostgres(os.path.join(self.d, "pg"), ep={"listen": "127.0.0.1", "host": "127.0.0.1",
                                                               "docker_args": []}, timeout=60)
        url = pg.start()
        root = pg.root
        try:
            self.assertTrue(url.startswith("postgresql://mbs_test:"))   # the tests' role, never the superuser
            self.assertRegex(pg.version or "", r"^\d+(\.\d+)*$")
            self.assertIn("@127.0.0.1:%d/postgres" % pg.port, url)
            socket.create_connection(("127.0.0.1", pg.port), 5).close()
            psql = os.path.join(pg.bin, "psql")
            if os.access(psql, os.X_OK):
                # through the Unix-socket forwarder, as the tests connect: LOGIN CREATEDB, not a superuser
                sock_dir = tempfile.mkdtemp(prefix="pgs-", dir="/tmp")
                fwd, turl = PS.start_for(url, sock_dir)
                try:
                    q = "select rolsuper::text || ' ' || rolcreatedb::text from pg_roles where rolname = current_user"
                    p = subprocess.run([psql, turl, "-XAtc", q], capture_output=True, timeout=30,
                                       env=dict(os.environ, PGCONNECT_TIMEOUT="10"))
                    self.assertEqual(p.stdout.decode().strip(), "false true", p.stderr)
                    self.assertGreaterEqual(fwd.stats()["connections"], 1)
                finally:
                    fwd.stop()
                    shutil.rmtree(sock_dir, ignore_errors=True)
            with open(os.path.join(root, "data", "pg_hba.conf")) as f:
                hba = f.read()
            self.assertIn("scram-sha-256", hba)
            self.assertNotIn(" trust", hba.replace("# ", "#"))
        finally:
            pg.stop()
        self.assertFalse(os.path.exists(root))
        with self.assertRaises(OSError):
            socket.create_connection(("127.0.0.1", pg.port), 2).close()


def bin_unit(crate="demo", elf=b"\x7fELF demo server"):
    args = ["--crate-name", crate, "--edition=2024", "--crate-type", "bin", "crates/%s/src/main.rs" % crate,
            "-C", "opt-level=0", "--out-dir", "$TARGET/debug/deps"]
    cmd = {"tool": "rustc", "args": args, "env": {"CARGO_MANIFEST_DIR": "$WS/crates/" + crate,
                                                  "CARGO_PKG_NAME": crate}, "cwd": "$WS"}
    return {"kind": "rustc", "cmd": cmd, "cmd_hash": H(cmd), "crate": crate, "status": 0,
            "outputs": {"$TARGET/debug/deps/%s-0123456789abcdef" % crate: sha256_bytes(elf)}, "depinfo": "",
            "depinfo_path": None, "depinfo_files": [], "env_deps": {}, "build_script_compile": False,
            "name": "rustc:%s:bin" % crate}


class BinInputs(unittest.TestCase):
    """CARGO_BIN_EXE_* binaries an integration test runs are part of the test node (key + T2 inputs)."""

    def test_bins_are_inputs_and_change_the_key(self):
        unit = test_unit()
        unit["cmd"]["env"]["CARGO_BIN_EXE_demo"] = "$TARGET/debug/demo"
        b = bin_unit()
        self.assertEqual(TN.bin_inputs(unit, [unit, b]),
                         [{"t": "file", "path": "$TARGET/debug/demo", "sha": sha256_bytes(b"\x7fELF demo server")}])
        self.assertEqual(TN.bin_inputs(test_unit(), [b]), [])           # a unit test runs no binary
        other = bin_unit(elf=b"\x7fELF changed main.rs")
        self.assertNotEqual(TN.bin_inputs(unit, [unit, b]), TN.bin_inputs(unit, [unit, other]))
        with self.assertRaises(TN.TestsError) as cm:
            TN.bin_inputs(unit, [unit])
        self.assertEqual(cm.exception.code, "tests_mismatch")
        self.assertIn("0 builds of bin demo", cm.exception.message)
        unit["cmd"]["env"]["CARGO_BIN_EXE_demo"] = "/abs/demo"
        with self.assertRaises(TN.TestsError):
            TN.bin_inputs(unit, [unit, b])


class Forwarder(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="pgs-", dir="/tmp")
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]

        def echo():
            while True:
                try:
                    c, _ = self.srv.accept()
                except OSError:
                    return

                def one(c=c):
                    with c:
                        while True:
                            b = c.recv(4096)
                            if not b:
                                return
                            c.sendall(b.upper())
                threading.Thread(target=one, daemon=True).start()
        threading.Thread(target=echo, daemon=True).start()

    def tearDown(self):
        self.srv.close()
        shutil.rmtree(self.d, ignore_errors=True)

    def test_unix_socket_reaches_the_one_tcp_server(self):
        fwd, url = PS.start_for("postgresql://mbs_t2_x:p%%40ss@127.0.0.1:%d/postgres" % self.port, self.d)
        try:
            self.assertEqual(url, "postgresql://mbs_t2_x:p%%40ss@%s/postgres" % PS.urllib.parse.quote(self.d, safe=""))
            self.assertTrue(os.path.exists(os.path.join(self.d, ".s.PGSQL.5432")))
            self.assertEqual(os.stat(os.path.join(self.d, ".s.PGSQL.5432")).st_mode & 0o777, 0o777)
            outs = []
            for msg in (b"hello", b"world"):
                c = socket.socket(socket.AF_UNIX)
                c.connect(os.path.join(self.d, ".s.PGSQL.5432"))
                c.sendall(msg)
                c.shutdown(socket.SHUT_WR)
                got = b""
                while True:
                    b = c.recv(4096)
                    if not b:
                        break
                    got += b
                c.close()
                outs.append(got)
            self.assertEqual(outs, [b"HELLO", b"WORLD"])
            self.assertEqual(fwd.stats()["connections"], 2)
            # what hypergoose's e2e harness does to the admin URL: replace the text after the last '/'
            base = url.rsplit("/", 1)[0]
            self.assertEqual(base + "/hg_e2e_1", url.replace("/postgres", "/hg_e2e_1"))
        finally:
            fwd.stop()
        self.assertFalse(os.path.exists(os.path.join(self.d, ".s.PGSQL.5432")))

    def test_bad_urls_and_unreachable_servers(self):
        for bad in ("", "mysql://u@h/d", "postgresql:///db", "postgresql://u@%2Ftmp/db"):
            with self.assertRaises(PS.PgSockError):
                PS.parse_url(bad)
        # a port nothing listens on (closing self.srv is not enough on Linux: the echo thread's blocked accept()
        # keeps the listener alive)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            dead = s.getsockname()[1]
        with self.assertRaises(PS.PgSockError) as cm:
            PS.start_for("postgresql://u:p@127.0.0.1:%d/postgres" % dead, self.d)
        self.assertIn("not reachable", str(cm.exception))


class JailArgv(unittest.TestCase):
    def test_loopback_only_for_test_nodes(self):
        try:
            plain = J.jail_argv(["/x"], {"A": "1"}, 60)
            lo = J.jail_argv(["/x"], {"A": "1"}, 60, loopback=True)
        except J.JailUnavailable:
            self.skipTest("no util-linux here")
        self.assertNotIn(J.LO_UP, plain)
        i = lo.index(J.LO_UP)
        self.assertEqual(lo[0], plain[0])
        self.assertIn("--net", lo[:i])                    # still a fresh network namespace
        self.assertTrue(lo[i + 1].endswith("setpriv"))    # lo goes up as root, then privileges are dropped
        self.assertEqual(lo[-2:], ["A=1", "/x"])


TEST_ELF = b"demo test harness"


class ExecTest(unittest.TestCase):
    """T2 `node-exec` on a test node: same repetitions + judgement as the recorder, verdicts by reproduction."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mbs-tx-", dir="/tmp")
        tmpl = with_tests(run={"services": ["postgres"], "env": {"PREV": "$FIXTURE/previous_bin",
                                                                 "DB": "$PG_ADMIN_URL"}})
        self.tmpl, _, self.nodes, _ = build(tmpl)
        self.t = by_name(self.nodes, "test:unit")
        self.tl = by_name(self.nodes, "testlist:unit")
        self.orig = X.Prep.check_toolchain
        X.Prep.check_toolchain = lambda self, *a, **k: None
        self.orig_git = X.Prep.git_input
        X.Prep.git_input = lambda self, path, oid, dest: self.__class__.__dict__  # tree checked elsewhere
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)

    def tearDown(self):
        X.Prep.check_toolchain = self.orig
        X.Prep.git_input = self.orig_git
        self.srv.close()
        shutil.rmtree(self.d, ignore_errors=True)

    def exec(self, node, fail=(), body=None, pg=True):
        seen = []

        def runner(argv, cwd, env, timeout):
            seen.append((argv, env, timeout))
            with open(argv[0], "rb") as f:
                assert f.read() == UNIT_ELF
            with open(env["PREV"], "rb") as f:
                assert f.read() == PREV
            assert env["DB"].startswith("postgresql://mbs_t2_r:pw@%2F")
            ok = tuple(x for x in LISTED if x not in fail)
            return (101 if fail else 0), pretty(ok=ok, failed=tuple(fail)).encode(), b"", False
        spec = {"node": node, "template": self.tmpl,
                "testlist": body if body is not None else TN.testlist_body(self.tl),
                "blobs": {sha256_bytes(UNIT_ELF): "https://s3/exe", sha256_bytes(PREV): "https://s3/prev"}}
        blobs = {"https://s3/exe": gzip.compress(UNIT_ELF), "https://s3/prev": PREV}
        roots = {k: os.path.join(self.d, k) for k in ("target", "cargo_home", "src", "cache")}
        roots["toolchain"] = os.path.join(self.d, "tc")
        env = {PS.ADMIN_ENV: "postgresql://mbs_t2_r:pw@127.0.0.1:%d/postgres" % self.srv.getsockname()[1]} \
            if pg else {}
        res = X.node_exec(spec, fetch=blobs.__getitem__, roots=roots, test_runner=runner, env=env,
                          fixture_dir=os.path.join(self.d, "fixtures"), sock_dir=os.path.join(self.d, "pg"))
        return res, seen

    def test_honest_pass_reproduces_deterministically(self):
        res, seen = self.exec(self.t)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["output"], self.t["output"])
        self.assertEqual(len(seen), 2)                    # repeat 2
        argv, env, timeout = seen[0]
        self.assertEqual(argv[1:], TN.run_argv(self.tmpl["tests"]["runs"][0]))
        self.assertEqual(timeout, 60)
        self.assertEqual(env["PREV"], os.path.join(self.d, "fixtures", "previous_bin"))
        self.assertNotIn(PS.ADMIN_ENV, env)               # the server URL never reaches the tests
        self.assertEqual(env["HOME"], env["TMPDIR"])
        res2, _ = self.exec(self.t)
        self.assertEqual(res2["output"], res["output"])  # nothing about timing or logs enters the output

    def test_forged_pass_of_a_failing_run_is_t2_mismatch_naming_the_test(self):
        res, _ = self.exec(self.t, fail=("tests::b",))
        self.assertFalse(res["ok"])
        self.assertEqual(res["err"], "t2_mismatch")
        import base64
        tail = base64.b64decode(res["tail_b64"]).decode()
        self.assertIn("tests did not pass in T2 (2 of 2 repetitions failed): tests::b", tail)

    def test_plan_list_must_hash_to_the_testlist_input(self):
        body = TN.testlist_body(self.tl)
        body["tests"] = ["tests::a"]                       # a shorter expected set than the verified listing
        res, _ = self.exec(self.t, body=body)
        self.assertEqual((res["ok"], res["err"]), (False, "inputs"))

    def test_no_postgres_is_infrastructure_not_a_verdict(self):
        res, _ = self.exec(self.t, pg=False)
        self.assertEqual((res["ok"], res["err"]), (False, "t2_error"))
        import base64
        self.assertIn("services_unavailable", base64.b64decode(res["tail_b64"]).decode())

    def test_run_spec_must_be_the_base_templates(self):
        forged = copy.deepcopy(self.t)
        forged["cmd"]["spec"] = "00" * 32
        res, _ = self.exec(forged)
        self.assertEqual((res["ok"], res["err"]), (False, "inputs"))


if __name__ == "__main__":
    unittest.main()
