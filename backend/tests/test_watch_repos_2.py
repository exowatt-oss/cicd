"""WATCH_REPOS continuations stay ordered below the 1024-char env limit."""

from __future__ import annotations

from app.config import Settings
from app.watcher.tick import repo_configs


def test_watch_repos_2_is_appended() -> None:
    s = Settings(
        watch_repos="Exowatt-EMS/cloud-ems-ui=ecr-image.yml", watch_repos_2=" Exowatt-Labs/kombucha=deploy-app.yml "
    )
    assert [rc.repo for rc in repo_configs(s, [])] == ["Exowatt-EMS/cloud-ems-ui", "Exowatt-Labs/kombucha"]


def test_watch_repos_2_empty_keeps_watch_repos() -> None:
    s = Settings(watch_repos="Exowatt-EMS/cloud-ems-ui=ecr-image.yml")
    assert s.watch_repos == "Exowatt-EMS/cloud-ems-ui=ecr-image.yml"


def test_duplicate_across_both_is_reported() -> None:
    errs: list[str] = []
    s = Settings(
        watch_repos="Exowatt-Labs/kombucha=deploy-app.yml", watch_repos_2="Exowatt-Labs/kombucha=deploy-app.yml"
    )
    assert [rc.repo for rc in repo_configs(s, errs)] == ["Exowatt-Labs/kombucha"]
    assert errs


def test_watch_repos_10_appended_after_9_from_env(monkeypatch) -> None:
    monkeypatch.setenv("WATCH_REPOS_9", "Exowatt-Labs/whitepapers-site=deploy.yml")
    monkeypatch.setenv("WATCH_REPOS_10", "Exowatt-Labs/project-atom=deploy-app.yml;ignore=")
    s = Settings(watch_repos="Exowatt-EMS/cloud-ems-ui=ecr-image.yml")
    assert [rc.repo for rc in repo_configs(s, [])] == [
        "Exowatt-EMS/cloud-ems-ui",
        "Exowatt-Labs/whitepapers-site",
        "Exowatt-Labs/project-atom",
    ]
    assert s.watch_repos_10 == ""


def test_duplicate_in_watch_repos_10_is_reported() -> None:
    errors: list[str] = []
    s = Settings(
        watch_repos="Exowatt-Labs/kombucha=deploy-app.yml", watch_repos_10="Exowatt-Labs/kombucha=deploy-app.yml"
    )
    assert [rc.repo for rc in repo_configs(s, errors)] == ["Exowatt-Labs/kombucha"]
    assert len(errors) == 1


def test_branch_overrides_preserve_watch_entries_and_select_master() -> None:
    s = Settings(
        watch_repos="Exowatt-Labs/central-log-manager=deploy-app.yml;ignore=",
        watch_repos_10="Exowatt-Labs/unused-apps-auditor=deploy-app.yml",
        watch_branch_overrides=("Exowatt-Labs/central-log-manager=master,Exowatt-Labs/unused-apps-auditor=master"),
    )
    assert [rc.deploy_branch for rc in repo_configs(s, [])] == ["master", "master"]
    assert s.watch_repos.split(",") == [
        "Exowatt-Labs/central-log-manager=deploy-app.yml;ignore=",
        "Exowatt-Labs/unused-apps-auditor=deploy-app.yml",
    ]


def test_invalid_branch_override_does_not_watch_wrong_branch() -> None:
    errors: list[str] = []
    s = Settings(
        watch_repos="Exowatt-Labs/central-log-manager=deploy-app.yml,Exowatt-Labs/kombucha=deploy-app.yml",
        watch_branch_overrides="Exowatt-Labs/central-log-manager=bad branch",
    )
    assert [rc.repo for rc in repo_configs(s, errors)] == ["Exowatt-Labs/kombucha"]
    assert len(errors) == 1


def test_watch_repos_11_to_20_are_declared_and_appended_in_order(monkeypatch) -> None:
    # 2026-10-12 wave 3: _2 … _10 were nearly full (~22 entries left); the list now
    # continues up to WATCH_REPOS_20 (each value still capped at 1024 chars).
    from app.config import WATCH_REPOS_CONTINUATIONS

    assert WATCH_REPOS_CONTINUATIONS == 19
    assert all(f"watch_repos_{n}" in Settings.model_fields for n in range(2, WATCH_REPOS_CONTINUATIONS + 2))
    monkeypatch.setenv("WATCH_REPOS_10", "o/r10=d.yml")
    monkeypatch.setenv("WATCH_REPOS_11", "o/r11=deploy-app.yml;ignore=")
    monkeypatch.setenv("WATCH_REPOS_15", " ")
    monkeypatch.setenv("WATCH_REPOS_20", "o/r20=deploy-static.yml;ignore=")
    s = Settings(_env_file=None, watch_repos="o/r1=d.yml")
    errors: list[str] = []
    assert [rc.repo for rc in repo_configs(s, errors)] == ["o/r1", "o/r10", "o/r11", "o/r20"]
    assert errors == []
    assert s.watch_repos_11 == s.watch_repos_20 == ""
