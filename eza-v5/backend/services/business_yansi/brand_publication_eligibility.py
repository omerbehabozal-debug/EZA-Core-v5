"""Shared brand public-publication eligibility (07I.5A.4-B-R).

Admission (application approved → tenant provisioned) is distinct from brand
representation verification (verified badge / public publish authority).

Rules:
- New public brand Yansı publication requires active tenant + verified=True.
- official is never implied by admission or verification alone.
- Application approval must not set verified=True.
- Existing sealed publications / hashes are not rewritten here.
- Revoking verified removes the public badge and blocks NEW publishes; it does
  not automatically hide or rewrite already-sealed publication rows (subsequent
  product review may decide visibility policy separately).
"""
from __future__ import annotations

from typing import Any

from backend.services.business_yansi.service import fail


PUBLIC_PUBLISH_REQUIRES_VERIFIED = True
# Align with video_authority.require_locked_actor(require_verified=True).
VERIFICATION_REQUIRED_CODE = "business_verification_required"


def _brand_status(business) -> str:
    # BusinessProfile.status or AuthoritySnapshot.business_status
    return str(
        getattr(business, "status", None)
        or getattr(business, "business_status", None)
        or ""
    )


def publication_eligibility_snapshot(business) -> dict[str, Any]:
    verified = bool(getattr(business, "verified", False))
    status = _brand_status(business)
    return {
        "businessId": str(
            getattr(business, "id", None) or getattr(business, "business_id", "") or ""
        ),
        "status": status,
        "verified": verified,
        "official": bool(getattr(business, "official", False)),
        "mayPublishPublicBrandYansi": status == "active" and verified,
        "policy": {
            "publicPublishRequiresVerified": PUBLIC_PUBLISH_REQUIRES_VERIFIED,
            "admissionDoesNotGrantVerified": True,
            "revokeVerifiedBlocksNewPublishesOnly": True,
            "legacySealedContentUnchanged": True,
        },
    }


def public_publish_block_reason(business) -> str | None:
    """Return a stable error code when public publish must fail; else None."""
    if business is None:
        return "business_not_found"
    status = _brand_status(business)
    if status != "active":
        return "business_not_found"
    if PUBLIC_PUBLISH_REQUIRES_VERIFIED and not bool(getattr(business, "verified", False)):
        return VERIFICATION_REQUIRED_CODE
    return None


def assert_brand_may_publish_public(business) -> None:
    """HTTP fail-closed gate for V1 / service helpers that use ``fail``."""
    reason = public_publish_block_reason(business)
    if reason == "business_not_found":
        fail(reason, 404)
    if reason is not None:
        fail(reason, 409)
