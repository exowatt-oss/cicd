"""Golden renderings of the real bingo / hypergoose MBS templates over their head trees (fixtures/ws/).

`render(name)` -> {label: hash} of everything a ledger entry depends on: members, check nodes, plan inputs, a
synthetic cargo DAG's input lists / keys / outputs (workspace + registry crates, build script + run, --extern, an
include_str! read), test nodes, dag/outcome roots, T2 source sets, the ws-skeleton and plan path lists, token bytes.

fixtures/ws/golden.json was written by this module running on the code BEFORE root-workspace support (cicd main
64cd231): `PYTHONPATH=<that mbs/src> python3 tests/wsgolden.py --write`. Never regenerate it to make a test pass:
a changed hash orphans the bingo/hypergoose ledger entries. pipeline_root covers the tooling digest (the sources of
dagutil/execnode/wrapper/testnodes), so render pins that digest to a constant and compares the rest byte for byte."""
import base64
import gzip
import io
import json
import os
import shutil
import sys
import tarfile
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
FIX = os.path.join(HERE, "fixtures", "ws")
REPOS = ("bingo", "hypergoose")
PINNED_TOOLING = "70" * 32
REGISTRY = "$CARGO_HOME/registry/src/index.crates.io-1949cf8c6b5b557f"


def load(name):
    """-> (template, template bytes, ListingTree, {path: bytes} of the fetched blobs, fixture dict)."""
    from mbs.tree import ListingTree
    with open(os.path.join(FIX, "%s.pipeline.json" % name), "rb") as f:
        tb = f.read()
    with open(os.path.join(FIX, "%s.tree.json.gz" % name), "rb") as f:
        fx = json.loads(gzip.decompress(f.read()))
    blobs = {s: base64.b64decode(b) for s, b in fx["blobs"].items()}
    ents = {"": ("040000", fx["tree"])}
    for p, mode, sha in fx["entries"]:
        ents[p] = (mode, sha)
    return json.loads(tb), tb, ListingTree(ents, lambda s: blobs[s]), blobs, fx


def _rustc(kind, crate, md, src, ctype, meta, out_dir, outputs, reads, extern=(), env=None, test=False, bsc=False):
    from mbs.common import H
    args = ["--crate-name", crate, "--edition=2024", src] + (["--test"] if test else ["--crate-type", ctype])
    args += ["-C", "metadata=" + meta, "--out-dir", out_dir]
    for e in extern:
        args += ["--extern", e]
    cmd = {"tool": "clippy-driver" if kind == "clippy" else "rustc", "args": args,
           "env": dict({"CARGO_MANIFEST_DIR": md, "CARGO_PKG_NAME": crate.replace("_", "-")}, **(env or {})),
           "cwd": md if md.startswith("$CARGO_HOME") else "$WS"}
    return {"kind": kind, "cmd": cmd, "cmd_hash": H(cmd), "crate": crate, "status": 0, "outputs": outputs,
            "depinfo": "", "depinfo_path": None, "depinfo_files": list(reads), "env_deps": {},
            "build_script_compile": bsc, "name": "%s:%s:%s" % (kind, crate, meta)}


def _sha(s):
    from mbs.common import sha256_bytes
    return sha256_bytes(s.encode())


