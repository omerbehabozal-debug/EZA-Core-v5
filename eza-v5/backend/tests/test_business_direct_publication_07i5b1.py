"""07I.5B.1 — Business direct publication completion."""
from __future__ import annotations

import asyncio
import io
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.auth.identity_realm import CORPORATE_PUBLIC_AUTH_ENABLED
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
from backend.services import auth_sessions as sessions
from backend.services import business_direct_publication as direct
from backend.services import business_onboarding as onboarding
from backend.services import business_pdf_text as pdf_text
from backend.services import business_simple_creation as simple
from backend.services import production_auth as auth
from backend.services import tenant_provisioning as tp
from backend.services.business_yansi import service as svc
from backend.services.business_yansi.product_authorization import (
    PRODUCT_BUSINESS,
    PRODUCT_CORPORATE,
)
from backend.services.business_yansi.video_authority import update_brand_verification
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.yansi.dual_mode_policy import FLEXIBLE_LIVE_ANSWERS_ENABLED


def _pg_url_sync() -> str:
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
    if raw.startswith("postgresql+asyncpg://"):
        raw = "postgresql://" + raw[len("postgresql+asyncpg://") :]
    url = make_url(raw)
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        pytest.skip("BLOCKED: disposable PostgreSQL host must be localhost")
    return raw


def _pg_url_async() -> str:
    raw = _pg_url_sync()
    if raw.startswith("postgresql://"):
        return "postgresql+asyncpg://" + raw[len("postgresql://") :]
    return raw


def _allow_text_vector_without_pgvector():
    from sqlalchemy.ext.compiler import compiles
    from backend.models.business_yansi import Vector1536

    @compiles(Vector1536, "postgresql")
    def _pg_vector_as_text(type_, compiler, **kw):  # noqa: ARG001
        return "TEXT"


def _make_text_pdf(paragraphs: list[str]) -> bytes:
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    y = 720
    for para in paragraphs:
        c.drawString(72, y, para[:110])
        y -= 18
        if y < 72:
            c.showPage()
            y = 720
    c.save()
    return buf.getvalue()


@asynccontextmanager
async def _pg_session():
    url = _pg_url_async()
    _allow_text_vector_without_pgvector()
    schema = "bdir1_" + uuid.uuid4().hex[:10]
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


def _turns(n: int = 1) -> list[dict]:
    return [
        {"stepIndex": i, "question": f"Merak {i} nedir?", "answer": f"Cevap {i} burada."}
        for i in range(1, n + 1)
    ]


async def _seed_verified_business(db) -> SimpleNamespace:
    owner = await auth.create_user(
        db, email=f"biz-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
    )
    provisioned = await tp.provision_brand_tenant(
        db,
        owner_user_id=owner.id,
        brand_name="Direct Biz",
        slug=f"dbiz-{uuid.uuid4().hex[:6]}",
        product_kind=PRODUCT_BUSINESS,
        product_revision=1,
    )
    await db.commit()
    business = provisioned.business
    await update_brand_verification(
        db, business.id, verified=True, official=False, status="active"
    )
    await db.refresh(business)
    # 08A.8A — write paths require server-owned rollout enrollment.
    os.environ["BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS"] = str(business.id)
    return SimpleNamespace(owner=owner, business=business, claims={"user_id": str(owner.id)})


def test_activation_isolation():
    assert CORPORATE_PUBLIC_AUTH_ENABLED is False
    assert onboarding.BUSINESS_PUBLIC_ONBOARDING_ENABLED is False
    assert simple.BUSINESS_SIMPLE_CREATION_ENABLED is False
    assert direct.BUSINESS_DIRECT_PUBLICATION_ENABLED is False
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False
    assert pdf_text.pdf_extraction_limits()["ocrEnabled"] is False


def test_pdf_extract_text_layer_and_errors():
    good = _make_text_pdf(
        [
            "Bu marka urunu dogal malzemelerle uretilir ve uc ay iade hakki vardir.",
            "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
        ]
    )
    text, meta = pdf_text.extract_pdf_text_layer(good)
    assert "dogal malzemelerle" in text or "iade" in text
    assert meta["ocrUsed"] is False
    assert meta["pageCount"] >= 1

    with pytest.raises(HTTPException) as bad:
        pdf_text.extract_pdf_text_layer(b"not-a-pdf")
    assert bad.value.detail == {"code": "unsupported_document_type"}

    with pytest.raises(HTTPException) as empty:
        pdf_text.extract_pdf_text_layer(b"")
    assert empty.value.detail == {"code": "pdf_empty"}

    with pytest.raises(HTTPException) as huge:
        pdf_text.extract_pdf_text_layer(b"%PDF" + b"x" * (pdf_text.MAX_PDF_BYTES + 10))
    assert huge.value.detail == {"code": "pdf_too_large"}


