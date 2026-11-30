"""08A.4B — Controlled Business activation flags (env-backed, defaults False)."""
from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.services import business_activation as act
from backend.services import business_direct_publication as direct
from backend.services import business_onboarding as onboarding
from backend.services import business_simple_creation as simple
from backend.core.schemas import yansi_v2_publication as schema_pub
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.yansi import adaptive_retrieval as adaptive
from backend.services.yansi import dual_mode_policy as dual
from backend.services.yansi import personal_continuation as pc

_PUB_FIXTURES = json.loads(
    Path(__file__).resolve().parents[2].joinpath("fixtures/yansi_v2_publication_fixtures.json").read_text(
        encoding="utf-8"
    )
)
_STRICT_POLICY = {
    "schemaVersion": "business-answer-policy-v1",
    "mode": "strict_grounded",
}


def _clear_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        act.BUSINESS_PUBLIC_ONBOARDING_FLAG,
        act.BUSINESS_SIMPLE_CREATION_FLAG,
        act.BUSINESS_DIRECT_PUBLICATION_FLAG,
        act.FLEXIBLE_LIVE_ANSWERS_FLAG,
        act.ADAPTIVE_RETRIEVAL_FLAG,
        act.PERSONAL_CONTINUATION_FLAG,
        act.V21_WRITER_FLAG,
        act.BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS,
        act.BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS,
    ):
        monkeypatch.delenv(name, raising=False)


