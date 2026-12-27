"""Test runs as MBS nodes: the template's optional `tests` block (trusted code; part of the tooling digest).

For every run R of the base template:

* `testlist:R`: `<exe> --list --format terse <selection>` and the same with `--ignored`, in the pinned image,
  network off. Output = H({"status", "tests", "ignored"}); `tests` = listed minus ignored, both sorted. The list
  itself rides in the node record, so the server and `mbs status` can show the count and the names.
* `test:R`: the run's repetitions (`repeat`, at most `concurrency` at once, each under `timeout`). Every repetition
  must report exactly the testlist's expected set `ok` and nothing failed. Then
      output = H(["mbs-test-pass/1", <testlist output>, <run spec hash>])
  i.e. sha256 of the canonical JSON array `["mbs-test-pass/1","<64 hex>","<64 hex>"]`; otherwise status != 0
  and output = H({"status", "failure"}), which makes all_pass false.

Both are VERIFIED like every build node: a key already in the ledger is a hit (same test executable, same binaries
it runs, same listing, same run spec, same fixtures, same input trees, same toolchain); an unseen key is re-executed
by T2 (`mbs node-exec`, `exec_testlist` / `exec_test`: the same listing / repetition / judging code the recorder
runs, in the jail) and must reproduce its output before it is appended. A pass output does not depend on timing or
logs, so an honest pass reproduces exactly; a run that fails in T2 is a t2_mismatch naming the failing tests.
The server's T0 check (`check`) is a cheap structural pre-filter: both nodes derived from the BASE template and this
DAG, the test output in the shape of the pass hash. The executable and the binaries it runs
(CARGO_BIN_EXE_*) are outputs of ordinary rustc nodes of the DAG, verified like every other build node.
"""
import os
import re
import shutil
import tempfile
import time

from mbs import common as C

TEST_KINDS = ("testlist", "test")
PASS_TAG = "mbs-test-pass/1"
RUN_TAG = "mbs-test-run/1"
TESTS_KEYS = {"stage", "fixtures", "runs", "about"}
RUN_KEYS = {"name", "package", "target", "kind", "filter", "exact", "args", "env", "services", "repeat",
            "concurrency", "timeout", "inputs", "about"}
FIXTURE_KEYS = {"sha256", "url", "mirror", "mode", "about"}
UNIT_KINDS = ("lib", "bin", "test")
SERVICES = ("postgres",)
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
FIXTURE_REF_RE = re.compile(r"\$FIXTURE/([A-Za-z0-9][A-Za-z0-9._-]{0,63})")
# libtest flags a run may pass; selection flags are mirrored into the listing, output flags are ours
VALUE_FLAGS = ("--test-threads", "--skip")
BOOL_FLAGS = ("--include-ignored", "--ignored", "--show-output")
LIST_ENV = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": "/tmp", "TMPDIR": "/tmp"}
LIST_TIMEOUT = 300
MAX_NAMES = 500
FIXTURE_DIR = "/mbs/fixtures"
NOBODY = 65534
TAIL = 1500


class TestsError(ValueError):
    """The template's tests block or a recording does not fit the rules; `code` is a §19 reject code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# ------------------------------------------------------------------ template
def tests_block(template):
    return (template or {}).get("tests") or None


def runs(template):
    return list((tests_block(template) or {}).get("runs") or [])


def fixtures(template):
    return dict((tests_block(template) or {}).get("fixtures") or {})


def stage(template):
    t = tests_block(template)
    return t["stage"] if t else None


def fixture_mode(f):
    return f.get("mode") or "0644"


def _flag_pairs(args):
    """libtest args -> [(flag, value|None)]; raises ValueError on anything outside the allow-list."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if not isinstance(a, str):
            raise ValueError("args must be strings")
        name, eq, val = a.partition("=")
        if name in VALUE_FLAGS:
            if not eq:
                if i + 1 >= len(args):
                    raise ValueError("%s needs a value" % name)
                val = args[i + 1]
                i += 1
            if name == "--test-threads" and not re.match(r"^[1-9][0-9]{0,3}$", val):
                raise ValueError("--test-threads needs a positive integer")
            out.append((name, val))
        elif a in BOOL_FLAGS:
            out.append((a, None))
        else:
            raise ValueError("libtest flag %r is not allowed (allowed: %s; filters go in `filter`, --exact in "
                             "`exact`; MBS sets the output format)" % (a, ", ".join(VALUE_FLAGS + BOOL_FLAGS)))
        i += 1
    flags = [f for f, _ in out]
    if "--ignored" in flags and "--include-ignored" in flags:
        raise ValueError("--ignored and --include-ignored exclude each other")
    return out


