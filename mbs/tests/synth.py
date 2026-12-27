"""A tiny synthetic MBS workspace (no git, no toolchain): ListingTree + v1 template + an honest node DAG.
Used by the CI-safe T0 tests; mirrors the structure of a real bingo recording."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import copy
import hashlib

from mbs import dagutil as D
from mbs.common import H, git_blob_id, sha256_bytes
from mbs.tree import ListingTree

TC = "11" * 32
HOST = "22" * 32
HT = "33" * 32
VERUS = "44" * 32

FILES = {
    "README.md": b"demo\n",
    "scripts/no-python.sh": b"#!/bin/sh\necho ok\n",
    "backend/Cargo.toml": b'[workspace]\nresolver = "3"\nmembers = ["crates/demo", "crates/app"]\n\n'
                          b'[workspace.package]\nedition = "2024"\n',
    "backend/Cargo.lock": b'version = 4\n\n[[package]]\nname = "app"\nversion = "0.1.0"\n\n'
                          b'[[package]]\nname = "demo"\nversion = "0.1.0"\n\n'
                          b'[[package]]\nname = "itoa"\nversion = "1.0.15"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\n'
                          b'checksum = "4a5f13b858c8d314ee3e8f639011f7ccefe71f97f96e50151fb991f267928e2c"\n',
    "backend/rustfmt.toml": b'edition = "2024"\n',
    "backend/crates/demo/Cargo.toml": b'[package]\nname = "demo"\nversion = "0.1.0"\nedition.workspace = true\n',
    "backend/crates/demo/src/lib.rs": b"pub fn f() -> u32 { 1 }\n",
    "backend/crates/app/Cargo.toml": b'[package]\nname = "app"\nversion = "0.1.0"\nedition.workspace = true\n',
    "backend/crates/app/src/main.rs": b"fn main() { println!(\"{}\", demo::f()); }\n",
}

TEMPLATE = {
    "version": "mbs/1", "platform": "linux/amd64",
    "image": "public.ecr.aws/docker/library/rust:1.99.1-bookworm@sha256:" + "ab" * 32,
    "toolchain": {"rust": "1.99.1", "target": "x86_64-unknown-linux-gnu", "toolchain_id": TC,
                  "host_toolchain": HOST, "hosttools": HT},
    "verus": {"version": "0.2026.10.23.32dede6", "asset_sha256": "55" * 32, "rust_toolchain": "1.99.1",
              "digest": VERUS},
    "components": ["clippy", "rustfmt"],
    "workspace": "backend", "workspace_extra_inputs": ["backend/Cargo.toml", "backend/Cargo.lock"],
    "cargo_env": {"CARGO_INCREMENTAL": "0"},
    "stages": [{"name": "build", "args": ["build", "--release", "--locked", "--offline"]}],
    "rustc": {"keep": ["CARGO_MANIFEST_DIR"], "keep_prefixes": ["CARGO_PKG_"], "set": {"LC_ALL": "C"},
              "append_args": [], "forbid_args": ["-C incremental", "-Z", "--cap-lints=warn"]},
    "build_script": {"keep": ["OUT_DIR"], "set": {}},
    "checks": [
        {"name": "guard", "kind": "guard", "inputs": [""], "cwd": "", "cmd": ["bash", "scripts/no-python.sh"]},
        {"name": "fmt:{pkg}", "kind": "fmt", "per_package": True, "inputs": ["{pkgdir}", "backend/rustfmt.toml"],
         "cwd": "backend", "cmd": ["$TOOLCHAIN/bin/rustfmt", "--check", "--edition", "{edition}", "{roots}"]},
        {"name": "verus:demo", "kind": "verus", "inputs": ["backend/crates/demo"], "cwd": "backend",
         "cmd": ["$VERUS/verus", "crates/demo/src/lib.rs", "--crate-type=lib"]},
    ],
    "release_artifact": {"stage": "build", "crate": "app", "dir": "$TARGET/release/deps/"},
    "requires": ["guard", "fmt:*", "build", "verus:demo"],
}


def _tree_id(files, prefix):
    """git tree object id of the directory `prefix` ("" = root) of a {path: bytes} map."""
    entries = {}
    pre = prefix + "/" if prefix else ""
    for p in files:
        if not p.startswith(pre):
            continue
        rest = p[len(pre):]
        name, _, sub = rest.partition("/")
        if sub:
            entries[name] = ("40000", _tree_id(files, pre + name), True)
        else:
            mode = "100755" if p.endswith(".sh") else "100644"
            entries[name] = (mode, git_blob_id(files[p]), False)
    body = b"".join(m.encode() + b" " + n.encode() + b"\0" + bytes.fromhex(h)
                    for n, (m, h, _) in sorted(entries.items(), key=lambda kv: kv[0] + ("/" if kv[1][2] else "")))
    return hashlib.sha1(b"tree %d\0" % len(body) + body).hexdigest()


def listing(files=None):
    files = files if files is not None else FILES
    entries = {"": ("040000", _tree_id(files, ""))}
    for p, data in files.items():
        entries[p] = ("100755" if p.endswith(".sh") else "100644", git_blob_id(data))
        parts = p.split("/")
        for i in range(1, len(parts)):
            d = "/".join(parts[:i])
            entries[d] = ("040000", _tree_id(files, d))
    by_sha = {git_blob_id(v): v for v in files.values()}
    return ListingTree(entries, lambda sha: by_sha[sha])


def _rustc(crate, crate_type, outputs, reads, extern=None, opt="opt-level=3"):
    args = ["--crate-name", crate, "--edition=2024", "crates/%s/src/%s" % (crate, "lib.rs" if crate_type == "lib"
                                                                            else "main.rs"),
            "--crate-type", crate_type, "-C", opt, "--out-dir", "$TARGET/release/deps"]
    for e in extern or []:
        args += ["--extern", e]
    cmd = {"tool": "rustc", "args": args, "env": {"CARGO_MANIFEST_DIR": "$WS/crates/" + crate,
                                                  "CARGO_PKG_NAME": crate}, "cwd": "$WS"}
    return {"kind": "rustc", "cmd": cmd, "cmd_hash": H(cmd), "crate": crate, "status": 0, "outputs": outputs,
            "depinfo": "", "depinfo_path": None, "depinfo_files": reads, "env_deps": {},
            "build_script_compile": False, "name": "rustc:%s:%s" % (crate, opt)}


def build(template=None, tree=None, template_blob="ee" * 20, check_status=0, extra_cargo=()):
    """-> (template, tree, nodes, token) honest and consistent; extra_cargo: more (unfilled) cargo nodes."""
    template = copy.deepcopy(template or TEMPLATE)
    tree = tree or listing()
    lib_out = "$TARGET/release/deps/libdemo-0123.rlib"
    bin_out = "$TARGET/release/deps/app-4567"
    lib = _rustc("demo", "lib", {lib_out: sha256_bytes(b"rlib-bytes")}, ["crates/demo/src/lib.rs"])
    app = _rustc("app", "bin", {bin_out: sha256_bytes(b"elf-bytes")}, ["crates/app/src/main.rs"],
                 extern=["demo=" + lib_out])
    cargo = [lib, app] + list(extra_cargo)
    for n in cargo:
        n["output"] = D.node_output(n)
    info = D.workspace_info(tree, template)
    pin = D.plan_inputs(tree, template)
    res = D.InputResolver(template, info["lock"], D.git_ids_for(tree, template, cargo), cargo, pin)
    errors = []
    for n in cargo:
        res.fill(n, errors, D.template_toolchain_ids(template), HT)
        n["key"] = D.node_key(n)
    assert not errors, errors
    checks = D.render_checks(template, tree, info)
    for c in checks:
        c.update(status=check_status, summary="ok")
        c["output"] = D.node_output(c)
        c["key"] = D.node_key(c)
    plan = D.plan_node_skeleton(template, pin, template_blob, [])
    plan.update(status=0, cmds=sorted(n["cmd_hash"] for n in cargo))
    plan["output"] = D.node_output(plan)
    plan["key"] = D.node_key(plan)
    nodes = cargo + checks + [plan]
    return template, tree, nodes, token_for(template, tree, nodes, template_blob)


def token_for(template, tree, nodes, template_blob="ee" * 20, release=True):
    from mbs import t0 as T0
    app = [n for n in nodes if n.get("crate") == "app"]
    rel = None
    if release and app:
        p, s = sorted(app[0]["outputs"].items())[0]
        rel = {"path": p, "sha256": s, "node": app[0]["key"], "size": 9}
    return {"v": "mbs/1", "repo": "Exowatt-Labs/demo", "pr": 7, "ref": None, "head": "aa" * 20,
            "tree": tree.blob_id(""), "base_ref": "main", "base_commit": "bb" * 20, "template_blob": template_blob,
            "pipeline_root": D.pipeline_root(template_blob), "platform": "linux/amd64",
            "toolchain": T0.declared_toolchain(template), "dag_root": D.dag_root(nodes),
            "outcome_root": D.outcome_root(nodes), "nodes": len(nodes),
            "all_pass": all(n["status"] == 0 for n in nodes), "release": rel, "signer": "astherath",
            "client": "mbs/1.0.0", "created_at": "2026-10-26T00:00:00Z", "nonce": "cd" * 16}


def reseal(token, nodes):
    """Attacker re-seals roots after editing nodes (the dev holds the signing key)."""
    token = dict(token, dag_root=D.dag_root(nodes), outcome_root=D.outcome_root(nodes), nodes=len(nodes))
    return token
