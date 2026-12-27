"""MBS (Merkle Build Service) API, ``/api/mbs/v1`` (CONTRACT §7, §21.3; CONTRACT-CHANGES C3, C4, C6, C7).

Auth (``app.mbs.auth``): GitHub token (CLI/agents), platform SSO (browser) or an ``mbsjob_`` bearer (T2 job);
artifact endpoints need none (``auth.allow_paths_unauthenticated``). Errors: ``{"detail":{"error","message"}}``.
"""

from __future__ import annotations

import threading
import time
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from mbs import PROTOCOL, __version__
from mbs import dagutil as D
from pydantic import BaseModel, Field

from app.config import get_settings
from app.mbs import api_t0t1, artifacts, keys, progress, pyz, savings, skillprompt, t2, tools
from app.mbs import schemas as S
from app.mbs.auth import MbsActor, require_admin, require_person, resolve_actor
from app.mbs.service import Mbs, err

router = APIRouter(prefix="/mbs/v1", tags=["mbs"])
_build_lock = threading.Lock()


def get_mbs(request: Request) -> Mbs:
    mbs = getattr(request.app.state, "mbs", None)
    if mbs is None:
        with _build_lock:
            mbs = getattr(request.app.state, "mbs", None)
            if mbs is None:
                from app.mbs.wiring import build_mbs

                mbs = build_mbs(get_settings())
                request.app.state.mbs = mbs
    return mbs


MbsDep = Annotated[Mbs, Depends(get_mbs)]


def get_actor(request: Request, mbs: MbsDep) -> MbsActor:
    a = resolve_actor(request, mbs)
    if a.via == "github":
        progress.record_client(mbs, a.login, a.token, request.headers.get("user-agent"))
    return a


ActorDep = Annotated[MbsActor, Depends(get_actor)]


def person(a: ActorDep) -> MbsActor:
    require_person(a)
    return a


PersonDep = Annotated[MbsActor, Depends(person)]


# ------------------------------------------------------------------ meta
@router.get("/version", response_model=S.VersionOut)
def version(mbs: MbsDep) -> S.VersionOut:
    """Public (the CLI's client_outdated gate and `mbs doctor` call it without a token): versions + digests only."""
    got = pyz.get(mbs.settings)
    try:
        tooling = D.tooling_digest()
    except Exception:  # noqa: BLE001 - mbs sources missing on this host
        tooling = ""
    return S.VersionOut(
        version=__version__,
        protocol=PROTOCOL,
        tooling_digest=tooling,
        pyz_sha256=got[1] if got else None,
        log_pubkey=mbs.ledger.signer.pubkey,
    )


@router.get("/me/mbs", response_model=S.MeOut)
def me(a: PersonDep, mbs: MbsDep) -> S.MeOut:
    login, _how = progress.linked_login(mbs, a)
    return S.MeOut(admin=a.admin, email=a.email or a.id, login=login)


@router.get("/me/setup", response_model=S.SetupOut)
def me_setup(
    a: PersonDep, mbs: MbsDep, login: str | None = Query(default=None, pattern=r"^@?[A-Za-z0-9-]{1,39}$")
) -> S.SetupOut:
    """The "Get started" checklist (CONTRACT-CHANGES C8). `mbs setup` calls it too, which records the CLI."""
    return progress.setup(mbs, a, login)


@router.get("/cli/mbs.pyz", responses={200: {"content": {"application/zip": {}}}})
def cli_pyz(mbs: MbsDep, _a: ActorDep) -> Response:
    got = pyz.get(mbs.settings)
    if got is None:
        raise err(503, "cli_unavailable", "the mbs CLI sources are not deployed with this server")
    return Response(
        got[0],
        media_type="application/zip",
        headers={"X-MBS-SHA256": got[1], "Content-Disposition": 'attachment; filename="mbs.pyz"'},
    )


@router.get("/cli/mbs-exec.py", response_class=PlainTextResponse)
def cli_exec(mbs: MbsDep, _a: ActorDep) -> Response:
    """The T2 node executor in text form (``mbs.pyz`` base64-embedded); the T2 plan's ``executor``."""
    got = pyz.exec_text(mbs.settings)
    if got is None:
        raise err(503, "cli_unavailable", "the mbs CLI sources are not deployed with this server")
    return Response(got[0], media_type="text/x-python", headers={"X-MBS-SHA256": got[1]})


