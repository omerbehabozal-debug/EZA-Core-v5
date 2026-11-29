"""Realm-aware identity email lookup foundation (07I.5A.4-B1).

Target architecture: same email may identify independent platform and corporate
accounts. Global ``production_users.email`` UNIQUE remains in force until every
consumer below is confirmed realm-aware and a composite unique migration lands.

Do not auto-link accounts across realms.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.identity_realm import REALM_CORPORATE, REALM_PLATFORM, normalize_identity_realm
from backend.models.production import User, production_users_safe_load
from backend.services.production_auth import normalize_email


# Inventory of email-dependent identity consumers (07I.5A.4-B1).
# status: realm_aware | global_unique_dependent | platform_only
EMAIL_IDENTITY_CONSUMERS: tuple[dict[str, str], ...] = (
    {"consumer": "create_user", "path": "services/production_auth.py", "status": "global_unique_dependent"},
    {"consumer": "authenticate_user / load_user_for_auth", "path": "services/production_auth.py", "status": "realm_aware"},
    {"consumer": "reset_user_password", "path": "services/production_auth.py", "status": "realm_aware"},
    {"consumer": "register invitation branch", "path": "routers/production_auth.py", "status": "platform_only"},
    {"consumer": "social_auth._find_user_by_email", "path": "services/social_auth.py", "status": "platform_only"},
    {"consumer": "User.email UNIQUE", "path": "models/production.py", "status": "global_unique_dependent"},
    {"consumer": "administrative user lookup", "path": "routers/business_yansi.py admin_users", "status": "global_unique_dependent"},
    {"consumer": "production_invitation email match", "path": "services/production_invitation.py", "status": "platform_only"},
)


@dataclass(frozen=True, slots=True)
class EmailUniquenessReadiness:
    dual_realm_same_email_enabled: bool
    blocker: str | None
    consumers: tuple[dict[str, str], ...]


def email_uniqueness_readiness() -> EmailUniquenessReadiness:
    """Report whether global email UNIQUE can be safely replaced."""
    blockers = [c["consumer"] for c in EMAIL_IDENTITY_CONSUMERS if c["status"] != "realm_aware"]
    if blockers:
        return EmailUniquenessReadiness(
            dual_realm_same_email_enabled=False,
            blocker=(
                "Global email UNIQUE retained. Remaining non-realm-aware consumers: "
                + ", ".join(blockers)
            ),
            consumers=EMAIL_IDENTITY_CONSUMERS,
        )
    return EmailUniquenessReadiness(
        dual_realm_same_email_enabled=True,
        blocker=None,
        consumers=EMAIL_IDENTITY_CONSUMERS,
    )


async def get_user_by_email_realm(
    db: AsyncSession,
    email: str,
    *,
    identity_realm: str,
) -> User | None:
    """Authoritative realm-scoped email lookup."""
    realm = normalize_identity_realm(identity_realm)
    normalized = normalize_email(email)
    result = await db.execute(
        select(User)
        .options(production_users_safe_load())
        .where(User.email == normalized, User.identity_realm == realm)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def email_taken_in_realm(
    db: AsyncSession,
    email: str,
    *,
    identity_realm: str,
) -> bool:
    return (await get_user_by_email_realm(db, email, identity_realm=identity_realm)) is not None


async def email_taken_globally(db: AsyncSession, email: str) -> bool:
    """True if any realm currently holds this email (global UNIQUE still enforced)."""
    normalized = normalize_email(email)
    row = await db.scalar(
        select(User.id).where(User.email == normalized).limit(1)
    )
    return row is not None


def readiness_dict() -> dict[str, Any]:
    report = email_uniqueness_readiness()
    return {
        "dualRealmSameEmailEnabled": report.dual_realm_same_email_enabled,
        "blocker": report.blocker,
        "consumers": list(report.consumers),
        "corporateOauthEnabled": False,
        "realms": [REALM_PLATFORM, REALM_CORPORATE],
    }
