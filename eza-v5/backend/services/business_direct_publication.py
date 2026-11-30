"""Business direct publication adapter (07I.5B / 07I.5B.1).

Atomic creator-confirm + publish for classified Business tenants.
End-to-end idempotency reuses ProvisioningReceipt (request digest + result)
together with draft row locking and node v2Idempotency.

Creator confirmation is stored structurally on the draft policy snapshot
(confirmationKind) — not solely as free-text approval_note — and never
satisfies Corporate editorial approval requirements.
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

from backend.auth.identity_realm import REALM_PLATFORM
from backend.models.business_yansi import BusinessProfile
from backend.models.production import ProvisioningReceipt
from backend.models.yansi_v2_conversation_draft import YansiV2ConversationDraft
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
    CAP_YANSI_PUBLISH,
    require_tenant_capability,
)
from backend.services.tenant_provisioning import validate_idempotency_key
from backend.services.yansi import conversation_draft_v2 as drafts
from backend.services.yansi.draft_policy_binding import (
    stale_binding_same_product,
)
from backend.services.business_activation import (
    ActivationConfigurationError,
    assert_business_final_ux_rollout_for_write,
    business_direct_publication_enabled,
    flexible_live_answers_enabled,
    v21_writer_activation_enabled,
)
from backend.services.yansi.product_publication_boundary import ADAPTER_BUSINESS_DIRECT
from backend.services.yansi.publish_conversation_v2 import (
    ConversationPublishV2Error,
    publish_approved_conversation_v2,
)
from backend.services.yansi.publish_image_v2 import (
    ImagePublishV2Error,
    publish_single_image_grounded_v2,
)
from backend.services.yansi.publish_target import (
    PublishTargetValidationError,
    normalize_business_direct_request_publish_target,
    validate_historical_request_publish_target,
)

CREATOR_DIRECT_CONFIRMATION = "creator_direct_confirmation"
CONFIRMATION_KIND_CORPORATE_EDITORIAL = "corporate_editorial_approval"

# Reuse provisioning_receipts — no parallel receipt table.
NS_BUSINESS_DIRECT_PUBLISH = "business.direct.publish"


class BusinessDirectPublishError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def __getattr__(name: str):
    """Env-backed activation constant (default False)."""
    if name == "BUSINESS_DIRECT_PUBLICATION_ENABLED":
        return business_direct_publication_enabled()
    if name == "FLEXIBLE_LIVE_ANSWERS_ENABLED":
        return flexible_live_answers_enabled()
    if name == "V21_WRITER_ACTIVATION_ENABLED":
        return v21_writer_activation_enabled()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def assert_direct_publication_enabled(*, allow_fixture: bool = False) -> None:
    try:
        enabled = business_direct_publication_enabled()
    except ActivationConfigurationError:
        fail("invalid_activation_configuration", 503)
    if enabled or allow_fixture:
        return
    fail("business_direct_publication_disabled", 403)


def activation_isolation_snapshot() -> dict[str, Any]:
    return {
        "BUSINESS_DIRECT_PUBLICATION_ENABLED": business_direct_publication_enabled(),
        "FLEXIBLE_LIVE_ANSWERS_ENABLED": flexible_live_answers_enabled(),
        "V21_WRITER_ACTIVATION_ENABLED": v21_writer_activation_enabled(),
        "PUBLIC_PUBLISH_REQUIRES_VERIFIED": PUBLIC_PUBLISH_REQUIRES_VERIFIED,
    }


def verification_lifecycle_notes() -> dict[str, Any]:
    """Existing badge / visibility behavior for subsequent admin UI work."""
    return {
        "authority": "video_authority.update_brand_verification",
        "badge": "verified flag drives public verified brand badge",
        "revokeVerified": {
            "blocksNewPublicPublishes": True,
            "rewritesSealedPublications": False,
            "autoHidesLegacyPublications": False,
            "note": "Visibility policy for legacy rows requires explicit product approval.",
        },
        "futureAdminUi": {
            "singleScreen": [
                "application status / admission",
                "verified / official toggles",
                "mayPublishPublicBrandYansi",
            ],
            "automatedDocumentVerification": False,
        },
    }


def confirmation_kind_of(draft: YansiV2ConversationDraft | None) -> str | None:
    if draft is None:
        return None
    snap = draft.effective_policy_snapshot
    if isinstance(snap, dict):
        kind = snap.get("confirmationKind")
        if isinstance(kind, str) and kind:
            return kind
    return None


def confirmation_semantics(draft: YansiV2ConversationDraft | None) -> dict[str, Any]:
    """Authoritative workflow distinction — not free-text note alone."""
    kind = confirmation_kind_of(draft)
    return {
        "confirmationKind": kind,
        "isCreatorDirectConfirmation": kind == CREATOR_DIRECT_CONFIRMATION,
        "isCorporateEditorialApproval": kind == CONFIRMATION_KIND_CORPORATE_EDITORIAL,
        # Business creator confirmation must never satisfy Corporate review gates.
        "satisfiesCorporateEditorialApproval": kind == CONFIRMATION_KIND_CORPORATE_EDITORIAL,
        "approvalNote": getattr(draft, "approval_note", None) if draft else None,
    }


def bind_creator_confirmation(draft: YansiV2ConversationDraft) -> None:
    """Structurally mark creator-direct confirmation on the policy snapshot."""
    snap = dict(draft.effective_policy_snapshot) if isinstance(draft.effective_policy_snapshot, dict) else {}
    snap["confirmationKind"] = CREATOR_DIRECT_CONFIRMATION
    snap["confirmationWorkflow"] = "direct"
    snap["corporateEditorialApproval"] = False
    draft.effective_policy_snapshot = snap
    flag_modified(draft, "effective_policy_snapshot")
    draft.approval_note = CREATOR_DIRECT_CONFIRMATION


def assert_not_corporate_editorial_satisfied(draft: YansiV2ConversationDraft) -> None:
    sem = confirmation_semantics(draft)
    if sem["satisfiesCorporateEditorialApproval"]:
        fail("creator_confirmation_is_not_corporate_editorial", 409)
    if sem["confirmationKind"] != CREATOR_DIRECT_CONFIRMATION:
        fail("creator_confirmation_required", 409)


def _normalize_publish_target(
    *,
    slug: str | None,
    node_id: str | None,
    expected_current_version: int | None,
) -> dict[str, Any]:
    """Business-direct entry: canonical identity with DirectPublishBody slug max 64."""
    try:
        return normalize_business_direct_request_publish_target(
            slug=slug,
            node_id=node_id,
            expected_current_version=expected_current_version,
        )
    except PublishTargetValidationError as exc:
        fail(exc.code, 422)


def direct_publish_request_digest(
    *,
    business_id,
    draft_id: str,
    content_digest: str,
    confirmation_kind: str,
    slug: str | None = None,
    node_id: str | None = None,
    expected_current_version: int | None = None,
) -> str:
    """Operation identity for equivalent retries.

    Bind durable draft content plus normalized publication target / version
    preconditions so a changed slug, node, or expected version under the same
    key is a controlled conflict. A matching committed receipt may still replay.
    """
    target = _normalize_publish_target(
        slug=slug,
        node_id=node_id,
        expected_current_version=expected_current_version,
    )
    payload = {
        "businessId": str(uid(business_id)).lower(),
        "draftId": str(draft_id).lower(),
        "contentDigest": content_digest,
        "confirmationKind": confirmation_kind,
        "publicationPath": "business_direct",
        "slug": target["slug"],
        "nodeId": target["nodeId"],
        "expectedCurrentVersion": target["expectedCurrentVersion"],
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def direct_publish_request_digest_legacy(
    *,
    business_id,
    draft_id: str,
    content_digest: str,
    confirmation_kind: str,
) -> str:
    """Pre-08A.8A digest (no target/version fields) for committed receipt compatibility."""
    payload = {
        "businessId": str(uid(business_id)).lower(),
        "draftId": str(draft_id).lower(),
        "contentDigest": content_digest,
        "confirmationKind": confirmation_kind,
        "publicationPath": "business_direct",
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _persisted_request_publish_target(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Extract complete original request target from authoritative receipt evidence.

    Only ``result_payload.requestPublishTarget`` is accepted. Top-level publication
    slug / version / nodeId are outcomes — never original request evidence.

    Strict validation runs before normalization; coercion is not validation.
    """
    return validate_historical_request_publish_target(payload.get("requestPublishTarget"))


