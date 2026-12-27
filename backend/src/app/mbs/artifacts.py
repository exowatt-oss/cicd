"""Unauthenticated, content-addressed release artifacts for deploys (MBS, Merkle Build Service; CONTRACT §13).

Served only for an **accepted** submission whose ``token.tree`` equals the requested tree, in a repo that is enabled
with ``artifact_deploy``; the stored ``template_blob`` must equal the requested tree's ``.mbs/pipeline.json`` blob (a PR
that edited its own template never yields a deployable artifact).
"""

from __future__ import annotations

import gzip
import hashlib

from fastapi import HTTPException

from app.mbs import s3 as S3
from app.mbs import schemas as S
from app.mbs.service import Mbs, iso


def _nf(reason: str) -> HTTPException:
    return HTTPException(404, {"error": "not_found", "message": reason, "reason": reason})


def release(mbs: Mbs, repo: str, tree: str) -> S.ArtifactOut:
    r = mbs.store.repo(repo)
    if r is None or not r["enabled"] or not r["artifact_deploy"]:
        raise _nf(f"{repo} does not serve MBS artifacts (artifact_deploy off)")
    a = mbs.store.artifact_get(r["repo"], tree.lower())
    if a is None:
        raise _nf(f"no MBS-verified release for tree {tree[:12]}")
    sub = mbs.store.sub_get(a["submission_id"])
    if sub is None or sub["state"] != "accepted" or sub["tree"] != a["tree"]:
        raise _nf("the recording submission is not accepted")
    if mbs.gh is not None and not mbs.demo:
        got = mbs.gh.file_at(r["repo"], sub["head"], ".mbs/pipeline.json")
        if got is None or got[0] != a["template_blob"]:
            raise _nf("this tree's .mbs/pipeline.json is not the template the artifact was verified under")
    return S.ArtifactOut(
        sha256=a["sha256"],
        size=int(a["size"]),
        submission=a["submission_id"],
        head=sub["head"],
        verified_at=iso(sub.get("finished_at") or a.get("created_at")),
        url=f"/api/mbs/v1/artifacts/blob/{a['sha256']}",
    )


def blob(mbs: Mbs, sha: str) -> bytes:
    rows = mbs.store.artifacts_by_sha(sha.lower())
    ok = False
    for a in rows:
        r = mbs.store.repo(a["repo"])
        sub = mbs.store.sub_get(a["submission_id"])
        if r and r["enabled"] and r["artifact_deploy"] and sub and sub["state"] == "accepted":
            ok = True
            break
    if not ok:
        raise _nf(f"{sha[:12]} is not a served MBS artifact")
    if mbs.s3 is None:
        raise _nf("object storage is not configured")
    body = mbs.s3.get(S3.cas_key(sha.lower()))
    if body is None:
        raise _nf(f"artifact {sha[:12]} is not in storage")
    try:
        raw = gzip.decompress(body)
    except (OSError, EOFError):
        raw = body
    if hashlib.sha256(raw).hexdigest() != sha.lower():
        raise HTTPException(500, {"error": "blob_hash", "message": "stored artifact does not hash to its name"})
    return raw
