"""08A.8A.2 Finding 2 — historical receipt equivalence + deterministic concurrency."""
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
    schema = "f2rc_" + uuid.uuid4().hex[:10]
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
        db, email=f"f2rc-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Receipt2 Biz",
        slug=f"r2-{uuid.uuid4().hex[:6]}",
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


async def _publish_once(db, seeded, draft, *, slug, key, expected_current_version=None):
    return await direct.publish_business_direct_conversation(
        db,
        seeded.claims,
        business_id=seeded.business.id,
        draft_id=draft["id"],
        expected_draft_revision=int(draft["revision"]),
        slug=slug,
        expected_current_version=expected_current_version,
        idempotency_key=key,
        allow_fixture=True,
    )


def _force_legacy_digest(receipt, *, business_id, draft_id, content_digest):
    receipt.request_digest = direct.direct_publish_request_digest_legacy(
        business_id=business_id,
        draft_id=draft_id,
        content_digest=content_digest,
        confirmation_kind=direct.CREATOR_DIRECT_CONFIRMATION,
    )


@pytest.mark.asyncio
async def test_historical_receipt_omitted_target_and_version_evidence_conflicts():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Omit Evidence",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"omit-{uuid.uuid4().hex[:10]}"
            slug = f"omit-{uuid.uuid4().hex[:6]}"
            first = await _publish_once(db, seeded, draft, slug=slug, key=key)
            receipt = await db.get(ProvisioningReceipt, uuid.UUID(first["receiptId"]))
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            _force_legacy_digest(
                receipt,
                business_id=seeded.business.id,
                draft_id=str(draft["id"]),
                content_digest=str(row.content_digest or ""),
            )
            # Strip all target/version evidence — missing must not wildcard.
            payload = dict(receipt.result_payload or {})
            payload.pop("requestPublishTarget", None)
            payload.pop("expectedCurrentVersion", None)
            payload.pop("slug", None)
            payload.pop("nodeId", None)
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
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "direct_publish_idempotency_conflict"}
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_historical_receipt_changed_target_conflicts():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Hist Target",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"htgt-{uuid.uuid4().hex[:10]}"
            first = await _publish_once(
                db, seeded, draft, slug=f"hta-{uuid.uuid4().hex[:6]}", key=key
            )
            receipt = await db.get(ProvisioningReceipt, uuid.UUID(first["receiptId"]))
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            _force_legacy_digest(
                receipt,
                business_id=seeded.business.id,
                draft_id=str(draft["id"]),
                content_digest=str(row.content_digest or ""),
            )
            await db.commit()
            with pytest.raises(HTTPException) as raised:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=int(draft["revision"]),
                    slug=f"htb-{uuid.uuid4().hex[:6]}",
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "direct_publish_idempotency_conflict"}


@pytest.mark.asyncio
async def test_historical_receipt_changed_version_precondition_conflicts():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Hist Ver",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"hver-{uuid.uuid4().hex[:10]}"
            slug = f"hver-{uuid.uuid4().hex[:6]}"
            first = await _publish_once(
                db, seeded, draft, slug=slug, key=key, expected_current_version=None
            )
            receipt = await db.get(ProvisioningReceipt, uuid.UUID(first["receiptId"]))
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            _force_legacy_digest(
                receipt,
                business_id=seeded.business.id,
                draft_id=str(draft["id"]),
                content_digest=str(row.content_digest or ""),
            )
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
async def test_historical_receipt_incomplete_persisted_evidence_conflicts():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Incomplete",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"inc-{uuid.uuid4().hex[:10]}"
            slug = f"inc-{uuid.uuid4().hex[:6]}"
            first = await _publish_once(db, seeded, draft, slug=slug, key=key)
            receipt = await db.get(ProvisioningReceipt, uuid.UUID(first["receiptId"]))
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            _force_legacy_digest(
                receipt,
                business_id=seeded.business.id,
                draft_id=str(draft["id"]),
                content_digest=str(row.content_digest or ""),
            )
            payload = dict(receipt.result_payload or {})
            # Slug present but version precondition evidence omitted.
            payload.pop("requestPublishTarget", None)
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
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "direct_publish_idempotency_conflict"}
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_historical_receipt_fully_established_equivalent_replays():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Hist Eq",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"heq-{uuid.uuid4().hex[:10]}"
            slug = f"heq-{uuid.uuid4().hex[:6]}"
            first = await _publish_once(
                db, seeded, draft, slug=slug, key=key, expected_current_version=None
            )
            receipt = await db.get(ProvisioningReceipt, uuid.UUID(first["receiptId"]))
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            _force_legacy_digest(
                receipt,
                business_id=seeded.business.id,
                draft_id=str(draft["id"]),
                content_digest=str(row.content_digest or ""),
            )
            # Affirmative request target evidence present (already stored on publish).
            assert isinstance((receipt.result_payload or {}).get("requestPublishTarget"), dict)
            await db.commit()
            second = await direct.publish_business_direct_conversation(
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
            assert second["idempotent"] is True
            assert second["contractHash"] == first["contractHash"]
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_new_format_equivalent_receipt_replay_and_lost_response_retry():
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
            first = await _publish_once(db, seeded, draft, slug=slug, key=key)
            # Lost-response retry: same new-format digest, same pins.
            retry = await direct.publish_business_direct_conversation(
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
            assert retry["idempotent"] is True
            assert first["contractHash"] == retry["contractHash"]
            assert first["receiptId"] == retry["receiptId"]
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_edit_wins_then_stale_publish_rejected():
    """Deterministic Case 1: edit commits first; publish with prior revision fails."""
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Edit Wins",
                turns=_turns(),
                allow_fixture=True,
            )
            rev = int(draft["revision"])
            digest_before = (
                await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            ).content_digest
            edited = await drafts.revise_conversation_draft_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                draft_id=draft["id"],
                expected_revision=rev,
                title="Edit Wins",
                turns=_turns()
                + [{"stepIndex": 2, "question": "Iki?", "answer": "Iki cevap."}],
                commit=True,
            )
            assert int(edited["revision"]) == rev + 1
            with pytest.raises(HTTPException) as raised:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=rev,
                    slug=f"ew-{uuid.uuid4().hex[:6]}",
                    idempotency_key=f"ew-{uuid.uuid4().hex[:10]}",
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "revision_conflict"}
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            assert row.status == "draft"
            assert row.approved_by is None
            assert row.content_digest != digest_before
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 0
            assert (
                await db.execute(select(func.count()).select_from(ProvisioningReceipt))
            ).scalar() == 0


