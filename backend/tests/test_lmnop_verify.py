"""`lmnop verify` (app.lmnop.verify + the trusted runner app.lmnop.verify_runner embedded in
.woodpecker/lmnop-verify.yaml): a clone's own Roadrunner CI steps, or one targeted command in a
step's toolchain, planned here from the repo's .woodpecker yaml and run in Dagger on the engine VMs
with nothing of any host environment. Covers the plan (allowlists, base-branch config, --cmd), the
source tarball, the runner's environment isolation and checks, and the dispatch/poll/report loop."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import textwrap
from pathlib import Path

import pytest
import yaml

from app.config import Settings
from app.lmnop import verify
from app.lmnop import verify_runner as runner

REPO = Path(__file__).resolve().parents[2]
WP = REPO / ".woodpecker"
needs_git = pytest.mark.skipif(not shutil.which("git"), reason="needs git")
# ci-dagger's source for cicd's own CI leaves .woodpecker/ out; `task test` checks these locally.
needs_wp = pytest.mark.skipif(not (WP / "lmnop-verify.yaml").exists(), reason=".woodpecker/ not in this source tree")

CI_YAML = textwrap.dedent(
    """\
    when:
      - event: pull_request
      - event: [push, manual]
        branch: main
    steps:
      - name: backend
        image: bash
        environment:
          OTEL_EXPORTER_OTLP_LOGS_ENDPOINT: http://192.0.2.43:4318/v1/logs
          API_TOKEN:
            from_secret: api_token
        commands:
          - >-
            ci-dagger v0.9.0 python-uv --src=. --repo=demo --dir=backend
            --checks=ruff,ruff-format --apt=postgresql-client
            --run='db="$${CI_DATABASE_NAME}_test"; createdb "$$db"; uv run pytest'
            --pg-admin-url=file:///etc/woodpecker/pg-ci-test-url --sha="$$CI_COMMIT_SHA"
            --dep-cache=registry.example.com/cache
            --dep-cache-password=file:///etc/woodpecker/zot-ci-cache
      - name: frontend
        image: bash
        commands:
          - ci-dagger v0.9.0 npm --src=. --repo=demo --dir=frontend --scripts=build,test
      - name: notify
        image: woodpeckerci/plugin-slack
        settings: {channel: ci}
      - name: release
        image: bash
        when:
          - event: push
            branch: main
        commands:
          - ci-dagger v0.9.0 release --src=. --repo=demo --sha=$$CI_COMMIT_SHA
    """
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603
        ["git", *args], cwd=cwd, check=True, capture_output=True, timeout=60,
        env={"PATH": os.environ["PATH"], "HOME": str(cwd), "GIT_TERMINAL_PROMPT": "0", "GIT_AUTHOR_NAME": "t",
             "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@x"},
    )  # fmt: skip


@pytest.fixture()
def clone(tmp_path: Path) -> Path:
    """A clone like `lmnop clone` makes: origin/HEAD at the base branch, a worker edit on top."""
    up = tmp_path / "upstream"
    (up / ".woodpecker").mkdir(parents=True)
    (up / ".woodpecker" / "ci.yaml").write_text(CI_YAML)
    (up / "backend").mkdir()
    (up / "backend" / "app.py").write_text("print('hi')\n")
    (up / ".gitignore").write_text("node_modules/\n.env\n")
    _git(up, "init", "-q", "-b", "main")
    _git(up, "add", "-A")
    _git(up, "commit", "-qm", "init")
    dest = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", f"file://{up}", str(dest))
    return dest


# ------------------------------------------------------------------ the trusted pipeline
RUNNER_SRC = Path(runner.__file__).read_text()


def test_the_runner_survives_woodpecker_substitution():
    # Woodpecker's compile-time substitution rewrites "$…" and collapses a doubled backslash in the
    # embedded copy (2026-11-11: the first live run died on a SyntaxError from that).
    assert "$" not in RUNNER_SRC
    assert chr(92) not in RUNNER_SRC


@needs_wp
def test_the_pipeline_embeds_the_runner_verbatim():
    src = RUNNER_SRC
    doc = yaml.safe_load((WP / "lmnop-verify.yaml").read_text())
    assert doc["skip_clone"] is True and doc["labels"] == {"tier": "0"}
    assert doc["when"] == [
        {"event": "manual", "branch": "main", "evaluate": 'LMNOP_VERIFY != nil && LMNOP_VERIFY != ""'}
    ]
    [step] = doc["steps"]
    assert step["name"] == verify.VERIFY_STEP and step["image"] == "bash"
    [cmd] = step["commands"]
    head, body = cmd.split("<<'PYEOF'\n", 1)
    assert head.strip() == "python3 -I -"
    assert body.rsplit("PYEOF", 1)[0] == src


@needs_wp
@pytest.mark.parametrize("name", ["ci.yaml", "deploy.yaml", "docs.yaml"])
def test_a_verify_job_never_runs_cicds_own_workflows(name):
    doc = yaml.safe_load((WP / name).read_text())
    for w in doc["when"]:
        ev = w.get("event")
        evs = [ev] if isinstance(ev, str) else list(ev or [])
        if "manual" in evs:
            assert '(LMNOP_VERIFY == nil || LMNOP_VERIFY == "")' in w["evaluate"], name
            assert '(MBS_JOB == nil || MBS_JOB == "")' in w["evaluate"], name


# ------------------------------------------------------------------ planning
@needs_git
def test_plan_runs_the_pr_steps_of_the_base_config(clone: Path):
    plan = verify.build_plan(clone, "Exowatt-Labs/demo")
    assert plan.config_source == ".woodpecker/ci.yaml at origin/HEAD (base branch)"
    assert [s.name for s in plan.steps] == ["backend", "frontend"]
    backend = plan.steps[0]
    assert backend.commands == [
        [
            "v0.9.0", "python-uv", "--src=.", "--repo=demo", "--dir=backend", "--checks=ruff,ruff-format",
            "--apt=postgresql-client", '--run=db="${CI_DATABASE_NAME}_test"; createdb "$db"; uv run pytest',
            "--pg-admin-url=file:///etc/woodpecker/pg-ci-test-url", f"--sha={plan.sha}",
            "--dep-cache=registry.example.com/cache", "--dep-cache-password=file:///etc/woodpecker/zot-ci-cache",
        ]
    ]  # fmt: skip
    # Only OTEL_* reaches ci-dagger; a from_secret value never does.
    assert backend.env == {"OTEL_EXPORTER_OTLP_LOGS_ENDPOINT": "http://192.0.2.43:4318/v1/logs"}
    assert dict(plan.skipped) == {
        "notify": "plugin/image step (woodpeckerci/plugin-slack)",
        "release": "does not run for pull requests",
    }


@needs_git
def test_the_worker_cannot_rewrite_the_base_config(clone: Path):
    (clone / ".woodpecker" / "ci.yaml").write_text(CI_YAML.replace("--scripts=build,test", "--scripts=lint"))
    assert verify.build_plan(clone, "Exowatt-Labs/demo").steps[1].commands[0][-1] == "--scripts=build,test"
    wt = verify.build_plan(clone, "Exowatt-Labs/demo", config="worktree")
    assert wt.steps[1].commands[0][-1] == "--scripts=lint" and "working tree" in wt.config_source


@needs_git
def test_targeted_cmd_keeps_the_steps_toolchain(clone: Path):
    plan = verify.build_plan(clone, "Exowatt-Labs/demo", step="backend", cmd="uv run pytest tests/test_a.py -q")
    [step] = plan.steps
    [argv] = step.commands
    assert argv[:2] == ["v0.9.0", "python-uv"] and argv[-1] == "--run=uv run pytest tests/test_a.py -q"
    assert "--apt=postgresql-client" in argv and "--pg-admin-url=file:///etc/woodpecker/pg-ci-test-url" in argv
    assert not any(a.startswith(("--checks", "--scripts")) for a in argv)
    assert sum(a.startswith("--run") for a in argv) == 1
    with pytest.raises(verify.VerifyRefused, match="ambiguous"):
        verify.build_plan(clone, "Exowatt-Labs/demo", cmd="x")
    with pytest.raises(verify.VerifyRefused, match="no step 'nope'"):
        verify.build_plan(clone, "Exowatt-Labs/demo", step="nope")
    with pytest.raises(verify.VerifyRefused, match="does not run for pull requests"):
        verify.build_plan(clone, "Exowatt-Labs/demo", step="release")


@pytest.mark.parametrize(
    ("cmd", "why"),
    [
        ("ci-dagger v0.9.0 release --src=.", "not a build/test function"),
        ("ci-dagger v0.9.0 failsafe-deploy --src=.", "not a build/test function"),
        ("ci-dagger main python-uv --src=.", "pinned"),
        ("ci-dagger v0.9.0 npm --src=/etc", "host path"),
        ("ci-dagger v0.9.0 npm --src=../other", "host path"),
        ("ci-dagger v0.9.0 npm --src=. --ssh-key=file:///etc/woodpecker/agent-secret", "host reference"),
        ("ci-dagger v0.9.0 npm --src=. --token=env://WOODPECKER_AGENT_SECRET", "host reference"),
        ("ci-dagger v0.9.0 npm --src=. --token=cmd://cat%20/etc/shadow", "host reference"),
        ("ci-dagger v0.9.0 npm --src=. --docker=unix:///run/dagger-engine/engine.sock", "host reference"),
        ('ci-dagger v0.9.0 npm --src=. --token="$$NPM_TOKEN"', "does not have"),
        ("ci-dagger v0.9.0 npm --src=. --token=$$NPM_TOKEN", "unquoted"),
        ("python3 ci.py", "not ci-dagger"),
        ("ci-dagger v0.9.0 npm --src=. && rm -rf /", "several commands"),
        ("ci-dagger v0.9.0 npm --src=$(pwd)", ""),
    ],
)
def test_command_allowlist(cmd: str, why: str):
    with pytest.raises(verify.VerifyRefused, match=why):
        verify.command_argv(cmd, verify.ci_vars("Exowatt-Labs/demo", "a" * 40, "ci", "x"))


def test_container_commands_are_not_host_paths():
    values = verify.ci_vars("Exowatt-Labs/demo", "a" * 40, "ci", "x")
    argv = verify.command_argv("ci-dagger v0.9.0 npm --src=. --run='/usr/bin/env node ../x.js file:///tmp/y'", values)
    assert argv[-1] == "--run=/usr/bin/env node ../x.js file:///tmp/y"
    assert verify.targeted(argv, "cat /etc/os-release")[-1] == "--run=cat /etc/os-release"


@pytest.mark.parametrize("ref", ["file:///etc/woodpecker/kache.env", "file:///etc/woodpecker/kache-ro.env"])
def test_kache_credentials_are_ci_shared_host_refs(ref: str):
    """ci-dagger v0.16.0 --kache: the engine-VM wrapper swaps kache.env for kache-ro.env on PR runs."""
    values = verify.ci_vars("Exowatt-Labs/demo", "a" * 40, "ci", "x")
    argv = verify.command_argv(f"ci-dagger v0.16.0 rust --src=. --kache={ref}", values)
    assert argv[-1] == f"--kache={ref}" and runner.argv_problem(argv) is None


@pytest.mark.parametrize(
    "ref", ["file:///etc/woodpecker/kache", "file:///etc/woodpecker/kache-rw.env", "file:///etc/woodpecker/agent.env"]
)
def test_other_woodpecker_files_stay_refused(ref: str):
    values = verify.ci_vars("Exowatt-Labs/demo", "a" * 40, "ci", "x")
    with pytest.raises(verify.VerifyRefused, match="host reference"):
        verify.command_argv(f"ci-dagger v0.16.0 rust --src=. --kache={ref}", values)
    assert "host reference" in runner.argv_problem(["v0.16.0", "rust", "--src=.", "--kache=" + ref])


@pytest.mark.parametrize(
    ("ref", "want"),
    [
        ("${CI_REPO_NAME}", "Raybird-Controller"),
        ("${CI_REPO_NAME,,}", "raybird-controller"),
        ("${CI_REPO_NAME^^}", "RAYBIRD-CONTROLLER"),
        ("${CI_REPO_NAME,}", "raybird-Controller"),
        ("${CI_REPO_OWNER^}", "Exowatt-Labs"),
        ("${LOWER^}", "Mhdt"),
        ("${EMPTY^^}", ""),
        ("$${CI_REPO_NAME,,}", "raybird-controller"),  # the shell's expansion ($$ in the YAML)
    ],
)
def test_case_modification_expansions(ref: str, want: str):
    """Raybird-Controller / MHDT tag images with ``${CI_REPO_NAME,,}``: substituted like bash."""
    values = verify.ci_vars("Exowatt-Labs/Raybird-Controller", "a" * 40, "ci", "x") | {"LOWER": "mhdt", "EMPTY": ""}
    argv = verify.command_argv(f'ci-dagger v0.9.0 npm --src=. --run="echo {ref}/x"', values)
    assert argv[-1] == f"--run=echo {want}/x"


@pytest.mark.parametrize(
    ("ref", "why"),
    [
        ("${CI_REPO_NAME:-x}", "unsupported expansion"),
        ("${CI_REPO_NAME:0:3}", "unsupported expansion"),
        ("${CI_REPO_NAME,,[A-Z]}", "unsupported expansion"),
        ("${CI_REPO_NAME,,,}", "unsupported expansion"),
        ("${CI_REPO_NAME~~}", "unsupported expansion"),
        ("${#CI_REPO_NAME}", "unsupported expansion"),
        ("${!CI_REPO_NAME}", "unsupported expansion"),
        ("${NPM_TOKEN,,}", "does not have"),
        ("$${HOME^^}", "does not have"),
    ],
)
def test_other_expansions_stay_refused(ref: str, why: str):
    values = verify.ci_vars("Exowatt-Labs/demo", "a" * 40, "ci", "x")
    with pytest.raises(verify.VerifyRefused, match=why):
        verify.command_argv(f'ci-dagger v0.9.0 npm --src=. --run="echo {ref}"', values)


# ------------------------------------------------------------------ the source tarball
@needs_git
def test_source_tarball_is_the_checkout_as_ci_sees_it(clone: Path, tmp_path: Path):
    secret = tmp_path / "cicd.env"
    secret.write_text("DATABASE_URL=postgresql://prod-secret@db/cicd\n")
    (clone / "backend" / "new_test.py").write_text("def test_x(): pass\n")  # untracked, not ignored
    (clone / ".env").write_text("SECRET=1\n")  # ignored
    (clone / "node_modules").mkdir()
    (clone / "node_modules" / "x.js").write_text("x")
    (clone / "leak").symlink_to(secret)  # kept as a link, never followed
    data = verify.source_tarball(clone)
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        members = {m.name: m for m in tf.getmembers()}
        assert {".gitignore", ".woodpecker/ci.yaml", "backend/app.py", "backend/new_test.py", "leak"} == set(members)
        assert members["leak"].issym() and members["leak"].linkname == str(secret)
        assert all(m.uid == 0 and m.mtime == 0 for m in members.values())
    assert b"prod-secret" not in data


# ------------------------------------------------------------------ the runner (engine VM side)
def _tar(files: dict[str, bytes], links: dict[str, str] | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, body in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(body)
            tf.addfile(ti, io.BytesIO(body))
        for name, target in (links or {}).items():
            ti = tarfile.TarInfo(name)
            ti.type, ti.linkname = tarfile.SYMTYPE, target
            tf.addfile(ti)
    return buf.getvalue()


JOB = "123e4567-e89b-42d3-a456-426614174000"


@pytest.fixture()
def engine(tmp_path: Path, monkeypatch):
    """The engine VM side: a fake `ci-dagger` that records argv, env and the tree it ran in, and
    fetch() served from memory. The step's own environment is full of credentials."""
    out = tmp_path / "calls.jsonl"
    fake = tmp_path / "ci-dagger"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"open({str(out)!r}, 'a').write(json.dumps({{'argv': sys.argv[1:], 'env': dict(os.environ),"
        " 'cwd': os.getcwd(), 'files': sorted(os.listdir('.'))}) + '\\n')\n"
        "print('ran', sys.argv[2]); sys.exit(int(os.environ.get('OTEL_FAKE_EXIT', '0')))\n"
    )
    fake.chmod(0o755)
    monkeypatch.setattr(runner, "CI_DAGGER", str(fake))
    urls: dict[str, bytes] = {}

    def fetch(url: str, limit: int) -> bytes:
        return urls[url]

    monkeypatch.setattr(runner, "fetch", fetch)
    for k, v in {
        "LMNOP_VERIFY": JOB,
        "LMNOP_VERIFY_PLAN": "https://s3/plan",
        "DATABASE_URL": "postgresql://prod-secret@db/cicd",
        "PGPASSWORD": "prod-secret",
        "WOODPECKER_TOKEN": "wp-secret",
        "CI_NETRC_PASSWORD": "gh-secret",
        "CI_COMMIT_MESSAGE": "$(rm -rf /)",
        "DAGGER_CLOUD_TOKEN": "cloud",
        "HTTPS_PROXY": "http://evil",
    }.items():
        monkeypatch.setenv(k, v)

    def calls() -> list[dict]:
        return [json.loads(x) for x in out.read_text().splitlines()] if out.exists() else []

    return urls, calls


