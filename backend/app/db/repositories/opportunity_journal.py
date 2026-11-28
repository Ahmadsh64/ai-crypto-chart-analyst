"""Opportunity outcome journal repository (SMC-B). Soft-fails when persistence off."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.db.models.opportunity_journal import (
    JOURNAL_CONFIG_VERSION,
    OpportunityOutcomeEvent,
    OpportunityOutcomeSnapshot,
    OpportunityOutcomeState,
)
from app.db.session import get_async_session_factory, is_persistence_active
from app.exchanges.types import Candle
from app.opportunity_journal.enums import OutcomeClass, OutcomeEventType, OutcomeSource
from app.opportunity_journal.evaluator import PlannedLevels, evaluate_ohlcv_path
from app.scanner.models import MarketOpportunity

logger = get_logger(__name__)

# INSUFFICIENT_DATA is terminal only for permanent structural defects
# (missing frozen levels / unusable snapshot). Temporary candle gaps must
# keep outcome OPEN (SMC-C.1.12) — they never land here as non-terminal.
_TERMINAL = frozenset(
    {
        OutcomeClass.NOT_REACHED.value,
        OutcomeClass.INVALID_BEFORE_ENTRY.value,
        OutcomeClass.AMBIGUOUS.value,
        OutcomeClass.STOP_LOSS.value,
        OutcomeClass.TP1.value,
        OutcomeClass.TP2.value,
        OutcomeClass.TP3.value,
        OutcomeClass.INSUFFICIENT_DATA.value,
    }
)


def _dec(value: float | Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _as_datetime(value: Any) -> datetime | None:
    """Accept datetime or ISO string from candle_timing metadata; never invent."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def snapshot_payload_from_opportunity(opp: MarketOpportunity) -> dict[str, Any]:
    from app.opportunity_journal.completeness import classify_opportunity_completeness

    meta = opp.metadata or {}
    candle_timing = meta.get("candle_timing") or {}
    if not isinstance(candle_timing, dict):
        candle_timing = {}
    tps = {
        t.label.upper(): t.price
        for t in opp.take_profits
        if t.available and t.price is not None
    }
    margin = None
    if opp.confluence_bullish is not None and opp.confluence_bearish is not None:
        margin = abs(opp.confluence_bullish - opp.confluence_bearish)

    completeness = classify_opportunity_completeness(opp)
    confirmation_type = (
        meta.get("confirmation_type")
        or candle_timing.get("confirmation_type")
        or None
    )
    # Prefer structured confirmation event time when present (no invention).
    confirmation_timestamp = _as_datetime(
        meta.get("confirmation_timestamp")
        or candle_timing.get("entry_confirmation_time")
        or candle_timing.get("confirmation_candle_close_time")
    )

    return {
        "opportunity_id": opp.opportunity_id,
        "exchange": opp.exchange.value,
        "market_type": opp.market_type.value,
        "symbol": opp.symbol,
        "execution_timeframe": opp.timeframe.value,
        "setup_timeframe": meta.get("setup_timeframe"),
        "confirmation_timeframe": meta.get("confirmation_timeframe")
        or candle_timing.get("confirmation_timeframe"),
        "direction": opp.direction.value if opp.direction else None,
        "created_at": opp.analysis_timestamp or datetime.now(timezone.utc),
        "confirmation_timestamp": confirmation_timestamp,
        "analysis_timestamp": opp.analysis_timestamp,
        "entry": opp.entry_reference,
        "entry_low": opp.entry_low,
        "entry_high": opp.entry_high,
        "stop_loss": opp.stop_loss,
        "tp1": tps.get("TP1"),
        "tp2": tps.get("TP2"),
        "tp3": tps.get("TP3"),
        "initial_reference_price": opp.current_price,
        "confluence_score": opp.confluence_score,
        "confluence_margin": margin,
        "confirmation_type": confirmation_type,
        "strategy_config_versions": {
            "decision": meta.get("decision_config_version"),
            "trade_plan": meta.get("trade_plan_config_version"),
            "journal": JOURNAL_CONFIG_VERSION,
        },
        "source_candle_timestamps": candle_timing,
        "plan_status": meta.get("plan_status"),
        "decision_status": opp.decision,
        "decision_lifecycle": opp.lifecycle,
        "decision_reason": opp.decision_reason,
        "snapshot_json": {
            "status": opp.status.value if hasattr(opp.status, "value") else opp.status,
            "status_reason_code": opp.status_reason_code,
            "decision_id": opp.decision_id,
            "trade_plan_id": opp.trade_plan_id,
            "primary_rr": opp.primary_rr,
            "blocking_conditions": list(opp.blocking_conditions),
            "supporting_evidence": list(opp.supporting_evidence),
            "planned_not_fills_note": opp.planned_not_fills_note,
            # Completeness contract — observable, never fabricated.
            **completeness,
        },
        "_completeness": completeness,
    }


