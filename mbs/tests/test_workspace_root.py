"""`"workspace": ""`: a cargo workspace at the repository root (omega-star), and the guarantee that every existing
`backend/` template renders byte for byte as before (golden hashes recorded with the pre-patch code)."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import copy
import io
import json
import os
import shutil
import tarfile
import tempfile
import unittest

from mbs import dagutil as D
from mbs import execnode as EX
from mbs import t0 as T0
from mbs.common import H

import synth
import wsgolden

WS = "backend/"
ROOT_PKG = b'[package]\nname = "rootpkg"\nversion = "0.1.0"\nedition = "2024"\n\n'
CLIENT = {  # a separate cargo workspace nested in the repo, not a member
    "client/Cargo.toml": b'[workspace]\nmembers = ["app"]\n',
    "client/Cargo.lock": b"version = 4\n",
    "client/.cargo/config.toml": b"[build]\njobs = 2\n",
    "client/app/Cargo.toml": b'[package]\nname = "client-app"\nversion = "0.1.0"\nedition = "2024"\n',
    "client/app/src/main.rs": b"fn main() {}\n",
}


def strip(p):
    """The backend/ path of the synthetic workspace as the root-workspace variant names it."""
    return "" if p == WS[:-1] else p[len(WS):] if p.startswith(WS) else p


def root_files(files=None):
    return {strip(p): v for p, v in (files or synth.FILES).items()}


def root_template(template=None):
    t = copy.deepcopy(template or synth.TEMPLATE)
    t["workspace"] = ""
    t["workspace_extra_inputs"] = [strip(p) for p in t["workspace_extra_inputs"]]
    for c in t["checks"]:
        c["inputs"] = [strip(p) for p in c["inputs"]]
        c["cwd"] = strip(c["cwd"])
    return t


def git_paths(nodes):
    return [[i.get("path") for i in n["inputs"] if i["t"] == "git"] for n in nodes]


def tarball(files, top="repo-abc1234"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        ti = tarfile.TarInfo(top)
        ti.type, ti.mode = tarfile.DIRTYPE, 0o755
        tf.addfile(ti)
        for p, data in sorted(files.items()):
            ti = tarfile.TarInfo(top + "/" + p)
            ti.size, ti.mode = len(data), 0o755 if p.endswith(".sh") else 0o644
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


class Helpers(unittest.TestCase):
    def test_wsjoin(self):
        self.assertEqual(D.wsjoin("backend", "crates/x", "Cargo.toml"), "backend/crates/x/Cargo.toml")
        self.assertEqual(D.wsjoin("", "crates/x"), "crates/x")
        self.assertEqual(D.wsjoin("", ".", "Cargo.toml"), "Cargo.toml")
        self.assertEqual(D.wsjoin("backend", "."), "backend")
        self.assertEqual(D.wsjoin("", ""), "")
        self.assertEqual(D.wsjoin("/mbs/src", ""), "/mbs/src")
        self.assertEqual(D.wsjoin(".", "./src/main.rs"), "./src/main.rs")   # only whole "." parts drop out

    def test_under_ws_and_relpath(self):
        self.assertTrue(D.under_ws("client/Cargo.toml", ""))
        self.assertTrue(D.under_ws("backend", "backend"))
        self.assertTrue(D.under_ws("backend/a", "backend"))
        self.assertFalse(D.under_ws("backend2/a", "backend"))
        self.assertEqual(D.ws_relpath("backend/.sqlx", "backend"), ".sqlx")
        self.assertEqual(D.ws_relpath(".sqlx", ""), ".sqlx")


class Golden(unittest.TestCase):
    """bingo / hypergoose templates + head trees: node keys, check nodes, plan inputs, roots, token bytes, T2 path
    lists exactly as the pre-patch code rendered them (fixtures/ws/golden.json; see tests/wsgolden.py)."""

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(wsgolden.FIX, "golden.json")) as f:
            cls.golden = json.load(f)

    def test_bingo(self):
        self.assertEqual(wsgolden.render("bingo"), self.golden["bingo"])

    def test_hypergoose(self):
        self.assertEqual(wsgolden.render("hypergoose"), self.golden["hypergoose"])

    def test_synth_backend(self):
        self.assertEqual(wsgolden.render_synth(), self.golden["synth-backend"])

    def test_pipeline_root_is_template_plus_tooling(self):
        self.assertEqual(D.pipeline_root("ee" * 20), H({"template": "ee" * 20, "tooling": D.tooling_digest()}))


class RootVsBackend(unittest.TestCase):
    """The synthetic workspace as backend/ and at the root: the same nodes, paths without the backend/ prefix."""

    def setUp(self):
        self.bt, self.btree, self.bnodes, self.btok = synth.build()
        self.rt, self.rtree, self.rnodes, self.rtok = synth.build(root_template(), synth.listing(root_files()))

    def test_members_and_checks(self):
        bi, ri = D.workspace_info(self.btree, self.bt), D.workspace_info(self.rtree, self.rt)
        self.assertEqual(ri["lock"], bi["lock"])
        self.assertEqual(ri["members"], [dict(m, dir=strip(m["dir"])) for m in bi["members"]])
        b = {n["name"]: n for n in self.bnodes if n["kind"] in D.CHECK_KINDS}
        r = {n["name"]: n for n in self.rnodes if n["kind"] in D.CHECK_KINDS}
        self.assertEqual(sorted(r), sorted(b))
        for name, n in b.items():
            self.assertEqual(r[name]["cmd"], dict(n["cmd"], cwd=strip(n["cmd"]["cwd"])))
            self.assertEqual([i["path"] for i in r[name]["inputs"]], [strip(i["path"]) for i in n["inputs"]])
            self.assertEqual([i["id"] for i in r[name]["inputs"] if i["path"]],   # only the root tree differs
                             [i["id"] for i in n["inputs"] if i["path"]])

    def test_cargo_inputs_are_the_backend_ones_without_the_prefix(self):
        b = [n for n in self.bnodes if n["kind"] == "rustc"]
        r = [n for n in self.rnodes if n["kind"] == "rustc"]
        self.assertEqual([n["cmd"] for n in r], [n["cmd"] for n in b])
        self.assertEqual([n["output"] for n in r], [n["output"] for n in b])
        self.assertEqual(git_paths(r), [[strip(p) for p in ps] for ps in git_paths(b)])
        for bn, rn in zip(b, r):   # same subtrees/blobs -> same object ids
            self.assertEqual([i.get("id") for i in rn["inputs"] if i["t"] == "git"],
                             [i.get("id") for i in bn["inputs"] if i["t"] == "git"])
            self.assertEqual([i for i in rn["inputs"] if i["t"] == "file"],
                             [i for i in bn["inputs"] if i["t"] == "file"])

    def test_plan_inputs_cover_the_whole_repo(self):
        bp, rp = D.plan_inputs(self.btree, self.bt), D.plan_inputs(self.rtree, self.rt)
        self.assertEqual(rp["manifests"], {strip(p): i for p, i in bp["manifests"].items()})
        self.assertEqual(rp["paths"], H(sorted(root_files())))
        self.assertEqual(bp["paths"], H(sorted(p for p in synth.FILES if p.startswith(WS))))

    def test_t0_accepts_the_root_dag(self):
        T0.check_token_static(self.rtok, self.rt, D.pairs_of(self.rnodes))
        r = T0.t0b(self.rtok, self.rt, "ee" * 20, self.rtree, self.rnodes)
        self.assertEqual(r["kinds"], {"rustc": 2, "guard": 1, "fmt": 2, "verus": 1, "plan": 1})


class RootPackageAndNestedWorkspace(unittest.TestCase):
    """omega-star's shape: the root Cargo.toml is a package and lists "." as a member; client/ is another workspace."""

    def setUp(self):
        files = root_files()
        files["Cargo.toml"] = ROOT_PKG + files["Cargo.toml"].replace(b'members = ["crates/demo"',
                                                                      b'members = [".", "crates/demo"')
        files["src/lib.rs"] = b"pub fn r() {}\n"
        files[".cargo/config.toml"] = b"[env]\n"
        files.update(CLIENT)
        self.files = files
        self.tree = synth.listing(files)
        out = "$TARGET/release/deps/librootpkg-89ab.rlib"
        root = synth._rustc("rootpkg", "lib", {out: "ab" * 32}, ["src/lib.rs"])
        root["cmd"]["args"][3] = "src/lib.rs"
        root["cmd"]["env"]["CARGO_MANIFEST_DIR"] = "$WS"
        root["cmd_hash"] = H(root["cmd"])
        root["output"] = D.node_output(root)
        self.tmpl, _, self.nodes, self.tok = synth.build(root_template(), self.tree, extra_cargo=[root])
        self.root = [n for n in self.nodes if n.get("crate") == "rootpkg"][0]

    def test_members_are_only_the_listed_ones(self):
        info = D.workspace_info(self.tree, self.tmpl)
        self.assertEqual([(m["name"], m["dir"], m["roots"]) for m in info["members"]],
                         [("rootpkg", "", ["src/lib.rs"]), ("demo", "crates/demo", ["crates/demo/src/lib.rs"]),
                          ("app", "crates/app", ["crates/app/src/main.rs"])])
        fmt = [n for n in self.nodes if n["name"] == "fmt:rootpkg"][0]
        self.assertEqual(fmt["inputs"][0], {"t": "git", "path": "", "id": self.tree.blob_id("")})
        self.assertEqual(fmt["cmd"]["args"][-1], "src/lib.rs")
        self.assertFalse([n for n in self.nodes if "client" in n.get("name", "")])

    def test_nested_manifests_are_plain_plan_inputs(self):
        pin = D.plan_inputs(self.tree, self.tmpl)
        self.assertEqual(sorted(pin["manifests"]), [".cargo/config.toml", "Cargo.lock", "Cargo.toml",
                                                    "client/Cargo.lock", "client/Cargo.toml", "client/app/Cargo.toml",
                                                    "crates/app/Cargo.toml", "crates/demo/Cargo.toml"])
        self.assertEqual(pin["paths"], H(sorted(self.files)))

    def test_root_package_inputs(self):
        self.assertEqual(self.root["inputs"][:3], [{"t": "git", "path": "", "id": self.tree.blob_id("")},
                                                   {"t": "git", "path": "Cargo.toml",
                                                    "id": self.tree.blob_id("Cargo.toml")},
                                                   {"t": "git", "path": "Cargo.lock",
                                                    "id": self.tree.blob_id("Cargo.lock")}])
        self.assertEqual(self.root["inputs"][3]["t"], "ws-skeleton")
        self.assertIn("", D.git_paths_needed(self.tmpl, self.nodes))
        T0.check_token_static(self.tok, self.tmpl, D.pairs_of(self.nodes))
        r = T0.t0b(self.tok, self.tmpl, "ee" * 20, self.tree, self.nodes)
        self.assertEqual(r["kinds"]["rustc"], 3)
        self.assertEqual(r["kinds"]["fmt"], 3)

    def test_source_sets_name_repo_paths(self):
        app = copy.deepcopy([n for n in self.nodes if n.get("crate") == "app"][0])
        app["inputs"].append({"t": "file", "path": sorted(self.root["outputs"])[0], "sha": "ab" * 32})
        up = EX.source_sets(self.nodes, self.tree.blob_id, "")
        sid = up["of"][sorted(self.root["outputs"])[0]]
        self.assertEqual(up["sets"][sid], {"ws": [["src/lib.rs", self.tree.blob_id("src/lib.rs")]]})
        self.assertIn(sid, EX.upstream_sids(app, up))