def _plan(src: bytes, steps: list[dict]) -> dict:
    return {
        "v": 1, "job": JOB, "repo": "Exowatt-Labs/demo", "sha": "a" * 40, "workflow": "ci",
        "src_url": "https://s3/src", "src_sha256": hashlib.sha256(src).hexdigest(), "timeout_s": 120,
        "log_tail": 100, "steps": steps,
    }  # fmt: skip


def test_runner_isolates_the_environment(engine, capsys):
    urls, calls = engine
    src = _tar({"backend/app.py": b"x", "README.md": b"r"})
    argv = ["v0.9.0", "python-uv", "--src=.", "--dir=backend", "--run=uv run pytest -q"]
    urls["https://s3/src"] = src
    urls["https://s3/plan"] = json.dumps(
        _plan(src, [{"name": "backend", "commands": [argv], "env": {"OTEL_SERVICE_NAME": "x"}}])
    ).encode()
    assert runner.main() == 0
    [call] = calls()
    assert call["argv"] == argv
    assert call["files"] == ["README.md", "backend"]
    env = call["env"]
    assert env["CI_PIPELINE_EVENT"] == "pull_request" and env["CI_DAGGER_NORMALIZE_MTIME"] == "1"
    assert env["OTEL_SERVICE_NAME"] == "x" and env["CI_COMMIT_SHA"] == "a" * 40
    allowed = {"PATH", "HOME", "LANG", "CI_PIPELINE_EVENT", "CI_DAGGER_NORMALIZE_MTIME", "CI_REPO", "CI_REPO_NAME",
               "CI_PIPELINE_NUMBER", "CI_WORKFLOW_NAME", "CI_COMMIT_SHA", "OTEL_SERVICE_NAME"}  # fmt: skip
    assert set(env) - allowed <= {"PWD", "SHLVL", "_", "LC_CTYPE", "__CF_USER_TEXT_ENCODING"}
    blob = json.dumps(env)
    for secret in ("prod-secret", "wp-secret", "gh-secret", "cloud", "evil", "rm -rf"):
        assert secret not in blob
    out = capsys.readouterr().out
    assert f"LMNOP-VERIFY start job={JOB}" in out and "LMNOP-VERIFY step=backend exit=0" in out
    assert out.rstrip().endswith("LMNOP-VERIFY done ok=true")


