"""08A.8A Finding 2 — direct publication revision integrity (real PostgreSQL)."""
from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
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
from backend.services import business_direct_publication as direct
from backend.services import business_simple_creation as simple
from backend.services import production_auth as auth
from backend.services import tenant_provisioning as tp
from backend.services.business_yansi.product_authorization import PRODUCT_BUSINESS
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
    schema = "f2rev_" + uuid.uuid4().hex[:10]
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


def _turns():
    return [{"stepIndex": 1, "question": "Nedir?", "answer": "Cevap burada."}]


async def _seed(db) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"f2-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Rev Biz",
        slug=f"rev-{uuid.uuid4().hex[:6]}",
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
    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")


@pytest.mark.asyncio
async def test_stale_first_publish_with_key_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Stale Key",
                turns=_turns(),
                allow_fixture=True,
            )
            stale_rev = int(draft["revision"])
            # Mutate draft under lock path equivalent: revise bumps revision.
            await drafts.revise_conversation_draft_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                draft_id=draft["id"],
                expected_revision=stale_rev,
                title="Stale Key",
                turns=_turns() + [{"stepIndex": 2, "question": "Iki?", "answer": "Iki."}],
                commit=True,
            )
            with pytest.raises(HTTPException) as raised:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=stale_rev,
                    slug=f"stale-{uuid.uuid4().hex[:6]}",
                    idempotency_key=f"stale-key-{uuid.uuid4().hex[:10]}",
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "revision_conflict"}
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 0
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            assert row.status == "draft"


@pytest.mark.asyncio
async def test_stale_first_publish_without_key_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Stale NoKey",
                turns=_turns(),
                allow_fixture=True,
            )
            stale_rev = int(draft["revision"])
            await drafts.revise_conversation_draft_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                draft_id=draft["id"],
                expected_revision=stale_rev,
                title="Stale NoKey",
                turns=_turns() + [{"stepIndex": 2, "question": "Iki?", "answer": "Iki."}],
                commit=True,
            )
            with pytest.raises(HTTPException) as raised:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=stale_rev,
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "revision_conflict"}
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 0


@pytest.mark.asyncio
async def test_matching_committed_receipt_replay_succeeds():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Replay",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"replay-{uuid.uuid4().hex[:10]}"
            slug = f"replay-{uuid.uuid4().hex[:6]}"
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
            assert first["idempotent"] is False
            assert second["idempotent"] is True
            assert first["contractHash"] == second["contractHash"]
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_changed_target_produces_conflict():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Target",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"target-{uuid.uuid4().hex[:10]}"
            await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=f"one-{uuid.uuid4().hex[:6]}",
                idempotency_key=key,
                allow_fixture=True,
            )
            with pytest.raises(HTTPException) as raised:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=int(draft["revision"]),
                    slug=f"two-{uuid.uuid4().hex[:6]}",
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "direct_publish_idempotency_conflict"}


@pytest.mark.asyncio
async def test_changed_expected_publication_version_produces_conflict():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Ver",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"ver-{uuid.uuid4().hex[:10]}"
            slug = f"ver-{uuid.uuid4().hex[:6]}"
            first = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=slug,
                expected_current_version=None,
                idempotency_key=key,
                allow_fixture=True,
            )
            with pytest.raises(HTTPException) as raised:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=int(draft["revision"]),
                    slug=slug,
                    expected_current_version=int(first["publicationVersion"]),
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "direct_publish_idempotency_conflict"}


@pytest.mark.asyncio
async def test_concurrent_equivalent_publish_converges():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Race",
                turns=_turns(),
                allow_fixture=True,
            )
            biz_id = seeded.business.id
            owner_id = seeded.owner.id
            draft_id = draft["id"]
            rev = draft["revision"]
            key = f"race-{uuid.uuid4().hex[:12]}"
            slug = f"race-{uuid.uuid4().hex[:8]}"

        async def worker():
            async with Session() as wdb:
                return await direct.publish_business_direct_conversation(
                    wdb,
                    {"user_id": str(owner_id)},
                    business_id=biz_id,
                    draft_id=draft_id,
                    expected_draft_revision=rev,
                    slug=slug,
                    idempotency_key=key,
                    allow_fixture=True,
                )

        results = await asyncio.gather(worker(), worker(), return_exceptions=True)
        oks = [r for r in results if isinstance(r, dict)]
        assert len(oks) == 2, results
        assert {r["publicationVersion"] for r in oks} == {1}
        assert oks[0]["contractHash"] == oks[1]["contractHash"]
