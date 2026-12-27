"""MBS (Merkle Build Service) service object: wiring + the read side of the API (CONTRACT §7, §21.3).

One :class:`Mbs` per process (``app.state.mbs``): store (Postgres or in-memory demo), ledger, S3, GitHub, Woodpecker.
The write paths live in ``api_t0t1`` (T0a/T1/T0b, blobs, seal) and ``t2`` (jobs, results, acceptance).
"""

from __future__ import annotations

import re
import statistics
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from fastapi import HTTPException

from app.mbs import schemas as S
from app.mbs.ledger import Ledger, LogSigner, _ts
from app.mbs.store import TERMINAL

log = structlog.get_logger("mbs")

STATUS_CONTEXT = "mbs/verify"
KIND_ORDER = ["rustc", "clippy", "build-run", "fmt", "guard", "verus", "plan", "testlist", "test"]


def err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"error": code, "message": message})


def iso(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=UTC)
        return v.astimezone(UTC).isoformat().replace("+00:00", "Z")
    return str(v)


def _ms(a: Any, b: Any) -> float | None:
    if not isinstance(a, datetime) or not isinstance(b, datetime):
        return None
    return round((b - a).total_seconds() * 1000, 1)


NODE_REF_RE = re.compile(r"^[0-9a-f]{12,64}$")


