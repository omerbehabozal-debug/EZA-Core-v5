"""07I.5A.2 — tenant-scoped BusinessMember capability grants.

Additive columns only. Preserves legacy owner/editor/viewer semantics.
Does not rewrite publication hashes, draft digests, or Dual Mode fields.

DO NOT apply to production until 07I.5A.2 review completes.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "add_tenant_capability_foundation_07i5a2"
down_revision = "add_dual_mode_foundation_07i5a1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "business_members",
        sa.Column(
            "capability_grants",
            JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "business_members",
        sa.Column(
            "permission_revision",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
    )
    op.create_check_constraint(
        "ck_business_member_permission_revision",
        "business_members",
        "permission_revision >= 1",
    )
    op.create_check_constraint(
        "ck_business_member_capability_grants_array",
        "business_members",
        "jsonb_typeof(capability_grants) = 'array'",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_business_member_capability_grants_array",
        "business_members",
        type_="check",
    )
    op.drop_constraint(
        "ck_business_member_permission_revision",
        "business_members",
        type_="check",
    )
    op.drop_column("business_members", "permission_revision")
    op.drop_column("business_members", "capability_grants")
