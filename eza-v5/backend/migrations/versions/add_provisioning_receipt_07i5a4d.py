"""07I.5A.4-D — durable provisioning idempotency receipts.

Additive only. Does not rewrite users, memberships, or publications.

DO NOT apply to production until 07I.5A.4-D review completes.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID


revision = "add_provisioning_receipt_07i5a4d"
down_revision = "add_registration_integrity_07i5a4a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provisioning_receipts",
        sa.Column("id", UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("operation_namespace", sa.String(length=64), nullable=False),
        sa.Column("principal_user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_digest", sa.String(length=64), nullable=False),
        sa.Column("result_payload", sa.JSON(), nullable=False),
        sa.Column("organization_id", UUID(as_uuid=True), nullable=True),
        sa.Column("business_id", UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["principal_user_id"],
            ["production_users.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "operation_namespace",
            "principal_user_id",
            "idempotency_key",
            name="uq_provisioning_receipt_key",
        ),
    )
    op.create_index(
        "ix_provisioning_receipts_operation_namespace",
        "provisioning_receipts",
        ["operation_namespace"],
    )
    op.create_index(
        "ix_provisioning_receipts_principal_user_id",
        "provisioning_receipts",
        ["principal_user_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_provisioning_receipts_principal_user_id",
        table_name="provisioning_receipts",
    )
    op.drop_index(
        "ix_provisioning_receipts_operation_namespace",
        table_name="provisioning_receipts",
    )
    op.drop_table("provisioning_receipts")
