"""Helpers that turn the Build Ledger PoC's recorded runs into MBS v1 inputs (tests skip when absent)."""
import _paths  # noqa: F401  (adds ../src to sys.path)
import json
import os

from mbs import dagutil as D
from mbs.common import git
from mbs.tree import GitTree

POC = os.environ.get("MBS_POC_DIR", "/home/farce/src/rr-attest/ledger")
REPO = os.environ.get("MBS_POC_REPO", "/home/farce/src/rr-attest/poc/bingo")
BASE = "ledger/base"


def available(run="exp-b"):
    return os.path.exists(os.path.join(POC, "runs", run, "dag.json")) and os.path.isdir(os.path.join(REPO, ".git"))


def load_run(run):
    with open(os.path.join(POC, "runs", run, "dag.json")) as f:
        nodes = json.load(f)["nodes"]
    with open(os.path.join(POC, "runs", run, "token.json")) as f:
        tok = json.load(f)
    return tok, nodes


def template_blob():
    return git(REPO, "rev-parse", "%s:.ledger/pipeline.json" % BASE).decode().strip()


def v1_template(nodes, poc_token):
    t = json.loads(git(REPO, "show", template_blob()))
    t.pop("allowed", None)
    plan = [n for n in nodes if n["kind"] == "plan"][0]
    verus = [n for n in nodes if n["kind"] == "verus"][0]
    ht = [n["hosttools"] for n in nodes if n.get("hosttools")][0]
    t["version"] = "mbs/1"
    t["platform"] = "linux/amd64"
    t["image"] = "poc-aarch64-native"
    t["toolchain"] = {"rust": "1.99.1", "target": "aarch64-unknown-linux-gnu", "toolchain_id": plan["toolchain"],
                      "host_toolchain": poc_token["host_toolchain"], "hosttools": ht}
    t["verus"] = {"version": verus["extra"]["verus_version"], "digest": verus["extra"]["verus"],
                  "asset_sha256": "0" * 64}
    t["requires"] = ["guard", "fmt:*", "clippy", "build", "release", "verus:bingo-core"]
    return t


def v1_token(poc_token, nodes, template, pr=57):
    from mbs import t0 as T0
    tc = T0.declared_toolchain(template)
    rel = dict(poc_token["release"], size=1)
    return {"v": "mbs/1", "repo": "Exowatt-Labs/bingo", "pr": pr, "ref": None, "head": poc_token["head"],
            "tree": poc_token["tree"], "base_ref": "main", "base_commit": poc_token["base_commit"],
            "template_blob": template_blob(), "pipeline_root": D.pipeline_root(template_blob()),
            "platform": "linux/amd64", "toolchain": tc, "dag_root": D.dag_root(nodes),
            "outcome_root": D.outcome_root(nodes), "nodes": len(nodes), "all_pass": True, "release": rel,
            "signer": "astherath", "client": "mbs/1.0.0", "created_at": "2026-10-26T00:00:00Z", "nonce": "0" * 32}


def head_tree(poc_token):
    return GitTree(REPO, poc_token["head"])
