"""Journal snapshot completeness contract (SMC-C.1.1).

Does not invent levels or direction. Distinguishes evaluable trade plans from
incomplete WAITING/BLOCKED shells so performance datasets stay honest.
"""

from __future__ import annotations

from typing import Any, Literal

from app.scanner.models import MarketOpportunity

CompletenessClass = Literal[
    "performance_complete",
    "path_evaluable",
    "incomplete",
]


REQUIRED_IDENTITY = (
    "opportunity_id",
    "exchange",
    "market_type",
    "symbol",
    "execution_timeframe",
)

# Minimum frozen levels for OHLCV path evaluation (evaluator needs these).
PATH_EVALUABLE_FIELDS = ("direction", "entry", "stop_loss", "tp1")

# Full performance-evaluation contract (SMC-C.1.1).
PERFORMANCE_COMPLETE_FIELDS = (
    "direction",
    "entry",
    "stop_loss",
    "tp1",
    "tp2",
    "tp3",
)


def _tp_map(opp: MarketOpportunity) -> dict[str, float]:
    out: dict[str, float] = {}
    for t in opp.take_profits:
        if t.available and t.price is not None:
            out[t.label.upper()] = float(t.price)
    return out


def missing_fields_from_opportunity(opp: MarketOpportunity) -> list[str]:
    """List contract fields missing on a MarketOpportunity (no fabrication)."""
    missing: list[str] = []
    if not opp.opportunity_id:
        missing.append("opportunity_id")
    if not opp.exchange:
        missing.append("exchange")
    if not opp.market_type:
        missing.append("market_type")
    if not opp.symbol:
        missing.append("symbol")
    if not opp.timeframe:
        missing.append("timeframe")
    if opp.direction is None:
        missing.append("direction")
    if opp.entry_reference is None:
        missing.append("entry")
    if opp.stop_loss is None:
        missing.append("stop_loss")
    tps = _tp_map(opp)
    for label in ("TP1", "TP2", "TP3"):
        if label not in tps:
            missing.append(label.lower())
    return missing


def classify_opportunity_completeness(opp: MarketOpportunity) -> dict[str, Any]:
    """
    Classify journal eligibility without changing trading decisions.

    - performance_complete: identity + direction + entry + SL + TP1–TP3
    - path_evaluable: identity + direction + entry + SL + TP1 (TP2/TP3 optional)
    - incomplete: anything else (WAITING/BLOCKED shells without a usable plan)
    """
    missing = missing_fields_from_opportunity(opp)
    missing_set = set(missing)
    path_ok = not missing_set.intersection(
        {"opportunity_id", "exchange", "market_type", "symbol", "timeframe",
         "direction", "entry", "stop_loss", "tp1"}
    )
    perf_ok = path_ok and "tp2" not in missing_set and "tp3" not in missing_set

    if perf_ok:
        cls: CompletenessClass = "performance_complete"
    elif path_ok:
        cls = "path_evaluable"
    else:
        cls = "incomplete"

    return {
        "journal_completeness": cls,
        "evaluable_for_performance": perf_ok,
        "path_evaluable": path_ok,
        "missing_fields": missing,
        "status_reason_code": opp.status_reason_code,
        "opportunity_status": opp.status.value if hasattr(opp.status, "value") else str(opp.status),
        "decision": opp.decision,
        "lifecycle": opp.lifecycle,
        "decision_id": opp.decision_id,
        "trade_plan_id": opp.trade_plan_id,
        "plan_status": (opp.metadata or {}).get("plan_status"),
    }


def classify_payload_completeness(payload: dict[str, Any]) -> dict[str, Any]:
    """Classify a snapshot payload dict (same contract as opportunities)."""
    missing: list[str] = []
    for key in REQUIRED_IDENTITY:
        if not payload.get(key):
            missing.append(key if key != "execution_timeframe" else "timeframe")
    for key in PERFORMANCE_COMPLETE_FIELDS:
        if payload.get(key) is None:
            missing.append(key)
    missing_set = set(missing)
    path_ok = not missing_set.intersection(
        {"opportunity_id", "exchange", "market_type", "symbol", "timeframe",
         "direction", "entry", "stop_loss", "tp1"}
    )
    perf_ok = path_ok and "tp2" not in missing_set and "tp3" not in missing_set
    if perf_ok:
        cls: CompletenessClass = "performance_complete"
    elif path_ok:
        cls = "path_evaluable"
    else:
        cls = "incomplete"
    return {
        "journal_completeness": cls,
        "evaluable_for_performance": perf_ok,
        "path_evaluable": path_ok,
        "missing_fields": missing,
    }


def should_auto_process_completeness(cls: str) -> bool:
    """Only path-evaluable / performance-complete snapshots enter candle processing."""
    return cls in {"performance_complete", "path_evaluable"}
