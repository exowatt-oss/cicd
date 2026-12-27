"""``POST /demo/verify`` and ``POST /try/token`` (MBS, Merkle Build Service; CONTRACT §7, §18).

A deterministic synthetic workspace (2 workspace crates + 52 registry crates, clippy, checks, plan: 61 nodes) and a
~60-leaf demo log signed by a fixed demo key. ``demo_verify`` runs the **real** T0a (``api_t0t1.t0a`` against an
in-memory GitHub), T1 (``api_t0t1.t1``) and T0b (``mbs.t0.t0b``) code on it; T2 is simulated with recorded PoC timings.
Nothing touches the production ledger, the database or GitHub statuses.
"""

from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric import ed25519
from mbs import dagutil as D
from mbs import t0 as T0
from mbs import token as TK
from mbs import wire
from mbs.common import H, cjson, git_blob_id, sha256_bytes
from mbs.tree import ListingTree

from app.mbs import keys as K
from app.mbs import schemas as S
from app.mbs import sshsig
from app.mbs.api_t0t1 import t0a, t1
from app.mbs.auth import MbsActor
from app.mbs.ledger import LogSigner
from app.mbs.memstore import MemStore
from app.mbs.service import Mbs

REPO = "Exowatt-Labs/mbs-sample"
LOGIN = "mbs-demo"
TC, HOST, HT = "11" * 32, "22" * 32, "33" * 32
WS = "backend"
REG = "$CARGO_HOME/registry/src/index.crates.io-1949cf8c6b5b557f"
CRATES = [
    "itoa", "ryu", "memchr", "smallvec", "bytes", "libc", "cfg-if", "once_cell", "log", "serde", "serde_json",
    "hashbrown", "equivalent", "indexmap", "autocfg", "lazy_static", "bitflags", "either", "scopeguard",
    "lock_api", "parking_lot_core", "parking_lot", "pin-project-lite", "futures-core", "futures-sink",
    "futures-task", "futures-util", "slab", "fnv", "percent-encoding", "form_urlencoded", "idna", "url", "base64",
    "hex", "crc32fast", "adler2", "miniz_oxide", "zeroize", "subtle", "typenum", "generic-array", "digest",
    "sha2", "cpufeatures", "rand_core", "getrandom", "ppv-lite86", "rand_chacha", "rand", "tinyvec", "unicode-ident",
]  # fmt: skip
DEPS = {"demo": ["itoa", "memchr", "serde"], "app": ["ryu", "log"]}
TIMINGS = {
    "rustc:app:opt-level=3": 41.9,
    "clippy:app": 12.4,
    "clippy:demo": 9.8,
    "plan": 18.3,
    "fmt:app": 0.2,
    "guard": 0.02,
    "rustc:demo:opt-level=3": 23.6,
}
TAMPERS = (
    "none",
    "forged_output",
    "claimed_member",
    "proof_sibling",
    "wrong_signer",
    "missing_check",
    "weaker_clippy",
    "other_commit",
)


def _lock() -> bytes:
    out = (
        'version = 4\n\n[[package]]\nname = "app"\nversion = "0.1.0"\n\n[[package]]\nname = "demo"\nversion = "0.1.0"\n'
    )
    for c in CRATES:
        ck = hashlib.sha256(f"crate:{c}".encode()).hexdigest()
        out += (
            f'\n[[package]]\nname = "{c}"\nversion = "1.0.0"\n'
            f'source = "registry+https://github.com/rust-lang/crates.io-index"\nchecksum = "{ck}"\n'
        )
    return out.encode()


