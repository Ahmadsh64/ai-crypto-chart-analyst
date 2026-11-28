"""Create opportunity outcome journal tables (SMC-B).

Revision ID: 0005_opportunity_outcome_journal
Revises: 0004_scanner_persistence
Create Date: 2026-11-27

Additive only — does not alter scanner_runs, market_opportunities,
analysis_sessions, analysis_snapshots, decisions, or trade_plans.
Does not assume 0004 has been applied in production; chains from 0004 head.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_opportunity_outcome_journal"
down_revision: Union[str, None] = "0004_scanner_persistence"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "opportunity_outcome_snapshots",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("opportunity_id", sa.Text(), nullable=False),
        sa.Column("exchange", sa.Text(), nullable=False),
        sa.Column("market_type", sa.Text(), nullable=False),
        sa.Column("symbol", sa.Text(), nullable=False),
        sa.Column("execution_timeframe", sa.Text(), nullable=False),
        sa.Column("setup_timeframe", sa.Text(), nullable=True),
        sa.Column("confirmation_timeframe", sa.Text(), nullable=True),
        sa.Column("direction", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmation_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("analysis_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("entry", sa.Numeric(28, 12), nullable=True),
        sa.Column("entry_low", sa.Numeric(28, 12), nullable=True),
        sa.Column("entry_high", sa.Numeric(28, 12), nullable=True),
        sa.Column("stop_loss", sa.Numeric(28, 12), nullable=True),
        sa.Column("tp1", sa.Numeric(28, 12), nullable=True),
        sa.Column("tp2", sa.Numeric(28, 12), nullable=True),
        sa.Column("tp3", sa.Numeric(28, 12), nullable=True),
        sa.Column("initial_reference_price", sa.Numeric(28, 12), nullable=True),
        sa.Column("confluence_score", sa.Numeric(10, 4), nullable=True),
        sa.Column("confluence_margin", sa.Numeric(10, 4), nullable=True),
        sa.Column("confirmation_type", sa.Text(), nullable=True),
        sa.Column(
            "strategy_config_versions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "source_candle_timestamps",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("plan_status", sa.Text(), nullable=True),
        sa.Column("decision_status", sa.Text(), nullable=True),
        sa.Column("decision_lifecycle", sa.Text(), nullable=True),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column(
            "snapshot_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "is_hypothetical_label",
            sa.Text(),
            nullable=False,
            server_default=(
                "'Hypothetical OHLCV analytical path — not an exchange fill.'"
            ),
        ),
        sa.Column(
            "journal_config_version",
            sa.Text(),
            nullable=False,
            server_default="'opportunity-journal-v1'",
        ),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "opportunity_id", name="uq_opportunity_outcome_snapshots_opportunity_id"
        ),
        sa.CheckConstraint(
            "direction IS NULL OR direction IN ('LONG','SHORT')",
            name="ck_oos_direction",
        ),
    )
    op.create_index(
        "ix_oos_lookup",
        "opportunity_outcome_snapshots",
        ["exchange", "market_type", "symbol", "execution_timeframe"],
    )
    op.create_index(
        "ix_oos_created_at",
        "opportunity_outcome_snapshots",
        [sa.text("created_at DESC")],
    )

    op.create_table(
        "opportunity_outcome_events",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("snapshot_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("opportunity_id", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("event_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column("candle_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("price", sa.Numeric(28, 12), nullable=True),
        sa.Column(
            "source",
            sa.Text(),
            nullable=False,
            server_default="'OHLCV_RECONSTRUCTION'",
        ),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["opportunity_outcome_snapshots.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "idempotency_key", name="uq_opportunity_outcome_events_idempotency"
        ),
        sa.CheckConstraint(
            "source IN ('OHLCV_RECONSTRUCTION','EXCHANGE_FILL')",
            name="ck_ooe_source",
        ),
    )
    op.create_index(
        "ix_ooe_opportunity_time",
        "opportunity_outcome_events",
        ["opportunity_id", "event_timestamp"],
    )
    op.create_index("ix_ooe_snapshot", "opportunity_outcome_events", ["snapshot_id"])

    op.create_table(
        "opportunity_outcome_states",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("snapshot_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("opportunity_id", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False, server_default="'OPEN'"),
        sa.Column("entry_reached", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("entry_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("exit_price", sa.Numeric(28, 12), nullable=True),
        sa.Column("highest_tp", sa.Text(), nullable=True),
        sa.Column("mae_r", sa.Numeric(18, 8), nullable=True),
        sa.Column("mfe_r", sa.Numeric(18, 8), nullable=True),
        sa.Column("r_distance", sa.Numeric(18, 8), nullable=True),
        sa.Column("is_terminal", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("is_hypothetical", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("last_candle_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "notes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["opportunity_outcome_snapshots.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "opportunity_id", name="uq_opportunity_outcome_states_opportunity_id"
        ),
        sa.UniqueConstraint(
            "snapshot_id", name="uq_opportunity_outcome_states_snapshot_id"
        ),
        sa.CheckConstraint(
            "outcome IN ("
            "'NOT_REACHED','INVALID_BEFORE_ENTRY','AMBIGUOUS',"
            "'STOP_LOSS','TP1','TP2','TP3','OPEN','INSUFFICIENT_DATA')",
            name="ck_oos_outcome",
        ),
    )
    op.create_index(
        "ix_oostate_outcome",
        "opportunity_outcome_states",
        ["outcome", sa.text("updated_at DESC")],
    )


def downgrade() -> None:
    op.drop_index("ix_oostate_outcome", table_name="opportunity_outcome_states")
    op.drop_table("opportunity_outcome_states")
    op.drop_index("ix_ooe_snapshot", table_name="opportunity_outcome_events")
    op.drop_index("ix_ooe_opportunity_time", table_name="opportunity_outcome_events")
    op.drop_table("opportunity_outcome_events")
    op.drop_index("ix_oos_created_at", table_name="opportunity_outcome_snapshots")
    op.drop_index("ix_oos_lookup", table_name="opportunity_outcome_snapshots")
    op.drop_table("opportunity_outcome_snapshots")
