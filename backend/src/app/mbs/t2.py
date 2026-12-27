"""MBS (Merkle Build Service) T2: job dispatch, the job plan, result ingestion and acceptance (CONTRACT §8.4, §21.2).

Job secrets are derived, not stored: ``secret = HMAC-SHA256(job_key, job_id)[:32 hex]`` with ``job_key`` (random,
``mbs_config``); the DB keeps ``sha256(secret)`` (§2) and the poller recomputes the secret to check result MACs
(``hex(HMAC-SHA256(secret_ascii, "<job> <i>/<n> <chunk>"))[:32]``; CONTRACT-CHANGES C3).
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import json
import re
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

import structlog
from mbs import dagutil as D
from mbs import execnode as EX
from mbs import testnodes as TN

from app.mbs import s3 as S3
from app.mbs.ledger import LedgerConflict
from app.mbs.service import Mbs, err
from app.watcher.sources import Woodpecker, WoodpeckerError

log = structlog.get_logger("mbs.t2")

JOB_KEY = "job_key"
STEP_NAME = "mbs-verify"
RESULT_RE = re.compile(r"MBS-RESULT ([0-9a-fA-F-]{32,36}) (\d+)/(\d+) ([A-Za-z0-9+/=]+) ([0-9a-f]{32})")
MAX_RESULT_BYTES = 32 << 20
LOG_TIMEOUT_S = 180.0
DONE_STATES = {"success", "failure", "killed", "canceled", "error", "declined", "blocked"}
# A killed/canceled T2 pipeline is Roadrunner infrastructure, not a verdict: on the engine VMs a memory-bound run
# (swap full, VM stalled past the agent's 1-minute workflow lease) ends exactly like a cancel. Re-dispatch the same
# plan up to MAX_KILLED_RETRIES times, each retry at a lower --parallel (t2_parallel).
KILLED_STATES = {"killed", "canceled"}
MAX_KILLED_RETRIES = 2
# Woodpecker reports a pipeline finished before the tail of its step log is flushed: cicd #138's poller read the log
# 1 s after the end, missed the signed MBS-RESULT line and burned the one retry (#139, ~190 s). A finished pipeline
# without a result is re-read on later passes while it finished < RESULT_SETTLE_S ago, or while its log is still
# growing, up to RESULT_SETTLE_MAX_S after the end; only then is the result declared missing.
RESULT_SETTLE_S = 30.0
RESULT_SETTLE_MAX_S = 60.0
# job id → (first pass that saw the pipeline done, log size at the last read); the poller runs on one replica
_SETTLE: dict[str, tuple[datetime, int]] = {}


class MbsWoodpecker(Woodpecker):
    def step_logs(self, repo_id: int, number: int, step_id: int) -> list[str]:
        # a T2 step log can run to tens of thousands of lines; Woodpecker serves it as one JSON array
        entries = self._req("GET", f"/repos/{repo_id}/logs/{number}/{step_id}", timeout=LOG_TIMEOUT_S).json() or []
        out = []
        for e in entries:
            if not isinstance(e, dict):
                continue
            d = e.get("data") or ""
            try:
                out.append(base64.b64decode(d, validate=True).decode("utf-8", "replace"))
            except ValueError:
                out.append(str(d))
        return out


def _now() -> datetime:
    return datetime.now(UTC)


def _was_killed(job: dict) -> bool:
    return (job.get("result") or {}).get("infra") == "killed"


def t2_parallel(mbs: Mbs, sub_id: str, job_id: str) -> int:
    """Node concurrency for one job: the configured value, halved for each earlier killed attempt (floor 3)."""
    base = int(mbs.settings.mbs_t2_parallel)
    kills = sum(1 for j in mbs.store.jobs_for(sub_id) if str(j["id"]) != str(job_id) and _was_killed(j))
    return base if kills == 0 else max(min(base, 3), base >> kills)


def job_secret(mbs: Mbs, job_id: str) -> str:
    v = mbs.store.config_setdefault(JOB_KEY, {"key": secrets.token_hex(32)})
    return hmac.new(bytes.fromhex(v["key"]), str(job_id).encode(), hashlib.sha256).hexdigest()[:32]


def chunk_mac(secret: str, job: str, i: int, n: int, chunk: str) -> str:
    return hmac.new(secret.encode("ascii"), f"{job} {i}/{n} {chunk}".encode(), hashlib.sha256).hexdigest()[:32]


def encode_result(secret: str, job: str, result: dict, width: int = 3000) -> list[str]:
    """What ci-dagger ``mbs-verify`` prints (used by tests and the demo)."""
    b = base64.b64encode(gzip.compress(json.dumps(result, sort_keys=True, separators=(",", ":")).encode(), 6)).decode()
    chunks = [b[i : i + width] for i in range(0, len(b), width)] or [""]
    n = len(chunks)
    return [f"MBS-RESULT {job} {i}/{n} {c} {chunk_mac(secret, job, i, n, c)}" for i, c in enumerate(chunks, 1)]


def decode_result(secret: str, job: str, lines: list[str]) -> dict | None:
    """Reassemble the MAC-valid ``MBS-RESULT`` chunks for ``job``; None if absent/incomplete/garbled."""
    got: dict[int, str] = {}
    total = None
    for line in lines:
        for m in RESULT_RE.finditer(line):
            j, i, n, chunk, mac = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4), m.group(5)
            if j.lower() != str(job).lower() or not 1 <= i <= n:
                continue
            if not hmac.compare_digest(chunk_mac(secret, j, i, n, chunk), mac):
                continue
            if total is not None and n != total:
                continue
            total = n
            got.setdefault(i, chunk)
    if total is None or len(got) != total:
        return None
    try:
        raw = gzip.decompress(base64.b64decode("".join(got[i] for i in range(1, total + 1))))
        if len(raw) > MAX_RESULT_BYTES:
            return None
        res = json.loads(raw)
    except (ValueError, OSError, EOFError):
        return None
    return res if isinstance(res, dict) else None


# ------------------------------------------------------------------ status helper
def _status(mbs: Mbs, sub: dict, state: str, description: str) -> None:
    from app.mbs.api_t0t1 import _status as post

    post(mbs, sub, state, description)


def _wp_repo_id(mbs: Mbs) -> int:
    v = mbs.store.config_get("wp_repo_id") or {}
    if v.get("repo") == mbs.settings.mbs_woodpecker_repo and v.get("id"):
        return int(v["id"])
    rid = mbs.wp.repo_id(mbs.settings.mbs_woodpecker_repo)
    with mbs.store.tx():
        mbs.store.config_setdefault("wp_repo_id", {"repo": mbs.settings.mbs_woodpecker_repo, "id": rid})
    return rid


_TIMEOUT_OK: set[tuple[str, int]] = set()


def ensure_wp_timeout(mbs: Mbs) -> None:
    """Keep the dispatch repo's Woodpecker pipeline timeout at least the T2 job timeout.

    Roadrunner onboards every repo at 45 min; a T2 run past it is killed mid-run (step error "Canceled"), which
    is what killed cicd #102 at 2699 s. Checked once per process; failures are logged, never block a dispatch.
    """
    repo = mbs.settings.mbs_woodpecker_repo
    want = -(-int(mbs.settings.mbs_job_timeout_s) // 60)
    if (repo, want) in _TIMEOUT_OK or not hasattr(mbs.wp, "lookup") or not hasattr(mbs.wp, "patch_repo"):
        return
    try:
        wrepo = mbs.wp.lookup(repo) or {}
        have = int(wrepo.get("timeout") or 0)
        # A push never cancels a manual T2 (Woodpecker cancels only same-event pipelines); logged for the record.
        log.info(
            "mbs_wp_repo_settings",
            repo=repo,
            timeout=have,
            cancel_previous=wrepo.get("cancel_previous_pipeline_events"),
        )
        if wrepo.get("id") and have < want:
            mbs.wp.patch_repo(int(wrepo["id"]), {"timeout": want})
            mbs.store.event("cicd", "wp_timeout_raised", repo=repo, detail={"before": have, "after": want})
            log.info("mbs_wp_timeout_raised", repo=repo, before=have, after=want)
        _TIMEOUT_OK.add((repo, want))
    except Exception as e:  # noqa: BLE001
        log.warning("mbs_wp_timeout_check_failed", repo=repo, error=str(e)[:200])


# ------------------------------------------------------------------ dispatch
def dispatch(mbs: Mbs, sub: dict, *, retry: bool = False) -> str | None:
    from app.mbs.api_t0t1 import finish_reject

    if mbs.wp is None or mbs.s3 is None or mbs.gh is None:
        finish_reject(
            mbs, sub, "T2", "t2_error", "T2 is not configured on this server (Woodpecker/S3/GitHub)", state="error"
        )
        return None
    attempt = len(mbs.store.jobs_for(sub["id"])) + 1
    job_id = str(uuid.uuid4())
    secret = job_secret(mbs, job_id)
    try:
        key = S3.src_key(sub["repo"], sub["tree"])
        if mbs.s3.head(key) is None:
            mbs.s3.put(key, mbs.gh.tarball(sub["repo"], sub["head"]), "application/gzip")
    except Exception as e:  # noqa: BLE001
        finish_reject(mbs, sub, "T2", "t2_error", f"could not stage the head tarball: {e}"[:300], state="error")
        return None
    if not mbs.store.sub_update(sub["id"], expect=("needs_blobs", "verifying"), state="verifying"):
        return None
    mbs.store.job_insert(
        {
            "id": job_id,
            "submission_id": sub["id"],
            "secret_sha256": hashlib.sha256(secret.encode()).hexdigest(),
            "state": "dispatched",
            "attempt": attempt,
        }
    )
    ensure_wp_timeout(mbs)
    try:
        number = mbs.wp.create_pipeline(
            _wp_repo_id(mbs), mbs.settings.mbs_woodpecker_branch, {"MBS_JOB": f"mbsjob_{job_id}_{secret}"}
        )
    except WoodpeckerError as e:
        mbs.store.job_update(job_id, state="failed", finished_at=_now(), result={"error": str(e)[:300]})
        finish_reject(mbs, sub, "T2", "t2_error", f"Woodpecker refused the T2 pipeline: {e}"[:300], state="error")
        return job_id
    if number is None:
        mbs.store.job_update(job_id, state="failed", finished_at=_now())
        finish_reject(
            mbs,
            sub,
            "T2",
            "dispatch_filtered",
            "Woodpecker filtered the mbs-verify pipeline (.woodpecker/mbs-verify.yaml missing on cicd main?)",
            state="error",
        )
        return job_id
    mbs.store.job_update(job_id, wp_number=int(number))
    meta = dict(sub.get("meta") or {})
    meta["wp_number"] = int(number)
    mbs.store.sub_update(sub["id"], meta=meta)
    mbs.store.event(
        "cicd",
        "dispatch",
        repo=sub["repo"],
        sub_id=sub["id"],
        detail={"job": job_id, "attempt": attempt, "wp_number": number},
    )
    if not retry:
        _status(mbs, sub, "pending", f"MBS: verifying {sub['frontier']} frontier nodes")
    return job_id


# ------------------------------------------------------------------ plan (GET /jobs/{id}/plan)
# per-node blob URL references above which the plan hoists URLs into shared["blobs"]
PLAN_INLINE_BLOB_REFS = 6000


def plan(mbs: Mbs, job_id: str, pyz_url: str, pyz_sha: str | None) -> dict:
    from app.mbs.api_t0t1 import TREES, load_frontier

    job = mbs.store.job_get(job_id)
    if job is None:
        raise err(404, "not_found", "no such job")
    sub = mbs.store.sub_get(job["submission_id"])
    template = (sub.get("meta") or {}).get("template") or {}
    frontier = load_frontier(mbs, sub["id"])
    hit_keys = [r["key"] for r in mbs.store.subnodes_get(sub["id"]) if r["st"] == "hit"]
    all_nodes = [b for b, _ in mbs.store.nodes_get(hit_keys).values()] + frontier
    runs = {n["out_dir"]: n for n in all_nodes if n.get("kind") == "build-run"}
    crates = []
    upstream: dict[str, Any] = {}
    try:
        tree = TREES.get(mbs, sub["repo"], sub["tree"], None)
        lock = D.workspace_info(tree, template)["lock"]
        crates = [
            {"name": n, "version": v, "checksum": ck, "url": f"https://static.crates.io/crates/{n}/{n}-{v}.crate"}
            for (n, v), ck in sorted(lock.items())
            if ck
        ]
        # the source files of every crate a node links against (rustc re-reads them; see execnode.source_sets)
        upstream = EX.source_sets(all_nodes, tree.blob_id, template.get("workspace", ""))
    except Exception as e:  # noqa: BLE001 - node-exec falls back to static.crates.io by name/version
        log.warning("plan_crates_unavailable", job=job_id, error=str(e)[:200])
    shared = {
        "v": "mbs/1",
        "job": job_id,
        # ci-dagger echoes shared["submission"] in the MAC'd result; finalize() checks it against this submission
        "submission": sub["id"],
        "template": template,
        "source": {"url": mbs.s3.presign("GET", S3.src_key(sub["repo"], sub["tree"]), 7200), "tree": sub["tree"]},
        "crates": crates,
        "upstream": upstream,
        "timeout_s": int(mbs.settings.mbs_node_timeout_s),
    }
    per_node = []
    urls: dict[str, str] = {}
    for n in sorted(frontier, key=lambda x: x["key"]):
        wanted = list(
            dict.fromkeys(
                D.node_blobs(n) + D.input_blobs(n, runs) + EX.upstream_blobs(n, upstream) + D.tool_blobs(n, template)
            )
        )
        for b in wanted:
            if b not in urls:
                urls[b] = mbs.s3.presign("GET", S3.cas_key(b), 7200)
        per_node.append((n, wanted))
    # A big frontier (a first submission: ~1.2k nodes, ~26k blob references) would repeat a presigned URL per
    # node per input blob and overflow the runner's 32 MiB plan limit. Then every URL goes once into
    # shared["blobs"], which the runner merges into each node.json (node-exec fetches only what it reads).
    hoist = sum(len(w) for _, w in per_node) > PLAN_INLINE_BLOB_REFS
    if hoist:
        shared["blobs"] = urls
    entries = []
    by_key = {n["key"]: n for n in all_nodes}
    for n, wanted in per_node:
        rr = EX.runs_for(n, all_nodes)
        e: dict[str, Any] = {"node": n, "runs": rr}
        if not hoist:
            e["blobs"] = {b: urls[b] for b in wanted}
        if n.get("kind") == "plan":
            e["plan_index"] = EX.plan_index(all_nodes)
            e["jobs"] = 8
        if n.get("kind") == "test":
            # node-exec runs the tests and judges them against this listing (it checks the hash); ci-dagger reads
            # `services` (postgres: a throwaway role on the engine VM's native server for this node only) and the
            # node's wall budget from the merged node.json
            run = TN.run_of(template, n) or {}
            tl_key = next((i["key"] for i in n.get("inputs", []) if i.get("t") == "testlist"), None)
            tl = by_key.get(tl_key)
            if tl is not None:
                e["testlist"] = TN.testlist_body(tl)
            if run:
                e["services"] = TN.norm_run(template, run)["services"]
                e["timeout_s"] = max(int(mbs.settings.mbs_node_timeout_s), TN.node_budget_s(template, run))
        entries.append(e)
    return {
        "submission": sub["id"],
        "shared": shared,
        "nodes": entries,
        "executor": {"url": pyz_url, "sha256": pyz_sha},
        "image": template.get("image"),
        "parallel": t2_parallel(mbs, sub["id"], job_id),
        "mem_percent": int(mbs.settings.mbs_t2_mem_percent),
    }


# ------------------------------------------------------------------ result → verdict
def finalize(mbs: Mbs, job: dict, result: dict | None, *, killed: str | None = None) -> str:
    """Apply one job's outcome. Returns the submission's new state.

    ``killed``: the Woodpecker status when the pipeline was killed/canceled. Without a valid result that is
    infrastructure, retried up to MAX_KILLED_RETRIES times on its own budget (the one retry for a missing or
    garbled result is separate).
    """
    from app.mbs.api_t0t1 import finish_reject, load_frontier

    sub = mbs.store.sub_get(job["submission_id"])
    frontier = load_frontier(mbs, sub["id"]) if sub else []
    want = {n["key"]: n for n in frontier}
    valid = (
        result is not None
        and str(result.get("job")) == str(job["id"])
        and str(result.get("submission", sub["id"] if sub else "")) == (sub or {}).get("id")
        and isinstance(result.get("nodes"), list)
        and {x.get("key") for x in result["nodes"] if isinstance(x, dict)} == set(want)
    )
    if not valid:
        infra = killed is not None and result is None
        if infra:
            failure = {"error": f"the T2 pipeline was {killed}", "infra": "killed", "wp_status": killed}
        else:
            failure = {"error": "missing or garbled result"} if result is None else result
        mbs.store.job_update(job["id"], state="failed", finished_at=_now(), result=failure)
        if sub is None or sub["state"] != "verifying":
            return sub["state"] if sub else "error"
        jobs = mbs.store.jobs_for(sub["id"])
        if infra:
            kills = sum(1 for j in jobs if _was_killed(j))
            if kills <= MAX_KILLED_RETRIES:
                mbs.store.event(
                    "cicd",
                    "t2_killed_retry",
                    repo=sub["repo"],
                    sub_id=sub["id"],
                    detail={"job": str(job["id"]), "wp_number": job.get("wp_number"), "kills": kills},
                )
                dispatch(mbs, sub, retry=True)
                return "verifying"
            finish_reject(
                mbs,
                sub,
                "T2",
                "t2_error",
                f"the T2 pipeline was killed {kills} times (Roadrunner infrastructure: an engine VM out of memory "
                "or a lost agent lease); resubmit later",
                state="error",
            )
            return "error"
        if sum(1 for j in jobs if j["state"] == "failed" and not _was_killed(j)) < 2:
            dispatch(mbs, sub, retry=True)
            return "verifying"
        finish_reject(
            mbs, sub, "T2", "t2_error", "the T2 verifier returned no valid result (after one retry)", state="error"
        )
        return "error"
    mbs.store.job_update(job["id"], state="done", finished_at=_now(), result=result)
    lines = {x["key"]: x for x in result["nodes"]}
    updates = {}
    bad = None
    for k, n in sorted(want.items(), key=lambda kv: -(float(lines[kv[0]].get("secs") or 0))):
        x = lines[k]
        ok = bool(x.get("ok")) and x.get("output") == n["output"]
        updates[k] = (
            "ok" if ok else ("error" if x.get("err") not in (None, "t2_mismatch") else "mismatch"),
            float(x.get("secs") or 0),
        )
        if not ok and bad is None:
            bad = (n, x)
    mbs.store.subnodes_update(sub["id"], updates)
    wall = float(result.get("wall_s") or 0) * 1000
    ssum = float(result.get("sum_s") or sum(float(x.get("secs") or 0) for x in result["nodes"])) * 1000
    mbs.store.sub_update(sub["id"], t2_wall_ms=round(wall, 1), t2_sum_ms=round(ssum, 1))
    sub = mbs.store.sub_get(sub["id"])
    if sub["state"] != "verifying":
        if bad is None and sub["state"] == "superseded":
            accept(mbs, sub, frontier, result, post=False)  # still verified facts for the ledger
        return sub["state"]
    if bad is not None:
        n, x = bad
        code = x.get("err") or "t2_mismatch"
        if code not in ("t2_mismatch", "toolchain_drift", "blob_hash", "blobs_missing", "inputs", "t2_error"):
            code = "t2_error"
        msg = f"{D.node_name(n)} did not reproduce" if code == "t2_mismatch" else f"{D.node_name(n)}: {code}"
        tail = x.get("tail_b64")
        if tail:
            try:
                msg += " | " + base64.b64decode(tail).decode("utf-8", "replace")[-600:]
            except ValueError:
                pass
        finish_reject(mbs, sub, "T2", code, msg)
        return "rejected"
    accept(mbs, sub, frontier, result)
    return mbs.store.sub_get(sub["id"])["state"]


def accept(mbs: Mbs, sub: dict, frontier: list[dict], result: dict, *, post: bool = True) -> None:
    from app.mbs.api_t0t1 import finish_reject

    items = [{"key": n["key"], "out": n["output"], "kind": n["kind"], "name": D.node_name(n)} for n in frontier]
    blobs = list((sub.get("meta") or {}).get("blobs_needed") or [])
    rel = sub.get("release")
    now = _now()

    def extra(tx) -> None:
        mbs.store.nodes_put([(n["key"], n, n["output"]) for n in frontier], tx=tx)
        mbs.store.objects_verify(blobs, tx=tx)
        if rel:
            mbs.store.artifact_put(
                {
                    "repo": sub["repo"],
                    "tree": sub["tree"],
                    "kind": "release",
                    "sha256": rel["sha256"],
                    "size": int(rel["size"]),
                    "path": rel["path"],
                    "template_blob": sub["template_blob"],
                    "submission_id": sub["id"],
                },
                tx=tx,
            )

    try:
        out = mbs.ledger.append(items, repo=sub["repo"], submission_id=sub["id"], tx_extra=extra)
    except LedgerConflict as e:
        finish_reject(mbs, sub, "T1", "ledger_conflict", str(e))
        return
    if not post:
        return
    ok = mbs.store.sub_update(
        sub["id"],
        expect=("needs_frontier", "needs_blobs", "verifying"),
        state="accepted",
        finished_at=now,
        sth_size=out["size"],
        sth_root=out["root"],
    )
    if not ok:
        return
    mbs.store.event(
        "cicd", "accept", repo=sub["repo"], sub_id=sub["id"], detail={"appended": out["appended"], "size": out["size"]}
    )
    secs = f" · {round(float(result.get('wall_s') or 0))} s" if result else ""
    desc = f"MBS ✓ {sub['nodes']} nodes · {sub['hits']} ledger · {len(frontier)} re-run{secs}"
    _status(mbs, sub, "success", status_description(desc, (sub.get("meta") or {}).get("tests")))


def status_description(desc: str, tests: dict | None) -> str:
    """The accepted ``mbs/verify`` description, with the test count when the template has tests and how cicd knows
    they pass: `re-run` (T2 reproduced every test node), `(ledger)` (every test node was a ledger hit) or
    `(N re-run)` when only some were; always within GitHub's 140-character limit."""
    if not tests:
        return desc[:140]
    t = f" · tests {tests.get('passed')}/{tests.get('expected')}"
    runs = tests.get("runs") or []
    rerun = sum(int(r.get("expected") or 0) for r in runs if r.get("test_proof") == "t2")
    if runs and all(r.get("test_proof") == "t2" for r in runs):
        how = " re-run"
    elif runs and all(r.get("test_proof") == "ledger" for r in runs):
        how = " (ledger)"
    else:
        how = f" ({rerun} re-run)" if runs else ""
    for cand in (desc + t + how, desc + t):
        if len(cand) <= 140:
            return cand
    return (desc + t)[:140]


