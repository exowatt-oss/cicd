"""FastAPI app factory — cicd console (read-only proxy over CI upstreams + SPA)."""

from __future__ import annotations

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path, PurePosixPath

import structlog
from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.auth import User
from app.config import get_settings
from app.deps import get_current_user
from app.routers import analytics as analytics_router
from app.routers import api as api_router
from app.routers import compare as compare_router
from app.routers import console as console_router
from app.routers import engines as engines_router
from app.routers import health as health_router
from app.routers import lmnop as lmnop_router
from app.routers import mbs as mbs_router
from app.routers import outage as outage_router
from app.routers import pr_reviewer as pr_reviewer_router
from app.routers import roadrunner as roadrunner_router
from app.routers import roadrunner_mode as roadrunner_mode_router
from app.routers import rr as rr_router
from app.upstreams.hub import build_hub


class SPAStaticFiles(StaticFiles):
    """StaticFiles that falls back to index.html on 404 so client-side
    routes (anything react-router renders below `/`) survive a hard
    reload or pasted URL. Without this, hitting a non-root SPA path
    returns {"detail":"Not Found"} from FastAPI before the router gets
    a chance to handle it.

    Two cases deliberately do NOT fall back, so they keep their honest 404:

    1. ``api/...`` — anything under the API prefix. A typo'd endpoint
       should surface as a JSON 404, not silently serve HTML; otherwise
       a fetch() call gets a parse error instead of a clear "no such
       endpoint" signal.
    2. Paths whose final segment looks like a file (contains a dot —
       ``foo.js``, ``logo.png``, ``manifest.webmanifest``, …). A missing
       asset should stay missing so build / deploy regressions are
       visible, not papered over with the SPA shell.

    Caching (each deploy replaces ``frontend/dist`` wholesale): the SPA shell is
    ``no-cache`` (revalidated on every load, so a tab picks up the new chunk names
    right after a deploy instead of heuristically caching the old index.html off
    its Last-Modified), and Vite's content-hashed ``assets/*`` are immutable.
    """

    async def get_response(self, path, scope):
        try:
            response = await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code != 404:
                raise
            # Don't paper over API 404s or missing-asset 404s. The path
            # passed here is relative to the mount (no leading slash).
            if path.startswith("api/") or "." in path.rsplit("/", 1)[-1]:
                raise
            response = await super().get_response("index.html", scope)
            response.headers["Cache-Control"] = SHELL_CACHE
            return response
        response.headers["Cache-Control"] = cache_control(path)
        return response


SHELL_CACHE = "no-cache"
ASSET_CACHE = "public, max-age=31536000, immutable"
OTHER_CACHE = "public, max-age=3600"


def cache_control(path: str) -> str:
    """Cache-Control for a file the SPA mount served (``path`` relative to the mount). Decided
    by path, not content type: a 304 revalidation carries no content type."""
    if path.startswith("assets/"):
        return ASSET_CACHE
    ext = PurePosixPath(path).suffix  # "" for "." (the root), SPA routes and directories
    if ext and ext != ".html":
        return OTHER_CACHE
    return SHELL_CACHE


class SelectiveGZip:
    """gzip for JSON, the SPA and its assets (``/api/now`` is ~1 MB of JSON, polled every few
    seconds; it compresses ~10x). MBS (``/api/mbs/...``) serves already-compressed, digest-checked
    blobs and release artifacts byte for byte, so it bypasses compression."""

    SKIP_PREFIXES = ("/api/mbs/",)

    def __init__(self, app, minimum_size: int = 1024, compresslevel: int = 5) -> None:
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not scope.get("path", "").startswith(self.SKIP_PREFIXES):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=level.upper(),
        stream=sys.stdout,
        format="%(message)s",
    )
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ]
    )


@asynccontextmanager
async def _lifespan(app: FastAPI):
    log = structlog.get_logger("app")
    settings = get_settings()
    hub = build_hub(settings)
    app.state.hub = hub
    log.info(
        "startup",
        environment=settings.environment,
        app_env=settings.app_env,
        demo=settings.cicd_demo_mode,
        upstreams={u.key: u.configured for u in hub.all()},
    )
    from app.mbs import poller as mbs_poller

    mbs_task = mbs_poller.start(app, settings)
    try:
        yield
    finally:
        await mbs_poller.stop(app, mbs_task)
        rr = getattr(app.state, "rr", None)
        app.state.rr = None
        if rr is not None:
            await rr.aclose()
        await hub.aclose()
        log.info("shutdown")


