"""OHLCV path evaluator for opportunity outcomes (hypothetical, not fills)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from app.exchanges.types import Candle
from app.opportunity_journal.enums import OutcomeClass, OutcomeEventType, OutcomeSource
from app.opportunity_journal.mae_mfe import MaeMfeResult, compute_mae_mfe_r

Direction = Literal["LONG", "SHORT"]


@dataclass(frozen=True)
class PlannedLevels:
    direction: Direction
    entry: float
    stop_loss: float
    tp1: float | None = None
    tp2: float | None = None
    tp3: float | None = None
    entry_low: float | None = None
    entry_high: float | None = None


@dataclass
class PathEvent:
    event_type: OutcomeEventType
    event_timestamp: datetime
    candle_timestamp: datetime | None
    price: float | None
    source: OutcomeSource = OutcomeSource.OHLCV_RECONSTRUCTION
    metadata: dict[str, Any] = field(default_factory=dict)
    idempotency_key: str = ""


@dataclass
class PathEvaluationResult:
    outcome: OutcomeClass
    events: list[PathEvent]
    entry_reached: bool
    entry_timestamp: datetime | None
    exit_timestamp: datetime | None
    exit_price: float | None
    mae_mfe: MaeMfeResult | None
    highest_tp: str | None
    notes: list[str] = field(default_factory=list)
    is_hypothetical: bool = True


def _zone_touched(candle: Candle, low: float, high: float) -> bool:
    return candle.low <= high and candle.high >= low


def _entry_touched(candle: Candle, plan: PlannedLevels) -> bool:
    low = plan.entry_low if plan.entry_low is not None else plan.entry
    high = plan.entry_high if plan.entry_high is not None else plan.entry
    if low > high:
        low, high = high, low
    return _zone_touched(candle, low, high)


def _sl_touched(candle: Candle, plan: PlannedLevels) -> bool:
    if plan.direction == "LONG":
        return candle.low <= plan.stop_loss
    return candle.high >= plan.stop_loss


def _tp_touched(candle: Candle, price: float, plan: PlannedLevels) -> bool:
    if plan.direction == "LONG":
        return candle.high >= price
    return candle.low <= price


def _idem(
    opportunity_id: str,
    event_type: OutcomeEventType,
    candle_ts: datetime | None,
) -> str:
    ts = candle_ts.isoformat() if candle_ts is not None else "none"
    return f"{opportunity_id}|{event_type.value}|{ts}|OHLCV"


def evaluate_ohlcv_path(
    *,
    opportunity_id: str,
    plan: PlannedLevels,
    candles: list[Candle],
    as_of_start: datetime,
    expired: bool = False,
    structurally_invalidated_before_entry: bool = False,
    max_candles_required: int | None = None,
) -> PathEvaluationResult:
    """
    Walk closed candles strictly after as_of_start.

    Does not invent fills. Same-candle conflicting touches → AMBIGUOUS.
    """
    notes: list[str] = [
        "Hypothetical OHLCV reconstruction — not an exchange fill.",
    ]
    closed = [
        c
        for c in candles
        if c.is_closed and c.timestamp > as_of_start
    ]
    closed.sort(key=lambda c: c.timestamp)

    if max_candles_required is not None and len(closed) < max_candles_required and not closed:
        # Temporary data gap — keep OPEN so auto-process can retry later.
        # No DATA_GAP event: retries must not spam append-only events.
        return PathEvaluationResult(
            outcome=OutcomeClass.OPEN,
            events=[],
            entry_reached=False,
            entry_timestamp=None,
            exit_timestamp=None,
            exit_price=None,
            mae_mfe=None,
            highest_tp=None,
            notes=notes
            + [
                "Awaiting closed candles after start timestamp.",
                "retryable_temporary_candle_gap=true",
            ],
        )

    events: list[PathEvent] = []
    entered = False
    entry_ts: datetime | None = None
    exit_ts: datetime | None = None
    exit_price: float | None = None
    highest_tp: str | None = None
    path_lows: list[float] = []
    path_highs: list[float] = []

    tps: list[tuple[str, float]] = []
    if plan.tp1 is not None:
        tps.append(("TP1", plan.tp1))
    if plan.tp2 is not None:
        tps.append(("TP2", plan.tp2))
    if plan.tp3 is not None:
        tps.append(("TP3", plan.tp3))

    for candle in closed:
        entry_hit = _entry_touched(candle, plan)
        sl_hit = _sl_touched(candle, plan)
        tp_hits = [(label, px) for label, px in tps if _tp_touched(candle, px, plan)]

        if not entered:
            if structurally_invalidated_before_entry and sl_hit and not entry_hit:
                events.append(
                    PathEvent(
                        event_type=OutcomeEventType.STRUCTURAL_INVALIDATION,
                        event_timestamp=candle.timestamp,
                        candle_timestamp=candle.timestamp,
                        price=plan.stop_loss,
                        idempotency_key=_idem(
                            opportunity_id,
                            OutcomeEventType.STRUCTURAL_INVALIDATION,
                            candle.timestamp,
                        ),
                    )
                )
                return PathEvaluationResult(
                    outcome=OutcomeClass.INVALID_BEFORE_ENTRY,
                    events=events,
                    entry_reached=False,
                    entry_timestamp=None,
                    exit_timestamp=candle.timestamp,
                    exit_price=plan.stop_loss,
                    mae_mfe=None,
                    highest_tp=None,
                    notes=notes,
                )

            if entry_hit and sl_hit:
                events.append(
                    PathEvent(
                        event_type=OutcomeEventType.ENTRY_ZONE_TOUCHED,
                        event_timestamp=candle.timestamp,
                        candle_timestamp=candle.timestamp,
                        price=plan.entry,
                        metadata={"ambiguous_with": "SL"},
                        idempotency_key=_idem(
                            opportunity_id,
                            OutcomeEventType.ENTRY_ZONE_TOUCHED,
                            candle.timestamp,
                        ),
                    )
                )
                return PathEvaluationResult(
                    outcome=OutcomeClass.AMBIGUOUS,
                    events=events,
                    entry_reached=False,
                    entry_timestamp=None,
                    exit_timestamp=candle.timestamp,
                    exit_price=None,
                    mae_mfe=None,
                    highest_tp=None,
                    notes=notes
                    + ["Same candle touched Entry and SL before entry commitment."],
                )

            if sl_hit and not entry_hit:
                # SL touch without entry → invalidation-before-entry when plan had levels
                events.append(
                    PathEvent(
                        event_type=OutcomeEventType.STRUCTURAL_INVALIDATION,
                        event_timestamp=candle.timestamp,
                        candle_timestamp=candle.timestamp,
                        price=plan.stop_loss,
                        idempotency_key=_idem(
                            opportunity_id,
                            OutcomeEventType.STRUCTURAL_INVALIDATION,
                            candle.timestamp,
                        ),
                    )
                )
                return PathEvaluationResult(
                    outcome=OutcomeClass.INVALID_BEFORE_ENTRY,
                    events=events,
                    entry_reached=False,
                    entry_timestamp=None,
                    exit_timestamp=candle.timestamp,
                    exit_price=plan.stop_loss,
                    mae_mfe=None,
                    highest_tp=None,
                    notes=notes,
                )

            if entry_hit:
                entered = True
                entry_ts = candle.timestamp
                path_lows.append(candle.low)
                path_highs.append(candle.high)
                events.append(
                    PathEvent(
                        event_type=OutcomeEventType.ENTRY_ZONE_TOUCHED,
                        event_timestamp=candle.timestamp,
                        candle_timestamp=candle.timestamp,
                        price=plan.entry,
                        idempotency_key=_idem(
                            opportunity_id,
                            OutcomeEventType.ENTRY_ZONE_TOUCHED,
                            candle.timestamp,
                        ),
                    )
                )
                events.append(
                    PathEvent(
                        event_type=OutcomeEventType.HYPOTHETICAL_ENTRY,
                        event_timestamp=candle.timestamp,
                        candle_timestamp=candle.timestamp,
                        price=plan.entry,
                        metadata={"fill_inference": False},
                        idempotency_key=_idem(
                            opportunity_id,
                            OutcomeEventType.HYPOTHETICAL_ENTRY,
                            candle.timestamp,
                        ),
                    )
                )
                # Continue same candle for post-entry SL/TP (may be ambiguous)
            else:
                continue

        # Post-entry (including entry candle)
        if entered:
            if candle.timestamp != entry_ts:
                path_lows.append(candle.low)
                path_highs.append(candle.high)

            sl_now = _sl_touched(candle, plan)
            tp_now = [(label, px) for label, px in tps if _tp_touched(candle, px, plan)]

            if sl_now and tp_now:
                events.append(
                    PathEvent(
                        event_type=OutcomeEventType.SL_TOUCHED,
                        event_timestamp=candle.timestamp,
                        candle_timestamp=candle.timestamp,
                        price=plan.stop_loss,
                        metadata={"ambiguous_with_tp": [t[0] for t in tp_now]},
                        idempotency_key=_idem(
                            opportunity_id, OutcomeEventType.SL_TOUCHED, candle.timestamp
                        ),
                    )
                )
                mae = compute_mae_mfe_r(
                    direction=plan.direction,
                    entry=plan.entry,
                    stop_loss=plan.stop_loss,
                    min_low_until_exit=min(path_lows),
                    max_high_until_exit=max(path_highs),
                )
                return PathEvaluationResult(
                    outcome=OutcomeClass.AMBIGUOUS,
                    events=events,
                    entry_reached=True,
                    entry_timestamp=entry_ts,
                    exit_timestamp=candle.timestamp,
                    exit_price=None,
                    mae_mfe=mae,
                    highest_tp=None,
                    notes=notes
                    + ["Same candle touched SL and TP; intrabar order unknown."],
                )

            if sl_now:
                events.append(
                    PathEvent(
                        event_type=OutcomeEventType.SL_TOUCHED,
                        event_timestamp=candle.timestamp,
                        candle_timestamp=candle.timestamp,
                        price=plan.stop_loss,
                        idempotency_key=_idem(
                            opportunity_id, OutcomeEventType.SL_TOUCHED, candle.timestamp
                        ),
                    )
                )
                mae = compute_mae_mfe_r(
                    direction=plan.direction,
                    entry=plan.entry,
                    stop_loss=plan.stop_loss,
                    min_low_until_exit=min(path_lows),
                    max_high_until_exit=max(path_highs),
                )
                return PathEvaluationResult(
                    outcome=OutcomeClass.STOP_LOSS,
                    events=events,
                    entry_reached=True,
                    entry_timestamp=entry_ts,
                    exit_timestamp=candle.timestamp,
                    exit_price=plan.stop_loss,
                    mae_mfe=mae,
                    highest_tp=highest_tp,
                    notes=notes,
                )

            for label, px in tp_now:
                et = {
                    "TP1": OutcomeEventType.TP1_TOUCHED,
                    "TP2": OutcomeEventType.TP2_TOUCHED,
                    "TP3": OutcomeEventType.TP3_TOUCHED,
                }[label]
                events.append(
                    PathEvent(
                        event_type=et,
                        event_timestamp=candle.timestamp,
                        candle_timestamp=candle.timestamp,
                        price=px,
                        idempotency_key=_idem(opportunity_id, et, candle.timestamp),
                    )
                )
                highest_tp = label
                # Continue to allow higher TPs on later candles; same-candle
                # multiple TPs: take highest label in chronological policy order.
            if tp_now:
                # Rank TP1 < TP2 < TP3; record highest touched this candle then exit
                order = {"TP1": 1, "TP2": 2, "TP3": 3}
                best = max(tp_now, key=lambda t: order[t[0]])
                highest_tp = best[0]
                exit_ts = candle.timestamp
                exit_price = best[1]
                mae = compute_mae_mfe_r(
                    direction=plan.direction,
                    entry=plan.entry,
                    stop_loss=plan.stop_loss,
                    min_low_until_exit=min(path_lows),
                    max_high_until_exit=max(path_highs),
                )
                outcome = {
                    "TP1": OutcomeClass.TP1,
                    "TP2": OutcomeClass.TP2,
                    "TP3": OutcomeClass.TP3,
                }[best[0]]
                return PathEvaluationResult(
                    outcome=outcome,
                    events=events,
                    entry_reached=True,
                    entry_timestamp=entry_ts,
                    exit_timestamp=exit_ts,
                    exit_price=exit_price,
                    mae_mfe=mae,
                    highest_tp=highest_tp,
                    notes=notes,
                )

    if not entered:
        if expired:
            events.append(
                PathEvent(
                    event_type=OutcomeEventType.EXPIRATION,
                    event_timestamp=closed[-1].timestamp if closed else as_of_start,
                    candle_timestamp=closed[-1].timestamp if closed else None,
                    price=None,
                    idempotency_key=_idem(
                        opportunity_id,
                        OutcomeEventType.EXPIRATION,
                        closed[-1].timestamp if closed else None,
                    ),
                )
            )
            return PathEvaluationResult(
                outcome=OutcomeClass.NOT_REACHED,
                events=events,
                entry_reached=False,
                entry_timestamp=None,
                exit_timestamp=None,
                exit_price=None,
                mae_mfe=None,
                highest_tp=None,
                notes=notes + ["Entry never reached before expiration."],
            )
        if not closed:
            # Temporary insufficiency (e.g. fresh 4h path with no closed bar yet).
            # Must remain OPEN / retryable — not INSUFFICIENT_DATA (that class is
            # reserved for permanent structural defects; see SMC-C.1.12).
            return PathEvaluationResult(
                outcome=OutcomeClass.OPEN,
                events=events,
                entry_reached=False,
                entry_timestamp=None,
                exit_timestamp=None,
                exit_price=None,
                mae_mfe=None,
                highest_tp=None,
                notes=notes
                + [
                    "Insufficient future candles.",
                    "retryable_temporary_candle_gap=true",
                ],
            )
        return PathEvaluationResult(
            outcome=OutcomeClass.OPEN,
            events=events,
            entry_reached=False,
            entry_timestamp=None,
            exit_timestamp=None,
            exit_price=None,
            mae_mfe=None,
            highest_tp=None,
            notes=notes + ["Entry not yet reached; path still open."],
        )

    # Entered but no exit
    mae = None
    if path_lows and path_highs:
        mae = compute_mae_mfe_r(
            direction=plan.direction,
            entry=plan.entry,
            stop_loss=plan.stop_loss,
            min_low_until_exit=min(path_lows),
            max_high_until_exit=max(path_highs),
        )
    return PathEvaluationResult(
        outcome=OutcomeClass.OPEN,
        events=events,
        entry_reached=True,
        entry_timestamp=entry_ts,
        exit_timestamp=None,
        exit_price=None,
        mae_mfe=mae,
        highest_tp=highest_tp,
        notes=notes + ["Hypothetical entry open; no SL/TP exit yet."],
    )
