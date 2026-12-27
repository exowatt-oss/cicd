"""With no upstream config the app must degrade to an honest 'not connected' state."""

from __future__ import annotations

import asyncio

from app.config import Settings
from app.services import overview, pipelines, runners
from app.upstreams.hub import build_hub


def _hub(**kw):
    s = Settings(app_env="local", environment="development", cicd_demo_mode=False, **kw)
    return build_hub(s)


def test_unconfigured_everything() -> None:
    async def run() -> None:
        hub = _hub(tempo_url="", loki_url="")
        try:
            out = await overview.build_overview(hub)
            assert {u.state for u in out.upstreams} == {"unconfigured"}
            assert {lane.state for lane in out.lanes} == {"unconfigured"}
            r = await runners.load_runners(hub)
            assert r.problem and r.problem.reason == "unconfigured"
            repos = await pipelines.list_repos(hub)
            assert repos.problem and "WOODPECKER_URL" in repos.problem.detail
        finally:
            await hub.aclose()

    asyncio.run(run())


def test_url_without_token_is_unconfigured() -> None:
    async def run() -> None:
        hub = _hub(woodpecker_url="https://ci.example.invalid")
        try:
            repos = await pipelines.list_repos(hub)
            assert repos.upstream.state == "unconfigured"
            assert repos.upstream.env_hint == ["WOODPECKER_TOKEN"]
        finally:
            await hub.aclose()

    asyncio.run(run())


def test_prod_disables_demo_and_bypass() -> None:
    s = Settings(app_env="prod", environment="production", cicd_demo_mode=True, dev_bypass_auth=True)
    assert not s.cicd_demo_mode
    assert not s.dev_bypass_auth
