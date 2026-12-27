"""MBS (Merkle Build Service) submission path: T0a + T1 (``POST /submissions``), T0b + blob negotiation
(``PUT …/frontier``), multipart completion, and ``seal`` (CONTRACT §7, §8.1–§8.3).

Rejections raise :class:`mbs.t0.Reject` / :class:`mbs.token.TokenError` internally and are turned into a terminal
``rejected`` submission (when the signature verified) or a 4xx (when nothing about the caller is established yet).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import threading
import time
import uuid
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Any

import structlog
from mbs import dagutil as D
from mbs import t0 as T0
from mbs import testnodes as TN
from mbs import token as TK
from mbs import wire
from mbs.tree import ListingTree

from app.mbs import keys as K
from app.mbs import s3 as S3
from app.mbs import schemas as S
from app.mbs import sshsig
from app.mbs import tools as TOOLS
from app.mbs.auth import MbsActor, require_github
from app.mbs.ledger import verify_membership
from app.mbs.service import Mbs, err

log = structlog.get_logger("mbs.submit")

TEMPLATE_PATH = ".mbs/pipeline.json"
PR_LABEL = "mbs"
PRESIGN_TTL = 7200
MAX_FRONTIER_BYTES = 256 << 20


def _reject(tier: str, code: str, message: str):
    raise T0.Reject(tier, code, message)


def _now() -> datetime:
    return datetime.now(UTC)


class TreeCache:
    """Small LRU of GitHub tree listings + blob bytes (T0b needs manifests of the head tree)."""

    def __init__(self, n: int = 16):
        self.n = n
        self._d: OrderedDict[tuple[str, str], ListingTree] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, mbs: Mbs, repo: str, tree_sha: str, user_token: str | None) -> ListingTree:
        k = (repo.lower(), tree_sha)
        with self._lock:
            if k in self._d:
                self._d.move_to_end(k)
                return self._d[k]
        if mbs.gh is None:
            _reject("T0", "inputs", "GitHub is not configured on this server")
        data = mbs.gh.tree(repo, tree_sha, user_token=user_token)

        def fetch(sha: str) -> bytes:
            return mbs.gh.blob(repo, sha, user_token=user_token)

        t = ListingTree.from_github(data, tree_sha, fetch)
        with self._lock:
            self._d[k] = t
            while len(self._d) > self.n:
                self._d.popitem(last=False)
        return t


TREES = TreeCache()


# ------------------------------------------------------------------ T0a
def _b64(s: str, what: str) -> bytes:
    try:
        return base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError):
        raise err(400, "bad_token", f"{what} is not valid base64") from None


def t0a(mbs: Mbs, actor: MbsActor, raw: bytes, sig: str, pairs: list[tuple[str, str]], state: dict) -> dict:
    """§8.1 in order. Fills ``state`` (template, sig_ok, …) as it goes so the caller can record a rejection."""
    token = TK.parse_token(raw)
    state["token"] = token
    if token["platform"] != T0.PLATFORM:
        _reject(
            "T0", "platform_unsupported", "MBS v1 records only in the linux/amd64 toolchain container; see `mbs doctor`"
        )
    orgs = {o.strip().lower() for o in mbs.settings.rr_api_orgs.split(",") if o.strip()}
    repo_row = mbs.store.repo(token["repo"])
    if repo_row is None or not repo_row["enabled"] or token["repo"].split("/")[0].lower() not in orgs:
        repo = token["repo"]
        _reject("T0", "repo_not_opted_in", f"{repo} is not opted in to MBS (a cicd admin: `mbs repo enable {repo}`)")
    state["repo"] = repo_row["repo"]
    # 3. signature + signer
    allowed = K.allowed_signers(mbs, token["signer"], actor.token)
    try:
        sshsig.verify(sig, raw, allowed)
    except sshsig.SshSigError as e:
        _reject("T0", e.code, e.message)
    state["sig_ok"] = True
    if (actor.login or "").lower() != token["signer"].lower():
        _reject("T0", "signer_mismatch", f"token signer {token['signer']} is not the caller {actor.login}")
    gh, repo = mbs.gh, repo_row["repo"]
    if gh is None:
        _reject("T0", "head_mismatch", "GitHub is not configured on this server")
    # 4. PR / ref
    if token["pr"] is not None:
        pr = gh.pull(repo, token["pr"], user_token=actor.token)
        if not pr:
            _reject("T0", "head_mismatch", f"PR #{token['pr']} does not exist in {repo}")
        if (pr.get("head") or {}).get("sha") != token["head"]:
            _reject(
                "T0",
                "head_mismatch",
                f"PR #{token['pr']} head is {(pr.get('head') or {}).get('sha', '?')[:12]}, "
                f"the token attests {token['head'][:12]}; re-run `mbs run` on the PR head",
            )
        labels = {(lb.get("name") or "").lower() for lb in pr.get("labels") or []}
        if PR_LABEL not in labels:
            _reject("T0", "pr_not_opted_in", f"PR #{token['pr']} has no `{PR_LABEL}` label; `mbs pr optin`")
        if (pr.get("base") or {}).get("ref") != token["base_ref"]:
            _reject(
                "T0",
                "base_mismatch",
                f"PR #{token['pr']} targets {(pr.get('base') or {}).get('ref')}, the token says {token['base_ref']}",
            )
    else:
        tip = gh.branch_head(repo, token["ref"], user_token=actor.token)
        if tip != token["head"]:
            _reject(
                "T0",
                "head_mismatch",
                f"{token['ref']} is at {(tip or '?')[:12]}, the token attests {token['head'][:12]}",
            )
    # 5. tree
    tree = gh.commit_tree(repo, token["head"], user_token=actor.token)
    if tree != token["tree"]:
        _reject("T0", "tree_mismatch", f"commit {token['head'][:12]} has tree {(tree or '?')[:12]}")
    # 6. template on the base tip (now)
    base_tip = gh.branch_head(repo, token["base_ref"], user_token=actor.token)
    got = gh.file_at(repo, base_tip, TEMPLATE_PATH, user_token=actor.token) if base_tip else None
    if got is None:
        _reject("T0", "repo_not_opted_in", f"{repo}@{token['base_ref']} has no {TEMPLATE_PATH}")
    blob_id, template_raw = got
    if blob_id != token["template_blob"]:
        _reject("T0", "template_changed", "the base branch's MBS template changed; re-run `mbs run`")
    try:
        template = json.loads(template_raw)
    except ValueError:
        _reject("T0", "template_unknown_key", f"{TEMPLATE_PATH} on {token['base_ref']} is not JSON")
    if D.pipeline_root(blob_id) != token["pipeline_root"]:
        _reject(
            "T0",
            "pipeline_root",
            "pipeline_root differs from the server's (template + MBS tooling); "
            "run `mbs self-update` and re-run `mbs run`",
        )
    state["template"] = template
    state["base_tip"] = base_tip
    # 7–9 (toolchain, all_pass, dag_root) + template structure
    T0.check_token_static(token, template, pairs)
    return token


# ------------------------------------------------------------------ T1
def t1(mbs: Mbs, pairs: list[tuple[str, str]]) -> dict:
    """Batched ledger lookup; hits must carry the same output and are proven against the current STH."""
    t = time.perf_counter()
    mbs.ensure_loaded()
    have = mbs.store.leaves_lookup([k for k, _ in pairs])
    mbs.ledger.refresh()  # after the lookup: every hit index is < the size proven below
    hits, frontier = [], []
    for k, o in pairs:
        h = have.get(k)
        if h is None:
            frontier.append((k, o))
        elif h[1] != o:
            _reject(
                "T1",
                "ledger_conflict",
                f"node {h[3] or k[:12]} claims output {o[:12]} but the ledger "
                f"recorded {h[1][:12]} for the same key (same command + inputs)",
            )
        else:
            hits.append((h[0], k, o, h[2], h[3]))
    sth = mbs.ledger.sth()
    size, root = int(sth["size"]), sth["root"]
    if hits:
        proof = mbs.ledger.prove([h[0] for h in hits], size)
        if not verify_membership(root, size, {h[0]: (h[1], h[2]) for h in hits}, proof):
            raise err(
                500,
                "ledger_corrupt",
                "the ledger multiproof for the hit nodes does not verify; contact the cicd admins",
            )
    return {
        "hits": hits,
        "frontier": frontier,
        "sth_size": size,
        "sth_root": root,
        "ms": round((time.perf_counter() - t) * 1000, 2),
    }


# ------------------------------------------------------------------ helpers
def _status(mbs: Mbs, sub: dict, state: str, description: str) -> None:
    if mbs.gh is None or mbs.demo:
        return
    try:
        if mbs.gh.post_status(sub["repo"], sub["head"], state, description, mbs.target_url(sub["id"])):
            mbs.store.sub_update(sub["id"], status_posted=state)
    except Exception as e:  # noqa: BLE001 - statuses are best-effort; the submission state is authoritative
        log.warning("status_failed", submission=sub["id"], state=state, error=str(e)[:200])


def finish_reject(mbs: Mbs, sub: dict, tier: str, code: str, message: str, *, state: str = "rejected") -> None:
    ok = mbs.store.sub_update(
        sub["id"],
        expect=("needs_frontier", "needs_blobs", "verifying"),
        state=state,
        reject_tier=tier,
        reject_code=code,
        reject_message=message[:2000],
        finished_at=_now(),
    )
    if ok:
        mbs.store.event(
            sub["actor"],
            "reject" if state == "rejected" else "error",
            repo=sub["repo"],
            sub_id=sub["id"],
            detail={"tier": tier, "code": code},
        )
        _status(mbs, sub, "failure" if state == "rejected" else "error", f"MBS ✗ {tier}: {message}"[:140])


def _reject_out(tier: str, code: str, message: str) -> S.RejectOut:
    return S.RejectOut(tier=tier, code=code, message=message)


def own_submission(mbs: Mbs, actor: MbsActor, sub_id: str) -> dict:
    require_github(actor)
    sub = mbs.get_sub(sub_id)
    if sub["signer"].lower() != (actor.login or "").lower():
        raise err(403, "forbidden", "only the submitting developer can drive this submission")
    return sub


# ------------------------------------------------------------------ POST /submissions
def submit(mbs: Mbs, actor: MbsActor, body: S.SubmitIn) -> tuple[int, S.SubmitOut]:
    require_github(actor)
    t_start = time.perf_counter()
    raw = _b64(body.token_b64, "token_b64")
    nodes_bin = _b64(body.nodes_bin_b64, "nodes_bin_b64")
    state: dict[str, Any] = {}
    try:
        try:
            pairs = wire.unpack_nodes(nodes_bin)
        except ValueError as e:
            pairs = None
            state["pairs_error"] = str(e)
        token = t0a(mbs, actor, raw, body.sig, pairs or [], state)
        if pairs is None:
            _reject("T0", "dag_root", state["pairs_error"])
    except (T0.Reject, TK.TokenError) as e:
        tier = getattr(e, "tier", "T0")
        if not state.get("sig_ok"):
            # nothing about this caller's claim is established: refuse without recording or posting statuses
            raise err(400 if e.code not in ("repo_not_opted_in",) else 403, e.code, e.message) from None
        sub = _new_sub(mbs, actor, state["token"], raw, body.sig, len(pairs or []), state)
        finish_reject(mbs, sub, tier, e.code, e.message)
        return 201, S.SubmitOut(
            id=sub["id"], state="rejected", hits=0, frontier_keys=[], reject=_reject_out(tier, e.code, e.message)
        )
    t0a_ms = round((time.perf_counter() - t_start) * 1000, 2)
    sub = _new_sub(mbs, actor, token, raw, body.sig, len(pairs), state, t0_ms=t0a_ms)
    try:
        r1 = t1(mbs, pairs)
    except T0.Reject as e:
        finish_reject(mbs, sub, e.tier, e.code, e.message)
        return 201, S.SubmitOut(
            id=sub["id"], state="rejected", hits=0, frontier_keys=[], reject=_reject_out(e.tier, e.code, e.message)
        )
    mbs.store.subnodes_insert(
        sub["id"],
        [
            {"key": k, "output": o, "name": name or k[:12], "kind": kind or "?", "st": "hit", "secs": None}
            for _, k, o, kind, name in r1["hits"]
        ],
    )
    meta = dict(sub.get("meta") or {})
    meta["frontier_keys"] = sorted(k for k, _ in r1["frontier"])
    mbs.store.sub_update(
        sub["id"],
        hits=len(r1["hits"]),
        frontier=len(r1["frontier"]),
        t1_ms=r1["ms"],
        sth_size=r1["sth_size"],
        sth_root=r1["sth_root"],
        meta=meta,
    )
    sub = mbs.store.sub_get(sub["id"])
    if not r1["frontier"]:
        out = run_t0b(mbs, actor, sub, [])
        return 201, S.SubmitOut(
            id=sub["id"], state=out.state, hits=len(r1["hits"]), frontier_keys=[], reject=out.reject
        )
    return 201, S.SubmitOut(
        id=sub["id"], state="needs_frontier", hits=len(r1["hits"]), frontier_keys=sorted(k for k, _ in r1["frontier"])
    )


def _new_sub(mbs: Mbs, actor: MbsActor, token: dict, raw: bytes, sig: str, n: int, state: dict, **extra) -> dict:
    sid = str(uuid.uuid4())
    template = state.get("template")
    row = {
        "id": sid,
        "repo": state.get("repo") or token["repo"],
        "pr": token["pr"],
        "ref": token["ref"],
        "head": token["head"],
        "tree": token["tree"],
        "base_ref": token["base_ref"],
        "base_commit": token["base_commit"],
        "template_blob": token["template_blob"],
        "pipeline_root": token["pipeline_root"],
        "signer": token["signer"],
        "actor": actor.id,
        "token": token,
        "token_sha256": hashlib.sha256(raw).hexdigest(),
        "sig": sig,
        "state": "needs_frontier",
        "nodes": n,
        "release": token.get("release"),
        "meta": {"template": template} if template is not None else {},
        **extra,
    }
    with mbs.store.tx() as tx:
        mbs.store.sub_insert(row, tx=tx)
        older = mbs.store.sub_supersede_older(row["repo"], row["pr"], row["ref"], sid, tx=tx)
        mbs.store.event(
            actor.id,
            "submit",
            repo=row["repo"],
            sub_id=sid,
            detail={"head": row["head"], "superseded": [o["id"] for o in older]},
            tx=tx,
        )
    return mbs.store.sub_get(sid)


# ------------------------------------------------------------------ T0b
def run_t0b(mbs: Mbs, actor: MbsActor, sub: dict, frontier_nodes: list[dict]) -> S.FrontierOut:
    t = time.perf_counter()
    token = sub["token"]
    template = (sub.get("meta") or {}).get("template")
    hit_rows = mbs.store.subnodes_get(sub["id"])
    hit_keys = [r["key"] for r in hit_rows if r["st"] == "hit"]
    bodies = mbs.store.nodes_get(hit_keys)
    missing_bodies = [k for k in hit_keys if k not in bodies]
    if missing_bodies:
        finish_reject(
            mbs,
            sub,
            "T0",
            "t2_error",
            f"stored node bodies missing for {len(missing_bodies)} ledger "
            "nodes (server inconsistency); contact the cicd admins",
            state="error",
        )
        return S.FrontierOut(state="error", reject=_reject_out("T0", "t2_error", "stored node bodies missing"))
    nodes = [bodies[k][0] for k in hit_keys] + list(frontier_nodes)
    frontier_keys = {n.get("key") for n in frontier_nodes}
    try:
        if template is None:
            _reject("T0", "template_unknown_key", "submission has no template recorded")
        tree = TREES.get(mbs, sub["repo"], sub["tree"], actor.token)
        res = T0.t0b(token, template, sub["template_blob"], tree, nodes, frontier=frontier_keys)
    except (T0.Reject, TK.TokenError) as e:
        finish_reject(mbs, sub, getattr(e, "tier", "T0"), e.code, e.message)
        return S.FrontierOut(state="rejected", reject=_reject_out(getattr(e, "tier", "T0"), e.code, e.message))
    t0b_ms = round((time.perf_counter() - t) * 1000, 2)
    # test runs: T0b only checked their structure; a test node is a frontier node like any other (T2 re-runs it and
    # its output must reproduce) unless its key is already a ledger hit
    if res.get("tests") is not None:
        meta = dict(sub.get("meta") or {})
        meta["tests"] = res["tests"]
        mbs.store.sub_update(sub["id"], meta=meta)
        sub = mbs.store.sub_get(sub["id"])
    if not frontier_nodes:
        return accept_without_t2(mbs, sub, t0b_ms)
    have = mbs.store.objects_get(res["blobs_needed"])
    tool_shas = set(TOOLS.declared(template))
    fixtures = {f["sha256"]: f for f in TN.fixtures(template).values()}
    need = []
    for b in res["blobs_needed"]:
        row = have.get(b)
        if row and row.get("verified"):
            continue
        # uploaded and sealed by an earlier submission that never reached T2 acceptance: still in S3, so do not
        # make the client upload it again (T2's node-exec checks every blob's hash before using it)
        if row and mbs.s3 is not None and mbs.s3.head(S3.cas_key(b)) is not None:
            continue
        # a pinned tool archive (the template's Verus zip) comes from the MBS mirror of its release asset, so the
        # client does not upload ~100 MB; it still uploads it when the mirror cannot provide it
        if b in tool_shas and TOOLS.ensure(mbs, b) is not None:
            continue
        # a test fixture likewise: the server fetches it from the template's url / mirror (sha256-checked)
        if b in fixtures and TOOLS.ensure_fixture(mbs, b, fixtures[b], sub["repo"]):
            continue
        need.append(b)
    meta = dict(sub.get("meta") or {})
    meta["blobs_needed"] = res["blobs_needed"]
    meta["kinds"] = res["kinds"]
    meta["blobs_asked_at"] = _now().isoformat()  # the upload window starts here (app clock; seal() ends it)
    mbs.store.subnodes_insert(
        sub["id"],
        [
            {
                "key": n["key"],
                "output": n["output"],
                "name": D.node_name(n),
                "kind": n["kind"],
                "st": "frontier",
                "secs": None,
            }
            for n in frontier_nodes
        ],
    )
    mbs.store.sub_update(sub["id"], expect=("needs_frontier",), state="needs_blobs", t0b_ms=t0b_ms, meta=meta)
    _stash_frontier(mbs, sub["id"], frontier_nodes)
    missing = []
    if mbs.s3 is not None:
        for b in need:
            missing.append(S.MissingBlob(sha256=b, url=mbs.s3.presign("PUT", S3.cas_key(b), PRESIGN_TTL)))
    else:
        missing = [S.MissingBlob(sha256=b) for b in need]
    return S.FrontierOut(state="needs_blobs", missing=missing)


def _stash_frontier(mbs: Mbs, sub_id: str, nodes: list[dict]) -> None:
    """Frontier bodies wait in S3 (``frontier/<submission>.json.gz``) until T2 accepts them."""
    if mbs.s3 is None:
        mbs.store.config_setdefault(f"frontier:{sub_id}", {"nodes": nodes})
        return
    mbs.s3.put(f"frontier/{sub_id}.json.gz", wire.pack_frontier(nodes), "application/gzip")


def load_frontier(mbs: Mbs, sub_id: str) -> list[dict]:
    if mbs.s3 is None:
        return (mbs.store.config_get(f"frontier:{sub_id}") or {}).get("nodes") or []
    b = mbs.s3.get(f"frontier/{sub_id}.json.gz")
    return wire.unpack_frontier(b) if b else []


def frontier(mbs: Mbs, actor: MbsActor, sub_id: str, payload: bytes) -> S.FrontierOut:
    sub = own_submission(mbs, actor, sub_id)
    if sub["state"] != "needs_frontier":
        raise err(409, "bad_state", f"submission is {sub['state']}, not needs_frontier")
    try:
        nodes = wire.unpack_frontier(payload, MAX_FRONTIER_BYTES)
    except ValueError as e:
        finish_reject(mbs, sub, "T0", "output_payload", str(e))
        return S.FrontierOut(state="rejected", reject=_reject_out("T0", "output_payload", str(e)))
    want = set((sub.get("meta") or {}).get("frontier_keys") or []) or None
    got = [n.get("key") for n in nodes]
    if len(set(got)) != len(got):
        finish_reject(mbs, sub, "T0", "dag_root", "duplicate keys in the frontier bundle")
        return S.FrontierOut(
            state="rejected", reject=_reject_out("T0", "dag_root", "duplicate keys in the frontier bundle")
        )
    if want is not None and set(got) != want:
        msg = f"frontier bundle has {len(got)} nodes, the server asked for {len(want)}"
        finish_reject(mbs, sub, "T0", "dag_root", msg)
        return S.FrontierOut(state="rejected", reject=_reject_out("T0", "dag_root", msg))
    return run_t0b(mbs, actor, sub, nodes)


def accept_without_t2(mbs: Mbs, sub: dict, t0b_ms: float) -> S.FrontierOut:
    from app.mbs import t2

    mbs.store.sub_update(sub["id"], t0b_ms=t0b_ms)
    sub = mbs.store.sub_get(sub["id"])
    t2.accept(mbs, sub, [], {})
    sub = mbs.store.sub_get(sub["id"])
    reject = None
    if sub["reject_code"]:
        reject = _reject_out(sub["reject_tier"], sub["reject_code"], sub["reject_message"] or "")
    return S.FrontierOut(state=sub["state"], reject=reject)


# ------------------------------------------------------------------ blobs
def _expected_blobs(sub: dict) -> list[str]:
    return list((sub.get("meta") or {}).get("blobs_needed") or [])


def multipart_start(mbs: Mbs, actor: MbsActor, sub_id: str, sha: str, size: int) -> S.MissingBlob:
    sub = own_submission(mbs, actor, sub_id)
    if sha not in set(_expected_blobs(sub)):
        raise err(400, "bad_request", f"blob {sha[:12]} is not needed by this submission")
    if mbs.s3 is None:
        raise err(503, "s3_unavailable", "object storage is not configured")
    n = max(1, -(-int(size) // S3.PART_SIZE))
    if n > 10_000:
        raise err(400, "bad_request", "blob too large")
    key = S3.cas_key(sha)
    uid = mbs.s3.create_multipart(key)
    parts = [mbs.s3.presign("PUT", key, PRESIGN_TTL, {"partNumber": str(i), "uploadId": uid}) for i in range(1, n + 1)]
    return S.MissingBlob(
        sha256=sha, size_hint=int(size), multipart=S.Multipart(upload_id=uid, part_size=S3.PART_SIZE, parts=parts)
    )


def blobs_complete(mbs: Mbs, actor: MbsActor, sub_id: str, body: S.BlobsCompleteIn) -> S.BlobsCompleteOut:
    sub = own_submission(mbs, actor, sub_id)
    if sub["state"] != "needs_blobs":
        raise err(409, "bad_state", f"submission is {sub['state']}, not needs_blobs")
    if mbs.s3 is None:
        raise err(503, "s3_unavailable", "object storage is not configured")
    expected = set(_expected_blobs(sub))
    done = []
    for m in body.multipart:
        if m.sha256 not in expected:
            raise err(400, "bad_request", f"blob {m.sha256[:12]} is not needed by this submission")
        try:
            mbs.s3.complete_multipart(S3.cas_key(m.sha256), m.upload_id, m.etags)
        except S3.S3Error as e:
            raise err(502, "s3_error", str(e)) from None
        done.append(m.sha256)
    return S.BlobsCompleteOut(completed=done)


def seal(mbs: Mbs, actor: MbsActor, sub_id: str) -> S.SealOut:
    from app.mbs import t2

    sub = own_submission(mbs, actor, sub_id)
    if sub["state"] in ("verifying", "accepted", "rejected", "error", "superseded"):
        job = next((j["id"] for j in reversed(mbs.store.jobs_for(sub_id))), None)
        return S.SealOut(state=sub["state"], job=job)
    if sub["state"] != "needs_blobs":
        raise err(409, "bad_state", f"submission is {sub['state']}; send the frontier first")
    t = time.perf_counter()
    missing = []
    sizes: dict[str, int] = {}
    have = mbs.store.objects_get(_expected_blobs(sub))
    for b in _expected_blobs(sub):
        if (have.get(b) or {}).get("verified"):
            continue
        n = mbs.s3.head(S3.cas_key(b)) if mbs.s3 is not None else None
        if n is None:
            missing.append(b)
        else:
            sizes[b] = n
    if missing:
        raise err(
            409, "blobs_missing", f"{len(missing)} blob(s) not uploaded yet: " + ", ".join(m[:12] for m in missing[:5])
        )
    total = 0
    for b, n in sizes.items():
        mbs.store.object_put(b, n, n, sub_id)
        total += n
    upload_ms = _upload_ms(sub)
    mbs.store.sub_update(sub_id, upload_bytes=total, upload_ms=upload_ms)
    log.info("sealed", submission=sub_id, blobs=len(sizes), head_ms=round((time.perf_counter() - t) * 1000, 1))
    job = t2.dispatch(mbs, mbs.store.sub_get(sub_id))
    sub = mbs.store.sub_get(sub_id)
    reject = (
        _reject_out(sub["reject_tier"], sub["reject_code"], sub["reject_message"] or "") if sub["reject_code"] else None
    )
    return S.SealOut(state=sub["state"], job=job, reject=reject)


def _upload_ms(sub: dict) -> float | None:
    """Time from the server asking for the frontier blobs (end of T0b) to the seal, on the app's own clock.

    It used to be ``(now - created_at) - t0 - t1 - t0b``, which went negative (-256 ms, -651 ms): T0a runs before
    the row exists, so subtracting ``t0_ms`` removed time that was never in the window. Rows from before
    ``blobs_asked_at`` keep that formula without T0a. Both are clamped at 0 only for real clock skew: the frontier
    PUT and the seal can land on different replicas, and ``created_at`` is the database clock (``now()``).
    """
    asked = (sub.get("meta") or {}).get("blobs_asked_at")
    if asked:
        try:
            t = datetime.fromisoformat(asked)
            return round(max(0.0, (_now() - t).total_seconds() * 1000), 1)
        except ValueError:
            pass
    created = sub.get("created_at")
    if not isinstance(created, datetime):
        return None
    created = created if created.tzinfo else created.replace(tzinfo=UTC)
    ms = (_now() - created).total_seconds() * 1000 - (sub.get("t1_ms") or 0) - (sub.get("t0b_ms") or 0)
    return round(max(0.0, ms), 1)


# ------------------------------------------------------------------ blob proxy (presign fallback, §11)
def blob_put(mbs: Mbs, actor: MbsActor, sha: str, data: bytes) -> None:
    require_github(actor)
    if mbs.s3 is None:
        raise err(503, "s3_unavailable", "object storage is not configured")
    import gzip

    try:
        raw = gzip.decompress(data)
    except (OSError, EOFError):
        raise err(400, "blob_hash", "blob body must be gzip of the raw bytes") from None
    if hashlib.sha256(raw).hexdigest() != sha:
        raise err(400, "blob_hash", f"body does not hash to {sha[:12]}")
    mbs.s3.put(S3.cas_key(sha), data, "application/gzip")


def blob_get(mbs: Mbs, actor: MbsActor, sha: str) -> bytes:
    if actor.via not in ("job", "github", "sso"):
        raise err(403, "forbidden", "no access")
    if mbs.s3 is None:
        raise err(503, "s3_unavailable", "object storage is not configured")
    b = mbs.s3.get(S3.cas_key(sha))
    if b is None:
        raise err(404, "not_found", f"blob {sha[:12]} not stored")
    return b
