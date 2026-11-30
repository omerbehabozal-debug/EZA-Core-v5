"""Controlled Business activation flags (08A.4B / 08A.8A).

Environment-backed via ``parse_strict_env_bool``. Defaults False when unset.
Invalid values raise ``ActivationConfigurationError`` (fail closed at call sites).
Local fixture overrides remain a separate gate (``BILIGN_LOCAL_FIXTURE_OVERRIDE``).
"""
from __future__ import annotations

import os
import uuid
from typing import Any

from backend.config import parse_strict_env_bool

# Exact Railway / process environment variable names.
BUSINESS_PUBLIC_ONBOARDING_FLAG = "BUSINESS_PUBLIC_ONBOARDING_ENABLED"
BUSINESS_SIMPLE_CREATION_FLAG = "BUSINESS_SIMPLE_CREATION_ENABLED"
BUSINESS_DIRECT_PUBLICATION_FLAG = "BUSINESS_DIRECT_PUBLICATION_ENABLED"
FLEXIBLE_LIVE_ANSWERS_FLAG = "FLEXIBLE_LIVE_ANSWERS_ENABLED"
ADAPTIVE_RETRIEVAL_FLAG = "ADAPTIVE_RETRIEVAL_ENABLED"
PERSONAL_CONTINUATION_FLAG = "YANSI_PERSONAL_CONTINUATION_PERSISTENCE_ENABLED"
V21_WRITER_FLAG = "V21_WRITER_ACTIVATION_ENABLED"
BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS = "BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS"
BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS = "BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS"
LOCAL_FIXTURE_OVERRIDE_FLAG = "BILIGN_LOCAL_FIXTURE_OVERRIDE"


class ActivationConfigurationError(ValueError):
    def __init__(self, flag_name: str, detail: str = "invalid_activation_configuration"):
        self.flag_name = flag_name
        self.code = detail
        super().__init__(f"{detail}:{flag_name}")


def read_activation_flag(name: str) -> bool:
    """Read a strict bool env flag. Unset → False. Invalid → ActivationConfigurationError."""
    try:
        return parse_strict_env_bool(os.getenv(name), field_name=name)
    except ValueError as exc:
        raise ActivationConfigurationError(name) from exc


def business_public_onboarding_enabled() -> bool:
    return read_activation_flag(BUSINESS_PUBLIC_ONBOARDING_FLAG)


def business_simple_creation_enabled() -> bool:
    return read_activation_flag(BUSINESS_SIMPLE_CREATION_FLAG)


def business_direct_publication_enabled() -> bool:
    return read_activation_flag(BUSINESS_DIRECT_PUBLICATION_FLAG)


def flexible_live_answers_enabled() -> bool:
    return read_activation_flag(FLEXIBLE_LIVE_ANSWERS_FLAG)


def adaptive_retrieval_enabled() -> bool:
    return read_activation_flag(ADAPTIVE_RETRIEVAL_FLAG)


def personal_continuation_persistence_enabled() -> bool:
    return read_activation_flag(PERSONAL_CONTINUATION_FLAG)


def v21_writer_activation_enabled() -> bool:
    return read_activation_flag(V21_WRITER_FLAG)


def _read_uuid_allowlist(name: str) -> frozenset[str]:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return frozenset()
    values: set[str] = set()
    for item in raw.split(","):
        token = item.strip()
        if not token:
            continue
        try:
            values.add(str(uuid.UUID(token)).lower())
        except ValueError as exc:
            raise ActivationConfigurationError(name) from exc
    return frozenset(values)


def activation_isolation_snapshot() -> dict[str, Any]:
    """Authoritative flag snapshot for status / diagnostics (no secrets)."""
    return {
        BUSINESS_PUBLIC_ONBOARDING_FLAG: business_public_onboarding_enabled(),
        BUSINESS_SIMPLE_CREATION_FLAG: business_simple_creation_enabled(),
        BUSINESS_DIRECT_PUBLICATION_FLAG: business_direct_publication_enabled(),
        FLEXIBLE_LIVE_ANSWERS_FLAG: flexible_live_answers_enabled(),
        ADAPTIVE_RETRIEVAL_FLAG: adaptive_retrieval_enabled(),
        PERSONAL_CONTINUATION_FLAG: personal_continuation_persistence_enabled(),
        V21_WRITER_FLAG: v21_writer_activation_enabled(),
        BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS: len(_read_uuid_allowlist(BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS)),
        BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS: len(_read_uuid_allowlist(BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS)),
    }


