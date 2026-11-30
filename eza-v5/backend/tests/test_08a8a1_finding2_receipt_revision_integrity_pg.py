"""08A.8A.1 Finding 2 — receipt/revision integrity (real PostgreSQL)."""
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
    schema = "f2b_" + uuid.uuid4().hex[:10]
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
    return [{"stepIndex": 1, "question": "Nedir?", "answer": "Cevap burada yeterli."}]


async def _seed(db) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"f2b-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Receipt Biz",
        slug=f"rc-{uuid.uuid4().hex[:6]}",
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
async def test_missing_expected_revision_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="No Rev",
                turns=_turns(),
                allow_fixture=True,
            )
            with pytest.raises(HTTPException) as raised:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=None,
                    slug=f"norev-{uuid.uuid4().hex[:6]}",
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "expected_draft_revision_required"}
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 0


@pytest.mark.asyncio
async def test_legacy_receipt_changed_publication_target_conflicts():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Legacy Target",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"leg-tgt-{uuid.uuid4().hex[:10]}"
            slug_a = f"lega-{uuid.uuid4().hex[:6]}"
            first = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=slug_a,
                idempotency_key=key,
                allow_fixture=True,
            )
            receipt = await db.get(ProvisioningReceipt, uuid.UUID(first["receiptId"]))
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            # Simulate pre-08A.8A legacy digest (no target fields).
            receipt.request_digest = direct.direct_publish_request_digest_legacy(
                business_id=seeded.business.id,
                draft_id=str(draft["id"]),
                content_digest=str(row.content_digest or ""),
                confirmation_kind=direct.CREATOR_DIRECT_CONFIRMATION,
            )
            await db.commit()

            with pytest.raises(HTTPException) as raised:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=int(draft["revision"]),
                    slug=f"legb-{uuid.uuid4().hex[:6]}",
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "direct_publish_idempotency_conflict"}
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_legacy_receipt_changed_expected_publication_version_conflicts():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Legacy Ver",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"leg-ver-{uuid.uuid4().hex[:10]}"
            slug = f"legv-{uuid.uuid4().hex[:6]}"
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
            receipt = await db.get(ProvisioningReceipt, uuid.UUID(first["receiptId"]))
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            receipt.request_digest = direct.direct_publish_request_digest_legacy(
                business_id=seeded.business.id,
                draft_id=str(draft["id"]),
                content_digest=str(row.content_digest or ""),
                confirmation_kind=direct.CREATOR_DIRECT_CONFIRMATION,
            )
            # Authoritative payload never recorded expectedCurrentVersion.
            from sqlalchemy.orm.attributes import flag_modified

            payload = dict(receipt.result_payload or {})
            payload.pop("expectedCurrentVersion", None)
            receipt.result_payload = payload
            flag_modified(receipt, "result_payload")
            await db.commit()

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
async def test_case_only_slug_differences_equivalent():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Case Slug",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"case-{uuid.uuid4().hex[:10]}"
            base = f"CaseSlug-{uuid.uuid4().hex[:6]}"
            first = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=base,
                idempotency_key=key,
                allow_fixture=True,
            )
            second = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=base.upper(),
                idempotency_key=key,
                allow_fixture=True,
            )
            assert first["idempotent"] is False
            assert second["idempotent"] is True
            assert first["slug"].lower() == second["slug"].lower()
            assert first["contractHash"] == second["contractHash"]
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_equivalent_committed_receipt_replay():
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
            key = f"eq-{uuid.uuid4().hex[:10]}"
            slug = f"eq-{uuid.uuid4().hex[:6]}"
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
            assert second["idempotent"] is True
            assert first["contractHash"] == second["contractHash"]


@pytest.mark.asyncio
async def test_concurrent_edit_and_publish():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Race Edit",
                turns=_turns(),
                allow_fixture=True,
            )
            biz_id = seeded.business.id
            owner_id = seeded.owner.id
            draft_id = draft["id"]
            rev = int(draft["revision"])
            slug = f"edpub-{uuid.uuid4().hex[:8]}"

        async def editor():
            async with Session() as wdb:
                return await drafts.revise_conversation_draft_v2(
                    wdb,
                    business_id=str(biz_id),
                    actor_user_id=str(owner_id),
                    draft_id=draft_id,
                    expected_revision=rev,
                    title="Race Edit",
                    turns=_turns()
                    + [{"stepIndex": 2, "question": "Iki?", "answer": "Iki cevap."}],
                    commit=True,
                )

        async def publisher():
            async with Session() as wdb:
                return await direct.publish_business_direct_conversation(
                    wdb,
                    {"user_id": str(owner_id)},
                    business_id=biz_id,
                    draft_id=draft_id,
                    expected_draft_revision=rev,
                    slug=slug,
                    idempotency_key=f"edpub-{uuid.uuid4().hex[:10]}",
                    allow_fixture=True,
                )

        results = await asyncio.gather(editor(), publisher(), return_exceptions=True)
        assert any(isinstance(r, dict) for r in results), results
        # Exactly one side must observe the revision race as conflict or succeed alone.
        pubs = [
            r
            for r in results
            if isinstance(r, dict) and r.get("publicationPath") == "business_direct"
        ]
        edits = [
            r
            for r in results
            if isinstance(r, dict) and r.get("publicationPath") != "business_direct"
        ]
        conflicts = [
            r
            for r in results
            if isinstance(r, HTTPException)
            and getattr(r, "detail", None) == {"code": "revision_conflict"}
        ]
        draft_conflicts = [
            r
            for r in results
            if isinstance(r, drafts.ConversationDraftV2Error) and r.code == "revision_conflict"
        ]
        assert len(pubs) + len(edits) + len(conflicts) + len(draft_conflicts) == 2, results
        async with Session() as db:
            pub_count = (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar()
            assert pub_count in {0, 1}


@pytest.mark.asyncio
async def test_concurrent_equivalent_publication():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Race Pub",
                turns=_turns(),
                allow_fixture=True,
            )
            biz_id = seeded.business.id
            owner_id = seeded.owner.id
            draft_id = draft["id"]
            rev = draft["revision"]
            key = f"racep-{uuid.uuid4().hex[:12]}"
            slug = f"racep-{uuid.uuid4().hex[:8]}"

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
        async with Session() as db:
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1