def validate(template):
    """Structural rules for the `tests` block (raises TestsError("template_unknown_key", ...))."""
    t = template.get("tests")
    if t is None:
        return

    def bad(msg):
        raise TestsError("template_unknown_key", "tests: " + msg)
    if not isinstance(t, dict):
        bad("must be an object")
    unknown = sorted(set(t) - TESTS_KEYS)
    if unknown:
        bad("unknown key(s) %s" % unknown)
    st = t.get("stage")
    if not isinstance(st, dict) or not isinstance(st.get("name"), str) or not isinstance(st.get("args"), list) \
            or not all(isinstance(a, str) for a in st["args"]):
        bad("`stage` must be {name, args}")
    if st["name"] in {s.get("name") for s in template.get("stages") or []}:
        bad("stage name %r is already a template stage" % st["name"])
    a = st["args"]
    if not a or a[0] != "test" or "--no-run" not in a or not any(x.startswith("--message-format=json") for x in a):
        bad("`stage.args` must be `test … --no-run … --message-format=json…` (cargo builds, MBS runs)")
    fx = t.get("fixtures") or {}
    if not isinstance(fx, dict):
        bad("`fixtures` must be an object")
    for name, f in fx.items():
        if not NAME_RE.match(name) or not isinstance(f, dict):
            bad("fixture %r: bad name or not an object" % name)
        if sorted(set(f) - FIXTURE_KEYS):
            bad("fixture %r: unknown key(s) %s" % (name, sorted(set(f) - FIXTURE_KEYS)))
        if not re.match(r"^[0-9a-f]{64}$", str(f.get("sha256", ""))):
            bad("fixture %r: sha256 must be 64 lower-case hex" % name)
        for k in ("url", "mirror"):
            if f.get(k) is not None and not re.match(r"^https?://", str(f[k])):
                bad("fixture %r: %s must be an http(s) URL" % (name, k))
        if fixture_mode(f) not in ("0644", "0755"):
            bad("fixture %r: mode must be \"0644\" or \"0755\"" % name)
    rs = t.get("runs")
    if not isinstance(rs, list) or not rs:
        bad("`runs` must be a non-empty list")
    seen = set()
    keep = set(((template.get("rustc") or {}).get("keep")) or [])
    for r in rs:
        if not isinstance(r, dict):
            bad("every run must be an object")
        nm = r.get("name")
        if not isinstance(nm, str) or not NAME_RE.match(nm) or nm in seen:
            bad("run name %r: missing, malformed or duplicate" % nm)
        seen.add(nm)

        def rbad(msg):
            bad("run %s: %s" % (nm, msg))
        if sorted(set(r) - RUN_KEYS):
            rbad("unknown key(s) %s" % sorted(set(r) - RUN_KEYS))
        for k in ("package", "target"):
            if not isinstance(r.get(k), str) or not r[k]:
                rbad("`%s` is required" % k)
        if r.get("kind") is not None:
            if r["kind"] not in UNIT_KINDS:
                rbad("kind must be one of %s" % (UNIT_KINDS,))
            if not {"CARGO_BIN_NAME", "CARGO_TARGET_TMPDIR"} <= keep:
                rbad("`kind` needs CARGO_BIN_NAME and CARGO_TARGET_TMPDIR in rustc.keep (they tell the units apart)")
        for k in ("filter", "args", "inputs"):
            if r.get(k) is not None and (not isinstance(r[k], list) or not all(isinstance(x, str) for x in r[k])):
                rbad("`%s` must be a list of strings" % k)
        if any(x.startswith("-") for x in r.get("filter") or []):
            rbad("filters cannot start with '-' (flags go in `args`)")
        if r.get("exact") is not None and not isinstance(r["exact"], bool):
            rbad("`exact` must be true/false")
        try:
            _flag_pairs(r.get("args") or [])
        except ValueError as e:
            rbad(str(e))
        env = r.get("env") or {}
        if not isinstance(env, dict):
            rbad("`env` must be an object")
        svc = r.get("services") or []
        if not isinstance(svc, list) or any(s not in SERVICES for s in svc):
            rbad("services must be a subset of %s" % (SERVICES,))
        for k, v in env.items():
            if not ENV_RE.match(k) or k.startswith("MBS_") or not isinstance(v, str):
                rbad("env %r: bad name (MBS_* is reserved) or non-string value" % k)
            if "$PG_ADMIN_URL" in v and "postgres" not in svc:
                rbad("env %s uses $PG_ADMIN_URL but services lacks \"postgres\"" % k)
            for ref in FIXTURE_REF_RE.findall(v):
                if ref not in fx:
                    rbad("env %s refers to unknown fixture %r" % (k, ref))
        for k, lo, hi in (("repeat", 1, 100), ("concurrency", 1, 32), ("timeout", 1, 14400)):
            v = r.get(k)
            if v is not None and (not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi):
                rbad("`%s` must be an integer in %d..%d" % (k, lo, hi))


