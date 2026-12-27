"""DAG construction / key derivation shared by the recorder, T0 and T2 (trusted code; its digest is
part of the pipeline root).  Node model = PoC `lib/dagutil.py`, tree access through `TreeSource`."""
import pkgutil
import posixpath

from mbs import tomlmini
from mbs.common import H, cjson, kv_leaf, merkle_root_hex, sha256_bytes
from mbs import wire

LINKING_TYPES = {"bin", "proc-macro", "dylib", "cdylib"}
CARGO_KINDS = ("rustc", "clippy", "build-run")
CHECK_KINDS = ("guard", "fmt", "verus")
TEST_KINDS = ("testlist", "test")  # template `tests` block (mbs.testnodes)
NODE_KINDS = CARGO_KINDS + CHECK_KINDS + ("plan",) + TEST_KINDS
TOOLING_FILES = ("dagutil.py", "execnode.py", "wrapper.py", "testnodes.py")

# fixed in-container roots (CONTRACT §5)
TARGET_ROOT = "/mbs/target"
CARGO_ROOT = "/mbs/cargo"
SRC_ROOT = "/mbs/src"
RUSTUP_TOOLCHAINS = "/usr/local/rustup/toolchains"


def arg_value(args, flag):
    for i, a in enumerate(args):
        if a == flag and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(flag + "="):
            return a.split("=", 1)[1]
    return None


def arg_values(args, flag):
    out = []
    for i, a in enumerate(args):
        if a == flag and i + 1 < len(args):
            out.append(args[i + 1])
        elif a.startswith(flag + "="):
            out.append(a.split("=", 1)[1])
    return out


def host_triple(template):
    return (template.get("toolchain") or {}).get("target") or "x86_64-unknown-linux-gnu"


# ------------------------------------------------------------------ workspace paths ("" = the repo root)
def wsjoin(*parts):
    """parts joined with "/", leaving out "" and "." (a root workspace, a "." member); else unchanged."""
    return "/".join(p for p in parts if p not in ("", "."))


def under_ws(path, ws):
    """path is the workspace dir or inside it; every path is inside the root workspace ""."""
    return not ws or path == ws or path.startswith(ws + "/")


def ws_relpath(path, ws):
    """Workspace-relative form of a repo path inside ws."""
    return path[len(ws) + 1:] if ws else path


def cargo_stages(template):
    """Every cargo stage the recorder runs and the plan node replays: the template's stages, then the `tests`
    block's test-build stage when there is one (templates without `tests` are unchanged)."""
    tests = template.get("tests")
    return list(template["stages"]) + ([tests["stage"]] if tests else [])


# ------------------------------------------------------------------ head-derived facts
def load_lock(text):
    d = tomlmini.loads(text)
    return {(p["name"], p["version"]): p.get("checksum") for p in d.get("package", [])}


def workspace_info(tree, template):
    ws = template["workspace"]
    root = tomlmini.loads(tree.read(wsjoin(ws, "Cargo.toml")).decode())
    wsp = root.get("workspace", {}).get("package", {})
    members = []
    # only the listed members: other Cargo.toml files under ws (a nested workspace) are never members
    for m in root["workspace"]["members"]:
        man = tomlmini.loads(tree.read(wsjoin(ws, m, "Cargo.toml")).decode())
        pkg = man["package"]
        ed = pkg.get("edition")
        if isinstance(ed, dict) and ed.get("workspace"):
            ed = wsp.get("edition")
        files = set(tree.ls(wsjoin(ws, m)))
        roots = []
        lib = man.get("lib", {}).get("path") or ("src/lib.rs" if wsjoin(ws, m, "src/lib.rs") in files else None)
        if lib:
            roots.append(lib)
        bins = [b["path"] for b in man.get("bin", []) if "path" in b]
        if not bins and wsjoin(ws, m, "src/main.rs") in files:
            bins = ["src/main.rs"]
        roots += [b for b in bins if b not in roots]
        members.append({"name": pkg["name"], "dir": wsjoin(ws, m), "edition": ed or "2015",
                        "roots": [wsjoin(m, r) for r in roots]})
    lock = load_lock(tree.read(wsjoin(ws, "Cargo.lock")).decode())
    return {"members": members, "lock": lock}


