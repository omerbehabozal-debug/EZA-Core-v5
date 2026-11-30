"""08A.8A.3 Finding 2 — definitive historical receipt + lock-contention concurrency."""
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
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.yansi import conversation_draft_v2 as drafts
from backend.services.yansi.publish_conversation_v2 import build_conversation_manifest
from backend.services.yansi.publish_target import holder_blocks_competitor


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
    schema = "f2d_" + uuid.uuid4().hex[:10]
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
        yield Session, engine, schema
    finally:
        async with engine.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))
        await engine.dispose()


def _turns():
    return [{"stepIndex": 1, "question": "Nedir?", "answer": "Cevap burada yeterli."}]


async def _seed(db) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"f2d-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Definitive Biz",
        slug=f"df-{uuid.uuid4().hex[:6]}",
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


async def _backend_pid(db) -> int:
    return int((await db.execute(text("SELECT pg_backend_pid()"))).scalar_one())


async def _pg_blocking_pids(engine, competitor_pid: int) -> list[int]:
    async with engine.connect() as conn:
        raw = (
            await conn.execute(
                text("SELECT pg_blocking_pids(:pid)"), {"pid": int(competitor_pid)}
            )
        ).scalar()
    if raw is None:
        return []
    return [int(p) for p in list(raw)]


async def _wait_until_holder_blocks_competitor(
    engine,
    *,
    holder_pid: int,
    competitor_pid: int,
    timeout_s: float = 10.0,
) -> list[int]:
    """Bounded poll until pg_blocking_pids(competitor) contains the holder PID."""
    if holder_pid == competitor_pid:
        raise AssertionError("holder and competitor PIDs must be distinct")
    deadline = asyncio.get_running_loop().time() + timeout_s
    last: list[int] = []
    while asyncio.get_running_loop().time() < deadline:
        last = await _pg_blocking_pids(engine, competitor_pid)
        if holder_blocks_competitor(
            holder_pid=holder_pid,
            competitor_pid=competitor_pid,
            blocking_pids=last,
        ):
            return last
        await asyncio.sleep(0)
        await asyncio.sleep(0.02)
    raise AssertionError(
        f"holder {holder_pid} never blocked competitor {competitor_pid}; "
        f"last blocking_pids={last}"
    )


# --- Codex defect reproductions ---


@pytest.mark.asyncio
async def test_defect_top_level_result_slug_version_without_request_target_conflicts():
    """Historical top-level slug+version without requestPublishTarget must conflict."""
    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Top Level Defect",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"tld-{uuid.uuid4().hex[:10]}"
            slug = f"tld-{uuid.uuid4().hex[:6]}"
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
            payload.pop("requestPublishTarget", None)
            # Leave top-level publication outcomes only (slug + expectedCurrentVersion).
            assert payload.get("slug")
            assert "expectedCurrentVersion" in payload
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
                    expected_current_version=None,
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "direct_publish_idempotency_conflict"}
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1
            assert (
                await db.execute(select(func.count()).select_from(ProvisioningReceipt))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_defect_nested_missing_node_id_vs_explicit_null_conflicts():
    """Missing nodeId on requestPublishTarget must not match explicit null retry."""
    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Missing NodeId",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"mnid-{uuid.uuid4().hex[:10]}"
            slug = f"mnid-{uuid.uuid4().hex[:6]}"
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
            # Incomplete nested target: slug + version present, nodeId key absent.
            payload["requestPublishTarget"] = {
                "slug": slug,
                "expectedCurrentVersion": None,
            }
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
                    node_id=None,  # explicit null in canonical request
                    expected_current_version=None,
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "direct_publish_idempotency_conflict"}
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_key", ["slug", "nodeId", "expectedCurrentVersion"])
async def test_each_required_request_target_field_missing_conflicts(missing_key):
    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title=f"Miss {missing_key}",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"miss-{missing_key[:4]}-{uuid.uuid4().hex[:8]}"
            slug = f"m{uuid.uuid4().hex[:6]}"
            first = await _publish_once(db, seeded, draft, slug=slug, key=key)
            receipt = await db.get(ProvisioningReceipt, uuid.UUID(first["receiptId"]))
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            _force_legacy_digest(
                receipt,
                business_id=seeded.business.id,
                draft_id=str(draft["id"]),
                content_digest=str(row.content_digest or ""),
            )
            target = {
                "slug": slug,
                "nodeId": None,
                "expectedCurrentVersion": None,
            }
            del target[missing_key]
            payload = dict(receipt.result_payload or {})
            payload["requestPublishTarget"] = target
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
                    node_id=None,
                    expected_current_version=None,
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "direct_publish_idempotency_conflict"}


