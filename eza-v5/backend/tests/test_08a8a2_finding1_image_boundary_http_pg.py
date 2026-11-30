"""08A.8A.2 Finding 1 — shared image publication product boundary (HTTP + PG)."""
from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text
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
from backend.routers import business_direct as biz_routes
from backend.routers import yansi_v2 as yansi_routes
from backend.services import auth_sessions as sessions
from backend.services import production_auth as auth
from backend.services import tenant_provisioning as tp
from backend.services.business_yansi.product_authorization import (
    PRODUCT_BUSINESS,
    PRODUCT_CORPORATE,
)
from backend.services.business_yansi.video_authority import update_brand_verification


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
    schema = "f1img_" + uuid.uuid4().hex[:10]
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


async def _seed_business(db, *, enroll: bool) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"imgb-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Img Biz",
        slug=f"ib-{uuid.uuid4().hex[:6]}",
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


async def _seed_corporate(db) -> SimpleNamespace:
    owner, _s, _t = await sessions.create_corporate_fixture_principal(
        db,
        email=f"imgc-{uuid.uuid4().hex[:8]}@t.test",
        password="CorpPass1!",
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Img Corp",
        slug=f"ic-{uuid.uuid4().hex[:6]}",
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


async def _seed_unclassified(db) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"imgu-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Legacy Img",
        slug=f"il-{uuid.uuid4().hex[:6]}",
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


async def _add_image_asset(db, *, business, owner) -> BusinessBrandAsset:
    asset = BusinessBrandAsset(
        id=uuid.uuid4(),
        business_id=business.id,
        asset_type="image",
        title="Cover",
        locator_kind="storage",
        locator=f"brand-assets/{business.id}/{uuid.uuid4().hex}.png",
        public_allowed=True,
        status="published",
        created_by=owner.id,
        approved_by=owner.id,
        revision=1,
    )
    db.add(asset)
    await db.commit()
    await db.refresh(asset)
    return asset


def _enable(monkeypatch):
    monkeypatch.setenv("BUSINESS_SIMPLE_CREATION_ENABLED", "true")
    monkeypatch.setenv("BUSINESS_DIRECT_PUBLICATION_ENABLED", "true")
    monkeypatch.setenv("V21_WRITER_ACTIVATION_ENABLED", "true")
    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_RAG_ENABLED", "true")


def _yansi_app(Session, claims):
    app = FastAPI()
    app.include_router(yansi_routes.router)

    async def _db():
        async with Session() as db:
            yield db

    app.dependency_overrides[yansi_routes.get_db] = _db
    app.dependency_overrides[yansi_routes.get_current_user] = lambda: claims
    return app


def _biz_app(Session, claims):
    app = FastAPI()
    app.include_router(biz_routes.router)

    async def _db():
        async with Session() as db:
            yield db

    app.dependency_overrides[biz_routes.get_db] = _db
    app.dependency_overrides[biz_routes.get_current_user] = lambda: claims
    return app


async def _assert_no_mutation(db):
    assert (
        await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
    ).scalar() == 0
    assert (
        await db.execute(select(func.count()).select_from(MirrorNetworkNode))
    ).scalar() == 0
    assert (
        await db.execute(select(func.count()).select_from(ProvisioningReceipt))
    ).scalar() == 0


@pytest.mark.asyncio
async def test_non_enrolled_business_shared_image_denied(monkeypatch):
    _enable(monkeypatch)
    monkeypatch.delenv("BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS", raising=False)
    monkeypatch.delenv("BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS", raising=False)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_business(db, enroll=False)
            asset = await _add_image_asset(db, business=seeded.business, owner=seeded.owner)
        app = _yansi_app(Session, seeded.claims)
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            res = await client.post(
                f"/api/business-yansi/{seeded.business.id}/v2/publications/image",
                json={
                    "assetId": str(asset.id),
                    "expectedAssetRevision": 1,
                    "title": "Blocked shared",
                    "slug": f"ne-{uuid.uuid4().hex[:6]}",
                },
            )
        assert res.status_code == 403, res.text
        assert res.json()["detail"]["code"] == "business_final_ux_rollout_ineligible"
        async with Session() as db:
            await _assert_no_mutation(db)


@pytest.mark.asyncio
async def test_enrolled_business_unauthorized_shared_image_denied(monkeypatch):
    _enable(monkeypatch)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_business(db, enroll=True)
            asset = await _add_image_asset(db, business=seeded.business, owner=seeded.owner)
        app = _yansi_app(Session, seeded.claims)
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            res = await client.post(
                f"/api/business-yansi/{seeded.business.id}/v2/publications/image",
                json={
                    "assetId": str(asset.id),
                    "expectedAssetRevision": 1,
                    "title": "Shared bypass",
                    "slug": f"sh-{uuid.uuid4().hex[:6]}",
                },
            )
        assert res.status_code == 403, res.text
        assert res.json()["detail"]["code"] == "business_requires_direct_adapter"
        # Downstream validation success is not publication success.
        assert "publicationVersion" not in res.json().get("detail", {})
        async with Session() as db:
            await _assert_no_mutation(db)


@pytest.mark.asyncio
async def test_enrolled_business_authorized_direct_image_publishes(monkeypatch):
    _enable(monkeypatch)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_business(db, enroll=True)
            asset = await _add_image_asset(db, business=seeded.business, owner=seeded.owner)
        app = _biz_app(Session, seeded.claims)
        slug = f"di-{uuid.uuid4().hex[:6]}"
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            res = await client.post(
                f"/api/business-direct/{seeded.business.id}/image-publications",
                json={
                    "assetId": str(asset.id),
                    "expectedAssetRevision": 1,
                    "title": "Direct image",
                    "slug": slug,
                    "idempotencyKey": f"di-{uuid.uuid4().hex[:10]}",
                    "allowFixture": True,
                },
            )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["publicationPath"] == "business_direct_image"
        assert body["publicationVersion"] == 1
        assert body["status"] == "published"
        async with Session() as db:
            pubs = (
                await db.execute(select(YansiPublicationVersionV2))
            ).scalars().all()
            assert len(pubs) == 1
            nodes = (
                await db.execute(
                    select(MirrorNetworkNode).where(MirrorNetworkNode.slug == slug)
                )
            ).scalars().all()
            assert len(nodes) == 1


@pytest.mark.asyncio
async def test_corporate_unauthorized_shared_image_denied(monkeypatch):
    _enable(monkeypatch)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_corporate(db)
            asset = await _add_image_asset(db, business=seeded.business, owner=seeded.owner)
        app = _yansi_app(Session, seeded.claims)
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            res = await client.post(
                f"/api/business-yansi/{seeded.business.id}/v2/publications/image",
                json={
                    "assetId": str(asset.id),
                    "expectedAssetRevision": 1,
                    "title": "Corp shared",
                    "slug": f"cs-{uuid.uuid4().hex[:6]}",
                },
            )
        assert res.status_code == 403, res.text
        assert res.json()["detail"]["code"] == "corporate_requires_reviewed_adapter"
        async with Session() as db:
            await _assert_no_mutation(db)


@pytest.mark.asyncio
async def test_unclassified_legacy_shared_image_compatible(monkeypatch):
    _enable(monkeypatch)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_unclassified(db)
            asset = await _add_image_asset(db, business=seeded.business, owner=seeded.owner)
        app = _yansi_app(Session, seeded.claims)
        slug = f"lg-{uuid.uuid4().hex[:6]}"
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            res = await client.post(
                f"/api/business-yansi/{seeded.business.id}/v2/publications/image",
                json={
                    "assetId": str(asset.id),
                    "expectedAssetRevision": 1,
                    "title": "Legacy image",
                    "slug": slug,
                    "idempotencyKey": f"lg-{uuid.uuid4().hex[:10]}",
                },
            )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["status"] == "published"
        assert body["publicationVersion"] == 1
        async with Session() as db:
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1
