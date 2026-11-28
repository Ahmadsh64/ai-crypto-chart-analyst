"""SMC-B.1 — restart/recovery integration against disposable Postgres."""

from __future__ import annotations

import os
import socket
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app.exchanges.types import Candle, ExchangeId, MarketType, Timeframe
from app.opportunity_journal.enums import OutcomeClass
from app.scanner.models import MarketOpportunity, OpportunityDirection, OpportunityStatus

NOW = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)


def _pg_up() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 5432), timeout=1.5):
            return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(
    not _pg_up(), reason="Disposable Postgres not listening on :5432"
)


@pytest.fixture
def local_persistence(monkeypatch):
    """Force app persistence to disposable local DB (never Supabase)."""
    url = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/smc_b1_test"
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv("PERSISTENCE_ENABLED", "true")
    # Clear supabase preference for this process
    monkeypatch.setenv("SUPABASE_DB_URL", "")
    monkeypatch.setenv("SUPABASE_DB_HOST", "")
    monkeypatch.setenv("SUPABASE_DB_PASSWORD", "")

    from app.core.config import get_settings
    from app.db import session as db_session

    get_settings.cache_clear()
    # Reset engine/factory so next call uses local URL
    db_session._engine = None
    db_session._session_factory = None

    settings = get_settings()
    settings = settings.model_copy(
        update={
            "database_url": url,
            "persistence_enabled": True,
            "supabase_db_url": "",
            "supabase_db_host": "",
            "supabase_db_password": "",
        }
    )
    get_settings.cache_clear()
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.db.session.get_settings", lambda: settings)
    yield settings
    db_session._engine = None
    db_session._session_factory = None
    get_settings.cache_clear()


def _opp(oid: str) -> MarketOpportunity:
    return MarketOpportunity(
        opportunity_id=oid,
        exchange=ExchangeId.BINANCE,
        market_type=MarketType.SPOT,
        symbol="BTC/USDT",
        base="BTC",
        timeframe=Timeframe.M5,
        status=OpportunityStatus.READY,
        decision="LONG",
        decision_reason="LONG test",
        direction=OpportunityDirection.LONG,
        current_price=100.0,
        entry_reference=100.0,
        entry_low=99.0,
        entry_high=101.0,
        stop_loss=90.0,
        take_profits=[
            __import__("app.scanner.models", fromlist=["OpportunityLevel"]).OpportunityLevel(
                label="TP1", price=120.0, available=True
            )
        ],
        confluence_score=75.0,
        confluence_bullish=75.0,
        confluence_bearish=30.0,
        analysis_timestamp=NOW,
        lifecycle="entry_confirmed",
        status_reason_code="READY",
        metadata={
            "setup_timeframe": "5m",
            "confirmation_timeframe": "5m",
            "plan_status": "eligible",
            "confirmation_type": "bos",
        },
    )


@pytest.mark.asyncio
async def test_snapshot_survives_engine_reset_and_levels_frozen(local_persistence):
    from app.db import session as db_session
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.opportunity_journal import service as journal_service

    oid = f"restart-{uuid.uuid4().hex[:10]}"
    result = await persist_snapshots_for_opportunities([_opp(oid)])
    assert result["persisted"] is True
    assert result["created"] == 1

    # Simulate process restart: dispose engine/factory
    if db_session._engine is not None:
        await db_session._engine.dispose()
    db_session._engine = None
    db_session._session_factory = None

    bundle = await journal_service.get_journal(oid)
    assert bundle is not None
    assert bundle["snapshot"]["entry"] == 100.0
    assert bundle["snapshot"]["stop_loss"] == 90.0
    assert bundle["snapshot"]["levels_frozen"] is True

    candles = [
        Candle(
            timestamp=NOW + timedelta(minutes=5),
            open=100,
            high=101,
            low=99.5,
            close=100.5,
            volume=1,
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            market_type=MarketType.SPOT,
            is_closed=True,
        ),
        Candle(
            timestamp=NOW + timedelta(minutes=10),
            open=100,
            high=100.5,
            low=89,
            close=90,
            volume=1,
            exchange=ExchangeId.BINANCE,
            symbol="BTC/USDT",
            market_type=MarketType.SPOT,
            is_closed=True,
        ),
    ]
    proc1 = await journal_service.process_candles_trusted_internal(
        oid, candles, allow_test_fixture=True
    )
    assert proc1["success"] is True
    inserted1 = proc1["events_inserted"]

    proc2 = await journal_service.process_candles_trusted_internal(
        oid, candles, allow_test_fixture=True
    )
    assert proc2["success"] is True
    # Second pass should not duplicate events
    assert proc2["events_inserted"] == 0

    bundle2 = await journal_service.get_journal(oid)
    assert bundle2 is not None
    assert bundle2["snapshot"]["entry"] == 100.0
    assert bundle2["snapshot"]["stop_loss"] == 90.0
    assert bundle2["outcome"]["outcome"] == OutcomeClass.STOP_LOSS.value
    assert len(bundle2["events"]) >= 1
    assert inserted1 >= 1
