"""LMNOP verify runner: the trusted half of `lmnop verify` that runs on a Roadrunner engine VM.

`.woodpecker/lmnop-verify.yaml` (cicd@main, a *manual* pipeline) embeds this file verbatim as a
heredoc (tests/test_lmnop_verify.py keeps the two identical), so the code that runs on the engine
VM is always cicd's reviewed main, never the clone's. Stdlib only, and no dollar sign or backslash
anywhere (Woodpecker's compile-time substitution rewrites both).

It reads the plan cicd uploaded (LMNOP_VERIFY = job id, LMNOP_VERIFY_PLAN = presigned HTTPS URL),
downloads the clone's source tarball (sha256-checked, extracted with tarfile's "data" filter: no
absolute paths, no links out of the tree), re-checks every ci-dagger argument against the same
allowlists as the CLI, and runs each planned step as `ci-dagger <vX.Y.Z> <function> …` in a fresh
environment: no Woodpecker/agent variables, no secrets, CI_PIPELINE_EVENT=pull_request so the
engine-VM wrapper sends the run to the PR engine with the read-only dependency cache. Steps run in
parallel (as in CI), each bounded by `timeout`; output is printed between LMNOP-VERIFY markers.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request

ALLOWED_FUNCTIONS = frozenset(
    {"ci", "python-uv", "python-plain", "npm", "bun", "pnpm", "go", "rust", "container-run", "security-scan"}
)
HOST_REFS = frozenset(
    {
        "file:///etc/woodpecker/kache.env",  # the wrapper swaps in kache-ro.env for pull_request runs
        "file:///etc/woodpecker/kache-ro.env",
        "file:///etc/woodpecker/pg-ci-test-url",
        "file:///etc/woodpecker/zot-ci-cache",
        "file:///etc/woodpecker/zot-ci-cache-ro",
    }
)
SCHEME = re.compile(r"(?i)(?:file|env|cmd|unix|tcp|udp|npipe|ssh|op|vault|libsecret|git)://")
VERSION = re.compile(r"v[0-9]+[.][0-9]+[.][0-9]+")
JOB = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
STEP_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
ENV_KEY = re.compile(r"OTEL_[A-Z0-9_]+")
# ci-dagger string arguments that are commands run inside the container (all versions).
CONTAINER_COMMAND_FLAGS = frozenset({"--run", "--checks", "--scripts"})
# No backslash or dollar sign may appear in this file: Woodpecker's compile-time substitution
# rewrites both in the embedded copy (a doubled backslash came out single on 2026-11-11).
NUL, NL, BACKSLASH = chr(0), chr(10), chr(92)
MAX_PLAN = 1 << 20
MAX_SRC = 256 << 20
MAX_TIMEOUT_S = 3600
# The engine-VM wrapper (proxmox-management deploy/woodpecker/ci-dagger); tests point it at a fake.
CI_DAGGER = "ci-dagger"


class Refused(Exception):
    pass


def argv_problem(argv: list) -> str | None:
    """Why this ci-dagger argv may not run on the engine VM host, or None (same rules as the CLI)."""
    if not isinstance(argv, list) or len(argv) < 2 or not all(isinstance(a, str) for a in argv):
        return "not a ci-dagger argument list"
    if not VERSION.fullmatch(argv[0]):
        return "ci-dagger without a pinned vX.Y.Z version"
    if argv[1] not in ALLOWED_FUNCTIONS:
        return "ci-dagger function " + repr(argv[1]) + " is not a build/test function"
    for a in argv[2:]:
        if NUL in a:
            return "argument with a NUL byte"
        if a.split("=", 1)[0] in CONTAINER_COMMAND_FLAGS:
            continue  # shell text run inside the step's container, never resolved on this host
        for m in SCHEME.finditer(a):
            if a[m.start() :] not in HOST_REFS:
                return "host reference " + repr(a[:120]) + " (only the CI-shared read-only ones)"
        value = a.split("=", 1)[1] if a.startswith("--") and "=" in a else a
        if value.startswith(("/", "~")) or ".." in value.replace(BACKSLASH, "/").split("/"):
            return "host path " + repr(a[:120]) + " (only paths inside the checkout)"
    return None


def fetch(url: str, limit: int) -> bytes:
    if not url.startswith("https://"):
        raise Refused("plan/source URL is not https")
    with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310 (scheme checked above)
        data = r.read(limit + 1)
    if len(data) > limit:
        raise Refused("download larger than " + str(limit) + " bytes")
    return data


def load_plan(job: str, plan_url: str) -> dict:
    if not JOB.fullmatch(job or ""):
        raise Refused("LMNOP_VERIFY is not a job id")
    plan = json.loads(fetch(plan_url, MAX_PLAN))
    if not isinstance(plan, dict) or plan.get("v") != 1 or plan.get("job") != job:
        raise Refused("plan does not belong to this job")
    steps = plan.get("steps")
    if not isinstance(steps, list) or not steps:
        raise Refused("plan has no steps")
    for st in steps:
        if not isinstance(st, dict) or not STEP_NAME.fullmatch(str(st.get("name") or "")):
            raise Refused("plan step without a valid name")
        cmds = st.get("commands")
        if not isinstance(cmds, list) or not cmds:
            raise Refused("plan step " + st["name"] + " has no commands")
        for argv in cmds:
            why = argv_problem(argv)
            if why:
                raise Refused("step " + st["name"] + ": " + why)
        env = st.get("env") or {}
        if not isinstance(env, dict) or not all(
            ENV_KEY.fullmatch(str(k)) and isinstance(v, str) for k, v in env.items()
        ):
            raise Refused("step " + st["name"] + ": only OTEL_* environment")
    if not re.fullmatch(r"[0-9a-f]{64}", str(plan.get("src_sha256") or "")):
        raise Refused("plan without a source checksum")
    if not re.fullmatch(r"[0-9a-f]{7,40}", str(plan.get("sha") or "")):
        raise Refused("plan without a commit sha")
    return plan


def extract(src: bytes, dest: str) -> None:
    with tarfile.open(fileobj=io.BytesIO(src), mode="r:gz") as tf:
        tf.extractall(dest, filter="data")


def base_env(plan: dict) -> dict:
    home = pwd.getpwuid(os.getuid()).pw_dir
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": home,
        "LANG": "C.UTF-8",
        # The engine-VM wrapper: PR engine + read-only cache identity, content-only cache keys.
        "CI_PIPELINE_EVENT": "pull_request",
        "CI_DAGGER_NORMALIZE_MTIME": "1",
        # Traces belong to this cicd pipeline (the console maps repo + pipeline number).
        "CI_REPO": "exowatt-oss/cicd",
        "CI_REPO_NAME": "cicd",
        "CI_PIPELINE_NUMBER": os.environ.get("CI_PIPELINE_NUMBER", "0"),
        "CI_WORKFLOW_NAME": "lmnop-verify",
        "CI_COMMIT_SHA": str(plan["sha"]),
    }


def run_step(st: dict, tree: str, env: dict, deadline: float, out_path: str) -> tuple[int, float]:
    t0 = time.monotonic()
    rc = 0
    with open(out_path, "wb") as out:
        for argv in st["commands"]:
            left = int(deadline - time.monotonic())
            if left <= 5:
                out.write(("lmnop-verify: time limit reached before this command" + NL).encode())
                return 124, time.monotonic() - t0
            out.write(("+ ci-dagger " + " ".join(argv[:2]) + " ..." + NL).encode())
            out.flush()
            rc = subprocess.call(
                ["timeout", "--kill-after=30", str(left), CI_DAGGER, *argv],
                cwd=tree,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
            )
            if rc != 0:
                break
    return rc, time.monotonic() - t0


def tail(path: str, n: int) -> list[str]:
    with open(path, "rb") as f:
        lines = f.read().decode("utf-8", "replace").splitlines()
    if len(lines) > n:
        return ["... (" + str(len(lines) - n) + " earlier lines cut)", *lines[-n:]]
    return lines


def main() -> int:
    job = os.environ.get("LMNOP_VERIFY", "")
    try:
        plan = load_plan(job, os.environ.get("LMNOP_VERIFY_PLAN", ""))
        src = fetch(str(plan.get("src_url") or ""), MAX_SRC)
        if hashlib.sha256(src).hexdigest() != plan["src_sha256"]:
            raise Refused("source tarball checksum mismatch")
    except (Refused, ValueError, OSError) as e:
        print("LMNOP-VERIFY refused " + str(e), flush=True)
        return 2
    timeout_s = max(60, min(int(plan.get("timeout_s") or 1200), MAX_TIMEOUT_S))
    deadline = time.monotonic() + timeout_s
    work = tempfile.mkdtemp(prefix="lmnop-verify-")
    try:
        tree = os.path.join(work, "src")
        os.mkdir(tree)
        try:
            extract(src, tree)
        except (tarfile.TarError, OSError) as e:
            print("LMNOP-VERIFY refused unsafe or broken source tarball: " + str(e), flush=True)
            return 2
        steps = plan["steps"]
        print(
            "LMNOP-VERIFY start job="
            + job
            + " repo="
            + str(plan.get("repo"))
            + " sha="
            + str(plan["sha"])
            + " host="
            + socket.gethostname()
            + " steps="
            + ",".join(s["name"] for s in steps)
            + " timeout_s="
            + str(timeout_s),
            flush=True,
        )
        env0 = base_env(plan)
        results: dict = {}
        threads = []

        def go(st: dict) -> None:
            env = dict(env0)
            env.update(st.get("env") or {})
            out = os.path.join(work, st["name"] + ".log")
            results[st["name"]] = (*run_step(st, tree, env, deadline, out), out)

        for st in steps:
            t = threading.Thread(target=go, args=(st,), daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join(timeout_s + 120)
        ok = True
        n_tail = max(50, min(int(plan.get("log_tail") or 400), 3000))
        for st in steps:
            rc, secs, out = results.get(st["name"], (125, 0.0, ""))
            ok = ok and rc == 0
            print("LMNOP-VERIFY step=" + st["name"] + " exit=" + str(rc) + " seconds=" + str(int(secs)), flush=True)
            for line in tail(out, n_tail if rc else min(n_tail, 80)) if out else []:
                print(line, flush=False)
            sys.stdout.flush()
            print("LMNOP-VERIFY end step=" + st["name"], flush=True)
        print("LMNOP-VERIFY done ok=" + ("true" if ok else "false"), flush=True)
        return 0 if ok else 1
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
