"""Server-generated draft policy binding for classified tenants (07I.5A.5).

Does not accept client-supplied product/policy. Does not alter legacy
``content_digest`` formulas. Existing sealed publications are unaffected.

When ``digest_contract_version`` is NULL, drafts use the legacy content-only
digest contract. Classified drafts may store an additive policy snapshot under
``DRAFT_POLICY_BINDING_CONTRACT_V1`` without rebasing legacy digests.
"""
from __future__ import annotations

from typing import Any

from backend.services.yansi.dual_mode_policy import resolve_authoritative_effective_policy

# Additive binding contract. Legacy drafts keep digest_contract_version=NULL.
DRAFT_POLICY_BINDING_CONTRACT_V1 = "draft-policy-binding-v1"
LEGACY_DIGEST_CONTRACT = None  # explicit: content_digest only


def build_draft_policy_binding(
    *,
    business_id,
    product_kind: str | None,
    product_revision: int | None,
    workflow_mode: str | None = None,
    workflow_revision: int | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """Return (effective_policy_snapshot, digest_contract_version).

    Unclassified / legacy tenants → (None, None) so existing digests stay valid.
    Classified tenants → server snapshot + binding contract version.
    """
    if product_kind is None:
        return None, LEGACY_DIGEST_CONTRACT

    policy = resolve_authoritative_effective_policy(
        product_kind=product_kind,
        product_revision=product_revision,
        workflow_mode=workflow_mode,
        workflow_revision=workflow_revision,
    )
    snapshot = {
        "contractVersion": DRAFT_POLICY_BINDING_CONTRACT_V1,
        "businessId": str(business_id).lower(),
        "productKind": product_kind,
        "productRevision": int(product_revision) if product_revision is not None else None,
        "effectivePolicy": policy,
    }
    return snapshot, DRAFT_POLICY_BINDING_CONTRACT_V1


def stale_binding_same_product(
    *,
    stored_snapshot: dict[str, Any] | None,
    current_product_kind: str | None,
    current_product_revision: int | None,
    current_policy: dict[str, Any],
) -> str | None:
    """Detect stale classified draft binding within the same product.

    Returns a stable code or None when binding is current / not applicable.
    Cross-product rebase is out of scope (always rejected by callers).
    """
    if current_product_kind is None:
        return None
    if not isinstance(stored_snapshot, dict):
        return "draft_policy_binding_missing"
    if stored_snapshot.get("productKind") != current_product_kind:
        return "draft_policy_product_mismatch"
    if stored_snapshot.get("productRevision") != current_product_revision:
        return "draft_policy_revision_stale"
    if stored_snapshot.get("effectivePolicy") != current_policy:
        return "draft_policy_effective_stale"
    return None