def norm_run(template, r):
    """The run with every default filled in (what the run spec hash covers)."""
    return {"name": r["name"], "package": r["package"], "target": r["target"], "kind": r.get("kind"),
            "filter": list(r.get("filter") or []), "exact": bool(r.get("exact")), "args": list(r.get("args") or []),
            "env": dict(r.get("env") or {}), "services": sorted(set(r.get("services") or [])),
            "repeat": int(r.get("repeat") or 1), "concurrency": int(r.get("concurrency") or 1),
            "timeout": int(r.get("timeout") or 900),
            "inputs": list(r["inputs"]) if r.get("inputs") is not None else [template["workspace"]]}


def run_spec_hash(template, r):
    """H of everything the base template says about how run r is built, selected and executed."""
    fx = {n: {"sha256": f["sha256"], "mode": fixture_mode(f)} for n, f in sorted(fixtures(template).items())}
    return C.H({"v": RUN_TAG, "run": norm_run(template, r), "fixtures": fx, "stage": list(stage(template)["args"])})


def pass_output(testlist_output, spec_hash):
    return C.H([PASS_TAG, testlist_output, spec_hash])


def list_selection(r):
    """Arguments that select tests, in a fixed order: filters, --exact, then every --skip."""
    sel = list(r.get("filter") or [])
    if r.get("exact"):
        sel.append("--exact")
    for f, v in _flag_pairs(r.get("args") or []):
        if f == "--skip":
            sel += ["--skip", v]
    return sel


def run_argv(r):
    """libtest arguments of one repetition (selection + the run's flags + MBS's output format)."""
    out = list(r.get("filter") or [])
    if r.get("exact"):
        out.append("--exact")
    for f, v in _flag_pairs(r.get("args") or []):
        out += [f, v] if v is not None else [f]
    return out + ["--format", "pretty", "--color", "never"]


def test_env(nr, toolchain, cwd, exe, pg_url, fixture_dir, tmp):
    """Environment of one repetition (recorder and T2): what `cargo test` gives a test binary (package dir, dylib
    path) plus the run's env with $PG_ADMIN_URL (the Unix-socket URL, mbs.pgsock) and $FIXTURE substituted."""
    path = "%s/bin:/usr/local/cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" % toolchain
    env = {"PATH": path,
           "HOME": tmp, "TMPDIR": tmp, "LC_ALL": "C", "CARGO_MANIFEST_DIR": cwd, "CARGO_PKG_NAME": nr["package"],
           "LD_LIBRARY_PATH": "%s:%s/lib" % (os.path.dirname(exe), toolchain)}
    for k, v in nr["env"].items():
        env[k] = v.replace("$PG_ADMIN_URL", pg_url or "").replace("$FIXTURE", fixture_dir)
    return env


def expected_set(listing, r):
    """The names that must report `ok`: listed minus ignored, all with --include-ignored, only ignored with
    --ignored."""
    flags = {f for f, _ in _flag_pairs(r.get("args") or [])}
    if "--ignored" in flags:
        return sorted(listing["ignored"])
    if "--include-ignored" in flags:
        return sorted(set(listing["tests"]) | set(listing["ignored"]))
    return sorted(listing["tests"])


def run_of(template, n):
    """The template run a test/testlist node belongs to (by name), or None."""
    name = (n.get("name") or "").split(":", 1)[-1]
    return next((r for r in runs(template) if r["name"] == name), None)


# ------------------------------------------------------------------ nodes
def node_output(n):
    if n["kind"] == "testlist":
        return C.H({"status": n["status"], "tests": n["tests"], "ignored": n["ignored"]})
    if n["status"] == 0:
        tl = [i for i in n["inputs"] if i.get("t") == "testlist"]
        if len(tl) != 1:
            raise ValueError("a test node needs exactly one testlist input")
        return pass_output(tl[0]["output"], n["cmd"]["spec"])
    return C.H({"status": n["status"], "failure": n.get("failure")})


def unit_kind(env):
    if env.get("CARGO_BIN_NAME"):
        return "bin"
    if "CARGO_TARGET_TMPDIR" in env:
        return "test"
    return "lib"


def _arg(args, flag):
    for i, a in enumerate(args):
        if a == flag and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(flag + "="):
            return a.split("=", 1)[1]
    return None