def _legacy_receipt_request_equivalent(
    receipt: ProvisioningReceipt,
    *,
    slug: str | None,
    node_id: str | None,
    expected_current_version: int | None,
) -> bool:
    """Affirmative equivalence from authoritative persisted receipt evidence only.

    Legacy digests omit target/version fields. Replay is allowed only when the
    receipt result_payload records a complete original requestPublishTarget and
    the retry matches those values exactly.

    Prefer controlled conflict over ambiguous historical replay. Do not infer
    from publication outcomes or mutable draft/node state.
    """
    payload = receipt.result_payload if isinstance(receipt.result_payload, dict) else None
    if not payload:
        return False
    persisted_target = _persisted_request_publish_target(payload)
    if persisted_target is None:
        return False
    try:
        request_target = normalize_business_direct_request_publish_target(
            slug=slug,
            node_id=node_id,
            expected_current_version=expected_current_version,
        )
    except PublishTargetValidationError:
        return False
    return request_target == persisted_target


def _receipt_allows_replay(
    receipt: ProvisioningReceipt,
    *,
    request_digest: str,
    legacy_digest: str,
    slug: str | None,
    node_id: str | None,
    expected_current_version: int | None,
) -> bool:
    receipt_digest = str(receipt.request_digest or "")
    if receipt_digest == request_digest:
        return True
    if receipt_digest == legacy_digest:
        return _legacy_receipt_request_equivalent(
            receipt,
            slug=slug,
            node_id=node_id,
            expected_current_version=expected_current_version,
        )
    return False


