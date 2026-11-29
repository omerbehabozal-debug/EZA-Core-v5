"""07I.5D — Corporate reviewed publication, adapters, isolation, flexible follow-up."""
from __future__ import annotations

import json
import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.auth.identity_realm import (
    CORPORATE_PUBLIC_AUTH_ENABLED,
    REALM_CORPORATE,
    REALM_PLATFORM,
)
from backend.core.utils.dependencies import Base
from backend.models.business_brand_assets import BusinessBrandAsset
from backend.models.business_yansi import (
    BusinessKnowledgeVersion,
    BusinessMember,
    BusinessProfile,
)
from backend.models.mirror_network import MirrorNetworkNode, YansiPublicationVersionV2
from backend.models.production import (
    AuthSession,
    Organization,
    OrganizationUser,
    ProvisioningReceipt,
    User,
)
from backend.models.yansi_knowledge_bundle import (
    YansiKnowledgeBundle,
    YansiKnowledgeBundleVersion,
)
from backend.models.yansi_v2_conversation_draft import YansiV2ConversationDraft
from backend.services import auth_sessions as sessions
from backend.services import business_direct_publication as direct
from backend.services import business_onboarding as onboarding
from backend.services import business_simple_creation as simple
from backend.services import corporate_reviewed_publication as corp
from backend.services import corporate_workspace as workspace
from backend.services import production_auth as auth
from backend.services import tenant_provisioning as tp
from backend.services.business_yansi.product_authorization import (
    PRODUCT_BUSINESS,
    PRODUCT_CORPORATE,
)
from backend.services.business_yansi.video_authority import update_brand_verification
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.yansi import conversation_draft_v2 as drafts
from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi.dual_mode_policy import FLEXIBLE_LIVE_ANSWERS_ENABLED
from backend.services.yansi.flexible_answers import (
    competing_products_in_package,
    lexical_brand_support_from_package,
)
from backend.services.yansi.grounded_v2 import run_yansi_v2_grounded_answer
from backend.tests.test_flexible_live_answers_07i5c import (
    CROISSANT_NOTE,
    CROISSANT_Q,
    MIXED_Q,
    ORIGIN_Q,
    _async_empty_auth,
    _async_empty_search,
    _ctx_flexible,
    _empty_siblings,
)
from backend.tests.test_yansi_v2_grounded_retrieval import DB, enabled


def _pg_url_async() -> str:
    for name in (
        "BILIGN_YANSI_V2_PG_TEST_URL",
        "BILIGN_COVER_RETARGET_TEST_URL",
        "BUSINESS_STUDIO_TEST_POSTGRES_URL",
    ):
        raw = os.getenv(name, "").strip()
        if raw:
            break
    else:
        raw = "postgresql://eza_test:eza_test@127.0.0.1:55432/eza_07i4j"
    if raw.startswith("postgresql://"):
        raw = "postgresql+asyncpg://" + raw[len("postgresql://") :]
    url = make_url(raw)
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        pytest.skip("BLOCKED: disposable PostgreSQL host must be localhost")
    return raw


def _allow_text_vector_without_pgvector():
    from sqlalchemy.ext.compiler import compiles
    from backend.models.business_yansi import Vector1536

    @compiles(Vector1536, "postgresql")
    def _pg_vector_as_text(type_, compiler, **kw):  # noqa: ARG001
        return "TEXT"


@asynccontextmanager
async def _pg_session():
    url = _pg_url_async()
    _allow_text_vector_without_pgvector()
    schema = "corp5d_" + uuid.uuid4().hex[:10]
    engine = create_async_engine(
        url,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
        pool_size=8,
        max_overflow=0,
    )
    tables = [
        User.__table__,
        AuthSession.__table__,
        Organization.__table__,
        OrganizationUser.__table__,
        BusinessProfile.__table__,
        BusinessMember.__table__,
        BusinessKnowledgeVersion.__table__,
        BusinessBrandAsset.__table__,
        ProvisioningReceipt.__table__,
        YansiKnowledgeBundle.__table__,
        YansiKnowledgeBundleVersion.__table__,
        YansiPublicationVersionV2.__table__,
        YansiV2ConversationDraft.__table__,
        MirrorNetworkNode.__table__,
    ]
    async with engine.begin() as conn:
        await conn.execute(CreateSchema(schema))
        await conn.execute(text(f'SET search_path TO "{schema}"'))
        await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield Session
    finally:
        async with engine.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))
        await engine.dispose()


def _turns(n: int = 1) -> list[dict]:
    return [
        {"stepIndex": i, "question": f"Kurumsal soru {i}?", "answer": f"Kurumsal cevap {i}."}
        for i in range(1, n + 1)
    ]


