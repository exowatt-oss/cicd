"""MBS (Merkle Build Service) ledger: append-only RFC 6962 Merkle log of verified ``(key → output)`` leaves.

Leaf *i* data = ``kv_leaf(key, out) = sha256(key || out)``; leaf hash = ``sha256(0x00 || data)``; tree = RFC 6962
MTH (``mbs.common``). The service keeps every leaf hash in memory (32 B/leaf, one ``bytearray`` per level of
complete aligned subtrees — level *h* holds the hashes of the subtrees covering ``[j·2^h, (j+1)·2^h)``), so the root
of any prefix, multiproofs and consistency proofs cost O(log n) hashes per subtree instead of O(n).

Appends run in one database transaction (``SELECT … FROM mbs_log_head WHERE id=1 FOR UPDATE``): the cache is
synced to the locked head first, conflicting outputs abort (never overwritten), new leaves are inserted at
``idx = size``, the head is updated and a tree head (STH) signed with the Ed25519 **log key** is stored.
STH = cjson ``{"log":"mbs/1","size":n,"root":"<hex>","timestamp":"<RFC3339 Z, seconds>"}``; ``signature`` is the
hex Ed25519 signature over those bytes and ``pubkey`` the hex raw public key (served by ``/version`` and ``/log``).
"""

from __future__ import annotations

import bisect
import hashlib
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from mbs import common as MC

EMPTY = hashlib.sha256(b"").digest()
LOG_ID = "mbs/1"
LOG_KEY_CONFIG = "log_key"


class LedgerConflict(Exception):
    def __init__(self, key: str, claimed: str, have: str, name: str = ""):
        super().__init__(f"node {name or key[:12]} claims {claimed[:12]} but the ledger has {have[:12]}")
        self.key, self.claimed, self.have, self.name = key, claimed, have, name


def _split(n: int) -> int:
    k = 1
    while k * 2 < n:
        k *= 2
    return k


class MerkleCache:
    """Leaf hashes + every complete aligned subtree hash (RFC 6962 hashing)."""

    def __init__(self) -> None:
        self.levels: list[bytearray] = [bytearray()]

    @property
    def size(self) -> int:
        return len(self.levels[0]) // 32

    def append(self, leaf: bytes) -> None:
        if len(leaf) != 32:
            raise ValueError("leaf hash must be 32 bytes")
        self.levels[0] += leaf
        i, h = self.size - 1, 0
        while i % 2 == 1:
            lvl = self.levels[h]
            parent = MC.node_hash(bytes(lvl[(i - 1) * 32 : i * 32]), bytes(lvl[i * 32 : (i + 1) * 32]))
            if len(self.levels) == h + 1:
                self.levels.append(bytearray())
            self.levels[h + 1] += parent
            i //= 2
            h += 1

    def leaf(self, i: int) -> bytes:
        return bytes(self.levels[0][i * 32 : (i + 1) * 32])

    def range_hash(self, lo: int, hi: int) -> bytes:
        """MTH(D[lo:hi]) for any range of the current leaves."""
        n = hi - lo
        if n <= 0:
            return EMPTY
        if n & (n - 1) == 0 and lo % n == 0:
            h = n.bit_length() - 1
            j = lo >> h
            lvl = self.levels[h]
            return bytes(lvl[j * 32 : (j + 1) * 32])
        k = _split(n)
        return MC.node_hash(self.range_hash(lo, lo + k), self.range_hash(lo + k, hi))

    def root(self, size: int | None = None) -> bytes:
        size = self.size if size is None else size
        if size > self.size:
            raise ValueError("size beyond the log")
        return self.range_hash(0, size)

    def multiproof(self, wanted: list[int], size: int | None = None) -> list[str]:
        """Same output as ``mbs.common.multiproof(leaves[:size], wanted)`` (PoC DFS order)."""
        size = self.size if size is None else size
        ws = sorted(set(wanted))
        if ws and (ws[0] < 0 or ws[-1] >= size):
            raise ValueError("index outside the tree")
        proof: list[str] = []

        def rec(lo: int, hi: int, a: int, b: int) -> None:  # ws[a:b] are the wanted indices in [lo, hi)
            if a == b:
                proof.append(self.range_hash(lo, hi).hex())
                return
            if hi - lo == 1:
                return
            mid = lo + _split(hi - lo)
            m = bisect.bisect_left(ws, mid, a, b)
            rec(lo, mid, a, m)
            rec(mid, hi, m, b)

        if size:
            rec(0, size, 0, len(ws))
        return proof

    def consistency(self, m: int, n: int | None = None) -> list[str]:
        """RFC 6962 §2.1.2 PROOF(m, D[n])."""
        n = self.size if n is None else n
        if not (0 <= m <= n <= self.size):
            raise ValueError("bad sizes")
        if m == 0 or m == n:
            return []
        out: list[bytes] = []

        def sub(m_: int, lo: int, hi: int, b: bool) -> None:
            n_ = hi - lo
            if m_ == n_:
                if not b:
                    out.append(self.range_hash(lo, hi))
                return
            k = _split(n_)
            if m_ <= k:
                sub(m_, lo, lo + k, b)
                out.append(self.range_hash(lo + k, hi))
            else:
                sub(m_ - k, lo + k, hi, False)
                out.append(self.range_hash(lo, lo + k))

        sub(m, 0, n, True)
        return [x.hex() for x in out]