async def _load_direct_receipt(
    db: AsyncSession, *, principal_user_id, idempotency_key: str
) -> ProvisioningReceipt | None:
    return await db.scalar(
        select(ProvisioningReceipt).where(
            ProvisioningReceipt.operation_namespace == NS_BUSINESS_DIRECT_PUBLISH,
            ProvisioningReceipt.principal_user_id == uid(principal_user_id),
            ProvisioningReceipt.idempotency_key == idempotency_key,
        )
    )


async def assert_business_direct_publish_eligibility(
    db: AsyncSession,
    *,
    business_id,
    actor_user_id,
) -> dict[str, Any]:
    """All Business direct-publish gates (no Corporate editorial required)."""
    ctx = await authorize_product_access(db, business_id, actor_user_id, "owner")
    if ctx.product_kind != PRODUCT_BUSINESS:
        fail("business_direct_requires_business_product", 403)
    if ctx.product_kind == PRODUCT_CORPORATE:
        fail("business_direct_requires_business_product", 403)
    if ctx.actor_realm != REALM_PLATFORM:
        fail("business_product_requires_platform_realm", 403)
    if ctx.business_status != "active" or ctx.org_status != "active":
        fail("business_not_found", 404)

    policy = ctx.effective_policy or {}
    if policy.get("publicationWorkflow") != "direct":
        fail("business_direct_workflow_required", 409)
    if (policy.get("answerPolicy") or {}).get("mode") != "flexible_grounded":
        fail("business_flexible_policy_required", 409)

    await require_tenant_capability(
        db,
        business_id,
        actor_user_id,
        CAP_YANSI_PUBLISH,
        action="publish_without_approval",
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
        "confirmationKind": CREATOR_DIRECT_CONFIRMATION,
        "requiresOfficial": False,
        "requiresApprovedAdmission": True,
        "requiresVerified": True,
    }