def producer(r, cargo):
    """(rustc node, executable path) of run r: the one `--test` rustc unit for package/target(/kind)."""
    crate = r["target"].replace("-", "_")
    cands = []
    for n in cargo:
        if n.get("kind") != "rustc":
            continue
        args = n["cmd"].get("args") or []
        env = n["cmd"].get("env") or {}
        if "--test" not in args or _arg(args, "--crate-name") != crate or env.get("CARGO_PKG_NAME") != r["package"]:
            continue
        if r.get("kind") and unit_kind(env) != r["kind"]:
            continue
        cands.append(n)
    what = "package %s target %s%s" % (r["package"], r["target"], " (%s)" % r["kind"] if r.get("kind") else "")
    if not cands:
        raise TestsError("tests_mismatch", "run %s: no rustc --test unit for %s in the DAG (did the test-build "
                                           "stage build it?)" % (r["name"], what))
    if len(cands) > 1:
        raise TestsError("tests_mismatch", "run %s: %d rustc --test units for %s; set the run's `kind` (lib, bin "
                                           "or test) to pick one" % (r["name"], len(cands), what))
    n = cands[0]
    exes = [p for p in n.get("outputs") or {} if re.match(r"^%s-[0-9a-f]+$" % re.escape(crate), p.rsplit("/", 1)[-1])]
    if len(exes) != 1:
        raise TestsError("tests_mismatch", "run %s: the --test unit of %s has %d executables"
                                           % (r["name"], what, len(exes)))
    return n, exes[0]


def bin_inputs(prod, cargo, run_name="?"):
    """File inputs for the binaries the test executable runs: every CARGO_BIN_EXE_<name> cargo compiled into it
    (an absolute path under $TARGET, e.g. $TARGET/debug/hypergoose) is the uplifted output of the package's `bin`
    rustc unit with that crate name in <dir>/deps. Their contents are part of the test node's key (a change to the
    binary alone must not be a ledger hit) and T2 puts them at those paths."""
    env = prod["cmd"].get("env") or {}
    pkg = env.get("CARGO_PKG_NAME")
    out = []
    for var, path in sorted(env.items()):
        if not var.startswith("CARGO_BIN_EXE_"):
            continue
        if not path.startswith("$TARGET/") or ".." in path.split("/"):
            raise TestsError("tests_mismatch", "run %s: %s=%s is not under $TARGET" % (run_name, var, path))
        crate = var[len("CARGO_BIN_EXE_"):].replace("-", "_")
        deps = path.rsplit("/", 1)[0] + "/deps"
        shas = set()
        for n in cargo:
            if n.get("kind") != "rustc":
                continue
            args = n["cmd"].get("args") or []
            if "--test" in args or _arg(args, "--crate-name") != crate or _arg(args, "--out-dir") != deps or \
                    (n["cmd"].get("env") or {}).get("CARGO_PKG_NAME") != pkg or \
                    "bin" not in [args[i + 1] for i, a in enumerate(args[:-1]) if a == "--crate-type"]:
                continue
            for p, sha in (n.get("outputs") or {}).items():
                if re.match(r"^%s/%s-[0-9a-f]+$" % (re.escape(deps), re.escape(crate)), p):
                    shas.add(sha)
        if len(shas) != 1:
            raise TestsError("tests_mismatch", "run %s: %s: %d builds of bin %s in %s in the DAG (need exactly one)"
                             % (run_name, var, len(shas), crate, deps))
        out.append({"t": "file", "path": path, "sha": shas.pop()})
    return out


def testlist_skeleton(template, r, cargo, toolchain_id, hosttools):
    prod, exe = producer(r, cargo)
    return {"kind": "testlist", "name": "testlist:" + r["name"],
            # `run` keeps two runs with the same selection (e.g. a journey repeated serially and concurrently)
            # from producing the same key: duplicate node keys are a dag_root reject.
            "cmd": {"tool": "libtest-list", "run": r["name"], "exe": exe, "cwd": (prod["cmd"].get("env") or {}).get(
                "CARGO_MANIFEST_DIR", "$WS"), "select": list_selection(r)},
            "inputs": [{"t": "file", "path": exe, "sha": prod["outputs"][exe]}],
            "toolchain": toolchain_id, "hosttools": hosttools, "extra": None}


