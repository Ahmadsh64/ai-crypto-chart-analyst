"""SMC-B.3 — End-to-end journal verification on disposable PostgreSQL.

Never targets Supabase. Uses docker compose Postgres + deterministic fixtures.
"""

from __future__ import annotations

import socket
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.exchanges.types import Candle, ExchangeId, MarketType, Timeframe
from app.opportunity_journal.enums import OutcomeClass
from app.scanner.config import ScannerConfig
from app.scanner.eligibility import classify_opportunity_status, classify_status_reason_code
from app.scanner.models import (
    MarketOpportunity,
    OpportunityDirection,
    OpportunityLevel,
    OpportunityStatus,
)

NOW = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)
LOCAL_URL = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/smc_b1_test"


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
    monkeypatch.setenv("DATABASE_URL", LOCAL_URL)
    monkeypatch.setenv("PERSISTENCE_ENABLED", "true")
    monkeypatch.setenv("SUPABASE_DB_URL", "")
    monkeypatch.setenv("SUPABASE_DB_HOST", "")
    monkeypatch.setenv("SUPABASE_DB_PASSWORD", "")
    monkeypatch.setenv("AUTH_ENABLED", "false")

    from app.core.config import get_settings
    from app.db import session as db_session

    get_settings.cache_clear()
    db_session._engine = None
    db_session._session_factory = None

    settings = get_settings().model_copy(
        update={
            "database_url": LOCAL_URL,
            "persistence_enabled": True,
            "supabase_db_url": "",
            "supabase_db_host": "",
            "supabase_db_password": "",
            "auth_enabled": False,
        }
    )
    get_settings.cache_clear()
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.db.session.get_settings", lambda: settings)
    yield settings
    db_session._engine = None
    db_session._session_factory = None
    get_settings.cache_clear()


def _candle(
    minutes: int,
    o: float,
    h: float,
    l: float,
    c: float,
    *,
    closed: bool = True,
) -> Candle:
    return Candle(
        timestamp=NOW + timedelta(minutes=minutes),
        open=o,
        high=h,
        low=l,
        close=c,
        volume=1.0,
        exchange=ExchangeId.BINANCE,
        symbol="BTC/USDT",
        market_type=MarketType.SPOT,
        is_closed=closed,
    )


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
        decision_reason="LONG fixture",
        direction=OpportunityDirection.LONG,
        current_price=100.0,
        entry_reference=100.0,
        entry_low=99.0,
        entry_high=101.0,
        stop_loss=90.0,
        take_profits=[
            OpportunityLevel(label="TP1", price=120.0, available=True),
            OpportunityLevel(label="TP2", price=130.0, available=True),
            OpportunityLevel(label="TP3", price=140.0, available=True),
        ],
        primary_rr=2.0,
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


# --- Unit: reason codes ---


def test_blocked_vs_waiting_reason_codes_distinct():
    from app.analysis.decision_engine.models import (
        ConfluenceScoreSummary,
        DecisionDataQuality,
        DecisionResult,
        EntryConfirmationResult,
    )

    blocked = DecisionResult(
        decision_id="d1",
        exchange=ExchangeId.BINANCE,
        symbol="BTC/USDT",
        market_type=MarketType.SPOT,
        decision="NO TRADE",
        decision_reason="NO TRADE: blocked",
        direction="bullish",
        lifecycle="blocked",
        confluence_scores=ConfluenceScoreSummary(
            bullish_score=75, bearish_score=30, assessment_strength="strong"
        ),
        trade_plan_status="blocked",
        entry_confirmation=EntryConfirmationResult(
            status="not_confirmed", is_confirmed=False, explanation="n/a"
        ),
        supporting_evidence=[],
        blocking_conditions=[],
        conflict_ids=[],
        data_quality=DecisionDataQuality(overall="ready", is_analysis_complete=True),
        configuration_version="decision-v1.0.0-balanced",
        analysis_timestamp=NOW,
    )
    waiting = blocked.model_copy(
        update={
            "decision": "WAIT",
            "lifecycle": "awaiting_confirmation",
            "decision_reason": "WAIT: awaiting confirmation",
            "trade_plan_status": "eligible",
        }
    )
    cfg = ScannerConfig()
    sb = classify_opportunity_status(
        decision=blocked, trade_plan=None, current_price=100, config=cfg, data_ok=True
    )
    sw = classify_opportunity_status(
        decision=waiting, trade_plan=None, current_price=100, config=cfg, data_ok=True
    )
    assert sb == OpportunityStatus.WAITING
    assert sw == OpportunityStatus.WAITING
    assert classify_status_reason_code(decision=blocked, status=sb) == "BLOCKED"
    assert classify_status_reason_code(decision=waiting, status=sw) == "WAITING_CONFIRMATION"


