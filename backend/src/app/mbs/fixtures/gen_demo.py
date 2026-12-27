"""Regenerate ``demo.json`` (MBS, Merkle Build Service, demo-mode seed; CONTRACT §18).

    uv run python -m app.mbs.fixtures.gen_demo [path/to/ledger-numbers.json]

Reads the PoC measurements (``/home/farce/src/rr-attest/ledger/out/ledger-numbers.json`` by default) when present;
otherwise re-emits the committed numbers. Only numbers and names go in the file: ``app.mbs.demo`` expands them
deterministically (synthetic keys, leaves, node lists, signed tree heads).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "demo.json"
POC = Path("/home/farce/src/rr-attest/ledger/out/ledger-numbers.json")

# acceptance order in the PoC ledger: seed (0 → 1177), e (→ 1178), b (→ 1188), c (→ 1203), d (→ 1239), a (no-op)
ORDER = [
    ("seed", "seed: cold record of main", None, "main"),
    ("e", None, 61, None),
    ("b", None, 57, None),
    ("c", None, 58, None),
    ("d", None, 59, None),
    ("a", None, 60, None),
]
ATTACKS = {
    "forged_output_frontier": ("T2", "t2_mismatch", 62),
    "missing_required_check": ("T0", "checks_missing", 63),
    "token_for_other_commit": ("T0", "head_mismatch", 64),
}


def _exp(numbers: dict, name: str) -> dict:
    return numbers["seed"] if name == "seed" else numbers["experiments"][name]


def build(numbers: dict) -> dict:
    subs = []
    for name, desc, pr, ref in ORDER:
        e = _exp(numbers, name)
        v = e["verify"]
        subs.append(
            {
                "exp": name,
                "desc": desc or e.get("desc", name),
                "pr": pr,
                "ref": ref,
                "nodes": e["nodes"]["total"],
                "hits": e["nodes"]["ledger_hit"],
                "frontier": e["nodes"]["frontier"],
                "frontier_by_kind": e["nodes"]["frontier_by_kind"],
                "t0_ms": v["t0_ms"],
                "t1_ms": v["t1_ms"],
                "t2_wall_ms": round(v["t2_wall_s"] * 1000, 1),
                "t2_sum_ms": round(v.get("t2_sum_node_s", 0) * 1000, 1),
                "upload_bytes": e["upload"]["blob_bytes"],
                "upload_ms": e["upload"]["ms"],
                "slowest": v.get("t2_slowest", [])[:10],
                "ledger_before": v["ledger_before"],
                "ledger_after": v["ledger_after"],
                "state": "accepted" if v["verdict"] == "ACCEPT" else "rejected",
            }
        )
    attacks = []
    for a in numbers["attacks"]:
        if a["name"] in ATTACKS:
            tier, code, pr = ATTACKS[a["name"]]
            attacks.append(
                {
                    "name": a["name"],
                    "attack": a["attack"],
                    "tier": tier,
                    "code": code,
                    "message": a["reason"],
                    "pr": pr,
                    "verify_s": a["verify_s"],
                }
            )
    return {
        "measured_at": numbers.get("measured_at"),
        "by_kind": numbers["seed"]["nodes"]["total_by_kind"],
        "submissions": subs,
        "attacks": attacks,
        "repos": [
            {"repo": "Exowatt-Labs/bingo", "enabled": True, "base_branch": "main", "artifact_deploy": True},
            {"repo": "exowatt-oss/cicd", "enabled": False, "base_branch": "main", "artifact_deploy": False},
        ],
    }


def main(argv: list[str]) -> int:
    src = Path(argv[0]) if argv else POC
    if src.exists():
        data = build(json.loads(src.read_text()))
    else:
        print(f"{src} not found; keeping the committed numbers", file=sys.stderr)
        data = json.loads(OUT.read_text())
    OUT.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