async def ensure_snapshot(
    session: AsyncSession, payload: dict[str, Any]
) -> tuple[OpportunityOutcomeSnapshot, bool]:
    """Insert snapshot if missing. Returns (row, created). Never updates levels."""
    from app.opportunity_journal.completeness import (
        classify_payload_completeness,
        should_auto_process_completeness,
    )

    existing = await session.scalar(
        select(OpportunityOutcomeSnapshot).where(
            OpportunityOutcomeSnapshot.opportunity_id == payload["opportunity_id"]
        )
    )
    if existing is not None:
        return existing, False

    completeness = payload.get("_completeness") or classify_payload_completeness(
        payload
    )
    path_evaluable = bool(completeness.get("path_evaluable"))
    snap_json = dict(payload.get("snapshot_json") or {})
    snap_json.update(
        {
            "journal_completeness": completeness.get("journal_completeness"),
            "evaluable_for_performance": completeness.get(
                "evaluable_for_performance"
            ),
            "path_evaluable": path_evaluable,
            "missing_fields": list(completeness.get("missing_fields") or []),
        }
    )

    row = OpportunityOutcomeSnapshot(
        opportunity_id=payload["opportunity_id"],
        exchange=payload["exchange"],
        market_type=payload["market_type"],
        symbol=payload["symbol"],
        execution_timeframe=payload["execution_timeframe"],
        setup_timeframe=payload.get("setup_timeframe"),
        confirmation_timeframe=payload.get("confirmation_timeframe"),
        direction=payload.get("direction"),
        created_at=payload["created_at"],
        confirmation_timestamp=payload.get("confirmation_timestamp"),
        analysis_timestamp=payload.get("analysis_timestamp"),
        entry=_dec(payload.get("entry")),
        entry_low=_dec(payload.get("entry_low")),
        entry_high=_dec(payload.get("entry_high")),
        stop_loss=_dec(payload.get("stop_loss")),
        tp1=_dec(payload.get("tp1")),
        tp2=_dec(payload.get("tp2")),
        tp3=_dec(payload.get("tp3")),
        initial_reference_price=_dec(payload.get("initial_reference_price")),
        confluence_score=_dec(payload.get("confluence_score")),
        confluence_margin=_dec(payload.get("confluence_margin")),
        confirmation_type=payload.get("confirmation_type"),
        strategy_config_versions=payload.get("strategy_config_versions") or {},
        source_candle_timestamps=payload.get("source_candle_timestamps") or {},
        plan_status=payload.get("plan_status"),
        decision_status=payload.get("decision_status"),
        decision_lifecycle=payload.get("decision_lifecycle"),
        decision_reason=payload.get("decision_reason"),
        snapshot_json=snap_json,
    )
    session.add(row)
    await session.flush()

    # Incomplete shells are observable but not performance candidates and must
    # not sit in the OPEN auto-process queue forever.
    if path_evaluable and should_auto_process_completeness(
        str(completeness.get("journal_completeness"))
    ):
        initial_outcome = OutcomeClass.OPEN.value
        initial_terminal = False
        initial_notes = [
            "Snapshot created; awaiting OHLCV evaluation.",
            f"journal_completeness={completeness.get('journal_completeness')}",
        ]
    else:
        initial_outcome = OutcomeClass.INSUFFICIENT_DATA.value
        initial_terminal = True
        missing = completeness.get("missing_fields") or []
        initial_notes = [
            "Incomplete journal snapshot — not evaluable for performance.",
            f"missing_fields={missing}",
            "WAITING/BLOCKED shells without frozen levels are retained for "
            "observability only; levels were not fabricated.",
        ]

    state = OpportunityOutcomeState(
        snapshot_id=row.id,
        opportunity_id=row.opportunity_id,
        outcome=initial_outcome,
        entry_reached=False,
        is_terminal=initial_terminal,
        is_hypothetical=True,
        notes=initial_notes,
    )
    session.add(state)

    created_key = f"{row.opportunity_id}|{OutcomeEventType.OPPORTUNITY_CREATED.value}|none|OHLCV"
    session.add(
        OpportunityOutcomeEvent(
            snapshot_id=row.id,
            opportunity_id=row.opportunity_id,
            event_type=OutcomeEventType.OPPORTUNITY_CREATED.value,
            event_timestamp=row.created_at,
            candle_timestamp=None,
            price=row.entry,
            source=OutcomeSource.OHLCV_RECONSTRUCTION.value,
            metadata_json={
                "immutable_snapshot": True,
                "journal_completeness": completeness.get("journal_completeness"),
                "path_evaluable": path_evaluable,
            },
            idempotency_key=created_key,
        )
    )
    return row, True