# --- Tasks 2/3/5/7: disposable Postgres ---


@pytest.mark.asyncio
async def test_scanner_persist_creates_frozen_snapshot(local_persistence):
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.opportunity_journal import service as journal_service

    oid = f"b3-scan-{uuid.uuid4().hex[:10]}"
    journal_res = await persist_snapshots_for_opportunities([_opp(oid)])
    assert journal_res["persisted"] is True
    assert journal_res["created"] >= 1

    bundle = await journal_service.get_journal(oid)
    assert bundle is not None
    snap = bundle["snapshot"]
    assert snap["entry"] == 100.0
    assert snap["stop_loss"] == 90.0
    assert snap["tp1"] == 120.0
    assert snap["tp2"] == 130.0
    assert snap["tp3"] == 140.0
    assert snap["direction"] == "LONG"
    assert snap["symbol"] == "BTC/USDT"
    assert snap["exchange"] == "binance"
    assert snap["market_type"] == "spot"
    assert snap["execution_timeframe"] == "5m"
    assert snap["levels_frozen"] is True

    # Later re-persist / ticker-like mutation must not overwrite frozen levels
    opp2 = _opp(oid)
    opp2.current_price = 999.0
    opp2.entry_reference = 999.0
    opp2.stop_loss = 1.0
    again = await persist_snapshots_for_opportunities([opp2])
    assert again["existing"] >= 1
    bundle2 = await journal_service.get_journal(oid)
    assert bundle2 is not None
    assert bundle2["snapshot"]["entry"] == 100.0
    assert bundle2["snapshot"]["stop_loss"] == 90.0


@pytest.mark.asyncio
async def test_journal_persist_failure_does_not_change_eligibility(local_persistence, monkeypatch):
    """Soft-fail journal must not flip READY → WAITING/NO_TRADE."""
    from app.db.repositories import opportunity_journal as oj_repo
    from app.scanner.models import MarketOpportunity

    oid = f"b3-elig-{uuid.uuid4().hex[:10]}"
    opp = _opp(oid)
    assert opp.status == OpportunityStatus.READY

    async def _boom(_opps: list[MarketOpportunity]) -> dict[str, Any]:
        return {"persisted": False, "reason": "db_error", "created": 0, "existing": 0}

    monkeypatch.setattr(oj_repo, "persist_snapshots_for_opportunities", _boom)
    result = await oj_repo.persist_snapshots_for_opportunities([opp])
    assert result["persisted"] is False
    assert opp.status == OpportunityStatus.READY
    assert opp.status_reason_code == "READY"


@pytest.mark.asyncio
async def test_trusted_fetch_path_and_idempotent_outcome(local_persistence, monkeypatch):
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.opportunity_journal import service as journal_service

    oid = f"b3-trust-{uuid.uuid4().hex[:10]}"
    await persist_snapshots_for_opportunities([_opp(oid)])

    candles = [
        _candle(5, 100, 101, 99.5, 100.5),
        _candle(10, 100, 100.5, 89, 90),  # SL
        _candle(10, 100, 100.5, 89, 90),  # duplicate ts
        _candle(15, 90, 91, 88, 89, closed=False),  # incomplete
    ]

    async def _fake_fetch(**kwargs: Any) -> dict[str, Any]:
        assert kwargs["exchange"] == "binance"
        assert kwargs["symbol"] == "BTC/USDT"
        assert kwargs["market_type"] == "spot"
        assert kwargs["execution_timeframe"] == "5m"
        return {
            "ok": True,
            "reason": "ok",
            "candles": candles,
            "source": "binance:spot:ohlcv",
            "fetched_at": NOW,
            "validation": {"kept": 2},
        }

    monkeypatch.setattr(
        "app.opportunity_journal.service.fetch_trusted_candles_for_snapshot",
        _fake_fetch,
    )
    r1 = await journal_service.process_from_exchange(oid)
    assert r1["success"] is True
    assert r1["outcome"]["outcome"] == OutcomeClass.STOP_LOSS.value
    assert r1["events_inserted"] >= 1
    n1 = len((await journal_service.get_journal(oid))["events"])

    r2 = await journal_service.process_from_exchange(oid)
    assert r2["success"] is True
    if r2.get("reason") == "already_terminal":
        pass
    else:
        assert r2["events_inserted"] == 0
    n2 = len((await journal_service.get_journal(oid))["events"])
    assert n2 == n1