@pytest.mark.asyncio
async def test_explicit_null_versus_missing_field():
    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Null Vs Missing",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"nvm-{uuid.uuid4().hex[:10]}"
            slug = f"nvm-{uuid.uuid4().hex[:6]}"
            first = await _publish_once(db, seeded, draft, slug=slug, key=key)
            receipt = await db.get(ProvisioningReceipt, uuid.UUID(first["receiptId"]))
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            _force_legacy_digest(
                receipt,
                business_id=seeded.business.id,
                draft_id=str(draft["id"]),
                content_digest=str(row.content_digest or ""),
            )
            # Explicit nulls for all fields — complete record.
            payload = dict(receipt.result_payload or {})
            payload["requestPublishTarget"] = {
                "slug": slug,
                "nodeId": None,
                "expectedCurrentVersion": None,
            }
            receipt.result_payload = payload
            flag_modified(receipt, "result_payload")
            await db.commit()
            ok = await direct.publish_business_direct_conversation(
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
            assert ok["idempotent"] is True
            assert ok["contractHash"] == first["contractHash"]


@pytest.mark.asyncio
async def test_malformed_historical_request_target_conflicts():
    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Malformed",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"mal-{uuid.uuid4().hex[:10]}"
            slug = f"mal-{uuid.uuid4().hex[:6]}"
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
            payload["requestPublishTarget"] = "not-a-dict"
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


@pytest.mark.asyncio
async def test_changed_target_and_version_and_complete_equivalent():
    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Complete",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"cmp-{uuid.uuid4().hex[:10]}"
            slug = f"cmp-{uuid.uuid4().hex[:6]}"
            first = await _publish_once(db, seeded, draft, slug=slug, key=key)
            receipt = await db.get(ProvisioningReceipt, uuid.UUID(first["receiptId"]))
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            _force_legacy_digest(
                receipt,
                business_id=seeded.business.id,
                draft_id=str(draft["id"]),
                content_digest=str(row.content_digest or ""),
            )
            target = (receipt.result_payload or {})["requestPublishTarget"]
            assert set(target.keys()) >= {"slug", "nodeId", "expectedCurrentVersion"}
            await db.commit()

            with pytest.raises(HTTPException):
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=int(draft["revision"]),
                    slug=f"other-{uuid.uuid4().hex[:6]}",
                    expected_current_version=None,
                    idempotency_key=key,
                    allow_fixture=True,
                )
            with pytest.raises(HTTPException):
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=int(draft["revision"]),
                    slug=slug,
                    expected_current_version=1,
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
                node_id=None,
                expected_current_version=None,
                idempotency_key=key,
                allow_fixture=True,
            )
            assert replay["idempotent"] is True
            assert replay["contractHash"] == first["contractHash"]
            assert replay["receiptId"] == first["receiptId"]


@pytest.mark.asyncio
async def test_new_format_equivalent_replay_no_mutation_on_conflict():
    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="NewFmt3",
                turns=_turns(),
                allow_fixture=True,
            )
            key = f"nf3-{uuid.uuid4().hex[:10]}"
            slug = f"nf3-{uuid.uuid4().hex[:6]}"
            first = await _publish_once(db, seeded, draft, slug=slug, key=key)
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
            assert replay["receiptId"] == first["receiptId"]
            with pytest.raises(HTTPException) as raised:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=int(draft["revision"]),
                    slug=f"chg-{uuid.uuid4().hex[:6]}",
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert raised.value.detail == {"code": "direct_publish_idempotency_conflict"}
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1
            assert (
                await db.execute(select(func.count()).select_from(ProvisioningReceipt))
            ).scalar() == 1


# --- Lock-contention concurrency ---