def cargo_dag(template, tree, info):
    """A small honest cargo DAG over the real members (core = the one without a bin, main = the other)."""
    from mbs import dagutil as D
    from mbs.common import H
    ws = template["workspace"]
    members = sorted(info["members"], key=lambda m: m["name"])
    core = [m for m in members if not any(r.endswith("main.rs") for r in m["roots"])][0]
    main = [m for m in members if m is not core][0]
    lock = sorted((k for k, ck in info["lock"].items() if ck))[:2]

    def rel(p):  # runs on the pre-patch code too: no new helpers here
        return p[len(ws) + 1:]

    def rs(m, n=3):
        return [rel(p) for p in tree.ls(m["dir"]) if p.endswith(".rs")][:n]
    extra = sorted(p for p in tree.ls(ws) if not p.startswith(ws + "/crates/") and not p.startswith(
        tuple(x + "/" for x in template["workspace_extra_inputs"])) and p not in template["workspace_extra_inputs"])
    sqlx = ["$WS/" + rel(p) for p in tree.ls(ws + "/.sqlx")][:1]
    deps, rdeps = "$TARGET/debug/deps", "$TARGET/release/deps"
    nodes = []
    regs = []
    for i, (name, ver) in enumerate(lock):
        cn = name.replace("-", "_")
        md = "%s/%s-%s" % (REGISTRY, name, ver)
        out = "%s/lib%s-a%d.rlib" % (deps, cn, i)
        nodes.append(_rustc("rustc", cn, md, "src/lib.rs", "lib", "a%d" % i, deps, {out: _sha(out)}, ["src/lib.rs"]))
        regs.append("%s=%s" % (cn, out))
    cmd_ = core["name"].replace("-", "_")
    bdir = "$TARGET/debug/build/%s-b0" % core["name"]
    bbin = bdir + "/build_script_build-b0"
    nodes.append(_rustc("rustc", "build_script_build", "$WS/" + rel(core["dir"]), rel(core["dir"]) + "/build.rs",
                        "bin", "b0", bdir, {bbin: _sha(bbin)}, [rel(core["dir"]) + "/build.rs"], bsc=True))
    od = "$TARGET/debug/build/%s-c0/out" % core["name"]
    run_cmd = {"tool": "build-script", "bin": bbin, "cwd": "$WS/" + rel(core["dir"]),
               "env": {"CARGO_MANIFEST_DIR": "$WS/" + rel(core["dir"]), "OUT_DIR": od}}
    nodes.append({"kind": "build-run", "cmd": run_cmd, "cmd_hash": H(run_cmd), "status": 0, "out_dir": od,
                  "files": {"gen.rs": _sha("gen")}, "stdout": "cargo:rerun-if-changed=build.rs\n",
                  "name": "run:" + od})
    core_out = "%s/lib%s-c1.rlib" % (deps, cmd_)
    nodes.append(_rustc("rustc", cmd_, "$WS/" + rel(core["dir"]), core["roots"][0], "lib", "c1", deps,
                        {core_out: _sha(core_out)}, rs(core) + [od + "/gen.rs"] + ["$WS/" + rel(extra[0])] + sqlx,
                        extern=regs[:1], env={"OUT_DIR": od}))
    mn = main["name"].replace("-", "_")
    mroot = [r for r in main["roots"] if r.endswith("main.rs")][0]
    for kind, meta, out_dir in (("rustc", "d1", deps), ("rustc", "d2", rdeps), ("clippy", "d3", deps)):
        out = "%s/%s-%s" % (out_dir, mn, meta) if kind == "rustc" else "%s/lib%s-%s.rmeta" % (out_dir, mn, meta)
        nodes.append(_rustc(kind, mn, "$WS/" + rel(main["dir"]), mroot, "bin", meta, out_dir, {out: _sha(out)},
                            rs(main), extern=["%s=%s" % (cmd_, core_out)] + regs[1:]))
    tests = (template.get("tests") or {}).get("runs") or []
    for t in sorted({(r["package"], r["target"]) for r in tests}):
        tn = t[1].replace("-", "_")
        out = "%s/%s-0123456789abcdef" % (deps, tn)
        nodes.append(_rustc("rustc", tn, "$WS/" + rel(main["dir"]), rel(main["dir"]) + "/tests/%s.rs" % t[1], "bin",
                            "t1", deps, {out: _sha(out)}, rs(main, 1), extern=["%s=%s" % (cmd_, core_out)],
                            env={"CARGO_PKG_NAME": t[0], "CARGO_TARGET_TMPDIR": "$TARGET/tmp",
                                 "CARGO_BIN_EXE_" + main["name"]: "$TARGET/debug/" + main["name"]}, test=True))
    for n in nodes:
        n["output"] = D.node_output(n)
    return nodes


