"""Append-only journal integrity: RESTRICT deletes + immutability triggers (SMC-B.1).

Revision ID: 0006_journal_append_only
Revises: 0005_opportunity_outcome_journal
Create Date: 2026-11-27

Does not drop journal data. Changes FK delete behavior from CASCADE to RESTRICT
and adds triggers that block UPDATE/DELETE on snapshots and events.

Note: revision id must be <= 32 chars (alembic_version.version_num).
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0006_journal_append_only"
down_revision: Union[str, None] = "0005_opportunity_outcome_journal"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint(
        "opportunity_outcome_events_snapshot_id_fkey",
        "opportunity_outcome_events",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "opportunity_outcome_events_snapshot_id_fkey",
        "opportunity_outcome_events",
        "opportunity_outcome_snapshots",
        ["snapshot_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.drop_constraint(
        "opportunity_outcome_states_snapshot_id_fkey",
        "opportunity_outcome_states",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "opportunity_outcome_states_snapshot_id_fkey",
        "opportunity_outcome_states",
        "opportunity_outcome_snapshots",
        ["snapshot_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    # asyncpg requires one statement per execute()
    op.execute(
        "CREATE OR REPLACE FUNCTION forbid_journal_snapshot_mutation() "
        "RETURNS trigger AS $$ BEGIN "
        "RAISE EXCEPTION 'opportunity_outcome_snapshots are immutable (SMC-B.1)'; "
        "END; $$ LANGUAGE plpgsql;"
    )
    op.execute(
        "CREATE OR REPLACE FUNCTION forbid_journal_event_mutation() "
        "RETURNS trigger AS $$ BEGIN "
        "RAISE EXCEPTION 'opportunity_outcome_events are append-only (SMC-B.1)'; "
        "END; $$ LANGUAGE plpgsql;"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_forbid_oos_update ON opportunity_outcome_snapshots"
    )
    op.execute(
        "CREATE TRIGGER trg_forbid_oos_update "
        "BEFORE UPDATE ON opportunity_outcome_snapshots "
        "FOR EACH ROW EXECUTE FUNCTION forbid_journal_snapshot_mutation()"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_forbid_oos_delete ON opportunity_outcome_snapshots"
    )
    op.execute(
        "CREATE TRIGGER trg_forbid_oos_delete "
        "BEFORE DELETE ON opportunity_outcome_snapshots "
        "FOR EACH ROW EXECUTE FUNCTION forbid_journal_snapshot_mutation()"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_forbid_ooe_update ON opportunity_outcome_events"
    )
    op.execute(
        "CREATE TRIGGER trg_forbid_ooe_update "
        "BEFORE UPDATE ON opportunity_outcome_events "
        "FOR EACH ROW EXECUTE FUNCTION forbid_journal_event_mutation()"
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_forbid_ooe_delete ON opportunity_outcome_events"
    )
    op.execute(
        "CREATE TRIGGER trg_forbid_ooe_delete "
        "BEFORE DELETE ON opportunity_outcome_events "
        "FOR EACH ROW EXECUTE FUNCTION forbid_journal_event_mutation()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_forbid_ooe_delete ON opportunity_outcome_events")
    op.execute("DROP TRIGGER IF EXISTS trg_forbid_ooe_update ON opportunity_outcome_events")
    op.execute("DROP TRIGGER IF EXISTS trg_forbid_oos_delete ON opportunity_outcome_snapshots")
    op.execute("DROP TRIGGER IF EXISTS trg_forbid_oos_update ON opportunity_outcome_snapshots")
    op.execute("DROP FUNCTION IF EXISTS forbid_journal_event_mutation()")
    op.execute("DROP FUNCTION IF EXISTS forbid_journal_snapshot_mutation()")

    op.drop_constraint(
        "opportunity_outcome_events_snapshot_id_fkey",
        "opportunity_outcome_events",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "opportunity_outcome_events_snapshot_id_fkey",
        "opportunity_outcome_events",
        "opportunity_outcome_snapshots",
        ["snapshot_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.drop_constraint(
        "opportunity_outcome_states_snapshot_id_fkey",
        "opportunity_outcome_states",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "opportunity_outcome_states_snapshot_id_fkey",
        "opportunity_outcome_states",
        "opportunity_outcome_snapshots",
        ["snapshot_id"],
        ["id"],
        ondelete="CASCADE",
    )
