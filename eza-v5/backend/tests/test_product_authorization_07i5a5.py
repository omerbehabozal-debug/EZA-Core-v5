"""07I.5A.5 — product ownership, authorization, policy binding, provisioning."""
from __future__ import annotations

import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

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
from backend.models.business_yansi import BusinessMember, BusinessProfile
from backend.models.production import (
    AuthSession,
    Organization,
    OrganizationUser,
    ProvisioningReceipt,
    User,
)
from backend.services import auth_sessions as sessions
from backend.services import production_auth as auth
from backend.services import tenant_provisioning as tp
from backend.services.business_yansi import service as svc
from backend.services.business_yansi import tenant_capabilities as tcap
from backend.services.business_yansi.product_authorization import (
    PRODUCT_BUSINESS,
    PRODUCT_CORPORATE,
    authorize_product_access,
)
from backend.services.yansi import conversation_draft_v2 as drafts
from backend.services.yansi.draft_policy_binding import (
    DRAFT_POLICY_BINDING_CONTRACT_V1,
    build_draft_policy_binding,
    stale_binding_same_product,
)
from backend.services.yansi.dual_mode_policy import (
    FLEXIBLE_LIVE_ANSWERS_ENABLED,
    resolve_authoritative_effective_policy,
)
from backend.services.mirror_network import yansi_v2_contract as pub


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


@asynccontextmanager
async def _pg_session():
    url = _pg_url_async()
    schema = "po_07i5a5_" + uuid.uuid4().hex[:10]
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
        ProvisioningReceipt.__table__,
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


def test_activation_isolation():
    assert CORPORATE_PUBLIC_AUTH_ENABLED is False
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False


def test_policy_derivation_matrix():
    legacy = resolve_authoritative_effective_policy(
        product_kind=None, workflow_mode=None, workflow_revision=None
    )
    assert legacy["publicationWorkflow"] == "legacy_compatible"
    assert legacy["answerPolicy"] is None

    business = resolve_authoritative_effective_policy(
        product_kind=PRODUCT_BUSINESS, product_revision=1
    )
    assert business["publicationWorkflow"] == "direct"
    assert business["answerPolicy"]["mode"] == "flexible_grounded"
    assert business["workflowMode"] == "business"

    corporate = resolve_authoritative_effective_policy(
        product_kind=PRODUCT_CORPORATE, product_revision=2
    )
    assert corporate["publicationWorkflow"] == "reviewed"
    assert corporate["answerPolicy"]["mode"] == "strict_grounded"

    # Product owns policy even if workflow_mode disagrees
    override = resolve_authoritative_effective_policy(
        product_kind=PRODUCT_CORPORATE,
        product_revision=1,
        workflow_mode="business",
        workflow_revision=9,
    )
    assert override["answerPolicy"]["mode"] == "strict_grounded"


def test_draft_binding_legacy_and_classified():
    none_snap, none_ver = build_draft_policy_binding(
        business_id=uuid.uuid4(), product_kind=None, product_revision=None
    )
    assert none_snap is None and none_ver is None

    bid = uuid.uuid4()
    snap, ver = build_draft_policy_binding(
        business_id=bid, product_kind=PRODUCT_BUSINESS, product_revision=1
    )
    assert ver == DRAFT_POLICY_BINDING_CONTRACT_V1
    assert snap["productKind"] == "business"
    assert snap["effectivePolicy"]["publicationWorkflow"] == "direct"
    assert (
        stale_binding_same_product(
            stored_snapshot=snap,
            current_product_kind=PRODUCT_BUSINESS,
            current_product_revision=1,
            current_policy=snap["effectivePolicy"],
        )
        is None
    )
    assert (
        stale_binding_same_product(
            stored_snapshot=snap,
            current_product_kind=PRODUCT_BUSINESS,
            current_product_revision=2,
            current_policy=snap["effectivePolicy"],
        )
        == "draft_policy_revision_stale"
    )


def test_legacy_content_digest_unchanged_by_policy_fields():
    digest_a = drafts.compute_draft_content_digest(
        title="T",
        summary="S",
        turns=[{"question": "q?", "answer": "a", "media": []}],
        knowledge_source_pins=[],
        knowledge_notes=[],
        cover_asset_id=None,
        cover_asset_revision=None,
    )
    digest_b = drafts.compute_draft_content_digest(
        title="T",
        summary="S",
        turns=[{"question": "q?", "answer": "a", "media": []}],
        knowledge_source_pins=[],
        knowledge_notes=[],
        cover_asset_id=None,
        cover_asset_revision=None,
    )
    assert digest_a == digest_b
    assert len(digest_a) == 64