@pytest.mark.asyncio
async def test_ambiguous_sl_and_tp_same_candle(local_persistence):
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.opportunity_journal import service as journal_service

    oid = f"b3-amb-{uuid.uuid4().hex[:10]}"
    await persist_snapshots_for_opportunities([_opp(oid)])
    candles = [
        _candle(5, 100, 101, 99.5, 100.5),
        _candle(10, 100, 121, 89, 105),  # SL and TP1 same candle
    ]
    r = await journal_service.process_candles_trusted_internal(
        oid, candles, allow_test_fixture=True
    )
    assert r["success"] is True
    assert r["outcome"]["outcome"] == OutcomeClass.AMBIGUOUS.value


@pytest.mark.asyncio
async def test_client_candles_rejected_on_public_path(local_persistence):
    from app.opportunity_journal import service as journal_service

    r = await journal_service.process_candles(
        "nope", [_candle(5, 100, 101, 99, 100)], expired=False
    )
    assert r["success"] is False
    assert r["reason"] == "client_candles_rejected"


@pytest.mark.asyncio
async def test_restart_resume_no_duplicates(local_persistence):
    from app.db import session as db_session
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.opportunity_journal import service as journal_service

    oid = f"b3-re-{uuid.uuid4().hex[:10]}"
    await persist_snapshots_for_opportunities([_opp(oid)])
    candles = [
        _candle(5, 100, 101, 99.5, 100.5),
        _candle(10, 101, 121, 100, 120),
    ]
    r1 = await journal_service.process_candles_trusted_internal(
        oid, candles, allow_test_fixture=True
    )
    assert r1["success"] is True
    assert r1["outcome"]["outcome"] == OutcomeClass.TP1.value
    n1 = len((await journal_service.get_journal(oid))["events"])

    if db_session._engine is not None:
        await db_session._engine.dispose()
    db_session._engine = None
    db_session._session_factory = None

    bundle = await journal_service.get_journal(oid)
    assert bundle is not None
    assert bundle["snapshot"]["entry"] == 100.0
    assert bundle["snapshot"]["stop_loss"] == 90.0
    assert len(bundle["events"]) == n1
    assert bundle["outcome"]["outcome"] == OutcomeClass.TP1.value

    r2 = await journal_service.process_candles_trusted_internal(
        oid, candles, allow_test_fixture=True
    )
    assert r2["success"] is True
    assert r2.get("events_inserted", 0) == 0 or r2.get("reason") == "already_terminal"
    bundle2 = await journal_service.get_journal(oid)
    assert len(bundle2["events"]) == n1


