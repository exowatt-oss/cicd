"""Wire shapes of the MBS (Merkle Build Service) API (CONTRACT §7, §21.3; CONTRACT-CHANGES C3).

``frontend/src/api/mbs.ts`` mirrors these exactly. Never pass upstream (GitHub/Woodpecker) JSON through.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer

State = Literal["needs_frontier", "needs_blobs", "verifying", "accepted", "rejected", "error", "superseded"]
NodeSt = Literal["hit", "frontier", "ok", "mismatch", "error"]
Tamper = Literal[
    "none",
    "forged_output",
    "claimed_member",
    "proof_sibling",
    "wrong_signer",
    "missing_check",
    "weaker_clippy",
    "other_commit",
]


class _M(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------ meta
class VersionOut(_M):
    version: str
    protocol: str
    tooling_digest: str
    pyz_sha256: str | None
    log_pubkey: str


class MeOut(_M):
    admin: bool
    email: str
    login: str | None = None


# ------------------------------------------------------------------ setup checklist (CONTRACT-CHANGES C8)
SetupStepId = Literal["cli", "key", "repo", "submit", "accepted"]


class SetupStep(_M):
    id: SetupStepId
    done: bool
    at: str | None = None
    detail: str | None = None
    ref: str | None = None


class SetupOut(_M):
    login: str | None
    linked: Literal["token", "email", "param"] | None
    steps: list[SetupStep]
    done: int
    total: int
    repos: list[str]
    latest: SubmissionSummary | None = None


class SkillOut(_M):
    skill_md: str
    setup_prompt: str
    install_cmd: str


# ------------------------------------------------------------------ submissions
class SubmitIn(_M):
    token_b64: str = Field(max_length=16_384)
    sig: str = Field(max_length=16_384)
    nodes_bin_b64: str = Field(max_length=64 << 20)


class RejectOut(_M):
    tier: str
    code: str
    message: str
    title: str | None = None
    fix: str | None = None
    cmd: str | None = None
    node: str | None = None
    files: list[str] | None = None


class SubmitOut(_M):
    id: str
    state: State
    hits: int
    frontier_keys: list[str]
    reject: RejectOut | None = None


class Multipart(_M):
    upload_id: str
    part_size: int
    parts: list[str]


class MissingBlob(_M):
    """``{sha256, size_hint, url}`` or ``{sha256, size_hint, multipart}``; the absent alternative is omitted, not
    null (the CLI dispatches on ``"multipart" in entry``)."""

    sha256: str
    size_hint: int | None = None
    url: str | None = None
    multipart: Multipart | None = None

    @model_serializer(mode="wrap")
    def _drop_absent(self, nxt):
        d = nxt(self)
        for k in ("url", "multipart"):
            if d.get(k) is None:
                d.pop(k, None)
        return d


class FrontierOut(_M):
    state: State
    missing: list[MissingBlob] = Field(default_factory=list)
    reject: RejectOut | None = None


class MultipartDone(_M):
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    upload_id: str = Field(max_length=1024)
    etags: list[str] = Field(max_length=10_000)


class BlobsCompleteIn(_M):
    multipart: list[MultipartDone] = Field(default_factory=list, max_length=10_000)


class BlobsCompleteOut(_M):
    completed: list[str]


class SealOut(_M):
    state: State
    job: str | None = None
    missing: list[str] | None = None
    reject: RejectOut | None = None


class SubmissionSummary(_M):
    id: str
    repo: str
    pr: int | None
    ref: str | None
    head: str
    signer: str
    state: State
    nodes: int
    hits: int
    frontier: int
    t2_wall_ms: float | None
    created_at: str
    finished_at: str | None


class Tiers(_M):
    t0a_ms: float | None
    t1_ms: float | None
    t0b_ms: float | None
    upload_ms: float | None
    t2_wall_ms: float | None
    t2_sum_ms: float | None
    total_ms: float | None


class ReleaseOut(_M):
    sha256: str
    size: int
    path: str
    deployable: bool


class SthRef(_M):
    size: int
    root: str


class StatusRef(_M):
    context: str
    state: str | None
    url: str


class WoodpeckerRef(_M):
    number: int
    url: str | None


class SlowNode(_M):
    name: str
    kind: str
    secs: float


class DemoStep(_M):
    tier: str
    ok: bool
    ms: float
    detail: str


class TestRunOut(_M):
    name: str
    package: str
    target: str
    expected: int
    passed: int
    ignored: int
    repeat: int
    concurrency: int
    services: list[str]
    testlist: str  # testlist node key (its list is proven by T2 re-execution or a ledger hit)
    test: str  # test node key (its pass is proven by T2 re-running it or a ledger hit)
    spec: str  # run spec hash, re-derived from the base template
    testlist_proof: Literal["ledger", "t2"] | None
    test_proof: Literal["ledger", "t2"] | None = None
    names: list[str]
    names_truncated: bool


class TestsOut(_M):
    """The template's test runs: WHICH tests must pass is fixed by cicd (base template + verified test list); THAT
    they pass is proven like every node: a ledger hit, or T2 re-running the test node until its output reproduces.
    ``passed`` is the submission's claim until the submission is accepted."""

    runs: list[TestRunOut]
    expected: int
    passed: int
    root: str  # Merkle root over the test nodes' (key, output) pairs


