"""agents/lmnop/bin/exec-guard — the LMNOP worker's PreToolUse Bash hook: repository code, test
runners, builds, package managers, containers and database clients are refused on the LMNOP host
(2026-11-11: a worker's local pytest TRUNCATEd cicd's production database); git, reading and
editing files and ./bin/lmnop stay allowed. Also: the sandbox config wires it, and fails closed."""

from __future__ import annotations

import json
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
AGENT = REPO / "agents" / "lmnop"
GUARD = AGENT / "bin" / "exec-guard"


def _load():
    loader = SourceFileLoader("lmnop_exec_guard", str(GUARD))
    mod = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(mod)
    return mod


guard = _load()
CWD = str(AGENT)

BLOCKED = [
    # the incident and its cousins
    "cd /var/tmp/lmnop/9/Exowatt-Labs__ExoLoop && pytest -q",
    "pytest tests/test_x.py",
    "python -m pytest -x",
    "python3 -m pytest",
    "python3.12 -c 'import app'",
    "uv run pytest tests/",
    "uv sync",
    "uvx ruff check .",
    "pip install -e .",
    "alembic upgrade head",
    "tox -e py312",
    "npm test",
    "npm ci",
    "npx jest --maxWorkers=1",
    "npx vitest run",
    "pnpm -r test",
    "yarn test",
    "bun test",
    "node scripts/build.js",
    "jest src/a.test.ts",
    "vitest",
    "cargo test",
    "go test ./...",
    "make test",
    "./gradlew test",
    "docker compose up -d",
    "podman run x",
    "psql -h postgresql.example.internal",
    "createdb -w scratch",
    "pg_dump cicd",
    "dagger call test",
    "ci-dagger v0.9.0 python-uv --src=.",
    # wrappers, chains, substitutions, scripts
    "FOO=1 pytest",
    "env -i PATH=/usr/bin pytest",
    "timeout 600 pytest -x",
    "nice -n 10 npm test",
    "nohup npm test &",
    "true && npx vitest",
    "git status; pytest",
    "ls | xargs -n1 pytest",
    "find . -name '*_test.py' -exec python {} \\;",
    "bash -c 'pytest -q'",
    'sh -c "npm test"',
    "bash -lc 'cd x && make'",
    "eval 'npm test'",
    "echo $(pytest)",
    'echo "$(npm test)"',
    "echo `pytest`",
    "cat <(pytest)",
    "if true; then pytest; fi",
    "for d in a b; do (cd $d && npm test); done",
    "{ pytest; }",
    "cat > /tmp/x <<EOF\n$(pytest)\nEOF",
    "bash run-tests.sh",
    "bash",
    "scripts/test.sh",
    "./node_modules/.bin/jest",
    "/var/tmp/lmnop/1/repo/bin/run",
    "/usr/bin/python3 x.py",
    "source .venv/bin/activate",
    ". .venv/bin/activate",
    "git bisect run pytest",
    "git -c alias.t='!pytest' t",
    "git -c core.fsmonitor=./x status",
    "git config core.hooksPath .githooks",
    "git rebase -x 'npm test' HEAD~2",
    "git submodule foreach 'npm ci'",
    "sudo -u app cat /etc/cicd/cicd.env",
    "flock /tmp/l pytest",
    "PGPASSWORD=x psql",
    "ssh pve-01 true",
]

