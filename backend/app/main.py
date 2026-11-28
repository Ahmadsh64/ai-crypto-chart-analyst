"""FastAPI application entrypoint."""

from contextlib import asynccontextmanager
from collections.abc import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app import __version__
from app.api.routes import (
    ai,
    confluence,
    decision,
    health,
    history,
    indicators,
    liquidity,
    market,
    market_structure,
    multi_timeframe,
    ob_fvg,
    opportunities,
    replay,
    trade_plan,
    websocket,
)
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.security import require_auth_dependencies
from app.exchanges.manager import shutdown_exchange_manager
from app.market_data.stream_manager import get_stream_manager, shutdown_stream_manager

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Application startup / shutdown hooks.

    Keep pre-yield work light so Render health checks and first requests are not
    blocked by database connect or a full market scan.
    """
    import asyncio

    settings = get_settings()
    configure_logging("DEBUG" if settings.debug else "INFO")
    logger.info(
        "Starting %s v%s [%s] auth_enabled=%s persistence_enabled=%s",
        settings.app_name,
        __version__,
        settings.environment,
        settings.auth_enabled,
        settings.persistence_enabled,
    )
    if settings.auth_enabled and (
        not settings.supabase_url.strip()
        or not settings.supabase_anon_key.strip()
        or not settings.auth_allowed_email_list
    ):
        logger.error(
            "AUTH_ENABLED=true but SUPABASE_URL, SUPABASE_ANON_KEY, or AUTH_ALLOWED_EMAILS is missing"
        )
    await get_stream_manager().start()

    async def _bg_init_db() -> None:
        try:
            from app.db.session import init_db

            ok = await asyncio.wait_for(init_db(settings), timeout=8.0)
            if ok:
                logger.info("Background DB init completed")
            elif settings.persistence_enabled:
                logger.warning(
                    "Background DB init did not confirm connectivity "
                    "(persistence remains soft-fail)"
                )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Persistence init skipped: %s", exc)

    # Never await DB init before yield — free-tier cold starts + Supabase SSL
    # must not delay the first /health response.
    asyncio.create_task(_bg_init_db(), name="bg-init-db")

    # Scanner starts idle; first scan is delayed inside the loop so health can pass.
    try:
        from app.scanner.service import get_scanner

        await get_scanner().start()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Opportunity scanner start skipped: %s", exc)
    yield
    try:
        from app.scanner.service import get_scanner

        await get_scanner().stop()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Opportunity scanner shutdown error: %s", exc)
    try:
        from app.db.session import close_db

        await close_db()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Persistence shutdown error: %s", exc)
    await shutdown_stream_manager()
    await shutdown_exchange_manager()
    logger.info("Shutting down %s", settings.app_name)


def create_app() -> FastAPI:
    """Build and configure the FastAPI application."""
    settings = get_settings()
    docs_on = settings.openapi_docs_enabled

    application = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=(
            "Professional AI-powered cryptocurrency chart analysis platform. "
            "Analysis-only — does not execute real trades."
        ),
        lifespan=lifespan,
        docs_url="/docs" if docs_on else None,
        redoc_url="/redoc" if docs_on else None,
        openapi_url="/openapi.json" if docs_on else None,
    )

    cors_origins = settings.cors_origin_list
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Health stays public for Render probes. All other application routers require auth
    # when AUTH_ENABLED=true (dependency is a no-op when auth is disabled).
    application.include_router(health.router, prefix=settings.api_v1_prefix)
    protected = require_auth_dependencies
    application.include_router(
        market.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        indicators.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        market_structure.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        liquidity.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        ob_fvg.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        multi_timeframe.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        confluence.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        trade_plan.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        decision.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        ai.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        replay.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        history.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    application.include_router(
        opportunities.router, prefix=settings.api_v1_prefix, dependencies=protected
    )
    # WebSocket routes authenticate inside the handlers (query token / Bearer).
    application.include_router(websocket.router)

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request,
        exc: Exception,
    ) -> JSONResponse:
        # Do not swallow FastAPI/Starlette HTTPException responses.
        from fastapi import HTTPException
        from fastapi.exception_handlers import http_exception_handler

        if isinstance(exc, HTTPException):
            return await http_exception_handler(request, exc)

        logger.exception("Unhandled error on %s %s: %s", request.method, request.url.path, exc)
        # Explicit CORS on app-generated errors (middleware also applies; keep belt+suspenders
        # for clients that surface opaque network/CORS failures during partial outages).
        headers: dict[str, str] = {}
        origin = request.headers.get("origin")
        if origin and origin in cors_origins:
            headers["Access-Control-Allow-Origin"] = origin
            headers["Access-Control-Allow-Credentials"] = "true"
            headers["Vary"] = "Origin"
        return JSONResponse(
            status_code=500,
            content={
                "detail": "Internal server error",
                "path": str(request.url.path),
            },
            headers=headers,
        )

    @application.get("/")
    async def root() -> dict[str, str]:
        payload: dict[str, str] = {
            "service": settings.app_name,
            "version": __version__,
            "health": f"{settings.api_v1_prefix}/health",
        }
        if docs_on:
            payload["docs"] = "/docs"
        return payload

    return application


app = create_app()