@router.get("/cli/install.sh", response_class=PlainTextResponse)
def cli_install(mbs: MbsDep, _a: PersonDep) -> PlainTextResponse:
    return PlainTextResponse(pyz.install_sh(mbs.public_url), media_type="text/x-shellscript")


@router.get("/skill", response_model=S.SkillOut)
def skill(mbs: MbsDep, _a: PersonDep) -> S.SkillOut:
    md = skillprompt.skill_md(mbs.settings)
    return S.SkillOut(
        skill_md=md,
        setup_prompt=skillprompt.setup_prompt(md, skillprompt.install_cmd(mbs.public_url)),
        install_cmd=skillprompt.install_cmd(mbs.public_url),
    )


# ------------------------------------------------------------------ submissions
@router.post("/submissions", response_model=S.SubmitOut, status_code=201)
def submit(body: S.SubmitIn, mbs: MbsDep, a: PersonDep, response: Response) -> S.SubmitOut:
    code, out = api_t0t1.submit(mbs, a, body)
    response.status_code = code
    return out


@router.put(
    "/submissions/{sub_id}/frontier",
    response_model=S.FrontierOut,
    openapi_extra={
        "requestBody": {
            "content": {"application/gzip": {"schema": {"type": "string", "format": "binary"}}},
            "required": True,
        }
    },
)
async def put_frontier(sub_id: str, request: Request, mbs: MbsDep, a: PersonDep) -> S.FrontierOut:
    from starlette.concurrency import run_in_threadpool

    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > api_t0t1.MAX_FRONTIER_BYTES:
            raise err(413, "output_payload", "frontier bundle too large")
    return await run_in_threadpool(api_t0t1.frontier, mbs, a, sub_id, bytes(body))


class MultipartIn(BaseModel):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(gt=0, le=64 << 30)


@router.post("/submissions/{sub_id}/blobs/multipart", response_model=S.MissingBlob)
def blobs_multipart(sub_id: str, body: MultipartIn, mbs: MbsDep, a: PersonDep) -> S.MissingBlob:
    return api_t0t1.multipart_start(mbs, a, sub_id, body.sha256, body.size)


@router.post("/submissions/{sub_id}/blobs/complete", response_model=S.BlobsCompleteOut)
def blobs_complete(sub_id: str, body: S.BlobsCompleteIn, mbs: MbsDep, a: PersonDep) -> S.BlobsCompleteOut:
    return api_t0t1.blobs_complete(mbs, a, sub_id, body)


@router.post("/submissions/{sub_id}/seal", response_model=S.SealOut)
def seal(sub_id: str, mbs: MbsDep, a: PersonDep) -> S.SealOut:
    return api_t0t1.seal(mbs, a, sub_id)


@router.get("/submissions", response_model=list[S.SubmissionSummary])
def list_submissions(
    mbs: MbsDep,
    _a: PersonDep,
    repo: str | None = None,
    pr: int | None = None,
    head: str | None = Query(default=None, pattern=r"^[0-9a-fA-F]{4,40}$"),
    state: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    before: str | None = None,
    signer: str | None = Query(default=None, pattern=r"^[A-Za-z0-9-]{1,39}$"),
) -> list[S.SubmissionSummary]:
    return mbs.list_subs(repo=repo, pr=pr, head=head, state=state, limit=limit, before=before, signer=signer)


@router.get("/submissions/{sub_id}", response_model=S.SubmissionDetail)
def get_submission(sub_id: str, mbs: MbsDep, _a: PersonDep) -> S.SubmissionDetail:
    return mbs.detail(mbs.get_sub(sub_id))


@router.get("/submissions/{sub_id}/progress", response_model=S.ProgressOut)
def submission_progress(sub_id: str, mbs: MbsDep, _a: PersonDep) -> S.ProgressOut:
    """Where the submission is right now (CONTRACT-CHANGES C8): cheap enough to poll every 2 s."""
    return progress.progress(mbs, mbs.get_sub(sub_id))


@router.get("/submissions/{sub_id}/nodes", response_model=S.NodesOut)
def submission_nodes(sub_id: str, mbs: MbsDep, _a: PersonDep) -> S.NodesOut:
    return mbs.nodes(sub_id)