def render_checks(template, tree, info):
    """Check nodes exactly as the base template + head tree dictate (no dev input)."""
    out = []
    tc = template.get("toolchain") or {}
    verus = template.get("verus") or {}
    for chk in template["checks"]:
        insts = []
        if chk.get("per_package"):
            for m in info["members"]:
                subst = {"{pkg}": m["name"], "{pkgdir}": m["dir"], "{edition}": m["edition"]}
                cmd = []
                for a in chk["cmd"]:
                    if a == "{roots}":
                        cmd += m["roots"]
                    else:
                        for k, v in subst.items():
                            a = a.replace(k, v)
                        cmd.append(a)
                ins = [subst.get(p, p) for p in chk["inputs"]]
                insts.append((chk["name"].replace("{pkg}", m["name"]), cmd, ins))
        else:
            insts.append((chk["name"], list(chk["cmd"]), list(chk["inputs"])))
        for name, cmd, ins in insts:
            node = {"kind": chk["kind"], "name": name, "cmd": {"tool": chk["kind"], "args": cmd, "cwd": chk["cwd"]},
                    "inputs": [{"t": "git", "path": p, "id": tree.blob_id(p)} for p in ins]}
            if chk["kind"] in ("fmt", "verus"):
                node["toolchain"] = tc.get("toolchain_id")
            if chk["kind"] == "verus":
                node["extra"] = {"verus_version": chk.get("verus_version") or verus.get("version"),
                                 "verus": verus.get("digest")}
            out.append(node)
    return out


def plan_inputs(tree, template):
    """Everything cargo's planner reads from the tree: manifests/lock/config blobs + the path list."""
    ws = template["workspace"]
    names = tree.ls(ws)
    mans = [n for n in names if n.endswith(("Cargo.toml", "Cargo.lock")) or n.startswith(wsjoin(ws, ".cargo/"))
            or n.endswith("rust-toolchain.toml")]
    return {"manifests": {n: tree.blob_id(n) for n in mans}, "paths": H(names)}


def plan_node_skeleton(template, pin, template_blob, run_nodes):
    """Fields of the plan node that are fully determined by base template + head tree + build-run nodes."""
    return {"kind": "plan", "name": "plan",
            "cmd": {"tool": "cargo-plan", "stages": [s["args"] for s in cargo_stages(template)],
                    "env": template["cargo_env"]},
            "inputs": [{"t": "plan-tree", "manifests": pin["manifests"], "paths": pin["paths"]}] +
            sorted(({"t": "run", "out_dir": n["out_dir"], "output": n["output"]} for n in run_nodes), key=H),
            "toolchain": (template.get("toolchain") or {}).get("toolchain_id"), "hosttools": None,
            "extra": {"template": template_blob}}


# ------------------------------------------------------------------ dep-info reads
def canon_read(cwd, f):
    """dep-info path -> "$ROOT/normalised/rel" ('..' resolved, so it cannot escape a declared prefix)."""
    if not f.startswith("$"):
        if f.startswith("/"):
            return posixpath.normpath(f)
        f = cwd.rstrip("/") + "/" + f
    root, _, rest = f.partition("/")
    rest = posixpath.normpath(rest) if rest else ""
    if rest.startswith("..") or rest == ".":
        return f  # escapes its root: left as-is -> flagged as undeclared
    return root + "/" + rest


def node_reads(n):
    return sorted({canon_read(n["cmd"].get("cwd", ""), f) for f in n.get("depinfo_files", [])})


# ------------------------------------------------------------------ keys / outputs
def node_key(n):
    return H({"kind": n["kind"], "cmd": n["cmd"], "inputs": sorted(n["inputs"], key=H),
              "toolchain": n.get("toolchain"), "hosttools": n.get("hosttools"), "extra": n.get("extra")})