class RootPrep(unittest.TestCase):
    """T2 Prep with the root workspace: skeleton, the plan's path list, the root package's whole-tree input."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mbs-rootws-")
        files = root_files()
        files.update(CLIENT)
        self.files = files
        self.tree = synth.listing(files)
        self.tmpl = root_template()
        self.tb = tarball(files)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def prep(self, name):
        roots = {k: os.path.join(self.d, name, k) for k in ("src", "target", "cargo_home", "cache", "toolchain")}
        spec = {"template": self.tmpl, "node": {"kind": "guard"}, "source": {"url": "x"}, "crates": []}
        return EX.Prep(spec, fetch=lambda url, **kw: self.tb, roots=roots)

    def walk(self, root):
        out = {}
        for dp, _, fns in os.walk(root):
            for fn in fns:
                with open(os.path.join(dp, fn), "rb") as f:
                    out[os.path.relpath(os.path.join(dp, fn), root)] = f.read()
        return out

    def test_ws_is_the_source_root(self):
        p = self.prep("a")
        self.assertEqual(p.ws, p.src)

    def test_skeleton(self):
        p = self.prep("s")
        pin = D.plan_inputs(self.tree, self.tmpl)
        p.skeleton({"manifests": pin["manifests"], "paths": pin["paths"]})
        got = self.walk(p.src)
        self.assertEqual(sorted(got), sorted(self.files))
        for path, data in got.items():
            self.assertEqual(data, self.files[path] if path in pin["manifests"] else b"", path)

    def test_plan_path_list_and_whole_tree_input(self):
        p = self.prep("p")
        p.extract("", p.src)
        self.assertEqual(sorted(p.ws_files()), self.tree.ls(""))
        q = self.prep("g")
        q.git_input("", self.tree.blob_id(""), q.src)
        with self.assertRaises(ValueError):
            self.prep("x").git_input("", "00" * 20, os.path.join(self.d, "x", "src"))


if __name__ == "__main__":
    unittest.main()
