"""Build the process-wide MBS (Merkle Build Service) service from settings (``app.state.mbs``)."""

from __future__ import annotations

import structlog

from app.mbs.github import MbsGitHub
from app.mbs.memstore import MemStore
from app.mbs.s3 import build_s3
from app.mbs.service import Mbs

log = structlog.get_logger("mbs")


def build_mbs(settings) -> Mbs:
    dsn = settings.database_url.get_secret_value()
    demo = bool(settings.cicd_demo_mode) and not dsn
    signer = None
    if dsn:
        from app.mbs.store import PgStore

        store = PgStore(dsn)
        store.migrate()
    else:
        store = MemStore()
        if demo:
            from app.mbs import demo as D

            signer = D.seed(store)["signer"]
    gh = wp = None
    if not demo:
        from app.mbs.t2 import MbsWoodpecker
        from app.watcher.tick import github_app

        app = github_app(settings)
        gh = MbsGitHub(
            settings.github_api_url,
            app._auth if app is not None else None,  # noqa: SLF001 - reuse the App's installation-token cache
            key_ttl_s=settings.mbs_signing_keys_ttl_s,
            key_stale_s=settings.mbs_signing_keys_stale_s,
        )
        tok = settings.woodpecker_token.get_secret_value()
        if settings.woodpecker_url and tok:
            wp = MbsWoodpecker(settings.woodpecker_url, tok, timeout=20)
    s3 = build_s3(settings)
    if demo and s3 is not None:
        # the seeded in-flight verification's frontier bundle lives where the live path keeps it
        from mbs import wire

        for k in [k for k in store.config if k.startswith("frontier:")]:
            nodes = store.config.pop(k)["nodes"]
            s3.put(f"frontier/{k.split(':', 1)[1]}.json.gz", wire.pack_frontier(nodes), "application/gzip")
    mbs = Mbs(settings, store, s3=s3, gh=gh, wp=wp, demo=demo, signer=signer)
    log.info(
        "mbs_ready",
        store=store.kind,
        demo=demo,
        s3=s3 is not None,
        github_app=bool(gh and gh.can_post_status),
        woodpecker=wp is not None,
    )
    return mbs
