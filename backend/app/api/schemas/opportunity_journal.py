"""API schemas for Opportunity Outcome Journal (SMC-B)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class JournalSnapshotResponse(BaseModel):
    opportunity_id: str
    exchange: str
    market_type: str
    symbol: str
    execution_timeframe: str
    setup_timeframe: str | None = None
    confirmation_timeframe: str | None = None
    direction: str | None = None
    created_at: datetime
    confirmation_timestamp: datetime | None = None
    analysis_timestamp: datetime | None = None
    entry: float | None = None
    entry_low: float | None = None
    entry_high: float | None = None
    stop_loss: float | None = None
    tp1: float | None = None
    tp2: float | None = None
    tp3: float | None = None
    initial_reference_price: float | None = None
    confluence_score: float | None = None
    confluence_margin: float | None = None
    confirmation_type: str | None = None
    strategy_config_versions: dict[str, Any] = Field(default_factory=dict)
    source_candle_timestamps: dict[str, Any] = Field(default_factory=dict)
    plan_status: str | None = None
    decision_status: str | None = None
    decision_lifecycle: str | None = None
    decision_reason: str | None = None
    is_hypothetical_label: str
    journal_config_version: str
    recorded_at: datetime
    levels_frozen: bool = True


class JournalEventResponse(BaseModel):
    event_type: str
    event_timestamp: datetime
    candle_timestamp: datetime | None = None
    price: float | None = None
    source: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str
    created_at: datetime | None = None


class JournalOutcomeResponse(BaseModel):
    opportunity_id: str
    outcome: str
    entry_reached: bool
    entry_timestamp: datetime | None = None
    exit_timestamp: datetime | None = None
    exit_price: float | None = None
    highest_tp: str | None = None
    mae_r: float | None = None
    mfe_r: float | None = None
    r_distance: float | None = None
    is_terminal: bool
    is_hypothetical: bool = True
    last_candle_timestamp: datetime | None = None
    notes: list[Any] = Field(default_factory=list)
    updated_at: datetime | None = None


class JournalBundleResponse(BaseModel):
    snapshot: JournalSnapshotResponse
    events: list[JournalEventResponse]
    outcome: JournalOutcomeResponse | None = None
    disclaimer: str


class JournalProcessResponse(BaseModel):
    success: bool
    persisted: bool
    reason: str
    events_inserted: int = 0
    outcome: JournalOutcomeResponse | None = None
    snapshot: JournalSnapshotResponse | None = None
