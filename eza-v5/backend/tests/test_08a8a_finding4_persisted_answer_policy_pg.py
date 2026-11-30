"""08A.8A Finding 4 — persisted V2.1 policy + public answer attribution (PostgreSQL)."""
from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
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
from backend.services.yansi.public_read import read_public_v2_publication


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
    schema = "f4pol_" + uuid.uuid4().hex[:10]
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
        db, email=f"f4-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Policy Biz",
        slug=f"pol-{uuid.uuid4().hex[:6]}",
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
async def test_writer_off_rejects_business_flexible_before_mutation(monkeypatch):
    monkeypatch.setenv("V21_WRITER_ACTIVATION_ENABLED", "false")
    monkeypatch.delenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", raising=False)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="No Writer",
                turns=[
                    {
                        "stepIndex": 1,
                        "question": "Garanti nedir?",
                        "answer": "WX-100 garantisi iki yildir.",
                    }
                ],
                allow_fixture=True,
            )
            with pytest.raises(HTTPException) as raised:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=int(draft["revision"]),
                    slug=f"nowriter-{uuid.uuid4().hex[:6]}",
                    allow_fixture=False,
                )
            assert raised.value.detail == {
                "code": "v21_writer_required_for_business_flexible"
            }
            assert (
                await db.execute(select(YansiPublicationVersionV2))
            ).scalars().first() is None


@pytest.mark.asyncio
async def test_v21_flexible_publish_public_read_and_answer_http(monkeypatch):
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Flexible Seal",
                turns=[
                    {
                        "stepIndex": 1,
                        "question": "Garanti nedir?",
                        "answer": "WX-100 garantisi iki yildir ve dogal malzemeler kullanilir.",
                    }
                ],
                allow_fixture=True,
            )
            slug = f"flex-{uuid.uuid4().hex[:6]}"
            out = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=slug,
                idempotency_key=f"flex-{uuid.uuid4().hex[:10]}",
                allow_fixture=True,
            )
            assert out["contractVersion"] == "yansi-publication-v2.1"
            assert out["answerPolicyMode"] == "flexible_grounded"
            assert out["public"]["contract"]["contractVersion"] == "yansi-publication-v2.1"
            assert out["public"]["contract"]["answerPolicy"]["mode"] == "flexible_grounded"

            row = (
                await db.execute(
                    select(YansiPublicationVersionV2).where(
                        YansiPublicationVersionV2.publication_version
                        == out["publicationVersion"]
                    )
                )
            ).scalar_one()
            assert row.contract_version == "yansi-publication-v2.1"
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
            contract = public["public"]["contract"]
            assert contract["contractVersion"] == "yansi-publication-v2.1"
            assert contract["answerPolicy"]["mode"] == "flexible_grounded"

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
            assert isinstance(body["segments"], list)
            assert body["segments"][0]["kind"] == "brand"
            assert body["segments"][1]["kind"] == "general_ai"
            assert "locator" not in str(body).lower()