@router.get("/submissions/{sub_id}/savings", response_model=S.SavingsOut)
def submission_savings(sub_id: str, mbs: MbsDep, _a: PersonDep) -> S.SavingsOut:
    """Time saved, from Roadrunner's recorded durations (CONTRACT-CHANGES C9): the How it works walkthrough."""
    return savings.for_submission(mbs, mbs.get_sub(sub_id), settings=get_settings())


# ------------------------------------------------------------------ T2 job
@router.get("/jobs/{job_id}/plan")
def job_plan(job_id: str, mbs: MbsDep, a: ActorDep) -> dict:
    if a.via != "job" or (a.job or "").lower() != job_id.lower():
        raise err(403, "forbidden", "the plan is readable only with this job's token")
    got = pyz.exec_text(mbs.settings)
    return t2.plan(mbs, job_id, f"{mbs.public_url}/api/mbs/v1/cli/mbs-exec.py", got[1] if got else None)


# ------------------------------------------------------------------ blob proxy (presign fallback)
@router.put("/blobs/{sha256}", status_code=204)
async def blob_put(sha256: str, request: Request, mbs: MbsDep, a: PersonDep) -> Response:
    from starlette.concurrency import run_in_threadpool

    if len(sha256) != 64:
        raise err(400, "bad_request", "sha256 must be 64 hex")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > (1 << 30):
            raise err(413, "bad_request", "blob too large for the proxy")
    await run_in_threadpool(api_t0t1.blob_put, mbs, a, sha256.lower(), bytes(body))
    return Response(status_code=204)


@router.get("/blobs/{sha256}")
def blob_get(sha256: str, mbs: MbsDep, a: ActorDep) -> Response:
    return Response(api_t0t1.blob_get(mbs, a, sha256.lower()), media_type="application/gzip")


# ------------------------------------------------------------------ ledger
@router.get("/log", response_model=S.SthOut)
def log_sth(mbs: MbsDep, _a: ActorDep) -> S.SthOut:
    return mbs.sth()


@router.get("/log/heads", response_model=list[S.HeadOut])
def log_heads(
    mbs: MbsDep,
    _a: ActorDep,
    limit: int = Query(default=50, ge=1, le=500),
    before: int | None = Query(default=None, ge=0),
) -> list[S.HeadOut]:
    return mbs.heads(limit=limit, before=before)


@router.get("/log/proof", response_model=S.ProofOut)
def log_proof(
    mbs: MbsDep,
    _a: ActorDep,
    keys_: str = Query(alias="keys", max_length=200_000),
    size: int | None = Query(default=None, ge=1),
) -> S.ProofOut:
    ks = [k.strip().lower() for k in keys_.split(",") if k.strip()]
    if not ks or len(ks) > 3000:
        raise err(400, "bad_request", "keys: 1..3000 comma-separated node keys")
    return mbs.proof(ks, size)


@router.get("/log/consistency", response_model=S.ConsistencyOut)
def log_consistency(mbs: MbsDep, _a: ActorDep, first: int = Query(ge=0), second: int = Query(ge=0)) -> S.ConsistencyOut:
    return mbs.consistency(first, second)


@router.get("/log/leaves", response_model=list[S.LeafOut])
def log_leaves(
    mbs: MbsDep, _a: ActorDep, start: int = Query(default=0, ge=0), limit: int = Query(default=100, ge=1, le=1000)
) -> list[S.LeafOut]:
    return mbs.leaves(start, limit)


@router.get("/nodes/{key}", response_model=S.NodeOut)
def node(key: str, mbs: MbsDep, _a: ActorDep) -> S.NodeOut:
    return mbs.node(key)


# ------------------------------------------------------------------ repos / overview
_tpl_cache: dict[str, tuple[float, bool | None]] = {}


def _has_template(mbs: Mbs):
    def f(r: dict) -> bool | None:
        if mbs.demo:
            return bool(r["enabled"])
        if mbs.gh is None or not mbs.gh.can_post_status:
            return None
        hit = _tpl_cache.get(r["repo"])
        if hit and hit[0] > time.monotonic():
            return hit[1]
        try:
            tip = mbs.gh.branch_head(r["repo"], r["base_branch"])
            v: bool | None = bool(tip and mbs.gh.file_at(r["repo"], tip, api_t0t1.TEMPLATE_PATH))
        except Exception:  # noqa: BLE001
            v = None
        _tpl_cache[r["repo"]] = (time.monotonic() + 60, v)
        return v

    return f