FILES = {
    "README.md": b"MBS sample workspace\n",
    "scripts/no-python.sh": b"#!/bin/sh\necho ok\n",
    f"{WS}/Cargo.toml": b'[workspace]\nresolver = "3"\nmembers = ["crates/demo", "crates/app"]\n\n'
    b'[workspace.package]\nedition = "2024"\n',
    f"{WS}/Cargo.lock": _lock(),
    f"{WS}/rustfmt.toml": b'edition = "2024"\n',
    f"{WS}/crates/demo/Cargo.toml": b'[package]\nname = "demo"\nversion = "0.1.0"\nedition.workspace = true\n',
    f"{WS}/crates/demo/src/lib.rs": b"pub fn f() -> u32 { 1 }\n",
    f"{WS}/crates/app/Cargo.toml": b'[package]\nname = "app"\nversion = "0.1.0"\nedition.workspace = true\n',
    f"{WS}/crates/app/src/main.rs": b'fn main() { println!("{}", demo::f()); }\n',
}

TEMPLATE = {
    "version": "mbs/1",
    "platform": "linux/amd64",
    "image": "public.ecr.aws/docker/library/rust:1.99.1-bookworm@sha256:" + "ab" * 32,
    "toolchain": {
        "rust": "1.99.1",
        "target": "x86_64-unknown-linux-gnu",
        "toolchain_id": TC,
        "host_toolchain": HOST,
        "hosttools": HT,
    },
    "components": ["clippy", "rustfmt"],
    "workspace": WS,
    "workspace_extra_inputs": [f"{WS}/Cargo.toml", f"{WS}/Cargo.lock"],
    "cargo_env": {"CARGO_INCREMENTAL": "0"},
    "stages": [
        {"name": "build", "args": ["build", "--release", "--locked", "--offline"]},
        {"name": "clippy", "args": ["clippy", "--release", "--locked", "--offline", "--", "-D", "warnings"]},
    ],
    "rustc": {
        "keep": ["CARGO_MANIFEST_DIR"],
        "keep_prefixes": ["CARGO_PKG_"],
        "set": {"LC_ALL": "C"},
        "append_args": [],
        "forbid_args": ["-C incremental", "-Z", "--cap-lints=warn"],
    },
    "build_script": {"keep": ["OUT_DIR"], "set": {}},
    "checks": [
        {"name": "guard", "kind": "guard", "inputs": [""], "cwd": "", "cmd": ["bash", "scripts/no-python.sh"]},
        {
            "name": "fmt:{pkg}",
            "kind": "fmt",
            "per_package": True,
            "inputs": ["{pkgdir}", f"{WS}/rustfmt.toml"],
            "cwd": WS,
            "cmd": ["$TOOLCHAIN/bin/rustfmt", "--check", "--edition", "{edition}", "{roots}"],
        },
    ],
    "release_artifact": {"stage": "build", "crate": "app", "dir": "$TARGET/release/deps/"},
    "requires": ["guard", "fmt:*", "build", "clippy"],
}


# ------------------------------------------------------------------ synthetic tree
def _tree_id(files: dict[str, bytes], prefix: str) -> str:
    entries = {}
    pre = prefix + "/" if prefix else ""
    for p in files:
        if not p.startswith(pre):
            continue
        name, _, sub = p[len(pre) :].partition("/")
        if sub:
            entries[name] = ("40000", _tree_id(files, pre + name), True)
        else:
            entries[name] = ("100755" if p.endswith(".sh") else "100644", git_blob_id(files[p]), False)
    body = b"".join(
        m.encode() + b" " + n.encode() + b"\0" + bytes.fromhex(h)
        for n, (m, h, _) in sorted(entries.items(), key=lambda kv: kv[0] + ("/" if kv[1][2] else ""))
    )
    return hashlib.sha1(b"tree %d\0" % len(body) + body).hexdigest()  # noqa: S324 - git object id


def listing(files: dict[str, bytes]) -> ListingTree:
    entries = {"": ("040000", _tree_id(files, ""))}
    for p, data in files.items():
        entries[p] = ("100755" if p.endswith(".sh") else "100644", git_blob_id(data))
        parts = p.split("/")
        for i in range(1, len(parts)):
            d = "/".join(parts[:i])
            entries[d] = ("040000", _tree_id(files, d))
    by_sha = {git_blob_id(v): v for v in files.values()}
    return ListingTree(entries, lambda sha: by_sha[sha])