@pytest.mark.asyncio
async def test_prepare_auto_pdf_and_private_source_permissions():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            pdf = _make_text_pdf(
                [
                    "Bu marka urunu dogal malzemelerle uretilir. Musteriler uc ay iade hakkina sahiptir.",
                    "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
                ]
            )
            prepared = await simple.prepare_business_sources(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                pdf_bytes=pdf,
                title="PDF Kaynak",
                allow_fixture=True,
            )
            assert prepared["paidOcrUsed"] is False
            assert prepared["sourcePermissionModel"]["simpleSourcesPublicAllowed"] is False
            pin = prepared["knowledgeSourcePins"][0]
            row = await db.get(
                BusinessKnowledgeVersion, uuid.UUID(pin["knowledgeVersionId"])
            )
            assert row is not None
            assert row.public_allowed is False
            assert row.status == "published"
            # Private sources excluded from public knowledge projections
            public_rows = await svc.published_knowledge(db, seeded.business.id)
            assert all(str(r.id) != str(row.id) for r in public_rows)

            with pytest.raises(HTTPException) as scanned:
                await simple.prepare_business_sources(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    pdf_bytes=b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n",
                    allow_fixture=True,
                )
            assert scanned.value.detail["code"] in {
                "pdf_no_text_layer",
                "pdf_malformed",
                "pdf_empty",
            }


@pytest.mark.asyncio
async def test_creator_confirmation_semantics_not_corporate():
    async with _pg_session() as Session:
        async with Session() as db:
            os.environ["V21_WRITER_ACTIVATION_ENABLED"] = "true"
            try:
                seeded = await _seed_verified_business(db)
                draft = await simple.create_simple_conversation_draft(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    title="Confirm",
                    turns=_turns(1),
                    allow_fixture=True,
                )
                out = await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=draft["id"],
                    expected_draft_revision=int(draft["revision"]),
                    slug=f"c-{uuid.uuid4().hex[:8]}",
                    idempotency_key=f"conf-{uuid.uuid4().hex[:10]}",
                    allow_fixture=True,
                )
                assert out["confirmationKind"] == direct.CREATOR_DIRECT_CONFIRMATION
                assert out["corporateEditorialApproval"] is False
                assert out["confirmationSemantics"]["satisfiesCorporateEditorialApproval"] is False
                assert out["answerPolicyMode"] == "flexible_grounded"
                assert out["public"]["contract"]["contractVersion"] == "yansi-publication-v2.1"
                assert out["public"]["contract"]["answerPolicy"]["mode"] == "flexible_grounded"
                # Sealed ApprovalMetadata stays Strict/legacy; structural kind is on draft snapshot.
                assert "confirmationKind" not in (
                    out["public"]["contract"].get("approvalMetadata") or {}
                )
                row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
                sem = direct.confirmation_semantics(row)
                assert sem["isCreatorDirectConfirmation"] is True
                assert sem["satisfiesCorporateEditorialApproval"] is False
                assert row.effective_policy_snapshot["confirmationKind"] == (
                    direct.CREATOR_DIRECT_CONFIRMATION
                )
            finally:
                os.environ.pop("V21_WRITER_ACTIVATION_ENABLED", None)


