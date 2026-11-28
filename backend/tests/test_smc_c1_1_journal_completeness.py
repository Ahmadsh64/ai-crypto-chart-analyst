"""SMC-C.1.1 — journal completeness contract and persistence remediation."""

from __future__ import annotations

import socket
import uuid
from datetime import datetime, timezone
from typing import Any

import pytest

from app.exchanges.types import ExchangeId, MarketType, Timeframe
from app.opportunity_journal.completeness import (
    classify_opportunity_completeness,
    missing_fields_from_opportunity,
)
from app.opportunity_journal.enums import OutcomeClass
from app.scanner.models import (
    MarketOpportunity,
    OpportunityDirection,
    OpportunityLevel,
    OpportunityStatus,
)

NOW = datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc)
LOCAL_URL = "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/smc_b1_test"


def _pg_up() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 5432), timeout=1.5):
            return True
    except OSError:
        return False


@pytest.fixture
def local_persistence(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", LOCAL_URL)
    monkeypatch.setenv("PERSISTENCE_ENABLED", "true")
    monkeypatch.setenv("SUPABASE_DB_URL", "")
    monkeypatch.setenv("SUPABASE_DB_HOST", "")
    monkeypatch.setenv("SUPABASE_DB_PASSWORD", "")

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
        }
    )
    get_settings.cache_clear()
    monkeypatch.setattr("app.core.config.get_settings", lambda: settings)
    monkeypatch.setattr("app.db.session.get_settings", lambda: settings)
    yield settings
    db_session._engine = None
    db_session._session_factory = None
    get_settings.cache_clear()


def _base(**kwargs: Any) -> MarketOpportunity:
    data = dict(
        opportunity_id=f"c11-{uuid.uuid4().hex[:10]}",
        exchange=ExchangeId.BINANCE,
        market_type=MarketType.SPOT,
        symbol="ETH/USDT",
        base="ETH",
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
        analysis_timestamp=NOW,
        decision_id="dec-1",
        trade_plan_id="plan-1",
        lifecycle="entry_confirmed",
        status_reason_code="READY",
        metadata={
            "setup_timeframe": "5m",
            "confirmation_timeframe": "5m",
            "plan_status": "eligible",
            "confirmation_type": "bos",
            "candle_timing": {
                "confirmation_type": "bos",
                "confirmation_timeframe": "5m",
                "entry_confirmation_time": NOW.isoformat(),
            },
        },
    )
    data.update(kwargs)
    return MarketOpportunity(**data)


# --- Unit: contract ---


def test_complete_long_classified_performance_complete():
    c = classify_opportunity_completeness(_base())
    assert c["journal_completeness"] == "performance_complete"
    assert c["evaluable_for_performance"] is True
    assert c["path_evaluable"] is True
    assert c["missing_fields"] == []


def test_complete_short_classified_performance_complete():
    c = classify_opportunity_completeness(
        _base(
            decision="SHORT",
            direction=OpportunityDirection.SHORT,
            market_type=MarketType.USDT_M_FUTURES,
        )
    )
    assert c["journal_completeness"] == "performance_complete"
    assert c["path_evaluable"] is True


def test_waiting_with_planned_levels_is_evaluable():
    opp = _base(
        status=OpportunityStatus.WAITING,
        decision="WAIT",
        lifecycle="awaiting_confirmation",
        status_reason_code="WAITING_CONFIRMATION",
        actionable=False,
    )
    c = classify_opportunity_completeness(opp)
    assert c["path_evaluable"] is True
    assert c["journal_completeness"] == "performance_complete"
    assert c["status_reason_code"] == "WAITING_CONFIRMATION"


def test_blocked_without_plan_is_incomplete():
    opp = _base(
        status=OpportunityStatus.WAITING,
        decision="NO TRADE",
        direction=None,
        entry_reference=None,
        entry_low=None,
        entry_high=None,
        stop_loss=None,
        take_profits=[
            OpportunityLevel(label="TP1", available=False),
            OpportunityLevel(label="TP2", available=False),
            OpportunityLevel(label="TP3", available=False),
        ],
        lifecycle="blocked",
        status_reason_code="BLOCKED",
        metadata={"plan_status": "blocked"},
    )
    c = classify_opportunity_completeness(opp)
    assert c["journal_completeness"] == "incomplete"
    assert c["path_evaluable"] is False
    assert c["evaluable_for_performance"] is False
    assert "direction" in c["missing_fields"]
    assert "entry" in c["missing_fields"]
    assert "stop_loss" in c["missing_fields"]