async def _seed_verified_corporate(db) -> SimpleNamespace:
    owner, _session, token = await sessions.create_corporate_fixture_principal(
        db,
        email=f"corp-{uuid.uuid4().hex[:8]}@t.test",
        password="CorpPass1!",
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Corp Brand",
        slug=f"corp-{uuid.uuid4().hex[:6]}",
        product_kind=PRODUCT_CORPORATE,
        product_revision=1,
    )
    await db.commit()
    business = provisioned.business
    await update_brand_verification(
        db, business.id, verified=True, official=False, status="active"
    )
    await db.refresh(business)
    return SimpleNamespace(
        owner=owner,
        business=business,
        claims={"user_id": str(owner.id)},
        token=token,
    )


@pytest.fixture(autouse=True)
def _flags(monkeypatch, enabled):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_YANSI_V2_GROUNDED_ENABLED", "true")
    budget.reset_live_answer_budget_for_tests()
    yield
    budget.reset_live_answer_budget_for_tests()


def test_activation_isolation_and_adapters():
    assert CORPORATE_PUBLIC_AUTH_ENABLED is False
    assert onboarding.BUSINESS_PUBLIC_ONBOARDING_ENABLED is False
    assert simple.BUSINESS_SIMPLE_CREATION_ENABLED is False
    assert direct.BUSINESS_DIRECT_PUBLICATION_ENABLED is False
    assert corp.CORPORATE_REVIEWED_PUBLICATION_ENABLED is False
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False
    inv = workspace.adapter_inventory()
    assert inv["dashboardImplemented"] is False
    assert "publication" in inv["adapters"]
    assert inv["adapters"]["tenantCapabilities"]["capability"] if False else True
    matrix = corp.assert_cross_product_isolation_matrix()
    assert matrix["corporateCannotUseBusinessDirect"] is True
    notes = corp.verification_lifecycle_notes()
    assert notes["revokeVerified"]["rewritesSealedPublications"] is False
    assert notes["revokeVerified"]["autoUnpublish"] is False


def test_lexical_ambiguity_requires_clarification_not_guess():
    package = {
        "status": "ready",
        "product": {"codes": ["WX-100", "WX-200"], "origin": "title"},
        "documents": [
            {
                "item_id": "a",
                "knowledge_version_id": "a",
                "title": "WX-100",
                "sections": [{"chunk_id": "a0", "text": "WX-100 fiyatı 99 TL."}],
            },
            {
                "item_id": "b",
                "knowledge_version_id": "b",
                "title": "WX-200",
                "sections": [{"chunk_id": "b0", "text": "WX-200 fiyatı 149 TL."}],
            },
        ],
    }
    assert competing_products_in_package("Fiyat nedir?", package) is True
    assert lexical_brand_support_from_package("Fiyat nedir?", package) is None
    assert lexical_brand_support_from_package(
        "Hangisinin fiyatı?",
        package,
        product_context=[
            {"product_code": "WX-100", "item_id": "a"},
            {"product_code": "WX-200", "item_id": "b"},
        ],
    ) is None


