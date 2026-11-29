"""07I.5A.1 — Dual Mode policy resolver + sealed mode resolution."""
from __future__ import annotations

import pytest

from backend.services.yansi.dual_mode_policy import (
    DualModePolicyError,
    FLEXIBLE_LIVE_ANSWERS_ENABLED,
    flexible_live_answers_allowed,
    resolve_effective_policy,
    resolve_sealed_answer_mode,
)


def test_legacy_null_workflow_compatible():
    effective = resolve_effective_policy(workflow_mode=None, workflow_revision=None)
    assert effective["schemaVersion"] == "business-effective-policy-v1"
    assert effective["workflowMode"] is None
    assert effective["publicationWorkflow"] == "legacy_compatible"
    assert effective["answerPolicy"] is None


def test_business_resolves_direct_flexible():
    effective = resolve_effective_policy(workflow_mode="business", workflow_revision=1)
    assert effective["publicationWorkflow"] == "direct"
    assert effective["answerPolicy"]["mode"] == "flexible_grounded"
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert flexible_live_answers_allowed(effective["answerPolicy"]["mode"]) is False


def test_corporate_resolves_reviewed_strict():
    effective = resolve_effective_policy(workflow_mode="corporate", workflow_revision=3)
    assert effective["publicationWorkflow"] == "reviewed"
    assert effective["answerPolicy"]["mode"] == "strict_grounded"
    assert effective["workflowRevision"] == 3


def test_unknown_workflow_fail_closed():
    with pytest.raises(DualModePolicyError) as err:
        resolve_effective_policy(workflow_mode="franchise", workflow_revision=1)
    assert err.value.code == "workflow_mode_unknown"


def test_invalid_revision_fail_closed():
    with pytest.raises(DualModePolicyError):
        resolve_effective_policy(workflow_mode="business", workflow_revision=0)
    with pytest.raises(DualModePolicyError):
        resolve_effective_policy(workflow_mode="business", workflow_revision=None)
    with pytest.raises(DualModePolicyError):
        resolve_effective_policy(workflow_mode=None, workflow_revision=1)
    # No silent int()/float coercion.
    for bad in (1.0, "1", True, False, -3):
        with pytest.raises(DualModePolicyError) as err:
            resolve_effective_policy(workflow_mode="business", workflow_revision=bad)
        assert err.value.code == "workflow_revision_invalid"


def test_legacy_grounded_publication_is_strict():
    assert (
        resolve_sealed_answer_mode(
            response_policy="grounded",
            answer_policy=None,
            contract_version="yansi-publication-v2",
        )
        == "strict_grounded"
    )


def test_legacy_v2_rejects_non_null_answer_policy():
    with pytest.raises(DualModePolicyError) as err:
        resolve_sealed_answer_mode(
            response_policy="grounded",
            answer_policy={
                "schemaVersion": "business-answer-policy-v1",
                "mode": "strict_grounded",
            },
            contract_version="yansi-publication-v2",
        )
    assert err.value.code == "answer_policy_unexpected"


def test_unknown_contract_version_rejected_in_resolver():
    with pytest.raises(DualModePolicyError) as err:
        resolve_sealed_answer_mode(
            response_policy="grounded",
            answer_policy=None,
            contract_version="yansi-publication-v9",
        )
    assert err.value.code == "unknown_contract_version"


def test_v21_missing_policy_fail_closed():
    with pytest.raises(DualModePolicyError) as err:
        resolve_sealed_answer_mode(
            response_policy="grounded",
            answer_policy=None,
            contract_version="yansi-publication-v2.1",
        )
    assert err.value.code == "answer_policy_required"


def test_v21_invalid_policy_fail_closed():
    with pytest.raises(DualModePolicyError):
        resolve_sealed_answer_mode(
            response_policy="grounded",
            answer_policy={"schemaVersion": "business-answer-policy-v1", "mode": "open_ai"},
            contract_version="yansi-publication-v2.1",
        )


def test_account_mode_cannot_rewrite_sealed_policy():
    """Corporate account must not change a sealed flexible publication."""
    sealed = resolve_sealed_answer_mode(
        response_policy="grounded",
        answer_policy={
            "schemaVersion": "business-answer-policy-v1",
            "mode": "flexible_grounded",
        },
        contract_version="yansi-publication-v2.1",
    )
    account = resolve_effective_policy(workflow_mode="corporate", workflow_revision=9)
    assert sealed == "flexible_grounded"
    assert account["answerPolicy"]["mode"] == "strict_grounded"
    assert sealed != account["answerPolicy"]["mode"]


def test_open_legacy_has_no_answer_mode():
    assert (
        resolve_sealed_answer_mode(
            response_policy="open",
            answer_policy=None,
            contract_version="yansi-publication-v2",
        )
        is None
    )


def test_business_profile_workflow_fields_exist_and_default_null():
    from backend.models.business_yansi import BusinessProfile

    assert hasattr(BusinessProfile, "workflow_mode")
    assert hasattr(BusinessProfile, "workflow_revision")
    col_mode = BusinessProfile.__table__.c.workflow_mode
    col_rev = BusinessProfile.__table__.c.workflow_revision
    assert col_mode.nullable is True
    assert col_rev.nullable is True
