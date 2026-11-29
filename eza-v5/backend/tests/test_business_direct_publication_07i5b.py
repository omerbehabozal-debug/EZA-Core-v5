"""07I.5B — Business simple creation & direct publication."""
from __future__ import annotations

import asyncio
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

from backend.auth.identity_realm import (
    CORPORATE_PUBLIC_AUTH_ENABLED,
    REALM_CORPORATE,
    REALM_PLATFORM,
)
from backend.core.utils.dependencies import Base
from backend.models.business_brand_assets import BusinessBrandAsset
from backend.models.business_yansi import (
    BusinessKnowledgeVersion,
    BusinessMember,
    BusinessProfile,
)
from backend.models.mirror_network import YansiPublicationVersionV2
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
from backend.services import business_simple_creation as simple
from backend.services import production_auth as auth
from backend.services import tenant_provisioning as tp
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


@asynccontextmanager
async def _pg_session():
    url = _pg_url_async()
    _allow_text_vector_without_pgvector()
    schema = "bdir_" + uuid.uuid4().hex[:10]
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
    ]
    # MirrorNetworkNode imported lazily — needed for publish
    from backend.models.mirror_network import MirrorNetworkNode

    tables.append(MirrorNetworkNode.__table__)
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
    return SimpleNamespace(owner=owner, business=business, claims={"user_id": str(owner.id)})


def test_activation_isolation():
    assert CORPORATE_PUBLIC_AUTH_ENABLED is False
    assert onboarding.BUSINESS_PUBLIC_ONBOARDING_ENABLED is False
    assert simple.BUSINESS_SIMPLE_CREATION_ENABLED is False
    assert direct.BUSINESS_DIRECT_PUBLICATION_ENABLED is False
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False
    notes = direct.verification_lifecycle_notes()
    assert notes["revokeVerified"]["rewritesSealedPublications"] is False
    assert notes["revokeVerified"]["autoHidesLegacyPublications"] is False


@pytest.mark.asyncio
async def test_prepare_sources_optional_pool_and_document_text():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            with pytest.raises(HTTPException) as gated:
                await simple.prepare_business_sources(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    creator_text="Kisa",
                    allow_fixture=False,
                )
            assert gated.value.detail == {"code": "business_simple_creation_disabled"}

            long_text = (
                "Bu marka urunu dogal malzemelerle uretilir. "
                "Musteriler uc ay iade hakkina sahiptir.\n\n"
                "Destek ekibi hafta ici yanit verir. "
                "Kargo ucretsiz kampanyalar duyurulur."
            )
            prepared = await simple.prepare_business_sources(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                creator_text=long_text,
                document_text=long_text + "\nPDF metin katmani ornegi burada yer alir.",
                title="Kaynak",
                allow_fixture=True,
            )
            assert prepared["knowledgePoolMandatory"] is False
            assert prepared["paidOcrUsed"] is False
            assert len(prepared["knowledgeSourcePins"]) == 2
            assert all(p["sourceUsageAllowed"] for p in prepared["preparedSources"])
            assert all(not p["publicOriginalExposed"] for p in prepared["preparedSources"])
            assert all(p.get("publicAllowed") is False for p in prepared["preparedSources"] if p["kind"] in {"creator", "document"})
            assert (
                await db.execute(select(func.count()).select_from(BusinessKnowledgeVersion))
            ).scalar() == 2

            with pytest.raises(HTTPException) as no_text:
                await simple.prepare_business_sources(
                    db,
                    seeded.claims,
                    business_id=seeded.business.id,
                    pdf_bytes=b"%PDF-1.4\n%%EOF\n",
                    allow_fixture=True,
                )
            assert no_text.value.detail["code"] in {
                "pdf_no_text_layer",
                "pdf_malformed",
                "pdf_empty",
            }


@pytest.mark.asyncio
async def test_direct_publish_creator_confirmation_idempotent_and_unverified_block():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            claims = seeded.claims
            biz_id = seeded.business.id

            draft = await simple.create_simple_conversation_draft(
                db,
                claims,
                business_id=biz_id,
                title="Basit Yansi",
                summary="Ozet",
                turns=_turns(2),
                allow_fixture=True,
            )
            assert draft["status"] == "draft"
            assert draft["creationPath"] == "business_simple"

            key = f"pub-{uuid.uuid4().hex[:12]}"
            first = await direct.publish_business_direct_conversation(
                db,
                claims,
                business_id=biz_id,
                draft_id=draft["id"],
                expected_draft_revision=draft["revision"],
                slug=f"y-{uuid.uuid4().hex[:8]}",
                idempotency_key=key,
                allow_fixture=True,
            )
            assert first["confirmationKind"] == direct.CREATOR_DIRECT_CONFIRMATION
            assert first["corporateEditorialApproval"] is False
            assert first["publicationWorkflow"] == "direct"
            assert first["idempotent"] is False
            assert first["publicationVersion"] == 1

            second = await direct.publish_business_direct_conversation(
                db,
                claims,
                business_id=biz_id,
                draft_id=draft["id"],
                idempotency_key=key,
                allow_fixture=True,
            )
            assert second["idempotent"] is True
            assert second["publicationVersion"] == first["publicationVersion"]
            assert second["contractHash"] == first["contractHash"]

            # Verification lifecycle: revoke blocks NEW publishes only
            await update_brand_verification(
                db, biz_id, verified=False, official=False, status="active"
            )
            other = await simple.create_simple_conversation_draft(
                db,
                claims,
                business_id=biz_id,
                title="Blocked",
                turns=_turns(1),
                allow_fixture=True,
            )
            with pytest.raises(HTTPException) as blocked:
                await direct.publish_business_direct_conversation(
                    db,
                    claims,
                    business_id=biz_id,
                    draft_id=other["id"],
                    idempotency_key=f"x-{uuid.uuid4().hex[:10]}",
                    allow_fixture=True,
                )
            assert blocked.value.detail == {"code": "business_verification_required"}
            # Prior sealed publication remains
            assert (
                await db.execute(select(func.count()).select_from(YansiPublicationVersionV2))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_atomic_confirmation_rollback_on_failure():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            draft = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Rollback",
                turns=_turns(1),
                allow_fixture=True,
            )
            row = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            await direct._ensure_creator_confirmation(
                db,
                business_id=seeded.business.id,
                actor_user_id=seeded.owner.id,
                draft=row,
            )
            assert row.status == "approved"
            assert row.approval_note == direct.CREATOR_DIRECT_CONFIRMATION
            await db.rollback()
            restored = await db.get(YansiV2ConversationDraft, uuid.UUID(draft["id"]))
            assert restored.status == "draft"
            assert restored.approved_by is None