def test_all_activation_flags_default_false(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_flags(monkeypatch)
    snap = act.activation_isolation_snapshot()
    assert snap == {
        act.BUSINESS_PUBLIC_ONBOARDING_FLAG: False,
        act.BUSINESS_SIMPLE_CREATION_FLAG: False,
        act.BUSINESS_DIRECT_PUBLICATION_FLAG: False,
        act.FLEXIBLE_LIVE_ANSWERS_FLAG: False,
        act.ADAPTIVE_RETRIEVAL_FLAG: False,
        act.PERSONAL_CONTINUATION_FLAG: False,
        act.V21_WRITER_FLAG: False,
        act.BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS: 0,
        act.BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS: 0,
    }
    assert simple.BUSINESS_SIMPLE_CREATION_ENABLED is False
    assert direct.BUSINESS_DIRECT_PUBLICATION_ENABLED is False
    assert onboarding.BUSINESS_PUBLIC_ONBOARDING_ENABLED is False
    assert dual.FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert adaptive.ADAPTIVE_RETRIEVAL_ENABLED is False
    assert pc.YANSI_PERSONAL_CONTINUATION_PERSISTENCE_ENABLED is False
    assert schema_pub.V21_WRITER_ACTIVATION_ENABLED is False
    assert act.business_final_ux_backend_ready() is False


def test_invalid_flag_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_flags(monkeypatch)
    monkeypatch.setenv(act.BUSINESS_DIRECT_PUBLICATION_FLAG, "maybe")
    with pytest.raises(act.ActivationConfigurationError) as exc:
        act.business_direct_publication_enabled()
    assert exc.value.flag_name == act.BUSINESS_DIRECT_PUBLICATION_FLAG
    with pytest.raises(Exception):
        direct.assert_direct_publication_enabled(allow_fixture=False)


def test_valid_business_activation_combination(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_flags(monkeypatch)
    monkeypatch.setenv(act.BUSINESS_SIMPLE_CREATION_FLAG, "true")
    monkeypatch.setenv(act.BUSINESS_DIRECT_PUBLICATION_FLAG, "1")
    assert act.business_final_ux_backend_ready() is True
    assert simple.BUSINESS_SIMPLE_CREATION_ENABLED is True
    assert direct.BUSINESS_DIRECT_PUBLICATION_ENABLED is True
    # Independent flags remain off.
    assert dual.FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert schema_pub.V21_WRITER_ACTIVATION_ENABLED is False


def test_missing_final_ux_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_flags(monkeypatch)
    monkeypatch.setenv(act.BUSINESS_SIMPLE_CREATION_FLAG, "true")
    assert act.business_final_ux_backend_ready() is False
    with pytest.raises(act.ActivationConfigurationError) as exc:
        act.validate_activation_combination(require_final_ux=True)
    assert exc.value.code == "missing_activation_dependency"


def test_per_tenant_final_ux_rollout_allowlists(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_flags(monkeypatch)
    business_id = "11111111-1111-1111-1111-111111111111"
    owner_id = "22222222-2222-2222-2222-222222222222"
    business = SimpleNamespace(
        id=business_id,
        owner_id=owner_id,
        product_kind="business",
        status="active",
    )
    monkeypatch.setenv(act.BUSINESS_SIMPLE_CREATION_FLAG, "true")
    monkeypatch.setenv(act.BUSINESS_DIRECT_PUBLICATION_FLAG, "true")
    assert act.business_final_ux_rollout_eligible(business) is False
    monkeypatch.setenv(act.BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS, business_id)
    assert act.business_final_ux_rollout_eligible(business) is True
    monkeypatch.delenv(act.BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS, raising=False)
    monkeypatch.setenv(act.BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS, owner_id)
    assert act.business_final_ux_rollout_eligible(business) is True


def test_per_tenant_rollout_rejects_unclassified_inactive_or_invalid(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_flags(monkeypatch)
    monkeypatch.setenv(act.BUSINESS_SIMPLE_CREATION_FLAG, "true")
    monkeypatch.setenv(act.BUSINESS_DIRECT_PUBLICATION_FLAG, "true")
    monkeypatch.setenv(
        act.BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS,
        "not-a-uuid",
    )
    with pytest.raises(act.ActivationConfigurationError) as exc:
        act.activation_isolation_snapshot()
    assert exc.value.flag_name == act.BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS
    monkeypatch.setenv(
        act.BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS,
        "11111111-1111-1111-1111-111111111111",
    )
    unclassified = SimpleNamespace(
        id="11111111-1111-1111-1111-111111111111",
        owner_id="22222222-2222-2222-2222-222222222222",
        product_kind=None,
        status="active",
    )
    inactive = SimpleNamespace(
        id="11111111-1111-1111-1111-111111111111",
        owner_id="22222222-2222-2222-2222-222222222222",
        product_kind="business",
        status="archived",
    )
    assert act.business_final_ux_rollout_eligible(unclassified) is False
    assert act.business_final_ux_rollout_eligible(inactive) is False


def test_v21_writer_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_flags(monkeypatch)
    node = "00000000-0000-0000-0000-000000000001"
    manifest = {"blocks": [copy.deepcopy(_PUB_FIXTURES["validImageManifest"]["blocks"][0])]}
    with pytest.raises(pub.YansiV2ContractError) as exc:
        pub.build_contract_v21(
            node_id=node,
            response_policy="grounded",
            content_kind="image",
            content_manifest=manifest,
            publication_version=1,
            answer_policy=_STRICT_POLICY,
            allow_inactive_writer=False,
        )
    assert exc.value.code == "yansi_v2_writer_inactive"

    monkeypatch.setenv(act.V21_WRITER_FLAG, "true")
    sealed = pub.build_contract_v21(
        node_id=node,
        response_policy="grounded",
        content_kind="image",
        content_manifest=manifest,
        publication_version=1,
        knowledge_bundle_version_ref="kb-ref-1",
        knowledge_bundle_hash="a" * 64,
        answer_policy=_STRICT_POLICY,
        allow_inactive_writer=False,
    )
    assert sealed["contractVersion"]


def test_flexible_and_strict_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_flags(monkeypatch)
    assert dual.flexible_live_answers_allowed("flexible_grounded") is False
    assert dual.flexible_live_answers_allowed("strict_grounded") is False
    monkeypatch.setenv(act.FLEXIBLE_LIVE_ANSWERS_FLAG, "true")
    assert dual.flexible_live_answers_allowed("flexible_grounded") is True
    assert dual.flexible_live_answers_allowed("strict_grounded") is False


def test_adaptive_and_continuation_gates(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_flags(monkeypatch)
    assert adaptive.ADAPTIVE_RETRIEVAL_ENABLED is False
    assert pc.YANSI_PERSONAL_CONTINUATION_PERSISTENCE_ENABLED is False
    monkeypatch.setenv(act.ADAPTIVE_RETRIEVAL_FLAG, "true")
    monkeypatch.setenv(act.PERSONAL_CONTINUATION_FLAG, "true")
    assert adaptive.ADAPTIVE_RETRIEVAL_ENABLED is True
    assert pc.YANSI_PERSONAL_CONTINUATION_PERSISTENCE_ENABLED is True