def test_skeleton(template, r, tree, cargo, tl, toolchain_id, hosttools):
    prod, exe = producer(r, cargo)
    nr = norm_run(template, r)
    ins = [{"t": "file", "path": exe, "sha": prod["outputs"][exe]}] + bin_inputs(prod, cargo, r["name"]) + \
        [{"t": "testlist", "key": tl["key"], "output": tl["output"]}]
    ins += [{"t": "fixture", "name": n, "sha256": f["sha256"]} for n, f in sorted(fixtures(template).items())]
    ins += [{"t": "git", "path": p, "id": tree.blob_id(p)} for p in nr["inputs"]]
    return {"kind": "test", "name": "test:" + r["name"],
            "cmd": {"tool": "libtest", "exe": exe, "cwd": (prod["cmd"].get("env") or {}).get("CARGO_MANIFEST_DIR",
                                                                                              "$WS"),
                    "spec": run_spec_hash(template, r)},
            "inputs": ins, "toolchain": toolchain_id, "hosttools": hosttools, "extra": {"image": template["image"]}}


def finish_testlist(n, status, tests, ignored):
    n.update(status=status, tests=sorted(set(tests)), ignored=sorted(set(ignored)))
    n["output"] = node_output(n)
    return n


def finish_test(n, status, failure=None):
    n["status"] = status
    if status == 0:
        n.pop("failure", None)
    else:
        n["failure"] = failure or {"error": "not run"}
    n["output"] = node_output(n)
    return n


# ------------------------------------------------------------------ server-side check (T0b; constant per run)
def check(template, tree, nodes, cargo, tdecl, reject, ledger_keys=None):
    """Every template run has exactly its testlist + test node, both derived from the base template and this DAG,
    and every test node's output has the shape of its run's pass hash (a cheap pre-filter: the proof that the tests
    pass is a ledger hit or T2 reproducing the node). -> summary dict (None without a tests block).
    reject(code, message) raises."""
    tl_nodes = {n.get("name"): n for n in nodes if n.get("kind") == "testlist"}
    t_nodes = {n.get("name"): n for n in nodes if n.get("kind") == "test"}
    if len(tl_nodes) != sum(1 for n in nodes if n.get("kind") == "testlist") or \
            len(t_nodes) != sum(1 for n in nodes if n.get("kind") == "test"):
        reject("tests_mismatch", "duplicate test node names")
    if not tests_block(template):
        if tl_nodes or t_nodes:
            reject("tests_mismatch", "the DAG has test nodes but the base template has no tests block")
        return None
    rs = runs(template)
    want = {"testlist:" + r["name"] for r in rs} | {"test:" + r["name"] for r in rs}
    missing = sorted(want - set(tl_nodes) - set(t_nodes))
    if missing:
        reject("tests_missing", "test runs required by the base template have no node: %s" % ", ".join(missing[:6]))
    extra = sorted((set(tl_nodes) | set(t_nodes)) - want)
    if extra:
        reject("tests_mismatch", "test nodes not in the base template: %s" % ", ".join(extra[:6]))
    out_runs = []
    for r in rs:
        tl, t = tl_nodes["testlist:" + r["name"]], t_nodes["test:" + r["name"]]
        try:
            exp_tl = testlist_skeleton(template, r, cargo, tdecl["toolchain_id"], tdecl["hosttools"])
            exp_tl["key"], exp_tl["output"] = tl.get("key"), tl.get("output")
            exp_t = test_skeleton(template, r, tree, cargo, exp_tl, tdecl["toolchain_id"], tdecl["hosttools"])
        except TestsError as e:
            reject(e.code, e.message)
        for exp, got in ((exp_tl, tl), (exp_t, t)):
            for f in ("cmd", "inputs", "toolchain", "hosttools", "extra"):
                a, b = exp.get(f), got.get(f)
                if f == "inputs":
                    a, b = sorted(map(C.cjson, a or [])), sorted(map(C.cjson, b or []))
                if a != b:
                    reject("tests_mismatch", "%s %s is not derived from the base template + this DAG"
                           % (got.get("name"), f))
        spec = run_spec_hash(template, r)
        # one hash, from this DAG's listing and the base template's run spec (T2 / the ledger prove both)
        if t.get("status") != 0 or t.get("output") != pass_output(tl.get("output"), spec):
            reject("tests_mismatch", "%s: output %s is not the pass hash of %s under the base template's run spec"
                   % (t.get("name"), str(t.get("output"))[:12], tl.get("name")))
        exp_names = expected_set(tl, r)
        nr = norm_run(template, r)
        out_runs.append({"name": r["name"], "package": r["package"], "target": r["target"],
                         "expected": len(exp_names), "ignored": len(tl.get("ignored") or []),
                         "passed": len(exp_names), "repeat": nr["repeat"], "concurrency": nr["concurrency"],
                         "services": nr["services"], "testlist": tl["key"], "test": t["key"], "spec": spec,
                         "testlist_proof": None if ledger_keys is None else
                         ("ledger" if tl["key"] in ledger_keys else "t2"),
                         "test_proof": None if ledger_keys is None else
                         ("ledger" if t["key"] in ledger_keys else "t2"),
                         "names": exp_names[:MAX_NAMES], "names_truncated": len(exp_names) > MAX_NAMES})
    tnodes = [t_nodes["test:" + r["name"]] for r in rs]
    from mbs import wire
    return {"runs": out_runs, "expected": sum(x["expected"] for x in out_runs),
            "passed": sum(x["passed"] for x in out_runs),
            "root": wire.dag_root(sorted((n["key"], n["output"]) for n in tnodes))}


