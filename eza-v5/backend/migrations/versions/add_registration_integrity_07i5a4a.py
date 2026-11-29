"""07I.5A.4-A2/A3 — registration integrity uniqueness guards.

Additive only:
- unique (org_id, user_id) on production_organization_users
- partial unique open brand applications (applicant + brand)

DO NOT apply to production until 07I.5A.4 review completes.
"""
from __future__ import annotations

from alembic import op


revision = "add_registration_integrity_07i5a4a"
down_revision = "add_identity_realm_foundation_07i5a4a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_production_org_user_pair",
        "production_organization_users",
        ["org_id", "user_id"],
        unique=True,
    )
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_business_brand_app_open
        ON business_brand_applications (applicant_user_id, brand_name_normalized)
        WHERE status IN ('received', 'under_review')
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_business_brand_app_open")
    op.drop_index("uq_production_org_user_pair", table_name="production_organization_users")