class SubmissionDetail(SubmissionSummary):
    tree: str
    base_ref: str
    base_commit: str
    pipeline_root: str
    tiers: Tiers
    upload_bytes: int
    reject: RejectOut | None
    release: ReleaseOut | None
    sth: SthRef | None
    status: StatusRef
    woodpecker: WoodpeckerRef | None
    slowest: list[SlowNode]
    tests: TestsOut | None = None
    demo: bool = False
    steps: list[DemoStep] | None = None


class NodeRow(_M):
    k: str
    name: str
    kind: str
    st: NodeSt
    secs: float | None


class NodesOut(_M):
    kinds: list[str]
    nodes: list[NodeRow]


# ------------------------------------------------------------------ ledger
class SthOut(_M):
    size: int
    root: str
    timestamp: str
    signature: str
    pubkey: str


class HeadOut(_M):
    size: int
    root: str
    timestamp: str


class ProofOut(_M):
    size: int
    root: str
    indices: list[int]
    leaves: list[list[str]]
    proof: list[str]
    missing: list[str] = Field(default_factory=list)


class ConsistencyOut(_M):
    first: int
    second: int
    first_root: str
    second_root: str
    proof: list[str]


class LeafOut(_M):
    i: int
    key: str
    out: str
    kind: str
    repo: str
    submission: str
    at: str


class NodeSubRef(_M):
    id: str
    repo: str
    pr: int | None
    ref: str | None
    st: str


class NodeOut(_M):
    key: str
    out: str
    idx: int
    kind: str
    name: str
    repo: str
    appended_at: str
    body: dict[str, Any] | None
    submissions: list[NodeSubRef]


# ------------------------------------------------------------------ repos / overview
class RepoStats(_M):
    submissions_30d: int
    accepted_30d: int


class RepoOut(_M):
    repo: str
    enabled: bool
    base_branch: str
    artifact_deploy: bool
    has_template: bool | None
    updated_by: str | None
    updated_at: str | None
    stats: RepoStats


class RepoIn(_M):
    enabled: bool
    base_branch: str = Field(default="main", pattern=r"^[A-Za-z0-9._/-]{1,255}$")
    artifact_deploy: bool = False


class LogRef(_M):
    size: int
    root: str
    timestamp: str | None


class Totals(_M):
    submissions: int
    accepted: int
    rejected: int
    nodes_hit: int
    nodes_reexecuted: int
    hit_rate: float | None


class OverviewOut(_M):
    log: LogRef
    totals: Totals
    median_verify_s: float | None
    recent: list[SubmissionSummary]
    repos_enabled: int
    demo: bool


# ------------------------------------------------------------------ demo / try
class DemoIn(_M):
    tamper: Tamper = "none"


class TryIn(_M):
    token_json: str = Field(max_length=16_384)
    sig: str = Field(max_length=16_384)


class TryCheck(_M):
    name: str
    ok: bool
    code: str | None
    message: str


class TryOut(_M):
    ok: bool
    checks: list[TryCheck]


# ------------------------------------------------------------------ artifacts
class ArtifactOut(_M):
    sha256: str
    size: int
    submission: str
    head: str
    verified_at: str
    url: str


# ------------------------------------------------------------------ signing keys (DECISIONS-ORCH B1)
class KeyIn(_M):
    key: str | None = Field(default=None, max_length=16_384)
    public_key: str | None = Field(default=None, max_length=16_384)
    title: str | None = Field(default=None, max_length=100)


class KeyOut(_M):
    id: str | None
    login: str
    key_type: str
    fingerprint: str
    title: str | None
    source: Literal["mbs", "github"]
    created_at: str | None
    revoked_at: str | None
    can_revoke: bool