def dag(template, tree, blob):
    from mbs import dagutil as D
    from mbs import testnodes as TN
    tc = template["toolchain"]
    info = D.workspace_info(tree, template)
    cargo = cargo_dag(template, tree, info)
    pin = D.plan_inputs(tree, template)
    res = D.InputResolver(template, info["lock"], D.git_ids_for(tree, template, cargo), cargo, pin)
    errors = []
    for n in cargo:
        res.fill(n, errors, D.template_toolchain_ids(template), tc["hosttools"])
        n["key"] = D.node_key(n)
    if errors:
        raise AssertionError(errors)
    checks = D.render_checks(template, tree, info)
    for c in checks:
        c.update(status=0, summary="ok")
        c["output"] = D.node_output(c)
        c["key"] = D.node_key(c)
    plan = D.plan_node_skeleton(template, pin, blob, [n for n in cargo if n["kind"] == "build-run"])
    plan.update(status=0, cmds=sorted(n["cmd_hash"] for n in cargo))
    plan["output"] = D.node_output(plan)
    plan["key"] = D.node_key(plan)
    tnodes = []
    for r in TN.runs(template):
        tl = TN.finish_testlist(TN.testlist_skeleton(template, r, cargo, tc["toolchain_id"], tc["hosttools"]), 0,
                                ["j6_access_diagnostics_and_semantic_outcomes", "j7_app_binding_grant_key_delivery_and_"
                                 "recovery"], [])
        tl["key"] = D.node_key(tl)
        t = TN.finish_test(TN.test_skeleton(template, r, tree, cargo, tl, tc["toolchain_id"], tc["hosttools"]), 0)
        t["key"] = D.node_key(t)
        tnodes += [tl, t]
    return info, pin, cargo, checks, plan, tnodes


def token(template, tree, blob, nodes):
    from mbs import dagutil as D
    from mbs import t0 as T0
    ra = template["release_artifact"]
    rel = [n for n in nodes if n.get("crate") == ra["crate"] and n["kind"] == "rustc" and
           any(p.startswith(ra["dir"]) for p in n["outputs"])][0]
    p, s = sorted(rel["outputs"].items())[0]
    return {"v": "mbs/1", "repo": "Exowatt-Labs/x", "pr": 7, "ref": None, "head": "aa" * 20,
            "tree": tree.blob_id(""), "base_ref": "main", "base_commit": "bb" * 20, "template_blob": blob,
            "pipeline_root": D.pipeline_root(blob), "platform": "linux/amd64",
            "toolchain": T0.declared_toolchain(template), "dag_root": D.dag_root(nodes),
            "outcome_root": D.outcome_root(nodes), "nodes": len(nodes), "all_pass": True,
            "release": {"path": p, "sha256": s, "node": rel["key"], "size": 9}, "signer": "astherath",
            "client": "mbs/1.0.0", "created_at": "2026-11-13T00:00:00Z", "nonce": "cd" * 16}