async def _ensure_creator_confirmation(
    db: AsyncSession,
    *,
    business_id,
    actor_user_id,
    draft: YansiV2ConversationDraft,
) -> YansiV2ConversationDraft:
    """Advance draft to approved with structural creator confirmation.

    Uses commit=False so the caller can seal publish in the same transaction.
    """
    biz = str(uid(business_id))
    actor = str(uid(actor_user_id))
    draft_id = str(draft.id)

    if draft.status == "draft":
        await drafts.transition_conversation_draft_v2(
            db,
            business_id=biz,
            actor_user_id=actor,
            draft_id=draft_id,
            target="review",
            expected_revision=int(draft.revision),
            commit=False,
            via_product_adapter=ADAPTER_BUSINESS_DIRECT,
        )
        await db.refresh(draft)
    if draft.status == "review":
        await drafts.transition_conversation_draft_v2(
            db,
            business_id=biz,
            actor_user_id=actor,
            draft_id=draft_id,
            target="approved",
            expected_revision=int(draft.revision),
            approval_note=CREATOR_DIRECT_CONFIRMATION,
            commit=False,
            via_product_adapter=ADAPTER_BUSINESS_DIRECT,
        )
        await db.refresh(draft)
    elif draft.status == "approved":
        pass
    elif draft.status == "published":
        return draft
    else:
        raise BusinessDirectPublishError("invalid_draft_status")

    if draft.status != "approved":
        raise BusinessDirectPublishError("creator_confirmation_failed")

    bind_creator_confirmation(draft)
    await db.flush()
    assert_not_corporate_editorial_satisfied(draft)
    return draft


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


def _result_from_receipt(
    receipt: ProvisioningReceipt, *, gates: dict[str, Any], idempotent: bool
) -> dict[str, Any]:
    payload = dict(receipt.result_payload or {})
    payload["idempotent"] = idempotent
    payload["receiptId"] = str(receipt.id)
    payload["gates"] = gates
    payload["activation"] = activation_isolation_snapshot()
    payload["confirmationKind"] = CREATOR_DIRECT_CONFIRMATION
    payload["corporateEditorialApproval"] = False
    payload["publicationPath"] = "business_direct"
    return payload


