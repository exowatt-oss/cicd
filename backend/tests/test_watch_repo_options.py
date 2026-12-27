"""Per-repo WATCH_REPOS options (``;ignore=…``, ``;after=…``), GitHub-style path globs,
commits pushed by GitHub Actions itself, and the WATCH_REPOS_3 continuation.

Real cases behind them (2026-10-07):
- feads' deploy-app.yml has ``paths-ignore: [docs/**, engdocs/**, exowatt-docs/**, mkdocs.yml,
  docs-requirements.txt, **/*.md]``: a docs-only push gets no deploy run.
- System-Sizing's optics-freshness workflow commits to main with GITHUB_TOKEN (committer
  ``actions-user`` / actions@github.com): such a push starts no workflow at all.
- AutoGen-Fab-Out-Assembly's deploy-app.yml runs on ``workflow_run`` after Tests (~1 h).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import yaml

from app.config import WATCH_REPOS_CONTINUATIONS, Settings
from app.watcher import rules
from app.watcher.rules import Head, RepoConfig, Run, WatchConfig, parse_watch_repos
from app.watcher.sources import GitHubApp
from app.watcher.tick import repo_configs

T0 = datetime(2026, 10, 7, 18, 0, tzinfo=UTC)
MIN = timedelta(minutes=1)
CFG = WatchConfig()
SHA = "c" * 40

FEADS = (
    "Exowatt-Labs/feads=deploy-app.yml;ignore=docs/**|engdocs/**|exowatt-docs/**|mkdocs.yml"
    "|docs-requirements.txt|**/*.md"
)
AUTOGEN = "Exowatt-Labs/AutoGen-Fab-Out-Assembly=deploy-app.yml;after=tests.yml"


def head(files=("src/a.py",), age_min: float = 11, **kw) -> Head:
    return Head(repo="r", sha=SHA, first_seen_at=T0 - age_min * MIN, files=files, **kw)


def run(i, sha=SHA, status="completed", conclusion="success", created_min=60, updated_min=None, event="push"):
    return Run(
        id=i,
        head_sha=sha,
        status=status,
        conclusion=conclusion,
        created_at=T0 - created_min * MIN,
        updated_at=None if updated_min is None else T0 - updated_min * MIN,
        event=event,
    )


# ---------------------------------------------------------------- parsing


def test_options_parse() -> None:
    feads, autogen, plain = parse_watch_repos(f"{FEADS},{AUTOGEN},Exowatt-Labs/kiosk=deploy-app.yml")
    assert feads.deploy_workflows == ("deploy-app.yml",)
    assert feads.paths_ignore == (
        "docs/**",
        "engdocs/**",
        "exowatt-docs/**",
        "mkdocs.yml",
        "docs-requirements.txt",
        "**/*.md",
    )
    assert feads.after == ()
    assert autogen.after == ("tests.yml",) and autogen.paths_ignore == ("**.md",)
    assert plain.paths_ignore == ("**.md",) and plain.after == ()
    # Both options, any order; an empty ignore= means "no path filter".
    (rc,) = parse_watch_repos("o/r=d.yml;after=t.yml|u.yaml;ignore=")
    assert rc.after == ("t.yml", "u.yaml") and rc.paths_ignore == ()


@pytest.mark.parametrize(
    "bad",
    [
        "o/r=d.yml;bogus=x",
        "o/r=d.yml;ignore",
        "o/r=d.yml;after=",
        "o/r=d.yml;after=.github/workflows/t.yml",
        "o/r=d.yml;ignore=a/**;ignore=b/**",
        "o/r=d.yml;ignore=has space/**",
        "o/r=d.yml;paths=",
        "o/r=d.yml;paths=!docs/**",
        "o/r=d.yml;paths=a/**;ignore=b/**",
        "o/r=d.yml;ignore=;paths=a/**",
        "o/r=d.yml;paths=a/**;paths=b/**",
        "o/r=d.yml;paths=has space/**",
    ],
)
def test_bad_options_are_reported_not_fatal(bad: str) -> None:
    errors: list[str] = []
    ok = parse_watch_repos(f"{bad},Exowatt-Labs/kiosk=deploy-app.yml", errors)
    assert [r.repo for r in ok] == ["Exowatt-Labs/kiosk"] and len(errors) == 1
    with pytest.raises(ValueError):
        parse_watch_repos(bad)


def test_watch_repos_3_is_appended() -> None:
    s = Settings(
        watch_repos="Exowatt-EMS/cloud-ems-ui=ecr-image.yml",
        watch_repos_2="Exowatt-Labs/kombucha=deploy-app.yml",
        watch_repos_3=f" {AUTOGEN} ",
    )
    rcs = repo_configs(s, [])
    assert [rc.repo for rc in rcs] == [
        "Exowatt-EMS/cloud-ems-ui",
        "Exowatt-Labs/kombucha",
        "Exowatt-Labs/AutoGen-Fab-Out-Assembly",
    ]
    assert rcs[-1].after == ("tests.yml",)
    # WATCH_REPOS_3 alone (2 empty) still lands.
    s = Settings(watch_repos="a/b=x.yml", watch_repos_3="c/d=y.yml")
    assert [rc.repo for rc in repo_configs(s, [])] == ["a/b", "c/d"]


def test_watch_repos_4_to_9_are_appended_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    # 2026-10-07: the Next50 onboarding put ~76 repos in the watcher, ~3.2k chars of
    # entries; app-platform caps each env value at 1024, so they span WATCH_REPOS_2…_5.
    # Read from the environment, as in production (gaps and blanks are skipped).
    monkeypatch.setenv("WATCH_REPOS", "o/r1=d.yml")
    for n, v in {
        2: "o/r2=d.yml",
        3: " ",
        4: "o/r4=d.yml,o/r4b=deploy.yml",
        6: "o/r6=d.yml",
        9: "o/r9=d.yml;after=t.yml",
    }.items():
        monkeypatch.setenv(f"WATCH_REPOS_{n}", v)
    s = Settings(_env_file=None)
    errors: list[str] = []
    rcs = repo_configs(s, errors)
    assert errors == []
    assert [rc.repo for rc in rcs] == ["o/r1", "o/r2", "o/r4", "o/r4b", "o/r6", "o/r9"]
    assert rcs[-1].after == ("t.yml",)
    assert s.watch_repos_4 == s.watch_repos_9 == ""


# ---------------------------------------------------------------- globs


@pytest.mark.parametrize(
    ("path", "pattern", "hit"),
    [
        ("docs/index.md", "docs/**", True),
        ("docs/a/b/c.png", "docs/**", True),
        ("src/docs/x", "docs/**", False),
        ("mkdocs.yml", "mkdocs.yml", True),
        ("sub/mkdocs.yml", "mkdocs.yml", False),
        ("README.md", "**/*.md", True),
        ("a/b/NOTES.md", "**/*.md", True),
        ("a/b/notes.mdx", "**/*.md", False),
        ("README.md", "*.md", True),
        ("a/README.md", "*.md", False),
        ("a/b/README.md", "**.md", True),
        ("docs/", "docs/", True),
        ("docs/x/y", "docs/", True),
        ("file1.txt", "file?.txt", True),
        ("file10.txt", "file?.txt", False),
        ("a+b(c).md", "a+b(c).md", True),
    ],
)
def test_github_glob_semantics(path: str, pattern: str, hit: bool) -> None:
    assert rules._glob(path, pattern) is hit


def test_feads_docs_only_push_expects_no_deploy() -> None:
    (feads,) = parse_watch_repos(FEADS)
    assert not rules.deploy_expected(head(("docs/guide/x.md", "mkdocs.yml", "README.md")), feads.paths_ignore)
    assert not rules.deploy_expected(head(("engdocs/a.png", "docs-requirements.txt")), feads.paths_ignore)
    assert rules.deploy_expected(head(("docs/x.md", "backend/app.py")), feads.paths_ignore)
    # The probe stays quiet for the docs-only HEAD with no run, and fires for a code HEAD.
    docs = head(("docs/x.md",), age_min=30)
    assert rules.probe_missing_run([(feads, docs)], {feads.repo: []}, T0, CFG).bad is False
    code = head(("backend/app.py",), age_min=30)
    assert rules.probe_missing_run([(feads, code)], {feads.repo: []}, T0, CFG).bad is True


# ---------------------------------------------------------------- paths= (on.push.paths allow-list)

# PhiMech's deploy-app.yml (dev branch, 2026-10-12): on.push.paths allow-list.
PHIMECH = (
    "Exowatt-Labs/PhiMech=deploy-app.yml;paths=app-manifest.yml|phimech/**|docs/**|site/**"
    "|pyproject.toml|.github/workflows/deploy-app.yml"
)


def test_paths_option_parses_and_drops_the_md_default() -> None:
    (rc,) = parse_watch_repos(PHIMECH)
    assert rc.paths == (
        "app-manifest.yml",
        "phimech/**",
        "docs/**",
        "site/**",
        "pyproject.toml",
        ".github/workflows/deploy-app.yml",
    )
    assert rc.paths_ignore == () and rc.after == ()
    (rc,) = parse_watch_repos("o/r=d.yml;after=t.yml;paths=src/**|!src/**/*.md")
    assert rc.after == ("t.yml",) and rc.paths == ("src/**", "!src/**/*.md")
    # Repos without paths= keep no allow-list.
    (plain,) = parse_watch_repos("o/r=d.yml")
    assert plain.paths == () and plain.paths_ignore == ("**.md",)


def test_paths_allow_list_decides_whether_a_deploy_is_expected() -> None:
    (rc,) = parse_watch_repos(PHIMECH)

    def exp(*files: str) -> bool:
        return rules.deploy_expected(head(files), rc.paths_ignore, rc.paths)

    assert exp("phimech/solver.py")
    assert exp("README.md", "docs/index.md")  # docs/** is listed: no **.md default here
    assert exp("tests/test_x.py", "pyproject.toml")  # one listed file is enough
    assert exp(".github/workflows/deploy-app.yml")
    assert not exp("tests/test_x.py", "README.md", ".github/workflows/ci.yml")
    assert not exp(".woodpecker/deploy.yaml")  # only Roadrunner's own filter lists it
    assert not exp("sub/pyproject.toml")
    # Unknown/empty file lists, [skip ci] and GitHub Actions' own commits behave as before.
    assert rules.deploy_expected(head(None), rc.paths_ignore, rc.paths)
    assert rules.deploy_expected(head(()), rc.paths_ignore, rc.paths)
    assert not rules.deploy_expected(head(("phimech/a.py",), message="x [skip ci]"), rc.paths_ignore, rc.paths)
    assert not rules.deploy_expected(head(("phimech/a.py",), actions_bot=True), rc.paths_ignore, rc.paths)


def test_negated_globs_follow_github_order() -> None:
    # Last matching pattern wins, for paths and for paths-ignore alike.
    inc = ("src/**", "!src/**/*.md", "src/keep.md")
    assert rules._filter_hit("src/a.py", inc)
    assert not rules._filter_hit("src/docs/x.md", inc)
    assert rules._filter_hit("src/keep.md", inc)
    assert not rules._filter_hit("lib/a.py", inc)
    ign = ("docs/**", "!docs/api/**")
    assert not rules.deploy_expected(head(("docs/a.md",)), ign)
    assert rules.deploy_expected(head(("docs/api/schema.json",)), ign)


def test_probe_missing_run_respects_paths() -> None:
    (rc,) = parse_watch_repos(PHIMECH)
    rc = replace(rc, deploy_branch="dev")
    tests_only = head(("tests/test_x.py",), age_min=30)
    assert rules.probe_missing_run([(rc, tests_only)], {rc.repo: []}, T0, CFG).bad is False
    app = head(("phimech/solver.py",), age_min=30)
    assert rules.probe_missing_run([(rc, app)], {rc.repo: []}, T0, CFG).bad is True


def test_phimech_watched_on_dev_via_branch_override() -> None:
    s = Settings(
        _env_file=None,
        watch_repos=PHIMECH,
        watch_branch_overrides="Exowatt-Labs/central-log-manager=master,Exowatt-Labs/PhiMech=dev",
    )
    errors: list[str] = []
    (rc,) = repo_configs(s, errors)
    assert errors == [] and rc.deploy_branch == "dev" and rc.paths[0] == "app-manifest.yml"


# ---------------------------------------------------------------- GitHub Actions bot commits


def test_actions_bot_head_expects_no_deploy() -> None:
    rc = RepoConfig(repo="Exowatt-Labs/System-Sizing", deploy_workflows=("deploy-static.yml",))
    bot = head(("dashboard/optics_check.json",), age_min=600, actions_bot=True)
    assert not rules.deploy_expected(bot, rc.paths_ignore)
    sig = rules.probe_missing_run([(rc, bot)], {rc.repo: [run(1, sha="a" * 40)]}, T0, CFG)
    assert sig.bad is False
    human = head(("dashboard/optics_check.json",), age_min=600)
    assert rules.probe_missing_run([(rc, human)], {rc.repo: []}, T0, CFG).bad is True


def _client(handler) -> GitHubApp:
    gh = GitHubApp("https://api.github.test", "1", "", "unused")
    gh._auth = lambda repo: {}  # type: ignore[method-assign]
    gh._http = httpx.Client(transport=httpx.MockTransport(handler))
    return gh


@pytest.mark.parametrize(
    ("login", "email", "bot"),
    [
        ("actions-user", "actions@github.com", True),  # System-Sizing b8c7453
        (None, "41898282+github-actions[bot]@users.noreply.github.com", True),
        ("github-actions[bot]", "x@y", True),
        ("web-flow", "noreply@github.com", False),  # squash merge in the UI
        ("astherath", "felipe@exowatt.com", False),
    ],
)
def test_main_head_flags_actions_bot_commits(login, email, bot) -> None:
    body = {
        "sha": SHA,
        "commit": {"message": "optics_check: up to date (v24.0.0)", "committer": {"email": email}},
        "committer": {"login": login} if login else None,
        "files": [{"filename": "dashboard/optics_check.json"}],
    }
    gh = _client(lambda req: httpx.Response(200, json=body))
    rc = RepoConfig(repo="Exowatt-Labs/System-Sizing", deploy_workflows=("deploy-static.yml",))
    assert gh.main_head(rc).actions_bot is bot


# ---------------------------------------------------------------- workflow_run deploys (after=)


def test_trigger_runs_query_head_sha_and_drop_pr_runs() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        mk = {"head_sha": SHA, "status": "completed", "conclusion": "success", "run_attempt": 1}
        return httpx.Response(
            200,
            json={
                "workflow_runs": [
                    {
                        **mk,
                        "id": 1,
                        "event": "push",
                        "created_at": "2026-10-07T16:00:00Z",
                        "updated_at": "2026-10-07T16:58:00Z",
                    },
                    {**mk, "id": 2, "event": "pull_request", "created_at": "2026-10-07T16:00:00Z"},
                ]
            },
        )

    gh = _client(handler)
    (rc,) = parse_watch_repos(AUTOGEN)
    runs = gh.trigger_runs(rc, SHA)
    assert [r.id for r in runs] == [1]
    assert runs[0].updated_at == datetime(2026, 10, 7, 16, 58, tzinfo=UTC)
    assert seen[0].url.path.endswith("/actions/workflows/tests.yml/runs")
    assert seen[0].url.params["head_sha"] == SHA


def _probe(h: Head, deploy: list[Run], trig: list[Run] | None):
    (rc,) = parse_watch_repos(AUTOGEN)
    return rules.probe_missing_run(
        [(rc, h)], {rc.repo: deploy}, T0, CFG, trigger_runs=None if trig is None else {rc.repo: trig}
    )


def test_after_repo_waits_for_its_tests_run() -> None:
    old_deploy = [run(9, sha="a" * 40)]
    # Pushed 70 min ago, Tests still running: no deploy run is owed yet.
    sig = _probe(head(age_min=70), old_deploy, [run(1, status="in_progress", conclusion=None, created_min=70)])
    assert sig.bad is False and "deploy-app.yml waits for its tests.yml run" in sig.detail
    # Tests succeeded 4 min ago: deploy owed, not late.
    sig = _probe(head(age_min=70), old_deploy, [run(1, created_min=70, updated_min=4)])
    assert sig.bad is False and "deploy-app.yml" in sig.detail and "yet" in sig.detail
    # ...12 min ago and still no deploy run: missing.
    sig = _probe(head(age_min=70), old_deploy, [run(1, created_min=70, updated_min=12)])
    assert sig.bad is True and "no deploy-app.yml run after 12 min" in sig.detail
    # The deploy run exists (event workflow_run): fine whatever Tests did.
    sig = _probe(head(age_min=70), [run(10, event="workflow_run")], [])
    assert sig.bad is False


def test_after_repo_failed_tests_owe_no_deploy() -> None:
    for concl in ("failure", "cancelled"):
        sig = _probe(head(age_min=90), [], [run(1, conclusion=concl, created_min=90, updated_min=30)])
        assert sig.bad is False


def test_after_repo_without_a_tests_run_is_missing() -> None:
    sig = _probe(head(age_min=11), [], [])
    assert sig.bad is True and "no tests.yml run" in sig.detail
    assert _probe(head(age_min=5), [], []).bad is False


def test_after_repo_with_unreadable_trigger_runs_is_unknown() -> None:
    assert _probe(head(age_min=90), [], None).bad is None


def test_guard_may_cancel_a_queued_workflow_run_deploy_of_a_failsafe_commit() -> None:
    runs = [
        run(1, status="queued", conclusion=None, event="workflow_run"),
        run(2, status="queued", conclusion=None, event="workflow_dispatch"),
    ]
    assert [r.id for r in rules.guard_cancellable(runs, [SHA])] == [1]


def test_production_manifest_watch_list_parses_within_the_env_cap() -> None:
    """app-manifest.yml as deployed: every WATCH_REPOS* value fits app-platform's 1024-char
    cap, is a declared continuation, and the whole list parses without problems."""
    manifest = Path(__file__).resolve().parents[2] / "app-manifest.yml"
    if not manifest.exists():  # backend-only checkout
        pytest.skip("app-manifest.yml not in this checkout")
    env = yaml.safe_load(manifest.read_text())["env"]
    watch = {k: v for k, v in env.items() if k.startswith("WATCH_REPOS")}
    assert all(len(v) <= 1024 for v in watch.values()), {k: len(v) for k, v in watch.items()}
    allowed = {"WATCH_REPOS"} | {f"WATCH_REPOS_{n}" for n in range(2, WATCH_REPOS_CONTINUATIONS + 2)}
    assert set(watch) <= allowed
    s = Settings(_env_file=None, **{k.lower(): v for k, v in watch.items()})
    errors: list[str] = []
    rcs = repo_configs(s, errors)
    assert errors == [] and len(rcs) >= 76
    by = {rc.repo: rc for rc in rcs}
    assert by["Exowatt-Labs/unifi-control-plane"].after == ("tests.yml", "quality.yml", "security-scan.yml")
    assert by["Exowatt-Labs/weekly-reports"].deploy_workflows == ("deploy.yml",)
    assert not {"Exowatt-EMS/cloud-ems-api", "Exowatt-Labs/shlink-dashboard"} & set(by)
    # share-api is watched for its app deploy only (wave 3); its Cloudflare worker deploy is not.
    assert by["Exowatt-Labs/share-api"].deploy_workflows == ("deploy-app.yml",)
    # PhiMech deploys from dev with a paths allow-list (watcher paths= option).
    phimech = by["Exowatt-Labs/PhiMech"]
    assert phimech.paths and phimech.paths_ignore == ()
    overrides = dict(item.split("=", 1) for item in env["WATCH_BRANCH_OVERRIDES"].split(",") if item.strip())
    assert overrides["Exowatt-Labs/PhiMech"] == "dev"
