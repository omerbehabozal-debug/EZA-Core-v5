"""Shared transaction-neutral tenant provisioning (07I.5A.4-A3 / 07I.5A.4-D).

Caller owns the commit. This core never commits and never returns success with
missing required ownership rows. Used by Business application approval and the
future simplified Business / Corporate admission adapters.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.business_yansi import BusinessMember, BusinessProfile
from backend.models.production import Organization, OrganizationUser, ProvisioningReceipt, User
from backend.services.business_yansi.service import fail, uid


SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
IDEM_KEY_RE = re.compile(r"^[a-zA-Z0-9_.:-]{8,128}$")

# Server-controlled namespaces for future adapters (not public activation).
NS_BRAND_TENANT_PROVISION = "brand_tenant.provision"
NS_BUSINESS_BRAND_CREATE = "business.brand.create"
NS_CORPORATE_TENANT_PROVISION = "corporate.tenant.provision"

# Test-only failure injection point: stage name → raise after that stage flushes.
# Never set in production paths. Stages:
# organization | organization_user | business_profile | owner_member | idempotency_receipt
_FAIL_AFTER_STAGE: str | None = None


class ProvisioningInjectedFailure(RuntimeError):
    """Raised by test harness after a named provisioning stage."""


def _maybe_fail(stage: str) -> None:
    if _FAIL_AFTER_STAGE and _FAIL_AFTER_STAGE == stage:
        raise ProvisioningInjectedFailure(f"injected_failure_after_{stage}")


@dataclass(frozen=True, slots=True)
class ProvisionedTenant:
    organization: Organization
    business: BusinessProfile
    owner_member: BusinessMember
    organization_user: OrganizationUser | None


@dataclass(frozen=True, slots=True)
class IdempotentProvisionResult:
    provisioned: ProvisionedTenant
    receipt: ProvisioningReceipt
    replayed: bool


def canonical_request_digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    ).hexdigest()


def validate_idempotency_key(key: str) -> str:
    if not isinstance(key, str) or not IDEM_KEY_RE.fullmatch(key):
        fail("invalid_idempotency_key", 422)
    return key


async def create_organization_uncommitted(
    db: AsyncSession,
    *,
    name: str,
    owner_user_id: str | uuid.UUID | None = None,
    plan: str = "free",
    base_currency: str = "TRY",
    proxy_access: bool = False,
    sla_tier: str | None = None,
    default_policy_set: str | None = None,
    organization_id: uuid.UUID | None = None,
    require_owner_membership: bool = True,
) -> tuple[Organization, OrganizationUser | None]:
    """Flush Organization (+ optional owner OrganizationUser). No commit."""
    org = Organization(
        id=organization_id or uuid.uuid4(),
        name=name,
        plan=plan,
        status="active",
        base_currency=base_currency,
        proxy_access=bool(proxy_access),
        sla_tier=sla_tier,
        default_policy_set=default_policy_set,
    )
    db.add(org)
    await db.flush()
    _maybe_fail("organization")

    org_user: OrganizationUser | None = None
    if owner_user_id is not None:
        owner = await db.get(User, uid(owner_user_id))
        if owner is None or not owner.is_active:
            fail("invalid_organization_or_owner", 422)
        org_user = OrganizationUser(
            org_id=org.id,
            user_id=owner.id,
            role="org_admin",
            status="active",
        )
        db.add(org_user)
        await db.flush()
        _maybe_fail("organization_user")
    elif require_owner_membership:
        fail("organization_owner_required", 422)

    return org, org_user


async def create_business_profile_uncommitted(
    db: AsyncSession,
    *,
    organization_id,
    owner_user_id,
    slug: str,
    name: str,
    description: str = "",
    logo_url: str | None = None,
    product_kind: str | None = None,
    product_revision: int | None = None,
) -> tuple[BusinessProfile, BusinessMember]:
    """Flush BusinessProfile + owner BusinessMember. No commit.

    product_kind is server-adapter controlled. NULL = unclassified legacy.
    When set, owner identity_realm must match the product contract and Dual Mode
    workflow columns are aligned for compatibility (product remains authoritative).
    """
    from backend.services.business_yansi.product_authorization import (
        PRODUCT_REVISION_INITIAL,
        assert_owner_realm_for_product,
        normalize_product_kind,
        require_product_revision,
    )

    org = await db.get(Organization, uid(organization_id))
    owner = await db.get(User, uid(owner_user_id))
    if not org or org.status != "active" or not owner or not owner.is_active:
        fail("invalid_organization_or_owner", 422)
    if await db.get(BusinessProfile, org.id):
        fail("business_already_exists", 409)
    if not SLUG_RE.fullmatch(slug or ""):
        fail("invalid_slug", 422)
    if await db.scalar(select(BusinessProfile.id).where(BusinessProfile.slug == slug)):
        fail("slug_taken", 409)

    kind = normalize_product_kind(product_kind)
    revision = None
    workflow_mode = None
    workflow_revision = None
    if kind is not None:
        revision = require_product_revision(
            product_revision if product_revision is not None else PRODUCT_REVISION_INITIAL
        )
        owner_realm = getattr(owner, "identity_realm", None) or "platform"
        assert_owner_realm_for_product(product_kind=kind, owner_realm=owner_realm)
        # Align Dual Mode columns with product for readers; product_kind is authoritative.
        workflow_mode = kind
        workflow_revision = revision
    elif product_revision is not None:
        fail("product_revision_without_kind", 422)

    business = BusinessProfile(
        id=org.id,
        owner_id=owner.id,
        slug=slug,
        name=name,
        description=description or "",
        logo_url=logo_url,
        verified=False,
        official=False,
        product_kind=kind,
        product_revision=revision,
        workflow_mode=workflow_mode,
        workflow_revision=workflow_revision,
    )
    db.add(business)
    await db.flush()
    _maybe_fail("business_profile")
    member = BusinessMember(business_id=org.id, user_id=owner.id, role="owner")
    db.add(member)
    await db.flush()
    _maybe_fail("owner_member")
    return business, member


async def provision_brand_tenant(
    db: AsyncSession,
    *,
    owner_user_id,
    brand_name: str,
    slug: str,
    description: str = "",
    logo_url: str | None = None,
    plan: str = "free",
    proxy_access: bool = False,
    create_organization_user: bool = True,
    organization_id: uuid.UUID | None = None,
    existing_organization: Organization | None = None,
    product_kind: str | None = None,
    product_revision: int | None = None,
) -> ProvisionedTenant:
    """Atomic-ready brand tenant provisioning. Caller commits.

    Server-derived ownership only — client must not supply arbitrary product
    kind / verified / official flags through public adapters.
    """
    if existing_organization is not None:
        org = existing_organization
        org_user = None
        if create_organization_user:
            owner = await db.get(User, uid(owner_user_id))
            if owner is None or not owner.is_active:
                fail("invalid_organization_or_owner", 422)
            existing_ou = await db.scalar(
                select(OrganizationUser).where(
                    OrganizationUser.org_id == org.id,
                    OrganizationUser.user_id == owner.id,
                    OrganizationUser.status == "active",
                )
            )
            if existing_ou is None:
                org_user = OrganizationUser(
                    org_id=org.id,
                    user_id=owner.id,
                    role="org_admin",
                    status="active",
                )
                db.add(org_user)
                await db.flush()
            else:
                org_user = existing_ou
    else:
        org, org_user = await create_organization_uncommitted(
            db,
            name=brand_name,
            owner_user_id=owner_user_id if create_organization_user else None,
            plan=plan,
            proxy_access=proxy_access,
            organization_id=organization_id,
            require_owner_membership=create_organization_user,
        )

    business, member = await create_business_profile_uncommitted(
        db,
        organization_id=org.id,
        owner_user_id=owner_user_id,
        slug=slug,
        name=brand_name,
        description=description,
        logo_url=logo_url,
        product_kind=product_kind,
        product_revision=product_revision,
    )
    return ProvisionedTenant(
        organization=org,
        business=business,
        owner_member=member,
        organization_user=org_user,
    )


def provisioning_snapshot(result: ProvisionedTenant) -> dict[str, Any]:
    snap = {
        "organizationId": str(result.organization.id),
        "businessId": str(result.business.id),
        "ownerUserId": str(result.business.owner_id),
        "slug": result.business.slug,
        "organizationUserId": (
            str(result.organization_user.id) if result.organization_user else None
        ),
    }
    if result.business.product_kind is not None:
        snap["productKind"] = result.business.product_kind
        snap["productRevision"] = result.business.product_revision
    return snap


async def _load_provisioned_from_receipt(
    db: AsyncSession, receipt: ProvisioningReceipt
) -> ProvisionedTenant:
    if receipt.organization_id is None or receipt.business_id is None:
        fail("provisioning_receipt_corrupt", 500)
    org = await db.get(Organization, receipt.organization_id)
    business = await db.get(BusinessProfile, receipt.business_id)
    if org is None or business is None:
        fail("provisioning_receipt_orphan", 500)
    member = await db.get(BusinessMember, (business.id, receipt.principal_user_id))
    if member is None:
        fail("provisioning_receipt_orphan", 500)
    org_user = await db.scalar(
        select(OrganizationUser).where(
            OrganizationUser.org_id == org.id,
            OrganizationUser.user_id == receipt.principal_user_id,
            OrganizationUser.status == "active",
        )
    )
    return ProvisionedTenant(
        organization=org,
        business=business,
        owner_member=member,
        organization_user=org_user,
    )


async def provision_brand_tenant_idempotent(
    db: AsyncSession,
    *,
    principal_user_id,
    idempotency_key: str,
    brand_name: str,
    slug: str,
    description: str = "",
    logo_url: str | None = None,
    plan: str = "free",
    proxy_access: bool = False,
    create_organization_user: bool = True,
    operation_namespace: str = NS_BRAND_TENANT_PROVISION,
    owner_user_id=None,
    product_kind: str | None = None,
    product_revision: int | None = None,
) -> IdempotentProvisionResult:
    """Idempotent brand-tenant provisioning. Caller commits.

    Receipt uniqueness: (namespace, principal, key). Conflicting digest → 409.
    Receipt is written only after successful provisioning in the same transaction.
    """
    key = validate_idempotency_key(idempotency_key)
    principal = uid(principal_user_id)
    owner = uid(owner_user_id) if owner_user_id is not None else principal
    if owner != principal:
        # Shared foundation binds receipt to the authenticated principal; owner
        # must match until product-bound adapters explicitly authorize otherwise.
        fail("provisioning_principal_owner_mismatch", 403)

    # Legacy digests omit product fields. Classified adapters use v2 contract.
    request_payload: dict[str, Any] = {
        "brandName": brand_name,
        "slug": slug,
        "description": description or "",
        "logoUrl": logo_url,
        "plan": plan,
        "proxyAccess": bool(proxy_access),
        "createOrganizationUser": bool(create_organization_user),
        "ownerUserId": str(owner),
    }
    if product_kind is not None:
        request_payload["digestContractVersion"] = "provisioning-request-v2"
        request_payload["productKind"] = product_kind
        request_payload["productRevision"] = (
            product_revision if product_revision is not None else 1
        )
    digest = canonical_request_digest(request_payload)

    # Serialize concurrent equivalent keys within the transaction (PG).
    try:
        await db.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:ns), hashtext(:k))"),
            {"ns": f"{operation_namespace}:{principal}", "k": key},
        )
    except Exception:
        pass

    existing = await db.scalar(
        select(ProvisioningReceipt)
        .where(
            ProvisioningReceipt.operation_namespace == operation_namespace,
            ProvisioningReceipt.principal_user_id == principal,
            ProvisioningReceipt.idempotency_key == key,
        )
        .with_for_update()
    )
    if existing is not None:
        if existing.request_digest != digest:
            fail("provisioning_idempotency_conflict", 409)
        provisioned = await _load_provisioned_from_receipt(db, existing)
        return IdempotentProvisionResult(
            provisioned=provisioned, receipt=existing, replayed=True
        )

    provisioned: ProvisionedTenant | None = None
    receipt: ProvisioningReceipt | None = None
    async with db.begin_nested():
        try:
            provisioned = await provision_brand_tenant(
                db,
                owner_user_id=owner,
                brand_name=brand_name,
                slug=slug,
                description=description,
                logo_url=logo_url,
                plan=plan,
                proxy_access=proxy_access,
                create_organization_user=create_organization_user,
                product_kind=product_kind,
                product_revision=product_revision,
            )
            snapshot = provisioning_snapshot(provisioned)
            receipt = ProvisioningReceipt(
                id=uuid.uuid4(),
                operation_namespace=operation_namespace,
                principal_user_id=principal,
                idempotency_key=key,
                request_digest=digest,
                result_payload=snapshot,
                organization_id=provisioned.organization.id,
                business_id=provisioned.business.id,
            )
            db.add(receipt)
            await db.flush()
            _maybe_fail("idempotency_receipt")
        except IntegrityError:
            # Unique key race despite advisory lock — fall through to reload.
            provisioned = None
            receipt = None

    if receipt is None or provisioned is None:
        raced = await db.scalar(
            select(ProvisioningReceipt).where(
                ProvisioningReceipt.operation_namespace == operation_namespace,
                ProvisioningReceipt.principal_user_id == principal,
                ProvisioningReceipt.idempotency_key == key,
            )
        )
        if raced is None:
            fail("provisioning_concurrency_conflict", 409)
        if raced.request_digest != digest:
            fail("provisioning_idempotency_conflict", 409)
        provisioned = await _load_provisioned_from_receipt(db, raced)
        return IdempotentProvisionResult(
            provisioned=provisioned, receipt=raced, replayed=True
        )

    return IdempotentProvisionResult(
        provisioned=provisioned, receipt=receipt, replayed=False
    )