# ------------------------------------------------------------------ libtest output
_LIST_RE = re.compile(r"^(.+): (test|benchmark)$")
_RESULT_RE = re.compile(r"^test (.+?) \.\.\. (ok|FAILED|ignored(?:, .*)?)\s*$")
_SUMMARY_RE = re.compile(r"^test result: (ok|FAILED)\. (\d+) passed; (\d+) failed; (\d+) ignored")


def parse_list(text):
    return sorted({m.group(1) for m in map(_LIST_RE.match, text.splitlines()) if m})


def parse_run(text):
    """libtest pretty output -> {"ok", "failed", "ignored": sorted names, "summary": "ok"|"FAILED"|None}."""
    ok, failed, ignored, summary = set(), set(), set(), None
    for line in text.splitlines():
        m = _RESULT_RE.match(line)
        if m:
            name, res = m.group(1), m.group(2)
            (ok if res == "ok" else failed if res == "FAILED" else ignored).add(name)
            continue
        s = _SUMMARY_RE.match(line)
        if s:
            summary = s.group(1) if summary in (None, "ok") else summary
    return {"ok": sorted(ok), "failed": sorted(failed), "ignored": sorted(ignored), "summary": summary}


def judge(expected, reps):
    """reps: [{"exit", "ok", "failed", "ignored", "summary", "timeout"?, "error"?}] -> (status, failure|None).
    Every repetition must report exactly `expected` ok, nothing failed, exit 0 and a passing summary."""
    exp = set(expected)
    bad = []
    for i, rep in enumerate(reps):
        ok, failed = set(rep.get("ok") or []), set(rep.get("failed") or [])
        problems = {}
        if rep.get("error"):
            problems["error"] = str(rep["error"])[:300]
        if rep.get("timeout"):
            problems["timeout"] = True
        if rep.get("exit") != 0:
            problems["exit"] = rep.get("exit")
        if failed:
            problems["failed"] = sorted(failed)[:50]
        if ok != exp:
            if exp - ok:
                problems["missing"] = sorted(exp - ok)[:50]
            if ok - exp:
                problems["unexpected"] = sorted(ok - exp)[:50]
        if rep.get("summary") != "ok" and not problems:
            problems["summary"] = rep.get("summary") or "none"
        if problems:
            bad.append(dict(problems, rep=i + 1))
    if not reps:
        return 1, {"error": "no repetition ran"}
    if not bad:
        return 0, None
    names = sorted({x for b in bad for x in b.get("failed", []) + b.get("missing", [])})
    return 1, {"reps": len(reps), "failed_reps": len(bad), "tests": names[:50], "detail": bad[:5]}


def failing_names(n):
    f = n.get("failure") or {}
    return list(f.get("tests") or []) or ([f["error"]] if f.get("error") else [])


# ------------------------------------------------------------------ listing (recorder + T2 node-exec)
def list_tests(exe, cwd, select, runner, timeout=LIST_TIMEOUT):
    """-> (status, tests, ignored): `exe --list --format terse <select>` and the same with --ignored.
    runner(argv, cwd, env, timeout) -> (code, stdout bytes, stderr bytes)."""
    code1, out1, _ = runner([exe, "--list", "--format", "terse"] + list(select), cwd, dict(LIST_ENV), timeout)
    code2, out2, _ = runner([exe, "--list", "--format", "terse", "--ignored"] + list(select), cwd, dict(LIST_ENV),
                            timeout)
    listed = parse_list(out1.decode(errors="replace"))
    ign = parse_list(out2.decode(errors="replace"))
    status = code1 if code1 != 0 else code2
    return status, sorted(set(listed) - set(ign)), sorted(set(ign))