def node_output(n):
    k = n["kind"]
    if k in ("rustc", "clippy"):
        # dep-info (what rustc actually read) is part of the output: reproduced by T2 and pinned by the
        # ledger, so the key's input set cannot silently omit a file the compiler read
        return H({"status": n["status"], "files": n["outputs"], "reads": node_reads(n),
                  "env_deps": n.get("env_deps", {})})
    if k == "build-run":
        return H({"status": n["status"], "files": n["files"], "stdout": sha256_bytes(n["stdout"].encode())})
    if k == "plan":
        return H({"status": n["status"], "cmds": sorted(n["cmds"])})
    if k in TEST_KINDS:
        from mbs import testnodes
        return testnodes.node_output(n)
    return H({"status": n["status"], "summary": n.get("summary", "")})


RERUN_PREFIXES = ("cargo:rerun-if-changed=", "cargo::rerun-if-changed=")


def canon_build_stdout(text):
    """Build-script stdout as a build-run record keeps it (recorder and T2 alike): the `rerun-if-changed`
    lines are sorted among the positions they occupy, every other line stays put. Scripts that walk their
    sources with read_dir (ring) print those lines in the filesystem's directory order, which differs between
    hosts; cargo treats them as a set that only drives its own rebuild checks, so their order never reaches a
    compiler command."""
    lines = text.split("\n")
    pos = [i for i, x in enumerate(lines) if x.startswith(RERUN_PREFIXES)]
    if len(pos) < 2:
        return text
    for i, x in zip(pos, sorted(lines[i] for i in pos)):
        lines[i] = x
    return "\n".join(lines)


def pairs_of(nodes):
    return sorted((n["key"], n["output"]) for n in nodes)


def dag_root(nodes):
    """v1 dag_root (RFC 6962 over kv leaves sorted by key)."""
    return wire.dag_root(pairs_of(nodes))


def dag_root_poc(nodes):
    """PoC variant (leaves sorted by kv_leaf value); kept for golden comparisons only."""
    return merkle_root_hex(sorted(kv_leaf(n["key"], n["output"]) for n in nodes))


def outcome_root(nodes):
    return merkle_root_hex(sorted(H({"key": n["key"], "pass": n["status"] == 0}) for n in nodes))


def run_blob(h):
    """CAS hash of a build-run manifest entry (None for symlinks)."""
    if h.startswith("L:"):
        return None
    if h.startswith("R:"):
        h = h[2:]
    return h.split("+")[0]


def node_blobs(n):
    if n["kind"] in ("rustc", "clippy"):
        return list(n["outputs"].values())
    if n["kind"] == "build-run":
        return [b for b in map(run_blob, n["files"].values()) if b]
    return []


def tool_blobs(n, template):
    """Pinned archives a node needs (T2 fetches them like any blob): a verus node, the template's Verus zip; a test
    node, its fixtures (sha256-pinned by the template's `tests` block)."""
    if n.get("kind") == "test":
        return [i["sha256"] for i in n.get("inputs", []) if i.get("t") == "fixture"]
    sha = ((template or {}).get("verus") or {}).get("asset_sha256") if n.get("kind") == "verus" else None
    return [sha] if sha else []


def input_blobs(n, runs):
    """Blobs a node needs as inputs: file inputs + the files of every build-run it depends on."""
    out = []
    for i in n.get("inputs", []):
        if i["t"] == "file":
            out.append(i["sha"])
        elif i["t"] == "run":
            rn = runs.get(i["out_dir"])
            if rn is not None:
                out += node_blobs(rn)
    return out


def is_linking(n):
    if n["kind"] == "build-run":
        return True
    return any(t in LINKING_TYPES for t in arg_values(n["cmd"]["args"], "--crate-type")) or \
        "--test" in n["cmd"]["args"]


def target_of(n, default):
    return arg_value(n["cmd"].get("args", []), "--target") or default


def node_name(n):
    if n.get("name"):
        return n["name"]
    if n["kind"] == "build-run":
        return "run:" + n.get("out_dir", "?")
    return "%s:%s:%s" % (n["kind"], n.get("crate"), arg_value(n["cmd"].get("args", []), "-C") or "")


