"""Server-controlled Dual Mode policy resolver (07I.5A.1).

Client-supplied mode/policy is never trusted. Flexible live-answer execution
remains disabled in this stage — resolution only.
"""
from __future__ import annotations

from typing import Any

from pydantic import ValidationError

from backend.core.schemas.business_answer_policy import (
    ANSWER_POLICY_SCHEMA_VERSION,
    EFFECTIVE_POLICY_SCHEMA_VERSION,
    BusinessAnswerPolicyV1,
    BusinessEffectivePolicyV1,
)
from backend.core.schemas.yansi_v2_publication import (
    CONTRACT_VERSION,
    CONTRACT_VERSION_V21,
    SUPPORTED_CONTRACT_VERSIONS,
)

# Live flexible grounded answers stay off unless FLEXIBLE_LIVE_ANSWERS_ENABLED=true.
# Brand verification revocation (documented, no auto-unpublish in 07I.5C):
# previously sealed publications keep their sealed answerPolicy; live answers
# still require a loadable verified publication context. Revocation does not
# rewrite sealed hashes; new public brand publications remain blocked by the
# existing verification authority. Automatic unpublishing is out of scope.

WORKFLOW_BUSINESS = "business"
WORKFLOW_CORPORATE = "corporate"
KNOWN_WORKFLOW_MODES = frozenset({WORKFLOW_BUSINESS, WORKFLOW_CORPORATE})
KNOWN_ANSWER_MODES = frozenset({"flexible_grounded", "strict_grounded"})


class DualModePolicyError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def assert_supported_contract_version(contract_version: str | None) -> str:
    """Whitelist supported publication contract versions. Empty → legacy v2."""
    if contract_version is None or contract_version == "":
        return CONTRACT_VERSION
    version = str(contract_version)
    if version not in SUPPORTED_CONTRACT_VERSIONS:
        raise DualModePolicyError("unknown_contract_version")
    return version