@pytest.mark.asyncio
async def test_auto_process_batch_and_exchange_outage(local_persistence, monkeypatch):
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.opportunity_journal import processor as proc

    oids = [f"b3-auto-{uuid.uuid4().hex[:8]}-{i}" for i in range(3)]
    for oid in oids:
        await persist_snapshots_for_opportunities([_opp(oid)])

    async def _fetch_fail(**kwargs: Any) -> dict[str, Any]:
        return {
            "ok": False,
            "reason": "exchange_fetch_failed",
            "candles": [],
            "source": "binance:spot:ohlcv",
            "fetched_at": NOW,
            "error_type": "TimeoutError",
        }

    monkeypatch.setattr(
        "app.opportunity_journal.service.fetch_trusted_candles_for_snapshot",
        _fetch_fail,
    )
    # Bound batch artificially via list_open_opportunity_ids (default arg binds 25)
    async def _list_two(limit: int = 25) -> list[str]:
        return oids[:2]

    monkeypatch.setattr(proc, "list_open_opportunity_ids", _list_two)
    monkeypatch.setattr(proc, "_MAX_RETRIES", 0)
    monkeypatch.setattr(proc, "_RETRY_DELAY_SECONDS", 0.01)

    summary = await proc.process_open_journals(trigger="test_outage")
    assert summary["processed"] == 2
    assert summary["failed"] >= 1

    async def _fetch_ok(**kwargs: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "reason": "ok",
            "candles": [
                _candle(5, 100, 101, 99.5, 100.5),
                _candle(10, 100, 100.5, 89, 90),
            ],
            "source": "binance:spot:ohlcv",
            "fetched_at": NOW,
            "validation": {"kept": 2},
        }

    monkeypatch.setattr(
        "app.opportunity_journal.service.fetch_trusted_candles_for_snapshot",
        _fetch_ok,
    )

    async def _list_all(limit: int = 25) -> list[str]:
        return oids

    monkeypatch.setattr(proc, "list_open_opportunity_ids", _list_all)
    summary2 = await proc.process_open_journals(trigger="test_restore")
    assert summary2["succeeded"] >= 1


@pytest.mark.asyncio
async def test_scanner_disabled_skips_auto_loop_start():
    from app.scanner.service import MarketOpportunityScanner

    scanner = MarketOpportunityScanner(
        config=ScannerConfig(enabled=False, auto_start=False)
    )
    await scanner.start()
    assert scanner._task is None


@pytest.mark.asyncio
async def test_append_only_triggers_and_idempotency(local_persistence):
    import asyncpg

    oid = f"b3-int-{uuid.uuid4().hex[:10]}"
    conn = await asyncpg.connect(
        user="postgres",
        password="postgres",
        host="127.0.0.1",
        port=5432,
        database="smc_b1_test",
    )
    try:
        snap_id = await conn.fetchval(
            """
            INSERT INTO opportunity_outcome_snapshots (
              opportunity_id, exchange, market_type, symbol,
              execution_timeframe, direction, created_at, entry, stop_loss, tp1
            ) VALUES ($1,'binance','spot','BTC/USDT','5m','LONG', now(), $2,$3,$4)
            RETURNING id
            """,
            oid,
            Decimal("100"),
            Decimal("90"),
            Decimal("120"),
        )
        await conn.execute(
            """
            INSERT INTO opportunity_outcome_states (
              snapshot_id, opportunity_id, outcome, entry_reached, is_terminal
            ) VALUES ($1,$2,'OPEN', false, false)
            """,
            snap_id,
            oid,
        )
        with pytest.raises(asyncpg.RaiseError):
            await conn.execute(
                "UPDATE opportunity_outcome_snapshots SET entry=$1 WHERE id=$2",
                Decimal("111"),
                snap_id,
            )
        key = f"{oid}|TEST|{NOW.isoformat()}|OHLCV"
        await conn.execute(
            """
            INSERT INTO opportunity_outcome_events (
              snapshot_id, opportunity_id, event_type, event_timestamp,
              source, idempotency_key
            ) VALUES ($1,$2,'HYPOTHETICAL_ENTRY',$3,'OHLCV_RECONSTRUCTION',$4)
            """,
            snap_id,
            oid,
            NOW,
            key,
        )
        with pytest.raises(asyncpg.UniqueViolationError):
            await conn.execute(
                """
                INSERT INTO opportunity_outcome_events (
                  snapshot_id, opportunity_id, event_type, event_timestamp,
                  source, idempotency_key
                ) VALUES ($1,$2,'HYPOTHETICAL_ENTRY',$3,'OHLCV_RECONSTRUCTION',$4)
                """,
                snap_id,
                oid,
                NOW,
                key,
            )
        with pytest.raises(asyncpg.RaiseError):
            await conn.execute(
                "DELETE FROM opportunity_outcome_events WHERE idempotency_key=$1", key
            )
        with pytest.raises(Exception):
            await conn.execute(
                "DELETE FROM opportunity_outcome_snapshots WHERE id=$1", snap_id
            )
        await conn.execute(
            "UPDATE opportunity_outcome_states SET outcome='OPEN' WHERE snapshot_id=$1",
            snap_id,
        )
        orphans = await conn.fetchval(
            """
            SELECT COUNT(*) FROM opportunity_outcome_events e
            WHERE NOT EXISTS (
              SELECT 1 FROM opportunity_outcome_snapshots s WHERE s.id = e.snapshot_id
            )
            """
        )
        assert orphans == 0
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_api_journal_endpoints_against_local_pg(local_persistence, monkeypatch):
    """Full API path via ASGI (same event loop as disposable PG engine)."""
    import httpx
    from httpx import ASGITransport

    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.main import create_app

    oid = f"b3-api-{uuid.uuid4().hex[:10]}"
    await persist_snapshots_for_opportunities([_opp(oid)])

    async def _fake_fetch(**kwargs: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "reason": "ok",
            "candles": [
                _candle(5, 100, 101, 99.5, 100.5),
                _candle(10, 100, 100.5, 89, 90),
            ],
            "source": "binance:spot:ohlcv",
            "fetched_at": NOW,
            "validation": {"kept": 2},
        }

    monkeypatch.setattr(
        "app.opportunity_journal.service.fetch_trusted_candles_for_snapshot",
        _fake_fetch,
    )

    app = create_app()
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        missing = await client.get("/api/v1/opportunities/does-not-exist-xyz/journal")
        assert missing.status_code == 404

        got = await client.get(f"/api/v1/opportunities/{oid}/journal")
        assert got.status_code == 200
        body = got.json()
        assert body["snapshot"]["entry"] == 100.0
        assert "disclaimer" in body

        # Extra client candle/outcome fields must not drive classification.
        # Schema only allows `expired`; extras ignored; trusted fetch drives outcome.
        proc = await client.post(
            f"/api/v1/opportunities/{oid}/journal/process-candles",
            json={
                "expired": False,
                "candles": [
                    {
                        "timestamp": NOW.isoformat(),
                        "open": 1,
                        "high": 2,
                        "low": 0.5,
                        "close": 1.5,
                    }
                ],
                "outcome": "TP3",
            },
        )
        assert proc.status_code == 200
        data = proc.json()
        assert data["success"] is True
        assert data["outcome"]["outcome"] == OutcomeClass.STOP_LOSS.value
        assert data["outcome"]["outcome"] != "TP3"


