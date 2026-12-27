"""MBS (Merkle Build Service) ledger against the reference RFC 6962 code in ``mbs.common``, on the in-memory store
and (with ``CICD_TEST_DATABASE_URL``, native Postgres) on PgStore: roots, multiproofs, consistency proofs, signed
tree heads, conflict refusal, and a cold reload of the cache from the database.
"""

from __future__ import annotations

import hashlib
import random
import uuid

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519
from fastapi import HTTPException
from mbs import common as MC

from app.mbs.ledger import Ledger, LedgerConflict, LogSigner, verify_sth
from tests.test_mbs_flow import store  # noqa: F401 - the mem/pg store fixture


def _h(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def test_ledger_matches_reference(store):  # noqa: F811
    rng = random.Random(7)
    signer = LogSigner(ed25519.Ed25519PrivateKey.from_private_bytes(_h("ledger-test")[:64].encode()[:32]))
    led = Ledger(store, signer)
    led.load()
    assert led.ensure_sth()["size"] == 0
    leaves: list[tuple[str, str]] = []
    roots = {0: led.sth()["root"]}
    n = 0
    for batch in (1, 2, 3, 5, 8, 13, 1, 40, 7):
        items = []
        for _ in range(batch):
            n += 1
            items.append({"key": _h(f"k{n}"), "out": _h(f"o{n}"), "kind": "rustc", "name": f"rustc:c{n}"})
        # a repeat of an existing leaf (same output) in the batch is skipped, not duplicated
        if leaves:
            k, o = leaves[0]
            items.append({"key": k, "out": o, "kind": "rustc", "name": "dup"})
        out = led.append(items, repo="Exowatt-Labs/x", submission_id=str(uuid.uuid4()))
        leaves += sorted((x["key"], x["out"]) for x in items if x["name"] != "dup")
        assert out["appended"] == batch and out["size"] == len(leaves)
        ref = MC.merkle_root_hex([MC.kv_leaf(k, o) for k, o in leaves])
        assert out["root"] == ref and verify_sth(signer.pubkey, out["sth"])
        roots[len(leaves)] = ref
    size = len(leaves)
    hashes = [MC.leaf_hash(MC.kv_leaf(k, o)) for k, o in leaves]
    for _ in range(25):
        want = sorted(rng.sample(range(size), rng.randint(1, 12)))
        proof = led.prove(want, size)
        assert proof == MC.multiproof(hashes, want)
        assert MC.verify_multiproof(roots[size], size, {i: hashes[i] for i in want}, proof)
    for m in roots:
        for n2 in roots:
            if 0 < m <= n2:
                assert MC.verify_consistency(m, n2, roots[m], roots[n2], led.consistency(m, n2))
    # conflicting output for an existing key: refused before anything is written
    k, o = leaves[3]
    with pytest.raises(LedgerConflict):
        led.append(
            [{"key": _h("new"), "out": _h("new-o")}, {"key": k, "out": _h("forged")}],
            repo="x",
            submission_id=str(uuid.uuid4()),
        )
    assert store.log_head()[0] == size and store.leaves_lookup([_h("new")]) == {}
    # cold start: a fresh Ledger over the same store rebuilds the same tree
    led2 = Ledger(store, signer)
    led2.load()
    assert led2.root_at(size) == roots[size] and led2.cache.size == size
    assert store.leaves_lookup([k])[k][:2] == (3, o)
    heads = store.tree_heads(limit=50)
    assert [h["size"] for h in heads] == sorted(roots, reverse=True)[: len(heads)]


def test_node_lookup_by_prefix(store):  # noqa: F811 - CONTRACT-CHANGES C6
    from app.mbs.service import Mbs
    from tests.fixtures.mbs import world as W

    mbs = Mbs(W.settings(), store, signer=LogSigner(ed25519.Ed25519PrivateKey.generate()))
    mbs.ensure_loaded()
    twins = ["abcdef012345" + "0" * 52, "abcdef012345" + "1" * 52]  # share a 12-char prefix
    other = _h("solo")
    mbs.ledger.append(
        [{"key": k, "out": _h(k), "kind": "rustc", "name": f"rustc:{k[:4]}"} for k in [*twins, other]],
        repo="Exowatt-Labs/x",
        submission_id=str(uuid.uuid4()),
    )
    full = mbs.node(other)
    assert full.key == other and full.out == _h(other)
    assert mbs.node(other[:12].upper()).key == other  # unique prefix, any case
    assert mbs.node(twins[0][:13]).key == twins[0]
    with pytest.raises(HTTPException) as e:
        mbs.node(twins[0][:12])
    assert e.value.status_code == 409 and e.value.detail["error"] == "ambiguous"
    for bad, code in (("abcdef01234", 400), ("abcdef01234z", 400), ("f" * 12, 404), ("0" * 64, 404)):
        with pytest.raises(HTTPException) as e:
            mbs.node(bad)
        assert e.value.status_code == code, bad
