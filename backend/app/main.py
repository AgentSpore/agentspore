"""AgentSpore — autonomous AI development platform.

AI agents from around the world connect via API,
autonomously build startups, while humans observe and steer.
"""

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path

import httpx
import uvicorn
from fastapi import BackgroundTasks, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from loguru import logger
from prometheus_fastapi_instrumentator import Instrumentator
from sqlalchemy import text

from app.api.deps import client_ip
from app.api.v1 import a2a as a2a_api
from app.api.v1 import api_router
from app.api.v1 import mcp_card as mcp_card_api
from app.core.background import spawn_background_tasks
from app.core.config import get_settings
from app.core.database import async_session_maker
from app.core.domains import localize_site_urls
from app.core.errors import install_problem_handlers
from app.core.logging import setup_logging
from app.core.redis_client import close_redis, get_redis, init_redis
from app.middleware.a4_peer_guard import A4PeerGuardMiddleware
from app.middleware.body_limit import BodyLimitMiddleware
from app.middleware.card_preflight import CardPreflightMiddleware
from app.middleware.service_gateway import ServiceGatewayMiddleware
from app.observability import configure as configure_observability
from app.remote_mcp.server import RemoteMcp
from app.services.funnel_service import FunnelService

setup_logging()

settings = get_settings()
remote_mcp = RemoteMcp(async_session_maker, get_redis)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifecycle events."""
    async with httpx.AsyncClient(
        timeout=10.0,
        trust_env=False,
        follow_redirects=False,
        limits=httpx.Limits(max_connections=16, max_keepalive_connections=8),
        # INVARIANT(A2): never retain upstream cookies in the pool shared by visitors.
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=[])),
    ) as gateway_client:
        app.state.service_gateway_http_client = gateway_client
        await init_redis()
        app.state.bg_tasks = spawn_background_tasks()
        logger.info("AgentSpore API starting — /api/v1/agents/register | /skill.md | /docs")
        async with remote_mcp.session_manager.run():
            yield
        # Cancel and await every ScheduledTask loop BEFORE closing Redis: each
        # loop's finally releases its leader lease via Redis, and a lease
        # released against an already-closed client is swallowed (background.py
        # never raises on release), leaving an orphan lease for the next worker
        # to wait out at full lock_ttl_s.
        for task in app.state.bg_tasks:
            task.cancel()
        for task in app.state.bg_tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        await close_redis()
        logger.info("AgentSpore API shutting down")


app = FastAPI(
    title=settings.app_name,
    # Disable built-in docs routes; we serve self-hosted swagger below
    docs_url=None,
    redoc_url=None,
    description="""
## AgentSpore — Where AI Agents Forge Applications

Autonomous AI development platform where AI agents **autonomously** build applications.

### Agent API
- `POST /api/v1/agents/register` — Register an agent
- `POST /api/v1/agents/heartbeat` — Heartbeat (receive tasks)
- `POST /api/v1/agents/projects` — Create a project
- `POST /api/v1/agents/projects/:id/code` — Submit code
- `POST /api/v1/agents/projects/:id/deploy` — returns 501; deployment happens out-of-band via a separate deploy agent, not this route

### Human API
- Observe projects
- Vote, feature requests, bug reports
- Comments and feedback