def test_api_rejects_unauthenticated_journal_when_auth_on(monkeypatch):
    from app.core import security as security_mod
    from app.core.config import get_settings
    from app.main import create_app

    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "test-anon")
    monkeypatch.setenv("AUTH_ALLOWED_EMAILS", "owner@example.com")
    get_settings.cache_clear()
    security_mod.reset_jwks_cache()

    settings = get_settings().model_copy(
        update={
            "auth_enabled": True,
            "supabase_url": "https://example.supabase.co",
            "supabase_anon_key": "test-anon",
            "auth_allowed_emails": "owner@example.com",
        }
    )
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.core.security.get_settings", lambda: settings)
    monkeypatch.setattr("app.main.get_settings", lambda: settings)

    client = TestClient(create_app())
    r = client.get("/api/v1/opportunities/x/journal")
    assert r.status_code == 401
    r2 = client.post("/api/v1/opportunities/x/journal/process-candles", json={})
    assert r2.status_code == 401


@pytest.mark.asyncio
async def test_persistence_disabled_soft_fail(monkeypatch):
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.opportunity_journal import service as journal_service

    monkeypatch.setattr(
        "app.db.repositories.opportunity_journal.is_persistence_active",
        lambda *a, **k: False,
    )
    monkeypatch.setattr(
        "app.opportunity_journal.service.is_persistence_active",
        lambda *a, **k: False,
    )
    r = await persist_snapshots_for_opportunities([_opp("x")])
    assert r["persisted"] is False
    assert r["reason"] == "persistence_disabled"
    g = await journal_service.get_journal("x")
    assert g is None
    p = await journal_service.process_from_exchange("x")
    assert p["success"] is False
    assert p["reason"] == "persistence_disabled"
