"""08A.8A.5 — PostgreSQL shared slug compatibility + business-direct integrity."""
from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm.attributes import flag_modified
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
from backend.services import business_direct_publication as direct
from backend.services import business_simple_creation as simple
from backend.services import production_auth as auth
from backend.services import tenant_provisioning as tp
from backend.services.business_yansi.product_authorization import PRODUCT_BUSINESS
from backend.services.business_yansi.video_authority import update_brand_verification
from backend.services.yansi import conversation_draft_v2 as drafts
from backend.services.yansi.publish_conversation_v2 import publish_approved_conversation_v2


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
    schema = "f5s_" + uuid.uuid4().hex[:10]
    engine = create_async_engine(
        url,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
        pool_size=4,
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
        yield Session, engine, schema
    finally:
        async with engine.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))
        await engine.dispose()


def _turns():
    return [{"stepIndex": 1, "question": "Bir?", "answer": "Bir."}]


async def _seed_business(db) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"f5-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="F5 Biz",
        slug=f"f5b-{uuid.uuid4().hex[:6]}",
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


async def _seed_unclassified(db) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"f5u-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="F5 Legacy",
        slug=f"f5l-{uuid.uuid4().hex[:6]}",
    )
    await db.commit()
    business = provisioned.business
    business.product_kind = None
    business.product_revision = None
    await db.commit()
    await update_brand_verification(
        db, business.id, verified=True, official=False, status="active"
    )
    await db.refresh(business)
    return SimpleNamespace(owner=owner, business=business, claims={"user_id": str(owner.id)})


async def _approve_shared_draft(db, seeded, *, title: str):
    created = await drafts.create_conversation_draft_v2(
        db,
        business_id=str(seeded.business.id),
        actor_user_id=str(seeded.owner.id),
        title=title,
        turns=_turns(),
        commit=True,
    )
    reviewed = await drafts.transition_conversation_draft_v2(
        db,
        business_id=str(seeded.business.id),
        actor_user_id=str(seeded.owner.id),
        draft_id=created["id"],
        target="review",
        expected_revision=int(created["revision"]),
        commit=True,
    )
    approved = await drafts.transition_conversation_draft_v2(
        db,
        business_id=str(seeded.business.id),
        actor_user_id=str(seeded.owner.id),
        draft_id=created["id"],
        target="approved",
        expected_revision=int(reviewed["revision"]),
        approval_note="legacy shared",
        commit=True,
    )
    return approved


@pytest.mark.asyncio
async def test_pg_shared_1_and_64_char_slug(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")
    from backend.services.yansi.publish_conversation_v2 import ConversationPublishV2Error

    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed_unclassified(db)
            for n, title in ((1, "One Char"), (64, "Max Char")):
                approved = await _approve_shared_draft(db, seeded, title=title)
                slug = ("a" if n == 1 else "s") * n
                result = await publish_approved_conversation_v2(
                    db,
                    business_id=str(seeded.business.id),
                    actor_user_id=str(seeded.owner.id),
                    draft_id=str(approved["id"]),
                    expected_draft_revision=int(approved["revision"]),
                    slug=slug,
                    allow_inactive_v21_writer=True,
                )
                assert result["slug"] == slug
            with pytest.raises(ConversationPublishV2Error) as ei:
                approved = await _approve_shared_draft(db, seeded, title="Too Long")
                await publish_approved_conversation_v2(
                    db,
                    business_id=str(seeded.business.id),
                    actor_user_id=str(seeded.owner.id),
                    draft_id=str(approved["id"]),
                    expected_draft_revision=int(approved["revision"]),
                    slug="s" * 65,
                    allow_inactive_v21_writer=True,
                )
            assert ei.value.code == "invalid_publication_slug"


@pytest.mark.asyncio
async def test_pg_shared_legacy_automatic_slug(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")
    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed_unclassified(db)
            approved = await _approve_shared_draft(db, seeded, title="Auto Slug Title")
            result = await publish_approved_conversation_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                draft_id=str(approved["id"]),
                expected_draft_revision=int(approved["revision"]),
                slug="   ",
                allow_inactive_v21_writer=True,
            )
            assert result["slug"]
            assert result["slug"] != "   "
            assert len(result["slug"]) >= 2
            pubs = (await db.execute(select(YansiPublicationVersionV2))).scalars().all()
            assert len(pubs) == 1


@pytest.mark.asyncio
async def test_pg_business_direct_valid_and_replay(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    monkeypatch.setenv("BUSINESS_DIRECT_PUBLICATION_ENABLED", "true")
    monkeypatch.setenv("FLEXIBLE_LIVE_ANSWERS_ENABLED", "true")
    monkeypatch.setenv("V21_WRITER_ACTIVATION_ENABLED", "true")
    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")
    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed_business(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="BD Valid",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"bd-{uuid.uuid4().hex[:10]}"
            slug = f"bd-{uuid.uuid4().hex[:6]}"
            first = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=slug,
                idempotency_key=key,
                allow_fixture=True,
            )
            second = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=slug,
                idempotency_key=key,
                allow_fixture=True,
            )
            assert second["receiptId"] == first["receiptId"]
            assert second["contractHash"] == first["contractHash"]
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_pg_historical_malformed_still_conflicts(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    monkeypatch.setenv("BUSINESS_DIRECT_PUBLICATION_ENABLED", "true")
    monkeypatch.setenv("FLEXIBLE_LIVE_ANSWERS_ENABLED", "true")
    monkeypatch.setenv("V21_WRITER_ACTIVATION_ENABLED", "true")
    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")
    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed_business(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Hist",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"hm-{uuid.uuid4().hex[:10]}"
            slug = f"hm-{uuid.uuid4().hex[:6]}"
            first = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=slug,
                idempotency_key=key,
                allow_fixture=True,
            )
            receipt = await db.get(ProvisioningReceipt, uuid.UUID(first["receiptId"]))
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            receipt.request_digest = direct.direct_publish_request_digest_legacy(
                business_id=seeded.business.id,
                draft_id=str(draft["id"]),
                content_digest=str(row.content_digest or ""),
                confirmation_kind=direct.CREATOR_DIRECT_CONFIRMATION,
            )
            payload = dict(receipt.result_payload or {})
            payload["requestPublishTarget"] = {
                "slug": slug,
                "nodeId": "",
                "expectedCurrentVersion": None,
            }
            receipt.result_payload = payload
            flag_modified(receipt, "result_payload")
            await db.commit()
            with pytest.raises(HTTPException) as ei:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=int(draft["revision"]),
                    slug=slug,
                    node_id=None,
                    expected_current_version=None,
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert ei.value.detail == {"code": "direct_publish_idempotency_conflict"}
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1