async def append_events_idempotent(
    session: AsyncSession,
    *,
    snapshot: OpportunityOutcomeSnapshot,
    events: list[dict[str, Any]],
) -> int:
    inserted = 0
    for ev in events:
        stmt = (
            pg_insert(OpportunityOutcomeEvent)
            .values(
                snapshot_id=snapshot.id,
                opportunity_id=snapshot.opportunity_id,
                event_type=ev["event_type"],
                event_timestamp=ev["event_timestamp"],
                candle_timestamp=ev.get("candle_timestamp"),
                price=_dec(ev.get("price")),
                source=ev.get("source", OutcomeSource.OHLCV_RECONSTRUCTION.value),
                metadata_json=ev.get("metadata") or {},
                idempotency_key=ev["idempotency_key"],
            )
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
        )
        result = await session.execute(stmt)
        if result.rowcount and result.rowcount > 0:
            inserted += 1
    return inserted


async def upsert_outcome_state(
    session: AsyncSession,
    *,
    snapshot: OpportunityOutcomeSnapshot,
    evaluation: dict[str, Any],
) -> OpportunityOutcomeState:
    state = await session.scalar(
        select(OpportunityOutcomeState).where(
            OpportunityOutcomeState.opportunity_id == snapshot.opportunity_id
        )
    )
    if state is None:
        state = OpportunityOutcomeState(
            snapshot_id=snapshot.id,
            opportunity_id=snapshot.opportunity_id,
        )
        session.add(state)

    outcome = evaluation["outcome"]
    state.outcome = outcome
    state.entry_reached = bool(evaluation.get("entry_reached"))
    state.entry_timestamp = evaluation.get("entry_timestamp")
    state.exit_timestamp = evaluation.get("exit_timestamp")
    state.exit_price = _dec(evaluation.get("exit_price"))
    state.highest_tp = evaluation.get("highest_tp")
    mae = evaluation.get("mae_mfe") or {}
    state.mae_r = _dec(mae.get("mae_r"))
    state.mfe_r = _dec(mae.get("mfe_r"))
    state.r_distance = _dec(mae.get("r_distance"))
    state.is_terminal = outcome in _TERMINAL
    state.is_hypothetical = True
    state.last_candle_timestamp = evaluation.get("last_candle_timestamp")
    state.notes = list(evaluation.get("notes") or [])
    state.updated_at = datetime.now(timezone.utc)
    return state


async def get_snapshot(
    session: AsyncSession, opportunity_id: str
) -> OpportunityOutcomeSnapshot | None:
    return await session.scalar(
        select(OpportunityOutcomeSnapshot).where(
            OpportunityOutcomeSnapshot.opportunity_id == opportunity_id
        )
    )


async def get_events(
    session: AsyncSession, opportunity_id: str
) -> list[OpportunityOutcomeEvent]:
    result = await session.scalars(
        select(OpportunityOutcomeEvent)
        .where(OpportunityOutcomeEvent.opportunity_id == opportunity_id)
        .order_by(OpportunityOutcomeEvent.event_timestamp, OpportunityOutcomeEvent.created_at)
    )
    return list(result)


async def get_state(
    session: AsyncSession, opportunity_id: str
) -> OpportunityOutcomeState | None:
    return await session.scalar(
        select(OpportunityOutcomeState).where(
            OpportunityOutcomeState.opportunity_id == opportunity_id
        )
    )


