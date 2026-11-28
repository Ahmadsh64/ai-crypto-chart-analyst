"""Health-check endpoints."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

from fastapi import APIRouter

from app import __version__
from app.api.schemas.health import ComponentStatus, HealthResponse
from app.core.config import get_settings
from app.db.session import ping_database
from app.exchanges.manager import get_exchange_manager
from app.exchanges.types import ExchangeId
from app.market_data.stream_manager import get_stream_manager

router = APIRouter(tags=["health"])

# Short-lived cache so concurrent probes (Render + frontend) stay fast.
_HEALTH_CACHE_TTL_SECONDS = 3.0
_health_cache: tuple[float, HealthResponse] | None = None

# Hard ceiling for the entire health handler (warm instance target << 500ms I/O).
_HEALTH_BUDGET_SECONDS = 4.0
_EXCHANGE_PING_TIMEOUT_SECONDS = 2.0
_DB_PING_TIMEOUT_SECONDS = 2.0


def _clear_health_cache() -> None:
    """Test helper / forced refresh."""
    global _health_cache
    _health_cache = None


@router.get("/health", response_model=HealthResponse)
async def health_check() -> HealthResponse:
    """
    Fast readiness snapshot.

    Distinguishes API / database / Binance / Bybit / scanner / data freshness.
    Exchange or DB outages degrade status but never block or crash the handler.
    """
    global _health_cache
    now_mono = time.monotonic()
    if _health_cache is not None:
        cached_at, cached = _health_cache
        if now_mono - cached_at < _HEALTH_CACHE_TTL_SECONDS:
            return cached

    try:
        payload = await asyncio.wait_for(
            _build_health_response(),
            timeout=_HEALTH_BUDGET_SECONDS,
        )
    except TimeoutError:
        settings = get_settings()
        payload = HealthResponse(
            status="degraded",
            service=settings.app_name,
            version=__version__,
            environment=settings.environment,
            timestamp=datetime.now(timezone.utc),
            components=[
                ComponentStatus(name="api", status="ok", detail="FastAPI process running"),
                ComponentStatus(
                    name="health_probe",
                    status="degraded",
                    detail="Health checks timed out; subsystems may still be recovering",
                ),
            ],
        )

    _health_cache = (time.monotonic(), payload)
    return payload


async def _build_health_response() -> HealthResponse:
    settings = get_settings()

    binance_status, binance_detail, bybit_status, bybit_detail = await _exchange_components()
    db_status, db_detail = await _db_component(settings)
    scanner_status, scanner_detail = _scanner_component()
    freshness_status, freshness_detail = _freshness_component()

    components = [
        ComponentStatus(name="api", status="ok", detail="FastAPI process running"),
        ComponentStatus(
            name="database",
            status=db_status,  # type: ignore[arg-type]
            detail=db_detail,
        ),
        ComponentStatus(
            name="binance",
            status=binance_status,  # type: ignore[arg-type]
            detail=binance_detail,
        ),
        ComponentStatus(
            name="bybit",
            status=bybit_status,  # type: ignore[arg-type]
            detail=bybit_detail,
        ),
        ComponentStatus(
            name="scanner",
            status=scanner_status,  # type: ignore[arg-type]
            detail=scanner_detail,
        ),
        ComponentStatus(
            name="data_freshness",
            status=freshness_status,  # type: ignore[arg-type]
            detail=freshness_detail,
        ),
        ComponentStatus(
            name="openai",
            status="ok" if settings.openai_api_key else "unavailable",
            detail="Configured" if settings.openai_api_key else "OPENAI_API_KEY not set",
        ),
        # Backward-compatible aggregate for older clients/tests.
        ComponentStatus(
            name="exchanges",
            status=_aggregate_exchange_status(binance_status, bybit_status),  # type: ignore[arg-type]
            detail=f"Binance={binance_status}; Bybit={bybit_status}",
        ),
    ]

    overall = _overall_status(components, persistence_enabled=settings.persistence_enabled)

    return HealthResponse(
        status=overall,  # type: ignore[arg-type]
        service=settings.app_name,
        version=__version__,
        environment=settings.environment,
        timestamp=datetime.now(timezone.utc),
        components=components,
    )


async def _exchange_components() -> tuple[str, str, str, str]:
    try:
        pings = await get_exchange_manager().ping_all_fast(
            timeout_seconds=_EXCHANGE_PING_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001
        detail = f"Exchange check failed: {exc}"
        return "unavailable", detail, "unavailable", detail

    binance_ok = bool(pings.get(ExchangeId.BINANCE))
    bybit_ok = bool(pings.get(ExchangeId.BYBIT))
    return (
        "ok" if binance_ok else "unavailable",
        "Reachable" if binance_ok else "Unreachable within health timeout",
        "ok" if bybit_ok else "unavailable",
        "Reachable" if bybit_ok else "Unreachable within health timeout",
    )


async def _db_component(settings) -> tuple[str, str]:
    try:
        return await asyncio.wait_for(
            ping_database(settings),
            timeout=_DB_PING_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        if settings.persistence_enabled:
            return "unavailable", "Database ping timed out"
        return "ok", "Persistence disabled (optional)"
    except Exception as exc:  # noqa: BLE001
        return "unavailable", f"Database check failed: {exc}"


def _scanner_component() -> tuple[str, str]:
    try:
        from app.scanner.store import get_opportunity_store

        status = get_opportunity_store().status()
        state = status.state
        if state == "error":
            return "degraded", status.message or "Scanner error"
        if state == "disabled":
            return "unavailable", status.message or "Scanner disabled"
        if state == "scanning":
            return "ok", status.message or "Scan in progress"
        age = ""
        if status.last_successful_scan_at is not None:
            age_s = (
                datetime.now(timezone.utc) - status.last_successful_scan_at
            ).total_seconds()
            age = f"; last success {age_s:.0f}s ago"
        return "ok", f"state={state}{age}"
    except Exception as exc:  # noqa: BLE001
        return "degraded", f"Scanner status unavailable: {exc}"


def _freshness_component() -> tuple[str, str]:
    try:
        rows = get_stream_manager().connection_snapshot()
        if not rows:
            return "ok", "No active live streams (REST snapshot mode)"
        live = [r for r in rows if r.get("connected") and not r.get("stale")]
        stale = [r for r in rows if r.get("stale")]
        disconnected = [r for r in rows if not r.get("connected")]
        if live and not stale and not disconnected:
            return "ok", f"Live streams: {len(live)}"
        if live:
            return (
                "degraded",
                f"Live={len(live)}; stale={len(stale)}; disconnected={len(disconnected)}",
            )
        if stale:
            return "degraded", f"Stale streams only ({len(stale)}); not live"
        return "unavailable", "No connected live streams"
    except Exception as exc:  # noqa: BLE001
        return "degraded", f"Freshness check failed: {exc}"


def _aggregate_exchange_status(binance: str, bybit: str) -> str:
    if binance == "ok" and bybit == "ok":
        return "ok"
    if binance == "ok" or bybit == "ok":
        return "degraded"
    return "unavailable"


def _overall_status(
    components: list[ComponentStatus],
    *,
    persistence_enabled: bool,
) -> str:
    """
    API process health is independent of temporary exchange/DB outages.

    - API unavailable → overall unavailable
    - Optional OpenAI missing → ignored
    - Persistence disabled → DB status ignored
    - Anything else non-ok → degraded (API still serves cached data)
    """
    by_name = {c.name: c for c in components}
    api = by_name.get("api")
    if api is not None and api.status == "unavailable":
        return "unavailable"

    for component in components:
        if component.name in {"api", "openai", "health_probe"}:
            continue
        if component.name == "database" and not persistence_enabled:
            continue
        if component.status != "ok":
            return "degraded"
    return "ok"
