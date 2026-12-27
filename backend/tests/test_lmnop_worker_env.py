"""LMNOP repo workers and their child shells must not inherit app service credentials."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CLEAN_ENV = REPO / "agents" / "lmnop" / "bin" / "clean-worker-env"
LMNOP_CLI = REPO / "agents" / "lmnop" / "bin" / "lmnop"


def test_worker_shell_and_children_do_not_inherit_app_credentials():
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LMNOP_CLI_ENV_FILE": "/run/exowatt-apps/cicd.env",
        "LMNOP_RUN_ID": "42",
        "ANTHROPIC_API_KEY": "synthetic-model-key",
        "DATABASE_URL": "postgresql://synthetic:secret@db.example/cicd",
        "DATABASE_URI": "postgresql://synthetic:secret@db.example/cicd",
        "DATABASE_HOST": "db.example",
        "DATABASE_PASSWORD": "synthetic-secret",
        "CICD_TEST_DATABASE_URL": "postgresql://synthetic:secret@db.example/cicd_test",
        "EXOLOOP_DATABASE_URL": "postgresql://synthetic:secret@db.example/cicd",
        "DB_PASSWORD": "synthetic-secret",
        "PGHOST": "db.example",
        "PGPASSWORD": "synthetic-secret",
        "POSTGRES_PASSWORD": "synthetic-secret",
        "REDIS_URL": "redis://db.example",
        "REDIS_PASSWORD": "synthetic-secret",
        "RABBITMQ_URL": "amqp://db.example",
        "MINIO_ENDPOINT": "https://minio.example",
        "S3_SECRET_ACCESS_KEY": "synthetic-secret",
        "AWS_SECRET_ACCESS_KEY": "synthetic-secret",
    }
    check = """
for name in DATABASE_URL DATABASE_URI DATABASE_HOST DATABASE_PASSWORD CICD_TEST_DATABASE_URL \\
  EXOLOOP_DATABASE_URL DB_PASSWORD PGHOST PGPASSWORD POSTGRES_PASSWORD REDIS_URL REDIS_PASSWORD \\
  RABBITMQ_URL MINIO_ENDPOINT S3_SECRET_ACCESS_KEY AWS_SECRET_ACCESS_KEY; do
  if printenv "$name" >/dev/null 2>&1; then
    printf 'unexpected app credential in worker: %s\\n' "$name" >&2
    exit 1
  fi
done
test "$LMNOP_RUN_ID" = 42 || exit 1
test "$ANTHROPIC_API_KEY" = synthetic-model-key || exit 1
test "$LMNOP_CLI_ENV_FILE" = /run/exowatt-apps/cicd.env || exit 1
bash -c 'if printenv DATABASE_URL >/dev/null 2>&1; then exit 1; fi'
"""
    result = subprocess.run(
        [str(CLEAN_ENV), "bash", "-c", check],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""


def test_lmnop_cli_loads_only_its_database_url_from_the_configured_file(tmp_path: Path):
    dsn = "postgresql+psycopg://synthetic:secret@127.0.0.1:5432/cicd_test"
    env_file = tmp_path / "cicd.env"
    env_file.write_text(f'DATABASE_URL="{dsn}"\nREDIS_URL=redis://should-not-be-passed\n')

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_uv = fake_bin / "uv"
    fake_uv.write_text(
        "#!/usr/bin/env bash\n"
        'printf \'%s\\n\' "${DATABASE_URL:-unset}" > "$LMNOP_CAPTURE_DB"\n'
        'printf \'%s\\n\' "${PGHOST:-unset}|${REDIS_URL:-unset}" > "$LMNOP_CAPTURE_SERVICES"\n'
        'printf \'%s\\n\' "$*" > "$LMNOP_CAPTURE_ARGS"\n'
    )
    fake_uv.chmod(0o755)

    capture_db = tmp_path / "db-env"
    capture_services = tmp_path / "service-env"
    capture_args = tmp_path / "args"
    env = {
        "PATH": f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "LMNOP_CLI_ENV_FILE": str(env_file),
        "LMNOP_CAPTURE_DB": str(capture_db),
        "LMNOP_CAPTURE_SERVICES": str(capture_services),
        "LMNOP_CAPTURE_ARGS": str(capture_args),
        "DATABASE_URL": "postgresql://inherited:wrong@remote.example/other",
        "PGHOST": "remote.example",
        "REDIS_URL": "redis://remote.example",
    }
    result = subprocess.run(
        [str(CLEAN_ENV), str(LMNOP_CLI), "schedule"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert capture_db.read_text().strip() == dsn
    assert capture_services.read_text().strip() == "unset|unset"
    assert dsn not in capture_args.read_text()
