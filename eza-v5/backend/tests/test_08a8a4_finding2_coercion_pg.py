"""08A.8A.4 Finding 2 — PostgreSQL controlled conflict for coerced historical targets."""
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
    schema = "f2e_" + uuid.uuid4().hex[:10]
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
        yield Session
    finally:
        async with engine.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))
        await engine.dispose()


@pytest.fixture(autouse=True)
def _activation_env(monkeypatch):
    monkeypatch.setenv("BUSINESS_SIMPLE_CREATION_ENABLED", "true")
    monkeypatch.setenv("BUSINESS_DIRECT_PUBLICATION_ENABLED", "true")
    monkeypatch.setenv("V21_WRITER_ACTIVATION_ENABLED", "true")
    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")


async def _seed(db) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"f2e-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Coerce Biz",
        slug=f"co-{uuid.uuid4().hex[:6]}",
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


def _turns():
    return [{"stepIndex": 1, "question": "Nedir?", "answer": "Cevap burada yeterli."}]


async def _legacy_receipt_with_target(db, seeded, *, target_factory):
    draft = await simple.create_simple_conversation_draft(
        db,
        seeded.claims,
        business_id=seeded.business.id,
        title="Coerce",
        turns=_turns(),
        allow_fixture=True,
    )
    key = f"co-{uuid.uuid4().hex[:10]}"
    slug = f"co-{uuid.uuid4().hex[:6]}"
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
    payload["requestPublishTarget"] = target_factory(slug)
    receipt.result_payload = payload
    flag_modified(receipt, "result_payload")
    await db.commit()
    return draft, key, slug, first


async def _assert_conflict_no_mutation(db, *, seeded, draft, key, slug, **retry_kwargs):
    with pytest.raises(HTTPException) as raised:
        await direct.publish_business_direct_conversation(
            db,
            seeded.claims,
            business_id=seeded.business.id,
            draft_id=draft["id"],
            expected_draft_revision=int(draft["revision"]),
            slug=slug,
            idempotency_key=key,
            allow_fixture=True,
            **retry_kwargs,
        )
    assert raised.value.detail == {"code": "direct_publish_idempotency_conflict"}
    assert (
        await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
    ).scalar() == 1
    assert (
        await db.execute(select(func.count()).select_from(ProvisioningReceipt))
    ).scalar() == 1


@pytest.mark.asyncio
async def test_pg_float_version_2_9_vs_retry_2_conflicts():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft, key, slug, _first = await _legacy_receipt_with_target(
                db,
                seeded,
                target_factory=lambda s: {
                    "slug": s,
                    "nodeId": None,
                    "expectedCurrentVersion": 2.9,
                },
            )
            await _assert_conflict_no_mutation(
                db,
                seeded=seeded,
                draft=draft,
                key=key,
                slug=slug,
                expected_current_version=2,
            )


@pytest.mark.asyncio
async def test_pg_bool_true_version_vs_retry_1_conflicts():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft, key, slug, _first = await _legacy_receipt_with_target(
                db,
                seeded,
                target_factory=lambda s: {
                    "slug": s,
                    "nodeId": None,
                    "expectedCurrentVersion": True,
                },
            )
            await _assert_conflict_no_mutation(
                db,
                seeded=seeded,
                draft=draft,
                key=key,
                slug=slug,
                expected_current_version=1,
            )


@pytest.mark.asyncio
async def test_pg_empty_string_node_id_vs_retry_null_conflicts():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft, key, slug, _first = await _legacy_receipt_with_target(
                db,
                seeded,
                target_factory=lambda s: {
                    "slug": s,
                    "nodeId": "",
                    "expectedCurrentVersion": None,
                },
            )
            await _assert_conflict_no_mutation(
                db,
                seeded=seeded,
                draft=draft,
                key=key,
                slug=slug,
                node_id=None,
                expected_current_version=None,
            )


@pytest.mark.asyncio
async def test_pg_valid_new_format_replay_still_works():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="NewFmt",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"nf-{uuid.uuid4().hex[:10]}"
            slug = f"nf-{uuid.uuid4().hex[:6]}"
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
            replay = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=slug,
                idempotency_key=key,
                allow_fixture=True,
            )
            assert replay["idempotent"] is True
            assert replay["contractHash"] == first["contractHash"]
            assert replay["receiptId"] == first["receiptId"]
