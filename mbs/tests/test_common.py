import _paths  # noqa: F401  (adds ../src to sys.path)
import hashlib
import itertools
import unittest

from mbs import common as C


def leaves(n):
    return [C.leaf_hash(C.sha256_bytes(b"%d" % i)) for i in range(n)]


class MerkleTests(unittest.TestCase):
    def test_empty_and_single(self):
        self.assertEqual(C.mth([]).hex(), hashlib.sha256(b"").hexdigest())
        self.assertEqual(C.mth([b"x" * 32]), b"x" * 32)
        self.assertEqual(C.EMPTY_ROOT, hashlib.sha256(b"").hexdigest())

    def test_rfc6962_shape(self):
        ls = leaves(5)
        # MTH(D[5]) = H(MTH(D[0:4]), MTH(D[4:5]))
        left = C.node_hash(C.node_hash(ls[0], ls[1]), C.node_hash(ls[2], ls[3]))
        self.assertEqual(C.mth(ls), C.node_hash(left, ls[4]))

    def test_cjson_and_H(self):
        self.assertEqual(C.cjson({"b": 1, "a": "é"}), '{"a":"é","b":1}'.encode())
        self.assertEqual(C.H([1]), hashlib.sha256(b"[1]").hexdigest())

    def test_kv_leaf(self):
        k, o = "00" * 32, "ff" * 32
        self.assertEqual(C.kv_leaf(k, o), hashlib.sha256(bytes(32) + b"\xff" * 32).hexdigest())

    def test_multiproof_all_subsets(self):
        for n in range(1, 10):
            ls = leaves(n)
            root = C.mth(ls).hex()
            for r in range(1, n + 1):
                for wanted in itertools.combinations(range(n), r):
                    proof = C.multiproof(ls, list(wanted))
                    known = {i: ls[i] for i in wanted}
                    self.assertTrue(C.verify_multiproof(root, n, known, proof), (n, wanted))
                    if proof:
                        bad = list(proof)
                        bad[0] = ("0" if bad[0][0] != "0" else "1") + bad[0][1:]
                        self.assertFalse(C.verify_multiproof(root, n, known, bad))
                    self.assertFalse(C.verify_multiproof(C.mth(leaves(n + 1)).hex(), n + 1, known, proof))
                    forged = dict(known)
                    forged[wanted[0]] = b"\x00" * 32
                    self.assertFalse(C.verify_multiproof(root, n, forged, proof))

    def test_multiproof_large(self):
        ls = leaves(1239)
        root = C.mth(ls).hex()
        wanted = list(range(0, 1239, 7))
        self.assertTrue(C.verify_multiproof(root, 1239, {i: ls[i] for i in wanted}, C.multiproof(ls, wanted)))

    def test_consistency_all_pairs(self):
        for n in range(1, 34):
            ls = leaves(n)
            rn = C.mth(ls).hex()
            for m in range(1, n + 1):
                rm = C.mth(ls[:m]).hex()
                p = C.consistency_proof(ls, m)
                self.assertTrue(C.verify_consistency(m, n, rm, rn, p), (m, n))
                if p:
                    bad = list(p)
                    bad[-1] = ("0" if bad[-1][0] != "0" else "1") + bad[-1][1:]
                    self.assertFalse(C.verify_consistency(m, n, rm, rn, bad), (m, n))
                if m < n:
                    other = C.mth(ls[:m - 1] + [b"\x07" * 32]).hex()
                    self.assertFalse(C.verify_consistency(m, n, other, rn, p), (m, n))

    def test_consistency_rfc_example_sizes(self):
        ls = leaves(7)
        self.assertEqual(len(C.consistency_proof(ls, 3)), 4)   # RFC 6962 §2.1.3 example: [c, d, g, l]
        self.assertEqual(len(C.consistency_proof(ls, 4)), 1)   # [l]
        self.assertEqual(len(C.consistency_proof(ls, 6)), 3)   # [i, j, k]
        self.assertEqual(C.consistency_proof(ls, 7), [])

    def test_roots(self):
        r = C.Roots(TARGET="/mbs/target", WS="/mbs/src/backend")
        self.assertEqual(r.norm("/mbs/target/release/x:/mbs/src/backend/a"), "$TARGET/release/x:$WS/a")
        self.assertEqual(r.denorm("$TARGET/a"), "/mbs/target/a")


if __name__ == "__main__":
    unittest.main()
