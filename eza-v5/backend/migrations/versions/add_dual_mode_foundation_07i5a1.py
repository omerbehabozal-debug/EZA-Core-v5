"""07I.5A.1 Dual Mode foundation — additive workflow/policy columns.

Adds nullable Dual Mode fields only. Does not backfill, does not rewrite
hashes/digests, and does not widen response_policy beyond open|grounded.

DO NOT apply to production until Dual Mode Stage 07I.5A.1 review completes.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "add_dual_mode_foundation_07i5a1"
down_revision = "add_studio_kind_v2_prop"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "business_profiles",
        sa.Column("workflow_mode", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "business_profiles",
        sa.Column("workflow_revision", sa.Integer(), nullable=True),
    )
    op.create_check_constraint(
        "ck_business_workflow_mode",
        "business_profiles",
        "workflow_mode IS NULL OR workflow_mode IN ('business','corporate')",
    )
    op.create_check_constraint(
        "ck_business_workflow_revision",
        "business_profiles",
        "(workflow_mode IS NULL AND workflow_revision IS NULL) OR "
        "(workflow_mode IS NOT NULL AND workflow_revision IS NOT NULL AND workflow_revision >= 1)",
    )

    op.add_column(
        "yansi_v2_conversation_drafts",
        sa.Column("effective_policy_snapshot", JSONB(), nullable=True),
    )
    op.add_column(
        "yansi_v2_conversation_drafts",
        sa.Column("digest_contract_version", sa.String(length=64), nullable=True),
    )

    op.add_column(
        "yansi_publication_versions_v2",
        sa.Column("answer_policy", JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("yansi_publication_versions_v2", "answer_policy")
    op.drop_column("yansi_v2_conversation_drafts", "digest_contract_version")
    op.drop_column("yansi_v2_conversation_drafts", "effective_policy_snapshot")
    op.drop_constraint("ck_business_workflow_revision", "business_profiles", type_="check")
    op.drop_constraint("ck_business_workflow_mode", "business_profiles", type_="check")
    op.drop_column("business_profiles", "workflow_revision")
    op.drop_column("business_profiles", "workflow_mode")
