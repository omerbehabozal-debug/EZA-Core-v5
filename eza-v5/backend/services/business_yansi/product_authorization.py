"""Product-aware tenant authorization (07I.5A.5).

Product ownership (product_kind) is server-controlled and distinct from Dual Mode
workflow_mode. workflow_mode is never treated as a product selector.

Invariants (enforced in services, not DB CHECKs across tables):
- product_kind=business → owner + actors must be platform realm
- product_kind=corporate → owner + actors must be corporate realm
- product_kind=NULL (legacy) → platform actors only; corporate principals denied
- OrganizationUser never confers BusinessMember capability
- Platform admin capability does not imply Corporate private resource access
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.identity_realm import REALM_CORPORATE, REALM_PLATFORM, normalize_identity_realm
from backend.models.business_yansi import BusinessMember, BusinessProfile
from backend.models.production import Organization, User
from backend.services.business_yansi.service import ROLES, fail, uid
from backend.services.yansi.dual_mode_policy import (
    DualModePolicyError,
    resolve_authoritative_effective_policy,
)

PRODUCT_BUSINESS = "business"
PRODUCT_CORPORATE = "corporate"
KNOWN_PRODUCT_KINDS = frozenset({PRODUCT_BUSINESS, PRODUCT_CORPORATE})
PRODUCT_REVISION_INITIAL = 1


@dataclass(frozen=True, slots=True)
class ProductAccessContext:
    business_id: uuid.UUID
    business_status: str
    product_kind: str | None
    product_revision: int | None
    workflow_mode: str | None
    workflow_revision: int | None
    owner_id: uuid.UUID
    actor_id: uuid.UUID
    actor_realm: str
    actor_role: str
    actor_active: bool
    org_status: str
    effective_policy: dict[str, Any]
    verified: bool
    official: bool


def normalize_product_kind(value: str | None) -> str | None:
    if value is None:
        return None
    kind = str(value).strip().lower()
    if kind not in KNOWN_PRODUCT_KINDS:
        fail("product_kind_unknown", 422)
    return kind


def require_product_revision(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        fail("product_revision_invalid", 422)
    return value


def expected_owner_realm(product_kind: str | None) -> str:
    """Realm required for the tenant owner (and private resource actors)."""
    if product_kind == PRODUCT_CORPORATE:
        return REALM_CORPORATE
    # Business product and unclassified legacy both use platform principals.
    return REALM_PLATFORM


def assert_actor_realm_for_product(*, product_kind: str | None, actor_realm: str) -> None:
    expected = expected_owner_realm(product_kind)
    realm = normalize_identity_realm(actor_realm)
    if realm != expected:
        if product_kind == PRODUCT_CORPORATE:
            fail("corporate_product_requires_corporate_realm", 403)
        if product_kind == PRODUCT_BUSINESS:
            fail("business_product_requires_platform_realm", 403)
        # Legacy unclassified: corporate principals must not gain access.
        fail("legacy_tenant_requires_platform_realm", 403)


def assert_owner_realm_for_product(*, product_kind: str | None, owner_realm: str) -> None:
    expected = expected_owner_realm(product_kind)
    if normalize_identity_realm(owner_realm) != expected:
        fail("product_owner_realm_mismatch", 422)


def derive_effective_policy_for_tenant(
    *,
    product_kind: str | None,
    product_revision: int | None,
    workflow_mode: str | None,
    workflow_revision: int | None,
) -> dict[str, Any]:
    try:
        return resolve_authoritative_effective_policy(
            product_kind=product_kind,
            product_revision=product_revision,
            workflow_mode=workflow_mode,
            workflow_revision=workflow_revision,
        )
    except DualModePolicyError as exc:
        fail(str(exc.code), 422)


async def authorize_product_access(
    db: AsyncSession,
    business_id,
    actor_id,
    minimum: str = "viewer",
) -> ProductAccessContext:
    """Authoritative product + membership gate (no lock). Used by service.access."""
    if minimum not in ROLES:
        fail("business_access_denied", 403)
    business_key = uid(business_id)
    actor_key = uid(actor_id)
    with db.no_autoflush:
        brand = (
            await db.execute(
                select(
                    BusinessProfile.id,
                    BusinessProfile.status,
                    BusinessProfile.owner_id,
                    BusinessProfile.verified,
                    BusinessProfile.official,
                    BusinessProfile.workflow_mode,
                    BusinessProfile.workflow_revision,
                    BusinessProfile.product_kind,
                    BusinessProfile.product_revision,
                )
                .where(BusinessProfile.id == business_key)
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        organization = (
            await db.execute(
                select(Organization.id, Organization.status)
                .where(Organization.id == business_key)
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        actor = (
            await db.execute(
                select(User.id, User.is_active, User.identity_realm)
                .where(User.id == actor_key)
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        membership = (
            await db.execute(
                select(BusinessMember.role)
                .where(
                    BusinessMember.business_id == business_key,
                    BusinessMember.user_id == actor_key,
                )
                .execution_options(populate_existing=True)
            )
        ).one_or_none()

    if brand is None or organization is None or organization.status != "active" or brand.status != "active":
        fail("business_not_found", 404)
    if actor is None or not bool(actor.is_active):
        fail("inactive_account", 401)
    actor_realm = getattr(actor, "identity_realm", None) or REALM_PLATFORM
    assert_actor_realm_for_product(product_kind=brand.product_kind, actor_realm=actor_realm)
    if membership is None or ROLES.get(membership.role, 0) < ROLES[minimum]:
        fail("business_access_denied", 403)

    policy = derive_effective_policy_for_tenant(
        product_kind=brand.product_kind,
        product_revision=brand.product_revision,
        workflow_mode=brand.workflow_mode,
        workflow_revision=brand.workflow_revision,
    )
    return ProductAccessContext(
        business_id=brand.id,
        business_status=str(brand.status),
        product_kind=brand.product_kind,
        product_revision=brand.product_revision,
        workflow_mode=brand.workflow_mode,
        workflow_revision=brand.workflow_revision,
        owner_id=brand.owner_id,
        actor_id=actor.id,
        actor_realm=normalize_identity_realm(actor_realm),
        actor_role=str(membership.role),
        actor_active=True,
        org_status=str(organization.status),
        effective_policy=policy,
        verified=bool(brand.verified),
        official=bool(brand.official),
    )
