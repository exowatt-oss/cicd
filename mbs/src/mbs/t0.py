"""T0 structural verification (CONTRACT §8.1 items 1/7/8/9 and §8.3), shared by the CLI (self-check) and
the cicd backend.  Every failure raises `Reject(tier, code, message)` with a §19 code."""
import fnmatch
import time

from mbs import PROTOCOL
from mbs import dagutil as D
from mbs import testnodes as TN
from mbs import wire
from mbs.common import H, cjson

TEMPLATE_KEYS = {"version", "platform", "image", "toolchain", "verus", "components", "workspace",
                 "workspace_extra_inputs", "cargo_env", "stages", "rustc", "build_script", "checks",
                 "release_artifact", "requires", "about", "tests"}
TEMPLATE_REQUIRED = ("version", "platform", "image", "toolchain", "workspace", "stages", "rustc", "build_script",
                     "checks", "cargo_env")
PLATFORM = "linux/amd64"


class Reject(Exception):
    def __init__(self, tier, code, message):
        super().__init__("%s %s: %s" % (tier, code, message))
        self.tier = tier
        self.code = code
        self.message = message


def _r(code, msg, tier="T0"):
    raise Reject(tier, code, msg)


def validate_template(template):
    if not isinstance(template, dict):
        _r("template_unknown_key", "the MBS template must be a JSON object")
    unknown = sorted(set(template) - TEMPLATE_KEYS)
    if unknown:
        _r("template_unknown_key", "unknown top-level key(s) in .mbs/pipeline.json: %s" % unknown)
    missing = [k for k in TEMPLATE_REQUIRED if k not in template]
    if missing:
        _r("template_unknown_key", "the MBS template is missing %s" % missing)
    if template["version"] != PROTOCOL:
        _r("template_unknown_key", "template version must be %r" % PROTOCOL)
    if template["platform"] != PLATFORM:
        _r("platform_unsupported", "MBS v1 templates must target linux/amd64")
    for chk in template["checks"]:
        if chk.get("kind") not in D.CHECK_KINDS:
            _r("unsupported_kind", "MBS v1 cannot verify %s nodes; keep them in normal CI" % chk.get("kind"))
    try:
        TN.validate(template)
    except TN.TestsError as e:
        _r(e.code, e.message)


def declared_toolchain(template):
    tc = template.get("toolchain") or {}
    verus = template.get("verus") or {}
    return {"toolchain_id": tc.get("toolchain_id"), "host_toolchain": tc.get("host_toolchain"),
            "hosttools": tc.get("hosttools"), "verus": verus.get("digest") if verus else None}


def check_token_static(token, template, pairs):
    """§8.1 items 1, 7, 8, 9 (token already schema-validated by mbs.token.parse_token)."""
    if token.get("v") != PROTOCOL:
        _r("bad_token", "token v must be %r" % PROTOCOL)
    if token.get("platform") != PLATFORM:
        _r("platform_unsupported", "MBS v1 records only in the linux/amd64 toolchain container; see `mbs doctor`")
    validate_template(template)
    if token.get("toolchain") != declared_toolchain(template):
        _r("toolchain_not_allowed", "token toolchain digests differ from the base template's declared digests")
    if token.get("all_pass") is not True:
        _r("outcome_failing", "the local run has failing nodes (all_pass=false)")
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        _r("dag_root", "duplicate node keys")
    if len(pairs) != token.get("nodes"):
        _r("dag_root", "token claims %s nodes, nodes_bin has %d" % (token.get("nodes"), len(pairs)))
    if wire.dag_root(pairs) != token.get("dag_root"):
        _r("dag_root", "dag_root of nodes_bin does not match the signed token")