@pytest.mark.asyncio
async def test_lock_contention_edit_wins():
    async with _pg_session() as (Session, engine, schema):
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Lock Edit Wins",
                turns=_turns(),
                allow_fixture=True,
            )
            biz_id = seeded.business.id
            owner_id = seeded.owner.id
            draft_id = draft["id"]
            rev = int(draft["revision"])
            claims = {"user_id": str(owner_id)}

        edit_holding = asyncio.Event()
        publish_ready = asyncio.Event()
        pids: dict[str, int] = {}

        async def editor():
            async with Session() as edb:
                row = await drafts._load_draft_for_update(
                    edb, business_id=biz_id, draft_id=uuid.UUID(draft_id)
                )
                assert int(row.revision) == rev
                pids["holder"] = await _backend_pid(edb)
                edit_holding.set()
                await publish_ready.wait()
                assert pids["holder"] != pids["competitor"]
                blocking = await _wait_until_holder_blocks_competitor(
                    engine,
                    holder_pid=pids["holder"],
                    competitor_pid=pids["competitor"],
                )
                assert pids["holder"] in blocking
                print(
                    "08A.8A.4 edit-wins lock evidence: "
                    f"holder_pid={pids['holder']} competitor_pid={pids['competitor']} "
                    f"pg_blocking_pids(competitor)={blocking}",
                    flush=True,
                )
                await drafts.revise_conversation_draft_v2(
                    edb,
                    business_id=str(biz_id),
                    actor_user_id=str(owner_id),
                    draft_id=draft_id,
                    expected_revision=rev,
                    title="Lock Edit Wins",
                    turns=_turns()
                    + [{"stepIndex": 2, "question": "Iki?", "answer": "Iki."}],
                    commit=True,
                )

        async def publisher():
            await edit_holding.wait()
            async with Session() as pdb:
                pids["competitor"] = await _backend_pid(pdb)
                publish_ready.set()
                return await direct.publish_business_direct_conversation(
                    pdb,
                    claims,
                    business_id=biz_id,
                    draft_id=draft_id,
                    expected_draft_revision=rev,
                    slug=f"lew-{uuid.uuid4().hex[:6]}",
                    idempotency_key=f"lew-{uuid.uuid4().hex[:10]}",
                    allow_fixture=True,
                )

        edit_task = asyncio.create_task(editor())
        pub_task = asyncio.create_task(publisher())
        edit_result, pub_result = await asyncio.gather(
            edit_task, pub_task, return_exceptions=True
        )
        assert not isinstance(edit_result, BaseException), edit_result
        assert isinstance(pub_result, HTTPException)
        assert pub_result.detail == {"code": "revision_conflict"}
        async with Session() as db:
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft_id))
            assert row.status == "draft"
            assert row.approved_by is None
            assert int(row.revision) == rev + 1
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 0
            assert (
                await db.execute(select(func.count()).select_from(ProvisioningReceipt))
            ).scalar() == 0


