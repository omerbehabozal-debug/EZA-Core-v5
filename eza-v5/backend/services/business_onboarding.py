"""Business brand onboarding adapter (07I.5A.4-B-R Shared Brand Admission).

Instant self-approved brand creation is superseded. Platform principals submit
the shared BusinessBrandApplication lifecycle; admin approval + atomic
provisioning create the Business workspace. Brand verification remains a
separate authority step and is never granted by application submit/approve.

Public activation remains off (BUSINESS_PUBLIC_ONBOARDING_ENABLED=False).
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.identity_realm import REALM_PLATFORM
from backend.models.business_yansi import BusinessBrandApplication as Application
from backend.models.business_yansi import BusinessProfile
from backend.models.production import User
from backend.services.business_yansi import applications as apps
from backend.services.business_yansi.brand_publication_eligibility import (
    publication_eligibility_snapshot,
)
from backend.services.business_yansi.product_authorization import PRODUCT_BUSINESS
from backend.services.business_yansi.service import actor, fail, uid

from backend.services.business_activation import (
    ActivationConfigurationError,
    business_public_onboarding_enabled,
)

# Documented admission — same standards as Corporate; product_kind from realm.
BUSINESS_ADMISSION_MODE = "controlled_admission"


def __getattr__(name: str):
    if name == "BUSINESS_PUBLIC_ONBOARDING_ENABLED":
        return business_public_onboarding_enabled()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def assert_business_onboarding_enabled(*, allow_fixture: bool = False) -> None:
    try:
        enabled = business_public_onboarding_enabled()
    except ActivationConfigurationError:
        fail("invalid_activation_configuration", 503)
    if enabled or allow_fixture:
        return
    fail("business_onboarding_disabled", 403)


async def count_owned_business_brands(db: AsyncSession, owner_user_id) -> int:
    """Owned classified Business brands — future subscription/quota integration point."""
    return int(
        await db.scalar(
            select(func.count())
            .select_from(BusinessProfile)
            .where(
                BusinessProfile.owner_id == uid(owner_user_id),
                BusinessProfile.product_kind == PRODUCT_BUSINESS,
            )
        )
        or 0
    )


async def assert_brand_creation_entitlement(db: AsyncSession, owner_user_id) -> dict[str, Any]:
    """Document future brand-count / subscription policy without inventing a limit."""
    count = await count_owned_business_brands(db, owner_user_id)
    return {
        "ownedBusinessBrandCount": count,
        "limitEnforced": False,
        "policyIntegrationPoint": "business_onboarding.assert_brand_creation_entitlement",
        "note": "Future subscription tiers may bound ownedBusinessBrandCount; none applied now.",
    }


def application_dto(row: Application, *, product_kind_intent: str = PRODUCT_BUSINESS) -> dict[str, Any]:
    return {
        "applicationId": str(row.id),
        "status": row.status,
        "brandName": row.brand_name,
        "contactName": row.contact_name,
        "corporateEmail": row.corporate_email,
        "website": row.website,
        "companyInfo": row.company_info or "",
        "businessId": str(row.business_id) if row.business_id else None,
        "reviewerNote": row.reviewer_note or "",
        "productKindIntent": product_kind_intent,
        "admissionMode": BUSINESS_ADMISSION_MODE,
        "verifiedGranted": False,
        "officialGranted": False,
        "lifecycle": "shared_BusinessBrandApplication",
    }


def brand_workspace_dto(*, business: BusinessProfile, entitlement: dict[str, Any]) -> dict[str, Any]:
    eligibility = publication_eligibility_snapshot(business)
    return {
        "businessId": str(business.id),
        "organizationId": str(business.id),
        "slug": business.slug,
        "name": business.name,
        "description": business.description or "",
        "logoUrl": business.logo_url,
        "productKind": business.product_kind,
        "productRevision": business.product_revision,
        "workflowMode": business.workflow_mode,
        "verified": bool(business.verified),
        "official": bool(business.official),
        "publicationWorkflow": "direct",
        "answerPolicyMode": "flexible_grounded",
        "mayPublishPublicBrandYansi": eligibility["mayPublishPublicBrandYansi"],
        "entitlement": entitlement,
    }


async def submit_business_brand_application(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    brand_name: str,
    contact_name: str | None = None,
    corporate_email: str | None = None,
    website: str | None = None,
    company_info: str = "",
    description: str = "",
    logo_url: str | None = None,
    allow_fixture: bool = False,
) -> dict[str, Any]:
    """Platform principal submits shared brand admission application.

    Does not provision a tenant, set verified, or set official.
    Idempotency is the existing open-application uniqueness guard (not self-approve).
    """
    assert_business_onboarding_enabled(allow_fixture=allow_fixture)
    user = await actor(db, claims)
    realm = getattr(user, "identity_realm", None) or REALM_PLATFORM
    if realm != REALM_PLATFORM:
        fail("business_onboarding_requires_platform_realm", 403)

    name = (brand_name or "").strip()
    if not name:
        fail("invalid_brand_name", 422)

    contact = (contact_name or "").strip() or (user.public_display_name or "").strip() or name
    email = (corporate_email or "").strip().lower() or (user.email or "").strip().lower()
    # description / logoUrl retained for adapter compatibility; map into companyInfo / website.
    company = (company_info or description or "").strip()
    site = (website or logo_url or "").strip() or None
    if site and not site.lower().startswith(("http://", "https://")):
        # logoUrl may be a non-URL path; omit rather than fail website validation.
        site = None

    entitlement = await assert_brand_creation_entitlement(db, user.id)
    row = await apps.create_application(
        db,
        user.id,
        {
            "brandName": name,
            "contactName": contact,
            "corporateEmail": email,
            "website": site,
            "companyInfo": company,
        },
    )
    return {
        **application_dto(row),
        "entitlement": entitlement,
        "provisioned": False,
        "replayed": False,
        "nextStep": "await_admin_review",
    }


# Backward-compatible name used by router / prior tests — now application submit.
async def create_business_brand(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    brand_name: str,
    idempotency_key: str = "",
    description: str = "",
    logo_url: str | None = None,
    contact_name: str | None = None,
    corporate_email: str | None = None,
    website: str | None = None,
    company_info: str = "",
    allow_fixture: bool = False,
    commit: bool = True,
) -> dict[str, Any]:
    """Adapted contract: submit shared application (no immediate provision).

    ``idempotency_key`` is accepted for wire compatibility but unused — open
    application uniqueness is the admission idempotency mechanism. ``commit``
    is owned by ``apps.create_application``.
    """
    del idempotency_key, commit  # application layer owns persistence semantics
    return await submit_business_brand_application(
        db,
        claims,
        brand_name=brand_name,
        contact_name=contact_name,
        corporate_email=corporate_email,
        website=website,
        company_info=company_info or description,
        description=description,
        logo_url=logo_url,
        allow_fixture=allow_fixture,
    )


async def list_business_applications(db: AsyncSession, claims: dict[str, Any]) -> list[dict[str, Any]]:
    user = await actor(db, claims)
    realm = getattr(user, "identity_realm", None) or REALM_PLATFORM
    if realm != REALM_PLATFORM:
        fail("business_onboarding_requires_platform_realm", 403)
    rows = await apps.list_mine(db, user.id)
    return [application_dto(row) for row in rows]


async def list_business_workspaces(db: AsyncSession, claims: dict[str, Any]) -> list[dict[str, Any]]:
    """Approved Business tenants owned by the platform principal (profile switch surface)."""
    user = await actor(db, claims)
    realm = getattr(user, "identity_realm", None) or REALM_PLATFORM
    if realm != REALM_PLATFORM:
        fail("business_onboarding_requires_platform_realm", 403)
    entitlement = await assert_brand_creation_entitlement(db, user.id)
    rows = list(
        (
            await db.scalars(
                select(BusinessProfile).where(
                    BusinessProfile.owner_id == user.id,
                    BusinessProfile.product_kind == PRODUCT_BUSINESS,
                    BusinessProfile.status == "active",
                )
            )
        ).all()
    )
    return [brand_workspace_dto(business=row, entitlement=entitlement) for row in rows]
