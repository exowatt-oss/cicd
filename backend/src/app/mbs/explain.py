"""Plain-words explanation of every MBS (Merkle Build Service) reject code (CONTRACT §19; CONTRACT-CHANGES C8).

``explain(code, message, pr=, ref=)`` → ``{title, fix, cmd, node, files}``: a short title, the fix in one sentence,
the exact command (``None`` when there is nothing to run) and, for ``t2_mismatch``, the node that did not reproduce
and the outputs that differed (parsed from the verifier's message).
"""

from __future__ import annotations

import ast
import re

_RERECORD = "mbs run --clean && mbs submit {target}"
_RESUBMIT = "mbs run && mbs submit {target}"

# code -> (title, fix, cmd or None)
CODES: dict[str, tuple[str, str, str | None]] = {
    "bad_token": ("Malformed token", "Record again with the current CLI.", "mbs self-update && " + _RESUBMIT),
    "platform_unsupported": (
        "Not recorded on linux/amd64",
        "Apply the amd64 fix `mbs doctor` prints, then record again.",
        "mbs doctor",
    ),
    "repo_not_opted_in": (
        "Repository not opted in",
        "A cicd admin runs `mbs repo enable OWNER/NAME` (or uses MBS → Repositories); the base branch needs "
        ".mbs/pipeline.json. Until then use normal CI.",
        None,
    ),
    "pr_not_opted_in": ("PR not opted in", "Add the `mbs` label to the PR.", "mbs pr optin {pr}"),
    "sig_invalid": ("Signature does not verify", "Register the key you sign with, then resubmit.", "mbs keys register"),
    "sig_unknown_key": (
        "Signing key not registered",
        "Register your SSH key for your GitHub login, then resubmit.",
        "mbs keys register",
    ),
    "sig_key_type": (
        "Key type not accepted",
        "Use an ed25519 key (security keys and RSA < 3072 are refused).",
        "ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/id_ed25519 && mbs keys register",
    ),
    "signer_mismatch": (
        "Signed by someone else",
        "Record and submit with your own `gh` login.",
        "gh auth status && " + _RESUBMIT,
    ),
    "head_mismatch": (
        "Pushed head differs from the recording",
        "Push exactly the commit you recorded, or record the pushed head.",
        "git push && " + _RESUBMIT,
    ),
    "base_mismatch": (
        "Base branch moved",
        "Fetch the base, record again and resubmit.",
        "git fetch origin && " + _RESUBMIT,
    ),
    "tree_mismatch": ("Tree differs from the commit", "Record the pushed commit again.", _RESUBMIT),
    "tree_too_large": ("Tree too large for GitHub", "This repository is too big for MBS v1; use normal CI.", None),
    "template_changed": (
        "Base pipeline changed",
        "The base branch's .mbs/pipeline.json changed since you recorded; record again.",
        "git fetch origin && " + _RESUBMIT,
    ),
    "template_unknown_key": ("Unknown key in the template", "Fix .mbs/pipeline.json on the base branch.", None),
    "pipeline_root": (
        "Pipeline root differs",
        "Your CLI or the base template is out of date; update and record again.",
        "mbs self-update && git fetch origin && " + _RESUBMIT,
    ),
    "client_outdated": ("CLI out of date", "Update the CLI, then record again.", "mbs self-update && " + _RESUBMIT),
    "toolchain_not_allowed": (
        "Toolchain not pinned",
        "Your toolchain image differs from the template's pinned digests; update and record clean.",
        "mbs self-update && " + _RERECORD,
    ),
    "toolchain_drift": (
        "Verifier toolchain drifted",
        "The verifier's image produced different digests; resubmit, and fall back to normal CI if it repeats.",
        "mbs submit {target}",
    ),
    "outcome_failing": (
        "A check failed locally",
        "Fix the failing node `mbs run` printed (for a test run: the failing test names it listed), then record again.",
        _RESUBMIT,
    ),
    "tests_missing": (
        "A required test run is missing",
        "The base template's tests block names a run this recording has no test node for. Record with the current "
        "CLI against the current base, then resubmit.",
        "mbs self-update && git fetch origin && " + _RERECORD,
    ),
    "tests_mismatch": (
        "Test result does not match the required tests",
        "A test node's pass hash is not the one the base template's run spec and the verified test list give (or the "
        "run spec, executable or test list differs). Record clean and resubmit; fall back to normal CI if it persists.",
        _RERECORD,
    ),
    "ledger_conflict": (
        "Output contradicts the ledger",
        "A node produced an output different from the one the ledger already holds — likely non-determinism. Record "
        "clean; if it repeats, fall back to normal CI and report it.",
        _RERECORD,
    ),
    "blobs_missing": (
        "Upload incomplete",
        "Resubmit; record again if your local cache was cleaned.",
        "mbs submit {target}",
    ),
    "blob_hash": ("Upload corrupted", "Resubmit; record again if it repeats.", "mbs submit {target}"),
    "t2_mismatch": (
        "A node did not reproduce",
        "The verifier re-ran the node and got different bytes — likely non-determinism. Record clean and resubmit; "
        "if the same node differs again, fall back to normal CI and report it.",
        _RERECORD,
    ),
    "t2_error": (
        "The verifier failed",
        "Infrastructure, not your code. Resubmit; fall back to normal CI if it fails twice.",
        "mbs submit {target}",
    ),
    "dispatch_filtered": (
        "Verifier pipeline filtered",
        "Roadrunner filtered the T2 pipeline out. Resubmit; fall back to normal CI if it repeats.",
        "mbs submit {target}",
    ),
    "superseded": ("Replaced by a newer submission", "Nothing to do — the newer submission counts.", None),
}

