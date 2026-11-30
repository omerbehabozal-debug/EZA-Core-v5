"""08A.8A Finding 1 — authoritative rollout on Business write HTTP endpoints.

Requires disposable PostgreSQL (BILIGN_YANSI_V2_PG_TEST_URL).
"""
from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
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
from backend.routers import business_direct as routes
from backend.services import production_auth as auth
from backend.services import tenant_provisioning as tp
from backend.services.business_yansi.product_authorization import PRODUCT_BUSINESS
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
    schema = "f1roll_" + uuid.uuid4().hex[:10]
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


async def _seed(
    db,
    *,
    product_kind: str | None = PRODUCT_BUSINESS,
    verified: bool = True,
    classify: bool = True,
) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"f1-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    kwargs = {
        "owner_user_id": owner.id,
        "brand_name": "Rollout Biz",
        "slug": f"roll-{uuid.uuid4().hex[:6]}",
    }
    if classify:
        kwargs["product_kind"] = product_kind or PRODUCT_BUSINESS
        kwargs["product_revision"] = 1
    provisioned = await tp.provision_brand_tenant(db, **kwargs)
    await db.commit()
    business = provisioned.business
    if not classify:
        business.product_kind = None
        business.product_revision = None
        await db.commit()
    await update_brand_verification(
        db,
        business.id,
        verified=verified,
        official=False,
        status="active",
    )
    await db.refresh(business)
    return SimpleNamespace(owner=owner, business=business, claims={"user_id": str(owner.id)})


def _enable_globals(monkeypatch):
    monkeypatch.setenv("BUSINESS_SIMPLE_CREATION_ENABLED", "true")
    monkeypatch.setenv("BUSINESS_DIRECT_PUBLICATION_ENABLED", "true")
    monkeypatch.setenv("V21_WRITER_ACTIVATION_ENABLED", "true")
    monkeypatch.delenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", raising=False)


def _app(Session, claims):
    app = FastAPI()
    app.include_router(routes.router)

    async def _db():
        async with Session() as db:
            yield db

    app.dependency_overrides[routes.get_db] = _db
    app.dependency_overrides[routes.get_current_user] = lambda: claims
    return app


@pytest.mark.asyncio
async def test_enrolled_business_can_create_draft_http(monkeypatch):
    _enable_globals(monkeypatch)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            monkeypatch.setenv(
                "BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS", str(seeded.business.id)
            )
        app = _app(Session, seeded.claims)
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            res = await client.post(
                f"/api/business-direct/{seeded.business.id}/drafts",
                json={
                    "title": "Eligible",
                    "turns": [{"stepIndex": 1, "question": "Nedir?", "answer": "Cevap."}],
                },
            )
        assert res.status_code == 200, res.text
        assert res.json()["creationPath"] == "business_simple"


@pytest.mark.asyncio
async def test_non_enrolled_business_write_denied_http(monkeypatch):
    _enable_globals(monkeypatch)
    monkeypatch.delenv("BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS", raising=False)
    monkeypatch.delenv("BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS", raising=False)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
        app = _app(Session, seeded.claims)
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            res = await client.post(
                f"/api/business-direct/{seeded.business.id}/drafts",
                json={
                    "title": "Blocked",
                    "turns": [{"stepIndex": 1, "question": "Nedir?", "answer": "Cevap."}],
                },
            )
        assert res.status_code == 403, res.text
        assert res.json()["detail"]["code"] == "business_final_ux_rollout_ineligible"


@pytest.mark.asyncio
async def test_unclassified_legacy_brand_write_denied_http(monkeypatch):
    _enable_globals(monkeypatch)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db, classify=False)
            monkeypatch.setenv(
                "BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS", str(seeded.business.id)
            )
        app = _app(Session, seeded.claims)
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            res = await client.post(
                f"/api/business-direct/{seeded.business.id}/sources/prepare",
                json={"creatorText": "Bu marka urunu dogal malzemelerle uretir. " * 4},
            )
        assert res.status_code in {403, 409}, res.text


@pytest.mark.asyncio
async def test_disabled_global_activation_blocks_even_when_enrolled(monkeypatch):
    monkeypatch.setenv("BUSINESS_SIMPLE_CREATION_ENABLED", "false")
    monkeypatch.setenv("BUSINESS_DIRECT_PUBLICATION_ENABLED", "false")
    monkeypatch.delenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", raising=False)
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            monkeypatch.setenv(
                "BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS", str(seeded.business.id)
            )
        app = _app(Session, seeded.claims)
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            res = await client.post(
                f"/api/business-direct/{seeded.business.id}/drafts",
                json={
                    "title": "Globals off",
                    "turns": [{"stepIndex": 1, "question": "Nedir?", "answer": "Cevap."}],
                },
            )
        assert res.status_code == 403, res.text
        assert res.json()["detail"]["code"] == "business_simple_creation_disabled"
