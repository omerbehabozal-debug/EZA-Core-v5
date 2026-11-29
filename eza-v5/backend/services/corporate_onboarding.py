"""Independent Corporate onboarding adapters (07I.5A.4-B3).

Corporate realm principal → controlled admission application → atomic
product_kind=corporate provisioning on admin approval.

Public registration/login remain disabled (CORPORATE_PUBLIC_AUTH_ENABLED=False).
Provisional workflow: controlled admission (not automatic self-service approval).
Future self-service can flip admission mode without redesigning provisioning.
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.identity_realm import (
    CORPORATE_PUBLIC_AUTH_ENABLED,
    REALM_CORPORATE,
    REALM_PLATFORM,
)
from backend.auth.password_policy import validate_new_password
from backend.models.business_yansi import BusinessBrandApplication as Application
from backend.models.business_yansi import BusinessProfile
from backend.models.production import User
from backend.services import auth_sessions as sessions
from backend.services import identity_lookup
from backend.services import production_auth as auth
from backend.services.business_yansi import applications as apps
from backend.services.business_yansi.product_authorization import PRODUCT_CORPORATE
from backend.services.business_yansi.service import fail, uid
from backend.services.tenant_provisioning import NS_CORPORATE_TENANT_PROVISION

# Documented admission modes — only controlled_admission is active in this phase.
CORPORATE_ADMISSION_MODE = "controlled_admission"  # future: "self_service"
CORPORATE_SELF_SERVICE_ADMISSION_ENABLED = False


def assert_corporate_public_auth_enabled(*, allow_fixture: bool = False) -> None:
    if CORPORATE_PUBLIC_AUTH_ENABLED or allow_fixture:
        return
    fail("corporate_auth_disabled", 403)


def corporate_principal_dto(user: User, *, session_id: str | None = None) -> dict[str, Any]:
    return {
        "userId": str(user.id),
        "email": user.email,
        "identityRealm": getattr(user, "identity_realm", None) or REALM_CORPORATE,
        "role": user.role,
        "isActive": bool(user.is_active),
        "sessionId": session_id,
        "mirrorPlan": None,  # Corporate must not inherit personal subscription surface
        "admissionMode": CORPORATE_ADMISSION_MODE,
        "selfServiceAdmissionEnabled": CORPORATE_SELF_SERVICE_ADMISSION_ENABLED,
    }


def corporate_workspace_dto(business: BusinessProfile) -> dict[str, Any]:
    return {
        "businessId": str(business.id),
        "organizationId": str(business.id),
        "slug": business.slug,
        "name": business.name,
        "description": business.description or "",
        "productKind": business.product_kind,
        "productRevision": business.product_revision,
        "workflowMode": business.workflow_mode,
        "publicationWorkflow": "reviewed",
        "answerPolicyMode": "strict_grounded",
        "verified": bool(business.verified),
        "official": bool(business.official),
    }


async def register_corporate_principal(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    allow_fixture: bool = False,
) -> dict[str, Any]:
    """Create Corporate realm identity + AuthSession. No personal profile side effects."""
    assert_corporate_public_auth_enabled(allow_fixture=allow_fixture)
    validate_new_password(password)

    # Global UNIQUE still blocks same-email dual-realm until B1 readiness lifts it.
    if await identity_lookup.email_taken_globally(db, email):
        fail("email_already_registered", 409)
    if await identity_lookup.email_taken_in_realm(
        db, email, identity_realm=REALM_CORPORATE
    ):
        fail("email_already_registered", 409)

    user = await auth.create_user(
        db,
        email=email,
        password=password,
        role="user",
        identity_realm=REALM_CORPORATE,
        commit=False,
    )
    # Explicitly clear personal entitlement surfaces.
    user.mirror_plan = "free"
    user.public_display_name = None
    session = await sessions.create_auth_session(
        db, user_id=user.id, identity_realm=REALM_CORPORATE, commit=False
    )
    await db.commit()
    await db.refresh(user)
    await db.refresh(session)
    token = auth.create_access_token_for_realm(
        user, realm=REALM_CORPORATE, session_id=str(session.id)
    )
    return {
        "accessToken": token,
        "tokenType": "bearer",
        "principal": corporate_principal_dto(user, session_id=str(session.id)),
        "sessionTransport": "bearer_fixture_only",  # cookie transport preferred at activation
    }


async def login_corporate_principal(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    allow_fixture: bool = False,
) -> dict[str, Any]:
    assert_corporate_public_auth_enabled(allow_fixture=allow_fixture)
    user = await auth.authenticate_user(
        db, email, password, identity_realm=REALM_CORPORATE
    )
    if user is None:
        raise HTTPException(401, detail={"code": "invalid_credentials"})
    session = await sessions.create_auth_session(
        db, user_id=user.id, identity_realm=REALM_CORPORATE, commit=True
    )
    token = auth.create_access_token_for_realm(
        user, realm=REALM_CORPORATE, session_id=str(session.id)
    )
    return {
        "accessToken": token,
        "tokenType": "bearer",
        "principal": corporate_principal_dto(user, session_id=str(session.id)),
        "sessionTransport": "bearer_fixture_only",
    }


async def logout_corporate_principal(
    db: AsyncSession,
    *,
    user_id,
    session_id,
) -> dict[str, Any]:
    revoked = await sessions.revoke_auth_session(db, session_id, user_id=user_id)
    return {"ok": True, "revoked": bool(revoked)}


async def current_corporate_principal(db: AsyncSession, claims: dict[str, Any]) -> dict[str, Any]:
    user = await db.get(User, uid(claims.get("user_id") or claims.get("sub")))
    if user is None or not user.is_active:
        fail("inactive_account", 401)
    if (getattr(user, "identity_realm", None) or "") != REALM_CORPORATE:
        fail("realm_mismatch", 401)
    return corporate_principal_dto(user, session_id=claims.get("sid"))


async def submit_corporate_application(
    db: AsyncSession,
    claims: dict[str, Any],
    data: dict[str, Any],
) -> Application:
    """Reuse BusinessBrandApplication intake; applicant must be Corporate realm.

    Controlled admission: status starts as received; no auto-approve.
    Email ownership verification ≠ legal organization verification.
    """
    user = await db.get(User, uid(claims.get("user_id") or claims.get("sub")))
    if user is None or not user.is_active:
        fail("inactive_account", 401)
    if (getattr(user, "identity_realm", None) or "") != REALM_CORPORATE:
        fail("corporate_application_requires_corporate_realm", 403)
    # Reuse existing validation + audit + concurrency guards.
    return await apps.create_application(db, user.id, data)


async def list_corporate_applications(db: AsyncSession, claims: dict[str, Any]):
    user = await db.get(User, uid(claims.get("user_id") or claims.get("sub")))
    if user is None or (getattr(user, "identity_realm", None) or "") != REALM_CORPORATE:
        fail("corporate_application_requires_corporate_realm", 403)
    return await apps.list_mine(db, user.id)


async def list_corporate_workspaces(db: AsyncSession, claims: dict[str, Any]) -> list[dict[str, Any]]:
    """Approved Corporate tenants owned by the principal."""
    user_id = uid(claims.get("user_id") or claims.get("sub"))
    rows = list(
        (
            await db.scalars(
                select(BusinessProfile).where(
                    BusinessProfile.owner_id == user_id,
                    BusinessProfile.product_kind == PRODUCT_CORPORATE,
                    BusinessProfile.status == "active",
                )
            )
        ).all()
    )
    return [corporate_workspace_dto(row) for row in rows]


def future_self_service_admission_hook() -> dict[str, Any]:
    """Where self-service admission can plug in without redesigning provisioning."""
    return {
        "admissionMode": CORPORATE_ADMISSION_MODE,
        "selfServiceEnabled": CORPORATE_SELF_SERVICE_ADMISSION_ENABLED,
        "provisioningEntry": "tenant_provisioning.provision_brand_tenant_idempotent",
        "operationNamespace": NS_CORPORATE_TENANT_PROVISION,
        "productKind": PRODUCT_CORPORATE,
        "note": (
            "Flip CORPORATE_SELF_SERVICE_ADMISSION_ENABLED and call shared "
            "provisioning after email ownership checks — do not bypass review "
            "integrity or product_kind=corporate derivation."
        ),
    }