async def publish_business_direct_conversation(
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
) -> dict[str, Any]:
    """Atomic Business direct publication with end-to-end idempotency.

    Transaction boundary (single commit):
    1. Eligibility (auth, verified, capability, policy)
    2. Idempotency receipt lookup (ProvisioningReceipt)
    3. Draft FOR UPDATE — serializes creator confirmation races
    4. Creator confirmation (structural confirmationKind)
    5. Seal via publish_approved_conversation_v2(commit=False)
    6. Persist receipt + commit once

    No AI calls inside this transaction.
    """
    assert_direct_publication_enabled(allow_fixture=allow_fixture)
    user = await actor(db, claims)
    gates = await assert_business_direct_publish_eligibility(
        db, business_id=business_id, actor_user_id=user.id
    )
    try:
        writer_on = v21_writer_activation_enabled()
    except ActivationConfigurationError:
        fail("invalid_activation_configuration", 503)
    brand = await db.get(BusinessProfile, uid(business_id))
    if brand is None:
        fail("business_not_found", 404)
    assert_business_final_ux_rollout_for_write(brand)

    # Business flexible publication must seal V2.1 — never silently fall back to legacy V2.
    answer_policy = (gates.get("effectivePolicy") or {}).get("answerPolicy")
    if not isinstance(answer_policy, dict):
        fail("business_flexible_policy_required", 409)
    if not writer_on and not allow_fixture:
        fail("v21_writer_required_for_business_flexible", 403)

    # Canonical target identity shared with publisher node resolution.
    target = _normalize_publish_target(
        slug=slug,
        node_id=node_id,
        expected_current_version=expected_current_version,
    )
    slug = target["slug"]
    node_id = target["nodeId"]
    expected_current_version = target["expectedCurrentVersion"]

    key: str | None = None
    if idempotency_key is not None:
        key = validate_idempotency_key(idempotency_key)

    draft_uuid = uid(draft_id)
    try:
        # Hold draft lock for the whole confirm+publish unit (concurrency).
        draft = await drafts._load_draft_for_update(
            db, business_id=uid(business_id), draft_id=draft_uuid
        )
    except drafts.ConversationDraftV2Error as exc:
        fail(exc.code, 409 if exc.code != "draft_not_found" else 404)

    request_digest = direct_publish_request_digest(
        business_id=business_id,
        draft_id=str(draft.id),
        content_digest=str(draft.content_digest or ""),
        confirmation_kind=CREATOR_DIRECT_CONFIRMATION,
        slug=slug,
        node_id=node_id,
        expected_current_version=expected_current_version,
    )
    legacy_digest = direct_publish_request_digest_legacy(
        business_id=business_id,
        draft_id=str(draft.id),
        content_digest=str(draft.content_digest or ""),
        confirmation_kind=CREATOR_DIRECT_CONFIRMATION,
    )

    if key:
        existing = await _load_direct_receipt(
            db, principal_user_id=user.id, idempotency_key=key
        )
        if existing is not None:
            if not _receipt_allows_replay(
                existing,
                request_digest=request_digest,
                legacy_digest=legacy_digest,
                slug=slug,
                node_id=node_id,
                expected_current_version=expected_current_version,
            ):
                fail("direct_publish_idempotency_conflict", 409)
            # Matching committed receipt may replay without re-mutation.
            gates = await assert_business_direct_publish_eligibility(
                db, business_id=business_id, actor_user_id=user.id
            )
            assert_business_final_ux_rollout_for_write(brand)
            return _result_from_receipt(existing, gates=gates, idempotent=True)

    # New direct conversation publishes must pin the expected draft revision.
    # Committed equivalent receipt replay (above) is the only exception path.
    if expected_draft_revision is None:
        fail("expected_draft_revision_required", 422)
    if int(draft.revision) != int(expected_draft_revision):
        fail("revision_conflict", 409)

    if draft.status != "published":
        _assert_draft_policy_binding(draft, brand)
        try:
            draft = await _ensure_creator_confirmation(
                db,
                business_id=business_id,
                actor_user_id=user.id,
                draft=draft,
            )
        except drafts.ConversationDraftV2Error as exc:
            fail(exc.code, 409)
        except BusinessDirectPublishError as exc:
            fail(exc.code, 409)
    elif not key:
        fail("draft_already_published", 409)
    else:
        # Published + key: still require structural confirmation semantics when present.
        if confirmation_kind_of(draft) not in {None, CREATOR_DIRECT_CONFIRMATION}:
            fail("invalid_confirmation_kind", 409)

    # Pass the validated post-confirmation revision under the same draft lock.
    validated_revision = int(draft.revision)

    try:
        result = await publish_approved_conversation_v2(
            db,
            business_id=str(uid(business_id)),
            actor_user_id=str(user.id),
            draft_id=str(draft.id),
            expected_draft_revision=validated_revision,
            slug=slug,
            node_id=node_id,
            expected_current_version=expected_current_version,
            idempotency_key=key,
            commit=False,
            seal_answer_policy=answer_policy,
            allow_inactive_v21_writer=bool(allow_fixture and not writer_on),
            via_product_adapter=ADAPTER_BUSINESS_DIRECT,
        )
    except ConversationPublishV2Error as exc:
        await db.rollback()
        fail(exc.code, 409)

    sealed_policy = result.get("answerPolicy") or answer_policy
    sealed_mode = (
        (sealed_policy or {}).get("mode")
        if isinstance(sealed_policy, dict)
        else None
    ) or result.get("answerPolicyMode")
    confirmed_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    enriched = {
        **result,
        "publicationPath": "business_direct",
        "confirmationKind": CREATOR_DIRECT_CONFIRMATION,
        "corporateEditorialApproval": False,
        "confirmationSemantics": confirmation_semantics(draft),
        "confirmedBy": str(user.id).lower(),
        "confirmedAt": confirmed_at,
        "answerPolicyMode": sealed_mode,
        "publicationWorkflow": "direct",
        "expectedCurrentVersion": expected_current_version,
        "requestPublishTarget": {
            "slug": slug,
            "nodeId": node_id,
            "expectedCurrentVersion": expected_current_version,
        },
        "gates": gates,
        "activation": activation_isolation_snapshot(),
    }

    if key:
        receipt = ProvisioningReceipt(
            id=uuid.uuid4(),
            operation_namespace=NS_BUSINESS_DIRECT_PUBLISH,
            principal_user_id=user.id,
            idempotency_key=key,
            request_digest=request_digest,
            result_payload={
                k: v
                for k, v in enriched.items()
                if k not in {"gates", "activation", "confirmationSemantics"}
            },
            organization_id=uid(business_id),
            business_id=uid(business_id),
        )
        db.add(receipt)
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raced = await _load_direct_receipt(
                db, principal_user_id=user.id, idempotency_key=key
            )
            if raced is None:
                fail("direct_publish_idempotency_conflict", 409)
            if not _receipt_allows_replay(
                raced,
                request_digest=request_digest,
                legacy_digest=legacy_digest,
                slug=slug,
                node_id=node_id,
                expected_current_version=expected_current_version,
            ):
                fail("direct_publish_idempotency_conflict", 409)
            gates = await assert_business_direct_publish_eligibility(
                db, business_id=business_id, actor_user_id=user.id
            )
            return _result_from_receipt(raced, gates=gates, idempotent=True)
        await db.refresh(receipt)
        enriched["receiptId"] = str(receipt.id)
        enriched["idempotent"] = bool(result.get("idempotent"))
        return enriched

    await db.commit()
    enriched["idempotent"] = bool(result.get("idempotent"))
    return enriched


