"""Opportunity journal service — trusted candles, frozen snapshots (SMC-B.1)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.core.logging import get_logger
from app.db.repositories import opportunity_journal as repo
from app.db.session import get_async_session_factory, is_persistence_active
from app.exchanges.types import Candle
from app.opportunity_journal.candle_validation import validate_and_sanitize_candles
from app.opportunity_journal.metrics import (
    CAT_CONSTRAINT,
    CAT_DB_UNAVAILABLE,
    CAT_PROCESS_OK,
    CAT_PROCESS_SKIP_TERMINAL,
    CAT_UNEXPECTED,
    CAT_VALIDATION,
    get_journal_metrics,
)
from app.opportunity_journal.trusted_candles import fetch_trusted_candles_for_snapshot
from app.scanner.models import MarketOpportunity

logger = get_logger(__name__)


def _row_snapshot(row: Any) -> dict[str, Any]:
    return {
        "opportunity_id": row.opportunity_id,
        "exchange": row.exchange,
        "market_type": row.market_type,
        "symbol": row.symbol,
        "execution_timeframe": row.execution_timeframe,
        "setup_timeframe": row.setup_timeframe,
        "confirmation_timeframe": row.confirmation_timeframe,
        "direction": row.direction,
        "created_at": row.created_at,
        "confirmation_timestamp": row.confirmation_timestamp,
        "analysis_timestamp": row.analysis_timestamp,
        "entry": float(row.entry) if row.entry is not None else None,
        "entry_low": float(row.entry_low) if row.entry_low is not None else None,
        "entry_high": float(row.entry_high) if row.entry_high is not None else None,
        "stop_loss": float(row.stop_loss) if row.stop_loss is not None else None,
        "tp1": float(row.tp1) if row.tp1 is not None else None,
        "tp2": float(row.tp2) if row.tp2 is not None else None,
        "tp3": float(row.tp3) if row.tp3 is not None else None,
        "initial_reference_price": (
            float(row.initial_reference_price)
            if row.initial_reference_price is not None
            else None
        ),
        "confluence_score": (
            float(row.confluence_score) if row.confluence_score is not None else None
        ),
        "confluence_margin": (
            float(row.confluence_margin) if row.confluence_margin is not None else None
        ),
        "confirmation_type": row.confirmation_type,
        "strategy_config_versions": row.strategy_config_versions,
        "source_candle_timestamps": row.source_candle_timestamps,
        "plan_status": row.plan_status,
        "decision_status": row.decision_status,
        "decision_lifecycle": row.decision_lifecycle,
        "decision_reason": row.decision_reason,
        "is_hypothetical_label": row.is_hypothetical_label,
        "journal_config_version": row.journal_config_version,
        "recorded_at": row.recorded_at,
        "levels_frozen": True,
    }


def _row_event(row: Any) -> dict[str, Any]:
    return {
        "event_type": row.event_type,
        "event_timestamp": row.event_timestamp,
        "candle_timestamp": row.candle_timestamp,
        "price": float(row.price) if row.price is not None else None,
        "source": row.source,
        "metadata": row.metadata_json,
        "idempotency_key": row.idempotency_key,
        "created_at": row.created_at,
    }


def _row_state(row: Any) -> dict[str, Any]:
    return {
        "opportunity_id": row.opportunity_id,
        "outcome": row.outcome,
        "entry_reached": row.entry_reached,
        "entry_timestamp": row.entry_timestamp,
        "exit_timestamp": row.exit_timestamp,
        "exit_price": float(row.exit_price) if row.exit_price is not None else None,
        "highest_tp": row.highest_tp,
        "mae_r": float(row.mae_r) if row.mae_r is not None else None,
        "mfe_r": float(row.mfe_r) if row.mfe_r is not None else None,
        "r_distance": float(row.r_distance) if row.r_distance is not None else None,
        "is_terminal": row.is_terminal,
        "is_hypothetical": row.is_hypothetical,
        "last_candle_timestamp": row.last_candle_timestamp,
        "notes": row.notes,
        "updated_at": row.updated_at,
        "candle_source": (row.notes[-1].get("candle_source") if isinstance(row.notes, list) and row.notes and isinstance(row.notes[-1], dict) else None),
    }


async def create_snapshot_from_opportunity(opp: MarketOpportunity) -> dict[str, Any]:
    return await repo.persist_snapshots_for_opportunities([opp])


async def get_journal(opportunity_id: str) -> dict[str, Any] | None:
    if not is_persistence_active():
        return None
    factory = get_async_session_factory()
    if factory is None:
        return None
    async with factory() as session:
        snap = await repo.get_snapshot(session, opportunity_id)
        if snap is None:
            return None
        events = await repo.get_events(session, opportunity_id)
        state = await repo.get_state(session, opportunity_id)
        return {
            "snapshot": _row_snapshot(snap),
            "events": [_row_event(e) for e in events],
            "outcome": _row_state(state) if state else None,
            "disclaimer": (
                "All journal outcomes are hypothetical OHLCV reconstructions "
                "unless source=EXCHANGE_FILL."
            ),
        }


async def _persist_evaluation(
    *,
    opportunity_id: str,
    candles: list[Candle],
    expired: bool,
    audit: dict[str, Any],
) -> dict[str, Any]:
    metrics = get_journal_metrics()
    result: dict[str, Any] = {
        "success": False,
        "persisted": False,
        "reason": "",
        "events_inserted": 0,
        "outcome": None,
        "audit": audit,
    }
    if not is_persistence_active():
        metrics.inc(CAT_DB_UNAVAILABLE, opportunity_id=opportunity_id)
        result["reason"] = "persistence_disabled"
        return result
    factory = get_async_session_factory()
    if factory is None:
        metrics.inc(CAT_DB_UNAVAILABLE, opportunity_id=opportunity_id)
        result["reason"] = "session_factory_unavailable"
        return result
    try:
        async with factory() as session:
            snap = await repo.get_snapshot(session, opportunity_id)
            if snap is None:
                result["reason"] = "snapshot_not_found"
                return result

            state0 = await repo.get_state(session, opportunity_id)
            if state0 is not None and state0.is_terminal:
                metrics.inc(CAT_PROCESS_SKIP_TERMINAL, opportunity_id=opportunity_id)
                result.update(
                    success=True,
                    persisted=True,
                    reason="already_terminal",
                    outcome=_row_state(state0),
                    snapshot=_row_snapshot(snap),
                )
                return result

            frozen_entry = snap.entry
            frozen_sl = snap.stop_loss
            frozen_tp1 = snap.tp1

            evaluation = repo.evaluate_and_serialize(
                snapshot=snap, candles=candles, expired=expired
            )
            assert evaluation is not None
            notes = list(evaluation.get("notes") or [])
            notes.append(
                {
                    "candle_source": audit.get("source"),
                    "processed_at": (
                        audit.get("processed_at").isoformat()
                        if isinstance(audit.get("processed_at"), datetime)
                        else audit.get("processed_at")
                    ),
                    "fetch_meta": audit.get("validation"),
                }
            )
            evaluation["notes"] = notes

            inserted = await repo.append_events_idempotent(
                session,
                snapshot=snap,
                events=evaluation.get("events") or [],
            )
            state = await repo.upsert_outcome_state(
                session, snapshot=snap, evaluation=evaluation
            )
            await session.commit()

            snap2 = await repo.get_snapshot(session, opportunity_id)
            assert snap2 is not None
            assert snap2.entry == frozen_entry
            assert snap2.stop_loss == frozen_sl
            assert snap2.tp1 == frozen_tp1

            metrics.inc(CAT_PROCESS_OK, opportunity_id=opportunity_id)
            result.update(
                success=True,
                persisted=True,
                reason="ok",
                events_inserted=inserted,
                outcome=_row_state(state),
                snapshot=_row_snapshot(snap2),
            )
            return result
    except Exception as exc:  # noqa: BLE001
        name = type(exc).__name__
        category = CAT_UNEXPECTED
        if "UniqueViolation" in name or "IntegrityError" in name or "CheckViolation" in name:
            category = CAT_CONSTRAINT
        metrics.inc(category, opportunity_id=opportunity_id, detail=name)
        logger.warning(
            "journal_persist_evaluation_failed opportunity_id=%s category=%s err=%s",
            opportunity_id,
            category,
            name,
        )
        result["reason"] = "persist_error"
        return result


async def process_from_exchange(
    opportunity_id: str,
    *,
    expired: bool = False,
) -> dict[str, Any]:
    """Public processing path: fetch trusted exchange candles only."""
    metrics = get_journal_metrics()
    if not is_persistence_active():
        metrics.inc(CAT_DB_UNAVAILABLE, opportunity_id=opportunity_id)
        return {
            "success": False,
            "persisted": False,
            "reason": "persistence_disabled",
            "events_inserted": 0,
            "outcome": None,
        }
    factory = get_async_session_factory()
    if factory is None:
        metrics.inc(CAT_DB_UNAVAILABLE, opportunity_id=opportunity_id)
        return {
            "success": False,
            "persisted": False,
            "reason": "session_factory_unavailable",
            "events_inserted": 0,
            "outcome": None,
        }

    async with factory() as session:
        snap = await repo.get_snapshot(session, opportunity_id)
        if snap is None:
            return {
                "success": False,
                "persisted": False,
                "reason": "snapshot_not_found",
                "events_inserted": 0,
                "outcome": None,
            }
        since = (
            snap.confirmation_timestamp
            or snap.analysis_timestamp
            or snap.created_at
        )
        identity = {
            "exchange": snap.exchange,
            "market_type": snap.market_type,
            "symbol": snap.symbol,
            "execution_timeframe": snap.execution_timeframe,
            "since": since,
        }

    fetched = await fetch_trusted_candles_for_snapshot(**identity)
    audit = {
        "source": fetched.get("source"),
        "processed_at": datetime.now(timezone.utc),
        "fetched_at": fetched.get("fetched_at"),
        "validation": fetched.get("validation"),
        "fetch_reason": fetched.get("reason"),
    }
    if not fetched.get("ok"):
        metrics.inc(
            CAT_VALIDATION if fetched.get("reason") != "exchange_fetch_failed" else CAT_VALIDATION,
            opportunity_id=opportunity_id,
            detail=str(fetched.get("reason")),
        )
        return {
            "success": False,
            "persisted": False,
            "reason": str(fetched.get("reason") or "trusted_fetch_failed"),
            "events_inserted": 0,
            "outcome": None,
            "audit": audit,
        }

    return await _persist_evaluation(
        opportunity_id=opportunity_id,
        candles=list(fetched["candles"]),
        expired=expired,
        audit=audit,
    )


async def process_candles_trusted_internal(
    opportunity_id: str,
    candles: list[Candle],
    *,
    expired: bool = False,
    allow_test_fixture: bool = False,
) -> dict[str, Any]:
    """
    Internal/test path only. Requires allow_test_fixture=True.
    Public API must never call this with client-supplied candles.
    """
    metrics = get_journal_metrics()
    if not allow_test_fixture:
        metrics.inc(CAT_VALIDATION, opportunity_id=opportunity_id, detail="client_candles_rejected")
        return {
            "success": False,
            "persisted": False,
            "reason": "client_candles_rejected",
            "events_inserted": 0,
            "outcome": None,
        }

    if not is_persistence_active():
        return {
            "success": False,
            "persisted": False,
            "reason": "persistence_disabled",
            "events_inserted": 0,
            "outcome": None,
        }
    factory = get_async_session_factory()
    if factory is None:
        return {
            "success": False,
            "persisted": False,
            "reason": "session_factory_unavailable",
            "events_inserted": 0,
            "outcome": None,
        }
    async with factory() as session:
        snap = await repo.get_snapshot(session, opportunity_id)
        if snap is None:
            return {
                "success": False,
                "persisted": False,
                "reason": "snapshot_not_found",
                "events_inserted": 0,
                "outcome": None,
            }
        validated = validate_and_sanitize_candles(
            candles,
            expect_exchange=snap.exchange,
            expect_symbol=snap.symbol,
            expect_market_type=snap.market_type,
        )
    if not validated.ok:
        metrics.inc(CAT_VALIDATION, opportunity_id=opportunity_id)
        return {
            "success": False,
            "persisted": False,
            "reason": "candle_validation_failed",
            "events_inserted": 0,
            "outcome": None,
        }
    audit = {
        "source": "TEST_FIXTURE",
        "processed_at": datetime.now(timezone.utc),
        "validation": {
            "kept": len(validated.candles),
            "dropped_incomplete": validated.dropped_incomplete,
            "dropped_duplicate": validated.dropped_duplicate,
            "dropped_invalid_ohlc": validated.dropped_invalid_ohlc,
        },
    }
    return await _persist_evaluation(
        opportunity_id=opportunity_id,
        candles=validated.candles,
        expired=expired,
        audit=audit,
    )


# Backward-compatible name used by older tests — rejects unsanctioned client candles.
async def process_candles(
    opportunity_id: str,
    candles: list[Candle],
    *,
    expired: bool = False,
) -> dict[str, Any]:
    return await process_candles_trusted_internal(
        opportunity_id,
        candles,
        expired=expired,
        allow_test_fixture=False,
    )


async def offline_evaluate(
    *,
    opportunity_id: str,
    direction: str,
    entry: float,
    stop_loss: float,
    candles: list[Candle],
    as_of_start: datetime,
    tp1: float | None = None,
    tp2: float | None = None,
    tp3: float | None = None,
    entry_low: float | None = None,
    entry_high: float | None = None,
    expired: bool = False,
) -> dict[str, Any]:
    """Pure evaluation helper for tests / offline reconstruction (no DB writes)."""
    from app.opportunity_journal.evaluator import PlannedLevels, evaluate_ohlcv_path

    plan = PlannedLevels(
        direction=direction,  # type: ignore[arg-type]
        entry=entry,
        stop_loss=stop_loss,
        tp1=tp1,
        tp2=tp2,
        tp3=tp3,
        entry_low=entry_low,
        entry_high=entry_high,
    )
    path = evaluate_ohlcv_path(
        opportunity_id=opportunity_id,
        plan=plan,
        candles=candles,
        as_of_start=as_of_start,
        expired=expired,
    )
    return {
        "outcome": path.outcome.value,
        "entry_reached": path.entry_reached,
        "entry_timestamp": path.entry_timestamp,
        "exit_timestamp": path.exit_timestamp,
        "mae_r": path.mae_mfe.mae_r if path.mae_mfe else None,
        "mfe_r": path.mae_mfe.mfe_r if path.mae_mfe else None,
        "r_distance": path.mae_mfe.r_distance if path.mae_mfe else None,
        "notes": path.notes,
        "is_hypothetical": True,
        "events": [
            {
                "event_type": e.event_type.value,
                "candle_timestamp": e.candle_timestamp,
                "price": e.price,
                "idempotency_key": e.idempotency_key,
            }
            for e in path.events
        ],
    }
