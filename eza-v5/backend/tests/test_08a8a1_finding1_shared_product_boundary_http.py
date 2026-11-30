"""08A.8A.1 Finding 1 — shared V2 product boundary + Business-direct write HTTP."""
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
from backend.services import auth_sessions as sessions
from backend.models.yansi_knowledge_bundle import (
    YansiKnowledgeBundle,
    YansiKnowledgeBundleVersion,
)
from backend.models.yansi_v2_conversation_draft import YansiV2ConversationDraft
from backend.routers import business_direct as biz_routes
from backend.routers import yansi_v2 as yansi_routes
from backend.services import business_simple_creation as simple
from backend.services import production_auth as auth
from backend.services import tenant_provisioning as tp
from backend.services.business_yansi.product_authorization import (
    PRODUCT_BUSINESS,
    PRODUCT_CORPORATE,
)
from backend.services.business_yansi.video_authority import update_brand_verification
from backend.services.yansi import conversation_draft_v2 as drafts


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
    schema = "f1b_" + uuid.uuid4().hex[:10]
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


async def _seed_business(db, *, enroll: bool = True) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"f1b-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Boundary Biz",
        slug=f"bb-{uuid.uuid4().hex[:6]}",
        product_kind=PRODUCT_BUSINESS,
        product_revision=1,
    )
    await db.commit()
    business = provisioned.business
    await update_brand_verification(
        db, business.id, verified=True, official=False, status="active"
    )
    await db.refresh(business)
    if enroll:
        os.environ["BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS"] = str(business.id)
    else:
        os.environ.pop("BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS", None)
        os.environ.pop("BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS", None)
    return SimpleNamespace(owner=owner, business=business, claims={"user_id": str(owner.id)})


async def _seed_unclassified(db) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"f1u-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Legacy Brand",
        slug=f"lg-{uuid.uuid4().hex[:6]}",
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


async def _seed_corporate(db) -> SimpleNamespace:
    owner, _session, _token = await sessions.create_corporate_fixture_principal(
        db,
        email=f"f1c-{uuid.uuid4().hex[:8]}@t.test",
        password="CorpPass1!",
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Corp Brand",
        slug=f"cb-{uuid.uuid4().hex[:6]}",
        product_kind=PRODUCT_CORPORATE,
        product_revision=1,
    )
    await db.commit()
    business = provisioned.business
    await update_brand_verification(
        db, business.id, verified=True, official=False, status="active"
    )
    await db.refresh(business)
    return SimpleNamespace(owner=owner, business=business, claims={"user_id": str(owner.id)})


def _enable(monkeypatch):
    monkeypatch.setenv("BUSINESS_SIMPLE_CREATION_ENABLED", "true")
    monkeypatch.setenv("BUSINESS_DIRECT_PUBLICATION_ENABLED", "true")
    monkeypatch.setenv("V21_WRITER_ACTIVATION_ENABLED", "true")
    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_RAG_ENABLED", "true")
    monkeypatch.setenv("FLEXIBLE_LIVE_ANSWERS_ENABLED", "true")


def _biz_app(Session, claims):
    app = FastAPI()
    app.include_router(biz_routes.router)

    async def _db():
        async with Session() as db:
            yield db

    app.dependency_overrides[biz_routes.get_db] = _db
    app.dependency_overrides[biz_routes.get_current_user] = lambda: claims
    return app


def _yansi_app(Session, claims):
    app = FastAPI()
    app.include_router(yansi_routes.router)

    async def _db():
        async with Session() as db:
            yield db

    app.dependency_overrides[yansi_routes.get_db] = _db
    app.dependency_overrides[yansi_routes.get_current_user] = lambda: claims
    return app


_TURNS = [{"stepIndex": 1, "question": "Nedir?", "answer": "Cevap burada yeterli."}]


@pytest.mark.asyncio
async def test_all_six_business_direct_writes_enrolled_http(monkeypatch):
    """All six Business direct write endpoints reachable under enrolled gates."""
    _enable(monkeypatch)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_business(db, enroll=True)
        app = _biz_app(Session, seeded.claims)
        bid = seeded.business.id
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            prepare = await client.post(
                f"/api/business-direct/{bid}/sources/prepare",
                json={
                    "creatorText": "Bu marka urunu dogal malzemelerle uretir ve garanti verir. " * 3,
                    "allowFixture": True,
                },
            )
            assert prepare.status_code == 200, prepare.text

            upload = await client.post(
                f"/api/business-direct/{bid}/sources/prepare-upload",
                data={
                    "creatorText": "Bu marka urunu dogal malzemelerle uretir ve garanti verir. " * 3,
                    "allowFixture": "true",
                },
            )
            assert upload.status_code == 200, upload.text

            draft = await client.post(
                f"/api/business-direct/{bid}/drafts",
                json={"title": "Direct Draft", "turns": _TURNS, "allowFixture": True},
            )
            assert draft.status_code == 200, draft.text
            draft_body = draft.json()

            from backend.services.yansi.conversation_draft_v2 import ConversationDraftV2Error

            async def _raise_missing_generation(*args, **kwargs):
                raise ConversationDraftV2Error("studio_generation_not_found")

            monkeypatch.setattr(
                "backend.services.business_simple_creation.proposals.apply_conversation_proposal_v2",
                _raise_missing_generation,
            )
            apply = await client.post(
                f"/api/business-direct/{bid}/ai/proposals/apply",
                json={
                    "generationId": str(uuid.uuid4()),
                    "allowFixture": True,
                },
            )
            # Rollout passed; missing generation is a controlled downstream failure.
            assert apply.status_code == 409, apply.text
            assert apply.json()["detail"]["code"] == "studio_generation_not_found"

            pub = await client.post(
                f"/api/business-direct/{bid}/drafts/{draft_body['id']}/publish",
                json={
                    "expectedDraftRevision": int(draft_body["revision"]),
                    "slug": f"http-{uuid.uuid4().hex[:6]}",
                    "idempotencyKey": f"http-pub-{uuid.uuid4().hex[:10]}",
                    "allowFixture": True,
                },
            )
            assert pub.status_code == 200, pub.text
            assert pub.json()["publicationPath"] == "business_direct"
            assert pub.json()["contractVersion"] == "yansi-publication-v2.1"

            img = await client.post(
                f"/api/business-direct/{bid}/image-publications",
                json={
                    "assetId": str(uuid.uuid4()),
                    "expectedAssetRevision": 1,
                    "title": "Image",
                    "allowFixture": True,
                },
            )
            # Eligibility/rollout passed; missing asset is controlled.
            assert img.status_code in {404, 409}, img.text
            assert img.json()["detail"]["code"] in {
                "asset_not_found",
                "node_not_found",
            }


