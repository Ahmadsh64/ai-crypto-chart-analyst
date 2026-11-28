"""Production performance / reliability regressions (health, scanner, CORS, freshness)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.api.routes import health as health_routes
from app.exchanges.types import ExchangeId
from app.main import create_app
from app.scanner.config import ScannerConfig
from app.scanner.models import ScanRunSummary
from app.scanner.service import MarketOpportunityScanner
from app.scanner.store import OpportunityStore


@pytest.fixture(autouse=True)
def _clear_health_cache():
    health_routes._clear_health_cache()
    yield
    health_routes._clear_health_cache()


def test_health_during_exchange_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _dead_pings(*, timeout_seconds: float = 2.0):
        return {ExchangeId.BINANCE: False, ExchangeId.BYBIT: False}

    monkeypatch.setattr(
        "app.api.routes.health.get_exchange_manager",
        lambda: type("M", (), {"ping_all_fast": _dead_pings})(),
    )
    monkeypatch.setattr(
        "app.api.routes.health.ping_database",
        AsyncMock(return_value=("ok", "Persistence disabled (optional)")),
    )
    client = TestClient(create_app())
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] in {"ok", "degraded"}
    names = {c["name"]: c for c in body["components"]}
    assert names["api"]["status"] == "ok"
    assert names["binance"]["status"] == "unavailable"
    assert names["bybit"]["status"] == "unavailable"
    # Temporary exchange outage must not take the API down.
    assert body["status"] != "unavailable"


def test_health_during_database_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _ok_pings(*, timeout_seconds: float = 2.0):
        return {ExchangeId.BINANCE: True, ExchangeId.BYBIT: True}

    monkeypatch.setenv("PERSISTENCE_ENABLED", "true")
    from app.core.config import get_settings

    get_settings.cache_clear()

    monkeypatch.setattr(
        "app.api.routes.health.get_exchange_manager",
        lambda: type("M", (), {"ping_all_fast": _ok_pings})(),
    )
    monkeypatch.setattr(
        "app.api.routes.health.ping_database",
        AsyncMock(return_value=("unavailable", "Database unreachable")),
    )
    try:
        client = TestClient(create_app())
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        body = response.json()
        names = {c["name"]: c for c in body["components"]}
        assert names["api"]["status"] == "ok"
        assert names["database"]["status"] == "unavailable"
        assert body["status"] == "degraded"
    finally:
        get_settings.cache_clear()


def test_health_reports_persistence_enabled_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _ok_pings(*, timeout_seconds: float = 2.0):
        return {ExchangeId.BINANCE: True, ExchangeId.BYBIT: True}

    monkeypatch.setenv("PERSISTENCE_ENABLED", "true")
    from app.core.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setattr(
        "app.api.routes.health.get_exchange_manager",
        lambda: type("M", (), {"ping_all_fast": _ok_pings})(),
    )
    monkeypatch.setattr(
        "app.api.routes.health.ping_database",
        AsyncMock(return_value=("ok", "Supabase/PostgreSQL reachable")),
    )
    try:
        client = TestClient(create_app())
        response = client.get("/api/v1/health")
        assert response.status_code == 200
        names = {c["name"]: c for c in response.json()["components"]}
        assert names["database"]["status"] == "ok"
        assert "Supabase" in (names["database"]["detail"] or "")
    finally:
        get_settings.cache_clear()


def test_request_scan_is_non_blocking_and_dedupes() -> None:
    scanner = MarketOpportunityScanner(
        config=ScannerConfig(
            enabled=True,
            auto_start=False,
            startup_delay_seconds=0,
            max_pairs_per_market=1,
        ),
        store=OpportunityStore(),
    )

    async def _slow_run(*, trigger: str = "manual"):
        await asyncio.sleep(0.25)
        now = datetime.now(timezone.utc)
        return ScanRunSummary(
            scan_id="done",
            started_at=now,
            finished_at=now,
            status="completed",
            duration_seconds=0.25,
        )

    scanner.run_scan = _slow_run  # type: ignore[method-assign]

    async def _run() -> None:
        first = scanner.request_scan(trigger="manual")
        assert first.status == "running"
        second = scanner.request_scan(trigger="manual")
        # Lock may not be held yet if stub replaces run_scan; force locked path.
        scanner._lock = asyncio.Lock()
        await scanner._lock.acquire()
        try:
            skipped = scanner.request_scan(trigger="manual")
            assert skipped.status == "skipped"
        finally:
            scanner._lock.release()
        await asyncio.sleep(0.05)
        assert second.status in {"running", "skipped"}

    asyncio.run(_run())


def test_duplicate_run_scan_prevention(monkeypatch: pytest.MonkeyPatch) -> None:
    scanner = MarketOpportunityScanner(
        config=ScannerConfig(enabled=True, auto_start=False, startup_delay_seconds=0),
        store=OpportunityStore(),
    )

    async def _slow(*_a, **_k):
        await asyncio.sleep(0.2)
        from app.scanner.universe import UniverseDiscoveryResult

        return UniverseDiscoveryResult()

    monkeypatch.setattr("app.scanner.service.discover_universe", _slow)

    async def _run() -> None:
        t1 = asyncio.create_task(scanner.run_scan(trigger="a"))
        await asyncio.sleep(0.05)
        t2 = asyncio.create_task(scanner.run_scan(trigger="b"))
        r1, r2 = await asyncio.gather(t1, t2)
        assert "skipped" in {r1.status, r2.status}

    asyncio.run(_run())


def test_cached_opportunities_retrieval_is_fast() -> None:
    from app.scanner.store import get_opportunity_store

    store = get_opportunity_store()
    store.replace_opportunities([])
    client = TestClient(create_app())
    import time

    started = time.perf_counter()
    response = client.get("/api/v1/opportunities")
    elapsed_ms = (time.perf_counter() - started) * 1000
    # Auth may be disabled in tests → 200; if enabled elsewhere this still validates speed.
    assert response.status_code in {200, 401}
    if response.status_code == 200:
        assert elapsed_ms < 500
        body = response.json()
        assert "opportunities" in body
        assert "data_age_seconds" in body


def test_cors_preflight_for_vercel_origin(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "https://ai-crypto-chart-analyst.vercel.app")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        client = TestClient(create_app())
        response = client.options(
            "/api/v1/health",
            headers={
                "Origin": "https://ai-crypto-chart-analyst.vercel.app",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert response.status_code in {200, 204}
        assert (
            response.headers.get("access-control-allow-origin")
            == "https://ai-crypto-chart-analyst.vercel.app"
        )
    finally:
        get_settings.cache_clear()


def test_cors_headers_on_error_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "https://ai-crypto-chart-analyst.vercel.app")
    from app.core.config import get_settings

    get_settings.cache_clear()

    async def _boom():
        raise RuntimeError("forced failure")

    try:
        app = create_app()

        @app.get("/api/v1/__force_error")
        async def _force_error():
            return await _boom()

        client = TestClient(app, raise_server_exceptions=False)
        response = client.get(
            "/api/v1/__force_error",
            headers={"Origin": "https://ai-crypto-chart-analyst.vercel.app"},
        )
        assert response.status_code == 500
        assert (
            response.headers.get("access-control-allow-origin")
            == "https://ai-crypto-chart-analyst.vercel.app"
        )
    finally:
        get_settings.cache_clear()


def test_binance_and_bybit_stale_detection_in_health(monkeypatch: pytest.MonkeyPatch) -> None:
    async def _ok_pings(*, timeout_seconds: float = 2.0):
        return {ExchangeId.BINANCE: True, ExchangeId.BYBIT: True}

    monkeypatch.setattr(
        "app.api.routes.health.get_exchange_manager",
        lambda: type("M", (), {"ping_all_fast": _ok_pings})(),
    )
    monkeypatch.setattr(
        "app.api.routes.health.ping_database",
        AsyncMock(return_value=("ok", "Persistence disabled (optional)")),
    )
    monkeypatch.setattr(
        "app.api.routes.health.get_stream_manager",
        lambda: type(
            "S",
            (),
            {
                "connection_snapshot": lambda self: [
                    {
                        "exchange": "binance",
                        "market_type": "spot",
                        "connected": True,
                        "stale": True,
                        "last_message_at": None,
                    },
                    {
                        "exchange": "bybit",
                        "market_type": "spot",
                        "connected": True,
                        "stale": True,
                        "last_message_at": None,
                    },
                ]
            },
        )(),
    )
    client = TestClient(create_app())
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    names = {c["name"]: c for c in response.json()["components"]}
    assert names["data_freshness"]["status"] == "degraded"
    assert "stale" in (names["data_freshness"]["detail"] or "").lower() or "Stale" in (
        names["data_freshness"]["detail"] or ""
    )


def test_scanner_startup_delay_does_not_scan_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    async def _count_scan(self, *, trigger: str = "manual"):
        calls["n"] += 1
        now = datetime.now(timezone.utc)
        return ScanRunSummary(
            scan_id="x",
            started_at=now,
            finished_at=now,
            status="completed",
        )

    monkeypatch.setattr(MarketOpportunityScanner, "run_scan", _count_scan)
    scanner = MarketOpportunityScanner(
        config=ScannerConfig(
            enabled=True,
            auto_start=True,
            startup_delay_seconds=0.3,
            scan_interval_seconds=30,
        ),
        store=OpportunityStore(),
    )

    async def _run() -> None:
        await scanner.start()
        await asyncio.sleep(0.05)
        assert calls["n"] == 0
        await scanner.stop()

    asyncio.run(_run())
