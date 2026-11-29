"""07I.5A.4-A — identity realm column + auth_sessions foundation.

Additive only. Backfills existing users to identity_realm='platform'.
Preserves global email uniqueness (duplicate-email across realms deferred).
Does not rewrite user UUIDs, credentials, or publication authorship.

DO NOT apply to production until 07I.5A.4 review completes.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID


revision = "add_identity_realm_foundation_07i5a4a"
down_revision = "add_tenant_capability_foundation_07i5a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "production_users",
        sa.Column(
            "identity_realm",
            sa.String(length=16),
            nullable=False,
            server_default="platform",
        ),
    )
    op.create_index(
        "ix_production_users_identity_realm",
        "production_users",
        ["identity_realm"],
    )
    op.create_check_constraint(
        "ck_production_users_identity_realm",
        "production_users",
        "identity_realm IN ('platform', 'corporate')",
    )

    op.create_table(
        "auth_sessions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("production_users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("identity_realm", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "identity_realm IN ('platform', 'corporate')",
            name="ck_auth_sessions_identity_realm",
        ),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.create_index("ix_auth_sessions_identity_realm", "auth_sessions", ["identity_realm"])


def downgrade() -> None:
    op.drop_index("ix_auth_sessions_identity_realm", table_name="auth_sessions")
    op.drop_index("ix_auth_sessions_user_id", table_name="auth_sessions")
    op.drop_table("auth_sessions")
    op.drop_constraint(
        "ck_production_users_identity_realm",
        "production_users",
        type_="check",
    )
    op.drop_index("ix_production_users_identity_realm", table_name="production_users")
    op.drop_column("production_users", "identity_realm")