async def publish_business_direct_image(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    business_id,
    asset_id: str,
    expected_asset_revision: int,
    title: str,
    description: str | None = None,
    knowledge_notes: list[str] | None = None,
    knowledge_sources: list[dict[str, Any]] | None = None,
    slug: str | None = None,
    node_id: str | None = None,
    expected_current_version: int | None = None,
    idempotency_key: str | None = None,
    allow_fixture: bool = False,
) -> dict[str, Any]:
    """Image-only direct publication — no manufactured conversation turns."""
    assert_direct_publication_enabled(allow_fixture=allow_fixture)
    user = await actor(db, claims)
    gates = await assert_business_direct_publish_eligibility(
        db, business_id=business_id, actor_user_id=user.id
    )
    brand = await db.get(BusinessProfile, uid(business_id))
    if brand is None:
        fail("business_not_found", 404)
    assert_business_final_ux_rollout_for_write(brand)
    try:
        result = await publish_single_image_grounded_v2(
            db,
            business_id=str(uid(business_id)),
            actor_user_id=str(user.id),
            asset_id=asset_id,
            expected_asset_revision=expected_asset_revision,
            title=title,
            description=description,
            knowledge_notes=knowledge_notes,
            knowledge_sources=knowledge_sources,
            slug=slug,
            node_id=node_id,
            expected_current_version=expected_current_version,
            idempotency_key=idempotency_key,
            approval_note=CREATOR_DIRECT_CONFIRMATION,
            commit=True,
            via_product_adapter=ADAPTER_BUSINESS_DIRECT,
        )
    except ImagePublishV2Error as exc:
        fail(exc.code, 409)
    return {
        **result,
        "publicationPath": "business_direct_image",
        "confirmationKind": CREATOR_DIRECT_CONFIRMATION,
        "corporateEditorialApproval": False,
        "conversationTurnsManufactured": False,
        "gates": gates,
        "activation": activation_isolation_snapshot(),
    }
