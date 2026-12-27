"""Test world for MBS (Merkle Build Service): fake GitHub + Woodpecker around the synthetic sample workspace.

The workspace, nodes and tokens are the real ``app.mbs.sample`` ones (honest DAGs that pass ``mbs.t0``); the fakes
answer exactly what T0a/T0b/T2 ask GitHub and Woodpecker, and record statuses and dispatched pipelines.
"""

from __future__ import annotations

import copy
import gzip
import hashlib
import io
import tarfile
import time
from types import SimpleNamespace

from cryptography.hazmat.primitives.asymmetric import ed25519

from app.mbs import sample, sshsig
from app.mbs import t2 as T2
from app.mbs.ledger import LogSigner
from app.mbs.memstore import MemStore
from app.mbs.s3 import MemS3
from app.mbs.service import Mbs
from app.mode_auth import Actor
from mbs import dagutil as D
from mbs import testnodes as TN
from mbs import token as TK
from mbs.common import H, cjson, git_blob_id

REPO = sample.REPO
ALICE = "alice-dev"
ALICE_KEY = ed25519.Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"test-alice").digest())
TOKENS = {"ghp_" + "a" * 36: ALICE, "ghp_" + "b" * 36: "bob-dev"}
ALICE_TOK, BOB_TOK = "ghp_" + "a" * 36, "ghp_" + "b" * 36


