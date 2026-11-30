"""Shared V2 product workflow boundary (08A.8A.1).

Classified Business → direct workflow + rollout enrollment + V2.1 flexible seal.
Classified Corporate → reviewed adapter (not generic shared approve/publish).
Unclassified legacy → existing compatible shared V2 behavior.
"""
from __future__ import annotations

from typing import Any

from backend.services.business_activation import (
    ActivationConfigurationError,
    business_final_ux_rollout_enrolled,
    v21_writer_activation_enabled,
)
from backend.services.business_yansi.product_authorization import (
    PRODUCT_BUSINESS,
    PRODUCT_CORPORATE,
    derive_effective_policy_for_tenant,
)

ADAPTER_BUSINESS_DIRECT = "business_direct"
ADAPTER_CORPORATE_REVIEWED = "corporate_reviewed"


class ProductPublicationBoundaryError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _kind(business: Any) -> str | None:
    raw = getattr(business, "product_kind", None)
    if raw is None:
        return None
    token = str(raw).strip().lower()
    return token or None


def assert_shared_v2_draft_write(
    business: Any,
    *,
    target: str | None = None,
    via_product_adapter: str | None = None,
) -> None:
    """Gate shared draft create/revise/transition for classified tenants.

    Authorized product adapters may drive approval transitions; generic shared
    HTTP/service entry points may not approve classified tenants.
    """
    kind = _kind(business)
    if kind == PRODUCT_BUSINESS:
        try:
            if not business_final_ux_rollout_enrolled(business):
                raise ProductPublicationBoundaryError("business_final_ux_rollout_ineligible")
        except ActivationConfigurationError as exc:
            raise ProductPublicationBoundaryError("invalid_activation_configuration") from exc
        if target == "approved" and via_product_adapter != ADAPTER_BUSINESS_DIRECT:
            raise ProductPublicationBoundaryError("business_requires_direct_adapter")
        return
    if kind == PRODUCT_CORPORATE and target == "approved":
        if via_product_adapter != ADAPTER_CORPORATE_REVIEWED:
            raise ProductPublicationBoundaryError("corporate_requires_reviewed_adapter")


def assert_classified_publish_seal(
    business: Any,
    *,
    seal_answer_policy: dict[str, Any] | None,
    allow_inactive_v21_writer: bool = False,
    via_product_adapter: str | None = None,
) -> None:
    """Choke point before mutation: classified tenants cannot seal incompatible contracts."""
    kind = _kind(business)
    if kind is None:
        return  # unclassified legacy — compatible shared V2

    if kind == PRODUCT_CORPORATE:
        if via_product_adapter != ADAPTER_CORPORATE_REVIEWED:
            raise ProductPublicationBoundaryError("corporate_requires_reviewed_adapter")
        if seal_answer_policy is None:
            # Reviewed adapter may still seal legacy V2 strict (hashes preserved).
            return
        mode = (seal_answer_policy or {}).get("mode")
        if mode != "strict_grounded":
            raise ProductPublicationBoundaryError("corporate_strict_policy_required")
        return

    if kind == PRODUCT_BUSINESS:
        try:
            if not business_final_ux_rollout_enrolled(business):
                raise ProductPublicationBoundaryError("business_final_ux_rollout_ineligible")
        except ActivationConfigurationError as exc:
            raise ProductPublicationBoundaryError("invalid_activation_configuration") from exc

        policy = derive_effective_policy_for_tenant(
            product_kind=business.product_kind,
            product_revision=getattr(business, "product_revision", None),
            workflow_mode=getattr(business, "workflow_mode", None),
            workflow_revision=getattr(business, "workflow_revision", None),
        )
        if policy.get("publicationWorkflow") != "direct":
            raise ProductPublicationBoundaryError("business_direct_workflow_required")
        if (policy.get("answerPolicy") or {}).get("mode") != "flexible_grounded":
            raise ProductPublicationBoundaryError("business_flexible_policy_required")

        if via_product_adapter != ADAPTER_BUSINESS_DIRECT:
            raise ProductPublicationBoundaryError(
                "business_requires_direct_adapter_or_v21_policy"
            )
        if seal_answer_policy is None:
            raise ProductPublicationBoundaryError(
                "business_requires_direct_adapter_or_v21_policy"
            )
        if (seal_answer_policy or {}).get("mode") != "flexible_grounded":
            raise ProductPublicationBoundaryError("business_flexible_policy_required")

        try:
            writer_on = v21_writer_activation_enabled()
        except ActivationConfigurationError as exc:
            raise ProductPublicationBoundaryError("invalid_activation_configuration") from exc
        if not writer_on and not allow_inactive_v21_writer:
            raise ProductPublicationBoundaryError("v21_writer_required_for_business_flexible")


def assert_classified_image_publish(
    business: Any,
    *,
    via_product_adapter: str | None = None,
) -> None:
    """Choke point for shared image publication (no second auth architecture).

    Classified Business → direct adapter + rollout enrollment.
    Classified Corporate → reviewed adapter required; if not implemented by the
    caller, the shared path rejects (no new Corporate image workflow here).
    Unclassified legacy → compatible shared V2 image publish.
    """
    kind = _kind(business)
    if kind is None:
        return

    if kind == PRODUCT_CORPORATE:
        if via_product_adapter != ADAPTER_CORPORATE_REVIEWED:
            raise ProductPublicationBoundaryError("corporate_requires_reviewed_adapter")
        # Corporate reviewed image publication is not implemented in this phase.
        raise ProductPublicationBoundaryError("corporate_image_reviewed_not_implemented")

    if kind == PRODUCT_BUSINESS:
        try:
            if not business_final_ux_rollout_enrolled(business):
                raise ProductPublicationBoundaryError("business_final_ux_rollout_ineligible")
        except ActivationConfigurationError as exc:
            raise ProductPublicationBoundaryError("invalid_activation_configuration") from exc
        if via_product_adapter != ADAPTER_BUSINESS_DIRECT:
            raise ProductPublicationBoundaryError("business_requires_direct_adapter")
        policy = derive_effective_policy_for_tenant(
            product_kind=business.product_kind,
            product_revision=getattr(business, "product_revision", None),
            workflow_mode=getattr(business, "workflow_mode", None),
            workflow_revision=getattr(business, "workflow_revision", None),
        )
        if policy.get("publicationWorkflow") != "direct":
            raise ProductPublicationBoundaryError("business_direct_workflow_required")