class Mbs:
    def __init__(self, settings, store, *, s3=None, gh=None, wp=None, demo: bool = False, signer=None):
        self.settings = settings
        self.store = store
        self.s3 = s3
        self.gh = gh
        self.wp = wp
        self.demo = demo
        self.ledger = Ledger(store, signer or LogSigner.from_store(store))
        self._loaded = False
        self._lock = threading.Lock()
        self.public_url = (getattr(settings, "public_url", "") or "https://cicd.apps.exowatt.com").rstrip("/")

    def ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if not self._loaded:
                self.ledger.load()
                self._loaded = True

    def close(self) -> None:
        for c in (self.s3, self.gh, self.wp, self.store):
            f = getattr(c, "close", None)
            if f is not None:
                try:
                    f()
                except Exception:  # noqa: BLE001
                    pass

    def target_url(self, sub_id: str) -> str:
        return f"{self.public_url}/mbs/submissions/{sub_id}"

    def wp_url(self, number: int | None) -> str | None:
        if number is None:
            return None
        base = (getattr(self.settings, "woodpecker_public_url", "") or "https://ci.dev.exowatt.com").rstrip("/")
        repo_id = (self.store.config_get("wp_repo_id") or {}).get("id") if not self.demo else 141
        return f"{base}/repos/{repo_id}/pipeline/{number}" if repo_id else None

    # ------------------------------------------------------------------ submissions (read)
    def summary(self, r: dict) -> S.SubmissionSummary:
        return S.SubmissionSummary(
            id=r["id"],
            repo=r["repo"],
            pr=r["pr"],
            ref=r["ref"],
            head=r["head"],
            signer=r["signer"],
            state=r["state"],
            nodes=r["nodes"],
            hits=r["hits"],
            frontier=r["frontier"],
            t2_wall_ms=r.get("t2_wall_ms"),
            created_at=iso(r["created_at"]),
            finished_at=iso(r.get("finished_at")),
        )

    def detail(self, r: dict) -> S.SubmissionDetail:
        meta = r.get("meta") or {}
        reject = None
        if r.get("reject_code"):
            from app.mbs.explain import explain

            msg = r["reject_message"] or ""
            reject = S.RejectOut(
                tier=r["reject_tier"] or "",
                code=r["reject_code"],
                message=msg,
                **explain(r["reject_code"], msg, pr=r.get("pr"), ref=r.get("ref")),
            )
        release = None
        rel = r.get("release")
        if rel:
            deployable = False
            if r["state"] == "accepted":
                repo = self.store.repo(r["repo"])
                deployable = bool(repo and repo["enabled"] and repo["artifact_deploy"])
            release = S.ReleaseOut(sha256=rel["sha256"], size=int(rel["size"]), path=rel["path"], deployable=deployable)
        sth = S.SthRef(size=int(r["sth_size"]), root=r["sth_root"]) if r.get("sth_size") is not None else None
        st = r.get("status_posted")
        if r["state"] in ("needs_frontier", "needs_blobs", "verifying") and not st:
            st = None
        wp_number = meta.get("wp_number")
        slowest = [
            S.SlowNode(
                name=x["name"],
                kind=x.get("kind") or x["name"].split(":")[0].replace("run", "build-run"),
                secs=float(x["secs"]),
            )
            for x in (meta.get("slowest") or [])[:10]
        ]
        if not slowest and r["state"] not in ("needs_frontier",):
            rows = [n for n in self.store.subnodes_get(r["id"]) if n.get("secs") is not None]
            rows.sort(key=lambda n: -(n["secs"] or 0))
            slowest = [S.SlowNode(name=n["name"], kind=n["kind"], secs=float(n["secs"])) for n in rows[:10]]
        base = self.summary(r).model_dump()
        return S.SubmissionDetail(
            **base,
            tree=r["tree"],
            base_ref=r["base_ref"],
            base_commit=r["base_commit"],
            pipeline_root=r["pipeline_root"],
            tiers=S.Tiers(
                t0a_ms=r.get("t0_ms"),
                t1_ms=r.get("t1_ms"),
                t0b_ms=r.get("t0b_ms"),
                upload_ms=r.get("upload_ms"),
                t2_wall_ms=r.get("t2_wall_ms"),
                t2_sum_ms=r.get("t2_sum_ms"),
                total_ms=_ms(r.get("created_at"), r.get("finished_at")),
            ),
            upload_bytes=int(r.get("upload_bytes") or 0),
            reject=reject,
            release=release,
            sth=sth,
            status=S.StatusRef(context=STATUS_CONTEXT, state=st, url=self.target_url(r["id"])),
            woodpecker=S.WoodpeckerRef(number=int(wp_number), url=self.wp_url(int(wp_number)))
            if wp_number is not None
            else None,
            slowest=slowest,
            tests=S.TestsOut(**{k: v for k, v in meta["tests"].items() if k in S.TestsOut.model_fields})
            if meta.get("tests")
            else None,
            demo=bool(meta.get("demo")) and self.demo,
        )

    def get_sub(self, sub_id: str) -> dict:
        r = self.store.sub_get(sub_id)
        if r is None:
            raise err(404, "not_found", f"no MBS submission {sub_id}")
        return r

    def nodes(self, sub_id: str) -> S.NodesOut:
        self.get_sub(sub_id)
        rows = self.store.subnodes_get(sub_id)
        kinds = sorted({n["kind"] for n in rows}, key=lambda k: (KIND_ORDER.index(k) if k in KIND_ORDER else 99, k))
        order = {"mismatch": 0, "error": 1, "ok": 2, "frontier": 3, "hit": 4}
        rows.sort(key=lambda n: (order.get(n["st"], 9), -(n.get("secs") or 0), n["name"]))
        return S.NodesOut(
            kinds=kinds,
            nodes=[
                S.NodeRow(k=n["key"][:12], name=n["name"], kind=n["kind"], st=n["st"], secs=n.get("secs")) for n in rows
            ],
        )

    def list_subs(
        self, repo=None, pr=None, head=None, state=None, limit=50, before=None, signer=None
    ) -> list[S.SubmissionSummary]:
        b = None
        if before:
            try:
                b = datetime.fromisoformat(before.replace("Z", "+00:00"))
            except ValueError:
                raise err(400, "bad_request", "before must be an ISO timestamp (created_at of the last row)") from None
        rows = self.store.sub_list(
            repo=repo, pr=pr, head=head, state=state, limit=max(1, min(limit, 200)), before=b, signer=signer
        )
        return [self.summary(r) for r in rows]

    # ------------------------------------------------------------------ overview / repos
    def overview(self) -> S.OverviewOut:
        self.ensure_loaded()
        sth = self.ledger.sth()
        rows = self.store.sub_list(limit=10_000)
        acc = [r for r in rows if r["state"] == "accepted"]
        rej = [r for r in rows if r["state"] == "rejected"]
        hits = sum(int(r["hits"] or 0) for r in acc)
        reexec = sum(int(r["frontier"] or 0) for r in acc)
        durs = [
            (r["finished_at"] - r["created_at"]).total_seconds()
            for r in acc
            if isinstance(r.get("finished_at"), datetime) and isinstance(r.get("created_at"), datetime)
        ]
        return S.OverviewOut(
            log=S.LogRef(size=sth["size"], root=sth["root"], timestamp=sth["timestamp"]),
            totals=S.Totals(
                submissions=len(rows),
                accepted=len(acc),
                rejected=len(rej),
                nodes_hit=hits,
                nodes_reexecuted=reexec,
                hit_rate=round(hits / (hits + reexec), 4) if hits + reexec else None,
            ),
            median_verify_s=round(statistics.median(durs), 1) if durs else None,
            recent=[self.summary(r) for r in rows[:10]],
            repos_enabled=sum(1 for r in self.store.repos() if r["enabled"]),
            demo=self.demo,
        )

    def repos(self, has_template=None) -> list[S.RepoOut]:
        since = datetime.now(UTC) - timedelta(days=30)
        out = []
        for r in self.store.repos():
            subs = self.store.sub_list(repo=r["repo"], since=since, limit=10_000)
            out.append(
                S.RepoOut(
                    repo=r["repo"],
                    enabled=r["enabled"],
                    base_branch=r["base_branch"],
                    artifact_deploy=r["artifact_deploy"],
                    has_template=has_template(r) if has_template else (True if self.demo and r["enabled"] else None),
                    updated_by=r.get("updated_by"),
                    updated_at=iso(r.get("updated_at")),
                    stats=S.RepoStats(
                        submissions_30d=len(subs), accepted_30d=sum(1 for s in subs if s["state"] == "accepted")
                    ),
                )
            )
        return out

    # ------------------------------------------------------------------ ledger reads
    def sth(self) -> S.SthOut:
        self.ensure_loaded()
        return S.SthOut(**self.ledger.sth())

    def heads(self, limit: int = 50, before: int | None = None) -> list[S.HeadOut]:
        self.ensure_loaded()
        rows = self.store.tree_heads(limit=max(1, min(limit, 500)), before=before)
        return [S.HeadOut(size=int(r["size"]), root=r["root"], timestamp=_ts(r["ts"])) for r in rows]

    def proof(self, keys: list[str], size: int | None) -> S.ProofOut:
        self.ensure_loaded()
        self.ledger.refresh()
        cur = self.ledger.cache.size
        size = cur if size is None else size
        if not 0 < size <= cur:
            raise err(400, "bad_request", f"size must be in 1..{cur}")
        found = self.store.leaves_lookup(keys)
        idx = sorted((h[0], k, h[1]) for k, h in found.items() if h[0] < size)
        missing = sorted(set(keys) - {k for _, k, _ in idx})
        proof = self.ledger.prove([i for i, _, _ in idx], size) if idx else []
        return S.ProofOut(
            size=size,
            root=self.ledger.root_at(size),
            indices=[i for i, _, _ in idx],
            leaves=[[k, o] for _, k, o in idx],
            proof=proof,
            missing=missing,
        )

    def consistency(self, first: int, second: int) -> S.ConsistencyOut:
        self.ensure_loaded()
        self.ledger.refresh()
        cur = self.ledger.cache.size
        if not (0 <= first <= second <= cur):
            raise err(400, "bad_request", f"need 0 <= first <= second <= {cur}")
        return S.ConsistencyOut(
            first=first,
            second=second,
            first_root=self.ledger.root_at(first),
            second_root=self.ledger.root_at(second),
            proof=self.ledger.consistency(first, second),
        )

    def leaves(self, start: int, limit: int) -> list[S.LeafOut]:
        rows = self.store.leaves_page(max(0, start), max(1, min(limit, 1000)))
        return [
            S.LeafOut(
                i=int(r["idx"]),
                key=r["key"],
                out=r["out"],
                kind=r["kind"],
                repo=r["repo"],
                submission=str(r["submission_id"]),
                at=iso(r["appended_at"]),
            )
            for r in rows
        ]

    def node(self, key: str) -> S.NodeOut:
        """Full 64-hex key, or a unique hex prefix of >= 12 chars (CONTRACT-CHANGES C6)."""
        key = key.strip().lower()
        if not NODE_REF_RE.match(key):
            raise err(400, "bad_request", "key must be a node key or a hex prefix of at least 12 characters")
        if len(key) == 64:
            leaf = self.store.leaf_by_key(key)
        else:
            found = self.store.leaves_by_prefix(key, 2)
            if len(found) > 1:
                raise err(409, "ambiguous", f"{key} matches more than one ledger node; use more characters")
            leaf = found[0] if found else None
        if leaf is None:
            raise err(404, "not_found", f"node {key[:12]} is not in the ledger")
        key = leaf["key"]
        body = self.store.nodes_get([key]).get(key)
        subs = self.store.subs_for_key(key)
        return S.NodeOut(
            key=leaf["key"],
            out=leaf["out"],
            idx=int(leaf["idx"]),
            kind=leaf["kind"],
            name=leaf["name"],
            repo=leaf["repo"],
            appended_at=iso(leaf["appended_at"]),
            body=body[0] if body else None,
            submissions=[S.NodeSubRef(id=s["id"], repo=s["repo"], pr=s["pr"], ref=s["ref"], st=s["st"]) for s in subs],
        )

    def is_terminal(self, state: str) -> bool:
        return state in TERMINAL
