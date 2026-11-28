"""Validate and sanitize OHLCV series for journal evaluation (SMC-B.1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from app.exchanges.types import Candle


@dataclass
class CandleValidationResult:
    candles: list[Candle]
    dropped_incomplete: int = 0
    dropped_duplicate: int = 0
    dropped_invalid_ohlc: int = 0
    errors: list[str] = field(default_factory=list)
    ok: bool = True


def validate_and_sanitize_candles(
    candles: list[Candle],
    *,
    expect_exchange: str | None = None,
    expect_symbol: str | None = None,
    expect_market_type: str | None = None,
) -> CandleValidationResult:
    """
    Keep only closed, ordered, unique, OHLC-valid candles.
    Does not invent prices.
    """
    out = CandleValidationResult(candles=[])
    seen: set[datetime] = set()
    cleaned: list[Candle] = []

    for c in candles:
        if expect_exchange and c.exchange.value != expect_exchange:
            out.errors.append("exchange_mismatch")
            out.ok = False
            continue
        if expect_symbol and c.symbol.upper() != expect_symbol.upper():
            out.errors.append("symbol_mismatch")
            out.ok = False
            continue
        if expect_market_type and c.market_type.value != expect_market_type:
            out.errors.append("market_type_mismatch")
            out.ok = False
            continue
        if not c.is_closed:
            out.dropped_incomplete += 1
            continue
        if c.timestamp in seen:
            out.dropped_duplicate += 1
            continue
        if c.high < c.low or c.high < max(c.open, c.close) or c.low > min(c.open, c.close):
            out.dropped_invalid_ohlc += 1
            continue
        if c.volume < 0:
            out.dropped_invalid_ohlc += 1
            continue
        seen.add(c.timestamp)
        cleaned.append(c)

    cleaned.sort(key=lambda x: x.timestamp)
    # Ensure strictly increasing timestamps
    strictly: list[Candle] = []
    last: datetime | None = None
    for c in cleaned:
        if last is not None and c.timestamp <= last:
            out.dropped_duplicate += 1
            continue
        strictly.append(c)
        last = c.timestamp

    out.candles = strictly
    if out.errors and any(e.endswith("_mismatch") for e in out.errors):
        out.ok = False
        out.candles = []
    return out
