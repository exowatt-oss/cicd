"""T2 preparation (execnode.Prep): head-tarball extraction and crate unpacking as the jailed compiler sees them."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import hashlib
import io
import os
import shutil
import stat
import tarfile
import tempfile
import unittest

from mbs import execnode as EX


def _tar(members, gz=True):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz" if gz else "w") as tf:
        for name, data, mode in members:
            ti = tarfile.TarInfo(name)
            if data is None:
                ti.type, ti.mode = tarfile.DIRTYPE, mode
                tf.addfile(ti)
            else:
                ti.size, ti.mode = len(data), mode
                tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


class PrepTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="mbs-prep-")
        self.roots = {k: os.path.join(self.d, k) for k in ("src", "target", "cargo_home", "cache", "toolchain")}

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def prep(self, tarball, node=None):
        spec = {"template": {"workspace": "backend"}, "node": node or {"kind": "guard"},
                "source": {"url": "x"}, "crates": []}
        return EX.Prep(spec, fetch=lambda url, **kw: tarball, roots=self.roots)

    def test_whole_tree_extract_skips_the_archive_top_directory(self):
        tb = _tar([("repo-abc1234", None, 0o755), ("repo-abc1234/a.txt", b"a\n", 0o644),
                   ("repo-abc1234/backend", None, 0o755), ("repo-abc1234/backend/b.rs", b"fn b(){}\n", 0o755)])
        p = self.prep(tb)
        p.extract("", self.roots["src"])
        self.assertEqual(sorted(os.listdir(self.roots["src"])), ["a.txt", "backend"])

    def test_crate_sources_are_world_readable(self):
        data = _tar([("fnv-1.0.7/Cargo.toml", b"[package]\n", 0o640), ("fnv-1.0.7/lib.rs", b"//\n", 0o600),
                     ("fnv-1.0.7/sub", None, 0o700), ("fnv-1.0.7/sub/x.sh", b"#!/bin/sh\n", 0o700)])
        ck = hashlib.sha256(data).hexdigest()
        p = self.prep(b"")
        p.fetch = lambda url, **kw: data
        md = os.path.join(self.roots["cargo_home"], "registry/src/idx/fnv-1.0.7")
        p.crate({"name": "fnv", "version": "1.0.7", "checksum": ck}, md)
        root = os.path.join(self.roots["cargo_home"], "registry/src/idx/fnv-1.0.7")
        mode = lambda rel: stat.S_IMODE(os.stat(os.path.join(root, rel)).st_mode)  # noqa: E731
        self.assertEqual(mode("lib.rs"), 0o644)
        self.assertEqual(mode("Cargo.toml"), 0o644)
        self.assertEqual(mode("sub"), 0o755)
        self.assertEqual(mode("sub/x.sh"), 0o755)


if __name__ == "__main__":
    unittest.main()