def test_runner_reports_a_failing_step(engine, capsys):
    urls, calls = engine
    src = _tar({"a": b"x"})
    urls["https://s3/src"] = src
    urls["https://s3/plan"] = json.dumps(_plan(src, [
        {"name": "ok", "commands": [["v0.9.0", "npm", "--src=."]]},
        {"name": "bad", "commands": [["v0.9.0", "npm", "--src=."]], "env": {"OTEL_FAKE_EXIT": "3"}},
    ])).encode()  # fmt: skip
    assert runner.main() == 1
    out = capsys.readouterr().out
    assert "LMNOP-VERIFY step=bad exit=3" in out and "LMNOP-VERIFY step=ok exit=0" in out
    assert "LMNOP-VERIFY done ok=false" in out and len(calls()) == 2


@pytest.mark.parametrize(
    ("mutate", "why"),
    [
        (lambda p: p["steps"][0].update(commands=[["v0.9.0", "release", "--src=."]]), "not a build/test function"),
        (lambda p: p["steps"][0].update(commands=[["v0.9.0", "npm", "--key=file:///etc/woodpecker/agent"]]), "host"),
        (lambda p: p["steps"][0].update(env={"PATH": "/tmp"}), "only OTEL_"),
        (lambda p: p.update(job="other"), "does not belong"),
        (lambda p: p.update(src_sha256="0" * 64), "checksum"),
    ],
)
def test_runner_rechecks_the_plan(engine, capsys, mutate, why):
    urls, calls = engine
    src = _tar({"a": b"x"})
    plan = _plan(src, [{"name": "s", "commands": [["v0.9.0", "npm", "--src=."]]}])
    mutate(plan)
    urls["https://s3/src"], urls["https://s3/plan"] = src, json.dumps(plan).encode()
    assert runner.main() == 2
    assert why in capsys.readouterr().out and calls() == []