# ------------------------------------------------------------------ inputs of cargo nodes
class InputResolver:
    """Derives the content-addressed inputs of every cargo node from the tree + other nodes' outputs."""

    def __init__(self, template, lock, git_ids, nodes, skeleton):
        self.template = template
        self.lock = lock
        self.git_ids = git_ids            # repo-relative path -> object id (head)
        self.nodes = nodes
        self.by_path = {}                 # output path -> node
        self.runs = {}                    # out_dir -> build-run node
        for n in nodes:
            if n["kind"] in ("rustc", "clippy"):
                for p in n["outputs"]:
                    self.by_path[p] = n
            elif n["kind"] == "build-run":
                self.runs[n["out_dir"]] = n
        self.ws = template["workspace"]
        self.extra = list(template.get("workspace_extra_inputs", []))
        self.skeleton = {"t": "ws-skeleton", "manifests": skeleton["manifests"], "paths": skeleton["paths"]}
        self._closure = {}

    def source_inputs(self, n, errors):
        md = n["cmd"]["env"].get("CARGO_MANIFEST_DIR", "")
        if md.startswith("$WS/") or md == "$WS":
            rel = md[len("$WS/"):] if md != "$WS" else ""
            paths = [wsjoin(self.ws, rel)] + self.extra
            out = []
            for p in paths:
                oid = self.git_ids.get(p)
                if oid is None:
                    if p in self.extra:
                        continue  # optional extra not present in this tree
                    errors.append("%s: workspace path %s not in head tree" % (n.get("crate"), p))
                out.append({"t": "git", "path": p, "id": oid})
            # workspace crates may run `cargo metadata` from proc macros (sqlx does): they depend on every
            # manifest + the file listing of the workspace
            out.append(self.skeleton)
            return out, [md + "/"] + ["$WS/" + ws_relpath(p, self.ws) for p in self.extra]
        if md.startswith("$CARGO_HOME/registry/src/"):
            base = md.rstrip("/").split("/")[-1]
            for (name, ver), ck in self.lock.items():
                if name + "-" + ver == base and ck:
                    return [{"t": "crate", "name": name, "version": ver, "checksum": ck}], [md + "/"]
            errors.append("%s: registry crate %s not in head Cargo.lock" % (n.get("crate"), base))
            return [], [md + "/"]
        errors.append("%s: unexpected manifest dir %s" % (n.get("crate"), md))
        return [], []

    def run_for_path(self, p):
        for od, rn in self.runs.items():
            if p == od or p.startswith(od + "/"):
                return rn
        return None

    def direct_files(self, n):
        """(file inputs, run nodes) referenced by args/env."""
        files, runs = {}, {}
        args = n["cmd"].get("args", [])
        for v in arg_values(args, "--extern"):
            if "=" in v:
                p = v.split("=", 1)[1]
                prod = self.by_path.get(p)
                files[p] = prod["outputs"][p] if prod else None
        for v in arg_values(args, "-L"):
            kind, _, p = v.partition("=") if "=" in v else ("all", "", v)
            if kind in ("native", "all") and p.startswith("$TARGET/"):
                rn = self.run_for_path(p)
                if rn:
                    runs[rn["out_dir"]] = rn
        for k, v in n["cmd"]["env"].items():
            if (k == "OUT_DIR" or k.startswith("DEP_")) and "$TARGET/" in v:
                for part in v.split(":"):
                    rn = self.run_for_path(part)
                    if rn:
                        runs[rn["out_dir"]] = rn
        if n["kind"] == "build-run":
            b = n["cmd"]["bin"]
            prod = self.by_path.get(b)
            files[b] = prod["outputs"][b] if prod else None
            runs.pop(n["out_dir"], None)
        return files, runs

    def closure(self, n):
        """All files of every node reachable through --extern (rustc reads them via -L dependency=)."""
        ch = n["cmd_hash"]
        if ch in self._closure:
            return self._closure[ch]
        self._closure[ch] = {}
        acc = {}
        files, _ = self.direct_files(n)
        for p in files:
            prod = self.by_path.get(p)
            if prod is None:
                continue
            acc.update(prod["outputs"])
            acc.update(self.closure(prod))
        self._closure[ch] = acc
        return acc

    def extra_ws_reads(self, n, allowed):
        """Workspace files the crate read (dep-info) outside its declared dirs (include_str!("../../x"))."""
        if n["kind"] not in ("rustc", "clippy"):
            return []
        md = n["cmd"]["env"].get("CARGO_MANIFEST_DIR", "")
        if not md.startswith("$WS"):
            return []
        return [r for r in node_reads(n) if r.startswith("$WS/") and not any(r.startswith(a) for a in allowed)]

    def inputs(self, n, errors):
        src, allowed = self.source_inputs(n, errors)
        for r in self.extra_ws_reads(n, allowed):
            p = wsjoin(self.ws, r[len("$WS/"):])
            oid = self.git_ids.get(p)
            if oid is None:
                errors.append("%s: read %s which is not a file in the head tree" % (n.get("crate"), r))
                continue
            src.append({"t": "git", "path": p, "id": oid})
            allowed = allowed + [r]
        files, runs = self.direct_files(n)
        for p, sha in files.items():
            if sha is None:
                errors.append("%s: input %s produced by no node in the DAG" % (n.get("crate"), p))
        if n["kind"] in ("rustc", "clippy"):
            files.update(self.closure(n))
        ins = list(src)
        ins += [{"t": "file", "path": p, "sha": s} for p, s in sorted(files.items()) if s]
        ins += [{"t": "run", "out_dir": od, "output": rn["output"]} for od, rn in sorted(runs.items())]
        allowed = allowed + [od + "/" for od in runs]
        for fq in (node_reads(n) if n["kind"] in ("rustc", "clippy") else []):
            if not fq.startswith("$"):
                errors.append("%s: undeclared absolute input %s" % (n.get("crate"), fq))
                continue
            if not any(fq == a or fq.startswith(a if a.endswith("/") else a + "/") for a in allowed):
                errors.append("%s: undeclared input %s" % (n.get("crate"), fq))
        return ins

    def fill(self, n, errors, toolchain_ids, hosttools):
        n["inputs"] = self.inputs(n, errors)
        n["toolchain"] = toolchain_ids(target_of(n, host_triple(self.template)))
        n["hosttools"] = hosttools if is_linking(n) else None
        n["extra"] = None