@pytest.mark.asyncio
async def test_publish_wins_then_competing_edit_rejected():
    """Deterministic Case 2: publish seals revision; edit against published draft fails."""
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Pub Wins",
                turns=_turns(),
                allow_fixture=True,
            )
            rev = int(draft["revision"])
            row_before = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            digest_approved = row_before.content_digest
            out = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=rev,
                slug=f"pw-{uuid.uuid4().hex[:6]}",
                idempotency_key=f"pw-{uuid.uuid4().hex[:10]}",
                allow_fixture=True,
            )
            assert out["publicationVersion"] == 1
            pub_row = (
                await db.execute(select(YansiPublicationVersionV2))
            ).scalar_one()
            sealed_turns = pub_row.content_manifest.get("blocks") or pub_row.content_manifest
            # Manifest bound to the approved single-turn snapshot (not a later edit).
            assert out["contractHash"] == pub_row.contract_hash
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            assert row.status == "published"
            # Content digest of the sealed draft still matches pre-publish snapshot
            # (publish bumps revision but preserves content_digest).
            assert row.content_digest == digest_approved
            with pytest.raises(drafts.ConversationDraftV2Error) as raised:
                await drafts.revise_conversation_draft_v2(
                    db,
                    business_id=str(seeded.business.id),
                    actor_user_id=str(seeded.owner.id),
                    draft_id=draft["id"],
                    expected_revision=int(row.revision),
                    title="Pub Wins",
                    turns=_turns()
                    + [{"stepIndex": 2, "question": "Iki?", "answer": "Iki."}],
                    commit=True,
                )
            assert raised.value.code == "draft_immutable"
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1
            # Re-read sealed publication unchanged.
            again = (
                await db.execute(
                    select(YansiPublicationVersionV2).where(
                        YansiPublicationVersionV2.id == pub_row.id
                    )
                )
            ).scalar_one()
            assert again.contract_hash == out["contractHash"]
            assert again.manifest_hash == pub_row.manifest_hash
            del sealed_turns  # integrity asserted via hashes above


@pytest.mark.asyncio
async def test_concurrent_equivalent_publication_one_commit_equivalent_replay():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Race Eq",
                turns=_turns(),
                allow_fixture=True,
            )
            biz_id = seeded.business.id
            owner_id = seeded.owner.id
            draft_id = draft["id"]
            rev = draft["revision"]
            key = f"race2-{uuid.uuid4().hex[:12]}"
            slug = f"race2-{uuid.uuid4().hex[:8]}"
            content_digest = (
                await db.get(YansiV2ConversationDraft, uuid.UUID(draft_id))
            ).content_digest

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
        initials = [r for r in oks if r.get("idempotent") is False]
        replays = [r for r in oks if r.get("idempotent") is True]
        assert len(initials) == 1, oks
        assert len(replays) == 1, oks
        first, second = initials[0], replays[0]
        assert first["receiptId"] == second["receiptId"]
        assert first["nodeId"] == second["nodeId"]
        assert first["publicationVersion"] == second["publicationVersion"] == 1
        assert first["contractHash"] == second["contractHash"]
        async with Session() as db:
            pubs = (
                await db.execute(select(YansiPublicationVersionV2))
            ).scalars().all()
            assert len(pubs) == 1
            assert pubs[0].contract_hash == first["contractHash"]
            receipts = (
                await db.execute(select(ProvisioningReceipt))
            ).scalars().all()
            assert len(receipts) == 1
            assert str(receipts[0].id) == first["receiptId"]
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft_id))
            assert row.status == "published"
            assert row.content_digest == content_digest
            # Lost-response style third call still replays equivalently.
            third = await direct.publish_business_direct_conversation(
                db,
                {"user_id": str(owner_id)},
                business_id=biz_id,
                draft_id=draft_id,
                expected_draft_revision=rev,
                slug=slug,
                idempotency_key=key,
                allow_fixture=True,
            )
            assert third["idempotent"] is True
            assert third["contractHash"] == first["contractHash"]
            assert third["receiptId"] == first["receiptId"]
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1