def _node(kind: str, crate: str, crate_type: str, *, registry: bool, extern: list[str], opt: str = "opt-level=3"):
    if registry:
        md = f"{REG}/{crate}-1.0.0"
        src = f"{md}/src/lib.rs"
        reads, cwd = ["src/lib.rs"], md
    else:
        md = f"$WS/crates/{crate}"
        src = f"crates/{crate}/src/{'lib.rs' if crate_type == 'lib' else 'main.rs'}"
        reads, cwd = [src], "$WS"
    args = [
        "--crate-name",
        crate.replace("-", "_"),
        "--edition=2024",
        src,
        "--crate-type",
        crate_type,
        "-C",
        opt,
        "--out-dir",
        "$TARGET/release/deps",
    ]
    if kind == "clippy":
        args += ["-D", "warnings"]
    for e in extern:
        args += ["--extern", e]
    cmd = {
        "tool": "clippy-driver" if kind == "clippy" else "rustc",
        "args": args,
        "env": {"CARGO_MANIFEST_DIR": md, "CARGO_PKG_NAME": crate},
        "cwd": cwd,
    }
    stem = crate.replace("-", "_")
    h = hashlib.sha256(f"{kind}:{crate}".encode()).hexdigest()[:16]
    if kind == "clippy":
        outs = {f"$TARGET/release/deps/lib{stem}-{h}.rmeta": sha256_bytes(f"rmeta:{crate}".encode())}
    elif crate_type == "bin":
        outs = {f"$TARGET/release/deps/{stem}-{h}": sha256_bytes(f"elf:{crate}".encode())}
    else:
        outs = {f"$TARGET/release/deps/lib{stem}-{h}.rlib": sha256_bytes(f"rlib:{crate}".encode())}
    name = f"{kind}:{crate}" + (f":{opt}" if kind == "rustc" else "")
    return {
        "kind": kind,
        "cmd": cmd,
        "cmd_hash": H(cmd),
        "crate": crate,
        "status": 0,
        "outputs": outs,
        "depinfo": "",
        "depinfo_path": None,
        "depinfo_files": reads,
        "env_deps": {},
        "build_script_compile": False,
        "name": name,
    }


def _rekey(n: dict) -> dict:
    n["cmd_hash"] = H(n["cmd"]) if n["kind"] in D.CARGO_KINDS else n.get("cmd_hash")
    n["output"] = D.node_output(n)
    n["key"] = D.node_key(n)
    return n


def build_sample(template: dict | None = None, files: dict[str, bytes] | None = None):
    """→ (template, template_blob, tree, nodes) honest and consistent."""
    template = copy.deepcopy(template or TEMPLATE)
    files = dict(files or FILES)
    template_raw = cjson(template)
    template_blob = git_blob_id(template_raw)
    files[".mbs/pipeline.json"] = template_raw
    tree = listing(files)
    reg = {c: _node("rustc", c, "lib", registry=True, extern=[]) for c in CRATES}
    out_of = {c: next(iter(n["outputs"])) for c, n in reg.items()}
    demo = _node("rustc", "demo", "lib", registry=False, extern=[f"{d}={out_of[d]}" for d in DEPS["demo"]])
    out_of["demo"] = next(iter(demo["outputs"]))
    app_ext = [f"{d}={out_of[d]}" for d in DEPS["app"] + ["demo"]]
    app = _node("rustc", "app", "bin", registry=False, extern=app_ext)
    clippy = [
        _node("clippy", "demo", "lib", registry=False, extern=[f"{d}={out_of[d]}" for d in DEPS["demo"]]),
        _node("clippy", "app", "bin", registry=False, extern=app_ext),
    ]
    cargo = list(reg.values()) + [demo, app] + clippy
    for n in cargo:
        n["output"] = D.node_output(n)
    info = D.workspace_info(tree, template)
    pin = D.plan_inputs(tree, template)
    res = D.InputResolver(template, info["lock"], D.git_ids_for(tree, template, cargo), cargo, pin)
    errors: list[str] = []
    for n in cargo:
        res.fill(n, errors, D.template_toolchain_ids(template), HT)
        n["key"] = D.node_key(n)
    if errors:
        raise RuntimeError(f"sample workspace inconsistent: {errors[:3]}")
    checks = D.render_checks(template, tree, info)
    for c in checks:
        c.update(status=0, summary="ok")
        _rekey(c)
    plan = D.plan_node_skeleton(template, pin, template_blob, [])
    plan.update(status=0, cmds=sorted(n["cmd_hash"] for n in cargo))
    _rekey(plan)
    return template, template_blob, tree, cargo + checks + [plan]