def auth(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


class Head:
    def __init__(self, head: str, files: dict[str, bytes] | None = None):
        self.head = head
        self.template, self.template_blob, self.tree, self.nodes = sample.build_sample(files=files)
        self.files = dict(files or sample.FILES)
        self.files[".mbs/pipeline.json"] = cjson(self.template)


TESTS = {
    "stage": {
        "name": "test-build",
        "args": [
            "test",
            "--workspace",
            "--locked",
            "--offline",
            "--no-run",
            "--message-format=json-render-diagnostics",
        ],
    },
    "fixtures": {"previous_bin": {"sha256": hashlib.sha256(b"previous").hexdigest(), "mode": "0755"}},
    "runs": [
        {
            "name": "e2e",
            "package": "demo",
            "target": "demo",
            "args": ["--test-threads=4"],
            "env": {"DB": "$PG_ADMIN_URL", "PREV": "$FIXTURE/previous_bin"},
            "services": ["postgres"],
            "timeout": 900,
        }
    ],
}
LISTED = ["journeys::j1_signup", "journeys::j2_upgrade"]


def _test_unit(template: dict, tree, cargo: list[dict]) -> dict:
    """The test-build stage's `rustc --test` unit of crate demo (output bytes ``elf:demo``, see blob_bytes)."""
    args = ["--crate-name", "demo", "--edition=2024", "crates/demo/src/lib.rs", "--test", "-C", "opt-level=0"]
    args += ["--out-dir", "$TARGET/debug/deps"]
    cmd = {"tool": "rustc", "args": args, "env": {"CARGO_MANIFEST_DIR": "$WS/crates/demo", "CARGO_PKG_NAME": "demo"}}
    cmd["cwd"] = "$WS"
    exe = "$TARGET/debug/deps/demo-" + hashlib.sha256(b"test:demo").hexdigest()[:16]
    n = {
        "kind": "rustc",
        "cmd": cmd,
        "cmd_hash": H(cmd),
        "crate": "demo",
        "status": 0,
        "outputs": {exe: hashlib.sha256(b"elf:demo").hexdigest()},
        "depinfo": "",
        "depinfo_path": None,
        "depinfo_files": ["crates/demo/src/lib.rs"],
        "env_deps": {},
        "build_script_compile": False,
        "name": "rustc:demo:opt-level=0",
    }
    n["output"] = D.node_output(n)
    info, pin = D.workspace_info(tree, template), D.plan_inputs(tree, template)
    res = D.InputResolver(template, info["lock"], D.git_ids_for(tree, template, [*cargo, n]), [*cargo, n], pin)
    errors: list[str] = []
    res.fill(n, errors, D.template_toolchain_ids(template), sample.HT)
    assert not errors, errors
    n["key"] = D.node_key(n)
    return n


def add_tests(template: dict, tree, nodes: list[dict], *, listed=LISTED, passed: bool = True) -> list[dict]:
    """The sample DAG of a template with a ``tests`` block: + the test unit (plan re-derived), testlist, test."""
    cargo = [n for n in nodes if n["kind"] in D.CARGO_KINDS]
    cargo.append(_test_unit(template, tree, cargo))
    rest = [copy.deepcopy(n) for n in nodes if n["kind"] not in D.CARGO_KINDS]
    plan = next(n for n in rest if n["kind"] == "plan")
    plan["cmds"] = sorted(n["cmd_hash"] for n in cargo)
    plan["output"], plan["key"] = D.node_output(plan), D.node_key(plan)
    r = template["tests"]["runs"][0]
    tl = TN.testlist_skeleton(template, r, cargo, sample.TC, sample.HT)
    TN.finish_testlist(tl, 0, list(listed), ["journeys::slow"])
    tl["key"] = D.node_key(tl)
    t = TN.test_skeleton(template, r, tree, cargo, tl, sample.TC, sample.HT)
    TN.finish_test(t, 0 if passed else 1, None if passed else {"tests": [listed[-1]], "reps": 1, "failed_reps": 1})
    t["key"] = D.node_key(t)
    return [*cargo, *rest, tl, t]


class TestsHead:
    """A head whose base template carries a ``tests`` block (same files as ``Head``)."""

    def __init__(self, head: str, files: dict[str, bytes] | None = None, **kw):
        self.head = head
        template = copy.deepcopy(sample.TEMPLATE)
        template["tests"] = copy.deepcopy(TESTS)
        template["requires"] = [*template["requires"], "test-build", "testlist:*", "test:*"]
        self.template, self.template_blob, self.tree, nodes = sample.build_sample(template=template, files=files)
        self.nodes = add_tests(self.template, self.tree, nodes, **kw)
        self.files = dict(files or sample.FILES)
        self.files[".mbs/pipeline.json"] = cjson(self.template)


def blob_bytes(nodes: list[dict]) -> dict[str, bytes]:
    """sha → raw bytes of every output the sample nodes claim (``sample._node`` hashes these strings)."""
    out = {}
    for n in nodes:
        for i in n.get("inputs", []) if n["kind"] == "test" else []:
            if i.get("t") == "fixture" and i["sha256"] == hashlib.sha256(b"previous").hexdigest():
                out[i["sha256"]] = b"previous"
        if n["kind"] not in ("rustc", "clippy"):
            continue
        for p in n["outputs"]:
            for pre in ("rlib", "elf", "rmeta"):
                raw = f"{pre}:{n['crate']}".encode()
                if hashlib.sha256(raw).hexdigest() == n["outputs"][p]:
                    out[n["outputs"][p]] = raw
    return out


class FakeGitHub:
    def __init__(self, heads: dict[str, Head], pr: int = 7):
        self.heads, self.pr = heads, pr
        self.pr_head = next(iter(heads))
        self.keys: dict[str, list[str]] = {}  # login → GitHub signing key lines
        self.statuses: list[tuple[str, str, str]] = []  # (sha, state, description)
        self.labels = ["mbs"]
        self.base_ref = "main"
        self.can_post_status = True

    def _h(self, sha: str) -> Head | None:
        return self.heads.get(sha)

    def signing_keys(self, login, **_kw):
        return [
            {"id": i, "key": k, "title": f"gh-{i}", "created_at": None} for i, k in enumerate(self.keys.get(login, []))
        ]

    def pull(self, repo, pr, **_kw):
        if pr != self.pr:
            return None
        return {
            "head": {"sha": self.pr_head},
            "labels": [{"name": x} for x in self.labels],
            "base": {"ref": self.base_ref},
        }

    def branch_head(self, repo, branch, **_kw):
        return "bb" * 20 if branch == "main" else None

    def commit_tree(self, repo, sha, **_kw):
        h = self._h(sha)
        return h.tree.blob_id("") if h else None

    def file_at(self, repo, ref, path, **_kw):
        h = self._h(ref) or next(iter(self.heads.values()))
        if path != ".mbs/pipeline.json":
            return None
        raw = h.files[path]
        return git_blob_id(raw), raw

    def _tree_head(self, tree_sha) -> Head:
        return next(h for h in self.heads.values() if h.tree.blob_id("") == tree_sha)

    def tree(self, repo, tree_sha, **_kw):
        h = self._tree_head(tree_sha)
        items = [
            {"path": p, "mode": m, "sha": s, "type": "tree" if m.startswith("04") else "blob"}
            for p, (m, s) in h.tree.entries.items()
            if p
        ]
        return {"sha": tree_sha, "tree": items, "truncated": False}

    def blob(self, repo, sha, **_kw):
        for h in self.heads.values():
            for v in h.files.values():
                if git_blob_id(v) == sha:
                    return v
        raise KeyError(sha)

    def tarball(self, repo, sha, **_kw):
        h = self._h(sha)
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for p, data in sorted(h.files.items()):
                ti = tarfile.TarInfo(f"repo-{sha[:7]}/{p}")
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
        return buf.getvalue()

    def post_status(self, repo, sha, state, description, url):
        self.statuses.append((sha, state, description))
        return True

    def exowatt_emails(self, login, token, orgs, domains):
        return [f"{login}@exowatt.com"]


class FakeWoodpecker:
    """create_pipeline → number; pipeline/step_logs replay what the test scripted for that job."""

    def __init__(self):
        self.created: list[dict] = []
        self.status: dict[int, str] = {}
        self.logs: dict[int, list[str]] = {}
        self.timeout = 45  # what Roadrunner onboarding sets on every repo
        self.patched: list[dict] = []
        self.finished: dict[int, float] = {}  # unix seconds; scripted endings default to long ago (log settled)

    def repo_id(self, full_name):
        return 42

    def lookup(self, full_name):
        return {"id": 42, "full_name": full_name, "timeout": self.timeout}

    def patch_repo(self, repo_id, body):
        self.patched.append(dict(body))
        self.timeout = body.get("timeout", self.timeout)
        return self.lookup("")

    def create_pipeline(self, repo_id, branch, variables=None):
        n = len(self.created) + 1
        self.created.append({"repo_id": repo_id, "branch": branch, "variables": dict(variables or {}), "number": n})
        self.status[n] = "running"
        return n

    def pipeline(self, repo_id, number):
        return {
            "number": number,
            "status": self.status[number],
            "finished": int(self.finished.get(number, 0)),
            "workflows": [{"children": [{"id": 1000 + number, "name": "mbs-verify"}]}],
        }

    def step_logs(self, repo_id, number, step_id):
        return self.logs.get(number, [])

    def job_token(self, number: int) -> tuple[str, str]:
        """(job id, secret) from the MBS_JOB variable the pipeline was created with."""
        tok = self.created[number - 1]["variables"]["MBS_JOB"]
        _, job, secret = tok.split("_")
        return job, secret

    def kill(self, number: int, status: str = "killed") -> None:
        """The pipeline ended without a result: Woodpecker canceled it (an infra stall, a person, cancel-previous)."""
        self.status[number] = status
        self.finished.setdefault(number, time.time() - 600)
        self.logs[number] = ["+ if ! ci-dagger v0.9.0 mbs-verify --job=env://MBS_JOB …"]

    def finish(self, number: int, result: dict | None, *, garbled: bool = False, ago: float = 600.0) -> None:
        job, secret = self.job_token(number)
        self.status[number] = "success" if result is not None else "failure"
        self.finished[number] = time.time() - ago
        if result is None:
            self.logs[number] = ["error: something broke"]
            return
        lines = T2.encode_result(secret, job, result, width=400)
        if garbled:
            lines = lines[:-1]
        self.logs[number] = ["+ python3 mbs.pyz node-exec …", *lines, "done"]


def settings(**kw):
    base = dict(
        rr_api_orgs="Exowatt-Labs",
        public_url="https://cicd.test",
        woodpecker_public_url="https://ci.test",
        mbs_woodpecker_repo="exowatt-oss/cicd",
        mbs_woodpecker_branch="main",
        mbs_node_timeout_s=1800,
        mbs_t2_parallel=8,
        mbs_t2_mem_percent=50,
        mbs_job_timeout_s=7200,
        mbs_cli_src="../mbs/src",
        mbs_skill_path="../mbs/skill/use-mbs/SKILL.md",
        roadrunner_admins="admin@exowatt.com",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def make_mbs(store=None, heads: dict[str, Head] | None = None):
    heads = heads or {"aa" * 20: Head("aa" * 20)}
    store = store or MemStore()
    store.put_repo(REPO, True, "main", True, "admin@exowatt.com")
    gh, wp = FakeGitHub(heads), FakeWoodpecker()
    signer = LogSigner(ed25519.Ed25519PrivateKey.from_private_bytes(hashlib.sha256(b"test-log").digest()))
    mbs = Mbs(settings(), store, s3=MemS3(), gh=gh, wp=wp, demo=False, signer=signer)
    mbs.ensure_loaded()
    return mbs


def fake_github_auth(admins: set[str] | None = None):
    admins = admins or set()

    class _A:
        def actor(self, tok):
            from fastapi import HTTPException

            login = TOKENS.get(tok)
            if login is None:
                raise HTTPException(401, {"error": "unauthorized", "message": "bad token"})
            return Actor(id=f"github:{login}", admin=login in admins, via="github")

    return lambda: _A()


def submission_body(h: Head, *, key=ALICE_KEY, signer: str = ALICE, nodes=None, pr: int | None = 7, **tok):
    import base64

    from mbs import wire

    nodes = nodes if nodes is not None else h.nodes
    t = sample.token_for(h.template, h.template_blob, h.tree, nodes, head=h.head, signer=signer)
    t.update(pr=pr, repo=REPO, **tok)
    if pr is None:
        t["ref"] = "main"
    raw = TK.build_token(t)
    return {
        "token_b64": base64.b64encode(raw).decode(),
        "sig": sshsig.sign(key, raw),
        "nodes_bin_b64": base64.b64encode(wire.pack_nodes(D.pairs_of(nodes))).decode(),
    }


def gz(b: bytes) -> bytes:
    return gzip.compress(b, 6, mtime=0)
