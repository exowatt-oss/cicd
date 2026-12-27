"""Node execution shared by the recorder (check nodes) and T2 (`mbs node-exec`).

Toolchain identity digests are defined here (they are part of the tooling digest): the recorder's
`mbs template digests` and T2's drift check run the very same functions inside the pinned image.

T2 flow for one node (CONTRACT §8.4, runs as root in a per-node linux/amd64 container):
  1. trusted prep (network): fetch + gunzip + sha256-check input blobs, extract the head-tarball files
     the node needs and check them against their git object ids, fetch locked crates (checksum),
     ensure Verus, recompute toolchain digests (`toolchain_drift`), chown the work roots to 65534;
  2. run the node inside `jail.run_jailed` (no network, uid 65534, no caps, no_new_privs, env -i);
  3. hash outputs exactly like the recorder and print one JSON line.
Test nodes (template `tests` block) go through `testnodes.exec_test`: the same repetitions and judgement as the
recorder, in the jail with only loopback up; PostgreSQL (`services: ["postgres"]`) is reached through a Unix socket
that trusted code forwards to the server ci-dagger provided (`mbs.pgsock`).
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time

from mbs import common as C
from mbs import dagutil as D
from mbs import wrapper as W

TARGET = D.TARGET_ROOT
CARGO_HOME = D.CARGO_ROOT
SRC = D.SRC_ROOT
NOBODY = 65534


# ------------------------------------------------------------------ toolchain identity digests
def toolchain_dir(template):
    tc = template.get("toolchain") or {}
    return os.path.join(D.RUSTUP_TOOLCHAINS, "%s-%s" % (tc.get("rust"), D.host_triple(template)))


def rustc_vv(toolchain):
    return subprocess.run([os.path.join(toolchain, "bin", "rustc"), "-vV"], capture_output=True, text=True,
                          timeout=120, check=True).stdout


def toolchain_id(target, toolchain):
    """Host-independent identity for a target: rustc release/commit/LLVM + target std digest."""
    vv = "\n".join(x for x in rustc_vv(toolchain).splitlines() if not x.startswith(("host:", "binary:")))
    std = C.tree_digest(os.path.join(toolchain, "lib", "rustlib", target, "lib"))
    return C.H({"rustc": vv, "std": std, "target": target})


def host_toolchain_digest(toolchain):
    """Host binaries (rustc, clippy-driver, rustfmt, cargo) + every shared library they load."""
    files = [os.path.join(toolchain, "bin", b) for b in ("rustc", "clippy-driver", "rustfmt", "cargo")]
    libdir = os.path.join(toolchain, "lib")
    files += sorted(os.path.join(libdir, f) for f in os.listdir(libdir) if f.endswith(".so"))
    return C.H([(os.path.basename(f), C.sha256_file(f)) for f in files if os.path.exists(f)])


def hosttools_digest():
    """Identity of the C toolchain + libc used for linking / build scripts."""
    def find(args):
        try:
            return subprocess.run(args, capture_output=True, text=True, timeout=30).stdout.strip()
        except Exception:
            return ""
    names = ["crt1.o", "crti.o", "crtn.o", "crtbeginS.o", "crtendS.o", "libc.so.6", "libc_nonshared.a",
             "libgcc.a", "libgcc_s.so.1", "libm.so.6", "libpthread.so.0", "libdl.so.2"]
    files = [os.path.realpath(shutil.which(x) or x) for x in ("cc", "ld", "ld.bfd", "as", "ar", "ranlib")]
    files.append(os.path.realpath(find(["cc", "-print-prog-name=cc1"])))
    files.append(os.path.realpath(find(["cc", "-print-prog-name=collect2"])))
    files += [os.path.realpath(find(["cc", "-print-file-name=" + n])) for n in names]
    files = [f for f in files if f and os.path.isfile(f)]
    return C.H([(f, C.sha256_file(f)) for f in files])


VERUS_KEEP = ["verus", "rust_verify", "z3", "libvstd.rlib", "vstd.vir", "libverus_builtin.rlib",
              "libverus_builtin_macros.so", "libverus_state_machines_macros.so"]


def verus_digest(verus_dir):
    files = [os.path.join(verus_dir, k) for k in VERUS_KEEP if os.path.exists(os.path.join(verus_dir, k))]
    return C.H([(os.path.basename(f), C.sha256_file(f)) for f in files])


COMPONENT_BINS = {"clippy": "clippy-driver", "rustfmt": "rustfmt"}


def _snapshot(root):
    out = {}
    for dp, dns, fns in os.walk(root):
        for fn in fns:
            p = os.path.join(dp, fn)
            st = os.lstat(p)
            out[os.path.relpath(p, root)] = (st.st_size, st.st_mtime_ns)
    return out


def ensure_components(template, timeout=900, cache_dir="/mbs/tools"):
    """`rustup component add` the template's components that the image lacks (rust:*-bookworm ships the
    minimal profile). rustup verifies every dist artifact's sha256. The added files are cached as a tar under
    cache_dir/components/ and re-extracted next time; safety does not rest on the cache: every caller then
    checks host_toolchain_digest against the template (toolchain_drift)."""
    import tarfile
    tcd = toolchain_dir(template)
    want = sorted(c for c in template.get("components") or []
                  if c in COMPONENT_BINS and not os.path.exists(os.path.join(tcd, "bin", COMPONENT_BINS[c])))
    if not want:
        return []
    cached = os.path.join(cache_dir, "components", "%s-%s.tar" % (os.path.basename(tcd), "+".join(want)))
    if os.path.exists(cached):
        try:
            with tarfile.open(cached) as tf:
                for m in tf.getmembers():
                    if m.name.startswith("/") or ".." in m.name.split("/") or not (m.isfile() or m.issym()):
                        raise ValueError("unsafe member %s" % m.name)
                tf.extractall(tcd)
            if all(os.path.exists(os.path.join(tcd, "bin", COMPONENT_BINS[c])) for c in want):
                return want
        except (OSError, ValueError, tarfile.TarError):
            pass
    before = _snapshot(tcd)
    rustup = shutil.which("rustup") or "/usr/local/cargo/bin/rustup"
    p = subprocess.run([rustup, "component", "add", "--toolchain", os.path.basename(tcd)] + want,
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout,
                       env=dict(os.environ, RUSTUP_HOME=os.environ.get("RUSTUP_HOME", "/usr/local/rustup")))
    if p.returncode != 0:
        raise RuntimeError("toolchain_drift: rustup component add %s failed: %s"
                           % (" ".join(want), p.stderr.decode(errors="replace")[-300:]))
    after = _snapshot(tcd)
    changed = sorted(r for r, v in after.items() if before.get(r) != v)
    try:
        os.makedirs(os.path.dirname(cached), exist_ok=True)
        tmp = cached + ".tmp%d" % os.getpid()
        with tarfile.open(tmp, "w") as tf:
            for r in changed:
                tf.add(os.path.join(tcd, r), arcname=r, recursive=False)
        os.replace(tmp, cached)
    except OSError:
        pass
    return want


def template_digests(template, verus_dir=None):
    """The §4 toolchain block (+ verus digest) computed inside the image."""
    ensure_components(template)
    tcd = toolchain_dir(template)
    out = {"toolchain_id": toolchain_id(D.host_triple(template), tcd),
           "host_toolchain": host_toolchain_digest(tcd), "hosttools": hosttools_digest()}
    if verus_dir:
        out["verus"] = verus_digest(verus_dir)
    return out


# ------------------------------------------------------------------ Verus (pinned release zip)
# The template pins one x86-linux Verus zip by sha256 (`verus.asset_sha256`; upstream `verus-x86-linux/` layout).
# Upstream's rolling-release assets disappear after about a day, so templates point `verus.url` at a durable copy:
# MBS serves template-pinned tool archives at /api/mbs/v1/artifacts/blob/<sha256> (mirrored from `verus.mirror`).
VERUS_URL = "https://github.com/verus-lang/verus/releases/download/release%2F{v}/verus-{v}-x86-linux.zip"
VERUS_TOP = "verus-x86-linux"
VERUS_MAX_BYTES = 1 << 30


def verus_root(template, tools="/mbs/tools"):
    """Unpacked location of the pinned zip, keyed by version and zip sha256 (a re-pinned zip never reuses a dir)."""
    vz = template.get("verus") or {}
    sha = (vz.get("asset_sha256") or "")[:16]
    return os.path.join(tools, "verus-%s%s" % (vz.get("version"), "-" + sha if sha else ""), VERUS_TOP)


def verus_cas_path(sha, cas="/mbs/cas"):
    return os.path.join(cas, sha[:2], sha)


def verus_zip(template, fetch=None, blob=None, cas="/mbs/cas"):
    """The pinned zip's bytes, sha256-checked. Sources in order: the local CAS (the recorder's host stages it
    there), `blob(sha)` (T2: the plan's presigned CAS URL), `verus.url`, then upstream's release URL."""
    vz = template.get("verus") or {}
    want = vz.get("asset_sha256")
    if not want or not re.match(r"^[0-9a-f]{64}$", want):
        raise RuntimeError("toolchain_drift: the template pins no Verus zip (verus.asset_sha256)")
    tried = []
    p = verus_cas_path(want, cas) if cas else None
    if p and os.path.isfile(p):
        with open(p, "rb") as f:
            data = f.read()
        if C.sha256_bytes(data) == want:
            return data
        tried.append("local CAS: sha256 mismatch")
    if blob is not None:
        try:
            return blob(want)  # Prep.blob: gunzip + sha256 check
        except Exception as e:  # noqa: BLE001 - fall through to the template URL
            tried.append("CAS blob: %s" % str(e)[:120])
    for url in [u for u in (vz.get("url"), VERUS_URL.format(v=vz.get("version"))) if u]:
        try:
            data = (fetch or http_get)(url)
        except Exception as e:  # noqa: BLE001 - next source
            tried.append("%s: %s" % (url.split("?")[0], str(e)[:120]))
            continue
        if C.sha256_bytes(data) == want:
            return data
        tried.append("%s: sha256 %s" % (url.split("?")[0], C.sha256_bytes(data)[:12]))
    raise RuntimeError("toolchain_drift: no source yields the pinned Verus zip %s (%s)" % (want[:12], "; ".join(tried)))


def unpack_verus(data, dst):
    """Unzip the `verus-x86-linux/` tree into dst atomically (members outside it or escaping it are refused)."""
    import zipfile
    if os.path.exists(os.path.join(dst, "verus")):
        return dst
    tmp = dst + ".tmp%d" % os.getpid()
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            name = info.filename
            parts = name.split("/")
            if name.startswith("/") or ".." in parts or parts[0] != VERUS_TOP:
                shutil.rmtree(tmp, ignore_errors=True)
                raise RuntimeError("toolchain_drift: unexpected member %r in the Verus zip" % name[:80])
            total += info.file_size
            if total > VERUS_MAX_BYTES:
                shutil.rmtree(tmp, ignore_errors=True)
                raise RuntimeError("toolchain_drift: the Verus zip unpacks to more than 1 GiB")
            p = z.extract(info, tmp)
            mode = (info.external_attr >> 16) & 0o777
            if not info.is_dir():
                # readable by the jailed uid; executable bits as packed
                os.chmod(p, (mode | 0o444) & 0o755 if mode else 0o644)
    for dp, dns, fns in os.walk(tmp):
        os.chmod(dp, 0o755)
    inner = os.path.join(tmp, VERUS_TOP)
    if not os.path.isfile(os.path.join(inner, "verus")):
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError("toolchain_drift: the Verus zip has no %s/verus" % VERUS_TOP)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.replace(inner, dst)
    except OSError:
        pass  # a sibling container won the race (same bytes: the zip is pinned by sha256)
    shutil.rmtree(tmp, ignore_errors=True)
    return dst


def ensure_verus(template, tools="/mbs/tools", fetch=None, blob=None, cas="/mbs/cas"):
    """The pinned Verus, unpacked once per tools cache. Safety does not rest on the cache: every caller then
    checks verus_digest against the template (`toolchain_drift`)."""
    dst = verus_root(template, tools)
    if os.path.exists(os.path.join(dst, "verus")):
        return dst
    return unpack_verus(verus_zip(template, fetch=fetch, blob=blob, cas=cas), dst)


# ------------------------------------------------------------------ check nodes (recorder + T2)
def check_env(home, toolchain, extra_path=""):
    path = "%s/bin:%s/usr/local/cargo/bin:/usr/bin:/bin" % (toolchain, extra_path + ":" if extra_path else "")
    return {"PATH": path, "LC_ALL": "C", "HOME": home, "RUSTUP_HOME": "/usr/local/rustup",
            "RUSTUP_TOOLCHAIN": os.path.basename(toolchain)}


def check_argv(n, toolchain, verus_dir):
    rt = C.Roots(TOOLCHAIN=toolchain, VERUS=verus_dir)
    return [rt.denorm(a) for a in n["cmd"]["args"]]


VERUS_TIMING = re.compile(r"\s*\(?\b\d+(?:\.\d+)?\s*(?:ms|s|sec|secs|seconds)\b\)?")
VERUS_DIAG = re.compile(r"^(?:error|warning)(?:\[[A-Za-z0-9]+\])?: ")


def verus_summary(text):
    """What a Verus node's output pins: the last `verification results::` line plus every distinct error/warning
    header, sorted (--num-threads reorders diagnostics), with any timing figures removed. Notes (trigger choices)
    and source excerpts are left out. A clean run is just the results line, as in the PoC."""
    lines = text.splitlines()
    res = [x.strip() for x in lines if x.startswith("verification results::")]
    out = [VERUS_TIMING.sub("", res[-1]).strip()] if res else []
    out += sorted({VERUS_TIMING.sub("", x.rstrip()) for x in lines if VERUS_DIAG.match(x)})
    return "\n".join(out)


def summarize(kind, text):
    if kind == "verus":
        return verus_summary(text)
    if kind == "guard":
        return text.strip().splitlines()[-1] if text.strip() else ""
    return ""


def run_check_in(n, repo_dir, toolchain, verus_dir, runner=None, home="/tmp", timeout=1800):
    """runner(argv, cwd, env, timeout) -> (code, text); default = plain subprocess (recorder)."""
    args = check_argv(n, toolchain, verus_dir)
    cwd = os.path.join(repo_dir, n["cmd"]["cwd"]) if n["cmd"]["cwd"] else repo_dir
    env = check_env(home, toolchain)
    if runner is None:
        p = subprocess.run(args, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=timeout)
        code, text = p.returncode, p.stdout.decode(errors="replace")
    else:
        code, text = runner(args, cwd, env, timeout)
    return code, summarize(n["kind"], text), text


# ------------------------------------------------------------------ git object ids (verify extracted files)
def git_tree_id(path):
    """Object id git would give the directory at path (files, executables, symlinks, subtrees)."""
    entries = []
    for name in os.listdir(path):
        p = os.path.join(path, name)
        if os.path.islink(p):
            entries.append((name.encode(), b"120000", C.git_blob_id(os.readlink(p).encode()), False))
        elif os.path.isdir(p):
            entries.append((name.encode(), b"40000", git_tree_id(p), True))
        else:
            with open(p, "rb") as f:
                data = f.read()
            mode = b"100755" if os.stat(p).st_mode & 0o100 else b"100644"
            entries.append((name.encode(), mode, C.git_blob_id(data), False))
    entries.sort(key=lambda e: e[0] + (b"/" if e[3] else b""))
    body = b"".join(m + b" " + nm + b"\0" + bytes.fromhex(h) for nm, m, h, _ in entries)
    import hashlib
    return hashlib.sha1(b"tree %d\0" % len(body) + body).hexdigest()


def git_object_id(path):
    if os.path.islink(path):
        return C.git_blob_id(os.readlink(path).encode())
    if os.path.isdir(path):
        return git_tree_id(path)
    with open(path, "rb") as f:
        return C.git_blob_id(f.read())


# ------------------------------------------------------------------ HTTP (stdlib)
def http_get(url, timeout=300, headers=None, retries=3):
    import urllib.request
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=dict(headers or {}, **{"User-Agent": "mbs-node-exec"}))
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001 - network: retry then surface
            last = e
            time.sleep(1 + attempt * 2)
    raise RuntimeError("GET %s failed: %s" % (url.split("?")[0], last))


# ------------------------------------------------------------------ upstream sources + registry index (T2)
CRATES_IO_SRC = "$CARGO_HOME/registry/src/index.crates.io-1949cf8c6b5b557f"
INDEX_URL = "https://index.crates.io/"


def index_path(name):
    """crates.io sparse-index path of a package (also its path under cargo's registry/index/*/.cache)."""
    n = name.lower()
    if len(n) <= 2:
        return "%d/%s" % (len(n), n)
    if len(n) == 3:
        return "3/%s/%s" % (n[0], n)
    return "%s/%s/%s" % (n[:2], n[2:4], n)


def index_cache_bytes(body):
    """cargo's sparse-index cache entry for one index file (cache v3, index v2): version byte, u32 LE index
    version, a revision string, then NUL-separated (version, JSON line) pairs. `--offline` uses it as is."""
    out = [b"\x03\x02\x00\x00\x00", b'etag: "mbs"', b"\x00"]
    for line in body.split(b"\n"):
        line = line.strip()
        if not line:
            continue
        vers = json.loads(line)["vers"].encode()
        out += [vers, b"\x00", line, b"\x00"]
    return b"".join(out)


def source_sets(nodes, blob_id, ws_rel):
    """What rustc may re-read from upstream crates (the T2 plan's `shared["upstream"]`).

    rustc reloads an upstream crate's source file when the path recorded in that crate's rmeta, mapped back
    through --remap-path-prefix, exists and hashes to the recorded src_hash; what it finds changes the crate hash
    (SVH) of the crate being compiled. The recorder always has every upstream source on disk, so T2 puts the same
    files there: for each rustc/clippy producer, the files its dep-info says it read. They are pinned by the
    consuming node's key (its `file` inputs are those rmetas, which carry every src_hash): a wrong file is ignored
    by rustc and ends as a mismatch, never as a forged match. Undeclared workspace files stay placeholders.

    blob_id(repo path) -> git blob id in the head tree; ws_rel = the template's workspace dir.
    -> {"registry": registry src dir, "of": {output path: set id}, "sets": {set id: {"crate"?, "ws"?, "out"?}}}
    """
    runs = {m["out_dir"]: m for m in nodes if m.get("kind") == "build-run"}
    of, sets, regs = {}, {}, set()
    for p in nodes:
        if p.get("kind") not in ("rustc", "clippy"):
            continue
        s = _source_set(p, runs, blob_id, ws_rel)
        if "crate" in s:
            regs.add(posixpath_dirname(s["crate"]["dir"]))
        if not s:
            continue
        sid = C.H(s)[:20]
        sets[sid] = s
        for path in p.get("outputs", {}):
            of[path] = sid
    out = {"of": of, "sets": sets}
    if len(regs) == 1:
        out["registry"] = regs.pop()
    return out


def posixpath_dirname(p):
    return p.rstrip("/").rsplit("/", 1)[0]


def _source_set(p, runs, blob_id, ws_rel):
    md = (p["cmd"].get("env") or {}).get("CARGO_MANIFEST_DIR", "").rstrip("/")
    crate = next((i for i in p.get("inputs", []) if i.get("t") == "crate"), None)
    run_dirs = [i["out_dir"] for i in p.get("inputs", []) if i.get("t") == "run"]
    files, ws, out = [], [], []
    for r in D.node_reads(p):
        if crate and md and r.startswith(md + "/"):
            files.append(r[len(md) + 1:])
        elif r.startswith("$WS/"):
            path = D.wsjoin(ws_rel, r[len("$WS/"):])
            oid = blob_id(path)
            if oid:
                ws.append([path, oid])
        else:
            od = next((d for d in run_dirs if r.startswith(d + "/") and d in runs), None)
            h = runs[od]["files"].get(r[len(od) + 1:]) if od else None
            if h:
                out.append([od, r[len(od) + 1:], h])
    s = {}
    if files:
        s["crate"] = {"name": crate["name"], "version": crate["version"], "checksum": crate["checksum"],
                      "dir": md, "files": files}
    if ws:
        s["ws"] = ws
    if out:
        s["out"] = out
    return s


def upstream_sids(node, up):
    """Source sets of the crates a rustc/clippy node links against (its `file` inputs' producers)."""
    if node.get("kind") not in ("rustc", "clippy"):
        return []
    of = (up or {}).get("of") or {}
    return sorted({of[i["path"]] for i in node.get("inputs", []) if i.get("t") == "file" and i["path"] in of})


def upstream_blobs(node, up):
    """CAS blobs (build-script outputs) the node's upstream source sets need."""
    out = []
    for sid in upstream_sids(node, up):
        for _od, _rel, h in up["sets"][sid].get("out", []):
            b = D.run_blob(h)
            if b:
                out.append(b)
    return out


# ------------------------------------------------------------------ T2 materialisation
class Prep:
    """Trusted preparation of one node's inputs at the fixed roots (root, network allowed)."""

    def __init__(self, spec, fetch=None, roots=None):
        self.spec = spec
        self.template = spec["template"]
        self.node = spec["node"]
        self.fetch = fetch or http_get
        r = roots or {}
        self.target = r.get("target", TARGET)
        self.cargo_home = r.get("cargo_home", CARGO_HOME)
        self.src = r.get("src", SRC)
        self.cache = r.get("cache", "/mbs/cache")
        self.toolchain = r.get("toolchain") or toolchain_dir(self.template)
        self.ws = D.wsjoin(self.src, self.template["workspace"])
        self.rt = C.Roots(TARGET=self.target, CARGO_HOME=self.cargo_home, WS=self.ws, TOOLCHAIN=self.toolchain)
        self._tar = None
        self._blobs = {}
        self.runs = {n["out_dir"]: n for n in spec.get("runs", [])}

    # blobs (gzip-1, named by sha256 of the raw bytes)
    def blob(self, sha):
        if sha in self._blobs:
            return self._blobs[sha]
        cp = os.path.join(self.cache, "cas", sha[:2], sha)
        if os.path.exists(cp):
            with open(cp, "rb") as f:
                raw = f.read()
            if C.sha256_bytes(raw) == sha:
                self._blobs[sha] = raw
                return raw
        url = self.spec["blobs"].get(sha)
        if not url:
            raise FileNotFoundError("blobs_missing: no URL for blob %s" % sha[:12])
        import gzip
        body = self.fetch(url)
        try:
            raw = gzip.decompress(body)
        except OSError:
            raw = body
        if C.sha256_bytes(raw) != sha:
            raise ValueError("blob_hash: blob %s does not hash to its name" % sha[:12])
        self._blobs[sha] = raw
        return raw

    def put_file(self, sha, dst, executable=False, transform=None):
        raw = self.blob(sha)
        if transform:
            raw = transform(raw)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.lexists(dst):
            os.unlink(dst)
        with open(dst, "wb") as f:
            f.write(raw)
        os.chmod(dst, 0o755 if executable else 0o644)

    # head tarball
    def tar(self):
        if self._tar is None:
            src = self.spec["source"]
            data = self.fetch(src["url"])
            self._tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")
            names = self._tar.getnames()
            self._prefix = names[0].split("/")[0] + "/" if names and "/" in names[0] or \
                (names and self._tar.getmember(names[0]).isdir()) else ""
        return self._tar

    def extract(self, rel, dest_root, only_manifests=None):
        """Extract repo path rel ("" = everything) from the head tarball into dest_root/rel."""
        tf = self.tar()
        pre = self._prefix
        want = pre + rel.rstrip("/") if rel else pre.rstrip("/")
        n = 0
        for m in tf.getmembers():
            name = m.name
            if not (name == want or name.startswith(want + "/") or (not rel and name.startswith(pre))):
                continue
            if pre and name == pre.rstrip("/"):
                continue  # the archive's own top-level directory (e.g. bingo-<sha>/), not a repo path
            relp = name[len(pre):] if name.startswith(pre) else name
            if not relp or relp.startswith("/") or ".." in relp.split("/"):
                continue
            dst = os.path.join(dest_root, relp)
            if m.isdir():
                os.makedirs(dst, exist_ok=True)
            elif m.issym():
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if os.path.lexists(dst):
                    os.unlink(dst)
                os.symlink(m.linkname, dst)
            elif m.isfile():
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with tf.extractfile(m) as fsrc, open(dst, "wb") as fdst:
                    shutil.copyfileobj(fsrc, fdst)
                os.chmod(dst, 0o755 if m.mode & 0o100 else 0o644)
            n += 1
        return n

    def git_input(self, path, oid, dest_root):
        self.extract(path, dest_root)
        p = os.path.join(dest_root, path) if path else dest_root
        if not os.path.lexists(p):
            raise FileNotFoundError("inputs: %s missing from the head tarball" % path)
        got = git_object_id(p)
        if got != oid:
            top = ""
            if os.path.isdir(p):  # what the tarball held, for the reject message (the claim is a single id)
                top = " (" + ", ".join("%s=%s" % (x, git_object_id(os.path.join(p, x))[:8])
                                       for x in sorted(os.listdir(p))[:40]) + ")"
            raise ValueError("inputs: %s has object id %s, node claims %s%s"
                             % (path or "/", got[:12], (oid or "")[:12], top))

    def skeleton(self, inp):
        """Every workspace path as an empty placeholder, manifests with real (checked) content."""
        ws_rel = self.template["workspace"]
        tf = self.tar()
        names = []
        for m in tf.getmembers():
            relp = m.name[len(self._prefix):]
            if relp and D.under_ws(relp, ws_rel) and not m.isdir():
                names.append(relp)
        names.sort()
        if C.H(names) != inp["paths"]:
            raise ValueError("inputs: workspace path list of the head tarball does not match the node")
        for relp in names:
            dst = os.path.join(self.src, relp)
            if os.path.lexists(dst):
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            if relp in inp["manifests"]:
                self.extract(relp, self.src)
                if git_object_id(dst) != inp["manifests"][relp]:
                    raise ValueError("inputs: manifest %s does not match its blob id" % relp)
            else:
                open(dst, "wb").close()

    def crate(self, inp, manifest_dir):
        """Unpack a locked registry crate (sha256 == Cargo.lock checksum) where the node expects it."""
        name, ver, ck = inp["name"], inp["version"], inp["checksum"]
        dst_parent = os.path.dirname(self.rt.denorm(manifest_dir.rstrip("/")))
        if os.path.exists(os.path.join(dst_parent, "%s-%s" % (name, ver), ".cargo-ok")):
            return
        data = self.crate_data(name, ver, ck)
        os.makedirs(dst_parent, exist_ok=True)
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
            for m in tf.getmembers():
                if m.name.startswith("/") or ".." in m.name.split("/") or not (m.isfile() or m.isdir()):
                    continue
                tf.extract(m, dst_parent)
        # crates.io tarballs keep their author's modes (fnv-1.0.7 ships 0640 sources); the jailed compiler runs
        # as nobody, so make the unpacked crate world-readable the way cargo's own (same-user) unpack effectively is
        for dp, dns, fns in os.walk(os.path.join(dst_parent, "%s-%s" % (name, ver))):
            os.chmod(dp, 0o755)
            for fn in fns:
                fp = os.path.join(dp, fn)
                if not os.path.islink(fp):
                    os.chmod(fp, 0o755 if os.stat(fp).st_mode & 0o100 else 0o644)
        with open(os.path.join(dst_parent, "%s-%s" % (name, ver), ".cargo-ok"), "w") as f:
            f.write('{"v":1}')

    def crate_data(self, name, ver, ck):
        """The .crate bytes whose sha256 is the Cargo.lock checksum (shared cache, else crates.io)."""
        cp = os.path.join(self.cache, "crates", ck + ".crate")
        data = None
        if os.path.exists(cp):
            with open(cp, "rb") as f:
                data = f.read()
            if C.sha256_bytes(data) != ck:
                data = None
        if data is None:
            url = None
            for c in self.spec.get("crates", []):
                if c.get("checksum") == ck:
                    url = c.get("url")
            url = url or "https://static.crates.io/crates/%s/%s-%s.crate" % (name, name, ver)
            data = self.fetch(url)
            if C.sha256_bytes(data) != ck:
                raise ValueError("inputs: crate %s-%s does not match its Cargo.lock checksum" % (name, ver))
            os.makedirs(os.path.dirname(cp), exist_ok=True)
            tmp = cp + ".tmp%d" % os.getpid()
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, cp)
        return data

    def crate_files(self, name, ver, ck, manifest_dir, files):
        """Only the listed files of a locked registry crate (an upstream crate's dep-info reads)."""
        root = self.rt.denorm(manifest_dir.rstrip("/"))
        if os.path.basename(root) != "%s-%s" % (name, ver) or not manifest_dir.startswith("$CARGO_HOME/registry/src/") \
                or ".." in manifest_dir.split("/"):
            raise ValueError("inputs: crate %s-%s does not live in %s" % (name, ver, manifest_dir))
        if os.path.exists(os.path.join(root, ".cargo-ok")):
            return 0
        want = {}
        for rel in files:
            if not rel or rel.startswith("/") or ".." in rel.split("/"):
                raise ValueError("inputs: bad upstream path %s in %s-%s" % (rel, name, ver))
            want["%s-%s/%s" % (name, ver, rel)] = rel
        n = 0
        with tarfile.open(fileobj=io.BytesIO(self.crate_data(name, ver, ck)), mode="r:gz") as tf:
            for m in tf.getmembers():
                rel = want.get(m.name)
                if rel is None or not m.isfile():
                    continue
                dst = os.path.join(root, rel)
                if os.path.lexists(dst):
                    continue
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with tf.extractfile(m) as fsrc, open(dst, "wb") as fdst:
                    shutil.copyfileobj(fsrc, fdst)
                os.chmod(dst, 0o755 if m.mode & 0o100 else 0o644)
                n += 1
        for dp, dns, fns in os.walk(root):
            os.chmod(dp, 0o755)
        return n

    def ws_file(self, path, oid):
        """One workspace file from the head tarball, checked against its git blob id."""
        dst = os.path.join(self.src, path)
        if os.path.lexists(dst) and not os.path.isdir(dst) and git_object_id(dst) == oid:
            return
        self.extract(path, self.src)
        if not os.path.lexists(dst) or git_object_id(dst) != oid:
            raise ValueError("inputs: upstream source %s does not match its blob id" % path)

    def run_file(self, out_dir, rel, h):
        # prep runs as root after the toolchain check: a claimed path must not reach outside the target dir
        if not out_dir.startswith("$TARGET/") or ".." in out_dir.split("/") or not rel or rel.startswith("/") \
                or ".." in rel.split("/"):
            raise ValueError("inputs: bad build-script output path %s/%s" % (out_dir, rel))
        dst = os.path.join(self.rt.denorm(out_dir), rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if h.startswith("L:"):
            if os.path.lexists(dst):
                os.unlink(dst)
            os.symlink(self.rt.denorm(h[2:]), dst)
            return
        if h.startswith("R:"):
            sha, _, x = h[2:].partition("+")
            self.put_file(sha, dst, bool(x), transform=lambda b: self.rt.denorm(b.decode("utf-8")).encode())
            return
        sha, _, x = h.partition("+")
        self.put_file(sha, dst, bool(x))

    def run_files(self, rn):
        if not rn["out_dir"].startswith("$TARGET/") or ".." in rn["out_dir"].split("/"):
            raise ValueError("inputs: bad build-script output dir %s" % rn["out_dir"])
        os.makedirs(self.rt.denorm(rn["out_dir"]), exist_ok=True)
        for rel, h in rn["files"].items():
            self.run_file(rn["out_dir"], rel, h)

    def upstream(self):
        """The source files the node's upstream crates were compiled from (see `source_sets`)."""
        up = self.spec.get("upstream") or {}
        sets = up.get("sets") or {}
        crates = {}
        for sid in upstream_sids(self.node, up):
            s = sets[sid]
            c = s.get("crate")
            if c:
                crates.setdefault((c["name"], c["version"], c["checksum"], c["dir"]), set()).update(c["files"])
            for path, oid in s.get("ws", []):
                self.ws_file(path, oid)
            for od, rel, h in s.get("out", []):
                self.run_file(od, rel, h)
        for (name, ver, ck, md), files in sorted(crates.items()):
            self.crate_files(name, ver, ck, md, sorted(files))
        return len(crates)

    def registry(self):
        """Plan node: `cargo --offline` resolves through the sparse-index cache and reads every package's
        manifest from its unpacked source. Provide both from the sources the recorder's `cargo fetch --locked`
        used: each locked crate (checksum-checked) and its crates.io index file (trusted prep, network)."""
        reg = (self.spec.get("upstream") or {}).get("registry") or CRATES_IO_SRC
        crates = [c for c in self.spec.get("crates", []) if c.get("checksum")]
        dl = self.rt.denorm(reg).replace("/registry/src/", "/registry/cache/", 1)
        os.makedirs(dl, exist_ok=True)
        for c in crates:
            self.crate(c, "%s/%s-%s" % (reg, c["name"], c["version"]))
            # cargo opens the downloaded .crate before it looks at the unpacked dir
            with open(os.path.join(dl, "%s-%s.crate" % (c["name"], c["version"])), "wb") as f:
                f.write(self.crate_data(c["name"], c["version"], c["checksum"]))
        idx = self.rt.denorm(reg).replace("/registry/src/", "/registry/index/", 1)
        names = sorted({c["name"].lower() for c in crates})
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(16) as ex:
            bodies = list(ex.map(lambda nm: self.fetch(INDEX_URL + index_path(nm)), names))
        for nm, body in zip(names, bodies):
            dst = os.path.join(idx, ".cache", index_path(nm))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as f:
                f.write(index_cache_bytes(body))
        with open(os.path.join(idx, "config.json"), "wb") as f:
            f.write(self.fetch(INDEX_URL + "config.json"))
        return len(names)

    def materialize(self):
        n = self.node
        for d in (self.target, self.src, self.ws):
            os.makedirs(d, exist_ok=True)
        if n["kind"] in D.CARGO_KINDS:
            md = n["cmd"]["env"].get("CARGO_MANIFEST_DIR", "")
            for i in n["inputs"]:
                if i["t"] == "git":
                    self.git_input(i["path"], i["id"], self.src)
                elif i["t"] == "crate":
                    self.crate(i, md)
                elif i["t"] == "file":
                    exe = n["kind"] == "build-run" and i["path"] == n["cmd"].get("bin")
                    self.put_file(i["sha"], self.rt.denorm(i["path"]), exe)
                elif i["t"] == "run":
                    rn = self.runs.get(i["out_dir"])
                    if rn is None or rn["output"] != i["output"]:
                        raise ValueError("inputs: build-run %s not provided" % i["out_dir"])
                    self.run_files(rn)
            if n["kind"] in ("rustc", "clippy"):
                self.upstream()
            for i in n["inputs"]:
                if i["t"] == "ws-skeleton":
                    self.skeleton(i)
        elif n["kind"] == "plan":
            self.extract(self.template["workspace"], self.src)
            pin = n["inputs"][0]
            names = sorted(self.ws_files())
            if C.H(names) != pin["paths"]:
                raise ValueError("inputs: workspace path list does not match the plan node")
            for p, oid in pin["manifests"].items():
                if git_object_id(os.path.join(self.src, p)) != oid:
                    raise ValueError("inputs: manifest %s does not match the plan node" % p)
            self.registry()
        else:
            for i in n["inputs"]:
                self.git_input(i["path"], i["id"], self.src)
        os.makedirs(self.rt.denorm(n["cmd"].get("cwd", "") or self.src) if n["kind"] in D.CARGO_KINDS else self.src,
                    exist_ok=True)

    def ws_files(self):
        ws_rel = self.template["workspace"]
        out = []
        for dp, dns, fns in os.walk(self.ws):
            for fn in fns:
                out.append(D.wsjoin(ws_rel, os.path.relpath(os.path.join(dp, fn), self.ws)))
        return out

    def check_toolchain(self, need_verus=False, verus_dir=None):
        ensure_components(self.template)
        tc = self.template.get("toolchain") or {}
        got = {"toolchain_id": toolchain_id(D.host_triple(self.template), self.toolchain),
               "host_toolchain": host_toolchain_digest(self.toolchain), "hosttools": hosttools_digest()}
        for k, v in got.items():
            if tc.get(k) != v:
                raise RuntimeError("toolchain_drift: %s in the image is %s, template declares %s"
                                   % (k, v[:12], (tc.get(k) or "")[:12]))
        if need_verus:
            vd = verus_digest(verus_dir)
            if (self.template.get("verus") or {}).get("digest") != vd:
                raise RuntimeError("toolchain_drift: verus digest %s differs from the template" % vd[:12])


def chown_tree(root, uid=NOBODY):
    for dp, dns, fns in os.walk(root):
        os.lchown(dp, uid, uid)
        for x in dns + fns:
            os.lchown(os.path.join(dp, x), uid, uid)


# ------------------------------------------------------------------ T2 execution (after prep)
def exec_cargo(n, prep, runner, timeout):
    rt = prep.rt
    cmd = n["cmd"]
    env = {k: rt.denorm(v) for k, v in cmd["env"].items()}
    cwd = rt.denorm(cmd["cwd"])
    if n["kind"] == "build-run":
        od = rt.denorm(n["out_dir"])
        os.makedirs(od, exist_ok=True)
        if os.geteuid() == 0:
            chown_tree(prep.target)
        code, out, err = runner([rt.denorm(cmd["bin"])], cwd, env, timeout)
        res = dict(n, status=code, files=W.tree_manifest(od, rt),
                   stdout=D.canon_build_stdout(rt.norm(out.decode(errors="surrogateescape"))))
        return res, err
    args = [rt.denorm(a) for a in cmd["args"]]
    od = D.arg_value(args, "--out-dir")
    if od:
        os.makedirs(od, exist_ok=True)
    if os.geteuid() == 0:
        chown_tree(prep.target)
    tc = os.path.join(prep.toolchain, "bin")
    exe = [os.path.join(tc, "clippy-driver"), os.path.join(tc, "rustc")] if cmd["tool"] == "clippy-driver" \
        else [os.path.join(tc, "rustc")]
    code, out, err = runner(exe + args, cwd, env, timeout)
    outs, dfiles, denv = {}, [], {}
    for line in err.splitlines():
        if line.startswith(b'{') and b'"artifact":' in line:
            a = json.loads(line)
            path = a["artifact"] if os.path.isabs(a["artifact"]) else os.path.join(cwd, a["artifact"])
            if a.get("emit") == "dep-info":
                with open(path) as f:
                    dfiles, denv = W.parse_depinfo(rt.norm(f.read()))
                continue
            key = rt.norm(path) + (".real" if n.get("build_script_compile") and a.get("emit") == "link" else "")
            outs[key] = C.sha256_file(path)
    return dict(n, status=code, outputs=outs, depinfo_files=dfiles, env_deps=denv), err


def exec_plan(n, prep, runner, timeout, spec):
    """Replay cargo (base template stages) over the head workspace with the claimed outputs."""
    work = "/mbs/plan"
    os.makedirs(work, exist_ok=True)
    idx = {}
    for m in spec.get("plan_index", []):
        idx[m["cmd_hash"]] = m
    C.write_json(os.path.join(work, "index.json"), idx)
    C.write_json(os.path.join(work, "pipeline.json"), prep.template)
    log = os.path.join(work, "replay.log")
    open(log, "w").close()
    env = cargo_env(prep.template, prep.cargo_home, prep.target, prep.ws, os.path.join(work, "records"), "replay",
                    os.path.join(work, "pipeline.json"), prep.toolchain)
    env.update(MBS_REPLAY_INDEX=os.path.join(work, "index.json"), MBS_REPLAY_LOG=log)
    if os.geteuid() == 0:
        chown_tree(work)
        chown_tree(prep.target)
        chown_tree(prep.src)
        chown_tree(prep.cargo_home)
    status = 0
    err_all = b""
    for st in D.cargo_stages(prep.template):
        a = list(st["args"])
        a.insert(1, "-j%d" % int(spec.get("jobs", 8)))
        code, _, err = runner([os.path.join(prep.toolchain, "bin", "cargo")] + a, prep.ws, env, timeout)
        err_all += err
        if code != 0:
            status = code
            break
    seen, missing = set(), []
    with open(log) as f:
        for line in f:
            parts = line.split(" ", 2)
            if parts[0] == "OK":
                seen.add(parts[1])
            else:
                missing.append(line.strip())
    res = dict(n, status=0 if status == 0 and not missing else 1, cmds=sorted(seen))
    return res, err_all + ("\nreplay missing=%d %s" % (len(missing), missing[:3])).encode()


def plan_index(nodes):
    """Compact replay index of every cargo node (the T2 plan node's `plan_index`)."""
    out = []
    for m in nodes:
        if m["kind"] in ("rustc", "clippy"):
            out.append({"cmd_hash": m["cmd_hash"], "outputs": sorted(m["outputs"]), "depinfo": m.get("depinfo", ""),
                        "depinfo_path": m.get("depinfo_path")})
        elif m["kind"] == "build-run":
            out.append({"cmd_hash": m["cmd_hash"], "stdout": m["stdout"], "out_dir": m["out_dir"]})
    return sorted(out, key=lambda e: e["cmd_hash"])


def runs_for(node, nodes):
    """Build-run records a node's `run` inputs refer to (the T2 node entry's `runs`)."""
    by = {m["out_dir"]: m for m in nodes if m["kind"] == "build-run"}
    return [by[i["out_dir"]] for i in node.get("inputs", []) if i.get("t") == "run" and i["out_dir"] in by]


def cargo_env(template, cargo_home, target, ws, records, mode, policy_path, toolchain, cas=None,
              pyz="/mbs/mbs.pyz", wrapper_bin="/mbs/bin/rustc-wrapper"):
    env = {"PATH": "%s/bin:/usr/bin:/bin" % toolchain, "HOME": "/tmp", "LC_ALL": "C",
           "CARGO_HOME": cargo_home, "CARGO_TARGET_DIR": target, "RUSTC": os.path.join(toolchain, "bin", "rustc"),
           "RUSTC_WRAPPER": wrapper_bin, "MBS_MODE": mode, "MBS_PYZ": pyz,
           "MBS_TARGET": target, "MBS_CARGO_HOME": cargo_home, "MBS_WS": ws,
           "MBS_TOOLCHAIN": toolchain, "MBS_RECORDS": records, "MBS_POLICY": policy_path,
           "RUSTUP_HOME": "/usr/local/rustup", "RUSTUP_TOOLCHAIN": os.path.basename(toolchain)}
    if cas:
        env["MBS_CAS"] = cas
    env.update(template["cargo_env"])
    return env


def write_wrapper_bin(path="/mbs/bin/rustc-wrapper", pyz="/mbs/mbs.pyz"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("#!/bin/sh\nexec python3 %s wrapper \"$@\"\n" % pyz)
    os.chmod(path, 0o755)
    return path


def node_exec(spec, runner=None, fetch=None, roots=None, verus_tools="/mbs/tools", test_runner=None, env=None,
              fixture_dir=None, sock_dir=None):
    """Execute one node per a §21.2 node.json; returns the result line dict. `env` (default os.environ) is read
    for $MBS_PG_ADMIN_URL only (test nodes with services: ["postgres"]; a Dagger secret, never in node.json)."""
    from mbs import jail
    import base64
    t0 = time.time()
    n = spec["node"]
    res_line = {"key": n.get("key"), "ok": False, "output": None, "secs": 0.0, "exit": -1, "err": None,
                "tail_b64": ""}
    timeout = int(spec.get("timeout_s", 1800))
    runner = runner or jail.run_jailed
    try:
        prep = Prep(spec, fetch=fetch, roots=roots)
        if n["kind"] == "testlist":
            from mbs import testnodes
            res, err = testnodes.exec_testlist(prep, runner, timeout)
        elif n["kind"] == "test":
            from mbs import pgsock
            from mbs import testnodes
            kw = {"fixture_dir": fixture_dir} if fixture_dir else {}
            res, err = testnodes.exec_test(prep, test_runner or jail.test_runner_jailed,
                                           pg_admin_url=(os.environ if env is None else env).get(pgsock.ADMIN_ENV),
                                           sock_dir=sock_dir, **kw)
        else:
            res, err = _exec_node(spec, n, prep, runner, fetch, verus_tools, timeout)
        out = D.node_output(res)
        res_line.update(output=out, ok=out == n.get("output"), exit=res.get("status", -1))
        if not res_line["ok"]:
            res_line["err"] = "t2_mismatch"
            tail = (err[-3000:] if isinstance(err, bytes) else b"") + ("\n" + diff_detail(n, res)).encode()
            res_line["tail_b64"] = base64.b64encode(tail[-3000:]).decode()
    except Exception as e:  # noqa: BLE001 - every failure is a verdict, never a crash
        msg = str(e)
        code = msg.split(":", 1)[0] if re.match(r"^[a-z_]+:", msg) else "t2_error"
        res_line["err"] = code if code in ("toolchain_drift", "blob_hash", "blobs_missing", "inputs") else "t2_error"
        if code == "services_unavailable":
            res_line["err"] = "t2_error"   # infrastructure, never a verdict on the node
        res_line["tail_b64"] = base64.b64encode(("%s: %s" % (type(e).__name__, msg))[-3000:].encode()).decode()
    res_line["secs"] = round(time.time() - t0, 3)
    return res_line


def _exec_node(spec, n, prep, runner, fetch, verus_tools, timeout):
    """Build and check nodes: prep (toolchain, inputs), then run. -> (result node, log bytes)."""
    need_verus = n["kind"] == "verus"
    vdir = ensure_verus(spec["template"], verus_tools, fetch, blob=prep.blob, cas=None) if need_verus else None
    prep.check_toolchain(need_verus, vdir)
    prep.materialize()
    if n["kind"] == "plan":
        write_wrapper_bin()
    if os.geteuid() == 0:
        for d in (prep.target, prep.src):
            chown_tree(d)
    if n["kind"] in D.CARGO_KINDS:
        res, err = exec_cargo(n, prep, runner, timeout)
    elif n["kind"] == "plan":
        res, err = exec_plan(n, prep, runner, timeout, spec)
    else:
        def crun(argv, cwd, env, to):
            code, out, e = runner(argv, cwd, env, to, merge=True)
            return code, (out + e).decode(errors="replace")
        code, summary, text = run_check_in(n, prep.src, prep.toolchain, vdir, runner=crun)
        res = dict(n, status=code, summary=summary)
        err = text.encode()
    return res, err


def diff_detail(n, res):
    a = n.get("outputs") or n.get("files") or {}
    b = res.get("outputs") or res.get("files") or {}
    diffs = [k for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)]
    s = "differing outputs: %s" % diffs[:6]
    if n["kind"] == "build-run" and n.get("stdout") != res.get("stdout"):
        s += " stdout differs"
    if n["kind"] in ("rustc", "clippy"):
        ra, rb = set(D.node_reads(n)), set(D.node_reads(res))
        if ra != rb:
            s += " reads differ: claimed-only %s produced-only %s" % (sorted(ra - rb)[:3], sorted(rb - ra)[:3])
    if n["kind"] == "plan":
        s += " plan cmds claimed=%d replayed=%d" % (len(n.get("cmds", [])), len(res.get("cmds", [])))
    if n["kind"] == "testlist":
        for f in ("tests", "ignored"):
            ca, cb = set(n.get(f) or []), set(res.get(f) or [])
            if ca != cb:
                s += " %s claimed=%d listed=%d claimed-only %s listed-only %s" % (
                    f, len(ca), len(cb), sorted(ca - cb)[:3], sorted(cb - ca)[:3])
        if n.get("status") != res.get("status"):
            s += " exit claimed=%s got=%s" % (n.get("status"), res.get("status"))
    if n["kind"] == "test":
        from mbs import testnodes
        f = res.get("failure") or {}
        s = "tests did not pass in T2 (%s of %s repetitions failed): %s" % (
            f.get("failed_reps", "?"), f.get("reps", "?"), ", ".join(testnodes.failing_names(res)[:20]) or "?")
    return s


def main(argv):
    """`mbs node-exec FILE`: prints exactly one JSON line."""
    if len(argv) != 1:
        sys.stderr.write("usage: mbs node-exec NODE.json\n")
        return 2
    with open(argv[0]) as f:
        spec = json.load(f)
    line = node_exec(spec)
    sys.stdout.write(json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return 0

