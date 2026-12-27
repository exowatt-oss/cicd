"""T2 reproduces what the recorder had on disk: upstream crates' sources (rustc re-reads them and they change the
crate hash), cargo's registry index for the plan replay, and build-run output that does not depend on directory
order."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import gzip
import hashlib
import io
import json
import os
import shutil
import stat
import tarfile
import tempfile
import unittest

from mbs import common as C
from mbs import dagutil as D
from mbs import execnode as EX

REG = "$CARGO_HOME/registry/src/index.crates.io-1949cf8c6b5b557f"


def _tar(members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data, mode in members:
            ti = tarfile.TarInfo(name)
            ti.size, ti.mode = len(data), mode
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _crate(name, ver, files):
    data = _tar([("%s-%s/%s" % (name, ver, rel), body, 0o644) for rel, body in files.items()])
    return data, hashlib.sha256(data).hexdigest()


HEAD_FILES = {
    "backend/Cargo.toml": b"[workspace]\n",
    "backend/crates/core/Cargo.toml": b"[package]\nname='core'\n",
    "backend/crates/core/src/lib.rs": b"pub mod m;\n",
    "backend/crates/core/src/m.rs": b"pub fn f() {}\n",
    "backend/crates/core/README.md": b"not read by rustc\n",
    "backend/crates/app/src/main.rs": b"fn main() { core::m::f() }\n",
}
GEN = b"pub const X: u32 = 1;\n"
SERDE, SERDE_CK = _crate("serde", "1.0.0", {"Cargo.toml": b"[package]\n", "src/lib.rs": b"mod de;\n",
                                            "src/de.rs": b"//\n", "README.md": b"unread\n"})


def _nodes():
    """serde (registry, reads 2 files + its OUT_DIR), core (workspace, reads 2 files), app (links both)."""
    run = {"kind": "build-run", "out_dir": "$TARGET/debug/build/serde-1/out", "output": "r" * 64,
           "files": {"private.rs": C.sha256_bytes(GEN), "unread.bin": "b" * 64}, "cmd": {"env": {}}, "inputs": []}
    serde = {"kind": "rustc", "crate": "serde", "cmd_hash": "s", "cwd": "",
             "cmd": {"env": {"CARGO_MANIFEST_DIR": REG + "/serde-1.0.0"}, "cwd": REG + "/serde-1.0.0", "args": []},
             "inputs": [{"t": "crate", "name": "serde", "version": "1.0.0", "checksum": SERDE_CK},
                        {"t": "run", "out_dir": run["out_dir"], "output": run["output"]}],
             "outputs": {"$TARGET/debug/deps/libserde-1.rmeta": "1" * 64},
             "depinfo_files": [REG + "/serde-1.0.0/src/lib.rs", REG + "/serde-1.0.0/src/de.rs",
                               "$TARGET/debug/build/serde-1/out/private.rs"]}
    core = {"kind": "rustc", "crate": "core", "cmd_hash": "c",
            "cmd": {"env": {"CARGO_MANIFEST_DIR": "$WS/crates/core"}, "cwd": "$WS", "args": []},
            "inputs": [{"t": "git", "path": "backend/crates/core", "id": "x"}],
            "outputs": {"$TARGET/debug/deps/libcore-1.rmeta": "2" * 64, "$TARGET/debug/deps/libcore-1.rlib": "3" * 64},
            "depinfo_files": ["crates/core/src/lib.rs", "crates/core/src/m.rs"]}
    app = {"kind": "rustc", "crate": "app", "cmd_hash": "a",
           "cmd": {"env": {"CARGO_MANIFEST_DIR": "$WS/crates/app"}, "cwd": "$WS", "args": []},
           "inputs": [{"t": "file", "path": "$TARGET/debug/deps/libcore-1.rlib", "sha": "3" * 64},
                      {"t": "file", "path": "$TARGET/debug/deps/libserde-1.rmeta", "sha": "1" * 64}],
           "outputs": {"$TARGET/debug/deps/app-1": "4" * 64}, "depinfo_files": ["crates/app/src/main.rs"]}
    return [run, serde, core, app]


class SourceSetsTest(unittest.TestCase):
    def test_sets_cover_the_reads_of_every_producer_a_node_links_against(self):
        nodes = _nodes()
        up = EX.source_sets(nodes, lambda p: C.git_blob_id(HEAD_FILES[p]) if p in HEAD_FILES else None, "backend")
        self.assertEqual(up["registry"], REG)
        app = nodes[3]
        sids = EX.upstream_sids(app, up)
        self.assertEqual(len(sids), 2)
        sets = [up["sets"][s] for s in sids]
        crate = next(s["crate"] for s in sets if "crate" in s)
        self.assertEqual((crate["name"], crate["checksum"], sorted(crate["files"])),
                         ("serde", SERDE_CK, ["src/de.rs", "src/lib.rs"]))
        ws = next(s["ws"] for s in sets if "ws" in s)
        self.assertEqual([p for p, _ in ws], ["backend/crates/core/src/lib.rs", "backend/crates/core/src/m.rs"])
        self.assertEqual(EX.upstream_blobs(app, up), [C.sha256_bytes(GEN)])  # the read OUT_DIR file only
        # a crate has no upstream of its own, build-runs never get any
        self.assertEqual(EX.upstream_sids(nodes[2], up), [])
        self.assertEqual(EX.upstream_sids(nodes[0], up), [])


class PrepUpstreamTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mbs-up-")
        self.roots = {k: os.path.join(self.d, k) for k in ("src", "target", "cargo_home", "cache", "toolchain")}
        self.tarball = _tar([("bingo-abc/" + p, b, 0o644) for p, b in HEAD_FILES.items()])

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def fetch(self, url, **kw):
        if url == "src":
            return self.tarball
        if url.startswith("blob:"):
            return gzip.compress(GEN, 1)
        if url.endswith("serde-1.0.0.crate"):
            return SERDE
        raise AssertionError("unexpected fetch %s" % url)

    def prep(self, node, up, **extra):
        spec = dict({"template": {"workspace": "backend"}, "node": node, "source": {"url": "src"}, "crates": [],
                     "upstream": up, "blobs": {C.sha256_bytes(GEN): "blob:gen"}}, **extra)
        return EX.Prep(spec, fetch=self.fetch, roots=self.roots)

    def path(self, root, rel):
        return os.path.join(self.roots[root], rel)

    def test_upstream_materialises_exactly_the_read_files(self):
        nodes = _nodes()
        up = EX.source_sets(nodes, lambda p: C.git_blob_id(HEAD_FILES[p]) if p in HEAD_FILES else None, "backend")
        p = self.prep(nodes[3], up)
        self.assertEqual(p.upstream(), 1)
        reg = "registry/src/index.crates.io-1949cf8c6b5b557f/serde-1.0.0"
        with open(self.path("cargo_home", reg + "/src/de.rs"), "rb") as f:
            self.assertEqual(f.read(), b"//\n")
        self.assertEqual(stat.S_IMODE(os.stat(self.path("cargo_home", reg + "/src/lib.rs")).st_mode), 0o644)
        self.assertFalse(os.path.exists(self.path("cargo_home", reg + "/README.md")))
        self.assertFalse(os.path.exists(self.path("cargo_home", reg + "/.cargo-ok")))  # not a full unpack
        with open(self.path("src", "backend/crates/core/src/m.rs"), "rb") as f:
            self.assertEqual(f.read(), HEAD_FILES["backend/crates/core/src/m.rs"])
        with open(self.path("target", "debug/build/serde-1/out/private.rs"), "rb") as f:
            self.assertEqual(f.read(), GEN)
        self.assertFalse(os.path.exists(self.path("target", "debug/build/serde-1/out/unread.bin")))

    def test_a_workspace_file_that_is_not_the_claimed_blob_is_refused(self):
        nodes = _nodes()
        up = EX.source_sets(nodes, lambda p: "0" * 40 if p.endswith("m.rs") else
                            (C.git_blob_id(HEAD_FILES[p]) if p in HEAD_FILES else None), "backend")
        with self.assertRaisesRegex(ValueError, "^inputs: upstream source backend/crates/core/src/m.rs"):
            self.prep(nodes[3], up).upstream()

    def test_crate_paths_cannot_escape_the_crate(self):
        p = self.prep(_nodes()[3], {})
        with self.assertRaisesRegex(ValueError, "^inputs: bad upstream path"):
            p.crate_files("serde", "1.0.0", SERDE_CK, REG + "/serde-1.0.0", ["../../etc/passwd"])
        for md in (REG + "/other-1.0.0", "$TOOLCHAIN/lib/serde-1.0.0", REG + "/../../../x/serde-1.0.0"):
            with self.assertRaisesRegex(ValueError, "^inputs: crate serde-1.0.0 does not live in"):
                p.crate_files("serde", "1.0.0", SERDE_CK, md, ["src/lib.rs"])
        for od, rel in (("$TARGET/debug/build/x/out", "../../../../usr/bin/cc"), ("$TOOLCHAIN/bin", "rustc"),
                        ("$TARGET/../usr", "x"), ("$TARGET/a/out", "/etc/passwd")):
            with self.assertRaisesRegex(ValueError, "^inputs: bad build-script output path"):
                p.run_file(od, rel, "a" * 64)

    def test_plan_gets_every_locked_crate_and_the_registry_index_cache(self):
        idx = {"se/rd/serde": b'{"name":"serde","vers":"0.9.0","deps":[],"cksum":"aa"}\n'
                              b'{"name":"serde","vers":"1.0.0","deps":[],"cksum":"%s","yanked":true}\n'
                              % SERDE_CK.encode(),
               "config.json": b'{"dl":"https://static.crates.io/crates"}'}

        def fetch(url, **kw):
            if url.startswith(EX.INDEX_URL):
                return idx[url[len(EX.INDEX_URL):]]
            return self.fetch(url)
        crates = [{"name": "serde", "version": "1.0.0", "checksum": SERDE_CK, "url": "x/serde-1.0.0.crate"}]
        p = self.prep({"kind": "plan"}, {"registry": REG}, crates=crates)
        p.fetch = fetch
        self.assertEqual(p.registry(), 1)
        base = "registry/index/index.crates.io-1949cf8c6b5b557f/"
        with open(self.path("cargo_home", base + ".cache/se/rd/serde"), "rb") as f:
            cache = f.read()
        self.assertEqual(cache[:5], b"\x03\x02\x00\x00\x00")
        parts = cache[5:].split(b"\x00")
        self.assertEqual(parts[0], b'etag: "mbs"')
        self.assertEqual(parts[1::2][:2], [b"0.9.0", b"1.0.0"])
        self.assertEqual(json.loads(parts[4])["cksum"], SERDE_CK)
        self.assertEqual(parts[-1], b"")
        with open(self.path("cargo_home", base + "config.json"), "rb") as f:
            self.assertEqual(f.read(), idx["config.json"])
        unpacked = self.path("cargo_home", "registry/src/index.crates.io-1949cf8c6b5b557f/serde-1.0.0")
        self.assertTrue(os.path.exists(os.path.join(unpacked, ".cargo-ok")))
        self.assertTrue(os.path.exists(os.path.join(unpacked, "README.md")))
        dl = "registry/cache/index.crates.io-1949cf8c6b5b557f/serde-1.0.0.crate"
        with open(self.path("cargo_home", dl), "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(), SERDE_CK)

    def test_index_paths_follow_the_sparse_protocol(self):
        self.assertEqual([EX.index_path(n) for n in ("a", "ab", "Fnv", "vstd", "serde_json")],
                         ["1/a", "2/ab", "3/f/fnv", "vs/td/vstd", "se/rd/serde_json"])


class BuildStdoutTest(unittest.TestCase):
    def test_rerun_if_changed_lines_are_sorted_in_place(self):
        a = ("cargo:rustc-cfg=x\ncargo:rerun-if-changed=b.h\ncargo:rerun-if-changed=a.h\nwarn\n"
             "cargo::rerun-if-changed=c\n")
        b = ("cargo:rustc-cfg=x\ncargo::rerun-if-changed=c\ncargo:rerun-if-changed=b.h\nwarn\n"
             "cargo:rerun-if-changed=a.h\n")
        self.assertEqual(D.canon_build_stdout(a), D.canon_build_stdout(b))
        self.assertEqual(D.canon_build_stdout(a), "cargo:rustc-cfg=x\ncargo::rerun-if-changed=c\n"
                         "cargo:rerun-if-changed=a.h\nwarn\ncargo:rerun-if-changed=b.h\n")
        self.assertNotEqual(D.canon_build_stdout(a), D.canon_build_stdout(a.replace("b.h", "d.h")))

    def test_every_other_line_keeps_its_order(self):
        a = "cargo:rustc-link-lib=static=b\ncargo:rustc-link-lib=static=a\ncargo:rerun-if-changed=z\n"
        self.assertEqual(D.canon_build_stdout(a), a)

    def test_t2_records_build_script_stdout_in_canonical_order(self):
        d = tempfile.mkdtemp(prefix="mbs-br-")
        self.addCleanup(shutil.rmtree, d, True)
        roots = {k: os.path.join(d, k) for k in ("src", "target", "cargo_home", "cache", "toolchain")}
        node = {"kind": "build-run", "out_dir": "$TARGET/debug/build/ring-1/out",
                "cmd": {"bin": "$TARGET/debug/build/ring-2/build-script-build", "env": {}, "cwd": "$CARGO_HOME"}}
        prep = EX.Prep({"template": {"workspace": "backend"}, "node": node, "source": {"url": "x"}}, roots=roots)
        os.makedirs(roots["cargo_home"])

        def runner(argv, cwd, env, timeout):
            return 0, b"cargo:rerun-if-changed=crypto/z.c\ncargo:rerun-if-changed=crypto/a.c\n", b""
        res, _ = EX.exec_cargo(node, prep, runner, 60)
        self.assertEqual(res["stdout"], "cargo:rerun-if-changed=crypto/a.c\ncargo:rerun-if-changed=crypto/z.c\n")


class WarmTargetTest(unittest.TestCase):
    def test_a_target_recorded_by_other_tooling_starts_empty(self):
        from mbs import record as R
        d = tempfile.mkdtemp(prefix="mbs-tgt-")
        self.addCleanup(shutil.rmtree, d, True)
        t = os.path.join(d, "target")
        os.makedirs(os.path.join(t, ".mbs-records"))
        with open(os.path.join(t, "stale"), "w") as f:
            f.write("x")
        self.assertTrue(R.reset_target(t, "new"))  # no stamp + not empty: unknown tooling
        self.assertEqual(os.listdir(t), [".mbs-tooling"])
        os.makedirs(os.path.join(t, "debug"))
        self.assertFalse(R.reset_target(t, "new"))  # same tooling: warm target kept
        self.assertIn("debug", os.listdir(t))
        self.assertTrue(R.reset_target(t, "newer"))
        self.assertNotIn("debug", os.listdir(t))
        os.makedirs(os.path.join(t, "debug"))
        self.assertTrue(R.reset_target(t, "newer", clean=True))
        self.assertNotIn("debug", os.listdir(t))
        e = os.path.join(d, "empty")
        os.makedirs(e)
        self.assertFalse(R.reset_target(e, "new"))


if __name__ == "__main__":
    unittest.main()