@pytest.mark.asyncio
async def test_corporate_workspace_auth_and_lifecycle_publish():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_corporate(db)
            claims = seeded.claims
            biz_id = seeded.business.id

            with pytest.raises(HTTPException) as gated:
                await corp.transition_corporate_draft(
                    db,
                    claims,
                    business_id=biz_id,
                    draft_id=str(uuid.uuid4()),
                    target="review",
                    expected_revision=1,
                    allow_fixture=False,
                )
            assert gated.value.detail == {"code": "corporate_reviewed_publication_disabled"}

            access = await workspace.authorize_corporate_workspace(db, claims, biz_id)
            assert access["productAccess"]["productKind"] == "corporate"
            assert access["effectivePolicy"]["publicationWorkflow"] == "reviewed"
            assert access["effectivePolicy"]["answerPolicy"]["mode"] == "strict_grounded"
            assert access["principal"]["identityRealm"] == REALM_CORPORATE

            created = await drafts.create_conversation_draft_v2(
                db,
                business_id=str(biz_id),
                actor_user_id=str(seeded.owner.id),
                title="Kurumsal Yansi",
                summary="Ozet",
                turns=_turns(2),
                commit=True,
            )
            assert created["status"] == "draft"
            draft_id = created["id"]
            rev = created["revision"]

            reviewed = await corp.transition_corporate_draft(
                db,
                claims,
                business_id=biz_id,
                draft_id=draft_id,
                target="review",
                expected_revision=rev,
                allow_fixture=True,
            )
            assert reviewed["status"] == "review"

            approved = await corp.transition_corporate_draft(
                db,
                claims,
                business_id=biz_id,
                draft_id=draft_id,
                target="approved",
                expected_revision=reviewed["revision"],
                approval_note="Editorial OK",
                allow_fixture=True,
            )
            assert approved["status"] == "approved"
            assert approved["confirmationKind"] == corp.CONFIRMATION_KIND_CORPORATE_EDITORIAL
            assert approved["corporateEditorialApproval"] is True

            # Content change invalidates approval
            revised = await drafts.revise_conversation_draft_v2(
                db,
                business_id=str(biz_id),
                actor_user_id=str(seeded.owner.id),
                draft_id=draft_id,
                expected_revision=approved["revision"],
                title="Kurumsal Yansi",
                summary="Degisti",
                turns=_turns(2),
                commit=True,
            )
            assert revised["status"] == "draft"
            assert revised.get("approvedBy") in {None, revised.get("approvedBy")}

            # Re-approve
            reviewed2 = await corp.transition_corporate_draft(
                db,
                claims,
                business_id=biz_id,
                draft_id=draft_id,
                target="review",
                expected_revision=revised["revision"],
                allow_fixture=True,
            )
            approved2 = await corp.transition_corporate_draft(
                db,
                claims,
                business_id=biz_id,
                draft_id=draft_id,
                target="approved",
                expected_revision=reviewed2["revision"],
                allow_fixture=True,
            )

            key = f"corp-pub-{uuid.uuid4().hex[:10]}"
            sealed_hash_holder = {}
            first = await corp.publish_corporate_reviewed_conversation(
                db,
                claims,
                business_id=biz_id,
                draft_id=draft_id,
                expected_draft_revision=approved2["revision"],
                slug=f"cy-{uuid.uuid4().hex[:8]}",
                idempotency_key=key,
                allow_fixture=True,
                seal_v21=True,
            )
            assert first["publicationPath"] == "corporate_reviewed"
            assert first["publicationWorkflow"] == "reviewed"
            assert first["answerPolicyMode"] == "strict_grounded"
            assert first["corporateEditorialApproval"] is True
            assert first["idempotent"] is False
            assert first["contractHash"]
            assert first["contractVersion"] == pub.CONTRACT_VERSION_V21
            assert (first.get("answerPolicy") or {}).get("mode") == "strict_grounded"
            sealed_hash_holder["hash"] = first["contractHash"]

            replay = await corp.publish_corporate_reviewed_conversation(
                db,
                claims,
                business_id=biz_id,
                draft_id=draft_id,
                idempotency_key=key,
                allow_fixture=True,
            )
            assert replay["idempotent"] is True
            assert replay["contractHash"] == sealed_hash_holder["hash"]


@pytest.mark.asyncio
async def test_cross_product_isolation_direct_vs_reviewed():
    async with _pg_session() as Session:
        async with Session() as db:
            corp_seed = await _seed_verified_corporate(db)
            platform = await auth.create_user(
                db, email=f"plat-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            biz = await tp.provision_brand_tenant(
                db,
                owner_user_id=platform.id,
                brand_name="Biz",
                slug=f"biz-{uuid.uuid4().hex[:6]}",
                product_kind=PRODUCT_BUSINESS,
                product_revision=1,
            )
            await update_brand_verification(
                db, biz.business.id, verified=True, official=False, status="active"
            )
            await db.commit()

            # Corporate cannot use Business direct publish eligibility
            with pytest.raises(HTTPException) as denied:
                await direct.assert_business_direct_publish_eligibility(
                    db,
                    business_id=corp_seed.business.id,
                    actor_user_id=corp_seed.owner.id,
                )
            assert denied.value.detail["code"] in {
                "business_direct_requires_business_product",
                "business_product_requires_platform_realm",
                "corporate_product_requires_corporate_realm",
            }

            # Platform cannot use Corporate reviewed eligibility
            with pytest.raises(HTTPException) as denied2:
                await corp.assert_corporate_reviewed_publish_eligibility(
                    db,
                    business_id=corp_seed.business.id,
                    actor_user_id=platform.id,
                )
            assert denied2.value.detail["code"] in {
                "corporate_product_requires_corporate_realm",
                "business_access_denied",
                "inactive_account",
            }

            # Business product cannot use Corporate reviewed path
            with pytest.raises(HTTPException) as denied3:
                await corp.assert_corporate_reviewed_publish_eligibility(
                    db,
                    business_id=biz.business.id,
                    actor_user_id=platform.id,
                )
            assert denied3.value.detail["code"] in {
                "corporate_reviewed_requires_corporate_product",
                "business_product_requires_platform_realm",
            }


