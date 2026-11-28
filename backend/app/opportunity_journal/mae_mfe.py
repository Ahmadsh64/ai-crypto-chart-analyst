"""MAE / MFE in R units for hypothetical OHLCV paths (SMC-B).

Formulas (directional):

LONG:
  R = Entry - SL
  MAE_R = max(0, (Entry - minimum_low_until_exit) / R)
  MFE_R = max(0, (maximum_high_until_exit - Entry) / R)

SHORT:
  R = SL - Entry
  MAE_R = max(0, (maximum_high_until_exit - Entry) / R)
  MFE_R = max(0, (Entry - minimum_low_until_exit) / R)

Candle range: from the entry candle through the exit candle inclusive.
Pre-entry and post-exit candles must be excluded by the caller.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


Direction = Literal["LONG", "SHORT"]


@dataclass(frozen=True)
class MaeMfeResult:
    r_distance: float
    mae_r: float
    mfe_r: float
    min_low: float
    max_high: float
    ambiguous: bool = False
    notes: str = ""


def compute_mae_mfe_r(
    *,
    direction: Direction,
    entry: float,
    stop_loss: float,
    min_low_until_exit: float,
    max_high_until_exit: float,
) -> MaeMfeResult:
    if direction == "LONG":
        r = entry - stop_loss
    else:
        r = stop_loss - entry

    if r <= 0:
        return MaeMfeResult(
            r_distance=r,
            mae_r=0.0,
            mfe_r=0.0,
            min_low=min_low_until_exit,
            max_high=max_high_until_exit,
            ambiguous=True,
            notes="Non-positive R distance; MAE/MFE undefined.",
        )

    if direction == "LONG":
        mae = max(0.0, (entry - min_low_until_exit) / r)
        mfe = max(0.0, (max_high_until_exit - entry) / r)
    else:
        mae = max(0.0, (max_high_until_exit - entry) / r)
        mfe = max(0.0, (entry - min_low_until_exit) / r)

    return MaeMfeResult(
        r_distance=r,
        mae_r=mae,
        mfe_r=mfe,
        min_low=min_low_until_exit,
        max_high=max_high_until_exit,
    )


def haedal_audit_reference() -> dict[str, float | str]:
    """Historical audit-reported values (do not silently overwrite)."""
    return {
        "symbol": "HAEDAL/USDT",
        "direction": "LONG",
        "entry": 0.02366,
        "stop_loss": 0.02300273,
        "audit_reported_min_low": 0.02273,
        "audit_reported_mae_r": 1.42,
        "audit_reported_mfe_r": 0.43,
        "note": (
            "Audit MAE used extreme low 0.02273 which may include post-SL candles. "
            "Correct MAE/MFE must truncate at the exit candle."
        ),
    }