def exec_testlist(prep, runner, timeout=LIST_TIMEOUT):
    """T2 `node-exec` for a testlist node (prep = execnode.Prep of its node.json): check the toolchain digests,
    materialise the verified executable from its blob, list in the jail. -> (result node, log bytes)."""
    from mbs import execnode as X
    n = prep.node
    prep.check_toolchain()
    exe = prep.rt.denorm(n["cmd"]["exe"])
    if not n["cmd"]["exe"].startswith("$TARGET/") or ".." in n["cmd"]["exe"].split("/"):
        raise ValueError("inputs: test executable %s is not under $TARGET" % n["cmd"]["exe"])
    shas = [i["sha"] for i in n.get("inputs", []) if i.get("t") == "file" and i.get("path") == n["cmd"]["exe"]]
    if len(shas) != 1:
        raise ValueError("inputs: the testlist node must name its executable once")
    prep.put_file(shas[0], exe, executable=True)
    cwd = prep.rt.denorm(n["cmd"].get("cwd") or "$WS")
    if not cwd.startswith(prep.src):
        cwd = prep.src
    os.makedirs(cwd, exist_ok=True)
    if os.geteuid() == 0:
        X.chown_tree(prep.target)
        X.chown_tree(prep.src)
    t0 = time.time()
    status, tests, ignored = list_tests(exe, cwd, n["cmd"].get("select") or [], runner,
                                        timeout=min(LIST_TIMEOUT, int(timeout)))
    res = dict(n, status=status, tests=tests, ignored=ignored)
    note = "listed %d tests, %d ignored, exit %d in %.1fs" % (len(tests), len(ignored), status, time.time() - t0)
    return res, note.encode()


# ------------------------------------------------------------------ repetitions (recorder `record-tests` + T2 node-exec)
def run_repetitions(template, r, exe, cwd, toolchain, pg_url, runner, fixture_dir=FIXTURE_DIR, logdir=None,
                    tmp_root=None):
    """`repeat` processes of run r's test executable, at most `concurrency` at once, each with its own empty temp dir
    (HOME = TMPDIR, owned by the uid the tests run as) and the run's timeout. The recorder and T2 call exactly this;
    only `runner` differs (jail.test_runner_local / jail.test_runner_jailed).
    runner(argv, cwd, env, timeout) -> (exit, stdout, stderr, timed_out).
    -> {"reps": [parse_run + exit/secs/timeout (+ tail when it failed)], "secs": wall}."""
    from concurrent.futures import ThreadPoolExecutor
    nr = norm_run(template, r)
    argv = [exe] + run_argv(r)

    def one(i):
        tmp = tempfile.mkdtemp(prefix="mbs-test-%s-%d-" % (r["name"], i + 1), dir=tmp_root)
        if os.geteuid() == 0:
            os.chown(tmp, NOBODY, NOBODY)
        env = test_env(nr, toolchain, cwd, exe, pg_url, fixture_dir, tmp)
        t1 = time.time()
        try:
            code, so, se, timed_out = runner(argv, cwd, env, nr["timeout"])
        except Exception as e:  # noqa: BLE001 - a repetition that cannot start is a failing repetition
            return {"exit": -1, "error": "%s: %s" % (type(e).__name__, str(e)[:300]), "secs": 0.0, "ok": [],
                    "failed": [], "ignored": [], "summary": None}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        rep = parse_run(so.decode(errors="replace"))
        rep.update(exit=code, secs=round(time.time() - t1, 2), timeout=bool(timed_out))
        if logdir:
            try:
                with open(os.path.join(logdir, "test-%s-%d.log" % (r["name"], i + 1)), "wb") as f:
                    f.write(b"$ " + " ".join(argv).encode() + b"\n" + so + b"\n--- stderr ---\n" + se)
            except OSError:
                pass
        if code != 0 or rep["failed"] or timed_out:
            rep["tail"] = (so[-TAIL:] + b"\n--- stderr ---\n" + se[-TAIL:]).decode(errors="replace")
        return rep
    t0 = time.time()
    with ThreadPoolExecutor(max(1, min(nr["concurrency"], nr["repeat"]))) as ex:
        reps = list(ex.map(one, range(nr["repeat"])))
    return {"reps": reps, "secs": round(time.time() - t0, 2)}


