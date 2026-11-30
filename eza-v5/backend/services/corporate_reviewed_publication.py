"""Corporate reviewed publication adapter (07I.5D).

Prepare → Review → Approve → Publish for product_kind=corporate tenants.
Reuses ConversationDraftV2 state machine, tenant capabilities, brand eligibility,
and publish_approved_conversation_v2. Does not invent parallel workflows.

Business creator confirmation never satisfies Corporate editorial approval.
Official=True is not required. Activation stays False (fixture override only).
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from backend.auth.identity_realm import (
    CORPORATE_PUBLIC_AUTH_ENABLED,
    REALM_CORPORATE,
    REALM_PLATFORM,
)
from backend.models.business_yansi import BusinessProfile
from backend.models.production import ProvisioningReceipt
from backend.models.yansi_v2_conversation_draft import YansiV2ConversationDraft
from backend.services.business_direct_publication import (
    BUSINESS_DIRECT_PUBLICATION_ENABLED,
    CONFIRMATION_KIND_CORPORATE_EDITORIAL,
    CREATOR_DIRECT_CONFIRMATION,
    confirmation_kind_of,
    confirmation_semantics,
)

# Re-export for adapters / tests.
__all_confirmation__ = (
    CONFIRMATION_KIND_CORPORATE_EDITORIAL,
    CREATOR_DIRECT_CONFIRMATION,
)
from backend.services.business_yansi.brand_publication_eligibility import (
    PUBLIC_PUBLISH_REQUIRES_VERIFIED,
    publication_eligibility_snapshot,
    public_publish_block_reason,
)
from backend.services.business_yansi.product_authorization import (
    PRODUCT_BUSINESS,
    PRODUCT_CORPORATE,
    authorize_product_access,
)
from backend.services.business_yansi.service import actor, fail, uid
from backend.services.business_yansi.tenant_capabilities import (
    CAP_YANSI_APPROVE,
    CAP_YANSI_PREPARE,
    CAP_YANSI_PUBLISH,
    CAP_YANSI_REVIEW,
    require_tenant_capability,
)
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.tenant_provisioning import validate_idempotency_key
from backend.services.yansi import conversation_draft_v2 as drafts
from backend.services.yansi.draft_policy_binding import stale_binding_same_product
from backend.services.yansi.dual_mode_policy import FLEXIBLE_LIVE_ANSWERS_ENABLED
from backend.services.yansi.publish_conversation_v2 import (
    ConversationPublishV2Error,
    publish_approved_conversation_v2,
)

# Activation isolation — Corporate reviewed publish stays closed until a later sprint.
CORPORATE_REVIEWED_PUBLICATION_ENABLED = False

NS_CORPORATE_REVIEWED_PUBLISH = "corporate.reviewed.publish"

POLICY_STRICT = {
    "schemaVersion": "business-answer-policy-v1",
    "mode": "strict_grounded",
}


class CorporateReviewedPublishError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def assert_corporate_reviewed_publication_enabled(*, allow_fixture: bool = False) -> None:
    if CORPORATE_REVIEWED_PUBLICATION_ENABLED or allow_fixture:
        return
    fail("corporate_reviewed_publication_disabled", 403)


def activation_isolation_snapshot() -> dict[str, Any]:
    return {
        "CORPORATE_REVIEWED_PUBLICATION_ENABLED": CORPORATE_REVIEWED_PUBLICATION_ENABLED,
        "CORPORATE_PUBLIC_AUTH_ENABLED": CORPORATE_PUBLIC_AUTH_ENABLED,
        "BUSINESS_DIRECT_PUBLICATION_ENABLED": BUSINESS_DIRECT_PUBLICATION_ENABLED,
        "FLEXIBLE_LIVE_ANSWERS_ENABLED": FLEXIBLE_LIVE_ANSWERS_ENABLED,
        "V21_WRITER_ACTIVATION_ENABLED": bool(
            getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False)
        ),
        "PUBLIC_PUBLISH_REQUIRES_VERIFIED": PUBLIC_PUBLISH_REQUIRES_VERIFIED,
    }


def verification_lifecycle_notes() -> dict[str, Any]:
    return {
        "authority": "shared brand verification (video_authority / brand eligibility)",
        "revokeVerified": {
            "blocksNewPublicPublishes": True,
            "rewritesSealedPublications": False,
            "autoUnpublish": False,
            "liveAnswers": (
                "Previously sealed publications keep hashes; live answers still require "
                "a loadable verified publication context. No automatic unpublish without "
                "explicit product approval."
            ),
        },
        "advancedDocumentVerification": "deferred_until_beta",
    }


def bind_corporate_editorial_approval(draft: YansiV2ConversationDraft) -> None:
    """Structurally mark Corporate editorial approval on the policy snapshot."""
    snap = dict(draft.effective_policy_snapshot) if isinstance(draft.effective_policy_snapshot, dict) else {}
    snap["confirmationKind"] = CONFIRMATION_KIND_CORPORATE_EDITORIAL
    snap["confirmationWorkflow"] = "reviewed"
    snap["corporateEditorialApproval"] = True
    snap["creatorDirectConfirmation"] = False
    draft.effective_policy_snapshot = snap
    flag_modified(draft, "effective_policy_snapshot")


def assert_corporate_editorial_approval(draft: YansiV2ConversationDraft) -> None:
    sem = confirmation_semantics(draft)
    if sem["confirmationKind"] == CREATOR_DIRECT_CONFIRMATION:
        fail("creator_confirmation_is_not_corporate_editorial", 409)
    if not sem["satisfiesCorporateEditorialApproval"]:
        fail("corporate_editorial_approval_required", 409)
    drafts.assert_draft_approval_current(draft)


def reviewed_publish_request_digest(
    *,
    business_id,
    draft_id: str,
    content_digest: str,
    approved_revision: int,
    confirmation_kind: str,
) -> str:
    payload = {
        "businessId": str(uid(business_id)).lower(),
        "draftId": str(draft_id).lower(),
        "contentDigest": content_digest,
        "approvedRevision": int(approved_revision),
        "confirmationKind": confirmation_kind,
        "publicationPath": "corporate_reviewed",
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


async def _load_receipt(
    db: AsyncSession, *, principal_user_id, idempotency_key: str
) -> ProvisioningReceipt | None:
    return await db.scalar(
        select(ProvisioningReceipt).where(
            ProvisioningReceipt.operation_namespace == NS_CORPORATE_REVIEWED_PUBLISH,
            ProvisioningReceipt.principal_user_id == uid(principal_user_id),
            ProvisioningReceipt.idempotency_key == idempotency_key,
        )
    )


async def assert_corporate_reviewed_publish_eligibility(
    db: AsyncSession,
    *,
    business_id,
    actor_user_id,
) -> dict[str, Any]:
    """Corporate reviewed-publish gates (editorial approval required separately)."""
    ctx = await authorize_product_access(db, business_id, actor_user_id, "owner")
    if ctx.product_kind != PRODUCT_CORPORATE:
        fail("corporate_reviewed_requires_corporate_product", 403)
    if ctx.product_kind == PRODUCT_BUSINESS:
        fail("corporate_reviewed_requires_corporate_product", 403)
    if ctx.actor_realm != REALM_CORPORATE:
        fail("corporate_product_requires_corporate_realm", 403)
    if ctx.business_status != "active" or ctx.org_status != "active":
        fail("business_not_found", 404)

    policy = ctx.effective_policy or {}
    if policy.get("publicationWorkflow") != "reviewed":
        fail("corporate_reviewed_workflow_required", 409)
    if (policy.get("answerPolicy") or {}).get("mode") != "strict_grounded":
        fail("corporate_strict_policy_required", 409)

    # Capability alone never skips Corporate review — use publish_with_approval.
    await require_tenant_capability(
        db,
        business_id,
        actor_user_id,
        CAP_YANSI_PUBLISH,
        action="publish_with_approval",
    )

    brand = await db.get(BusinessProfile, uid(business_id))
    blocked = public_publish_block_reason(brand)
    if blocked is not None:
        fail(blocked, 409 if blocked != "business_not_found" else 404)

    return {
        "productAccess": {
            "productKind": ctx.product_kind,
            "productRevision": ctx.product_revision,
            "actorRealm": ctx.actor_realm,
            "actorRole": ctx.actor_role,
            "verified": ctx.verified,
            "official": ctx.official,
        },
        "effectivePolicy": policy,
        "eligibility": publication_eligibility_snapshot(brand),
        "confirmationKind": CONFIRMATION_KIND_CORPORATE_EDITORIAL,
        "requiresOfficial": False,
        "requiresApprovedAdmission": True,
        "requiresVerified": True,
        "requiresCorporateEditorialApproval": True,
    }


def _assert_draft_policy_binding(draft: YansiV2ConversationDraft, brand: BusinessProfile) -> None:
    from backend.services.business_yansi.product_authorization import (
        derive_effective_policy_for_tenant,
    )

    current = derive_effective_policy_for_tenant(
        product_kind=brand.product_kind,
        product_revision=brand.product_revision,
        workflow_mode=brand.workflow_mode,
        workflow_revision=brand.workflow_revision,
    )
    stale = stale_binding_same_product(
        stored_snapshot=draft.effective_policy_snapshot
        if isinstance(draft.effective_policy_snapshot, dict)
        else None,
        current_product_kind=brand.product_kind,
        current_product_revision=brand.product_revision,
        current_policy=current,
    )
    if stale is not None:
        fail(stale, 409)


async def transition_corporate_draft(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    business_id,
    draft_id: str,
    target: str,
    expected_revision: int,
    approval_note: str | None = None,
    allow_fixture: bool = False,
    commit: bool = True,
) -> dict[str, Any]:
    """Capability-gated draft transition for Corporate reviewed workflow."""
    assert_corporate_reviewed_publication_enabled(allow_fixture=allow_fixture)
    user = await actor(db, claims)
    ctx = await authorize_product_access(db, business_id, user.id, "editor")
    if ctx.product_kind != PRODUCT_CORPORATE:
        fail("corporate_reviewed_requires_corporate_product", 403)
    if ctx.actor_realm != REALM_CORPORATE:
        fail("corporate_product_requires_corporate_realm", 403)

    target_status = (target or "").strip().lower()
    cap_map = {
        "review": CAP_YANSI_REVIEW,
        "approved": CAP_YANSI_APPROVE,
        "draft": CAP_YANSI_PREPARE,
    }
    required = cap_map.get(target_status)
    if required is None:
        fail("invalid_transition", 422)
    action = {
        "review": "submit_for_review",
        "approved": "editorial_approve",
        "draft": "return_to_draft",
    }[target_status]
    await require_tenant_capability(
        db, business_id, user.id, required, action=action
    )

    try:
        dto = await drafts.transition_conversation_draft_v2(
            db,
            business_id=str(uid(business_id)),
            actor_user_id=str(user.id),
            draft_id=str(draft_id),
            target=target_status,
            expected_revision=int(expected_revision),
            approval_note=approval_note,
            commit=False,
            via_product_adapter="corporate_reviewed",
        )
    except drafts.ConversationDraftV2Error as exc:
        fail(exc.code, 409 if exc.code != "draft_not_found" else 404)

    draft = await db.get(YansiV2ConversationDraft, uid(draft_id))
    if draft is None:
        fail("draft_not_found", 404)
    if target_status == "approved":
        bind_corporate_editorial_approval(draft)
        await db.flush()
        await db.refresh(draft)
        dto = drafts.draft_public_dto(draft)
        dto["confirmationKind"] = CONFIRMATION_KIND_CORPORATE_EDITORIAL
        dto["corporateEditorialApproval"] = True
    elif target_status in {"draft", "review"}:
        # Content / status changes invalidate editorial confirmation marker.
        snap = dict(draft.effective_policy_snapshot) if isinstance(draft.effective_policy_snapshot, dict) else {}
        if snap.get("confirmationKind") == CONFIRMATION_KIND_CORPORATE_EDITORIAL:
            snap.pop("confirmationKind", None)
            snap["corporateEditorialApproval"] = False
            draft.effective_policy_snapshot = snap
            flag_modified(draft, "effective_policy_snapshot")
            await db.flush()
            await db.refresh(draft)
            dto = drafts.draft_public_dto(draft)

    if commit:
        await db.commit()
    return dto


def _result_from_receipt(
    receipt: ProvisioningReceipt, *, gates: dict[str, Any], idempotent: bool
) -> dict[str, Any]:
    payload = dict(receipt.result_payload or {})
    payload["idempotent"] = idempotent
    payload["receiptId"] = str(receipt.id)
    payload["gates"] = gates
    payload["activation"] = activation_isolation_snapshot()
    payload["confirmationKind"] = CONFIRMATION_KIND_CORPORATE_EDITORIAL
    payload["corporateEditorialApproval"] = True
    payload["publicationPath"] = "corporate_reviewed"
    return payload


async def publish_corporate_reviewed_conversation(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    business_id,
    draft_id: str,
    expected_draft_revision: int | None = None,
    slug: str | None = None,
    node_id: str | None = None,
    expected_current_version: int | None = None,
    idempotency_key: str | None = None,
    allow_fixture: bool = False,
    seal_v21: bool = True,
) -> dict[str, Any]:
    """Atomic Corporate reviewed publication.

    Requires a prior editorial approve transition (does not auto-approve).
    Creator confirmation paths are rejected. v2.1 strict seal via fixture flag.
    """
    assert_corporate_reviewed_publication_enabled(allow_fixture=allow_fixture)
    user = await actor(db, claims)
    gates = await assert_corporate_reviewed_publish_eligibility(
        db, business_id=business_id, actor_user_id=user.id
    )
    brand = await db.get(BusinessProfile, uid(business_id))
    if brand is None:
        fail("business_not_found", 404)

    key: str | None = None
    if idempotency_key is not None:
        key = validate_idempotency_key(idempotency_key)

    draft_uuid = uid(draft_id)
    try:
        draft = await drafts._load_draft_for_update(
            db, business_id=uid(business_id), draft_id=draft_uuid
        )
    except drafts.ConversationDraftV2Error as exc:
        fail(exc.code, 409 if exc.code != "draft_not_found" else 404)

    if (
        expected_draft_revision is not None
        and int(draft.revision) != int(expected_draft_revision)
        and not key
    ):
        fail("revision_conflict", 409)

    # Reject Business creator-confirmation markers on Corporate tenants.
    if confirmation_kind_of(draft) == CREATOR_DIRECT_CONFIRMATION:
        fail("creator_confirmation_is_not_corporate_editorial", 409)

    if draft.status != "published":
        _assert_draft_policy_binding(draft, brand)
        try:
            assert_corporate_editorial_approval(draft)
        except drafts.ConversationDraftV2Error as exc:
            fail(exc.code, 409)
    elif not key:
        fail("draft_already_published", 409)

    request_digest = reviewed_publish_request_digest(
        business_id=business_id,
        draft_id=str(draft.id),
        content_digest=str(draft.content_digest or ""),
        approved_revision=int(draft.approved_revision or 0),
        confirmation_kind=CONFIRMATION_KIND_CORPORATE_EDITORIAL,
    )

    if key:
        existing = await _load_receipt(
            db, principal_user_id=user.id, idempotency_key=key
        )
        if existing is not None:
            if existing.request_digest != request_digest:
                fail("corporate_publish_idempotency_conflict", 409)
            gates = await assert_corporate_reviewed_publish_eligibility(
                db, business_id=business_id, actor_user_id=user.id
            )
            return _result_from_receipt(existing, gates=gates, idempotent=True)

    try:
        result = await publish_approved_conversation_v2(
            db,
            business_id=str(uid(business_id)),
            actor_user_id=str(user.id),
            draft_id=str(draft.id),
            expected_draft_revision=int(draft.revision),
            slug=slug,
            node_id=node_id,
            expected_current_version=expected_current_version,
            idempotency_key=key,
            commit=False,
            seal_answer_policy=POLICY_STRICT if seal_v21 else None,
            allow_inactive_v21_writer=bool(seal_v21 and allow_fixture),
            via_product_adapter="corporate_reviewed",
        )
    except ConversationPublishV2Error as exc:
        await db.rollback()
        # Target / request validation must be controlled 422, not a generic 409.
        from backend.services.yansi.http_errors import _PUBLISH_STATUS

        status = _PUBLISH_STATUS.get(exc.code, 409)
        fail(exc.code, status)

    confirmed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    enriched = {
        **result,
        "publicationPath": "corporate_reviewed",
        "confirmationKind": CONFIRMATION_KIND_CORPORATE_EDITORIAL,
        "corporateEditorialApproval": True,
        "confirmationSemantics": confirmation_semantics(draft),
        "approvedBy": str(draft.approved_by).lower() if draft.approved_by else None,
        "publishedBy": str(user.id).lower(),
        "publishedAt": confirmed_at,
        "answerPolicyMode": "strict_grounded",
        "publicationWorkflow": "reviewed",
        "gates": gates,
        "activation": activation_isolation_snapshot(),
        "verificationLifecycle": verification_lifecycle_notes(),
    }

    if key:
        receipt = ProvisioningReceipt(
            id=uuid.uuid4(),
            operation_namespace=NS_CORPORATE_REVIEWED_PUBLISH,
            principal_user_id=user.id,
            idempotency_key=key,
            request_digest=request_digest,
            result_payload={
                k: v
                for k, v in enriched.items()
                if k not in {"gates", "activation", "confirmationSemantics", "verificationLifecycle"}
            },
            organization_id=uid(business_id),
            business_id=uid(business_id),
        )
        db.add(receipt)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raced = await _load_receipt(
                db, principal_user_id=user.id, idempotency_key=key
            )
            if raced is None or raced.request_digest != request_digest:
                fail("corporate_publish_idempotency_conflict", 409)
            gates = await assert_corporate_reviewed_publish_eligibility(
                db, business_id=business_id, actor_user_id=user.id
            )
            return _result_from_receipt(raced, gates=gates, idempotent=True)
        await db.refresh(receipt)
        enriched["receiptId"] = str(receipt.id)
        enriched["idempotent"] = False
    else:
        await db.commit()
        enriched["idempotent"] = False

    return enriched


def assert_cross_product_isolation_matrix() -> dict[str, Any]:
    """Documented isolation invariants exercised by regression tests."""
    return {
        "corporateCannotUseBusinessDirect": True,
        "businessCreatorConfirmationNeverSatisfiesCorporateApproval": True,
        "corporateCredentialsCannotAccessPlatformIndividualFunctions": True,
        "platformCredentialsCannotActAsCorporateTenantPrincipals": True,
        "clientProductOrPolicyFieldsNotAuthoritative": True,
        "organizationMembershipAloneNoPublicationAuthority": True,
        "platformAdminSeparatelyScoped": True,
    }