def token_for(template, template_blob, tree, nodes, *, head: str, signer: str = LOGIN) -> dict:
    app = [n for n in nodes if n.get("crate") == "app" and n["kind"] == "rustc"]
    rel = None
    if app:
        p, s = sorted(app[0]["outputs"].items())[0]
        rel = {"path": p, "sha256": s, "node": app[0]["key"], "size": 9}
    return {
        "v": "mbs/1",
        "repo": REPO,
        "pr": 7,
        "ref": None,
        "head": head,
        "tree": tree.blob_id(""),
        "base_ref": "main",
        "base_commit": "bb" * 20,
        "template_blob": template_blob,
        "pipeline_root": D.pipeline_root(template_blob),
        "platform": "linux/amd64",
        "toolchain": T0.declared_toolchain(template),
        "dag_root": D.dag_root(nodes),
        "outcome_root": D.outcome_root(nodes),
        "nodes": len(nodes),
        "all_pass": all(n["status"] == 0 for n in nodes),
        "release": rel,
        "signer": signer,
        "client": "mbs/1.0.0",
        "created_at": "2026-10-26T00:00:00Z",
        "nonce": "cd" * 16,
    }


# ------------------------------------------------------------------ in-memory world
HEAD = "aa" * 20
OTHER_HEAD = "ab" * 20
DEV_KEY = ed25519.Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"mbs-demo-dev-key").digest())
STRANGER_KEY = ed25519.Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"mbs-demo-stranger").digest())
LOG_KEY = ed25519.Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"mbs-demo-sample-log").digest())
FRONTIER_NAMES = {"rustc:app:opt-level=3", "clippy:app", "fmt:app", "guard", "plan"}


class FakeGitHub:
    can_post_status = False

    def __init__(self, files_tree: ListingTree, template_blob: str, template_raw: bytes, head: str):
        self.tree_ = files_tree
        self.template_blob, self.template_raw, self.head = template_blob, template_raw, head

    def signing_keys(self, login, **_kw):
        return (
            [{"id": 1, "key": sshsig.public_key_of(DEV_KEY).line, "title": "demo", "created_at": None}]
            if login == LOGIN
            else []
        )

    def pull(self, repo, pr, **_kw):
        return {"head": {"sha": self.head}, "labels": [{"name": "mbs"}], "base": {"ref": "main"}}

    def branch_head(self, repo, branch, **_kw):
        return "bb" * 20 if branch == "main" else None

    def commit_tree(self, repo, sha, **_kw):
        return self.tree_.blob_id("") if sha == self.head else None

    def file_at(self, repo, ref, path, **_kw):
        return (self.template_blob, self.template_raw) if path == ".mbs/pipeline.json" else None