def business_final_ux_backend_ready() -> bool:
    """Backend readiness for the final Business UX create → publish path.

    Requires simple creation + direct publication. Onboarding is separate
    (existing brands may already be admitted). V2.1 writer is optional for
    legacy v2 seals; flexible/adaptive/continuation remain independent.
    """
    return business_simple_creation_enabled() and business_direct_publication_enabled()


def business_final_ux_rollout_enrolled(business: Any) -> bool:
    """Server-owned allowlist membership for a classified active Business tenant."""
    if str(getattr(business, "product_kind", "") or "").strip().lower() != "business":
        return False
    if str(getattr(business, "status", "") or "").strip().lower() != "active":
        return False
    business_ids = _read_uuid_allowlist(BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS)
    owner_ids = _read_uuid_allowlist(BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS)
    business_id = str(getattr(business, "id", "") or "").strip().lower()
    owner_id = str(getattr(business, "owner_id", "") or "").strip().lower()
    return business_id in business_ids or owner_id in owner_ids


def business_final_ux_rollout_eligible(business: Any) -> bool:
    """Per-tenant final UX rollout gate owned by the server.

    Requires backend readiness plus allowlist enrollment. Unclassified or inactive
    brands always fail closed. Write paths use enrollment separately so fixture-
    unlocked local QA can still enforce allowlists when globals are off.
    """
    if not business_final_ux_backend_ready():
        return False
    return business_final_ux_rollout_enrolled(business)


def local_fixture_override_authorized() -> bool:
    """Server-owned local QA gate — never true from URL/body params alone."""
    return (os.getenv(LOCAL_FIXTURE_OVERRIDE_FLAG) or "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def resolve_allow_fixture(requested: bool) -> bool:
    """Client may request allowFixture; server grants it only under local override env."""
    if not requested:
        return False
    return local_fixture_override_authorized()


def assert_business_final_ux_rollout_for_write(business: Any) -> None:
    """Fail closed when a Business write path is outside the server rollout allowlist.

    Call after product/auth checks. Does not bypass via request fixtures — enrollment
    is required even when local fixture overrides unlock global activation flags.
    Backend readiness is enforced separately by creation/publication activation gates.
    """
    from backend.services.business_yansi.service import fail

    try:
        enrolled = business_final_ux_rollout_enrolled(business)
    except ActivationConfigurationError:
        fail("invalid_activation_configuration", 503)
    if enrolled:
        return
    fail("business_final_ux_rollout_ineligible", 403)


# Documented flag dependencies.
#
# - Simple creation + direct publication: both required for final UX create→publish.
# - Per-tenant final UX rollout: optional server-owned business/owner allowlists.
# - V2.1 writer: independent; gated inside build_contract_v21 (not a silent fallback).
# - Flexible live answers: independent of Business creation; does not rewrite strict seals.
# - Adaptive retrieval: independent selector; disabled path keeps existing retrieval.
# - Personal continuation: independent persistence gate.
# - Public onboarding: independent of already-admitted brands.
# - Corporate public auth: separate (CORPORATE_PUBLIC_AUTH_ENABLED) — never implied here.
ACTIVATION_DEPENDENCIES: dict[str, tuple[str, ...]] = {
    "final_ux_backend_ready": (
        BUSINESS_SIMPLE_CREATION_FLAG,
        BUSINESS_DIRECT_PUBLICATION_FLAG,
    ),
}


def validate_activation_combination(
    *,
    require_final_ux: bool = False,
) -> None:
    """Fail closed when a requested combination is missing required flags."""
    if require_final_ux and not business_final_ux_backend_ready():
        raise ActivationConfigurationError(
            "final_ux_backend_ready",
            "missing_activation_dependency",
        )