def git_paths_needed(template, nodes):
    ps = set(template.get("workspace_extra_inputs", []))
    ws = template["workspace"]
    for n in nodes:
        md = n.get("cmd", {}).get("env", {}).get("CARGO_MANIFEST_DIR", "")
        if md.startswith("$WS/") or md == "$WS":
            ps.add(wsjoin(ws, md[len("$WS/"):]))
            if n["kind"] in ("rustc", "clippy"):
                for r in node_reads(n):
                    if r.startswith("$WS/"):
                        ps.add(wsjoin(ws, r[len("$WS/"):]))
    return sorted(ps)


def git_ids_for(tree, template, nodes):
    return {p: tree.blob_id(p) for p in git_paths_needed(template, nodes)}


def template_toolchain_ids(template):
    """Single-target v1: every target maps to the declared toolchain_id (other targets -> None -> reject)."""
    tc = template.get("toolchain") or {}
    target = host_triple(template)

    def tid(t):
        return tc.get("toolchain_id") if t == target else None
    return tid


# ------------------------------------------------------------------ tooling / pipeline root
def tooling_sources():
    out = {}
    for name in TOOLING_FILES:
        b = pkgutil.get_data("mbs", name)
        if b is None:
            raise RuntimeError("cannot read mbs/%s" % name)
        out[name] = b
    return out


_TOOLING = None


def tooling_digest():
    global _TOOLING
    if _TOOLING is None:
        src = tooling_sources()
        _TOOLING = H([[name, sha256_bytes(src[name])] for name in TOOLING_FILES])
    return _TOOLING


def pipeline_root(template_blob):
    return H({"template": template_blob, "tooling": tooling_digest()})


def canonical(obj):
    return cjson(obj)
