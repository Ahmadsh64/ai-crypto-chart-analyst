"""Server-side trusted OHLCV fetch for journal processing (SMC-B.1)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from app.core.logging import get_logger
from app.exchanges.manager import get_exchange_manager
from app.exchanges.types import Candle, ExchangeId, MarketType, Timeframe
from app.opportunity_journal.candle_validation import validate_and_sanitize_candles
from app.opportunity_journal.metrics import (
    CAT_EXCHANGE,
    CAT_VALIDATION,
    get_journal_metrics,
)

logger = get_logger(__name__)

_TF_LIMIT_HINT: dict[str, int] = {
    "1m": 500,
    "5m": 500,
    "15m": 500,
    "1h": 500,
    "4h": 300,
}


async def fetch_trusted_candles_for_snapshot(
    *,
    exchange: str,
    market_type: str,
    symbol: str,
    execution_timeframe: str,
    since: datetime,
    limit: int | None = None,
) -> dict[str, Any]:
    """
    Fetch closed candles from the exchange adapter matching the snapshot identity.

    Returns auditable metadata; never accepts client-supplied OHLC.
    """
    metrics = get_journal_metrics()
    try:
        ex = ExchangeId(exchange)
        mt = MarketType(market_type)
        tf = Timeframe(execution_timeframe)
    except ValueError as exc:
        metrics.inc(CAT_VALIDATION, detail=str(type(exc).__name__))
        return {
            "ok": False,
            "reason": "invalid_snapshot_identity",
            "candles": [],
            "source": None,
            "fetched_at": datetime.now(timezone.utc),
        }

    # Pad start slightly so confirmation candle context is included; evaluator
    # still filters by as_of_start.
    start = since - timedelta(minutes=1) if since.tzinfo else since.replace(tzinfo=timezone.utc)
    fetch_limit = limit or _TF_LIMIT_HINT.get(tf.value, 500)
    try:
        raw = await get_exchange_manager().fetch_ohlcv(
            ex,
            symbol,
            tf,
            mt,
            limit=fetch_limit,
            start=start,
        )
    except Exception as exc:  # noqa: BLE001
        metrics.inc(
            CAT_EXCHANGE,
            detail=type(exc).__name__,
        )
        logger.warning(
            "journal_trusted_candle_fetch_failed exchange=%s market=%s symbol=%s tf=%s err=%s",
            exchange,
            market_type,
            symbol,
            execution_timeframe,
            type(exc).__name__,
        )
        return {
            "ok": False,
            "reason": "exchange_fetch_failed",
            "candles": [],
            "source": f"{exchange}:{market_type}:ohlcv",
            "fetched_at": datetime.now(timezone.utc),
            "error_type": type(exc).__name__,
        }

    validated = validate_and_sanitize_candles(
        raw,
        expect_exchange=exchange,
        expect_symbol=symbol,
        expect_market_type=market_type,
    )
    if not validated.ok:
        metrics.inc(CAT_VALIDATION, detail=";".join(validated.errors[:3]))
        return {
            "ok": False,
            "reason": "candle_validation_failed",
            "candles": [],
            "source": f"{exchange}:{market_type}:ohlcv",
            "fetched_at": datetime.now(timezone.utc),
            "validation": {
                "errors": validated.errors,
                "dropped_incomplete": validated.dropped_incomplete,
                "dropped_duplicate": validated.dropped_duplicate,
                "dropped_invalid_ohlc": validated.dropped_invalid_ohlc,
            },
        }

    return {
        "ok": True,
        "reason": "ok",
        "candles": validated.candles,
        "source": f"{exchange}:{market_type}:ohlcv",
        "fetched_at": datetime.now(timezone.utc),
        "validation": {
            "kept": len(validated.candles),
            "dropped_incomplete": validated.dropped_incomplete,
            "dropped_duplicate": validated.dropped_duplicate,
            "dropped_invalid_ohlc": validated.dropped_invalid_ohlc,
        },
    }
