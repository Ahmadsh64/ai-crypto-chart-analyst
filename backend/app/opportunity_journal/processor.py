"""Automatic journal processing after scanner runs (SMC-B.1).

Runs outside the scan critical path as a bounded follow-up task.
Does not change READY/WAITING/NO TRADE eligibility.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from app.core.logging import get_logger
from app.db.session import get_async_session_factory, is_persistence_active
from app.opportunity_journal import service as journal_service
from app.opportunity_journal.metrics import (
    CAT_DB_UNAVAILABLE,
    CAT_PROCESS_OK,
    CAT_PROCESS_SKIP_TERMINAL,
    CAT_RETRY_SCHEDULED,
    CAT_UNEXPECTED,
    get_journal_metrics,
)

logger = get_logger(__name__)

# Bounded concurrency / batch size — avoid unbounded fan-out.
_MAX_PER_CYCLE = 25
_MAX_RETRIES = 3
_RETRY_DELAY_SECONDS = 2.0

_pending_retries: dict[str, int] = {}
_lock = asyncio.Lock()


async def list_open_opportunity_ids(limit: int = _MAX_PER_CYCLE) -> list[str]:
    from sqlalchemy import and_, or_, select

    from app.db.models.opportunity_journal import (
        OpportunityOutcomeSnapshot,
        OpportunityOutcomeState,
    )

    if not is_persistence_active():
        return []
    factory = get_async_session_factory()
    if factory is None:
        return []
    async with factory() as session:
        # SMC-C.1.1 / C.1.12:
        # - OPEN non-terminal journals (normal path)
        # - Legacy stuck non-terminal INSUFFICIENT_DATA that still have frozen
        #   path levels (temporary candle-gap misclassification) — re-queue
        #   without rewriting snapshots. Incomplete shells without levels are
        #   excluded; create-time terminal incompletes stay terminal.
        path_levels_present = and_(
            OpportunityOutcomeSnapshot.direction.is_not(None),
            OpportunityOutcomeSnapshot.entry.is_not(None),
            OpportunityOutcomeSnapshot.stop_loss.is_not(None),
            OpportunityOutcomeSnapshot.tp1.is_not(None),
        )
        retryable_stuck = and_(
            OpportunityOutcomeState.outcome == "INSUFFICIENT_DATA",
            path_levels_present,
        )
        rows = await session.scalars(
            select(OpportunityOutcomeState.opportunity_id)
            .join(
                OpportunityOutcomeSnapshot,
                OpportunityOutcomeSnapshot.id
                == OpportunityOutcomeState.snapshot_id,
            )
            .where(OpportunityOutcomeState.is_terminal.is_(False))
            .where(
                or_(
                    OpportunityOutcomeState.outcome == "OPEN",
                    retryable_stuck,
                )
            )
            .order_by(OpportunityOutcomeState.updated_at.asc())
            .limit(limit)
        )
        return list(rows)


async def process_open_journals(*, trigger: str = "post_scan") -> dict[str, Any]:
    """
    Process a bounded batch of non-terminal journal rows using trusted candles.
    Safe to call repeatedly; event inserts remain idempotent.
    """
    metrics = get_journal_metrics()
    summary: dict[str, Any] = {
        "trigger": trigger,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "processed": 0,
        "succeeded": 0,
        "failed": 0,
        "skipped_terminal": 0,
        "errors": [],
    }
    if not is_persistence_active():
        metrics.inc(CAT_DB_UNAVAILABLE, detail="persistence_disabled")
        summary["reason"] = "persistence_disabled"
        return summary

    async with _lock:
        try:
            ids = await list_open_opportunity_ids()
        except Exception as exc:  # noqa: BLE001
            metrics.inc(CAT_UNEXPECTED, detail=type(exc).__name__)
            summary["reason"] = "list_failed"
            summary["errors"].append(type(exc).__name__)
            return summary

        for oid in ids:
            summary["processed"] += 1
            try:
                result = await journal_service.process_from_exchange(oid)
                if result.get("reason") == "already_terminal":
                    metrics.inc(CAT_PROCESS_SKIP_TERMINAL, opportunity_id=oid)
                    summary["skipped_terminal"] += 1
                    _pending_retries.pop(oid, None)
                    continue
                if result.get("success"):
                    metrics.inc(CAT_PROCESS_OK, opportunity_id=oid)
                    summary["succeeded"] += 1
                    _pending_retries.pop(oid, None)
                else:
                    summary["failed"] += 1
                    summary["errors"].append(
                        {"opportunity_id": oid, "reason": result.get("reason")}
                    )
                    retries = _pending_retries.get(oid, 0) + 1
                    _pending_retries[oid] = retries
                    if retries <= _MAX_RETRIES:
                        metrics.inc(CAT_RETRY_SCHEDULED, opportunity_id=oid)
                        await asyncio.sleep(_RETRY_DELAY_SECONDS)
                        retry = await journal_service.process_from_exchange(oid)
                        if retry.get("success"):
                            summary["succeeded"] += 1
                            summary["failed"] -= 1
                            _pending_retries.pop(oid, None)
            except Exception as exc:  # noqa: BLE001
                metrics.inc(
                    CAT_UNEXPECTED,
                    opportunity_id=oid,
                    detail=type(exc).__name__,
                )
                summary["failed"] += 1
                summary["errors"].append(
                    {"opportunity_id": oid, "reason": type(exc).__name__}
                )
                logger.warning(
                    "journal_auto_process_error opportunity_id=%s category=%s err=%s",
                    oid,
                    CAT_UNEXPECTED,
                    type(exc).__name__,
                )

        summary["finished_at"] = datetime.now(timezone.utc).isoformat()
        summary["reason"] = "ok"
        logger.info(
            "journal_auto_process trigger=%s processed=%s succeeded=%s failed=%s",
            trigger,
            summary["processed"],
            summary["succeeded"],
            summary["failed"],
        )
        return summary
