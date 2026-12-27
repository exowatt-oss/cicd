"""Excluded repos (LMNOP_EXCLUDE_REPOS + the permanent LMNOP_ALWAYS_EXCLUDED: phifactory)
are refused by every CLI command that touches a repo — case-insensitively, before any GitHub,
Woodpecker or database access — and by the open-pr gate itself. Also: the sandboxed CLI only
accepts worker paths under the work root, never through a symlink."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import LMNOP_ALWAYS_EXCLUDED, Settings
from app.lmnop import cli, gate


def _settings(**kw) -> Settings:
    # Nothing configured: a command that got past the exclusion check would fail with EXIT_CONFIG.
    return Settings(_env_file=None, lmnop_app_id="", database_url="", woodpecker_url="", **kw)  # type: ignore[call-arg]


@pytest.mark.parametrize("name", ["Exowatt-Labs/phifactory", "exowatt-labs/PHIFACTORY", "EXOWATT-LABS/PHIFACTORY"])
@pytest.mark.parametrize(
    "argv",
    [
        ["clone", "{repo}", "/var/tmp/lmnop/1/x"],
        ["push-branch", "/var/tmp/lmnop/1/x", "{repo}", "lmnop/2026-11-11-x"],
        ["verify", "/var/tmp/lmnop/1/x", "{repo}"],
        ["token", "{repo}"],
        ["git-identity", "{repo}"],
        ["open-pr", "--run-id", "1", "--repo", "{repo}", "--branch", "lmnop/x", "--title", "t", "--body-file", "/x"],
    ],
)
def test_phifactory_is_refused_everywhere_even_with_an_empty_exclude_list(name, argv, capsys):
    settings = _settings(lmnop_exclude_repos="")
    rc = cli.main([a.replace("{repo}", name) for a in argv], settings=settings)
    assert rc == cli.EXIT_REFUSED
    assert "excluded" in capsys.readouterr().err


def test_the_exclude_list_is_case_insensitive_and_always_includes_the_permanent_ones():
    s = _settings(lmnop_exclude_repos=" Exowatt-Labs/Foo ,")
    assert s.lmnop_excluded == {"exowatt-labs/foo"} | LMNOP_ALWAYS_EXCLUDED
    assert "exowatt-labs/phifactory" in _settings().lmnop_excluded
    assert "exowatt-labs/exoloop" not in _settings().lmnop_excluded
    assert Settings.model_fields["lmnop_exclude_repos"].default == "Exowatt-Labs/phifactory"


def test_the_gate_refuses_phifactory_whatever_excluded_set_it_is_given():
    store = SimpleNamespace(run=lambda _id: {"id": 1})
    with pytest.raises(gate.Refused) as e:
        gate.open_pr(
            store, None, run_id=1, repo="exowatt-labs/PHIFACTORY", branch="lmnop/x", title="t", body="b",
            kinds=["flaky"], excluded=set(),
        )  # fmt: skip
    assert e.value.reason == "excluded"


def test_app_manifest_keeps_the_permanent_exclusions():
    import yaml

    doc = yaml.safe_load((Path(__file__).resolve().parents[2] / "app-manifest.yml").read_text())
    env = doc["env"]
    assert str(env["LMNOP_ENABLED"]).lower() in {"true", "false"}
    assert {r.strip().lower() for r in env["LMNOP_EXCLUDE_REPOS"].split(",")} >= LMNOP_ALWAYS_EXCLUDED


# ------------------------------------------------------------------ sandboxed worker paths
@pytest.fixture()
def sandboxed(tmp_path: Path, monkeypatch):
    root = tmp_path / "work"
    root.mkdir()
    monkeypatch.setenv("LMNOP_SANDBOXED", "1")
    monkeypatch.setenv("LMNOP_WORK_ROOT", str(root))
    return root


def test_worker_paths_must_be_under_the_work_root(sandboxed: Path, tmp_path: Path):
    (sandboxed / "1").mkdir()
    assert cli._worker_path(str(sandboxed / "1" / "repo"), must_exist=False) == sandboxed / "1" / "repo"
    for bad in [str(tmp_path / "elsewhere"), "/etc/cicd/cicd.env", str(sandboxed), f"{sandboxed}/../x"]:
        with pytest.raises(cli.CliError) as e:
            cli._worker_path(bad, must_exist=True)
        assert e.value.code == cli.EXIT_REFUSED


def test_worker_files_are_never_read_through_a_symlink(sandboxed: Path, tmp_path: Path):
    secret = tmp_path / "cicd.env"
    secret.write_text("DATABASE_URL=postgresql://secret\n")
    body = sandboxed / "body.md"
    body.write_text("## Why\nok\n")
    assert cli._read_worker_file(str(body)) == "## Why\nok\n"
    (sandboxed / "link.md").symlink_to(secret)
    (sandboxed / "dirlink").symlink_to(tmp_path)
    for bad in [sandboxed / "link.md", sandboxed / "dirlink" / "cicd.env"]:
        with pytest.raises(cli.CliError):
            cli._read_worker_file(str(bad))


def test_unsandboxed_cli_accepts_any_path(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("LMNOP_SANDBOXED", raising=False)
    assert cli._worker_path(str(tmp_path / "x"), must_exist=False) == tmp_path / "x"


def test_cli_reads_its_settings_from_the_app_env_file(tmp_path: Path, monkeypatch):
    f = tmp_path / "cicd.env"
    f.write_text("LMNOP_EXCLUDE_REPOS=Exowatt-Labs/Other\nLMNOP_VERIFY_TIMEOUT_MIN=7\n")
    monkeypatch.setenv("LMNOP_CLI_ENV_FILE", str(f))
    for k in ("LMNOP_EXCLUDE_REPOS", "LMNOP_VERIFY_TIMEOUT_MIN"):
        monkeypatch.delenv(k, raising=False)
    s = cli._settings_from_env()
    assert "exowatt-labs/other" in s.lmnop_excluded and s.lmnop_verify_timeout_min == 7
    assert os.environ.get("LMNOP_EXCLUDE_REPOS") is None  # read into the settings, not the environment