@pytest.mark.asyncio
async def test_image_only_direct_publication():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            asset = BusinessBrandAsset(
                id=uuid.uuid4(),
                business_id=seeded.business.id,
                asset_type="image",
                title="Cover",
                locator_kind="storage",
                locator=f"brand-assets/{seeded.business.id}/{uuid.uuid4().hex}.png",
                public_allowed=True,
                status="published",
                created_by=seeded.owner.id,
                approved_by=seeded.owner.id,
                revision=1,
            )
            db.add(asset)
            await db.commit()
            out = await direct.publish_business_direct_image(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                asset_id=str(asset.id),
                expected_asset_revision=1,
                title="Gorsel Yansi",
                description="Tek gorsel",
                slug=f"img-{uuid.uuid4().hex[:8]}",
                idempotency_key=f"img-{uuid.uuid4().hex[:10]}",
                allow_fixture=True,
            )
            assert out["conversationTurnsManufactured"] is False
            assert out["confirmationKind"] == direct.CREATOR_DIRECT_CONFIRMATION
            assert out["publicationVersion"] == 1


@pytest.mark.asyncio
async def test_corporate_direct_publish_denied_reviewed_untouched():
    async with _pg_session() as Session:
        async with Session() as db:
            corp_user, _s, _t = await sessions.create_corporate_fixture_principal(
                db,
                email=f"corp-{uuid.uuid4().hex[:8]}@t.test",
                password="CorpPass1!",
            )
            corp = await tp.provision_brand_tenant(
                db,
                owner_user_id=corp_user.id,
                brand_name="Corp Co",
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
            assert corp.business.workflow_mode == "corporate"
            assert corp.business.product_kind == PRODUCT_CORPORATE


@pytest.mark.asyncio
async def test_concurrent_direct_publish_same_idempotency_key():
    """Publish-stage idempotency race (draft pre-approved).

    Creator-confirmation concurrent revision_conflict is a separate stage issue:
    two sessions advancing the same draft revision collide before the shared
    v2Idempotency map is consulted. Reported separately — not fixed here.
    """
    from backend.models.mirror_network import MirrorNetworkNode
    from backend.services.yansi import conversation_draft_v2 as drafts

    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            created = await simple.create_simple_conversation_draft(
                db,
                seeded.claims,
                business_id=seeded.business.id,
                title="Race",
                turns=_turns(1),
                allow_fixture=True,
            )
            reviewed = await drafts.transition_conversation_draft_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                draft_id=created["id"],
                target="review",
                expected_revision=created["revision"],
            )
            approved = await drafts.transition_conversation_draft_v2(
                db,
                business_id=str(seeded.business.id),
                actor_user_id=str(seeded.owner.id),
                draft_id=reviewed["id"],
                target="approved",
                expected_revision=reviewed["revision"],
                approval_note=direct.CREATOR_DIRECT_CONFIRMATION,
            )
            node = MirrorNetworkNode(
                id=uuid.uuid4(),
                slug=f"race-{uuid.uuid4().hex[:8]}",
                user_id=seeded.owner.id,
                visibility="private",
                safety_status="open",
                card_title="Race",
                card_date="2026-11-29",
                public_payload={"yansiV2": True},
                private_payload={},
                artifact_kind="legacy_landing",
                journey_version=1,
                freeze_status="non_frozen",
                current_v2_publication_version=None,
            )
            db.add(node)
            await db.commit()
            biz_id = seeded.business.id
            owner_id = seeded.owner.id
            draft_id = approved["id"]
            rev = approved["revision"]
            node_id = str(node.id)
            key = "concurrent-direct-key"

        async def worker():
            async with Session() as wdb:
                return await direct.publish_business_direct_conversation(
                    wdb,
                    {"user_id": str(owner_id)},
                    business_id=biz_id,
                    draft_id=draft_id,
                    expected_draft_revision=rev,
                    node_id=node_id,
                    expected_current_version=None,
                    idempotency_key=key,
                    allow_fixture=True,
                )

        results = await asyncio.gather(worker(), worker(), return_exceptions=True)
        oks = [r for r in results if isinstance(r, dict)]
        errs = [r for r in results if isinstance(r, BaseException)]
        assert len(oks) == 2, f"expected both to resolve, got oks={oks} errs={errs}"
        assert {r["publicationVersion"] for r in oks} == {1}
        assert oks[0]["contractHash"] == oks[1]["contractHash"]
        assert sum(1 for r in oks if r["idempotent"]) >= 1


def test_alembic_head_unchanged():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["add_product_ownership_07i5a5"]