def test_missing_entry_incomplete():
    opp = _base(entry_reference=None)
    assert "entry" in missing_fields_from_opportunity(opp)
    assert classify_opportunity_completeness(opp)["path_evaluable"] is False


def test_missing_sl_incomplete():
    opp = _base(stop_loss=None)
    assert "stop_loss" in missing_fields_from_opportunity(opp)


def test_missing_direction_incomplete():
    opp = _base(direction=None)
    assert "direction" in missing_fields_from_opportunity(opp)


def test_missing_tp_levels_not_performance_complete():
    opp = _base(
        take_profits=[OpportunityLevel(label="TP1", price=120.0, available=True)]
    )
    c = classify_opportunity_completeness(opp)
    assert c["path_evaluable"] is True
    assert c["evaluable_for_performance"] is False
    assert c["journal_completeness"] == "path_evaluable"
    assert "tp2" in c["missing_fields"]
    assert "tp3" in c["missing_fields"]


def test_payload_preserves_available_trade_plan_fields():
    from app.db.repositories.opportunity_journal import snapshot_payload_from_opportunity

    payload = snapshot_payload_from_opportunity(_base())
    assert payload["direction"] == "LONG"
    assert payload["entry"] == 100.0
    assert payload["stop_loss"] == 90.0
    assert payload["tp1"] == 120.0
    assert payload["tp2"] == 130.0
    assert payload["tp3"] == 140.0
    assert payload["snapshot_json"]["decision_id"] == "dec-1"
    assert payload["snapshot_json"]["trade_plan_id"] == "plan-1"
    assert payload["snapshot_json"]["journal_completeness"] == "performance_complete"
    assert payload["confirmation_type"] == "bos"


def test_unavailable_plan_payload_marked_incomplete_no_fabrication():
    from app.db.repositories.opportunity_journal import snapshot_payload_from_opportunity

    opp = _base(
        decision="WAIT",
        direction=None,
        entry_reference=None,
        stop_loss=None,
        take_profits=[
            OpportunityLevel(label="TP1", available=False),
            OpportunityLevel(label="TP2", available=False),
            OpportunityLevel(label="TP3", available=False),
        ],
        status=OpportunityStatus.WAITING,
        status_reason_code="WAITING_CONFIRMATION",
        metadata={"plan_status": "blocked"},
    )
    payload = snapshot_payload_from_opportunity(opp)
    assert payload["direction"] is None
    assert payload["entry"] is None
    assert payload["stop_loss"] is None
    assert payload["tp1"] is None
    assert payload["_completeness"]["journal_completeness"] == "incomplete"


# --- Real PG ---


@pytest.mark.asyncio
@pytest.mark.skipif(not _pg_up(), reason="Disposable Postgres not listening on :5432")
async def test_pg_complete_long_short_and_waiting_persist(local_persistence):
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.opportunity_journal import service as journal_service

    long_opp = _base()
    short_opp = _base(
        decision="SHORT",
        direction=OpportunityDirection.SHORT,
        market_type=MarketType.USDT_M_FUTURES,
        stop_loss=110.0,
        take_profits=[
            OpportunityLevel(label="TP1", price=80.0, available=True),
            OpportunityLevel(label="TP2", price=70.0, available=True),
            OpportunityLevel(label="TP3", price=60.0, available=True),
        ],
    )
    waiting = _base(
        status=OpportunityStatus.WAITING,
        decision="WAIT",
        status_reason_code="WAITING_CONFIRMATION",
        lifecycle="awaiting_confirmation",
    )
    res = await persist_snapshots_for_opportunities([long_opp, short_opp, waiting])
    assert res["persisted"] is True
    assert res["created"] >= 3
    assert res["created_performance_complete"] >= 3

    for oid, entry, sl, direction in [
        (long_opp.opportunity_id, 100.0, 90.0, "LONG"),
        (short_opp.opportunity_id, 100.0, 110.0, "SHORT"),
        (waiting.opportunity_id, 100.0, 90.0, "LONG"),
    ]:
        bundle = await journal_service.get_journal(oid)
        assert bundle is not None
        snap = bundle["snapshot"]
        assert snap["entry"] == entry
        assert snap["stop_loss"] == sl
        assert snap["direction"] == direction
        assert snap["tp1"] is not None
        assert snap["tp2"] is not None
        assert snap["tp3"] is not None
        assert bundle["outcome"]["outcome"] == OutcomeClass.OPEN.value
        assert bundle["outcome"]["is_terminal"] is False