def _forbidden(template, n):
    a = n["cmd"].get("args", [])
    s = " ".join(a)
    for f in template["rustc"].get("forbid_args", []):
        if (" " + f + " ") in (" " + s + " ") or any(x == f or x.startswith(f + "=") for x in a):
            _r("forbidden_flag", "forbidden flag %r in %s" % (f, D.node_name(n)))
    for i, x in enumerate(a):
        if x.startswith("-C") and (x[2:] if len(x) > 2 else (a[i + 1] if i + 1 < len(a) else "")).startswith(
                "incremental"):
            _r("forbidden_flag", "incremental compilation in %s" % D.node_name(n))


def t0b(token, template, template_blob, tree, nodes, frontier=None):
    """§8.3 for every node (hits use stored bodies). Returns
    {"blobs_needed": [sha...], "release": {...}|None, "kinds": {kind: n}, "tests": summary|None, "ms": float}.
    Test nodes are frontier nodes like any other (T2 re-runs an unseen one); testnodes.check is their cheap
    structural pre-filter."""
    t_start = time.time()
    validate_template(template)
    keys = set()
    for n in nodes:
        kind = n.get("kind")
        if kind not in D.NODE_KINDS:
            _r("unsupported_kind", "MBS v1 cannot verify %s nodes; keep them in normal CI" % kind)
        try:
            out = D.node_output(n)
            key = D.node_key(n)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            _r("output_payload", "node %s is malformed: %s" % (n.get("name"), e))
        if out != n.get("output"):
            _r("output_payload", "node %s output hash does not match its payload" % D.node_name(n))
        if key != n.get("key"):
            _r("key_payload", "node %s key does not match its command+inputs" % D.node_name(n))
        if key in keys:
            _r("dag_root", "duplicate node key %s" % key[:12])
        keys.add(key)
    if len(nodes) != token["nodes"] or D.dag_root(nodes) != token["dag_root"]:
        _r("dag_root", "node records do not hash to the signed dag_root")
    if D.outcome_root(nodes) != token["outcome_root"]:
        _r("dag_root", "outcome_root of the node records does not match the signed token")
    failed = [D.node_name(n) for n in nodes if n["status"] != 0]
    if failed:
        _r("outcome_failing", "failing nodes: %s" % ", ".join(failed[:5]))
    tdecl = declared_toolchain(template)
    head_info = D.workspace_info(tree, template)
    cargo = [n for n in nodes if n["kind"] in D.CARGO_KINDS]
    for n in cargo:
        _forbidden(template, n)
    git_ids = D.git_ids_for(tree, template, cargo)
    pin = D.plan_inputs(tree, template)
    res = D.InputResolver(template, head_info["lock"], git_ids, cargo, pin)
    errors = []
    tid = D.template_toolchain_ids(template)
    for n in cargo:
        exp = dict(n)
        res.fill(exp, errors, tid, tdecl["hosttools"])
        if sorted(map(cjson, exp["inputs"])) != sorted(map(cjson, n["inputs"])):
            _r("inputs", "%s claimed inputs differ from head-derived inputs" % D.node_name(n))
        if exp["toolchain"] != n.get("toolchain") or exp["hosttools"] != n.get("hosttools") or n.get("extra"):
            _r("toolchain_not_allowed", "%s toolchain/hosttools digest is not the template's" % D.node_name(n))
    if errors:
        _r("inputs", "; ".join(errors[:3]))
    # acyclic (producers by path / out_dir)
    prod = {}
    for n in cargo:
        for p in n.get("outputs", {}):
            prod[p] = n["key"]
        if n["kind"] == "build-run":
            prod[n["out_dir"]] = n["key"]
    graph = {n["key"]: {prod.get(i.get("path") or i.get("out_dir")) for i in n["inputs"]
                        if i["t"] in ("file", "run")} - {None} for n in cargo}
    state = {}
    for start in graph:
        if start in state:
            continue
        stack = [(start, iter(graph[start]))]
        state[start] = 1
        while stack:
            k, it = stack[-1]
            d = next(it, None)
            if d is None:
                state[k] = 2
                stack.pop()
                continue
            st = state.get(d)
            if st == 1:
                _r("cycle", "the node graph has a cycle")
            if st is None:
                state[d] = 1
                stack.append((d, iter(graph.get(d, ()))))
    # check nodes re-rendered from the base template + head tree
    exp_checks = {c["name"]: c for c in D.render_checks(template, tree, head_info)}
    got_checks = {n["name"]: n for n in nodes if n["kind"] in D.CHECK_KINDS}
    if set(exp_checks) - set(got_checks):
        _r("checks_missing", "required checks missing: %s" % sorted(set(exp_checks) - set(got_checks)))
    if set(got_checks) - set(exp_checks):
        _r("checks_differ", "checks not in the base template: %s" % sorted(set(got_checks) - set(exp_checks)))
    for name, c in exp_checks.items():
        g = got_checks[name]
        for f in ("kind", "cmd", "inputs", "toolchain", "extra"):
            if c.get(f) != g.get(f):
                _r("checks_differ", "%s %s differs from the base template rendering" % (name, f))
    # test runs (template `tests` block): structure + the pass-hash shape (T2 / the ledger are the proof)
    ledger_keys = None if frontier is None else {n["key"] for n in nodes if n["key"] not in frontier}
    tests = TN.check(template, tree, nodes, cargo, tdecl, _r, ledger_keys=ledger_keys)
    # plan node
    plans = [n for n in nodes if n["kind"] == "plan"]
    if len(plans) != 1:
        _r("plan", "exactly one plan node required (got %d)" % len(plans))
    plan = plans[0]
    exp = D.plan_node_skeleton(template, pin, template_blob, [n for n in cargo if n["kind"] == "build-run"])
    for f in ("cmd", "inputs", "toolchain", "hosttools", "extra"):
        if plan.get(f) != exp[f]:
            _r("plan", "plan node %s not derived from head + base template" % f)
    if sorted(plan["cmds"]) != sorted({n["cmd_hash"] for n in cargo}) or \
            any(H(n["cmd"]) != n["cmd_hash"] for n in cargo):
        _r("plan", "DAG cargo nodes != plan command set")
    # release artifact
    rel = token.get("release")
    ra = template.get("release_artifact")
    if ra:
        if not rel:
            _r("release", "the template requires a release artifact but the token has none")
        rn = [n for n in cargo if n["key"] == rel.get("node")]
        if not rn or rn[0]["kind"] != "rustc" or rn[0].get("crate") != ra["crate"] or \
                "bin" not in D.arg_values(rn[0]["cmd"]["args"], "--crate-type") or \
                rn[0]["outputs"].get(rel.get("path")) != rel.get("sha256") or not rel["path"].startswith(ra["dir"]):
            _r("release", "release artifact not produced by the template's release node")
    elif rel:
        _r("release", "the template declares no release artifact")
    # requires coverage
    stages = {s["name"] for s in D.cargo_stages(template)}
    check_names = list(got_checks) + [n["name"] for n in nodes if n["kind"] in D.TEST_KINDS]
    for req in template.get("requires", []):
        if req in stages:
            continue
        if not any(fnmatch.fnmatchcase(c, req) for c in check_names):
            _r("requires_missing", "required %r is covered by no node" % req)
    # blobs the verifier needs for frontier nodes
    fr = [n for n in nodes if frontier is None or n["key"] in frontier]
    runs = {n["out_dir"]: n for n in cargo if n["kind"] == "build-run"}
    need = []
    seen = set()
    for n in fr:
        for b in D.node_blobs(n) + D.input_blobs(n, runs) + D.tool_blobs(n, template):
            if b not in seen:
                seen.add(b)
                need.append(b)
    kinds = {}
    for n in nodes:
        kinds[n["kind"]] = kinds.get(n["kind"], 0) + 1
    return {"blobs_needed": need, "release": rel, "kinds": kinds, "tests": tests,
            "ms": round((time.time() - t_start) * 1000, 2)}