@pytest.mark.parametrize(
    "src",
    [
        _tar({"../escape": b"x"}),
        _tar({}, links={"out": "/etc/woodpecker/agent-secret"}),
        _tar({}, links={"out": "../../x"}),
    ],
)
def test_runner_refuses_a_tarball_that_leaves_its_tree(engine, capsys, src):
    urls, calls = engine
    urls["https://s3/src"] = src
    urls["https://s3/plan"] = json.dumps(
        _plan(src, [{"name": "s", "commands": [["v0.9.0", "npm", "--src=."]]}])
    ).encode()
    assert runner.main() == 2
    assert "LMNOP-VERIFY refused unsafe" in capsys.readouterr().out and calls() == []


def test_runner_only_fetches_https():
    with pytest.raises(runner.Refused):
        runner.fetch("file:///etc/passwd", 10)


# ------------------------------------------------------------------ dispatch, poll, report
class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.deleted: list[str] = []

    def put(self, key, data, content_type="application/octet-stream"):
        self.objects[key] = bytes(data)

    def presign(self, method, key, expires=7200, query=None):
        return f"https://s3.example/{key}?sig"

    def delete(self, key):
        self.deleted.append(key)


class FakeWP:
    def __init__(self, statuses: list[str], log: list[str]):
        self.statuses, self.log = list(statuses), log
        self.created: list[tuple] = []
        self.cancelled = False

    def lookup(self, full_name):
        return {"id": 61, "full_name": full_name}

    def create_pipeline(self, repo_id, branch, variables):
        self.created.append((repo_id, branch, dict(variables)))
        return 7

    def pipeline(self, repo_id, number):
        st = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return {"status": st, "workflows": [{"children": [{"name": "lmnop-verify", "id": 99}]}]}

    def cancel(self, repo_id, number):
        self.cancelled = True

    def step_log_long(self, repo_id, number, step_id):
        return self.log