def node_budget_s(template, r):
    """Wall budget of a test node in T2: every wave of repetitions at its timeout, plus prep."""
    nr = norm_run(template, r)
    waves = -(-nr["repeat"] // max(1, min(nr["concurrency"], nr["repeat"])))
    return waves * nr["timeout"] + 900


def testlist_body(listing):
    """The part of a testlist node its output covers (the T2 plan ships it with every test node)."""
    return {"status": listing["status"], "tests": list(listing["tests"]), "ignored": list(listing["ignored"])}


def _target_path(prep, path, what):
    if not path.startswith("$TARGET/") or ".." in path.split("/"):
        raise ValueError("inputs: %s %s is not under $TARGET" % (what, path))
    return prep.rt.denorm(path)


def exec_test(prep, runner, pg_admin_url=None, fixture_dir=FIXTURE_DIR, sock_dir=None):
    """T2 `node-exec` for a test node (prep = execnode.Prep of its node.json). Trusted prep (network): toolchain
    digests, the test executable + the binaries it runs from their blobs, the fixtures (sha256-checked), the run's
    input trees (git ids checked), the expected set from the testlist body the plan carries (it must hash to the
    node's testlist input), and for `services: ["postgres"]` the Unix-socket forwarder to the PostgreSQL server
    ci-dagger provided ($MBS_PG_ADMIN_URL: a throwaway role on the engine VM's native server). Then the run's
    repetitions in the jail and the same judgement as the recorder. -> (result node, log bytes)."""
    from mbs import execnode as X
    from mbs import pgsock
    n = prep.node
    tmpl = prep.template
    r = run_of(tmpl, n)
    if r is None or n.get("name") != "test:" + r["name"] or n["cmd"].get("spec") != run_spec_hash(tmpl, r):
        raise ValueError("inputs: %s is not a run of the base template (run spec differs)" % n.get("name"))
    nr = norm_run(tmpl, r)
    prep.check_toolchain()
    tl_in = [i for i in n.get("inputs", []) if i.get("t") == "testlist"]
    body = prep.spec.get("testlist")
    if len(tl_in) != 1 or not isinstance(body, dict) or C.H(testlist_body(body)) != tl_in[0]["output"]:
        raise ValueError("inputs: the plan's test list does not hash to the node's testlist input")
    exe = _target_path(prep, n["cmd"]["exe"], "test executable")
    files = [i for i in n.get("inputs", []) if i.get("t") == "file"]
    if sum(1 for i in files if i["path"] == n["cmd"]["exe"]) != 1:
        raise ValueError("inputs: the test node must name its executable once")
    for i in files:
        prep.put_file(i["sha"], _target_path(prep, i["path"], "binary"), executable=True)
    fx = fixtures(tmpl)
    if os.path.isdir(fixture_dir):
        shutil.rmtree(fixture_dir)
    os.makedirs(fixture_dir, mode=0o755)
    for i in n.get("inputs", []):
        if i.get("t") == "fixture":
            f = fx.get(i.get("name"))
            if f is None or f["sha256"] != i.get("sha256"):
                raise ValueError("inputs: fixture %s is not the base template's" % i.get("name"))
            dst = os.path.join(fixture_dir, i["name"])
            prep.put_file(i["sha256"], dst, executable=fixture_mode(f) == "0755")
        elif i.get("t") == "git":
            prep.git_input(i["path"], i["id"], prep.src)
    cwd = prep.rt.denorm(n["cmd"].get("cwd") or "$WS")
    if not cwd.startswith(prep.src):
        cwd = prep.src
    os.makedirs(cwd, exist_ok=True)
    os.makedirs(os.path.join(prep.target, "tmp"), exist_ok=True)   # CARGO_TARGET_TMPDIR of integration tests
    if os.geteuid() == 0:
        X.chown_tree(prep.target)
        X.chown_tree(prep.src)
    fwd, url, log = None, None, b""
    if "postgres" in nr["services"]:
        if not pg_admin_url:
            raise RuntimeError("services_unavailable: the run needs PostgreSQL but the T2 runner provided none "
                               "($%s; ci-dagger mbs-verify --pg-admin-url)" % pgsock.ADMIN_ENV)
        try:
            fwd, url = pgsock.start_for(pg_admin_url, sock_dir or pgsock.SOCK_DIR)
        except pgsock.PgSockError as e:
            raise RuntimeError("services_unavailable: %s" % e) from None
    try:
        res = run_repetitions(tmpl, r, exe, cwd, prep.toolchain, url, runner, fixture_dir=fixture_dir)
    finally:
        if fwd is not None:
            fwd.stop()
            log += ("postgres via %s: %s\n" % (fwd.path, fwd.stats())).encode()
    status, failure = judge(expected_set(body, r), res["reps"])
    out = finish_test(dict(n), status, failure)
    out["reps"] = [{"exit": x.get("exit"), "secs": x.get("secs"), "ok": len(x.get("ok") or []),
                    "failed": len(x.get("failed") or [])} for x in res["reps"]]
    log += ("%d repetition(s) in %.1fs: %s\n" % (len(res["reps"]), res["secs"], "pass" if status == 0 else "FAIL")
            ).encode()
    for x in res["reps"]:
        if x.get("tail"):
            log += x["tail"].encode()[-TAIL:] + b"\n"
    return out, log
