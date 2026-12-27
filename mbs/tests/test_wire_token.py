import _paths  # noqa: F401  (adds ../src to sys.path)
import gzip
import unittest

from mbs import common as C
from mbs import token as T
from mbs import wire as W

import synth


def pairs(n):
    return [(C.sha256_bytes(b"k%d" % i), C.sha256_bytes(b"o%d" % i)) for i in range(n)]


class WireTests(unittest.TestCase):
    def test_roundtrip_sorted(self):
        ps = pairs(50)
        b = W.pack_nodes(ps)
        self.assertEqual(len(b), 64 * 50)
        self.assertEqual(W.unpack_nodes(b), sorted(ps))

    def test_dup_and_unsorted(self):
        ps = pairs(3)
        with self.assertRaises(ValueError):
            W.pack_nodes(ps + [ps[0]])
        b = W.pack_nodes(ps)
        swapped = b[64:128] + b[0:64] + b[128:]
        with self.assertRaises(ValueError):
            W.unpack_nodes(swapped)
        with self.assertRaises(ValueError):
            W.unpack_nodes(b[:-1])
        with self.assertRaises(ValueError):
            W.unpack_nodes(b[:64] + b[:64])

    def test_dag_root_is_rfc6962_over_sorted_kv(self):
        ps = pairs(9)
        want = C.mth([C.leaf_hash(C.kv_leaf(k, o)) for k, o in sorted(ps)]).hex()
        self.assertEqual(W.dag_root(ps), want)
        self.assertEqual(W.dag_root(list(reversed(ps))), want)

    def test_frontier(self):
        nodes = [{"key": "a", "x": [1, 2]}, {"key": "b"}]
        b = W.pack_frontier(nodes)
        self.assertEqual(b, W.pack_frontier(nodes))           # deterministic (mtime 0)
        self.assertEqual(W.unpack_frontier(b), nodes)
        with self.assertRaises(ValueError):
            W.unpack_frontier(b, max_bytes=10)
        with self.assertRaises(ValueError):
            W.unpack_frontier(gzip.compress(b'{"v":"mbs/0","nodes":[]}'))
        with self.assertRaises(ValueError):
            W.unpack_frontier(b"not gzip")


class TokenTests(unittest.TestCase):
    def setUp(self):
        _, _, _, self.tok = synth.build()

    def test_build_parse(self):
        raw = T.build_token(self.tok)
        self.assertEqual(T.parse_token(raw), self.tok)
        self.assertLess(len(raw), 1536)

    def test_noncanonical(self):
        import json
        raw = json.dumps(self.tok, indent=1).encode()
        with self.assertRaises(T.TokenError) as cm:
            T.parse_token(raw)
        self.assertEqual(cm.exception.code, "bad_token")

    def test_schema(self):
        bad = [dict(self.tok, v="mbs/2"), dict(self.tok, pr=None), dict(self.tok, ref="main"),
               dict(self.tok, head="AB" * 20), dict(self.tok, extra=1), dict(self.tok, nodes=True),
               dict(self.tok, release={"path": "/abs", "sha256": "0" * 64, "node": "0" * 64, "size": 1}),
               dict(self.tok, toolchain=dict(self.tok["toolchain"], verus="x")), dict(self.tok, nonce="z" * 32),
               dict(self.tok, created_at="yesterday")]
        for b in bad:
            with self.assertRaises(T.TokenError):
                T.build_token(b)
        ok_ref = dict(self.tok, pr=None, ref="main")
        T.parse_token(T.build_token(ok_ref))


if __name__ == "__main__":
    unittest.main()