async def persist_snapshots_for_opportunities(
    opportunities: list[MarketOpportunity],
) -> dict[str, Any]:
    """Soft-fail batch snapshot create for scanner persist hook."""
    out: dict[str, Any] = {
        "success": False,
        "persisted": False,
        "reason": "",
        "created": 0,
        "existing": 0,
        "created_path_evaluable": 0,
        "created_incomplete": 0,
        "created_performance_complete": 0,
    }
    from app.opportunity_journal.metrics import (
        CAT_CONSTRAINT,
        CAT_DB_UNAVAILABLE,
        CAT_SNAPSHOT_CREATED,
        CAT_SNAPSHOT_EXISTING,
        CAT_UNEXPECTED,
        get_journal_metrics,
    )

    metrics = get_journal_metrics()
    if not is_persistence_active():
        metrics.inc(CAT_DB_UNAVAILABLE, detail="persistence_disabled")
        out["reason"] = "persistence_disabled"
        return out
    factory = get_async_session_factory()
    if factory is None:
        metrics.inc(CAT_DB_UNAVAILABLE, detail="session_factory_unavailable")
        out["reason"] = "session_factory_unavailable"
        return out
    try:
        async with factory() as session:
            created = existing = 0
            created_path = created_incomplete = created_perf = 0
            for opp in opportunities:
                # Soft-fail isolation: journal mapping must not alter the
                # in-memory opportunity (eligibility / decision unchanged).
                payload = snapshot_payload_from_opportunity(opp)
                completeness = payload.get("_completeness") or {}
                _, was_created = await ensure_snapshot(session, payload)
                if was_created:
                    created += 1
                    metrics.inc(
                        CAT_SNAPSHOT_CREATED, opportunity_id=opp.opportunity_id
                    )
                    cls = completeness.get("journal_completeness")
                    if cls == "performance_complete":
                        created_perf += 1
                        created_path += 1
                    elif cls == "path_evaluable":
                        created_path += 1
                    else:
                        created_incomplete += 1
                else:
                    existing += 1
                    metrics.inc(
                        CAT_SNAPSHOT_EXISTING, opportunity_id=opp.opportunity_id
                    )
            await session.commit()
            out.update(
                success=True,
                persisted=True,
                reason="ok",
                created=created,
                existing=existing,
                created_path_evaluable=created_path,
                created_incomplete=created_incomplete,
                created_performance_complete=created_perf,
            )
            return out
    except Exception as exc:  # noqa: BLE001 — soft-fail
        name = type(exc).__name__
        category = CAT_UNEXPECTED
        if "UniqueViolation" in name or "IntegrityError" in name:
            category = CAT_CONSTRAINT
        metrics.inc(category, detail=name)
        logger.warning(
            "journal_snapshot_persist_failed category=%s err=%s",
            category,
            name,
        )
        out["reason"] = "persist_error"
        out["error_category"] = category
        return out


def evaluate_and_serialize(
    *,
    snapshot: OpportunityOutcomeSnapshot,
    candles: list[Candle],
    expired: bool = False,
) -> dict[str, Any] | None:
    if (
        snapshot.direction is None
        or snapshot.entry is None
        or snapshot.stop_loss is None
    ):
        return {
            "outcome": OutcomeClass.INSUFFICIENT_DATA.value,
            "entry_reached": False,
            "entry_timestamp": None,
            "exit_timestamp": None,
            "exit_price": None,
            "highest_tp": None,
            "mae_mfe": None,
            "last_candle_timestamp": candles[-1].timestamp if candles else None,
            "notes": [
                "Snapshot missing direction/entry/stop — cannot evaluate path.",
                "Hypothetical OHLCV analytical path — not an exchange fill.",
            ],
            "events": [],
        }

    plan = PlannedLevels(
        direction=snapshot.direction,  # type: ignore[arg-type]
        entry=float(snapshot.entry),
        stop_loss=float(snapshot.stop_loss),
        tp1=float(snapshot.tp1) if snapshot.tp1 is not None else None,
        tp2=float(snapshot.tp2) if snapshot.tp2 is not None else None,
        tp3=float(snapshot.tp3) if snapshot.tp3 is not None else None,
        entry_low=float(snapshot.entry_low) if snapshot.entry_low is not None else None,
        entry_high=float(snapshot.entry_high) if snapshot.entry_high is not None else None,
    )
    start = (
        snapshot.confirmation_timestamp
        or snapshot.analysis_timestamp
        or snapshot.created_at
    )
    result = evaluate_ohlcv_path(
        opportunity_id=snapshot.opportunity_id,
        plan=plan,
        candles=candles,
        as_of_start=start,
        expired=expired,
    )
    mae = None
    if result.mae_mfe is not None:
        mae = {
            "mae_r": result.mae_mfe.mae_r,
            "mfe_r": result.mae_mfe.mfe_r,
            "r_distance": result.mae_mfe.r_distance,
            "ambiguous": result.mae_mfe.ambiguous,
        }
    return {
        "outcome": result.outcome.value,
        "entry_reached": result.entry_reached,
        "entry_timestamp": result.entry_timestamp,
        "exit_timestamp": result.exit_timestamp,
        "exit_price": result.exit_price,
        "highest_tp": result.highest_tp,
        "mae_mfe": mae,
        "last_candle_timestamp": candles[-1].timestamp if candles else None,
        "notes": list(result.notes),
        "events": [
            {
                "event_type": e.event_type.value,
                "event_timestamp": e.event_timestamp,
                "candle_timestamp": e.candle_timestamp,
                "price": e.price,
                "source": e.source.value,
                "metadata": e.metadata,
                "idempotency_key": e.idempotency_key,
            }
            for e in result.events
        ],
    }