ALLOWED = [
    "./bin/lmnop clone Exowatt-Labs/eyeinthesky /var/tmp/lmnop/1/Exowatt-Labs__eyeinthesky",
    './bin/lmnop verify /var/tmp/lmnop/1/x Exowatt-Labs/x --step backend --cmd "uv run pytest tests/test_a.py -q"',
    "./bin/lmnop verify /var/tmp/lmnop/1/x Exowatt-Labs/x --cmd 'for i in $(seq 20); do npx jest a.test.ts; done'",
    "timeout 1500 ./bin/lmnop verify /var/tmp/lmnop/1/x Exowatt-Labs/x",
    f"{AGENT}/bin/lmnop run-log --run-id 1 'x: verify passed'",
    "git -C /var/tmp/lmnop/1/x status",
    "git -C /var/tmp/lmnop/1/x diff --stat",
    "git -C /var/tmp/lmnop/1/x add -A && git -C /var/tmp/lmnop/1/x commit -m 'test: make pytest fixture deterministic'",
    "git log --oneline -5",
    "cat README.md",
    "grep -rn 'pytest' --include=*.toml .",
    "sed -n 1,80p tests/conftest.py",
    "head -50 package.json | jq .scripts",
    "ls -la /var/tmp/lmnop/1",
    "mkdir -p /var/tmp/lmnop/12",
    "rm -rf /var/tmp/lmnop/12/Exowatt-Labs__x",
    "date -u",
    "wc -l src/*.ts",
    "find . -name '*.py' | head",
    "command -v pytest",
    "echo 'npm test' > /var/tmp/lmnop/1/notes.md",
    "cat > /var/tmp/lmnop/1/body.md <<'EOF'\n## Verification\n$(pytest) ran in Dagger\nEOF",
    "diff -u a.py b.py 2>/dev/null || true",
    'printf "%s\\n" "$(date -u +%F)"',
]


@pytest.mark.parametrize("cmd", BLOCKED)
def test_blocked(cmd: str):
    assert guard.check(cmd, CWD), cmd


@pytest.mark.parametrize("cmd", ALLOWED)
def test_allowed(cmd: str):
    assert guard.check(cmd, CWD) is None, (cmd, guard.check(cmd, CWD))


def _hook(payload: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603
        [sys.executable, str(GUARD)], input=payload, capture_output=True, text=True, timeout=30, check=False
    )


def test_hook_protocol_denies_with_the_way_out():
    r = _hook(json.dumps({"tool_name": "Bash", "tool_input": {"command": "pytest -q"}, "cwd": CWD}))
    assert r.returncode == 0
    out = json.loads(r.stdout)["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse" and out["permissionDecision"] == "deny"
    assert "./bin/lmnop verify" in out["permissionDecisionReason"]


def test_hook_protocol_allows_silently_and_ignores_other_tools():
    r = _hook(json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}, "cwd": CWD}))
    assert r.returncode == 0 and r.stdout == ""
    r = _hook(json.dumps({"tool_name": "Read", "tool_input": {"file_path": "/x"}}))
    assert r.returncode == 0 and r.stdout == ""


def test_hook_fails_closed_on_garbage():
    r = _hook("not json")
    assert r.returncode == 2 and "refusing" in r.stderr


def test_the_guard_is_wired_in_managed_and_project_settings():
    managed = json.loads((AGENT / "sandbox" / "managed-settings.json").read_text())
    [entry] = managed["hooks"]["PreToolUse"]
    assert entry["matcher"] == "Bash"
    assert entry["hooks"][0]["command"] == "/usr/local/libexec/lmnop/exec-guard || exit 2"
    project = json.loads((AGENT / ".claude" / "settings.json").read_text())
    [entry] = project["hooks"]["PreToolUse"]
    assert entry["matcher"] == "Bash" and "bin/exec-guard" in entry["hooks"][0]["command"]


@pytest.mark.parametrize(("project_dir", "cmd", "rc", "denied"), [
    (str(AGENT), "npm test", 0, True),
    (str(AGENT), "git status", 0, False),
    ("/nonexistent", "git status", 2, False),  # no guard found: fail closed (blocking error)
])  # fmt: skip
def test_project_hook_command(project_dir, cmd, rc, denied):
    command = json.loads((AGENT / ".claude" / "settings.json").read_text())["hooks"]["PreToolUse"][0]["hooks"][0][
        "command"
    ]
    if project_dir == "/nonexistent" and Path("/opt/cicd/agents/lmnop/bin/exec-guard").exists():
        pytest.skip("the deployed guard exists on this host")
    r = subprocess.run(  # noqa: S603
        ["/bin/bash", "-c", command],
        input=json.dumps({"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": CWD}),
        env={"PATH": f"{Path(sys.executable).parent}:/usr/local/bin:/usr/bin:/bin", "CLAUDE_PROJECT_DIR": project_dir},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert r.returncode == rc
    assert ('"deny"' in r.stdout) is denied