@pytest.mark.asyncio
async def test_non_enrolled_business_all_writes_denied_http(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.delenv("BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS", raising=False)
    monkeypatch.delenv("BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS", raising=False)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_business(db, enroll=False)
        app = _biz_app(Session, seeded.claims)
        bid = seeded.business.id
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            endpoints = [
                (
                    "POST",
                    f"/api/business-direct/{bid}/sources/prepare",
                    {
                        "creatorText": "Bu marka urunu dogal malzemelerle uretir. " * 4,
                        "allowFixture": True,
                    },
                ),
                (
                    "POST",
                    f"/api/business-direct/{bid}/drafts",
                    {"title": "X", "turns": _TURNS, "allowFixture": True},
                ),
                (
                    "POST",
                    f"/api/business-direct/{bid}/ai/proposals/apply",
                    {"generationId": str(uuid.uuid4()), "allowFixture": True},
                ),
                (
                    "POST",
                    f"/api/business-direct/{bid}/image-publications",
                    {
                        "assetId": str(uuid.uuid4()),
                        "expectedAssetRevision": 1,
                        "title": "X",
                        "allowFixture": True,
                    },
                ),
            ]
            for method, path, body in endpoints:
                res = await client.request(method, path, json=body)
                assert res.status_code == 403, (path, res.text)
                assert res.json()["detail"]["code"] == "business_final_ux_rollout_ineligible"


@pytest.mark.asyncio
async def test_shared_v2_business_approve_and_publish_blocked_http(monkeypatch):
    _enable(monkeypatch)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_business(db, enroll=True)
            created = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Shared Block",
                turns=_TURNS,
                allow_fixture=True,
            )
            # Move to review via authorized adapter path so shared approve is the subject.
            await drafts.transition_conversation_draft_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                draft_id=created["id"],
                target="review",
                expected_revision=int(created["revision"]),
                commit=True,
                via_product_adapter="business_direct",
            )
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(created["id"]))
            rev = int(row.revision)
        app = _yansi_app(Session, seeded.claims)
        bid = seeded.business.id
        did = created["id"]
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            approve = await client.post(
                f"/api/business-yansi/{bid}/v2/conversation-drafts/{did}/transition",
                json={"target": "approved", "expectedRevision": rev},
            )
            assert approve.status_code == 403, approve.text
            assert approve.json()["detail"]["code"] == "business_requires_direct_adapter"

            # Force an approved draft via adapter, then shared publish must still fail.
        async with Session() as db:
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(did))
            await drafts.transition_conversation_draft_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                draft_id=did,
                target="approved",
                expected_revision=int(row.revision),
                approval_note="creator_direct_confirmation",
                commit=True,
                via_product_adapter="business_direct",
            )
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(did))
            rev2 = int(row.revision)
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            pub = await client.post(
                f"/api/business-yansi/{bid}/v2/conversation-drafts/{did}/publish",
                json={
                    "expectedDraftRevision": rev2,
                    "slug": f"bypass-{uuid.uuid4().hex[:6]}",
                },
            )
            assert pub.status_code == 403, pub.text
            assert pub.json()["detail"]["code"] == (
                "business_requires_direct_adapter_or_v21_policy"
            )
            async with Session() as db:
                count = (
                    await db.execute(select(YansiPublicationVersionV2))
                ).scalars().all()
                assert count == []


@pytest.mark.asyncio
async def test_shared_v2_corporate_approve_blocked_http(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setenv("CORPORATE_REVIEWED_PUBLICATION_ENABLED", "true")
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_corporate(db)
            created = await drafts.create_conversation_draft_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                title="Corp Shared",
                turns=_TURNS,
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
        app = _yansi_app(Session, seeded.claims)
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            approve = await client.post(
                f"/api/business-yansi/{seeded.business.id}/v2/conversation-drafts/"
                f"{created['id']}/transition",
                json={
                    "target": "approved",
                    "expectedRevision": int(reviewed["revision"]),
                },
            )
            assert approve.status_code == 403, approve.text
            assert approve.json()["detail"]["code"] == "corporate_requires_reviewed_adapter"


@pytest.mark.asyncio
async def test_unclassified_legacy_shared_draft_compatible_http(monkeypatch):
    _enable(monkeypatch)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_unclassified(db)
        app = _yansi_app(Session, seeded.claims)
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            created = await client.post(
                f"/api/business-yansi/{seeded.business.id}/v2/conversation-drafts",
                json={"title": "Legacy Draft", "turns": _TURNS},
            )
            assert created.status_code == 200, created.text
