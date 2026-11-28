"""SMC-B.1 — journal integrity, trusted candles, lifecycle semantics (unit + PG)."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.exchanges.types import Candle, ExchangeId, MarketType, Timeframe
from app.opportunity_journal.candle_validation import validate_and_sanitize_candles
from app.opportunity_journal.service import process_candles, process_candles_trusted_internal
from app.scanner.eligibility import classify_opportunity_status, classify_status_reason_code
from app.scanner.models import OpportunityStatus

NOW = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)

# Disposable local Postgres (docker compose db). Skip cleanly if unavailable.
_PG_URL = os.environ.get(
    "SMC_B1_TEST_DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/smc_b1_test",
)


def _candle(
    minutes: int,
    o: float,
    h: float,
    l: float,
    c: float,
    *,
    closed: bool = True,
    symbol: str = "BTC/USDT",
) -> Candle:
    return Candle(
        timestamp=NOW + timedelta(minutes=minutes),
        open=o,
        high=h,
        low=l,
        close=c,
        volume=1.0,
        exchange=ExchangeId.BINANCE,
        symbol=symbol,
        market_type=MarketType.SPOT,
        is_closed=closed,
    )


def test_validate_drops_incomplete_and_duplicates():
    candles = [
        _candle(5, 100, 101, 99, 100, closed=False),
        _candle(10, 100, 101, 99, 100),
        _candle(10, 100, 102, 99, 101),  # duplicate ts
        _candle(15, 101, 103, 100, 102),
    ]
    result = validate_and_sanitize_candles(candles)
    assert result.dropped_incomplete == 1
    assert result.dropped_duplicate >= 1
    assert len(result.candles) == 2
    assert all(c.is_closed for c in result.candles)


def test_validate_rejects_exchange_mismatch():
    candles = [_candle(5, 100, 101, 99, 100)]
    result = validate_and_sanitize_candles(candles, expect_exchange="bybit")
    assert result.ok is False
    assert result.candles == []


@pytest.mark.asyncio
async def test_public_process_candles_rejects_client_ohlcv():
    result = await process_candles(
        "any-id",
        [_candle(5, 100, 101, 99, 100)],
        expired=False,
    )
    assert result["success"] is False
    assert result["reason"] == "client_candles_rejected"


def test_blocked_reason_code_distinct_from_waiting_confirmation():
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
        decision_reason="NO TRADE: The trade plan is blocked (eligibility requirements not met).",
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
    from app.scanner.config import ScannerConfig

    cfg = ScannerConfig()
    st_blocked = classify_opportunity_status(
        decision=blocked, trade_plan=None, current_price=100, config=cfg, data_ok=True
    )
    st_waiting = classify_opportunity_status(
        decision=waiting, trade_plan=None, current_price=100, config=cfg, data_ok=True
    )
    assert st_blocked == OpportunityStatus.WAITING
    assert st_waiting == OpportunityStatus.WAITING
    assert classify_status_reason_code(decision=blocked, status=st_blocked) == "BLOCKED"
    assert (
        classify_status_reason_code(decision=waiting, status=st_waiting)
        == "WAITING_CONFIRMATION"
    )


def test_alembic_head_0006_length():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0006_journal_append_only"]
    assert len("0006_journal_append_only") <= 32


def _pg_available() -> bool:
    import socket

    try:
        host = "127.0.0.1"
        port = 5432
        with socket.create_connection((host, port), timeout=1.5):
            return True
    except OSError:
        return False


@pytest.mark.skipif(not _pg_available(), reason="Disposable Postgres not listening on :5432")
def test_real_pg_journal_tables_and_triggers_exist():
    """Real PostgreSQL check against disposable docker DB (not FakeOp)."""
    import asyncio

    import asyncpg

    async def _run() -> None:
        # Parse local URL without logging credentials
        conn = await asyncpg.connect(
            user="postgres",
            password="postgres",
            host="127.0.0.1",
            port=5432,
            database="smc_b1_test",
        )
        try:
            ver = await conn.fetchval("SELECT version_num FROM alembic_version")
            assert ver == "0006_journal_append_only"
            tables = await conn.fetch(
                "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                "AND tablename LIKE 'opportunity_outcome_%' ORDER BY 1"
            )
            names = [r["tablename"] for r in tables]
            assert names == [
                "opportunity_outcome_events",
                "opportunity_outcome_snapshots",
                "opportunity_outcome_states",
            ]
            # Unique idempotency
            idx = await conn.fetchval(
                "SELECT 1 FROM pg_constraint WHERE conname="
                "'uq_opportunity_outcome_events_idempotency'"
            )
            assert idx == 1
            # Triggers present
            trig = await conn.fetch(
                "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal "
                "AND tgrelid = 'opportunity_outcome_snapshots'::regclass"
            )
            tnames = {r["tgname"] for r in trig}
            assert "trg_forbid_oos_update" in tnames
            assert "trg_forbid_oos_delete" in tnames
        finally:
            await conn.close()

    asyncio.run(_run())


@pytest.mark.skipif(not _pg_available(), reason="Disposable Postgres not listening on :5432")
def test_real_pg_snapshot_immutable_and_idempotent_events():
    import asyncio
    import uuid
    from decimal import Decimal

    import asyncpg

    async def _run() -> None:
        conn = await asyncpg.connect(
            user="postgres",
            password="postgres",
            host="127.0.0.1",
            port=5432,
            database="smc_b1_test",
        )
        oid = f"test-{uuid.uuid4().hex[:12]}"
        try:
            snap_id = await conn.fetchval(
                """
                INSERT INTO opportunity_outcome_snapshots (
                  opportunity_id, exchange, market_type, symbol,
                  execution_timeframe, direction, created_at,
                  entry, stop_loss, tp1
                ) VALUES ($1,'binance','spot','BTC/USDT','5m','LONG', now(),
                          $2,$3,$4)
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
            # UPDATE snapshot must fail
            with pytest.raises(asyncpg.RaiseError):
                await conn.execute(
                    "UPDATE opportunity_outcome_snapshots SET entry=$1 WHERE id=$2",
                    Decimal("111"),
                    snap_id,
                )
            entry = await conn.fetchval(
                "SELECT entry FROM opportunity_outcome_snapshots WHERE id=$1", snap_id
            )
            assert entry == Decimal("100")

            key = f"{oid}|HYPOTHETICAL_ENTRY|{NOW.isoformat()}|OHLCV"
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
            # Duplicate idempotency key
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
            # DELETE event must fail (append-only trigger)
            with pytest.raises(asyncpg.RaiseError):
                await conn.execute(
                    "DELETE FROM opportunity_outcome_events WHERE idempotency_key=$1",
                    key,
                )
            # DELETE snapshot must fail while children exist (RESTRICT + trigger)
            with pytest.raises(Exception):
                await conn.execute(
                    "DELETE FROM opportunity_outcome_snapshots WHERE id=$1", snap_id
                )
        finally:
            await conn.close()

    asyncio.run(_run())
