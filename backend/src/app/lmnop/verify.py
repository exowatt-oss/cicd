"""`lmnop verify`: run a clone's own Roadrunner CI steps in Dagger on the engine VMs, never here.

2026-11-11: an LMNOP worker ran ExoLoop's pytest on CT 1166 with cicd's production DATABASE_URL in
its environment; the conftest migrated and TRUNCATEd cicd's tables (Nov 10: local jest/pytest runs
had already taken the CT out of memory). LMNOP therefore never executes repository code on its
host. The one way it checks a change before pushing is this command:

1. **Plan** (here, as the app user): read the repo's ``.woodpecker/<workflow>.yaml`` (by default
   at the base branch, ``origin/HEAD``: the config the PR's CI will run, app.wpconfig), keep the
   steps that run for pull requests and are exactly one ``ci-dagger vX.Y.Z <function> …`` call,
   resolve them to argument lists (Woodpecker ``$$`` escaping, the shell's quoting, the CI_*
   variables a PR run has; nothing from this process's environment) and check them: build/test
   functions only, no host paths, only the CI-shared read-only host references (the PR engine's
   database admin URL, the dependency-cache credential). ``--cmd`` swaps the step's checks/scripts/
   ``--run`` for one targeted command: same ci-dagger version, function, image, apt packages, env,
   database and caches as the CI step.
2. **Ship**: the clone's files (``git ls-files``: tracked + untracked, not ignored; never ``.git``)
   as a tarball and the plan go to cicd's S3 bucket; presigned GET URLs only.
3. **Run**: a *manual* pipeline on exowatt-oss/cicd@main with LMNOP_VERIFY=<job> runs the trusted
   ``.woodpecker/lmnop-verify.yaml`` (embedding :mod:`app.lmnop.verify_runner`) on a Roadrunner agent
   on VM 153/154, which re-checks the plan and calls the engine-VM ``ci-dagger`` wrapper as a
   ``pull_request`` run: the PR Dagger engine, the read-only cache identity, a clean environment.
4. **Report**: poll until done (time-bounded; cancelled at the deadline), print the step log
   (exit codes + output tails), exit 0 = every step passed, 1 = a step failed, 124 = timed out,
   2/3 = could not plan / refused.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from app import wpguard
from app.analytics.classify import strip_ansi
from app.config import Settings
from app.lmnop import gitsafe
from app.lmnop import verify_runner as runner
from app.watcher.sources import Woodpecker, WoodpeckerError

VERIFY_STEP = "lmnop-verify"
# Functions whose CI step can be swapped for one targeted command (they all take --run).
TARGETED_FUNCTIONS = frozenset({"python-uv", "python-plain", "npm", "bun", "pnpm", "go", "rust", "container-run"})
# Flags --cmd replaces (the step's own checks / scripts / script).
_TARGETED_DROP = ("--run", "--checks", "--scripts")
MAX_SRC_BYTES = runner.MAX_SRC
QUEUE_SLACK_S = 300  # time a pipeline may wait for an agent on top of its run time limit
POLL_S = 10.0
DONE = {"success", "failure", "error", "killed", "declined", "skipped", "canceled"}
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# ``${NAME}`` and bash's case modification without a pattern: ``${NAME,,}`` (all lower), ``${NAME^^}``
# (all upper), ``${NAME,}`` / ``${NAME^}`` (first character). Raybird-Controller and MHDT lowercase
# ``${CI_REPO_NAME,,}`` in their steps.
_BRACED = re.compile(r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)(?P<case>,,|\^\^|,|\^)?")
_CASE = {
    None: lambda v: v,
    ",,": str.lower,
    "^^": str.upper,
    ",": lambda v: v[:1].lower() + v[1:],
    "^": lambda v: v[:1].upper() + v[1:],
}


class VerifyRefused(Exception):
    """The request cannot run in Dagger as asked (exit 3): the message says why and what to do."""


@dataclass
class PlannedStep:
    name: str
    commands: list[list[str]]
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class Plan:
    repo: str
    sha: str
    workflow: str
    config_source: str
    steps: list[PlannedStep]
    skipped: list[tuple[str, str]]


# ------------------------------------------------------------------ the workflow file
def _git(clone: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603
        ["git", *gitsafe.GIT_HARDEN, "-C", str(clone), *args],
        capture_output=True,
        check=False,
        timeout=60,
        env={"PATH": "/usr/local/bin:/usr/bin:/bin", "GIT_TERMINAL_PROMPT": "0", "HOME": "/nonexistent"},
    )


def _candidates(workflow: str) -> list[str]:
    if workflow in ("", "."):
        return [".woodpecker.yaml", ".woodpecker.yml"]
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", workflow):
        raise VerifyRefused(f"bad workflow name {workflow!r}")
    return [f".woodpecker/{workflow}.yaml", f".woodpecker/{workflow}.yml"]


def read_workflow(clone: Path, workflow: str, config: str = "base") -> tuple[dict[str, Any], str]:
    """The workflow document and where it came from. ``base``: the default branch as cloned
    (``origin/HEAD``; what a PR's CI runs, app.wpconfig), falling back to the working tree when
    the base has no such file; ``worktree``: the clone's working tree (a change to the workflow
    itself, which only takes effect after merge)."""
    paths = _candidates(workflow)
    if config == "base":
        ref = _git(clone, "rev-parse", "--verify", "-q", "refs/remotes/origin/HEAD")
        if ref.returncode == 0:
            for p in paths:
                r = _git(clone, "show", f"refs/remotes/origin/HEAD:{p}")
                if r.returncode == 0:
                    return _load_yaml(r.stdout.decode("utf-8", "replace"), p), f"{p} at origin/HEAD (base branch)"
    for p in paths:
        try:
            fd = gitsafe.open_beneath(clone, p)
        except gitsafe.Unsafe:
            continue
        with os.fdopen(fd, "rb") as f:
            text = f.read(1 << 20).decode("utf-8", "replace")
        return _load_yaml(text, p), f"{p} in the working tree"
    raise VerifyRefused(f"no {paths[0]} in {clone}: nothing to verify in Dagger; push and let PR CI verify")


def _load_yaml(text: str, name: str) -> dict[str, Any]:
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise VerifyRefused(f"{name}: not valid YAML ({str(e)[:200]})") from None
    if not isinstance(doc, dict):
        raise VerifyRefused(f"{name}: not a Woodpecker workflow")
    return doc


# ------------------------------------------------------------------ one command → argv
def ci_vars(repo: str, sha: str, workflow: str, step: str) -> dict[str, str]:
    """The CI_* variables a pull_request run of ``step`` has, as far as a step argument may use them."""
    owner, name = repo.split("/", 1)
    return {
        "CI_COMMIT_SHA": sha,
        "CI_REPO": repo,
        "CI_REPO_NAME": name,
        "CI_REPO_OWNER": owner,
        "CI_PIPELINE_EVENT": "pull_request",
        "CI_PIPELINE_NUMBER": "0",
        "CI_COMMIT_PULL_REQUEST": "0",
        "CI_WORKSPACE": ".",
        "CI_WORKFLOW_NAME": workflow or "ci",
        "CI_STEP_NAME": step,
    }


def _expand(s: str, i: int, values: dict[str, str]) -> tuple[str, int]:
    """Value of the variable reference right after a ``$`` at ``s[i:]``, and the index after it."""
    case = None
    if i < len(s) and s[i] == "{":
        j = s.find("}", i)
        inner = s[i + 1 : j] if j >= 0 else s[i + 1 :]
        b = _BRACED.fullmatch(inner) if j >= 0 else None
        if b is None:
            raise VerifyRefused(
                f"unsupported expansion ${{{inner[:40]}}} "
                "(only ${NAME}, ${NAME,,}, ${NAME^^}, ${NAME,}, ${NAME^})"
            )
        name, case, end = b.group("name"), b.group("case"), j + 1
    else:
        m = _NAME.match(s, i)
        if not m:
            return "$", i
        name, end = m.group(0), m.end()
    if name not in values:
        raise VerifyRefused(
            f"the step uses ${name}, which a verify run does not have (secrets and host variables never reach it)"
        )
    return _CASE[case](values[name]), end


def unquote(word: str, values: dict[str, str]) -> str:
    """One raw word as written in the YAML (``$$`` = the shell's ``$``) → the argument ci-dagger
    receives: Woodpecker substitution, then the shell's quote removal and expansion."""
    out, quote, i, n = [], "", 0, len(word)
    while i < n:
        c = word[i]
        if c == "$":
            runtime = word[i + 1 : i + 2] == "$"
            j = i + 2 if runtime else i + 1
            if quote == "'" and runtime:
                out.append("$")  # literal in single quotes
                i = j
                continue
            val, k = _expand(word, j, values)
            out.append(val)
            i = k
            continue
        if quote == "'":
            if c == "'":
                quote = ""
            else:
                out.append(c)
        elif quote == '"':
            if c == '"':
                quote = ""
            elif c == "\\" and word[i + 1 : i + 2] in ('"', "\\", "`", "$"):
                out.append(word[i + 1])
                i += 1
            elif c == "\\" and word[i + 1 : i + 2] == "\n":
                i += 1
            else:
                out.append(c)
        elif c in "'\"":
            quote = c
        elif c == "\\":
            if word[i + 1 : i + 2] not in ("", "\n"):
                out.append(word[i + 1])
            i += 1
        else:
            out.append(c)
        i += 1
    if quote:
        raise VerifyRefused("unterminated quote")
    return "".join(out)


def command_argv(cmd: str, values: dict[str, str]) -> list[str]:
    """``ci-dagger vX.Y.Z <function> …`` (one simple command) → ``[vX.Y.Z, function, …]``."""
    simple, why = wpguard._words(str(cmd))
    if why:
        raise VerifyRefused(why)
    if len(simple) != 1:
        raise VerifyRefused("not a single ci-dagger call (several commands)")
    argv = [unquote(w, values) for w in simple[0]]
    if not argv or argv[0] != "ci-dagger":
        raise VerifyRefused(f"runs {argv[0] if argv else '?'!r}, not ci-dagger")
    argv = argv[1:]
    problem = runner.argv_problem(argv)
    if problem:
        raise VerifyRefused(problem)
    return argv


def targeted(argv: list[str], cmd: str) -> list[str]:
    """The CI step's call with its checks/scripts/--run replaced by one targeted --run command."""
    if argv[1] not in TARGETED_FUNCTIONS:
        raise VerifyRefused(
            f"--cmd needs a toolchain step (ci-dagger {', '.join(sorted(TARGETED_FUNCTIONS))}); this one is {argv[1]!r}"
        )
    if not cmd.strip() or "\x00" in cmd:
        raise VerifyRefused("empty --cmd")
    out, skip = argv[:2], False
    for a in argv[2:]:
        if skip:
            skip = False
            continue
        flag = a.split("=", 1)[0]
        if flag in _TARGETED_DROP:
            skip = "=" not in a
            continue
        out.append(a)
    out.append(f"--run={cmd}")
    problem = runner.argv_problem(out)
    if problem:
        raise VerifyRefused(problem)
    return out


def _step_env(step: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """(plain string variables a command may reference, OTEL_* variables passed to ci-dagger)."""
    values, otel = {}, {}
    for k, v in (step.get("environment") or {}).items():
        if not isinstance(v, str | int | float | bool) or isinstance(v, dict):
            continue  # from_secret: never part of a verify run
        k = str(k)
        if not _NAME.fullmatch(k) or wpguard._ENV_DENY.match(k):
            continue
        values[k] = str(v)
        if runner.ENV_KEY.fullmatch(k):
            otel[k] = str(v)
    return values, otel


def plan_steps(
    doc: dict[str, Any], repo: str, sha: str, workflow: str, *, step: str | None = None, cmd: str | None = None
) -> tuple[list[PlannedStep], list[tuple[str, str]]]:
    planned: list[PlannedStep] = []
    skipped: list[tuple[str, str]] = []
    names = []
    if not wpguard._may_run_for_pr(doc.get("when")):
        raise VerifyRefused("this workflow does not run for pull requests (only CI workflows can be verified)")
    for name, st in wpguard._steps(doc):
        names.append(name)
        if step is not None and name != step:
            continue
        why = None
        if not isinstance(st, dict):
            why = "not a step"
        elif not wpguard._may_run_for_pr(st.get("when")):
            why = "does not run for pull requests"
        elif str(st.get("image") or "bash") not in wpguard.SHELLS:
            why = f"plugin/image step ({st.get('image')})"
        cmds = st.get("commands") if isinstance(st, dict) else None
        if why is None and not cmds:
            why = "no commands"
        argvs: list[list[str]] = []
        env: dict[str, str] = {}
        if why is None:
            values, env = _step_env(st)
            values.update(ci_vars(repo, sha, workflow, name))
            try:
                argvs = [command_argv(c, values) for c in ([cmds] if isinstance(cmds, str) else list(cmds))]
                if cmd is not None:
                    if len(argvs) != 1:
                        raise VerifyRefused("--cmd needs a step with exactly one ci-dagger call")
                    argvs = [targeted(argvs[0], cmd)]
            except VerifyRefused as e:
                why = str(e)
        if why is not None:
            if step is not None:
                raise VerifyRefused(f"step {name!r}: {why}; push and let PR CI verify it")
            skipped.append((name, why))
            continue
        if not runner.STEP_NAME.fullmatch(name):
            raise VerifyRefused(f"step name {name!r} is not usable")
        planned.append(PlannedStep(name=name, commands=argvs, env=env))
    if step is not None and step not in names:
        raise VerifyRefused(f"no step {step!r} in the workflow (steps: {', '.join(names) or 'none'})")
    if cmd is not None and len(planned) > 1:
        raise VerifyRefused(f"--cmd is ambiguous: pass --step (one of {', '.join(p.name for p in planned)})")
    if not planned:
        why = "; ".join(f"{n}: {w}" for n, w in skipped) or "no steps"
        raise VerifyRefused(f"no step of this workflow can run in Dagger ({why}); push and let PR CI verify")
    return planned, skipped


def build_plan(
    clone: Path,
    repo: str,
    *,
    workflow: str = "ci",
    step: str | None = None,
    cmd: str | None = None,
    config: str = "base",
) -> Plan:
    if not (clone / ".git").exists():
        raise VerifyRefused(f"{clone} is not a git clone (./bin/lmnop clone first)")
    head = _git(clone, "rev-parse", "HEAD")
    sha = head.stdout.decode().strip() if head.returncode == 0 else ""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise VerifyRefused(f"{clone}: no HEAD commit")
    doc, source = read_workflow(clone, workflow, config)
    steps, skipped = plan_steps(doc, repo, sha, workflow, step=step, cmd=cmd)
    return Plan(repo=repo, sha=sha, workflow=workflow, config_source=source, steps=steps, skipped=skipped)


# ------------------------------------------------------------------ the source tarball
def source_tarball(clone: Path) -> bytes:
    """The clone's files as CI would see them: tracked + untracked-but-not-ignored, no ``.git``,
    no node_modules/.venv (ignored), symlinks kept as links (the runner refuses ones that leave
    the tree)."""
    r = _git(clone, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    if r.returncode != 0:
        raise VerifyRefused(f"git ls-files failed: {r.stderr.decode(errors='replace')[-300:]}")
    names = sorted({n for n in r.stdout.decode("utf-8", "surrogateescape").split("\0") if n})
    buf = io.BytesIO()
    with (
        gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=6, mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tf,
    ):
        for n in names:
            if n.split("/", 1)[0] == ".git":
                continue
            p = clone / n
            if p.is_symlink():
                # Kept as a link (never followed here); the runner's extraction refuses links
                # that leave the tree.
                ti = tarfile.TarInfo(n)
                ti.type, ti.linkname, ti.mode = tarfile.SYMTYPE, os.readlink(p), 0o777
                tf.addfile(ti)
                continue
            try:
                fd = gitsafe.open_beneath(clone, n)
            except gitsafe.Unsafe:
                continue  # deleted, a directory/submodule, or swapped for something odd
            with os.fdopen(fd, "rb") as f:
                st = os.fstat(f.fileno())
                ti = tarfile.TarInfo(n)
                ti.size, ti.mode = st.st_size, (0o755 if st.st_mode & 0o111 else 0o644)
                tf.addfile(ti, f)
            if buf.tell() > MAX_SRC_BYTES:
                raise VerifyRefused(f"the clone is larger than {MAX_SRC_BYTES >> 20} MB compressed")
    data = buf.getvalue()
    if len(data) > MAX_SRC_BYTES:
        raise VerifyRefused(f"the clone is larger than {MAX_SRC_BYTES >> 20} MB compressed")
    return data


def plan_document(plan: Plan, job: str, src_url: str, src_sha256: str, timeout_s: int, log_tail: int) -> dict:
    return {
        "v": 1,
        "job": job,
        "repo": plan.repo,
        "sha": plan.sha,
        "workflow": plan.workflow,
        "src_url": src_url,
        "src_sha256": src_sha256,
        "timeout_s": int(timeout_s),
        "log_tail": int(log_tail),
        "steps": [{"name": s.name, "commands": s.commands, "env": s.env} for s in plan.steps],
    }


# ------------------------------------------------------------------ Woodpecker
class VerifyWoodpecker(Woodpecker):
    def cancel(self, repo_id: int, number: int) -> None:
        self._req("POST", f"/repos/{repo_id}/pipelines/{number}/cancel")

    def step_log_long(self, repo_id: int, number: int, step_id: int) -> list[str]:
        out: list[str] = []
        import base64

        r = self._req("GET", f"/repos/{repo_id}/logs/{number}/{step_id}", timeout=60.0)
        for e in r.json() or []:
            d = e.get("data") if isinstance(e, dict) else None
            if isinstance(d, str):
                try:
                    out.append(base64.b64decode(d, validate=True).decode("utf-8", "replace").rstrip("\n"))
                except ValueError:
                    out.append(d)
        return out


def _find_step(p: dict) -> dict | None:
    for w in p.get("workflows") or []:
        for s in w.get("children") or []:
            if s.get("name") == VERIFY_STEP:
                return s
    return None


def report_lines(lines: list[str]) -> tuple[list[str], bool | None]:
    """The runner's section of the step log, and its verdict (None: no LMNOP-VERIFY done line)."""
    out: list[str] = []
    verdict: bool | None = None
    inside = False
    for raw in lines:
        for line in strip_ansi(raw).splitlines() or [""]:
            if line.startswith("LMNOP-VERIFY start") or line.startswith("LMNOP-VERIFY refused"):
                inside = True
            if inside:
                out.append(line)
            if line.startswith("LMNOP-VERIFY done"):
                verdict = line.strip().endswith("ok=true")
                inside = False
    if not out:
        out = [strip_ansi(x) for x in lines[-200:]]
    return out, verdict


@dataclass
class Outcome:
    code: int
    url: str
    status: str
    lines: list[str]


def run(
    settings: Settings,
    plan: Plan,
    src: bytes,
    *,
    timeout_s: int,
    log_tail: int = 400,
    s3=None,
    wp: VerifyWoodpecker | None = None,
    sleep=time.sleep,
    clock=time.monotonic,
    progress=lambda msg: print(msg, file=sys.stderr, flush=True),
) -> Outcome:
    from app.mbs.s3 import build_s3

    s3 = s3 if s3 is not None else build_s3(settings)
    if s3 is None:
        raise VerifyRefused("cicd's S3 bucket is not configured (S3_*): cannot ship the clone to the engine")
    if wp is None:
        token = settings.woodpecker_token.get_secret_value()
        if not settings.woodpecker_url or not token:
            raise VerifyRefused("WOODPECKER_URL / WOODPECKER_TOKEN not configured")
        wp = VerifyWoodpecker(settings.woodpecker_url, token, timeout=30.0)
    job = str(uuid.uuid4())
    src_key, plan_key = f"lmnop-verify/{job}/src.tar.gz", f"lmnop-verify/{job}/plan.json"
    expires = int(timeout_s + QUEUE_SLACK_S + 3600)
    sha256 = hashlib.sha256(src).hexdigest()
    s3.put(src_key, src, "application/gzip")
    doc = plan_document(plan, job, s3.presign("GET", src_key, expires), sha256, timeout_s, log_tail)
    s3.put(plan_key, json.dumps(doc).encode(), "application/json")
    from app.lmnop.collect import pipeline_url

    try:
        repo = wp.lookup(settings.lmnop_verify_repo)
        if not repo or not repo.get("id"):
            raise VerifyRefused(f"{settings.lmnop_verify_repo} is not a Woodpecker repo")
        rid = int(repo["id"])
        number = wp.create_pipeline(
            rid,
            settings.lmnop_verify_branch,
            {"LMNOP_VERIFY": job, "LMNOP_VERIFY_PLAN": s3.presign("GET", plan_key, expires)},
        )
        if number is None:
            raise VerifyRefused(
                f"Woodpecker filtered the verify pipeline (.woodpecker/lmnop-verify.yaml missing on "
                f"{settings.lmnop_verify_repo}@{settings.lmnop_verify_branch}?)"
            )
        url = pipeline_url(settings, rid, int(number))
        progress(f"lmnop verify: Roadrunner pipeline {url} (job {job})")
        start = clock()
        deadline = start + timeout_s + QUEUE_SLACK_S
        status, last_note = "pending", start
        timed_out = False
        while True:
            p = wp.pipeline(rid, int(number)) or {}
            status = str(p.get("status") or "pending")
            if status in DONE:
                break
            now = clock()
            if now >= deadline:
                timed_out = True
                try:
                    wp.cancel(rid, int(number))
                except WoodpeckerError as e:
                    progress(f"lmnop verify: cancel failed: {e}")
                break
            if now - last_note >= 60:
                progress(f"lmnop verify: {status} ({int(now - start)} s)")
                last_note = now
            sleep(POLL_S)
        lines: list[str] = []
        verdict: bool | None = None
        settle_until = clock() + 30
        while True:
            st = _find_step(wp.pipeline(rid, int(number)) or {})
            if st and st.get("id") is not None:
                try:
                    lines, verdict = report_lines(wp.step_log_long(rid, int(number), int(st["id"])))
                except WoodpeckerError as e:
                    lines = [f"(step log unreadable: {e})"]
            if verdict is not None or timed_out or clock() >= settle_until:
                break
            sleep(3)
        if timed_out:
            return Outcome(124, url, "timed out", lines)
        if verdict is True and status == "success":
            return Outcome(0, url, "passed", lines)
        if any(x.startswith("LMNOP-VERIFY refused") for x in lines):
            return Outcome(3, url, "refused by the runner", lines)
        return Outcome(1, url, "failed" if verdict is False else f"failed ({status})", lines)
    finally:
        for k in (plan_key, src_key):
            try:
                s3.delete(k)
            except Exception:  # noqa: BLE001 - best effort; the objects expire with the bucket lifecycle
                pass