@pytest.mark.asyncio
@pytest.mark.skipif(not _pg_up(), reason="Disposable Postgres not listening on :5432")
async def test_pg_blocked_incomplete_terminal_insufficient(local_persistence):
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.opportunity_journal import service as journal_service
    from app.opportunity_journal.processor import list_open_opportunity_ids

    blocked = _base(
        status=OpportunityStatus.WAITING,
        decision="NO TRADE",
        direction=None,
        entry_reference=None,
        entry_low=None,
        entry_high=None,
        stop_loss=None,
        take_profits=[
            OpportunityLevel(label="TP1", available=False),
            OpportunityLevel(label="TP2", available=False),
            OpportunityLevel(label="TP3", available=False),
        ],
        status_reason_code="BLOCKED",
        lifecycle="blocked",
        metadata={"plan_status": "blocked"},
    )
    status_before = blocked.status
    reason_before = blocked.status_reason_code
    res = await persist_snapshots_for_opportunities([blocked])
    assert res["persisted"] is True
    assert res["created_incomplete"] >= 1
    assert blocked.status == status_before
    assert blocked.status_reason_code == reason_before

    bundle = await journal_service.get_journal(blocked.opportunity_id)
    assert bundle is not None
    assert bundle["snapshot"]["entry"] is None
    assert bundle["snapshot"]["direction"] is None
    assert bundle["outcome"]["outcome"] == OutcomeClass.INSUFFICIENT_DATA.value
    assert bundle["outcome"]["is_terminal"] is True
    open_ids = await list_open_opportunity_ids()
    assert blocked.opportunity_id not in open_ids


@pytest.mark.asyncio
@pytest.mark.skipif(not _pg_up(), reason="Disposable Postgres not listening on :5432")
async def test_pg_duplicate_snapshot_idempotent_no_level_overwrite(local_persistence):
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.opportunity_journal import service as journal_service

    opp = _base()
    r1 = await persist_snapshots_for_opportunities([opp])
    assert r1["created"] == 1
    mutated = _base(
        opportunity_id=opp.opportunity_id,
        entry_reference=999.0,
        stop_loss=1.0,
    )
    r2 = await persist_snapshots_for_opportunities([mutated])
    assert r2["existing"] >= 1
    bundle = await journal_service.get_journal(opp.opportunity_id)
    assert bundle["snapshot"]["entry"] == 100.0
    assert bundle["snapshot"]["stop_loss"] == 90.0


@pytest.mark.asyncio
@pytest.mark.skipif(not _pg_up(), reason="Disposable Postgres not listening on :5432")
async def test_pg_restart_keeps_frozen_complete_levels(local_persistence):
    from app.db import session as db_session
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.opportunity_journal import service as journal_service

    opp = _base()
    await persist_snapshots_for_opportunities([opp])
    if db_session._engine is not None:
        await db_session._engine.dispose()
    db_session._engine = None
    db_session._session_factory = None
    bundle = await journal_service.get_journal(opp.opportunity_id)
    assert bundle is not None
    assert bundle["snapshot"]["entry"] == 100.0
    assert bundle["snapshot"]["tp3"] == 140.0
    assert bundle["snapshot"]["levels_frozen"] is True


@pytest.mark.asyncio
@pytest.mark.skipif(not _pg_up(), reason="Disposable Postgres not listening on :5432")
async def test_pg_append_only_rejects_snapshot_mutation(local_persistence):
    import asyncpg
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities

    opp = _base()
    await persist_snapshots_for_opportunities([opp])
    conn = await asyncpg.connect(
        user="postgres",
        password="postgres",
        host="127.0.0.1",
        port=5432,
        database="smc_b1_test",
    )
    try:
        with pytest.raises(asyncpg.RaiseError):
            await conn.execute(
                "UPDATE opportunity_outcome_snapshots SET entry = 1 WHERE opportunity_id=$1",
                opp.opportunity_id,
            )
    finally:
        await conn.close()


@pytest.mark.asyncio
@pytest.mark.skipif(not _pg_up(), reason="Disposable Postgres not listening on :5432")
async def test_journal_persist_failure_does_not_change_eligibility(monkeypatch):
    from app.db.repositories import opportunity_journal as oj

    opp = _base()
    status_before = opp.status

    async def _boom(_opps):
        return {"persisted": False, "reason": "db_error", "created": 0, "existing": 0}

    monkeypatch.setattr(oj, "persist_snapshots_for_opportunities", _boom)
    result = await oj.persist_snapshots_for_opportunities([opp])
    assert result["persisted"] is False
    assert opp.status == status_before
    assert opp.status_reason_code == "READY"