def _run(statuses, log, *, timeout_s=600, clock_step=1.0):
    t = [0.0]

    def clock():
        t[0] += clock_step
        return t[0]

    settings = Settings(_env_file=None, woodpecker_public_url="https://ci.example")  # type: ignore[call-arg]
    plan = verify.Plan(repo="Exowatt-Labs/demo", sha="b" * 40, workflow="ci", config_source="x",
                       steps=[verify.PlannedStep("backend", [["v0.9.0", "npm", "--src=."]])], skipped=[])  # fmt: skip
    s3, wp = FakeS3(), FakeWP(statuses, log)
    out = verify.run(settings, plan, b"tar", timeout_s=timeout_s, s3=s3, wp=wp, sleep=lambda _s: None, clock=clock,
                     progress=lambda _m: None)  # fmt: skip
    return out, s3, wp


def test_run_dispatches_a_manual_cicd_pipeline_and_reports(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://prod-secret@db/cicd")
    log = ["noise", "LMNOP-VERIFY start job=x", "LMNOP-VERIFY step=backend exit=0 seconds=3", "ran npm",
           "LMNOP-VERIFY end step=backend", "LMNOP-VERIFY done ok=true", "after"]  # fmt: skip
    out, s3, wp = _run(["pending", "running", "success"], log)
    assert out.code == 0 and out.status == "passed" and out.url == "https://ci.example/repos/61/pipeline/7"
    assert out.lines == log[1:6]
    [(rid, branch, variables)] = wp.created
    assert (rid, branch) == (61, "main") and set(variables) == {"LMNOP_VERIFY", "LMNOP_VERIFY_PLAN"}
    job = variables["LMNOP_VERIFY"]
    plan = json.loads(s3.objects[f"lmnop-verify/{job}/plan.json"])
    assert plan["job"] == job and plan["src_sha256"] == hashlib.sha256(b"tar").hexdigest()
    assert "prod-secret" not in json.dumps(plan)
    assert sorted(s3.deleted) == sorted([f"lmnop-verify/{job}/plan.json", f"lmnop-verify/{job}/src.tar.gz"])


def test_run_failure_and_refusal():
    out, _, _ = _run(["failure"], ["LMNOP-VERIFY start job=x", "LMNOP-VERIFY done ok=false"])
    assert out.code == 1 and out.status == "failed"
    out, _, _ = _run(["failure"], ["LMNOP-VERIFY refused plan does not belong to this job"])
    assert out.code == 3


def test_run_cancels_at_its_deadline():
    out, _, wp = _run(["running"], [], timeout_s=60, clock_step=50.0)
    assert out.code == 124 and wp.cancelled
