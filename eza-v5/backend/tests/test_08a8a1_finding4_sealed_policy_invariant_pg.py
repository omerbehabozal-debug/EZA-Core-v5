"""08A.8A.1 Finding 4 — shared sealed policy invariant (real PostgreSQL)."""
from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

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
from backend.routers import yansi_v2 as yansi_routes
from backend.services import business_direct_publication as direct
from backend.services import business_simple_creation as simple
from backend.services import production_auth as auth
from backend.services import tenant_provisioning as tp
from backend.services.business_yansi.product_authorization import PRODUCT_BUSINESS
from backend.services.business_yansi.video_authority import update_brand_verification
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.yansi import conversation_draft_v2 as drafts
from backend.services.yansi.public_read import read_public_v2_publication
from backend.services.yansi.publish_conversation_v2 import (
    ConversationPublishV2Error,
    publish_approved_conversation_v2,
)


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
        pytest.skip("BLOCKED: disposable PostgreSQL yok")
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
    schema = "f4b_" + uuid.uuid4().hex[:10]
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


async def _seed(db) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"f4b-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Seal Biz",
        slug=f"sb-{uuid.uuid4().hex[:6]}",
        product_kind=PRODUCT_BUSINESS,
        product_revision=1,
    )
    await db.commit()
    business = provisioned.business
    await update_brand_verification(
        db, business.id, verified=True, official=False, status="active"
    )
    await db.refresh(business)
    os.environ["BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS"] = str(business.id)
    return SimpleNamespace(owner=owner, business=business, claims={"user_id": str(owner.id)})


@pytest.fixture(autouse=True)
def _activation_env(monkeypatch):
    monkeypatch.setenv("BUSINESS_SIMPLE_CREATION_ENABLED", "true")
    monkeypatch.setenv("BUSINESS_DIRECT_PUBLICATION_ENABLED", "true")
    monkeypatch.setenv("V21_WRITER_ACTIVATION_ENABLED", "true")
    monkeypatch.setenv("FLEXIBLE_LIVE_ANSWERS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_RAG_ENABLED", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_RAG_ANSWERS_ENABLED", "true")


@pytest.mark.asyncio
async def test_business_cannot_seal_legacy_v2_via_shared_publish():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Alt Entry",
                turns=[
                    {
                        "stepIndex": 1,
                        "question": "Garanti nedir?",
                        "answer": "WX-100 garantisi iki yildir.",
                    }
                ],
                allow_fixture=True,
            )
            # Approve via authorized direct adapter transitions.
            await drafts.transition_conversation_draft_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                draft_id=draft["id"],
                target="review",
                expected_revision=int(draft["revision"]),
                commit=False,
                via_product_adapter="business_direct",
            )
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            await drafts.transition_conversation_draft_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                draft_id=draft["id"],
                target="approved",
                expected_revision=int(row.revision),
                approval_note="creator_direct_confirmation",
                commit=True,
                via_product_adapter="business_direct",
            )
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            with pytest.raises(ConversationPublishV2Error) as raised:
                await publish_approved_conversation_v2(
                    db,
                    business_id=str(seeded.business.id),
                    actor_user_id=str(seeded.owner.id),
                    draft_id=str(row.id),
                    expected_draft_revision=int(row.revision),
                    slug=f"alt-{uuid.uuid4().hex[:6]}",
                    seal_answer_policy=None,  # would seal legacy V2
                    via_product_adapter=None,  # shared entry
                )
            assert raised.value.code == "business_requires_direct_adapter_or_v21_policy"
            assert (
                await db.execute(select(YansiPublicationVersionV2))
            ).scalars().first() is None


@pytest.mark.asyncio
async def test_direct_v21_policy_persisted_and_public_answer_attribution(monkeypatch):
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Pinned Policy",
                turns=[
                    {
                        "stepIndex": 1,
                        "question": "Garanti nedir?",
                        "answer": "WX-100 garantisi iki yildir ve dogal malzemeler kullanilir.",
                    }
                ],
                allow_fixture=True,
            )
            slug = f"pin-{uuid.uuid4().hex[:6]}"
            out = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=slug,
                idempotency_key=f"pin-{uuid.uuid4().hex[:10]}",
                allow_fixture=True,
            )
            assert out["contractVersion"] == "yansi-publication-v2.1"
            row = (
                await db.execute(
                    select(YansiPublicationVersionV2).where(
                        YansiPublicationVersionV2.publication_version
                        == out["publicationVersion"]
                    )
                )
            ).scalar_one()
            assert row.answer_policy["mode"] == "flexible_grounded"
            pub.validate_contract(
                {
                    "contractVersion": row.contract_version,
                    "nodeId": str(row.node_id),
                    "responsePolicy": row.response_policy,
                    "contentKind": row.content_kind,
                    "contentManifest": row.content_manifest,
                    "manifestHash": row.manifest_hash,
                    "contractHash": row.contract_hash,
                    "knowledgeBundleVersionRef": row.knowledge_bundle_version_ref,
                    "knowledgeBundleHash": out["bundleHash"],
                    "publicationVersion": row.publication_version,
                    "answerPolicy": row.answer_policy,
                    "approvalMetadata": row.approval_metadata,
                }
            )
            public = await read_public_v2_publication(
                db, slug=slug, publication_version=out["publicationVersion"]
            )
            assert public["public"]["contract"]["answerPolicy"]["mode"] == "flexible_grounded"

            async def _db():
                async with Session() as session:
                    yield session

            app = FastAPI()
            app.include_router(yansi_routes.router)
            app.dependency_overrides[yansi_routes.get_db] = _db

            async def fake_answer(*args, **kwargs):
                return {
                    "status": "answered",
                    "assistant_answer": "Marka kaynagina gore WX-100 garantisi iki yildir.",
                    "display_sources": [],
                    "answerPolicyMode": "flexible_grounded",
                    "yansi_v2_grounded": False,
                    "segments": [
                        {
                            "kind": "brand",
                            "text": "WX-100 garantisi iki yildir.",
                            "attribution": "Marka tarafından sağlanan bilgi",
                            "sources": [],
                        },
                        {
                            "kind": "general_ai",
                            "text": "Genel olarak garantiler ureticiye gore degisir.",
                            "attribution": "Genel yapay zekâ bilgisi",
                            "sources": [],
                        },
                    ],
                    "reason": "brand_supported",
                }

            monkeypatch.setattr(
                "backend.routers.yansi_v2.answer_yansi_v2_continuation",
                fake_answer,
            )
            async with httpx.AsyncClient(app=app, base_url="http://test") as client:
                ans = await client.post(
                    f"/api/business-yansi/v2/public/{slug}/answer",
                    json={
                        "question": "Garanti nedir?",
                        "publicationVersion": out["publicationVersion"],
                    },
                )
            assert ans.status_code == 200, ans.text
            body = ans.json()
            assert body["answerPolicyMode"] == "flexible_grounded"
            assert body["segments"][0]["kind"] == "brand"
            assert body["segments"][1]["kind"] == "general_ai"