def _ts(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class LogSigner:
    def __init__(self, private_key: ed25519.Ed25519PrivateKey):
        self._k = private_key
        self.pubkey = (
            private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
        )

    @classmethod
    def generate(cls) -> LogSigner:
        return cls(ed25519.Ed25519PrivateKey.generate())

    @classmethod
    def from_store(cls, store) -> LogSigner:
        """The log key from ``mbs_config`` (generated on first use; first writer wins across processes)."""
        seed = ed25519.Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
        )
        v = store.config_setdefault(LOG_KEY_CONFIG, {"alg": "ed25519", "seed": seed.hex()})
        return cls(ed25519.Ed25519PrivateKey.from_private_bytes(bytes.fromhex(v["seed"])))

    @staticmethod
    def sth_bytes(size: int, root: str, timestamp: str) -> bytes:
        return MC.cjson({"log": LOG_ID, "size": size, "root": root, "timestamp": timestamp})

    def sign(self, size: int, root: str, timestamp: str) -> str:
        return self._k.sign(self.sth_bytes(size, root, timestamp)).hex()


def verify_sth(pubkey_hex: str, sth: dict) -> bool:
    try:
        pub = ed25519.Ed25519PublicKey.from_public_bytes(bytes.fromhex(pubkey_hex))
        pub.verify(
            bytes.fromhex(sth["signature"]), LogSigner.sth_bytes(int(sth["size"]), sth["root"], sth["timestamp"])
        )
        return True
    except Exception:  # noqa: BLE001 - any failure = not verified
        return False


def verify_membership(root: str, size: int, claims: dict[int, tuple[str, str]], proof: list[str]) -> bool:
    """True iff every ``{index: (key, out)}`` is in the tree of ``size`` with ``root``."""
    known = {i: MC.leaf_hash(MC.kv_leaf(k, o)) for i, (k, o) in claims.items()}
    return MC.verify_multiproof(root, size, known, proof)