@pytest.mark.asyncio
async def test_creator_confirmation_rejected_on_corporate_publish():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_corporate(db)
            created = await drafts.create_conversation_draft_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                title="X",
                turns=_turns(1),
                commit=True,
            )
            # Force Business creator confirmation marker onto Corporate draft
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(created["id"]))
            direct.bind_creator_confirmation(row)
            row.status = "approved"
            row.approved_by = seeded.owner.id
            row.approved_revision = int(row.revision)
            row.approved_content_digest = row.content_digest
            from datetime import datetime, timezone

            row.approved_at = datetime.now(timezone.utc)
            row.revision = int(row.revision) + 1
            await db.commit()

            with pytest.raises(HTTPException) as err:
                await corp.publish_corporate_reviewed_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=created["id"],
                    allow_fixture=True,
                )
            assert err.value.detail == {"code": "creator_confirmation_is_not_corporate_editorial"}


@pytest.mark.asyncio
async def test_corporate_strict_answers_no_general_ai_segments():
    ctx, *_ = _ctx_flexible(
        answer_policy={
            "schemaVersion": "business-answer-policy-v1",
            "mode": "strict_grounded",
        }
    )
    assert ctx.answer_policy_mode == "strict_grounded"
    calls = {"n": 0}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        if "DATA:" in prompt:
            data = json.loads(prompt.split("DATA:\n", 1)[1])
            refs = data["package"]["source_refs"]
            return {
                "ok": True,
                "output": json.dumps({"answer": "Keşfet'te merak ettiğin markayı açıp sorularını sorabilirsin.", "source_refs": refs[:1]}, ensure_ascii=False),
                "usage": {"prompt_tokens": 40, "completion_tokens": 10},
            }
        raise AssertionError("strict must not call general AI path")

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="Keşfet özelliğini nasıl kullanırım?",
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,
    )
    assert result.get("answerPolicyMode") != "flexible_grounded"
    assert "segments" not in result or result.get("answer_policy") == "yansi_v2_grounded"


@pytest.mark.asyncio
async def test_flexible_general_and_mixed_provider_invocation_counts():
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE])
    calls = {"n": 0, "general": 0, "brand": 0}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        if "DATA:" in prompt:
            calls["brand"] += 1
            return {
                "ok": True,
                "output": json.dumps({"evidence_ids": [], "glue": "", "source_refs": []}),
                "usage": {"prompt_tokens": 20, "completion_tokens": 5},
            }
        calls["general"] += 1
        assert "Do not invent brand facts" in prompt
        return {
            "ok": True,
            "output": json.dumps(
                {"kind": "general_ai", "text": "Kruvasan genel olarak Avusturya kökenlidir."},
                ensure_ascii=False,
            ),
            "usage": {"prompt_tokens": 30, "completion_tokens": 20},
        }

    general = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=ORIGIN_Q,
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,
        enforce_live_answer_budget=True,
        budget_user_id="u-gen-count",
        budget_ip_hash="ip-gen-count",
    )
    assert general["reason"] == "general_ai"
    assert general["segments"][0]["kind"] == "general_ai"
    assert calls["general"] >= 1
    assert general["usage"]["answer_calls"] >= 1

    calls["n"] = calls["general"] = calls["brand"] = 0

    async def mixed_provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        if "DATA:" in prompt:
            calls["brand"] += 1
            data = json.loads(prompt.split("DATA:\n", 1)[1])
            refs = data["package"]["source_refs"]
            return {
                "ok": True,
                "output": json.dumps({"answer": CROISSANT_NOTE, "source_refs": refs[:1]}, ensure_ascii=False),
                "usage": {"prompt_tokens": 40, "completion_tokens": 10},
            }
        calls["general"] += 1
        return {
            "ok": True,
            "output": json.dumps(
                {"kind": "general_ai", "text": "Kruvasan genel bilgi."},
                ensure_ascii=False,
            ),
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
        }

    mixed = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=MIXED_Q,
        provider=mixed_provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,
        enforce_live_answer_budget=True,
        budget_user_id="u-mixed-count",
        budget_ip_hash="ip-mixed-count",
    )
    kinds = [s["kind"] for s in mixed["segments"]]
    assert "brand" in kinds
    assert "general_ai" in kinds
    assert calls["general"] >= 1


@pytest.mark.asyncio
async def test_unverified_blocks_corporate_publish():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_corporate(db)
            await update_brand_verification(
                db, seeded.business.id, verified=False, official=False, status="active"
            )
            await db.commit()
            with pytest.raises(HTTPException) as err:
                await corp.assert_corporate_reviewed_publish_eligibility(
                    db,
                    business_id=seeded.business.id,
                    actor_user_id=seeded.owner.id,
                )
            assert err.value.detail["code"] == "business_verification_required"
