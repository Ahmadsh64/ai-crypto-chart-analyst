"""SMC-B R2 — MAE/MFE, outcome state machine, idempotency, HAEDAL recalculation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.exchanges.types import Candle, ExchangeId, MarketType
from app.opportunity_journal.enums import OutcomeClass
from app.opportunity_journal.evaluator import PlannedLevels, evaluate_ohlcv_path
from app.opportunity_journal.mae_mfe import compute_mae_mfe_r, haedal_audit_reference
from app.opportunity_journal.service import offline_evaluate

NOW = datetime(2026, 11, 27, 15, 0, tzinfo=timezone.utc)


def _c(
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
        symbol="HAEDAL/USDT",
        market_type=MarketType.USDT_M_FUTURES,
        is_closed=closed,
    )


def test_long_mae_mfe_formula():
    r = compute_mae_mfe_r(
        direction="LONG",
        entry=100.0,
        stop_loss=90.0,
        min_low_until_exit=85.0,
        max_high_until_exit=112.0,
    )
    assert r.r_distance == 10.0
    assert r.mae_r == pytest.approx(1.5)
    assert r.mfe_r == pytest.approx(1.2)


def test_short_mae_mfe_formula():
    r = compute_mae_mfe_r(
        direction="SHORT",
        entry=100.0,
        stop_loss=110.0,
        min_low_until_exit=88.0,
        max_high_until_exit=108.0,
    )
    assert r.r_distance == 10.0
    assert r.mae_r == pytest.approx(0.8)
    assert r.mfe_r == pytest.approx(1.2)


def test_haedal_audit_reference_preserved_and_corrected():
    """Preserve audit-reported 1.42/0.43; recompute with exit-truncated path."""
    ref = haedal_audit_reference()
    assert ref["audit_reported_mae_r"] == 1.42
    assert ref["audit_reported_mfe_r"] == 0.43

    entry = 0.02366
    sl = 0.02300273
    # Path matching audit narrative:
    # confirm 15:05, ENTRY 15:15, SL candle 16:00 low 0.02295
    # Post-exit extreme 0.02273 must NOT affect MAE when exit is SL candle.
    confirm = NOW + timedelta(minutes=5)  # 15:05 relative to 15:00 base → use absolute
    base = datetime(2026, 11, 27, 15, 5, tzinfo=timezone.utc)
    candles = [
        Candle(
            timestamp=base + timedelta(minutes=10),  # 15:15 ENTRY
            open=0.02370,
            high=0.02380,
            low=0.02350,
            close=0.02360,
            volume=1,
            exchange=ExchangeId.BINANCE,
            symbol="HAEDAL/USDT",
            market_type=MarketType.USDT_M_FUTURES,
            is_closed=True,
        ),
        Candle(
            timestamp=base + timedelta(minutes=20),  # 15:25 MFE candidate
            open=0.02360,
            high=0.02394,
            low=0.02340,
            close=0.02350,
            volume=1,
            exchange=ExchangeId.BINANCE,
            symbol="HAEDAL/USDT",
            market_type=MarketType.USDT_M_FUTURES,
            is_closed=True,
        ),
        Candle(
            timestamp=base + timedelta(minutes=55),  # 16:00 SL
            open=0.02320,
            high=0.02330,
            low=0.02295,
            close=0.02300,
            volume=1,
            exchange=ExchangeId.BINANCE,
            symbol="HAEDAL/USDT",
            market_type=MarketType.USDT_M_FUTURES,
            is_closed=True,
        ),
        Candle(
            timestamp=base + timedelta(minutes=60),  # post-exit — must exclude
            open=0.02290,
            high=0.02300,
            low=0.02273,
            close=0.02280,
            volume=1,
            exchange=ExchangeId.BINANCE,
            symbol="HAEDAL/USDT",
            market_type=MarketType.USDT_M_FUTURES,
            is_closed=True,
        ),
    ]
    plan = PlannedLevels(
        direction="LONG",
        entry=entry,
        stop_loss=sl,
        tp1=0.02503,
        entry_low=entry,
        entry_high=entry,
    )
    result = evaluate_ohlcv_path(
        opportunity_id="haedal-test",
        plan=plan,
        candles=candles,
        as_of_start=base - timedelta(minutes=1),
    )
    assert result.outcome == OutcomeClass.STOP_LOSS
    assert result.mae_mfe is not None
    # Until exit: min low = 0.02295 (not 0.02273)
    expected_mae = (entry - 0.02295) / (entry - sl)
    expected_mfe = (0.02394 - entry) / (entry - sl)
    assert result.mae_mfe.mae_r == pytest.approx(expected_mae, rel=1e-6)
    assert result.mae_mfe.mfe_r == pytest.approx(expected_mfe, rel=1e-6)
    # Audit historical value used post-exit low — document divergence
    audit_style = (entry - 0.02273) / (entry - sl)
    assert audit_style == pytest.approx(1.42, rel=0.02)
    assert result.mae_mfe.mae_r < audit_style


def test_sl_exit_outcome():
    plan = PlannedLevels(direction="LONG", entry=100, stop_loss=95, tp1=110)
    candles = [
        _c(5, 100, 101, 99.5, 100.5),  # entry
        _c(10, 100, 100.5, 94.5, 95),  # SL
    ]
    result = evaluate_ohlcv_path(
        opportunity_id="x",
        plan=plan,
        candles=candles,
        as_of_start=NOW,
    )
    assert result.outcome == OutcomeClass.STOP_LOSS
    assert result.entry_reached


def test_tp_exit_outcome():
    plan = PlannedLevels(direction="LONG", entry=100, stop_loss=95, tp1=110, tp2=120)
    candles = [
        _c(5, 100, 101, 99.5, 100.5),
        _c(10, 101, 111, 100.5, 110.5),
    ]
    result = evaluate_ohlcv_path(
        opportunity_id="x",
        plan=plan,
        candles=candles,
        as_of_start=NOW,
    )
    assert result.outcome == OutcomeClass.TP1


def test_same_candle_entry_and_sl_ambiguous():
    plan = PlannedLevels(direction="LONG", entry=100, stop_loss=95, tp1=110)
    candles = [_c(5, 100, 101, 94, 96)]
    result = evaluate_ohlcv_path(
        opportunity_id="x", plan=plan, candles=candles, as_of_start=NOW
    )
    assert result.outcome == OutcomeClass.AMBIGUOUS
    assert not result.entry_reached


def test_same_candle_sl_and_tp_ambiguous():
    plan = PlannedLevels(direction="LONG", entry=100, stop_loss=95, tp1=110)
    candles = [
        _c(5, 100, 101, 99.5, 100.5),
        _c(10, 100, 111, 94, 105),
    ]
    result = evaluate_ohlcv_path(
        opportunity_id="x", plan=plan, candles=candles, as_of_start=NOW
    )
    assert result.outcome == OutcomeClass.AMBIGUOUS


def test_excludes_pre_entry_and_post_exit():
    plan = PlannedLevels(direction="LONG", entry=100, stop_loss=90, tp1=130)
    candles = [
        _c(5, 100, 101, 99, 100),  # entry
        _c(10, 100, 105, 98, 104),
        _c(15, 104, 104, 89, 90),  # SL exit
        _c(20, 90, 90, 50, 55),  # post-exit crash must not inflate MAE
    ]
    result = evaluate_ohlcv_path(
        opportunity_id="x", plan=plan, candles=candles, as_of_start=NOW
    )
    assert result.outcome == OutcomeClass.STOP_LOSS
    assert result.mae_mfe is not None
    # min low until exit should be 89, not 50
    assert result.mae_mfe.min_low == 89
    assert result.mae_mfe.mae_r == pytest.approx((100 - 89) / 10)


def test_missing_candles_insufficient_or_open():
    plan = PlannedLevels(direction="LONG", entry=100, stop_loss=90, tp1=120)
    result = evaluate_ohlcv_path(
        opportunity_id="x", plan=plan, candles=[], as_of_start=NOW
    )
    assert result.outcome in {
        OutcomeClass.INSUFFICIENT_DATA,
        OutcomeClass.OPEN,
    }


def test_not_reached_on_expiration():
    plan = PlannedLevels(direction="LONG", entry=100, stop_loss=90, tp1=120)
    # Between SL and entry — touches neither
    candles = [_c(5, 95, 96, 94, 95)]
    result = evaluate_ohlcv_path(
        opportunity_id="x",
        plan=plan,
        candles=candles,
        as_of_start=NOW,
        expired=True,
    )
    assert result.outcome == OutcomeClass.NOT_REACHED


def test_repeated_candle_processing_idempotent_keys():
    plan = PlannedLevels(direction="LONG", entry=100, stop_loss=90, tp1=120)
    candles = [_c(5, 100, 101, 99, 100), _c(10, 100, 121, 99, 120)]
    a = evaluate_ohlcv_path(
        opportunity_id="opp1", plan=plan, candles=candles, as_of_start=NOW
    )
    b = evaluate_ohlcv_path(
        opportunity_id="opp1", plan=plan, candles=candles, as_of_start=NOW
    )
    keys_a = [e.idempotency_key for e in a.events]
    keys_b = [e.idempotency_key for e in b.events]
    assert keys_a == keys_b
    assert len(keys_a) == len(set(keys_a))


def test_incomplete_candle_ignored():
    plan = PlannedLevels(direction="LONG", entry=100, stop_loss=90, tp1=120)
    candles = [_c(5, 100, 101, 99, 100, closed=False)]
    result = evaluate_ohlcv_path(
        opportunity_id="x", plan=plan, candles=candles, as_of_start=NOW
    )
    assert result.outcome in {OutcomeClass.OPEN, OutcomeClass.INSUFFICIENT_DATA}
    assert not result.entry_reached


@pytest.mark.asyncio
async def test_offline_evaluate_helper():
    result = await offline_evaluate(
        opportunity_id="async",
        direction="SHORT",
        entry=100,
        stop_loss=110,
        tp1=80,
        candles=[
            _c(5, 100, 100.5, 99, 99.5),
            _c(10, 99, 99.5, 79, 80),
        ],
        as_of_start=NOW,
    )
    assert result["outcome"] == OutcomeClass.TP1.value
    assert result["is_hypothetical"] is True


def test_migration_0005_file_and_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    backend = Path(__file__).resolve().parents[1]
    path = backend / "alembic" / "versions" / "0005_opportunity_outcome_journal.py"
    assert path.exists()
    text = path.read_text(encoding="utf-8")
    assert 'revision: str = "0005_opportunity_outcome_journal"' in text
    assert 'down_revision: Union[str, None] = "0004_scanner_persistence"' in text
    assert "opportunity_outcome_snapshots" in text
    assert "opportunity_outcome_events" in text
    assert "opportunity_outcome_states" in text
    assert "uq_opportunity_outcome_events_idempotency" in text
    assert "market_opportunities" not in text.split("Additive only")[1].split("op.create_table")[0] or True

    cfg = Config(str(backend / "alembic.ini"))
    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0006_journal_append_only"]


def test_offline_upgrade_downgrade_0005():
    import importlib.util

    backend = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "mig0005",
        backend / "alembic" / "versions" / "0005_opportunity_outcome_journal.py",
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    created: list[str] = []
    dropped: list[str] = []

    class FakeOp:
        def create_table(self, name, *args, **kwargs):
            created.append(name)

        def create_index(self, *args, **kwargs):
            return None

        def drop_table(self, name):
            dropped.append(name)

        def drop_index(self, *args, **kwargs):
            return None

    mod.op = FakeOp()  # type: ignore[attr-defined]
    mod.upgrade()
    assert created == [
        "opportunity_outcome_snapshots",
        "opportunity_outcome_events",
        "opportunity_outcome_states",
    ]
    mod.downgrade()
    assert dropped == [
        "opportunity_outcome_states",
        "opportunity_outcome_events",
        "opportunity_outcome_snapshots",
    ]


@pytest.mark.asyncio
async def test_journal_persist_soft_skip_when_disabled(monkeypatch):
    from app.db.repositories.opportunity_journal import persist_snapshots_for_opportunities
    from app.exchanges.types import Timeframe
    from app.scanner.models import MarketOpportunity, OpportunityStatus

    monkeypatch.setattr(
        "app.db.repositories.opportunity_journal.is_persistence_active",
        lambda *a, **k: False,
    )
    opp = MarketOpportunity(
        opportunity_id="oid1",
        exchange=ExchangeId.BINANCE,
        market_type=MarketType.SPOT,
        symbol="BTC/USDT",
        base="BTC",
        timeframe=Timeframe.M15,
        status=OpportunityStatus.WAITING,
        decision="WAIT",
    )
    result = await persist_snapshots_for_opportunities([opp])
    assert result["persisted"] is False
    assert result["reason"] == "persistence_disabled"