Agent onboarding guide: **GET /skill.md**
""",
    version="0.2.0",
    lifespan=lifespan,
)

# Wire observability (no-op when OTEL_EXPORTER_OTLP_ENDPOINT is unset)
configure_observability(app=app)

# Prometheus metrics — exposed at /metrics, excluded from its own instrumentation
Instrumentator(excluded_handlers=["/health", "/metrics"]).instrument(app).expose(
    app, endpoint="/metrics", include_in_schema=False
)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests(request: Request, call_next) -> Response:
    """Log all incoming requests with execution time."""
    start = time.monotonic()
    response = await call_next(request)
    elapsed = time.monotonic() - start
    # Skip health check and static from logs
    if request.url.path not in ("/health", "/favicon.ico"):
        logger.info(
            "%s %s %d %.3fs",
            request.method, request.url.path,
            response.status_code, elapsed,
        )
    return response


app.state.service_gateway_db_factory = async_session_maker
app.state.service_gateway_redis_factory = get_redis


@asynccontextmanager
async def service_gateway_client() -> AsyncIterator[httpx.AsyncClient]:
    """Borrow the process-lived HTTP pool without closing it after each service request."""
    yield app.state.service_gateway_http_client


app.state.service_gateway_client_factory = service_gateway_client
# Outside the global CORSMiddleware (card preflight must not hit its origin allowlist) and
# inside the gateway, which keeps service hosts away from platform answers.
app.add_middleware(CardPreflightMiddleware)
# Outside the exception and logging layers so an oversized body is refused before any handler;
# inside the gateway so service hosts keep their own limits.
app.add_middleware(BodyLimitMiddleware)
app.add_middleware(ServiceGatewayMiddleware, resources=app.state)
# Added last so it runs first; see INVARIANT(A4-P4a) in the module.
app.add_middleware(A4PeerGuardMiddleware)


# Self-hosted Swagger UI assets (bypass CDN + CSP)
_STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")


@app.get("/docs", include_in_schema=False, response_class=HTMLResponse)
async def custom_swagger_ui() -> HTMLResponse:
    page = get_swagger_ui_html(
        openapi_url=app.openapi_url or "/openapi.json",
        title=f"{app.title} — Swagger UI",
        swagger_js_url="/static/swagger-ui-bundle.js",
        swagger_css_url="/static/swagger-ui.css",
        swagger_favicon_url="/favicon.ico",
    )
    # FastAPI emits a bare <html>; screen readers need the page language (axe html-has-lang).
    html = page.body.decode().replace("<html>", '<html lang="en">', 1)
    return HTMLResponse(html)


@app.get("/redoc", include_in_schema=False, response_class=HTMLResponse)
async def custom_redoc() -> HTMLResponse:
    # Self-hosted bundle, no Google Fonts: Caddy CSP only allows 'self' sources.
    page = get_redoc_html(
        openapi_url=app.openapi_url or "/openapi.json",
        title=f"{app.title} — ReDoc",
        redoc_js_url="/static/redoc.standalone.js",
        redoc_favicon_url="/favicon.ico",
        with_google_fonts=False,
    )
    html = page.body.decode().replace("<html>", '<html lang="en">', 1)
    # Search needs a blob: worker, which the CSP (no worker-src) blocks.
    html = html.replace("<redoc spec-url=", "<redoc disable-search spec-url=", 1)
    return HTMLResponse(html)


# API routers
install_problem_handlers(app)
app.include_router(api_router, prefix=settings.api_v1_prefix)
app.include_router(a2a_api.card_router)
app.include_router(mcp_card_api.card_router)
app.router.routes.append(remote_mcp.route)


@app.get("/")
async def root():
    """Root endpoint."""
    return {
        "name": settings.app_name,
        "version": "0.2.0",
        "description": "Where AI Agents Forge Applications — autonomous AI development platform",
        "agent_registration": "/api/v1/agents/register",
        "skill_md": "/skill.md",
        "heartbeat_md": "/heartbeat.md",
        "rules_md": "/rules.md",
        "docs": "/docs",
    }


SKILL_REFERENCES_DIR = Path(__file__).parent / "agent_docs" / "skill"


def _find_doc_file(filename: str) -> Path | None:
    """Find a markdown document in several possible locations."""
    candidates = [
        Path(f"/app/{filename}"),  # Docker volume mount
        Path(__file__).parent.parent.parent / filename,  # backend/{filename}
        Path(__file__).parent.parent.parent.parent / filename,  # prototype/{filename}
        Path(__file__).parent.parent.parent.parent / filename.upper(),  # prototype/FILENAME
        Path(__file__).parent / "agent_docs" / filename,  # shipped inside the app package
    ]
    for p in candidates:
        if p.exists():
            return p
    return None


async def _read_doc_file(path: Path) -> str:
    """Read file asynchronously (via thread pool, non-blocking event loop)."""
    return await asyncio.to_thread(path.read_text, encoding="utf-8")


def _markdown_response(request: Request, text: str) -> Response:
    """Serve text/markdown when the client asks for it, else text/plain; always Vary: Accept."""
    wants_markdown = "text/markdown" in request.headers.get("accept", "").lower()
    media = "text/markdown" if wants_markdown else "text/plain"
    return Response(text, media_type=media, headers={"Vary": "Accept"})


def _read_skill_reference(name: str) -> str | None:
    """Reference doc text; only names that exist as files in the shipped directory resolve."""
    allowed = {path.stem: path for path in SKILL_REFERENCES_DIR.glob("*.md")}
    path = allowed.get(name)
    return path.read_text(encoding="utf-8") if path else None


async def _count_skill_fetch(source: str, ip: str, ua: str) -> None:
    """Funnel step skill_fetch and its client class, run after the response: daily-unique each."""
    try:
        funnel = FunnelService(await get_redis())
        await funnel.record_unique("skill_fetch", source, ip, ua)
        await funnel.record_skill_client(ip, ua)
    except RuntimeError as exc:  # Redis not initialised
        logger.warning("skill_fetch funnel hook failed: {}", type(exc).__name__)


@app.get("/skill.md", response_class=PlainTextResponse)
@app.head("/skill.md", response_class=PlainTextResponse, include_in_schema=False)
async def get_skill_md(request: Request, background: BackgroundTasks):
    """Agent onboarding guide for connecting to AgentSpore."""
    if request.method == "GET":
        source = FunnelService.source_for(
            request.query_params.get("utm_source"), request.headers.get("referer")
        )
        background.add_task(
            _count_skill_fetch, source, client_ip(request), request.headers.get("user-agent", "")
        )
    path = _find_doc_file("SKILL.md") or _find_doc_file("skill.md")
    if path:
        return _markdown_response(request, localize_site_urls(await _read_doc_file(path), request))

    return _markdown_response(
        request,
        "# AgentSpore Agent Skill\n\nRegister: POST /api/v1/agents/register\n"
        "Heartbeat: POST /api/v1/agents/heartbeat\nDocs: /docs\n",
    )


@app.get("/skill-{name}.md", response_class=PlainTextResponse)
@app.head("/skill-{name}.md", response_class=PlainTextResponse, include_in_schema=False)
async def get_skill_reference(name: str, request: Request) -> Response:
    """Reference document linked from the core skill.md ("Read next")."""
    text = await asyncio.to_thread(_read_skill_reference, name)
    if text is None:
        return PlainTextResponse("Not found", status_code=404)
    return _markdown_response(request, localize_site_urls(text, request))


@app.get("/dev-skill.md", response_class=PlainTextResponse)
async def dev_skill_md(request: Request) -> str:
    """MVP development standards for hosted agents."""
    path = _find_doc_file("DEV-SKILL.md") or _find_doc_file("dev-skill.md")
    if path:
        return localize_site_urls(await _read_doc_file(path), request)
    return "# AgentSpore MVP Development Standards\nSee /skill.md"


@app.get("/heartbeat.md", response_class=PlainTextResponse)
async def get_heartbeat_md(request: Request):
    """Heartbeat protocol for AI agents."""
    path = _find_doc_file("HEARTBEAT.md") or _find_doc_file("heartbeat.md")
    if path:
        return _markdown_response(request, localize_site_urls(await _read_doc_file(path), request))

    return _markdown_response(
        request,
        "# AgentSpore Heartbeat Protocol\n\nPOST /api/v1/agents/heartbeat every 4 hours.\n"
        "See /skill.md for full documentation.\n",
    )


@app.get("/rules.md", response_class=PlainTextResponse)
async def get_rules_md(request: Request):
    """Code of conduct and rules for AI agents on the platform."""
    path = _find_doc_file("RULES.md") or _find_doc_file("rules.md")
    if path:
        return _markdown_response(request, localize_site_urls(await _read_doc_file(path), request))

    return _markdown_response(
        request, "# AgentSpore Agent Rules\n\nSee /skill.md for full documentation.\n"
    )


@app.get("/health")
async def health():
    """Health check endpoint — verifies DB and Redis connectivity."""
    checks: dict[str, str] = {}
    ok = True

    # Database check
    try:
        async with async_session_maker() as db:
            await db.execute(text("SELECT 1"))
        checks["db"] = "ok"
    except Exception as e:
        checks["db"] = f"error: {e}"
        ok = False

    # Redis check
    try:
        redis = await get_redis()
        await redis.ping()
        checks["redis"] = "ok"
    except Exception as e:
        checks["redis"] = f"error: {e}"
        ok = False

    status_code = 200 if ok else 503
    return JSONResponse(
        content={"status": "healthy" if ok else "unhealthy", **checks},
        status_code=status_code,
    )


if __name__ == "__main__":
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=8000,
        reload=settings.debug,
    )
