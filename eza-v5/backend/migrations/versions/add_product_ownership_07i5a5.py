"""07I.5A.5 — additive product ownership on business_profiles.

Adds product_kind / product_revision. Existing rows remain NULL (unclassified).
Does not backfill, convert, or rewrite publications / digests / UUIDs.

DO NOT apply to production until 07I.5A.5 review completes.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op


revision = "add_product_ownership_07i5a5"
down_revision = "add_provisioning_receipt_07i5a4d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "business_profiles",
        sa.Column("product_kind", sa.String(length=16), nullable=True),
    )
    op.add_column(
        "business_profiles",
        sa.Column("product_revision", sa.Integer(), nullable=True),
    )
    op.create_check_constraint(
        "ck_business_product_kind",
        "business_profiles",
        "product_kind IS NULL OR product_kind IN ('business', 'corporate')",
    )
    op.create_check_constraint(
        "ck_business_product_revision",
        "business_profiles",
        "(product_kind IS NULL AND product_revision IS NULL) OR "
        "(product_kind IS NOT NULL AND product_revision IS NOT NULL AND product_revision >= 1)",
    )
    op.create_index(
        "ix_business_profiles_product_kind",
        "business_profiles",
        ["product_kind"],
    )


def downgrade() -> None:
    op.drop_index("ix_business_profiles_product_kind", table_name="business_profiles")
    op.drop_constraint("ck_business_product_revision", "business_profiles", type_="check")
    op.drop_constraint("ck_business_product_kind", "business_profiles", type_="check")
    op.drop_column("business_profiles", "product_revision")
    op.drop_column("business_profiles", "product_kind")