def require_positive_int(value: Any, *, code: str = "workflow_revision_invalid") -> int:
    """Reject bool/float/numeric-string coercion — only real positive ints."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise DualModePolicyError(code)
    if value < 1:
        raise DualModePolicyError(code)
    return value


def parse_answer_policy(raw: Any) -> BusinessAnswerPolicyV1:
    if not isinstance(raw, dict):
        raise DualModePolicyError("answer_policy_invalid")
    try:
        policy = BusinessAnswerPolicyV1.model_validate(raw)
    except ValidationError as exc:
        raise DualModePolicyError("answer_policy_invalid") from exc
    if policy.schemaVersion != ANSWER_POLICY_SCHEMA_VERSION:
        raise DualModePolicyError("answer_policy_unknown_version")
    if policy.mode not in KNOWN_ANSWER_MODES:
        raise DualModePolicyError("answer_policy_unknown_mode")
    return policy


def answer_policy_to_dict(policy: BusinessAnswerPolicyV1) -> dict[str, Any]:
    return policy.model_dump(mode="json")


def resolve_effective_policy(
    *,
    workflow_mode: str | None,
    workflow_revision: int | None = None,
) -> dict[str, Any]:
    """Resolve Dual Mode workflow → effective draft/publication policy.

    NULL workflow_mode → legacy compatibility (no auto Business/Corporate).
    Unknown mode → fail-closed.

    Prefer ``resolve_authoritative_effective_policy`` when product_kind may be set:
    product ownership is authoritative over workflow_mode.
    """
    if workflow_mode is None:
        if workflow_revision is not None:
            raise DualModePolicyError("workflow_revision_without_mode")
        legacy = BusinessEffectivePolicyV1(
            schemaVersion=EFFECTIVE_POLICY_SCHEMA_VERSION,
            workflowMode=None,
            workflowRevision=None,
            publicationWorkflow="legacy_compatible",
            answerPolicy=None,
        )
        return legacy.model_dump(mode="json")

    mode = str(workflow_mode).strip().lower()
    if mode not in KNOWN_WORKFLOW_MODES:
        raise DualModePolicyError("workflow_mode_unknown")
    if workflow_revision is None:
        raise DualModePolicyError("workflow_revision_required")
    revision = require_positive_int(workflow_revision)

    if mode == WORKFLOW_BUSINESS:
        answer = BusinessAnswerPolicyV1(
            schemaVersion=ANSWER_POLICY_SCHEMA_VERSION,
            mode="flexible_grounded",
        )
        publication_workflow = "direct"
    else:
        answer = BusinessAnswerPolicyV1(
            schemaVersion=ANSWER_POLICY_SCHEMA_VERSION,
            mode="strict_grounded",
        )
        publication_workflow = "reviewed"

    try:
        effective = BusinessEffectivePolicyV1(
            schemaVersion=EFFECTIVE_POLICY_SCHEMA_VERSION,
            workflowMode=mode,  # type: ignore[arg-type]
            workflowRevision=revision,
            publicationWorkflow=publication_workflow,  # type: ignore[arg-type]
            answerPolicy=answer,
        )
    except ValidationError as exc:
        raise DualModePolicyError("effective_policy_invalid") from exc
    return effective.model_dump(mode="json")


def resolve_authoritative_effective_policy(
    *,
    product_kind: str | None = None,
    product_revision: int | None = None,
    workflow_mode: str | None = None,
    workflow_revision: int | None = None,
) -> dict[str, Any]:
    """Single authoritative derivation path (07I.5A.5).

    Classified product_kind owns policy. workflow_mode is never a product selector
    and is ignored when product_kind is set (except fail-closed on unknown product).
    Unclassified (NULL product) preserves Dual Mode / legacy compatibility.
    """
    if product_kind is not None:
        kind = str(product_kind).strip().lower()
        if kind not in KNOWN_WORKFLOW_MODES:
            raise DualModePolicyError("product_kind_unknown")
        if product_revision is None:
            raise DualModePolicyError("product_revision_required")
        revision = require_positive_int(product_revision, code="product_revision_invalid")
        # Product → policy. Align EffectivePolicy.workflowMode field with product
        # for Dual Mode consumers without treating workflow_mode column as selector.
        return resolve_effective_policy(workflow_mode=kind, workflow_revision=revision)

    if product_revision is not None:
        raise DualModePolicyError("product_revision_without_kind")

    return resolve_effective_policy(
        workflow_mode=workflow_mode,
        workflow_revision=workflow_revision,
    )


def resolve_sealed_answer_mode(
    *,
    response_policy: str,
    answer_policy: Any | None,
    contract_version: str | None = None,
) -> str | None:
    """Resolve sealed publication answer mode without trusting account workflow.

    Returns:
      - None for open / legacy open behaviour
      - 'strict_grounded' for legacy grounded (NULL answer_policy) and explicit strict
      - 'flexible_grounded' for sealed flexible (execution still gated separately)

    Fail-closed on unknown contract versions and v2.1 missing/invalid policy.
    Legacy v2 must not carry a non-null answer_policy.
    """
    version = assert_supported_contract_version(contract_version)
    policy = str(response_policy or "")
    if policy == "open":
        if answer_policy is not None:
            if version == CONTRACT_VERSION:
                raise DualModePolicyError("answer_policy_unexpected")
            parse_answer_policy(answer_policy)
        return None
    if policy != "grounded":
        raise DualModePolicyError("response_policy_invalid")

    if answer_policy is None:
        if version == CONTRACT_VERSION_V21:
            raise DualModePolicyError("answer_policy_required")
        return "strict_grounded"

    if version == CONTRACT_VERSION:
        # Legacy seal formula has no answerPolicy — non-null is tampering.
        raise DualModePolicyError("answer_policy_unexpected")

    parsed = parse_answer_policy(answer_policy)
    return parsed.mode


def __getattr__(name: str):
    if name == "FLEXIBLE_LIVE_ANSWERS_ENABLED":
        from backend.services.business_activation import flexible_live_answers_enabled

        return flexible_live_answers_enabled()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def flexible_live_answers_allowed(
    mode: str | None,
    *,
    allow_fixture: bool = False,
) -> bool:
    """Gate for flexible live execution.

    Production stays closed while FLEXIBLE_LIVE_ANSWERS_ENABLED is False.
    Authorized local fixtures may pass ``allow_fixture=True`` without flipping
    the global flag (07I.5C). Does not silently rewrite Corporate strict mode.
    """
    if mode != "flexible_grounded":
        return False
    from backend.services.business_activation import (
        ActivationConfigurationError,
        flexible_live_answers_enabled,
    )

    try:
        if flexible_live_answers_enabled():
            return True
    except ActivationConfigurationError:
        return False
    return bool(allow_fixture)