# Self-contained HTML card for the catalog's anonymous screenshotter. Pure
# HTML + CSS — never hits /api/* (no identity on that request).
_PREVIEW_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>CI/CD · Exowatt</title>
  <style>
    body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
           font-family: Inter, -apple-system, "Helvetica Neue", sans-serif; background: #0d0f14; color: #f6f8fa; }
    .card { max-width: 620px; padding: 56px 48px; }
    .bar { width: 56px; height: 4px; border-radius: 2px; margin-bottom: 28px;
           background: linear-gradient(45deg, #FF1010, #FF4111 50%, #FF7212); }
    h1 { font-size: 40px; margin: 0 0 14px; letter-spacing: -0.02em; font-weight: 600; }
    p  { font-size: 18px; line-height: 1.5; margin: 0; color: #a3a9b6; }
  </style>
</head>
<body>
  <div class="card">
    <div class="bar"></div>
    <h1>CI/CD</h1>
    <p>Proxmox scale-set runners, Woodpecker pipelines, and Dagger trace waterfalls in one place.</p>
  </div>
</body>
</html>
"""


def create_app() -> FastAPI:
    settings = get_settings()
    _configure_logging(settings.log_level)

    app = FastAPI(
        title="cicd",
        version="0.1.0",
        # Built-in docs/schema routes are disabled and re-registered below
        # behind ``get_current_user``. With ``auth.api_auth: both`` the edge
        # forwards any request carrying an ``Authorization: Bearer`` header to
        # the app without SSO, so an unauthenticated /api/openapi.json would
        # hand the API surface to anyone holding a garbage token.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )

    # Hypergoose reads this path (``api.openapi_path`` in app-manifest.yml)
    # with a gateway JWT when a FluxBot connects, so it must stay at
    # /api/openapi.json and must accept gateway identities.
    @app.get("/api/openapi.json", include_in_schema=False)
    async def openapi_schema(_user: User = Depends(get_current_user)) -> JSONResponse:
        return JSONResponse(app.openapi())

    @app.get("/api/docs", include_in_schema=False)
    async def swagger_docs(_user: User = Depends(get_current_user)) -> HTMLResponse:
        return get_swagger_ui_html(openapi_url="/api/openapi.json", title=f"{app.title} - Swagger UI")

    # In production the frontend is served from the same origin (mounted at /),
    # so CORS isn't needed and exposing it would only widen the surface.
    if not settings.is_prod:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins or ["http://localhost:5173"],
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    app.add_middleware(SelectiveGZip)

    app.include_router(health_router.router, prefix="/api")
    app.include_router(api_router.router, prefix="/api")
    app.include_router(outage_router.router, prefix="/api")
    app.include_router(analytics_router.router, prefix="/api")
    app.include_router(console_router.router, prefix="/api")
    app.include_router(compare_router.router, prefix="/api")
    app.include_router(engines_router.router, prefix="/api")
    app.include_router(pr_reviewer_router.router, prefix="/api")
    app.include_router(lmnop_router.router, prefix="/api")
    app.include_router(roadrunner_router.router, prefix="/api")
    # GitHub token or SSO (app.mode_auth) — not behind the roadrunner router's SSO dependency.
    app.include_router(roadrunner_mode_router.router, prefix="/api")
    # Agents (gh roadrunner): GitHub-token auth inside, no SSO dependency — see app.rr_api.
    app.include_router(rr_router.router, prefix="/api")
    # MBS (Merkle Build Service): GitHub token, SSO or MBS job bearer inside (app.mbs.auth); artifacts need none.
    app.include_router(mbs_router.router, prefix="/api")
    app.include_router(mbs_router.artifacts_router, prefix="/api")

    # Public catalog screenshotter target. Must be mounted BEFORE the SPA
    # static mount or the SPA fallback would shadow it. See
    # ``app-platform/docs/reference/platform-sso.md`` → "The /preview pattern".
    @app.get("/preview", response_class=HTMLResponse)
    async def preview() -> str:
        return _PREVIEW_HTML

    if settings.is_prod:
        # backend/src/app/main.py → ../../../frontend/dist
        frontend_dist = Path(__file__).resolve().parents[3] / "frontend" / "dist"
        if frontend_dist.is_dir():
            app.mount("/", SPAStaticFiles(directory=str(frontend_dist), html=True), name="static")

    return app


app = create_app()