# The recording does not match the base pipeline: re-record from scratch.
for _c, _t in (
    ("dag_root", "Node list does not match its root"),
    ("key_payload", "A node key does not match its payload"),
    ("output_payload", "A node output does not match its hash"),
    ("forbidden_flag", "A node uses a forbidden flag"),
    ("inputs", "Node inputs differ from the head tree"),
    ("cycle", "The build graph has a cycle"),
    ("checks_missing", "A required check is missing"),
    ("checks_differ", "A check differs from the template"),
    ("plan", "Cargo plan does not match the head"),
    ("release", "Release artifact provenance fails"),
    ("requires_missing", "A required stage is missing"),
    ("unsupported_kind", "Unsupported node kind"),
):
    CODES[_c] = (
        _t,
        "The recording does not match the base pipeline. Record clean and resubmit; fall back to normal CI if it "
        "persists.",
        _RERECORD,
    )

_NODE_RE = re.compile(r"^\s*(\S+) did not reproduce")
_DIFF_RE = re.compile(r"differing outputs: (\[[^\]]*\])")


def target(pr: int | None, ref: str | None) -> str:
    if pr is not None:
        return f"--pr {pr}"
    if ref:
        return f"--ref {ref}"
    return "--pr <N>"


def explain(code: str, message: str = "", *, pr: int | None = None, ref: str | None = None) -> dict:
    title, fix, cmd = CODES.get(code, (code.replace("_", " ").capitalize(), "Resubmit; fall back to normal CI.", None))
    if cmd:
        cmd = cmd.format(target=target(pr, ref), pr=pr if pr is not None else "<N>")
    node = files = None
    if code == "t2_mismatch" and message:
        m = _NODE_RE.match(message)
        node = m.group(1) if m else None
        d = _DIFF_RE.search(message)
        if d:
            try:
                got = ast.literal_eval(d.group(1))
                files = [str(f) for f in got][:6] if isinstance(got, list) else None
            except (ValueError, SyntaxError):
                files = None
    if code == "t2_mismatch" and node and node.startswith("test:"):
        title = "A test run failed when cicd re-ran it"
        fix = (
            "The tests named below passed in your recording but not on cicd's machine (no network but loopback, "
            "uid 65534, a fresh PostgreSQL role): make them hermetic, record and resubmit."
        )
    return {"title": title, "fix": fix, "cmd": cmd, "node": node, "files": files}
