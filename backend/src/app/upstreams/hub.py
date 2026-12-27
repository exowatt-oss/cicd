"""The set of upstreams this app talks to, built once per process from Settings.

In demo mode (local dev / visual QA only) every upstream points at a fake host
served by an in-process ``httpx.MockTransport`` that speaks the *real*
upstream wire formats — so the same parsing code runs in demo and in prod.
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from app.config import Settings
from app.upstreams.base import Upstream


@dataclass
class Hub:
    scaleset: Upstream
    woodpecker: Upstream
    tempo: Upstream
    loki: Upstream
    client: httpx.AsyncClient
    settings: Settings
    # Not a CI lane: read only by the PR Reviewer page, so it stays out of `all()`
    # (the sidebar's Sources and the Now page's lane health).
    pr_reviewer: Upstream | None = None

    def all(self) -> list[Upstream]:
        return [self.scaleset, self.woodpecker, self.tempo, self.loki]

    async def aclose(self) -> None:
        await self.client.aclose()


def build_hub(settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> Hub:
    demo = settings.cicd_demo_mode
    if demo and transport is None:
        from app.demo import DemoTransport

        transport = DemoTransport()

    client = httpx.AsyncClient(
        transport=transport,
        follow_redirects=False,
        limits=httpx.Limits(max_connections=32, max_keepalive_connections=8),
    )
    kw = {"client": client, "timeout_s": settings.upstream_timeout_s, "ttl_s": settings.cache_ttl_s, "demo": demo}

    if demo:
        urls = {
            "scaleset": "http://demo-scaleset",
            "woodpecker": "http://demo-woodpecker",
            "tempo": "http://demo-tempo",
            "loki": "http://demo-loki",
            "pr_reviewer": "http://demo-pr-reviewer",
        }
        tokens = {"scaleset": "demo", "woodpecker": "demo", "pr_reviewer": "demo"}
    else:
        urls = {
            "scaleset": settings.scaleset_url,
            "woodpecker": settings.woodpecker_url,
            "tempo": settings.tempo_url,
            "loki": settings.loki_url,
            "pr_reviewer": settings.pr_reviewer_url,
        }
        tokens = {
            "scaleset": settings.scaleset_token.get_secret_value(),
            "woodpecker": settings.woodpecker_token.get_secret_value(),
            "pr_reviewer": settings.pr_reviewer_stats_token.get_secret_value(),
        }

    return Hub(
        scaleset=Upstream(
            key="scaleset",
            label="Scale-set controller",
            base_url=urls["scaleset"],
            token=tokens["scaleset"],
            env_hint=("SCALESET_URL", "SCALESET_TOKEN"),
            requires_token=True,
            **kw,
        ),
        woodpecker=Upstream(
            key="woodpecker",
            label="Woodpecker",
            base_url=urls["woodpecker"],
            token=tokens["woodpecker"],
            env_hint=("WOODPECKER_URL", "WOODPECKER_TOKEN"),
            requires_token=True,
            **kw,
        ),
        tempo=Upstream(
            key="tempo",
            label="Tempo (traces)",
            base_url=urls["tempo"],
            env_hint=("TEMPO_URL",),
            **kw,
        ),
        loki=Upstream(
            key="loki",
            label="Loki (span logs)",
            base_url=urls["loki"],
            env_hint=("LOKI_URL",),
            **kw,
        ),
        client=client,
        settings=settings,
        pr_reviewer=Upstream(
            key="pr_reviewer",
            label="PR reviewer",
            base_url=urls["pr_reviewer"],
            token=tokens["pr_reviewer"],
            env_hint=("PR_REVIEWER_URL", "PR_REVIEWER_STATS_TOKEN"),
            requires_token=True,
            **{**kw, "ttl_s": settings.pr_reviewer_cache_ttl_s},
        ),
    )