def tarball(fx, blobs, top="repo-0123abc"):
    """GitHub-style head tarball: every listed path (blobs we hold get their content, the rest are empty)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo(top)
        ti.type, ti.mode = tarfile.DIRTYPE, 0o755
        tf.addfile(ti)
        for p, mode, sha in sorted(fx["entries"]):
            ti = tarfile.TarInfo(top + "/" + p)
            if mode.startswith("04"):
                ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                tf.addfile(ti)
                continue
            data = blobs.get(sha, b"")
            ti.size, ti.mode = len(data), 0o755 if mode == "100755" else 0o644
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def t2_paths(template, fx, blobs, pin):
    """T2 Prep over the tarball: the ws-skeleton (crate nodes) and the plan node's path list."""
    from mbs import execnode as EX
    from mbs.common import H
    tb = tarball(fx, blobs)
    d = tempfile.mkdtemp(prefix="mbs-wsgolden-")
    try:
        out = {}
        for what in ("skeleton", "plan"):
            roots = {k: os.path.join(d, what, k) for k in ("src", "target", "cargo_home", "cache", "toolchain")}
            spec = {"template": template, "node": {"kind": "guard"}, "source": {"url": "x"}, "crates": []}
            prep = EX.Prep(spec, fetch=lambda url, **kw: tb, roots=roots)
            if what == "skeleton":
                prep.skeleton({"manifests": pin["manifests"], "paths": pin["paths"]})
            else:
                prep.extract(template["workspace"], prep.src)
                names = sorted(prep.ws_files())
                if H(names) != pin["paths"]:
                    raise AssertionError("plan path list differs from plan_inputs")
            files = []
            for dp, _, fns in os.walk(prep.src):
                for fn in fns:
                    p = os.path.join(dp, fn)
                    with open(p, "rb") as f:
                        files.append([os.path.relpath(p, prep.src), H(f.read().decode("latin-1"))])
            out[what] = H(sorted(files))
        return out
    finally:
        shutil.rmtree(d, ignore_errors=True)


def render(name):
    from mbs import dagutil as D
    from mbs import execnode as EX
    from mbs import t0 as T0
    from mbs import token as T
    from mbs.common import H, git_blob_id, sha256_bytes
    template, tb, tree, blobs, fx = load(name)
    blob = git_blob_id(tb)
    saved = D._TOOLING
    D._TOOLING = PINNED_TOOLING
    try:
        info, pin, cargo, checks, plan, tnodes = dag(template, tree, blob)
        nodes = cargo + checks + [plan] + tnodes
        tok = token(template, tree, blob, nodes)
        T0.check_token_static(tok, template, D.pairs_of(nodes))
        t0 = T0.t0b(tok, template, blob, tree, nodes)
        t0.pop("ms")
        out = {"members": H(info["members"]), "lock": H(sorted([list(k), v] for k, v in info["lock"].items())),
               "plan_inputs": H(pin), "plan_key": plan["key"], "plan_output": plan["output"],
               "git_paths": H(D.git_paths_needed(template, cargo)),
               "dag_root": D.dag_root(nodes), "outcome_root": D.outcome_root(nodes),
               "pipeline_root": tok["pipeline_root"], "token": sha256_bytes(T.build_token(tok)), "t0b": H(t0),
               "source_sets": H(EX.source_sets(nodes, tree.blob_id, template["workspace"]))}
        for n in checks + tnodes:
            out["node " + n["name"]] = H([n["key"], n["output"], n["cmd"], n["inputs"]])
        for n in cargo:
            out["node " + n["name"]] = H([n["key"], n["output"], n["inputs"]])
        out.update(("t2 " + k, v) for k, v in t2_paths(template, fx, blobs, pin).items())
        return out
    finally:
        D._TOOLING = saved


def render_synth():
    """tests/synth.py's backend/ workspace (the root-workspace test renders it at the repo root too)."""
    import synth
    from mbs import dagutil as D
    from mbs import token as T
    from mbs.common import H, sha256_bytes
    saved = D._TOOLING
    D._TOOLING = PINNED_TOOLING
    try:
        tmpl, tree, nodes, tok = synth.build()
        return {"dag_root": D.dag_root(nodes), "token": sha256_bytes(T.build_token(tok)),
                "nodes": H([[n["name"], n["key"], n["output"], n["inputs"]] for n in nodes])}
    finally:
        D._TOOLING = saved


def main(argv):
    import types
    sys.modules.setdefault("_paths", types.ModuleType("_paths"))  # keep the mbs on PYTHONPATH (pre-patch code)
    import mbs
    sys.stderr.write("rendering with %s\n" % os.path.dirname(mbs.__file__))
    golden = {name: render(name) for name in REPOS}
    golden["synth-backend"] = render_synth()
    text = json.dumps(golden, indent=1, sort_keys=True) + "\n"
    if "--write" in argv:
        with open(os.path.join(FIX, "golden.json"), "w") as f:
            f.write(text)
    sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