class _World:
    def __init__(self):
        self.template, self.template_blob, self.tree, self.nodes = build_sample()
        settings = SimpleNamespace(
            rr_api_orgs="Exowatt-Labs", public_url="https://cicd.apps.exowatt.com", woodpecker_public_url=""
        )
        store = MemStore()
        store.put_repo(REPO, True, "main", False, "demo")
        gh = FakeGitHub(self.tree, self.template_blob, cjson(self.template), HEAD)
        self.mbs = Mbs(settings, store, gh=gh, demo=True, signer=LogSigner(LOG_KEY))
        self.mbs.ensure_loaded()
        frontier = [n for n in self.nodes if D.node_name(n) in FRONTIER_NAMES]
        members = [n for n in self.nodes if D.node_name(n) not in FRONTIER_NAMES]
        filler = [
            {
                "key": hashlib.sha256(f"filler-k{i}".encode()).hexdigest(),
                "out": hashlib.sha256(f"filler-o{i}".encode()).hexdigest(),
                "kind": "rustc",
                "name": f"rustc:other-{i}",
            }
            for i in range(4)
        ]
        self.mbs.ledger.append(filler, repo="Exowatt-Labs/other", submission_id=str(uuid.uuid4()))
        sid = str(uuid.uuid4())
        self.mbs.ledger.append(
            [{"key": n["key"], "out": n["output"], "kind": n["kind"], "name": D.node_name(n)} for n in members],
            repo=REPO,
            submission_id=sid,
            tx_extra=lambda tx: store.nodes_put([(n["key"], n, n["output"]) for n in members]),
        )
        self.frontier_keys = {n["key"] for n in frontier}


_world: _World | None = None
_wlock = threading.Lock()


def world() -> _World:
    global _world
    with _wlock:
        if _world is None:
            _world = _World()
        return _world


# ------------------------------------------------------------------ demo run
def _tampered(w: _World, tamper: str):
    nodes = copy.deepcopy(w.nodes)
    head, key, tree = HEAD, DEV_KEY, w.tree
    by = {D.node_name(n): n for n in nodes}
    if tamper == "forged_output":
        app = by["rustc:app:opt-level=3"]
        p = next(iter(app["outputs"]))
        app["outputs"][p] = sha256_bytes(b"backdoored elf")
        _rekey(app)
    elif tamper == "claimed_member":
        n = by["rustc:itoa:opt-level=3"]
        n["outputs"] = {p: sha256_bytes(b"forged rlib") for p in n["outputs"]}
        n["output"] = D.node_output(n)
    elif tamper == "missing_check":
        nodes = [n for n in nodes if D.node_name(n) != "fmt:app"]
    elif tamper == "weaker_clippy":
        plan = by["plan"]
        plan["cmd"]["stages"] = [[a for a in s if a not in ("-D", "warnings")] for s in plan["cmd"]["stages"]]
        _rekey(plan)
    elif tamper == "wrong_signer":
        key = STRANGER_KEY
    elif tamper == "other_commit":
        head = OTHER_HEAD
    token = token_for(w.template, w.template_blob, tree, nodes, head=head)
    if tamper == "forged_output":
        app = by["rustc:app:opt-level=3"]
        token["release"] = dict(token["release"], sha256=next(iter(app["outputs"].values())), node=app["key"])
    raw = TK.build_token(token)
    return raw, sshsig.sign(key, raw), nodes


