"""Opportunity Outcome Journal ORM (SMC-B) — additive, isolated tables."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    Text,
    UniqueConstraint,
    desc,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

NUMERIC_PRICE = Numeric(28, 12)
NUMERIC_RR = Numeric(18, 8)
NUMERIC_SCORE = Numeric(10, 4)

JOURNAL_CONFIG_VERSION = "opportunity-journal-v1"


class OpportunityOutcomeSnapshot(Base):
    """Immutable analytical plan snapshot at opportunity creation."""

    __tablename__ = "opportunity_outcome_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    opportunity_id: Mapped[str] = mapped_column(Text, nullable=False)
    exchange: Mapped[str] = mapped_column(Text, nullable=False)
    market_type: Mapped[str] = mapped_column(Text, nullable=False)
    symbol: Mapped[str] = mapped_column(Text, nullable=False)
    execution_timeframe: Mapped[str] = mapped_column(Text, nullable=False)
    setup_timeframe: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    confirmation_timeframe: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    direction: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    confirmation_timestamp: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    analysis_timestamp: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    entry: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_PRICE, nullable=True)
    entry_low: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_PRICE, nullable=True)
    entry_high: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_PRICE, nullable=True)
    stop_loss: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_PRICE, nullable=True)
    tp1: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_PRICE, nullable=True)
    tp2: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_PRICE, nullable=True)
    tp3: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_PRICE, nullable=True)
    initial_reference_price: Mapped[Optional[Decimal]] = mapped_column(
        NUMERIC_PRICE, nullable=True
    )
    confluence_score: Mapped[Optional[Decimal]] = mapped_column(
        NUMERIC_SCORE, nullable=True
    )
    confluence_margin: Mapped[Optional[Decimal]] = mapped_column(
        NUMERIC_SCORE, nullable=True
    )
    confirmation_type: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    strategy_config_versions: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    source_candle_timestamps: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    plan_status: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    decision_status: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    decision_lifecycle: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    decision_reason: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    is_hypothetical_label: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default=(
            "Hypothetical OHLCV analytical path — not an exchange fill."
        ),
    )
    journal_config_version: Mapped[str] = mapped_column(
        Text, nullable=False, default=JOURNAL_CONFIG_VERSION
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    events: Mapped[list["OpportunityOutcomeEvent"]] = relationship(
        back_populates="snapshot",
        passive_deletes=True,
    )
    state: Mapped[Optional["OpportunityOutcomeState"]] = relationship(
        back_populates="snapshot",
        uselist=False,
        passive_deletes=True,
    )

    __table_args__ = (
        UniqueConstraint(
            "opportunity_id", name="uq_opportunity_outcome_snapshots_opportunity_id"
        ),
        CheckConstraint(
            "direction IS NULL OR direction IN ('LONG','SHORT')",
            name="ck_oos_direction",
        ),
        Index(
            "ix_oos_lookup",
            "exchange",
            "market_type",
            "symbol",
            "execution_timeframe",
        ),
        Index("ix_oos_created_at", desc("created_at")),
    )


class OpportunityOutcomeEvent(Base):
    """Append-only chronological journal events."""

    __tablename__ = "opportunity_outcome_events"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("opportunity_outcome_snapshots.id", ondelete="RESTRICT"),
        nullable=False,
    )
    opportunity_id: Mapped[str] = mapped_column(Text, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    event_timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    candle_timestamp: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    price: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_PRICE, nullable=True)
    source: Mapped[str] = mapped_column(
        Text, nullable=False, default="OHLCV_RECONSTRUCTION"
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    snapshot: Mapped["OpportunityOutcomeSnapshot"] = relationship(
        back_populates="events"
    )

    __table_args__ = (
        UniqueConstraint(
            "idempotency_key", name="uq_opportunity_outcome_events_idempotency"
        ),
        CheckConstraint(
            "source IN ('OHLCV_RECONSTRUCTION','EXCHANGE_FILL')",
            name="ck_ooe_source",
        ),
        Index("ix_ooe_opportunity_time", "opportunity_id", "event_timestamp"),
        Index("ix_ooe_snapshot", "snapshot_id"),
    )


class OpportunityOutcomeState(Base):
    """Derived current outcome — mutable summary, not the event history."""

    __tablename__ = "opportunity_outcome_states"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("opportunity_outcome_snapshots.id", ondelete="RESTRICT"),
        nullable=False,
    )
    opportunity_id: Mapped[str] = mapped_column(Text, nullable=False)
    outcome: Mapped[str] = mapped_column(Text, nullable=False, default="OPEN")
    entry_reached: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    entry_timestamp: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    exit_timestamp: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    exit_price: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_PRICE, nullable=True)
    highest_tp: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    mae_r: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_RR, nullable=True)
    mfe_r: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_RR, nullable=True)
    r_distance: Mapped[Optional[Decimal]] = mapped_column(NUMERIC_RR, nullable=True)
    is_terminal: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_hypothetical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_candle_timestamp: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    notes: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    snapshot: Mapped["OpportunityOutcomeSnapshot"] = relationship(
        back_populates="state"
    )

    __table_args__ = (
        UniqueConstraint(
            "opportunity_id", name="uq_opportunity_outcome_states_opportunity_id"
        ),
        UniqueConstraint(
            "snapshot_id", name="uq_opportunity_outcome_states_snapshot_id"
        ),
        CheckConstraint(
            "outcome IN ("
            "'NOT_REACHED','INVALID_BEFORE_ENTRY','AMBIGUOUS',"
            "'STOP_LOSS','TP1','TP2','TP3','OPEN','INSUFFICIENT_DATA')",
            name="ck_oos_outcome",
        ),
        Index("ix_oostate_outcome", "outcome", desc("updated_at")),
    )
