"""Seed a :class:`~app.mbs.memstore.MemStore` for ``CICD_DEMO_MODE`` (MBS, Merkle Build Service; CONTRACT §18).

Expands ``fixtures/demo.json`` (PoC numbers: node counts per kind, tier timings, slowest nodes, ledger sizes)
deterministically: synthetic node keys/outputs, a 1 239-leaf ledger whose tree heads are really signed by a fixed
demo log key, six accepted submissions mirroring PoC experiments seed/a–e and three rejected attack submissions.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ed25519
from mbs import common as MC

from app.mbs import sshsig
from app.mbs.ledger import LOG_KEY_CONFIG, LogSigner, MerkleCache, _ts
from app.mbs.memstore import MemStore

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "demo.json"
DEMO_SEED = hashlib.sha256(b"mbs-demo-log-key").digest()
TARGET_URL = "https://cicd.apps.exowatt.com/mbs/submissions/"
WP_URL = "https://ci.dev.exowatt.com/repos/141/pipeline/"
CRATES = [
    "serde", "tokio", "hyper", "axum", "sqlx", "regex", "syn", "quote", "proc-macro2", "rand", "libc", "memchr",
    "bytes", "futures", "tracing", "uuid", "chrono", "time", "url", "http", "tower", "mio", "parking_lot", "smallvec",
    "itoa", "ryu", "zlib-rs", "crc32fast", "ring", "rustls", "webpki", "base64", "hex", "sha2", "digest",
]  # fmt: skip


def _h(*parts: str) -> str:
    return hashlib.sha256("/".join(parts).encode()).hexdigest()


def _sha1(*parts: str) -> str:
    return hashlib.sha1("/".join(parts).encode()).hexdigest()  # noqa: S324 - synthetic git ids


def _slot_names(by_kind: dict[str, int]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for kind in sorted(by_kind):
        for i in range(by_kind[kind]):
            if kind == "rustc":
                crate = "bingo" if i < 4 else ("bingo-core" if i < 10 else CRATES[i % len(CRATES)])
                prof = "opt-level=3" if i % 2 == 0 else "embed-bitcode=no"
                name = f"rustc:{crate}:{prof}" if i < 10 else f"rustc:{crate}-{i // len(CRATES)}:{prof}"
            elif kind == "clippy":
                name = f"clippy:{['bingo', 'bingo-core', 'bingo-cli'][i % 3]}:{'embed-bitcode=no' if i < 3 else 'test'}"
            elif kind == "build-run":
                name = f"run:$TARGET/release/build/{CRATES[i % len(CRATES)]}-{_h('run', str(i))[:16]}/out"
            elif kind in ("fmt", "verus"):
                name = f"{kind}:{['bingo', 'bingo-core'][i % 2]}"
            else:
                name = kind
            out.append((kind, name))
    return out


def seed(store: MemStore, now: datetime | None = None, path: Path = FIXTURE) -> dict:
    """Fill ``store``; returns ``{"signer": LogSigner}``."""
    now = (now or datetime.now(UTC)).replace(microsecond=0)
    data = json.loads(path.read_text())
    priv = ed25519.Ed25519PrivateKey.from_private_bytes(DEMO_SEED)
    store.config[LOG_KEY_CONFIG] = {"alg": "ed25519", "seed": DEMO_SEED.hex(), "demo": True}
    signer = LogSigner(priv)
    for r in data["repos"]:
        store.put_repo(r["repo"], r["enabled"], r["base_branch"], r["artifact_deploy"], "farce@exowatt.com")

    slots = _slot_names(data["by_kind"])  # 1 177 (kind, name)
    current = [(_h("key", str(i), "v0"), _h("out", str(i), "v0")) for i in range(len(slots))]
    cache = MerkleCache()
    subs = data["submissions"]
    n_total = len(subs) + len(data["attacks"])
    t = now - timedelta(hours=6 * n_total)
    template_blob = _sha1("template")
    base_commit = _sha1("base")

    def mk_sub(k: int, name: str, pr: int | None, ref: str | None, state: str, created: datetime, extra: dict):
        sid = str(uuid.UUID(_h("sub", name)[:32]))
        head = _sha1("head", name)
        row = {
            "id": sid,
            "repo": "Exowatt-Labs/bingo",
            "pr": pr,
            "ref": ref,
            "head": head,
            "tree": _sha1("tree", name),
            "base_ref": "main",
            "base_commit": base_commit,
            "template_blob": template_blob,
            "pipeline_root": _h("pipeline_root"),
            "signer": "astherath",
            "actor": "github:astherath",
            "token": {"demo": True, "exp": name},
            "token_sha256": _h("token", name),
            "sig": "",
            "state": state,
            "created_at": created,
            "status_posted": "success" if state == "accepted" else "failure",
        }
        row.update(extra)
        store.sub_insert(row)
        return sid, head

    version = 0
    for k, s in enumerate(subs):
        created = t + timedelta(hours=6 * k)
        version += 1
        # frontier slots: the first N slots of each changed kind (seed: everything)
        changed: list[int] = []
        if s["exp"] == "seed":
            changed = list(range(len(slots)))
        else:
            for kind, n in sorted(s["frontier_by_kind"].items()):
                idxs = [i for i, (kd, _) in enumerate(slots) if kd == kind][:n]
                changed += idxs
        for i in changed:
            current[i] = (_h("key", str(i), f"v{version}"), _h("out", str(i), f"v{version}"))
        appended = [i for i in changed if store.leaf_by_key(current[i][0]) is None]
        t2_ms = s["t2_wall_ms"]
        overhead = 9000.0 if appended else 0.0
        tiers_ms = s["t0_ms"] + s["t1_ms"] + (s["upload_ms"] if appended else 0) + t2_ms + overhead
        finished = created + timedelta(milliseconds=tiers_ms)
        slow = {x["name"]: x["secs"] for x in s["slowest"]}
        sid, _ = mk_sub(
            k,
            s["exp"],
            s["pr"],
            s["ref"],
            "accepted",
            created,
            {
                "nodes": len(slots),
                "hits": len(slots) - len(appended),
                "frontier": len(appended),
                "t0_ms": round(s["t0_ms"] * 0.4, 1),
                "t1_ms": s["t1_ms"],
                "t0b_ms": round(s["t0_ms"] * 0.6, 1),
                "upload_ms": s["upload_ms"] if appended else None,
                "t2_wall_ms": t2_ms if appended else None,
                "t2_sum_ms": s["t2_sum_ms"] if appended else None,
                "upload_bytes": s["upload_bytes"],
                "release": {
                    "path": "$TARGET/release/deps/bingo-demo",
                    "sha256": _h("release", s["exp"]),
                    "node": current[0][0],
                    "size": 48_312_112,
                },
                "finished_at": finished,
                "meta": {
                    "demo": True,
                    "desc": s["desc"],
                    "slowest": s["slowest"],
                    "wp_number": 400 + k if appended else None,
                },
            },
        )
        rows = []
        for i, (kind, name) in enumerate(slots):
            key, out = current[i]
            if i in appended:
                st, secs = "ok", slow.get(name, round(0.2 + (int(key[:4], 16) % 900) / 100, 2))
            else:
                st, secs = "hit", None
            rows.append({"key": key, "output": out, "name": name, "kind": kind, "st": st, "secs": secs})
        store.subnodes_insert(sid, rows)
        if appended:
            leaf_rows = []
            for i in sorted(appended, key=lambda j: current[j][0]):
                key, out = current[i]
                kind, name = slots[i]
                leaf_rows.append(
                    {
                        "idx": cache.size,
                        "key": key,
                        "out": out,
                        "kind": kind,
                        "name": name,
                        "repo": "Exowatt-Labs/bingo",
                        "submission_id": sid,
                        "appended_at": finished,
                    }
                )
                cache.append(MC.leaf_hash(MC.kv_leaf(key, out)))
                store.nodes_put(
                    [
                        (
                            key,
                            {
                                "kind": kind,
                                "name": name,
                                "demo": True,
                                "cmd": {
                                    "tool": kind,
                                    "args": ["--crate-name", name.split(":")[1]] if ":" in name else [],
                                },
                                "inputs": [{"t": "git", "path": "backend/crates", "id": _sha1("in", key)}],
                                "status": 0,
                            },
                            out,
                        )
                    ]
                )
            store.leaves_insert(leaf_rows)
            root = cache.root().hex()
            store.log_head_set(cache.size, root)
            store.tree_head_insert(cache.size, root, finished, signer.sign(cache.size, root, _ts(finished)))
            store.sub_update(sid, sth_size=cache.size, sth_root=root)
        else:
            size, root = store.log_head()
            store.sub_update(sid, sth_size=size, sth_root=root)
        store.artifact_put(
            {
                "repo": "Exowatt-Labs/bingo",
                "tree": _sha1("tree", s["exp"]),
                "kind": "release",
                "sha256": _h("release", s["exp"]),
                "size": 48_312_112,
                "path": "$TARGET/release/deps/bingo-demo",
                "template_blob": template_blob,
                "submission_id": sid,
                "created_at": finished,
            }
        )

    for j, a in enumerate(data["attacks"]):
        created = t + timedelta(hours=6 * (len(subs) + j))
        finished = created + timedelta(seconds=a["verify_s"])
        t2 = a["tier"] == "T2"
        extra = {
            "nodes": len(slots),
            "hits": len(slots) - (10 if t2 else 0) if a["tier"] != "T0" or a["code"] == "checks_missing" else 0,
            "frontier": 10 if t2 else 0,
            "t0_ms": 250.0,
            "t1_ms": 8.8 if a["code"] != "head_mismatch" else None,
            "t0b_ms": 380.0 if a["code"] != "head_mismatch" else None,
            "t2_wall_ms": a["verify_s"] * 1000 if t2 else None,
            "upload_bytes": 239_123_578 if t2 else 0,
            "reject_tier": a["tier"],
            "reject_code": a["code"],
            "reject_message": a["message"],
            "finished_at": finished,
            "meta": {"demo": True, "desc": a["attack"], "wp_number": 420 + j if t2 else None},
        }
        sid, _ = mk_sub(len(subs) + j, a["name"], a["pr"], None, "rejected", created, extra)
        if a["code"] != "head_mismatch":
            rows = []
            rustc = [i for i, (kd, _) in enumerate(slots) if kd == "rustc"][:10]
            for i, (kind, name) in enumerate(slots):
                key, out = current[i]
                st, secs = "hit", None
                if t2 and i in rustc:
                    key, out = _h("atk", a["name"], str(i)), _h("atkout", a["name"], str(i))
                    st, secs = ("mismatch" if i == rustc[0] else "ok"), (55.7 if i == rustc[0] else 1.2)
                rows.append({"key": key, "output": out, "name": name, "kind": kind, "st": st, "secs": secs})
            store.subnodes_insert(sid, rows)

    _seed_live(store, now, slots, current, mk_sub)
    # The demo user has run the CLI; linking the dev-bypass session's e-mail to @astherath gives
    # /me/setup (the Get started checklist) a login to report on.
    store.client_seen("astherath", "0.1.0")
    store.client_set_email("astherath", "dev@exowatt.com")
    pk = sshsig.public_key_of(ed25519.Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"demo-user-key").digest()))
    store.keys_add(
        {
            "login": "astherath",
            "key": pk.line,
            "key_type": pk.key_type,
            "fingerprint": pk.fingerprint,
            "title": "devbox-farce",
            "email": "dev@exowatt.com",
            "created_by": "github:astherath",
        }
    )
    return {"signer": signer}


def _seed_live(store: MemStore, now: datetime, slots, current, mk_sub) -> None:
    """One verification still in T2 (running job, frontier bundle with local timings) for the live views."""
    rustc = [i for i, (kd, _) in enumerate(slots) if kd == "rustc"][:14]
    created = now - timedelta(minutes=3)
    extra = {
        "nodes": len(slots),
        "hits": len(slots) - len(rustc),
        "frontier": len(rustc),
        "t0_ms": 241.0,
        "t1_ms": 9.1,
        "t0b_ms": 372.0,
        "upload_ms": 31_400.0,
        "upload_bytes": 241_008_311,
        "status_posted": "pending",
        "meta": {"demo": True, "wp_number": 431},
    }
    sid, _ = mk_sub(10_000, "live-pr-65", 65, None, "verifying", created, extra)
    rows, bundle = [], []
    local = [212.4, 166.0, 131.8, 48.2, 30.5, 22.0, 18.7, 11.2, 9.9, 7.4, 4.0, 2.2, 1.1, 0.6]
    for i, (kind, name) in enumerate(slots):
        key, out = current[i]
        if i in rustc:
            key, out = _h("live", str(i)), _h("liveout", str(i))
            j = rustc.index(i)
            crate = (name.split(":") + ["?", "?"])[1]
            unit = ["--crate-type", "lib"] if j % 3 == 0 else ["--test"] if j % 3 == 1 else ["--crate-type", "bin"]
            cmd = {"args": ["--crate-name", crate.replace("-", "_"), *unit]}
            bundle.append({"kind": kind, "cmd": cmd, "secs_local": local[j]})
        rows.append(
            {
                "key": key,
                "output": out,
                "name": name,
                "kind": kind,
                "st": "frontier" if i in rustc else "hit",
                "secs": None,
            }
        )
    store.subnodes_insert(sid, rows)
    store.config_setdefault(f"frontier:{sid}", {"nodes": bundle})
    store.job_insert(
        {
            "id": str(uuid.UUID(_h("job", sid)[:32])),
            "submission_id": sid,
            "secret_sha256": _h("secret", sid),
            "state": "running",
            "attempt": 1,
            "wp_number": 431,
            "created_at": now - timedelta(minutes=2, seconds=20),
        }
    )