@router.get("/repos", response_model=list[S.RepoOut])
def repos(mbs: MbsDep, _a: PersonDep) -> list[S.RepoOut]:
    return mbs.repos(_has_template(mbs))


@router.put("/repos/{owner}/{name}", response_model=S.RepoOut)
def put_repo(owner: str, name: str, body: S.RepoIn, mbs: MbsDep, a: PersonDep) -> S.RepoOut:
    require_admin(a)
    repo = f"{owner}/{name}"
    orgs = {o.strip().lower() for o in mbs.settings.rr_api_orgs.split(",") if o.strip()}
    if owner.lower() not in orgs:
        raise err(400, "bad_request", f"MBS serves repos in {', '.join(sorted(orgs))}")
    mbs.store.put_repo(repo, body.enabled, body.base_branch, body.artifact_deploy, a.id)
    _tpl_cache.pop(repo, None)
    return next(r for r in mbs.repos(_has_template(mbs)) if r.repo.lower() == repo.lower())


@router.get("/overview", response_model=S.OverviewOut)
def overview(mbs: MbsDep, _a: PersonDep) -> S.OverviewOut:
    return mbs.overview()


# ------------------------------------------------------------------ demo / try
@router.post("/demo/verify", response_model=S.SubmissionDetail)
def demo_verify(mbs: MbsDep, _a: PersonDep, body: S.DemoIn = Body(default_factory=S.DemoIn)) -> S.SubmissionDetail:
    from app.mbs import sample

    return sample.demo_verify(body.tamper)


@router.post("/try/token", response_model=S.TryOut)
def try_token(body: S.TryIn, mbs: MbsDep, a: PersonDep) -> S.TryOut:
    from app.mbs import sample

    return sample.try_token(mbs, a, body.token_json, body.sig)


# ------------------------------------------------------------------ signing keys (DECISIONS-ORCH B1)
@router.post("/keys", response_model=S.KeyOut, status_code=201)
def keys_register(body: S.KeyIn, mbs: MbsDep, a: PersonDep, response: Response) -> S.KeyOut:
    out, created = keys.register(mbs, a, body)
    response.status_code = 201 if created else 200
    return out


@router.get("/keys", response_model=S.KeysOut)
def keys_list(
    mbs: MbsDep, a: PersonDep, login: str | None = Query(default=None, pattern=r"^[A-Za-z0-9-]{1,39}$")
) -> S.KeysOut:
    return keys.listing(mbs, a, login)


@router.delete("/keys/{key_id}", status_code=204, responses={403: {}, 404: {}})
def keys_revoke(key_id: str, mbs: MbsDep, a: PersonDep) -> Response:
    row = keys.revoke(mbs, a, key_id)
    if row is None:
        msg = "only the key's owner (same GitHub login or e-mail) or a cicd admin can revoke it"
        # both the orchestrator's bare shape and the §7 envelope (CONTRACT-CHANGES C7)
        return JSONResponse(
            status_code=403,
            content={"error": "forbidden", "message": msg, "detail": {"error": "forbidden", "message": msg}},
        )
    return Response(status_code=204)


# ------------------------------------------------------------------ artifacts (no auth; allow-listed)
artifacts_router = APIRouter(prefix="/mbs/v1/artifacts", tags=["mbs-artifacts"])


@artifacts_router.get("/{owner}/{name}/tree/{tree}/release", response_model=S.ArtifactOut)
def artifact_release(owner: str, name: str, tree: str, mbs: MbsDep) -> S.ArtifactOut:
    if len(tree) != 40:
        raise err(400, "bad_request", "tree must be a 40-hex git tree id")
    return artifacts.release(mbs, f"{owner}/{name}", tree)


@artifacts_router.get("/blob/{sha256}", responses={200: {"content": {"application/octet-stream": {}}}})
def artifact_blob(sha256: str, mbs: MbsDep) -> Response:
    try:
        raw = artifacts.blob(mbs, sha256)
    except HTTPException as e:
        # not a release artifact: a pinned tool archive (e.g. the template's Verus zip) is a 307 to its CAS copy
        loc = tools.url(mbs, sha256) if e.status_code == 404 else None
        if loc is None:
            raise
        return RedirectResponse(loc, status_code=307, headers={"X-MBS-SHA256": sha256.lower()})
    return Response(raw, media_type="application/octet-stream", headers={"X-MBS-SHA256": sha256.lower()})