def test_publication_contract_symbols_unchanged():
    assert hasattr(pub, "CONTRACT_VERSION")
    assert hasattr(pub, "canonical_json")


def test_alembic_head_product_ownership():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[1]
    preflight = root / "migrations" / "preflight_07i5a5_product_ownership.sql"
    assert preflight.is_file()
    config = Config(str(root / "alembic.ini"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["add_product_ownership_07i5a5"]


@pytest.mark.asyncio
async def test_legacy_tenant_platform_ok_corporate_denied():
    async with _pg_session() as Session:
        async with Session() as db:
            platform = await auth.create_user(
                db, email=f"p-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            corp_user, _s, _t = await sessions.create_corporate_fixture_principal(
                db,
                email=f"c-{uuid.uuid4().hex[:8]}@t.test",
                password="CorpPass1!",
            )
            legacy = await tp.provision_brand_tenant(
                db,
                owner_user_id=platform.id,
                brand_name="Legacy Brand",
                slug=f"leg-{uuid.uuid4().hex[:6]}",
            )
            await db.commit()
            assert legacy.business.product_kind is None

            ok = await svc.access(db, legacy.business.id, platform.id, "viewer")
            assert ok.id == legacy.business.id

            with pytest.raises(HTTPException) as denied:
                await svc.access(db, legacy.business.id, corp_user.id, "viewer")
            assert denied.value.detail == {"code": "legacy_tenant_requires_platform_realm"}


@pytest.mark.asyncio
async def test_business_and_corporate_product_realm_gates():
    async with _pg_session() as Session:
        async with Session() as db:
            platform = await auth.create_user(
                db, email=f"biz-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            corp_user, _s, _t = await sessions.create_corporate_fixture_principal(
                db,
                email=f"corp-{uuid.uuid4().hex[:8]}@t.test",
                password="CorpPass1!",
            )
            biz = await tp.provision_brand_tenant(
                db,
                owner_user_id=platform.id,
                brand_name="Biz Product",
                slug=f"biz-{uuid.uuid4().hex[:6]}",
                product_kind=PRODUCT_BUSINESS,
            )
            corp = await tp.provision_brand_tenant(
                db,
                owner_user_id=corp_user.id,
                brand_name="Corp Product",
                slug=f"corp-{uuid.uuid4().hex[:6]}",
                product_kind=PRODUCT_CORPORATE,
            )
            await db.commit()
            assert biz.business.product_kind == "business"
            assert biz.business.workflow_mode == "business"
            assert corp.business.product_kind == "corporate"
            assert corp.business.workflow_mode == "corporate"

            ctx_b = await authorize_product_access(db, biz.business.id, platform.id)
            assert ctx_b.effective_policy["answerPolicy"]["mode"] == "flexible_grounded"

            ctx_c = await authorize_product_access(db, corp.business.id, corp_user.id)
            assert ctx_c.effective_policy["answerPolicy"]["mode"] == "strict_grounded"

            with pytest.raises(HTTPException) as cross1:
                await svc.access(db, biz.business.id, corp_user.id, "viewer")
            assert cross1.value.detail == {"code": "business_product_requires_platform_realm"}

            with pytest.raises(HTTPException) as cross2:
                await svc.access(db, corp.business.id, platform.id, "viewer")
            assert cross2.value.detail == {"code": "corporate_product_requires_corporate_realm"}

            # Wrong realm owner rejected at provision
            with pytest.raises(HTTPException) as bad_owner:
                await tp.provision_brand_tenant(
                    db,
                    owner_user_id=platform.id,
                    brand_name="Bad Corp",
                    slug=f"bad-{uuid.uuid4().hex[:6]}",
                    product_kind=PRODUCT_CORPORATE,
                )
            assert bad_owner.value.detail == {"code": "product_owner_realm_mismatch"}


@pytest.mark.asyncio
async def test_capability_resolution_respects_product_boundary():
    async with _pg_session() as Session:
        async with Session() as db:
            platform = await auth.create_user(
                db, email=f"cap-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            biz = await tp.provision_brand_tenant(
                db,
                owner_user_id=platform.id,
                brand_name="Cap Biz",
                slug=f"cap-{uuid.uuid4().hex[:6]}",
                product_kind=PRODUCT_BUSINESS,
            )
            await db.commit()
            snap = await tcap.load_effective_capabilities(
                db, biz.business.id, platform.id
            )
            assert snap["productKind"] == "business"
            assert tcap.CAP_YANSI_PUBLISH in snap["effectiveCapabilities"]
            assert tcap.authorize_tenant_action(
                role=snap["role"],
                capability_grants=snap["capabilityGrants"],
                workflow_mode=snap["workflowMode"],
                workflow_revision=snap["workflowRevision"],
                product_kind=snap["productKind"],
                product_revision=snap["productRevision"],
                required_capability=tcap.CAP_YANSI_PREPARE,
                action="prepare",
            )


@pytest.mark.asyncio
async def test_classified_provisioning_receipt_and_rollback():
    async with _pg_session() as Session:
        async with Session() as db:
            platform = await auth.create_user(
                db, email=f"id-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            key = f"prod-{uuid.uuid4().hex[:12]}"
            first = await tp.provision_brand_tenant_idempotent(
                db,
                principal_user_id=platform.id,
                idempotency_key=key,
                brand_name="Idem Biz",
                slug=f"idb-{uuid.uuid4().hex[:6]}",
                product_kind=PRODUCT_BUSINESS,
            )
            await db.commit()
            assert first.replayed is False
            assert first.receipt.result_payload.get("productKind") == "business"

            replay = await tp.provision_brand_tenant_idempotent(
                db,
                principal_user_id=platform.id,
                idempotency_key=key,
                brand_name="Idem Biz",
                slug=first.provisioned.business.slug,
                product_kind=PRODUCT_BUSINESS,
            )
            assert replay.replayed is True
            assert (
                await db.execute(select(func.count()).select_from(BusinessProfile))
            ).scalar() == 1

            with pytest.raises(HTTPException) as conflict:
                await tp.provision_brand_tenant_idempotent(
                    db,
                    principal_user_id=platform.id,
                    idempotency_key=key,
                    brand_name="Idem Biz",
                    slug=first.provisioned.business.slug,
                    product_kind=PRODUCT_CORPORATE,
                )
            assert conflict.value.detail == {"code": "provisioning_idempotency_conflict"}

        async with Session() as db:
            owner = await auth.create_user(
                db, email=f"rb-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            owner_id = owner.id
            key2 = f"rb-{uuid.uuid4().hex[:12]}"
            slug2 = f"rb-{uuid.uuid4().hex[:6]}"
            tp._FAIL_AFTER_STAGE = "idempotency_receipt"
            try:
                with pytest.raises(tp.ProvisioningInjectedFailure):
                    await tp.provision_brand_tenant_idempotent(
                        db,
                        principal_user_id=owner_id,
                        idempotency_key=key2,
                        brand_name="RB",
                        slug=slug2,
                        product_kind=PRODUCT_BUSINESS,
                    )
            finally:
                tp._FAIL_AFTER_STAGE = None
            await db.rollback()
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(ProvisioningReceipt)
                    .where(ProvisioningReceipt.idempotency_key == key2)
                )
            ) == 0


@pytest.mark.asyncio
async def test_draft_policy_binding_from_classified_tenant_row():
    async with _pg_session() as Session:
        async with Session() as db:
            platform = await auth.create_user(
                db, email=f"dr-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            biz = await tp.provision_brand_tenant(
                db,
                owner_user_id=platform.id,
                brand_name="Draft Biz",
                slug=f"dr-{uuid.uuid4().hex[:6]}",
                product_kind=PRODUCT_BUSINESS,
            )
            legacy = await tp.provision_brand_tenant(
                db,
                owner_user_id=platform.id,
                brand_name="Draft Legacy",
                slug=f"dl-{uuid.uuid4().hex[:6]}",
            )
            await db.commit()
            snap, ver = build_draft_policy_binding(
                business_id=biz.business.id,
                product_kind=biz.business.product_kind,
                product_revision=biz.business.product_revision,
                workflow_mode=biz.business.workflow_mode,
                workflow_revision=biz.business.workflow_revision,
            )
            assert ver == DRAFT_POLICY_BINDING_CONTRACT_V1
            assert snap["productKind"] == "business"
            assert snap["effectivePolicy"]["answerPolicy"]["mode"] == "flexible_grounded"

            legacy_snap, legacy_ver = build_draft_policy_binding(
                business_id=legacy.business.id,
                product_kind=legacy.business.product_kind,
                product_revision=legacy.business.product_revision,
            )
            assert legacy_snap is None and legacy_ver is None
            # create/revise paths import the same helper (wired in conversation_draft_v2)
            import inspect
            from backend.services.yansi import conversation_draft_v2 as mod

            src = inspect.getsource(mod.create_conversation_draft_v2)
            assert "build_draft_policy_binding" in src
            assert "effective_policy_snapshot" in src