class KeysOut(_M):
    login: str | None
    admin: bool
    keys: list[KeyOut]
    register_cmd: str = "mbs keys register"


# ------------------------------------------------------------------ live progress (CONTRACT-CHANGES C8)
StageSt = Literal["done", "active", "pending", "failed", "skipped"]


class StageOut(_M):
    id: Literal["t0a", "t1", "t0b", "upload", "t2", "ledger"]
    state: StageSt
    ms: float | None = None


class T2Progress(_M):
    total: int
    done: int | None
    ok: int | None
    failed: int | None
    job: Literal["queued", "running", "done", "failed"] | None
    attempt: int | None
    started_at: str | None
    elapsed_ms: float | None
    est_ms: float | None
    eta_ms: float | None
    parallel: int
    expected_slowest: list[SlowNode]
    pipeline: WoodpeckerRef | None


class ProgressOut(_M):
    id: str
    state: State
    terminal: bool
    now: str
    elapsed_ms: float | None
    stages: list[StageOut]
    t2: T2Progress | None


# ------------------------------------------------------------------ time saved (CONTRACT-CHANGES C9)
class SavedStep(_M):
    name: str
    secs: float | None = None


class RrRun(_M):
    """One Roadrunner pipeline as measured: seconds of its CI workflows (or of its deploy workflow)."""

    number: int
    event: str | None = None
    commit: str | None = None
    secs: float
    steps: list[SavedStep] = Field(default_factory=list)
    url: str | None = None
    at: str | None = None


class Spread(_M):
    """Median of ``n`` measured runs (p90 nearest-rank once n >= 5)."""

    n: int
    median_s: float
    p90_s: float | None = None
    runs: list[int] = Field(default_factory=list)


class CiSaved(_M):
    mbs: RrRun | None = None  # Roadrunner on this PR: the steps MBS covers were skipped
    full: RrRun | None = None  # the same tree with every check (the push to the base branch)
    typical: Spread | None = None  # no same-tree run: this repo's runs that ran more steps than ``mbs``


class DeploySaved(_M):
    this: RrRun | None = None  # the deploy of this tree, once it happened
    pulled: bool | None = None  # it installed the MBS-verified binary instead of compiling
    compile: Spread | None = None  # deploys with no verified binary for their tree
    pull: Spread | None = None  # deploys that installed a verified binary
    cadence: Cadence | None = None  # how often this repo deploys (for a labelled, estimated per-week figure)


class Cadence(_M):
    """Successful Roadrunner deploys of the repo in the history window read (``days`` long, ending now)."""

    deploys: int
    days: float


class FullRebuild(_M):
    """The repo's first full verification (empty ledger): what re-running every node costs."""

    submission: str
    nodes: int
    t2_wall_ms: float | None = None
    t2_sum_ms: float | None = None


class WorkKind(_M):
    """One node kind of the run's DAG: its from-scratch cost and the part this run re-ran."""

    kind: str
    boxes: int
    timed: int  # boxes with a recorded T2 duration
    secs: float  # sum of those durations: every box of this kind once, from scratch
    rerun: int = 0  # boxes this run re-ran in T2
    rerun_secs: float = 0.0
    local_secs: float | None = None  # same boxes as recorded on the developer's machine (emulated: slower)


class WorkOrigin(_M):
    """Which earlier (or this) submission verified the ledger boxes this run used."""

    submission: str
    repo: str
    pr: int | None = None
    ref: str | None = None
    signer: str | None = None
    at: str | None = None
    boxes: int


class Work(_M):
    """Cold cost of the run's DAG = the sum of each box's recorded T2 duration (measured by the sandbox when the
    box entered the ledger); ``rerun_secs`` is what this run actually re-ran."""

    boxes: int
    timed: int
    secs: float
    rerun: int
    rerun_secs: float
    local_secs: float | None = None
    kinds: list[WorkKind] = Field(default_factory=list)
    origins: list[WorkOrigin] = Field(default_factory=list)


class SavingsOut(_M):
    submission: str
    repo: str
    available: bool  # False: no Roadrunner history on this server (no app database)
    problem: str | None = None
    since: str | None = None  # start of the window the Spread figures cover
    ci: CiSaved = Field(default_factory=CiSaved)
    deploy: DeploySaved = Field(default_factory=DeploySaved)
    full_rebuild: FullRebuild | None = None
    work: Work | None = None  # CONTRACT-CHANGES C10: the cold cost by kind, and where the reused boxes came from


SetupOut.model_rebuild()
DeploySaved.model_rebuild()