# ------------------------------------------------------------------ poller tick
def poll_once(mbs: Mbs) -> dict:
    """One pass over active jobs (the caller holds the ``t2-poller`` lease)."""
    stats = {"jobs": 0, "finished": 0}
    if mbs.wp is None:
        return stats
    timeout_s = float(mbs.settings.mbs_job_timeout_s)
    for job in mbs.store.jobs_active():
        stats["jobs"] += 1
        created = job["created_at"] if job["created_at"].tzinfo else job["created_at"].replace(tzinfo=UTC)
        if job.get("wp_number") is None:
            if (_now() - created).total_seconds() > 300:
                finalize(mbs, job, None)
                stats["finished"] += 1
            continue
        try:
            rid = _wp_repo_id(mbs)
            p = mbs.wp.pipeline(rid, int(job["wp_number"]))
        except WoodpeckerError as e:
            log.warning("poll_pipeline_failed", job=job["id"], error=str(e)[:200])
            continue
        status = str(p.get("status") or "")
        if status not in DONE_STATES:
            if job["state"] == "dispatched" and status == "running":
                mbs.store.job_update(job["id"], expect=("dispatched",), state="running")
            if (_now() - created).total_seconds() > timeout_s:
                finalize(mbs, job, None)
                stats["finished"] += 1
            continue
        result = None
        size = 0
        step = _find_step(p)
        if step is not None:
            try:
                lines = mbs.wp.step_logs(rid, int(job["wp_number"]), step)
                size = sum(len(x) for x in lines)
                result = decode_result(job_secret(mbs, job["id"]), job["id"], lines)
            except WoodpeckerError as e:
                log.warning("poll_logs_failed", job=job["id"], error=str(e)[:200])
                if (_now() - created).total_seconds() <= timeout_s:
                    continue  # a slow or busy Woodpecker is not a verdict: read the log again on the next pass
        if result is None and _log_settling(str(job["id"]), p, size):
            log.info("poll_result_settling", job=job["id"], wp_number=job["wp_number"], log_bytes=size)
            continue  # the log tail may not be flushed yet: read it again on the next pass
        _SETTLE.pop(str(job["id"]), None)
        finalize(mbs, job, result, killed=status if status in KILLED_STATES else None)
        stats["finished"] += 1
    return stats


def _log_settling(job_id: str, p: dict, size: int) -> bool:
    """True while a finished pipeline's log may still be gaining its result line (see RESULT_SETTLE_S)."""
    now = _now()
    seen, last = _SETTLE.get(job_id, (now, -1))
    _SETTLE[job_id] = (seen, size)
    try:
        fin = float(p.get("finished") or 0)
    except (TypeError, ValueError):
        fin = 0.0
    ended = datetime.fromtimestamp(fin, UTC) if fin > 0 else seen
    age = (now - ended).total_seconds()
    if age >= RESULT_SETTLE_MAX_S or (now - seen).total_seconds() >= RESULT_SETTLE_MAX_S:
        return False  # bounded by this poller's own clock too (a skewed Woodpecker clock cannot stall it)
    return age < RESULT_SETTLE_S or (last >= 0 and size > last)


def _find_step(p: dict) -> int | None:
    for wf in p.get("workflows") or []:
        for st in wf.get("children") or []:
            if st.get("name") == STEP_NAME and st.get("id") is not None:
                return int(st["id"])
    return None