def demo_verify(tamper: str) -> S.SubmissionDetail:
    if tamper not in TAMPERS:
        tamper = "none"
    w = world()
    raw, sig, nodes = _tampered(w, tamper)
    pairs = D.pairs_of(nodes)
    actor = MbsActor(id=f"github:{LOGIN}", via="github", admin=False, login=LOGIN)
    steps: list[S.DemoStep] = []
    reject: S.RejectOut | None = None
    created = datetime.now(UTC).replace(microsecond=0)
    tiers = {"t0a_ms": None, "t1_ms": None, "t0b_ms": None, "upload_ms": None, "t2_wall_ms": None, "t2_sum_ms": None}
    hits = frontier = 0
    slowest: list[S.SlowNode] = []

    def fail(tier: str, code: str, message: str, ms: float):
        nonlocal reject
        steps.append(S.DemoStep(tier=tier, ok=False, ms=ms, detail=f"{code}: {message}"))
        reject = S.RejectOut(tier=tier[:2], code=code, message=message)

    t = time.perf_counter()
    state: dict = {}
    try:
        token = t0a(w.mbs, actor, raw, sig, wire.unpack_nodes(wire.pack_nodes(pairs)), state)
        tiers["t0a_ms"] = round((time.perf_counter() - t) * 1000, 2)
        steps.append(
            S.DemoStep(
                tier="T0a",
                ok=True,
                ms=tiers["t0a_ms"],
                detail="token schema, signature (SSHSIG mbs-token-v1), PR head/label/base, tree, "
                "template blob, pipeline root, toolchain, all_pass, dag_root",
            )
        )
    except (T0.Reject, TK.TokenError) as e:
        fail("T0a", e.code, e.message, round((time.perf_counter() - t) * 1000, 2))
        token = None
    if reject is None:
        t = time.perf_counter()
        try:
            if tamper == "proof_sibling":
                _proof_sibling(w, pairs)
            r1 = t1(w.mbs, pairs)
            hits, frontier = len(r1["hits"]), len(r1["frontier"])
            tiers["t1_ms"] = round((time.perf_counter() - t) * 1000, 2)
            steps.append(
                S.DemoStep(
                    tier="T1",
                    ok=True,
                    ms=tiers["t1_ms"],
                    detail=f"{hits} nodes proven in the log (multiproof vs STH size "
                    f"{r1['sth_size']}), {frontier} frontier",
                )
            )
        except T0.Reject as e:
            fail("T1", e.code, e.message, round((time.perf_counter() - t) * 1000, 2))
    if reject is None:
        t = time.perf_counter()
        fk = {k for k, _ in r1["frontier"]}
        try:
            res = T0.t0b(token, w.template, w.template_blob, w.tree, nodes, frontier=fk)
            tiers["t0b_ms"] = round((time.perf_counter() - t) * 1000, 2)
            steps.append(
                S.DemoStep(
                    tier="T0b",
                    ok=True,
                    ms=tiers["t0b_ms"],
                    detail=f"{len(nodes)} nodes: payload/key hashes, inputs re-derived from the head "
                    f"tree, checks re-rendered, plan, release; {len(res['blobs_needed'])} blobs",
                )
            )
        except (T0.Reject, TK.TokenError) as e:
            fail("T0b", e.code, e.message, round((time.perf_counter() - t) * 1000, 2))
    if reject is None:
        fr = [n for n in nodes if n["key"] in fk]
        secs = {D.node_name(n): TIMINGS.get(D.node_name(n), 0.5) for n in fr}
        tiers["upload_ms"] = 820.0
        tiers["t2_sum_ms"] = round(sum(secs.values()) * 1000, 1)
        tiers["t2_wall_ms"] = round((max(secs.values()) + 6.5) * 1000, 1) if secs else 0.0
        slowest = [
            S.SlowNode(name=k, kind=k.split(":")[0], secs=v) for k, v in sorted(secs.items(), key=lambda kv: -kv[1])
        ][:10]
        if tamper == "forged_output":
            fail(
                "T2",
                "t2_mismatch",
                "rustc:app:opt-level=3 did not reproduce (re-executed output differs from the claimed binary)",
                tiers["t2_wall_ms"],
            )
        else:
            steps.append(
                S.DemoStep(
                    tier="T2",
                    ok=True,
                    ms=tiers["t2_wall_ms"],
                    detail=f"{len(fr)} frontier nodes re-executed in linux/amd64 containers "
                    "(simulated from recorded PoC timings); all outputs reproduced",
                )
            )
    state_ = "rejected" if reject else "accepted"
    total = sum(v for v in tiers.values() if v and v is not tiers["t2_sum_ms"])
    finished = created + timedelta(milliseconds=total)
    sth = w.mbs.ledger.sth()
    sid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"mbs-demo/{tamper}"))
    head = (token or {}).get("head") or json.loads(raw)["head"]
    return S.SubmissionDetail(
        id=sid,
        repo=REPO,
        pr=7,
        ref=None,
        head=head,
        signer=LOGIN,
        state=state_,
        nodes=len(nodes),
        hits=hits,
        frontier=frontier,
        t2_wall_ms=tiers["t2_wall_ms"],
        created_at=created.isoformat().replace("+00:00", "Z"),
        finished_at=finished.isoformat().replace("+00:00", "Z"),
        tree=w.tree.blob_id(""),
        base_ref="main",
        base_commit="bb" * 20,
        pipeline_root=D.pipeline_root(w.template_blob),
        tiers=S.Tiers(**tiers, total_ms=round(total, 1)),
        upload_bytes=48_000_000 if frontier else 0,
        reject=reject,
        release=None,
        sth=S.SthRef(size=sth["size"] + (0 if reject else frontier), root=sth["root"]),
        status=S.StatusRef(context="mbs/verify", state=None, url=""),
        woodpecker=None,
        slowest=slowest,
        demo=True,
        steps=steps,
    )