class Ledger:
    def __init__(self, store, signer: LogSigner, clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.store = store
        self.signer = signer
        self.clock = clock
        self.cache = MerkleCache()
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ sync / reads
    def _sync_to(self, size: int, tx=None) -> None:
        if size < self.cache.size:
            raise RuntimeError(f"ledger head {size} is behind the in-memory cache {self.cache.size}")
        start = self.cache.size
        while start < size:
            end = min(size, start + 50_000)
            rows = self.store.leaves_range(start, end, tx=tx)
            for idx, key, out in rows:
                if idx != self.cache.size:
                    raise RuntimeError(f"ledger leaf {idx} out of order (expected {self.cache.size})")
                self.cache.append(MC.leaf_hash(MC.kv_leaf(key, out)))
            if self.cache.size != end:
                raise RuntimeError("ledger leaves missing in the database")
            start = end

    def load(self) -> None:
        with self._lock:
            size, root = self.store.log_head()
            self._sync_to(size)
            if self.cache.root(size).hex() != root:
                raise RuntimeError("ledger root in the database does not match its leaves")
            self.ensure_sth()

    def ensure_sth(self) -> dict:
        """The latest STH; signs one for the current head if none exists (fresh log: size 0)."""
        with self._lock:
            size, root = self.store.log_head()
            got = self.store.tree_head_at(size)
            if got is None:
                ts = self.clock().replace(microsecond=0)
                sig = self.signer.sign(size, root, _ts(ts))
                self.store.tree_head_insert(size, root, ts, sig)
                got = self.store.tree_head_at(size)
            return self._sth_out(got)

    def _sth_out(self, row: dict) -> dict:
        ts = row["ts"]
        return {
            "size": int(row["size"]),
            "root": row["root"],
            "timestamp": _ts(ts) if isinstance(ts, datetime) else str(ts),
            "signature": row["sig"],
            "pubkey": self.signer.pubkey,
        }

    def sth(self) -> dict:
        row = self.store.tree_head_latest()
        return self._sth_out(row) if row else self.ensure_sth()

    def refresh(self) -> None:
        """Pick up leaves appended by another process (cheap when nothing changed)."""
        with self._lock:
            size, _ = self.store.log_head()
            if size != self.cache.size:
                self._sync_to(size)

    def lookup(self, keys: list[str]) -> dict[str, tuple[int, str, str, str]]:
        return self.store.leaves_lookup(keys)

    def prove(self, indices: list[int], size: int | None = None) -> list[str]:
        with self._lock:
            if size is not None and size > self.cache.size:
                self.refresh()
            return self.cache.multiproof(indices, size)

    def consistency(self, first: int, second: int) -> list[str]:
        with self._lock:
            if second > self.cache.size:
                self.refresh()
            return self.cache.consistency(first, second)

    def root_at(self, size: int) -> str:
        with self._lock:
            if size > self.cache.size:
                self.refresh()
            return self.cache.root(size).hex()

    # ------------------------------------------------------------------ append
    def append(
        self,
        items: list[dict[str, Any]],
        *,
        repo: str,
        submission_id: str,
        tx_extra: Callable[[Any], None] | None = None,
    ) -> dict[str, Any]:
        """Append ``items`` (``{key, out, kind, name}``; sorted by key here) in one transaction.

        Keys already present with the same output are skipped; a different output raises
        :class:`LedgerConflict` before anything is written. ``tx_extra(tx)`` runs inside the same transaction
        after the leaves (node bodies, objects, artifact, submission row). Returns ``{appended, size, root, sth}``.
        """
        items = sorted(items, key=lambda x: x["key"])
        with self._lock, self.store.tx() as tx:
            size, root = self.store.log_head(tx=tx, for_update=True)
            self._sync_to(size, tx=tx)
            if self.cache.root(size).hex() != root:
                raise RuntimeError("ledger root in the database does not match its leaves")
            have = self.store.leaves_lookup([x["key"] for x in items], tx=tx)
            new, seen = [], set()
            for x in items:
                h = have.get(x["key"])
                if h is not None:
                    if h[1] != x["out"]:
                        raise LedgerConflict(x["key"], x["out"], h[1], x.get("name", ""))
                    continue
                if x["key"] in seen:
                    continue
                seen.add(x["key"])
                new.append(x)
            # compute the new root on a scratch copy of the right edge: append to the cache only after commit
            rows = [
                {
                    "idx": size + i,
                    "key": x["key"],
                    "out": x["out"],
                    "kind": x.get("kind", ""),
                    "name": x.get("name", ""),
                    "repo": repo,
                    "submission_id": submission_id,
                }
                for i, x in enumerate(new)
            ]
            leaf_hashes = [MC.leaf_hash(MC.kv_leaf(x["key"], x["out"])) for x in new]
            new_root = _root_after(self.cache, size, leaf_hashes)
            new_size = size + len(new)
            ts = self.clock().replace(microsecond=0)
            sig = self.signer.sign(new_size, new_root, _ts(ts))
            if new:
                self.store.leaves_insert(rows, tx=tx)
                self.store.log_head_set(new_size, new_root, tx=tx)
                self.store.tree_head_insert(new_size, new_root, ts, sig, tx=tx)
            if tx_extra is not None:
                tx_extra(tx)
        # committed
        with self._lock:
            if self.cache.size == size:
                for lh in leaf_hashes:
                    self.cache.append(lh)
            else:
                self.refresh()
        if new:
            sth = {
                "size": new_size,
                "root": new_root,
                "timestamp": _ts(ts),
                "signature": sig,
                "pubkey": self.signer.pubkey,
            }
        else:
            sth = self.ensure_sth()
        return {"appended": len(new), "size": new_size, "root": new_root, "sth": sth}


def _root_after(cache: MerkleCache, size: int, new_leaves: list[bytes]) -> str:
    """Root after appending ``new_leaves`` to the first ``size`` leaves, without mutating ``cache``."""
    if not new_leaves:
        return cache.root(size).hex()
    # Rebuild only the right edge: the complete aligned subtrees of the prefix are reused via a peaks list.
    peaks: list[tuple[int, bytes]] = []  # (height, hash) from the left, decreasing heights
    lo = 0
    for h in range(size.bit_length(), -1, -1):
        if size & (1 << h):
            peaks.append((h, cache.range_hash(lo, lo + (1 << h))))
            lo += 1 << h
    for leaf in new_leaves:
        peaks.append((0, leaf))
        while len(peaks) >= 2 and peaks[-1][0] == peaks[-2][0]:
            (h, right), (_, left) = peaks.pop(), peaks.pop()
            peaks.append((h + 1, MC.node_hash(left, right)))
    # RFC 6962 root from peaks: fold right to left
    acc = peaks[-1][1]
    for _, hsh in reversed(peaks[:-1]):
        acc = MC.node_hash(hsh, acc)
    return acc.hex()
