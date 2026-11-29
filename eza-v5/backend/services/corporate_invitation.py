"""Corporate employee invitation preparation (07I.5A.4-B6).

Reuses production_invitation + OrganizationUser + BusinessMember.
Does not introduce a parallel employee database.
Full invitation UI remains a subsequent task — this module exposes contracts.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.identity_realm import REALM_CORPORATE
from backend.models.business_yansi import BusinessMember, BusinessProfile
from backend.models.production import OrganizationUser, User
from backend.services.business_yansi.product_authorization import PRODUCT_CORPORATE
from backend.services.business_yansi.service import fail, uid
from backend.services.production_invitation import create_invitation, validate_invitation_token
from backend.services.production_org import check_user_organization_membership


async def assert_corporate_tenant(db: AsyncSession, organization_id) -> BusinessProfile:
    business = await db.get(BusinessProfile, uid(organization_id))
    if (
        business is None
        or business.status != "active"
        or business.product_kind != PRODUCT_CORPORATE
    ):
        fail("corporate_tenant_required", 404)
    return business


async def prepare_corporate_employee_invite(
    db: AsyncSession,
    *,
    actor_user_id,
    organization_id: str,
    email: str,
    role: str = "user",
) -> dict[str, Any]:
    """Service contract for future Corporate employee invitations.

    Requirements encoded here:
    - Actor must be Corporate realm + active OrganizationUser of the tenant
    - Tenant must be product_kind=corporate
    - Invitation row reuse (no User/BusinessMember created yet)
    - Existing credentials must not be overwritten on later acceptance
    """
    actor = await db.get(User, uid(actor_user_id))
    if actor is None or not actor.is_active:
        fail("inactive_account", 401)
    if (getattr(actor, "identity_realm", None) or "") != REALM_CORPORATE:
        fail("corporate_invite_requires_corporate_realm", 403)
    business = await assert_corporate_tenant(db, organization_id)
    if not await check_user_organization_membership(
        db, str(actor.id), str(business.id)
    ):
        fail("organization_membership_required", 403)
    if role not in {"user", "org_admin", "ops"}:
        fail("invalid_invitation_role", 422)

    invitation = await create_invitation(
        db,
        email=email,
        organization_id=str(business.id),
        role=role,
        invited_by_user_id=str(actor.id),
    )
    return {
        "invitationId": str(invitation.id),
        "email": invitation.email,
        "organizationId": str(business.id),
        "role": invitation.role,
        "token": invitation.token,
        "status": invitation.status,
        "capabilityEngine": "business.yansi.* via BusinessMember after acceptance",
        "membershipTargets": ["OrganizationUser", "BusinessMember"],
        "preserveExistingCredentials": True,
        "uiStatus": "not_implemented",
    }


async def corporate_invite_acceptance_precheck(
    db: AsyncSession,
    *,
    token: str,
    accepting_user_id,
) -> dict[str, Any]:
    """Validate invitation + Corporate realm before membership writes."""
    ok, err, invitation = await validate_invitation_token(db, token)
    if not ok or invitation is None:
        fail("invalid_invitation_token", 400)
    user = await db.get(User, uid(accepting_user_id))
    if user is None or not user.is_active:
        fail("inactive_account", 401)
    if (getattr(user, "identity_realm", None) or "") != REALM_CORPORATE:
        fail("corporate_invite_requires_corporate_realm", 403)
    await assert_corporate_tenant(db, invitation.organization_id)
    existing_ou = await db.scalar(
        select(OrganizationUser).where(
            OrganizationUser.org_id == invitation.organization_id,
            OrganizationUser.user_id == user.id,
        )
    )
    existing_bm = await db.get(
        BusinessMember, (invitation.organization_id, user.id)
    )
    return {
        "invitationId": str(invitation.id),
        "organizationId": str(invitation.organization_id),
        "alreadyOrganizationUser": existing_ou is not None,
        "alreadyBusinessMember": existing_bm is not None,
        "nextStep": "accept_invitation + ensure BusinessMember under product auth",
    }