@pytest.mark.asyncio
async def test_lock_contention_publish_wins_manifest_matches_snapshot():
    async with _pg_session() as (Session, engine, schema):
        async with Session() as db:
            seeded = await _seed(db)
            turns = _turns()
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Lock Pub Wins",
                turns=turns,
                allow_fixture=True,
            )
            biz_id = seeded.business.id
            owner_id = seeded.owner.id
            draft_id = draft["id"]
            rev = int(draft["revision"])
            claims = {"user_id": str(owner_id)}
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft_id))
            captured_digest = str(row.content_digest or "")
            captured_turns = list(row.turns or [])
            expected_manifest = build_conversation_manifest(turns=captured_turns, cover=None)
            expected_sealed_turns = [
                {
                    "stepIndex": t["stepIndex"],
                    "question": t["question"],
                    "answer": t["answer"],
                    "media": t.get("media") or [],
                }
                for t in captured_turns
            ]

        pub_holding = asyncio.Event()
        edit_ready = asyncio.Event()
        pids: dict[str, int] = {}

        async def publisher():
            async with Session() as pdb:
                # Hold the same draft lock the publish path uses before confirming.
                locked = await drafts._load_draft_for_update(
                    pdb, business_id=biz_id, draft_id=uuid.UUID(draft_id)
                )
                assert int(locked.revision) == rev
                assert str(locked.content_digest or "") == captured_digest
                pids["holder"] = await _backend_pid(pdb)
                pub_holding.set()
                await edit_ready.wait()
                assert pids["holder"] != pids["competitor"]
                blocking = await _wait_until_holder_blocks_competitor(
                    engine,
                    holder_pid=pids["holder"],
                    competitor_pid=pids["competitor"],
                )
                assert pids["holder"] in blocking
                print(
                    "08A.8A.4 publish-wins lock evidence: "
                    f"holder_pid={pids['holder']} competitor_pid={pids['competitor']} "
                    f"pg_blocking_pids(competitor)={blocking}",
                    flush=True,
                )
                return await direct.publish_business_direct_conversation(
                    pdb,
                    claims,
                    business_id=biz_id,
                    draft_id=draft_id,
                    expected_draft_revision=rev,
                    slug=f"lpw-{uuid.uuid4().hex[:6]}",
                    idempotency_key=f"lpw-{uuid.uuid4().hex[:10]}",
                    allow_fixture=True,
                )

        async def editor():
            await pub_holding.wait()
            async with Session() as edb:
                pids["competitor"] = await _backend_pid(edb)
                edit_ready.set()
                # Contends on the draft lock held by the in-flight publication.
                locked = await drafts._load_draft_for_update(
                    edb, business_id=biz_id, draft_id=uuid.UUID(draft_id)
                )
                # After publication commits: revision matches, status published → immutable.
                return await drafts.revise_conversation_draft_v2(
                    edb,
                    business_id=str(biz_id),
                    actor_user_id=str(owner_id),
                    draft_id=draft_id,
                    expected_revision=int(locked.revision),
                    title="Lock Pub Wins",
                    turns=turns
                    + [{"stepIndex": 2, "question": "Iki?", "answer": "Iki."}],
                    commit=True,
                )

        pub_task = asyncio.create_task(publisher())
        edit_task = asyncio.create_task(editor())
        pub_result, edit_result = await asyncio.gather(
            pub_task, edit_task, return_exceptions=True
        )
        assert isinstance(pub_result, dict), pub_result
        assert isinstance(edit_result, drafts.ConversationDraftV2Error), edit_result
        assert edit_result.code == "draft_immutable"

        # Independently derive expected hashes from the pre-publication snapshot.
        expected_manifest_hash = pub.compute_manifest_hash(expected_manifest)
        expected_contract_hash = pub.compute_contract_hash_v21(
            node_id=str(pub_result["nodeId"]),
            publication_version=int(pub_result["publicationVersion"]),
            response_policy="grounded",
            content_kind="conversation",
            manifest_hash=expected_manifest_hash,
            knowledge_bundle_version_ref=str(pub_result["bundleVersionId"]).lower(),
            knowledge_bundle_hash=str(pub_result["bundleHash"]).lower(),
            answer_policy=pub_result.get("answerPolicy")
            or {"mode": "flexible_grounded"},
        )

        async with Session() as db:
            pubs = (
                await db.execute(select(YansiPublicationVersionV2))
            ).scalars().all()
            assert len(pubs) == 1
            pub_row = pubs[0]
            assert pub_row.contract_hash == pub_result["contractHash"]
            assert pub_row.content_manifest == expected_manifest
            sealed_block = pub_row.content_manifest["blocks"][0]
            assert sealed_block["type"] == "frozen_conversation"
            assert sealed_block["turns"] == expected_sealed_turns
            assert len(sealed_block["turns"]) == 1
            assert sealed_block["turns"][0]["question"] == expected_sealed_turns[0]["question"]
            assert sealed_block["turns"][0]["answer"] == expected_sealed_turns[0]["answer"]
            assert pub_row.manifest_hash == expected_manifest_hash
            assert pub_row.contract_hash == expected_contract_hash
            assert pub_result["manifestHash"] == expected_manifest_hash
            assert pub_result["contractHash"] == expected_contract_hash
            print(
                "08A.8A.4 publish-wins hash evidence: "
                f"expected_manifest_hash={expected_manifest_hash} "
                f"persisted_manifest_hash={pub_row.manifest_hash} "
                f"returned_manifest_hash={pub_result['manifestHash']} "
                f"expected_contract_hash={expected_contract_hash} "
                f"persisted_contract_hash={pub_row.contract_hash} "
                f"returned_contract_hash={pub_result['contractHash']}",
                flush=True,
            )
            # Negative: altered expected content must not match persisted hashes.
            altered = build_conversation_manifest(
                turns=[
                    {
                        **expected_sealed_turns[0],
                        "answer": "ALTERED CONTENT MUST NOT MATCH",
                    }
                ],
                cover=None,
            )
            altered_hash = pub.compute_manifest_hash(altered)
            assert altered_hash != pub_row.manifest_hash
            print(
                "08A.8A.4 publish-wins hash negative: "
                f"altered_manifest_hash={altered_hash} "
                f"!= persisted={pub_row.manifest_hash}",
                flush=True,
            )
            draft_row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft_id))
            assert draft_row.status == "published"
            assert str(draft_row.content_digest or "") == captured_digest


@pytest.mark.asyncio
async def test_lock_contention_equivalent_concurrent_publication():
    async with _pg_session() as (Session, _engine, _schema):
        async with Session() as db:
            seeded = await _seed(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Lock Eq",
                turns=_turns(),
                allow_fixture=True,
            )
            biz_id = seeded.business.id
            owner_id = seeded.owner.id
            draft_id = draft["id"]
            rev = int(draft["revision"])
            key = f"leq-{uuid.uuid4().hex[:12]}"
            slug = f"leq-{uuid.uuid4().hex[:8]}"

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
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1
            assert (
                await db.execute(select(func.count()).select_from(ProvisioningReceipt))
            ).scalar() == 1
            receipt = (
                await db.execute(select(ProvisioningReceipt))
            ).scalar_one()
            assert str(receipt.id) == first["receiptId"]