def _proof_sibling(w: _World, pairs) -> None:
    """Prove the hits, flip one sibling hash, and show the real verifier rejecting it."""
    from app.mbs.ledger import verify_membership

    have = w.mbs.store.leaves_lookup([k for k, _ in pairs])
    hits = {h[0]: (k, h[1]) for k, h in have.items()}
    size = w.mbs.ledger.cache.size
    proof = w.mbs.ledger.prove(sorted(hits), size)
    if proof:
        p0 = bytearray(bytes.fromhex(proof[0]))
        p0[0] ^= 1
        proof[0] = p0.hex()
    if not verify_membership(w.mbs.ledger.root_at(size), size, hits, proof):
        raise T0.Reject(
            "T1",
            "ledger_conflict",
            "the multiproof (one sibling hash altered) does not verify against the signed tree head",
        )


# ------------------------------------------------------------------ try/token
def try_token(mbs: Mbs, actor: MbsActor, token_json: str, sig: str) -> S.TryOut:
    checks: list[S.TryCheck] = []

    def add(name: str, ok: bool, code: str | None, message: str) -> bool:
        checks.append(S.TryCheck(name=name, ok=ok, code=None if ok else code, message=message))
        return ok

    raw = token_json.strip().encode()
    try:
        token = TK.parse_token(raw)
        add("token schema (canonical JSON, §6 fields)", True, None, "ok")
    except TK.TokenError as e:
        add("token schema (canonical JSON, §6 fields)", False, e.code, e.message)
        return S.TryOut(ok=False, checks=checks)
    add(
        "platform",
        token["platform"] == T0.PLATFORM,
        "platform_unsupported",
        "linux/amd64" if token["platform"] == T0.PLATFORM else "MBS v1 records only in the linux/amd64 container",
    )
    r = mbs.store.repo(token["repo"])
    add(
        "repo opted in",
        bool(r and r["enabled"]),
        "repo_not_opted_in",
        f"{token['repo']} is {'enabled' if r and r['enabled'] else 'not opted in'}",
    )
    try:
        allowed = K.allowed_signers(mbs, token["signer"], actor.token)
        pk = sshsig.verify(sig, raw, allowed)
        add("signature (SSHSIG, namespace mbs-token-v1)", True, None, f"signed by {pk.fingerprint}")
    except sshsig.SshSigError as e:
        add("signature (SSHSIG, namespace mbs-token-v1)", False, e.code, e.message)
    if actor.via == "github":
        same = (actor.login or "").lower() == token["signer"].lower()
        add(
            "signer is the caller",
            same,
            "signer_mismatch",
            "ok" if same else f"token signer {token['signer']} ≠ caller {actor.login}",
        )
    else:
        add("signer is the caller", True, None, "signed in with SSO: checked at submit (GitHub token)")
    add(
        "all nodes passed locally",
        token["all_pass"] is True,
        "outcome_failing",
        "all_pass=true" if token["all_pass"] else "the local run has failing nodes",
    )
    return S.TryOut(ok=all(c.ok for c in checks), checks=checks)
