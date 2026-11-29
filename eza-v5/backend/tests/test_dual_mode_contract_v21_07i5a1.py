"""07I.5A.1 — Dual Mode publication contract v2.1 hash + reader safety."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from backend.core.schemas.yansi_v2_publication import (
    CONTRACT_VERSION,
    CONTRACT_VERSION_V21,
    V21_WRITER_ACTIVATION_ENABLED,
)
from backend.services.mirror_network import yansi_v2_contract as v2
from backend.services.yansi.conversation_draft_v2 import compute_draft_content_digest
from backend.services.yansi.publication_context import (
    PublicationContextError,
    verify_contract_integrity,
)

VECTORS = json.loads(
    Path(__file__).resolve().parents[2].joinpath("fixtures/dual_mode_07i5a1_hash_vectors.json").read_text(
        encoding="utf-8"
    )
)
PUB_FIXTURES = json.loads(
    Path(__file__).resolve().parents[2].joinpath("fixtures/yansi_v2_publication_fixtures.json").read_text(
        encoding="utf-8"
    )
)
NODE_ID = VECTORS["nodeId"]
MANIFEST_HASH = VECTORS["manifestHash"]
BUNDLE_HASH = VECTORS["knowledgeBundleHash"]


def _image_block():
    return copy.deepcopy(PUB_FIXTURES["validImageManifest"]["blocks"][0])


def test_legacy_v2_hash_golden_byte_for_byte():
    row = VECTORS["legacyOpenV2"]
    computed = v2.compute_contract_hash(
        node_id=NODE_ID,
        publication_version=row["publicationVersion"],
        response_policy=row["responsePolicy"],
        content_kind=row["contentKind"],
        manifest_hash=MANIFEST_HASH,
        knowledge_bundle_version_ref=row["knowledgeBundleVersionRef"],
    )
    assert computed == row["contractHash"]


def test_legacy_draft_digest_golden_unchanged():
    draft = VECTORS["legacyDraftDigest"]
    digest = compute_draft_content_digest(
        title=draft["title"],
        summary=draft["summary"],
        turns=draft["turns"],
        knowledge_source_pins=draft["knowledgeSourcePins"],
        knowledge_notes=draft["knowledgeNotes"],
        cover_asset_id=draft["coverAssetId"],
        cover_asset_revision=draft["coverAssetRevision"],
    )
    assert digest == draft["contentDigest"]


def test_v21_policy_change_changes_hash():
    strict = VECTORS["v21StrictGrounded"]
    flexible = VECTORS["v21FlexibleGrounded"]
    h_strict = v2.compute_contract_hash_v21(
        node_id=NODE_ID,
        publication_version=1,
        response_policy="grounded",
        content_kind="image",
        manifest_hash=MANIFEST_HASH,
        knowledge_bundle_version_ref="kb-ref-1",
        knowledge_bundle_hash=BUNDLE_HASH,
        answer_policy=strict["answerPolicy"],
    )
    h_flex = v2.compute_contract_hash_v21(
        node_id=NODE_ID,
        publication_version=1,
        response_policy="grounded",
        content_kind="image",
        manifest_hash=MANIFEST_HASH,
        knowledge_bundle_version_ref="kb-ref-1",
        knowledge_bundle_hash=BUNDLE_HASH,
        answer_policy=flexible["answerPolicy"],
    )
    assert h_strict == strict["contractHash"]
    assert h_flex == flexible["contractHash"]
    assert h_strict != h_flex


def test_v21_policy_tampering_rejected():
    sealed = v2.build_contract_v21(
        node_id=NODE_ID,
        response_policy="grounded",
        content_kind="image",
        content_manifest={"blocks": [_image_block()]},
        publication_version=1,
        knowledge_bundle_version_ref="kb-ref-1",
        knowledge_bundle_hash=BUNDLE_HASH,
        answer_policy=VECTORS["v21StrictGrounded"]["answerPolicy"],
        allow_inactive_writer=True,
    )
    tampered = dict(sealed)
    tampered["answerPolicy"] = {
        "schemaVersion": "business-answer-policy-v1",
        "mode": "flexible_grounded",
    }
    with pytest.raises(v2.YansiV2ContractError) as err:
        v2.validate_contract(tampered)
    assert err.value.code == "yansi_v2_contract_hash_mismatch"


def test_v21_missing_answer_policy_rejected():
    raw = {
        "contractVersion": CONTRACT_VERSION_V21,
        "nodeId": NODE_ID,
        "responsePolicy": "grounded",
        "contentKind": "image",
        "contentManifest": {"blocks": [_image_block()]},
        "manifestHash": "a" * 64,
        "contractHash": "b" * 64,
        "knowledgeBundleVersionRef": "kb-ref-1",
        "knowledgeBundleHash": BUNDLE_HASH,
        "publicationVersion": 1,
    }
    with pytest.raises(v2.YansiV2ContractError) as err:
        v2.validate_contract(raw, expect_hashes=False)
    assert err.value.code in {
        "yansi_v2_answer_policy_required",
        "yansi_v2_answer_policy_invalid",
        "yansi_v2_invalid_contract",
    }


def test_v21_writer_inactive_by_default():
    assert V21_WRITER_ACTIVATION_ENABLED is False
    with pytest.raises(v2.YansiV2ContractError) as err:
        v2.build_contract_v21(
            node_id=NODE_ID,
            response_policy="open",
            content_kind="image",
            content_manifest={"blocks": [_image_block()]},
            publication_version=1,
            answer_policy=VECTORS["v21FlexibleGrounded"]["answerPolicy"],
        )
    assert err.value.code == "yansi_v2_writer_inactive"


def test_unknown_contract_never_falls_to_v1():
    with pytest.raises(v2.YansiV2ContractError) as err:
        v2.parse_publication_payload(PUB_FIXTURES["invalidUnknownContractVersion"])
    assert err.value.code == "yansi_v2_unknown_contract_version"
    assert v2.is_v2_contract_marker({"contractVersion": CONTRACT_VERSION_V21}) is True
    assert v2.is_v2_contract_marker({"contractVersion": "yansi-publication-v9"}) is False


def test_v21_reader_accepts_valid_envelope():
    sealed = v2.build_contract_v21(
        node_id=NODE_ID,
        response_policy="grounded",
        content_kind="image",
        content_manifest={"blocks": [_image_block()]},
        publication_version=1,
        knowledge_bundle_version_ref="kb-ref-1",
        knowledge_bundle_hash=BUNDLE_HASH,
        answer_policy=VECTORS["v21StrictGrounded"]["answerPolicy"],
        allow_inactive_writer=True,
    )
    parsed = v2.parse_publication_payload(sealed)
    assert parsed["contractVersion"] == CONTRACT_VERSION_V21
    assert parsed["answerPolicy"]["mode"] == "strict_grounded"
    row = v2.version_row_from_contract(sealed)
    assert row["answer_policy"]["mode"] == "strict_grounded"
    assert row["contract_version"] == CONTRACT_VERSION_V21


def test_verify_integrity_v2_and_v21():
    legacy = v2.build_contract(
        node_id=NODE_ID,
        response_policy="open",
        content_kind="image",
        content_manifest={"blocks": [_image_block()]},
        publication_version=1,
    )
    verify_contract_integrity(
        {
            "node_id": legacy["nodeId"],
            "publication_version": legacy["publicationVersion"],
            "contract_version": legacy["contractVersion"],
            "response_policy": legacy["responsePolicy"],
            "content_kind": legacy["contentKind"],
            "content_manifest": legacy["contentManifest"],
            "manifest_hash": legacy["manifestHash"],
            "contract_hash": legacy["contractHash"],
            "knowledge_bundle_version_ref": legacy.get("knowledgeBundleVersionRef"),
            "answer_policy": None,
        }
    )

    sealed = v2.build_contract_v21(
        node_id=NODE_ID,
        response_policy="grounded",
        content_kind="image",
        content_manifest={"blocks": [_image_block()]},
        publication_version=2,
        knowledge_bundle_version_ref="kb-ref-1",
        knowledge_bundle_hash=BUNDLE_HASH,
        answer_policy=VECTORS["v21FlexibleGrounded"]["answerPolicy"],
        allow_inactive_writer=True,
    )
    verify_contract_integrity(
        {
            "node_id": sealed["nodeId"],
            "publication_version": sealed["publicationVersion"],
            "contract_version": sealed["contractVersion"],
            "response_policy": sealed["responsePolicy"],
            "content_kind": sealed["contentKind"],
            "content_manifest": sealed["contentManifest"],
            "manifest_hash": sealed["manifestHash"],
            "contract_hash": sealed["contractHash"],
            "knowledge_bundle_version_ref": sealed.get("knowledgeBundleVersionRef"),
            "answer_policy": sealed["answerPolicy"],
        },
        knowledge_bundle_hash=BUNDLE_HASH,
    )


def test_v21_integrity_without_policy_fails():
    sealed = v2.build_contract_v21(
        node_id=NODE_ID,
        response_policy="grounded",
        content_kind="image",
        content_manifest={"blocks": [_image_block()]},
        publication_version=1,
        knowledge_bundle_version_ref="kb-ref-1",
        knowledge_bundle_hash=BUNDLE_HASH,
        answer_policy=VECTORS["v21StrictGrounded"]["answerPolicy"],
        allow_inactive_writer=True,
    )
    with pytest.raises(PublicationContextError) as err:
        verify_contract_integrity(
            {
                "node_id": sealed["nodeId"],
                "publication_version": sealed["publicationVersion"],
                "contract_version": sealed["contractVersion"],
                "response_policy": sealed["responsePolicy"],
                "content_kind": sealed["contentKind"],
                "content_manifest": sealed["contentManifest"],
                "manifest_hash": sealed["manifestHash"],
                "contract_hash": sealed["contractHash"],
                "knowledge_bundle_version_ref": sealed.get("knowledgeBundleVersionRef"),
                "answer_policy": None,
            },
            knowledge_bundle_hash=BUNDLE_HASH,
        )
    assert err.value.code == "answer_policy_required"


def test_build_contract_still_emits_v2_only():
    built = v2.build_contract(
        node_id=NODE_ID,
        response_policy="open",
        content_kind="image",
        content_manifest={"blocks": [_image_block()]},
        publication_version=1,
    )
    assert built["contractVersion"] == CONTRACT_VERSION
    assert "answerPolicy" not in built
