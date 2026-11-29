"""Tenant-scoped BusinessMember capability foundation (07I.5A.2).

Independent of Dual Mode workflow_mode / sealed answer_policy and of global
``user_capabilities`` (bilign.platform_admin). Grants never cross tenants.
"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models.business_yansi import BusinessMember, BusinessProfile
from backend.models.production import AuditLog, Organization, User
from backend.services.business_yansi.service import ROLES, fail, uid
from backend.services.business_yansi.video_authority import (
    lock_brand,
    require_locked_actor,
)
from backend.services.yansi.dual_mode_policy import (
    WORKFLOW_CORPORATE,
    DualModePolicyError,
    resolve_authoritative_effective_policy,
)

# Canonical allowlist — business.* namespace (tenant), not bilign.* (platform).
CAP_YANSI_PREPARE = "business.yansi.prepare"
CAP_YANSI_REVIEW = "business.yansi.review"
CAP_YANSI_APPROVE = "business.yansi.approve"
CAP_YANSI_PUBLISH = "business.yansi.publish"
CAP_CAPABILITY_MANAGE = "business.capability.manage"

KNOWN_TENANT_CAPABILITIES: frozenset[str] = frozenset(
    {
        CAP_YANSI_PREPARE,
        CAP_YANSI_REVIEW,
        CAP_YANSI_APPROVE,
        CAP_YANSI_PUBLISH,
        CAP_CAPABILITY_MANAGE,
    }
)

# Explicit grants may never escalate into capability management or invent owner.
NON_GRANTABLE_CAPABILITIES: frozenset[str] = frozenset({CAP_CAPABILITY_MANAGE})

ROLE_DEFAULT_CAPABILITIES: dict[str, frozenset[str]] = {
    "owner": frozenset(KNOWN_TENANT_CAPABILITIES),
    "editor": frozenset({CAP_YANSI_PREPARE, CAP_YANSI_REVIEW}),
    "viewer": frozenset(),
}

AUDIT_GRANT = "business.member.capability_grant"
AUDIT_REVOKE = "business.member.capability_revoke"


class TenantCapabilityError(ValueError):
    def __init__(self, code: str, status: int = 403):
        self.code = code
        self.status = status
        super().__init__(code)


def _raise(code: str, status: int = 403) -> None:
    fail(code, status)


def normalize_capability_grants(raw: Any) -> list[str]:
    """Fail-closed parse of explicit grant payload. Empty list is valid.

    Used for client-facing grant payloads and pure policy checks. Persisted DB
    rows must go through ``load_persisted_capability_grants`` so corruption maps
    to ``capability_state_invalid`` instead of client validation codes.
    """
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise TenantCapabilityError("capability_grants_invalid", 422)
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item or "*" in item:
            raise TenantCapabilityError("capability_grants_invalid", 422)
        if item not in KNOWN_TENANT_CAPABILITIES:
            raise TenantCapabilityError("unknown_capability", 422)
        if item in NON_GRANTABLE_CAPABILITIES:
            raise TenantCapabilityError("capability_not_grantable", 422)
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def load_persisted_capability_grants(raw: Any) -> list[str]:
    """Normalize DB-stored grants. Corrupt rows fail closed — never empty/role fallback."""
    try:
        return normalize_capability_grants(raw)
    except TenantCapabilityError:
        # Distinct from client payload validation (422 unknown_capability / …).
        raise TenantCapabilityError("capability_state_invalid", 409) from None


def _persisted_grants_or_fail(raw: Any) -> list[str]:
    try:
        return load_persisted_capability_grants(raw)
    except TenantCapabilityError as exc:
        _raise(exc.code, exc.status)
        raise  # pragma: no cover — fail() always raises


def role_default_capabilities(role: str) -> frozenset[str]:
    return ROLE_DEFAULT_CAPABILITIES.get(str(role), frozenset())


def compute_effective_capabilities(
    *,
    role: str,
    capability_grants: Any,
) -> frozenset[str]:
    grants = normalize_capability_grants(capability_grants)
    return frozenset(role_default_capabilities(role) | set(grants))


def workflow_allows_action(
    *,
    workflow_mode: str | None,
    workflow_revision: int | None,
    action: str,
    product_kind: str | None = None,
    product_revision: int | None = None,
) -> tuple[bool, str | None]:
    """Capability never skips product / Dual Mode preconditions.

    This stage does not implement review orchestration — it only encodes that
    having a capability is insufficient to bypass corporate approval gates.
    Product ownership is authoritative when classified.
    """
    try:
        policy = resolve_authoritative_effective_policy(
            product_kind=product_kind,
            product_revision=product_revision,
            workflow_mode=workflow_mode,
            workflow_revision=workflow_revision,
        )
    except DualModePolicyError as exc:
        return False, str(exc.code)

    mode = policy.get("workflowMode")
    # Corporate publish/approve still require future review orchestration.
    if mode == WORKFLOW_CORPORATE and action in {
        "publish_without_approval",
        "bypass_corporate_review",
    }:
        return False, "workflow_gate_required"
    return True, None


def authorize_tenant_action(
    *,
    role: str,
    capability_grants: Any,
    workflow_mode: str | None,
    workflow_revision: int | None,
    required_capability: str,
    action: str,
    verified: bool = False,
    official: bool = False,
    product_kind: str | None = None,
    product_revision: int | None = None,
) -> frozenset[str]:
    """Pure effective-auth decision (no ORM). verified/official are ignored."""
    del verified, official  # never a capability source
    if required_capability not in KNOWN_TENANT_CAPABILITIES:
        raise TenantCapabilityError("unknown_capability", 422)
    effective = compute_effective_capabilities(role=role, capability_grants=capability_grants)
    if required_capability not in effective:
        raise TenantCapabilityError("capability_required", 403)
    ok, reason = workflow_allows_action(
        workflow_mode=workflow_mode,
        workflow_revision=workflow_revision,
        product_kind=product_kind,
        product_revision=product_revision,
        action=action,
    )
    if not ok:
        raise TenantCapabilityError(reason or "workflow_gate_required", 403)
    return effective


async def _fresh_member_projection(
    db: AsyncSession,
    business_id: uuid.UUID,
    user_id: uuid.UUID,
    *,
    for_update: bool = False,
):
    stmt = select(
        BusinessMember.business_id,
        BusinessMember.user_id,
        BusinessMember.role,
        BusinessMember.capability_grants,
        BusinessMember.permission_revision,
    ).where(
        BusinessMember.business_id == business_id,
        BusinessMember.user_id == user_id,
    )
    if for_update:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    else:
        stmt = stmt.execution_options(populate_existing=True)
    return (await db.execute(stmt)).one_or_none()


async def load_effective_capabilities(
    db: AsyncSession,
    business_id,
    user_id,
    *,
    for_update: bool = False,
) -> dict[str, Any]:
    """Fresh DB read of tenant membership → effective capability set."""
    business_key = uid(business_id)
    user_key = uid(user_id)
    with db.no_autoflush:
        business = await db.execute(
            select(
                BusinessProfile.id,
                BusinessProfile.status,
                BusinessProfile.workflow_mode,
                BusinessProfile.workflow_revision,
                BusinessProfile.product_kind,
                BusinessProfile.product_revision,
                BusinessProfile.verified,
                BusinessProfile.official,
            ).where(BusinessProfile.id == business_key)
        )
        brand = business.one_or_none()
        org = (
            await db.execute(
                select(Organization.id, Organization.status).where(Organization.id == business_key)
            )
        ).one_or_none()
        user = (
            await db.execute(
                select(User.id, User.is_active, User.identity_realm).where(User.id == user_key)
            )
        ).one_or_none()
        member = await _fresh_member_projection(
            db, business_key, user_key, for_update=for_update
        )

    if user is None or not bool(user.is_active):
        _raise("business_access_denied", 403)
    if brand is None or org is None or org.status != "active" or brand.status != "active":
        _raise("business_not_found", 404)
    if member is None:
        _raise("business_access_denied", 403)

    from backend.services.business_yansi.product_authorization import (
        assert_actor_realm_for_product,
    )

    actor_realm = getattr(user, "identity_realm", None) or "platform"
    assert_actor_realm_for_product(
        product_kind=brand.product_kind, actor_realm=actor_realm
    )

    grants = _persisted_grants_or_fail(member.capability_grants)
    effective = frozenset(role_default_capabilities(member.role) | set(grants))
    return {
        "businessId": str(brand.id),
        "userId": str(user.id),
        "role": str(member.role),
        "capabilityGrants": list(grants),
        "permissionRevision": int(member.permission_revision),
        "effectiveCapabilities": sorted(effective),
        "workflowMode": brand.workflow_mode,
        "workflowRevision": brand.workflow_revision,
        "productKind": brand.product_kind,
        "productRevision": brand.product_revision,
        # Surface flags only for callers that must ignore them as auth sources.
        "verified": bool(brand.verified),
        "official": bool(brand.official),
    }


async def require_tenant_capability(
    db: AsyncSession,
    business_id,
    user_id,
    required_capability: str,
    *,
    action: str = "default",
) -> dict[str, Any]:
    """Fresh authorization check for a protected tenant action."""
    snap = await load_effective_capabilities(db, business_id, user_id)
    try:
        authorize_tenant_action(
            role=snap["role"],
            capability_grants=snap["capabilityGrants"],
            workflow_mode=snap["workflowMode"],
            workflow_revision=snap["workflowRevision"],
            product_kind=snap.get("productKind"),
            product_revision=snap.get("productRevision"),
            required_capability=required_capability,
            action=action,
            verified=snap["verified"],
            official=snap["official"],
        )
    except TenantCapabilityError as exc:
        _raise(exc.code, exc.status)
    return snap


def _audit_context(
    *,
    actor_id: uuid.UUID,
    business_id: uuid.UUID,
    target_user_id: uuid.UUID,
    capability: str,
    action: str,
    previous_revision: int,
    new_revision: int,
) -> dict[str, Any]:
    return {
        "actorId": str(actor_id),
        "businessId": str(business_id),
        "targetMemberId": str(target_user_id),
        "capability": capability,
        "action": action,
        "previousPermissionRevision": previous_revision,
        "newPermissionRevision": new_revision,
    }


async def _append_capability_audit(
    db: AsyncSession,
    *,
    actor_id: uuid.UUID,
    business_id: uuid.UUID,
    context: dict[str, Any],
    action: str,
) -> None:
    """Same-transaction audit insert. Failure aborts the mutation commit."""
    await db.execute(
        insert(AuditLog).values(
            id=uuid.uuid4(),
            org_id=business_id,
            user_id=actor_id,
            action=action,
            context=context,
            endpoint=None,
            method=None,
        )
    )


async def read_member_capabilities(
    db: AsyncSession,
    business_id,
    actor_id,
    target_user_id,
) -> dict[str, Any]:
    """Owner may read any member; members may read their own effective set."""
    actor_key = uid(actor_id)
    target_key = uid(target_user_id)
    actor_snap = await load_effective_capabilities(db, business_id, actor_key)
    if actor_key != target_key and actor_snap["role"] != "owner":
        _raise("business_access_denied", 403)
    if actor_key == target_key:
        return {
            "businessId": actor_snap["businessId"],
            "userId": actor_snap["userId"],
            "role": actor_snap["role"],
            "capabilityGrants": actor_snap["capabilityGrants"],
            "permissionRevision": actor_snap["permissionRevision"],
            "effectiveCapabilities": actor_snap["effectiveCapabilities"],
        }
    return await load_effective_capabilities(db, business_id, target_key)


async def grant_member_capability(
    db: AsyncSession,
    business_id,
    actor_id,
    target_user_id,
    capability: str,
    *,
    expected_permission_revision: int,
) -> dict[str, Any]:
    return await _mutate_explicit_grant(
        db,
        business_id=business_id,
        actor_id=actor_id,
        target_user_id=target_user_id,
        capability=capability,
        expected_permission_revision=expected_permission_revision,
        op="grant",
    )


async def revoke_member_capability(
    db: AsyncSession,
    business_id,
    actor_id,
    target_user_id,
    capability: str,
    *,
    expected_permission_revision: int,
) -> dict[str, Any]:
    return await _mutate_explicit_grant(
        db,
        business_id=business_id,
        actor_id=actor_id,
        target_user_id=target_user_id,
        capability=capability,
        expected_permission_revision=expected_permission_revision,
        op="revoke",
    )


async def _mutate_explicit_grant(
    db: AsyncSession,
    *,
    business_id,
    actor_id,
    target_user_id,
    capability: str,
    expected_permission_revision: int,
    op: str,
) -> dict[str, Any]:
    if not isinstance(expected_permission_revision, int) or isinstance(
        expected_permission_revision, bool
    ):
        _raise("permission_revision_invalid", 422)
    if expected_permission_revision < 1:
        _raise("permission_revision_invalid", 422)
    if not isinstance(capability, str) or "*" in capability:
        _raise("capability_grants_invalid", 422)
    if capability not in KNOWN_TENANT_CAPABILITIES:
        _raise("unknown_capability", 422)
    if capability in NON_GRANTABLE_CAPABILITIES:
        _raise("capability_not_grantable", 422)

    business_key = uid(business_id)
    actor_key = uid(actor_id)
    target_key = uid(target_user_id)
    if actor_key == target_key:
        _raise("cannot_modify_own_capability", 403)

    # Preliminary owner gate (same pattern as assign_member_role).
    from backend.services.business_yansi.service import access

    await access(db, business_key, actor_key, "owner")
    business = await lock_brand(db, business_key)
    await require_locked_actor(
        db, business_key, actor_key, "owner", extra_user_ids=(target_key,)
    )

    with db.no_autoflush:
        target_user = (
            await db.execute(
                select(User.id, User.is_active).where(User.id == target_key)
            )
        ).one_or_none()
        actor_member = await _fresh_member_projection(
            db, business.id, actor_key, for_update=True
        )
        target_member = await _fresh_member_projection(
            db, business.id, target_key, for_update=True
        )

    if target_user is None or not bool(target_user.is_active):
        _raise("invalid_member", 422)
    if actor_member is None or actor_member.role != "owner":
        _raise("business_access_denied", 403)
    # Actor persisted grants must be valid before any mutation (no role-default fallback).
    actor_grants = _persisted_grants_or_fail(actor_member.capability_grants)
    if CAP_CAPABILITY_MANAGE not in frozenset(
        role_default_capabilities(actor_member.role) | set(actor_grants)
    ):
        _raise("capability_required", 403)
    if target_member is None:
        _raise("invalid_member", 422)
    # Cross-tenant membership ids cannot be used (PK is tenant-scoped).
    if target_member.business_id != business.id:
        _raise("cross_tenant_denied", 403)

    business_uuid = business.id
    current_revision = int(target_member.permission_revision)
    if current_revision != expected_permission_revision:
        _raise("revision_conflict", 409)

    # Target corruption: refuse mutation / silent repair.
    grants = _persisted_grants_or_fail(target_member.capability_grants)
    changed = False
    if op == "grant":
        if capability not in grants:
            grants = [*grants, capability]
            changed = True
    elif op == "revoke":
        if capability in grants:
            grants = [g for g in grants if g != capability]
            changed = True
    else:
        _raise("invalid_capability_mutation", 422)

    new_revision = current_revision
    if changed:
        new_revision = current_revision + 1
        row = await db.get(BusinessMember, (business_uuid, target_key))
        if row is None:
            _raise("invalid_member", 422)
        row.capability_grants = list(grants)
        row.permission_revision = new_revision
        await _append_capability_audit(
            db,
            actor_id=actor_key,
            business_id=business_uuid,
            action=AUDIT_GRANT if op == "grant" else AUDIT_REVOKE,
            context=_audit_context(
                actor_id=actor_key,
                business_id=business_uuid,
                target_user_id=target_key,
                capability=capability,
                action=op,
                previous_revision=current_revision,
                new_revision=new_revision,
            ),
        )
        await db.commit()
    else:
        # Deterministic no-op: release FOR UPDATE locks without revision bump/audit.
        await db.rollback()

    snap = await load_effective_capabilities(db, business_uuid, target_key)
    return {
        "changed": changed,
        "businessId": snap["businessId"],
        "userId": snap["userId"],
        "role": snap["role"],
        "capability": capability,
        "action": op,
        "capabilityGrants": snap["capabilityGrants"],
        "permissionRevision": snap["permissionRevision"],
        "effectiveCapabilities": snap["effectiveCapabilities"],
        "previousPermissionRevision": current_revision,
        "newPermissionRevision": snap["permissionRevision"],
    }