@pytest.mark.asyncio
async def test_concurrent_end_to_end_from_draft_status():
    """Creator-confirmation + publish under one idempotency key must converge."""
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Race E2E",
                turns=_turns(1),
                allow_fixture=True,
            )
            biz_id = seeded.business.id
            owner_id = seeded.owner.id
            draft_id = draft["id"]
            rev = draft["revision"]
            key = f"e2e-{uuid.uuid4().hex[:12]}"
            slug = f"e2e-{uuid.uuid4().hex[:8]}"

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
        errs = [r for r in results if isinstance(r, BaseException)]
        assert len(oks) == 2, f"oks={oks} errs={errs}"
        assert {r["publicationVersion"] for r in oks} == {1}
        assert oks[0]["contractHash"] == oks[1]["contractHash"]
        assert sum(1 for r in oks if r.get("idempotent")) >= 1
        async with Session() as db:
            assert (
                await db.execute(
                    select(func.count())
                    .select_from(ProvisioningReceipt)
                    .where(
                        ProvisioningReceipt.operation_namespace
                        == direct.NS_BUSINESS_DIRECT_PUBLISH,
                        ProvisioningReceipt.idempotency_key == key,
                    )
                )
            ).scalar() == 1
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_conflicting_idempotency_payload():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            d1 = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="One",
                turns=_turns(1),
                allow_fixture=True,
            )
            key = f"conflict-{uuid.uuid4().hex[:10]}"
            first = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=d1["id"],
                expected_draft_revision=int(d1["revision"]),
                slug=f"one-{uuid.uuid4().hex[:6]}",
                idempotency_key=key,
                allow_fixture=True,
            )
            assert first["idempotent"] is False

            d2 = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Two",
                turns=_turns(1),
                allow_fixture=True,
            )
            with pytest.raises(HTTPException) as conflict:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=d2["id"],
                    expected_draft_revision=int(d2["revision"]),
                    slug=f"two-{uuid.uuid4().hex[:6]}",
                    idempotency_key=key,
                    allow_fixture=True,
                )
            assert conflict.value.detail == {
                "code": "direct_publish_idempotency_conflict"
            }


@pytest.mark.asyncio
async def test_verification_revocation_and_corporate_denied_and_rollback():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Seal",
                turns=_turns(1),
                allow_fixture=True,
            )
            sealed = await direct.publish_business_direct_conversation(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                draft_id=draft["id"],
                expected_draft_revision=int(draft["revision"]),
                slug=f"seal-{uuid.uuid4().hex[:6]}",
                idempotency_key=f"seal-{uuid.uuid4().hex[:10]}",
                allow_fixture=True,
            )
            sealed_hash = sealed["contractHash"]

            await update_brand_verification(
                db, seeded.business.id, verified=False, official=False, status="active"
            )
            other = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Blocked",
                turns=_turns(1),
                allow_fixture=True,
            )
            with pytest.raises(HTTPException) as blocked:
                await direct.publish_business_direct_conversation(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    draft_id=other["id"],
                    expected_draft_revision=int(other["revision"]),
                    idempotency_key=f"blk-{uuid.uuid4().hex[:10]}",
                    allow_fixture=True,
                )
            assert blocked.value.detail == {"code": "business_verification_required"}

            # Sealed hash preserved
            pub_row = (
                await db.execute(select(YansiPublicationVersionV2))
            ).scalars().first()
            assert pub_row is not None
            assert pub_row.contract_hash == sealed_hash

            # Rollback of confirmation without commit
            pending = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="RB",
                turns=_turns(1),
                allow_fixture=True,
            )
            # re-verify for confirmation helper
            await update_brand_verification(
                db, seeded.business.id, verified=True, official=False, status="active"
            )
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(pending["id"]))
            await direct._ensure_creator_confirmation(
                db,
                business_id=seeded.business.id,
                actor_user_id=seeded.owner.id,
                draft=row,
            )
            assert row.status == "approved"
            await db.rollback()
            restored = await db.get(YansiV2ConversationDraft, uuid.UUID(pending["id"]))
            assert restored.status == "draft"

            # Corporate denied
            corp_user, _s, _t = await sessions.create_corporate_fixture_principal(
                db,
                email=f"corp-{uuid.uuid4().hex[:8]}@t.test",
                password="CorpPass1!",
            )
            corp = await tp.provision_brand_tenant(
                db,
                owner_user_id=corp_user.id,
                brand_name="Corp",
                slug=f"corp-{uuid.uuid4().hex[:6]}",
                product_kind=PRODUCT_CORPORATE,
                product_revision=1,
            )
            await db.commit()
            await update_brand_verification(
                db, corp.business.id, verified=True, official=False, status="active"
            )
            with pytest.raises(HTTPException) as denied:
                await direct.assert_business_direct_publish_eligibility(
                    db, business_id=corp.business.id, actor_user_id=corp_user.id
                )
            assert denied.value.detail == {
                "code": "business_direct_requires_business_product"
            }


def test_alembic_head_unchanged_no_new_migration_required():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["add_product_ownership_07i5a5"]
