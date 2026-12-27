"""The LMNOP sandbox's host-side pieces (agents/lmnop/bin + agents/lmnop/sandbox): the sudoers
env_keep lists let the model gateway settings through to the worker and no app credential; the
worker's ./bin/lmnop reaches the CLI only via sudo to bin/lmnop-priv; lmnop-priv loads the app's
settings from the env file into the CLI process only; the scripts refuse the wrong user and fail
closed. (The live proof is bin/sandbox-check, run as the worker on the CT.)"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

from app.config import Settings

REPO = Path(__file__).resolve().parents[2]
AGENT = REPO / "agents" / "lmnop"
BIN = AGENT / "bin"
SUDOERS = (AGENT / "sandbox" / "lmnop-sandbox.sudoers").read_text()


def _env_keep(cmd: str) -> list[str]:
    [line] = [x for x in SUDOERS.splitlines() if x.startswith(f"Defaults!/opt/cicd/agents/lmnop/bin/{cmd} env_keep")]
    return re.search(r'env_keep = "([^"]*)"', line).group(1).split()


def _kept(patterns: list[str], name: str) -> bool:
    return any(name == p or (p.endswith("*") and name.startswith(p[:-1])) for p in patterns)


SECRETS = [
    "DATABASE_URL", "CICD_TEST_DATABASE_URL", "PGPASSWORD", "PGHOST", "WOODPECKER_TOKEN", "S3_SECRET_ACCESS_KEY",
    "S3_ACCESS_KEY_ID", "SLACK_BOT_TOKEN", "GITHUB_BOT_TOKEN", "LMNOP_APP_KEY_B64", "FAILSAFE_APP_KEY_B64",
    "SCALESET_TOKEN", "SWITCHYARD_READ_TOKEN", "PR_REVIEWER_STATS_TOKEN", "LLM_API_KEY", "LMNOP_CLI_ENV_FILE",
    "SECRETS_TOKEN", "DD_API_KEY", "AWS_SECRET_ACCESS_KEY",
]  # fmt: skip


def test_worker_env_keep_carries_the_model_gateway_and_no_credential():
    keep = _env_keep("as-worker")
    for need in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "ANTHROPIC_DEFAULT_OPUS_MODEL", "CLAUDE_CODE_EFFORT_LEVEL",
                 "AGENT_NAME", "AGENT_MANIFEST_PATH", "AGENT_TRIGGER", "LMNOP_RUN_ID", "LMNOP_PARALLEL"):  # fmt: skip
        assert _kept(keep, need), need
    for secret in SECRETS:
        assert not _kept(keep, secret), secret
    # No app setting at all crosses, except the run's parallelism.
    leaked = {f.upper() for f in Settings.model_fields if _kept(keep, f.upper())}
    assert leaked == {"LMNOP_PARALLEL"}


def test_cli_env_keep_is_the_run_context_only():
    keep = _env_keep("lmnop-priv")
    assert keep == ["LMNOP_RUN_ID", "LMNOP_PARALLEL", "AGENT_RUN_*"]
    for secret in SECRETS:
        assert not _kept(keep, secret), secret


def test_sudoers_rules_name_the_scripts_in_this_repo():
    rules = re.findall(r"^(\w+) ALL=\((\w+)\) NOPASSWD: (\S+)$", SUDOERS, re.M)
    assert rules == [
        ("app", "lmnop", "/opt/cicd/agents/lmnop/bin/as-worker"),
        ("lmnop", "app", "/opt/cicd/agents/lmnop/bin/lmnop-priv"),
    ]
    for _u, _r, path in rules:
        assert (BIN / Path(path).name).is_file() and os.access(BIN / Path(path).name, os.X_OK)
    assert "!use_pty" in SUDOERS


@pytest.mark.parametrize(
    "script", ["tick", "lmnop", "lmnop-priv", "as-worker", "sandbox-check", "install-sandbox", "install-caps",
               "clean-worker-env"]
)  # fmt: skip
def test_scripts_parse(script: str):
    r = subprocess.run(["bash", "-n", str(BIN / script)], capture_output=True, text=True, timeout=10, check=False)  # noqa: S603, S607
    assert r.returncode == 0, r.stderr


def _fake_bin(tmp_path: Path, **scripts: str) -> Path:
    d = tmp_path / "fakebin"
    d.mkdir(exist_ok=True)
    for name, body in scripts.items():
        p = d / name
        p.write_text("#!/usr/bin/env bash\n" + body)
        p.chmod(0o755)
    return d


def test_the_worker_reaches_the_cli_only_through_sudo(tmp_path: Path):
    capture = tmp_path / "sudo-args"
    fake = _fake_bin(
        tmp_path,
        id='if [ "$1" = -un ]; then echo lmnop; else /usr/bin/id "$@"; fi\n',
        sudo=f'printf "%s\\n" "$@" > {capture}\n',
        uv="echo 'uv must not run as the worker' >&2; exit 99\n",
    )
    r = subprocess.run(  # noqa: S603
        [str(BIN / "lmnop"), "verify", "/var/tmp/lmnop/1/x", "Exowatt-Labs/x", "--cmd", "pytest -q"],
        env={"PATH": f"{fake}:/usr/bin:/bin", "LMNOP_RUN_ID": "5"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    owner = (BIN / "lmnop-priv").owner()
    assert capture.read_text().splitlines() == [
        "-n", "-u", owner, "--", str(BIN / "lmnop-priv"), "verify", "/var/tmp/lmnop/1/x", "Exowatt-Labs/x", "--cmd",
        "pytest -q",
    ]  # fmt: skip


def test_lmnop_priv_hands_the_cli_the_env_file_not_the_environment(tmp_path: Path):
    env_file = tmp_path / "cicd.env"
    env_file.write_text('DATABASE_URL="postgresql://app:secret@db/cicd"\n')
    # A copy of lmnop-priv next to a fake `lmnop` (it execs "$here/lmnop") that records its env.
    d = tmp_path / "bin"
    d.mkdir()
    (d / "lmnop-priv").write_text((BIN / "lmnop-priv").read_text())
    (d / "lmnop-priv").chmod(0o755)
    capture = tmp_path / "cli-env"
    (d / "lmnop").write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s|%s|%s|%s|%s|%s\\n" "$LMNOP_CLI_ENV_FILE" "$LMNOP_SANDBOXED" "$LMNOP_WORK_ROOT" '
        f'"${{DATABASE_URL:-unset}}" "$(umask)" "$*" > {capture}\n'
    )
    (d / "lmnop").chmod(0o755)
    r = subprocess.run(  # noqa: S603
        [str(d / "lmnop-priv"), "run-log", "--run-id", "1", "x"],
        env={"PATH": "/usr/bin:/bin", "LMNOP_PRIV_ENV_FILE": str(env_file), "DATABASE_URL": "postgresql://inherited"},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert r.returncode == 0, r.stderr
    # The DATABASE_URL here is whatever sudo let through (nothing, in production): bin/lmnop then
    # loads it from LMNOP_CLI_ENV_FILE itself (test_lmnop_worker_env).
    assert capture.read_text().strip().split("|") == [
        str(env_file),
        "1",
        "/var/tmp/lmnop",
        "postgresql://inherited",
        "0007",
        "run-log --run-id 1 x",
    ]


def test_lmnop_priv_refuses_a_missing_env_file(tmp_path: Path):
    r = subprocess.run(  # noqa: S603
        [str(BIN / "lmnop-priv"), "schedule"],
        env={"PATH": "/usr/bin:/bin", "LMNOP_PRIV_ENV_FILE": str(tmp_path / "nope")},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert r.returncode == 2 and "unreadable" in r.stderr


def test_as_worker_and_sandbox_check_refuse_the_wrong_user():
    if os.environ.get("USER") == "lmnop":
        pytest.skip("running as the worker")
    r = subprocess.run([str(BIN / "as-worker"), "true"], capture_output=True, text=True, timeout=30, check=False)  # noqa: S603
    assert r.returncode == 2 and "must run as the lmnop worker user" in r.stderr
    env = {"PATH": "/usr/bin:/bin", "LMNOP_SANDBOX_DB_HOSTS": "127.0.0.1"}
    r = subprocess.run([str(BIN / "sandbox-check")], env=env, capture_output=True, text=True, timeout=60, check=False)  # noqa: S603
    assert r.returncode != 0 and "FAIL  running as" in r.stdout


def test_install_sandbox_needs_root():
    if os.geteuid() == 0:
        pytest.skip("running as root")
    r = subprocess.run([str(BIN / "install-sandbox")], capture_output=True, text=True, timeout=30, check=False)  # noqa: S603
    assert r.returncode == 2 and "run as root" in r.stderr


def test_firewall_template_blocks_only_the_worker():
    nft = (AGENT / "sandbox" / "lmnop-sandbox.nft.in").read_text()
    assert 'meta skuid "lmnop" jump worker' in nft
    assert "tcp dport { 5432-5439, 6432-6439 } reject" in nft
    assert "@DB_V4@" in nft and "@DB_V6@" in nft
    # Nothing in the base chain may reject (it sees every user's packets).
    base = nft[nft.index("chain output") : nft.index("chain worker")]
    assert "reject" not in base.replace("# ", "")
