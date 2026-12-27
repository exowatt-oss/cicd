"""`mbs gc`: keep the newest runs per repo and the CAS blobs they refer to; delete older runs and the rest."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import gzip
import io
import json
import os
import shutil
import tempfile
import time
import unittest

from mbs import cachegc
from mbs import cli
from mbs import common as C


class Gc(unittest.TestCase):
    def setUp(self):
        self.cache = tempfile.mkdtemp(prefix="mbs-gc-")
        self.cas = C.CAS(os.path.join(self.cache, "cas"))
        self.old = time.time() - 7 * 86400

    def tearDown(self):
        shutil.rmtree(self.cache, ignore_errors=True)

    def blob(self, data):
        h = self.cas.put_bytes(data)
        os.utime(self.cas.path(h), (self.old, self.old))
        return h

    def run_dir(self, repo, head, blobs, age, *, summary=True, tool=None):
        d = os.path.join(self.cache, "runs", repo, head)
        os.makedirs(d)
        nodes = [{"key": "k%d" % i, "kind": "rustc", "outputs": {"o": b}} for i, b in enumerate(blobs)]
        with open(os.path.join(d, "frontier-all.json.gz"), "wb") as f:
            f.write(gzip.compress(json.dumps(nodes).encode()))
        if tool:
            with open(os.path.join(d, "pipeline.json"), "w") as f:
                json.dump({"verus": {"asset_sha256": tool}}, f)
        if summary:
            with open(os.path.join(d, "summary.json"), "w") as f:
                json.dump({"head": head}, f)
        t = time.time() - age
        for fn in os.listdir(d):
            os.utime(os.path.join(d, fn), (t, t))
        os.utime(d, (t, t))
        return d

    def test_keeps_newest_runs_and_their_blobs(self):
        shared, a_old, a_mid, a_new, b_only, tool, orphan = (self.blob(b"%d" % i) for i in range(7))
        r_old = self.run_dir("o__a", "111111111111", [shared, a_old], 3000)
        r_mid = self.run_dir("o__a", "222222222222", [shared, a_mid], 2000)
        r_new = self.run_dir("o__a", "333333333333", [a_new], 1000, tool=tool)
        r_b = self.run_dir("o__b", "444444444444", [b_only], 9000)
        fresh = self.cas.put_bytes(b"just written by a running recorder")  # mtime now: never deleted
        tmp = os.path.join(self.cas.root, "ab", "x.tmp123")
        os.makedirs(os.path.dirname(tmp), exist_ok=True)
        open(tmp, "wb").close()
        os.utime(tmp, (self.old, self.old))

        before = {h: self.cas.has(h) for h in (shared, a_old, a_mid, a_new, b_only, tool, orphan, fresh)}
        out = io.StringIO()
        freed = cachegc.gc(self.cache, keep=2, dry_run=True, out=out)
        self.assertIn("would free", out.getvalue())
        self.assertEqual({h: self.cas.has(h) for h in before}, before)  # dry run deletes nothing
        self.assertTrue(os.path.isdir(r_old))

        out = io.StringIO()
        self.assertEqual(cachegc.gc(self.cache, keep=2, out=out), freed)
        self.assertGreater(freed, 0)
        self.assertIn("freed %d bytes" % freed, out.getvalue())
        self.assertFalse(os.path.exists(r_old))
        self.assertTrue(os.path.isdir(r_mid) and os.path.isdir(r_new) and os.path.isdir(r_b))
        for h in (shared, a_mid, a_new, b_only, tool, fresh):
            self.assertTrue(self.cas.has(h), h)
        for h in (a_old, orphan):
            self.assertFalse(self.cas.has(h), h)
        self.assertFalse(os.path.exists(tmp))

        # keep=1: the in-progress run (no summary.json yet) is kept and not counted
        busy = self.run_dir("o__a", "555555555555", [], 10, summary=False)
        cachegc.gc(self.cache, keep=1, out=io.StringIO())
        self.assertTrue(os.path.isdir(busy) and os.path.isdir(r_new) and not os.path.exists(r_mid))
        self.assertFalse(self.cas.has(shared) or self.cas.has(a_mid))
        self.assertTrue(self.cas.has(a_new) and self.cas.has(tool) and self.cas.has(b_only))

    def test_cli(self):
        self.run_dir("o__a", "111111111111", [self.blob(b"x")], 3000)
        self.run_dir("o__a", "222222222222", [], 1000)
        from mbs import record
        saved = record.CACHE
        record.CACHE = self.cache
        try:
            self.assertEqual(cli.main(["gc", "--keep", "0"]), 2)
            self.assertEqual(cli.main(["gc", "--keep", "1", "--dry-run"]), 0)
            self.assertTrue(os.path.isdir(os.path.join(self.cache, "runs", "o__a", "111111111111")))
            self.assertEqual(cli.main(["gc", "--keep", "1"]), 0)
            self.assertFalse(os.path.exists(os.path.join(self.cache, "runs", "o__a", "111111111111")))
        finally:
            record.CACHE = saved


if __name__ == "__main__":
    unittest.main()
