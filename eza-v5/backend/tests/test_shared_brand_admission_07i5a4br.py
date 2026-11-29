"""07I.5A.4-B-R — Shared Brand Admission Revision."""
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

from backend.auth.corporate_session_transport import transport_contract
from backend.auth.identity_realm import (
    CORPORATE_PUBLIC_AUTH_ENABLED,
    REALM_CORPORATE,
    REALM_PLATFORM,
)
from backend.core.utils.dependencies import Base
from backend.models.business_yansi import (
    BusinessApplicationEvent,
    BusinessBrandApplication,
    BusinessMember,
    BusinessProfile,
)
from backend.models.production import (
    AuthSession,
    Invitation,
    Organization,
    OrganizationUser,
    ProvisioningReceipt,
    User,
    UserCapability,
)
from backend.services import auth_sessions as sessions
from backend.services import business_onboarding as biz_onb
from backend.services import corporate_onboarding as corp_onb
from backend.services import production_auth as auth
from backend.services.business_yansi import applications as apps
from backend.services.business_yansi.brand_publication_eligibility import (
    PUBLIC_PUBLISH_REQUIRES_VERIFIED,
    assert_brand_may_publish_public,
    public_publish_block_reason,
    publication_eligibility_snapshot,
)
from backend.services.business_yansi.product_authorization import (
    PRODUCT_BUSINESS,
    PRODUCT_CORPORATE,
)
from backend.services.business_yansi.video_authority import update_brand_verification
from backend.services.user_capabilities import BILIGN_PLATFORM_ADMIN
from backend.services.yansi.dual_mode_policy import FLEXIBLE_LIVE_ANSWERS_ENABLED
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
    schema = "obr_" + uuid.uuid4().hex[:10]
    engine = create_async_engine(
        url,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
        pool_size=8,
        max_overflow=0,
    )
    tables = [
        User.__table__,
        UserCapability.__table__,
        AuthSession.__table__,
        Organization.__table__,
        OrganizationUser.__table__,
        Invitation.__table__,
        BusinessProfile.__table__,
        BusinessMember.__table__,
        BusinessBrandApplication.__table__,
        BusinessApplicationEvent.__table__,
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


def test_activation_flags_remain_disabled():
    assert CORPORATE_PUBLIC_AUTH_ENABLED is False
    assert biz_onb.BUSINESS_PUBLIC_ONBOARDING_ENABLED is False
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False
    assert PUBLIC_PUBLISH_REQUIRES_VERIFIED is True
    assert transport_contract()["reuseEzaToken"] is False


def test_eligibility_helper_blocks_unverified():
    class _Biz:
        id = uuid.uuid4()
        status = "active"
        verified = False
        official = False

    reason = public_publish_block_reason(_Biz())
    assert reason == "business_verification_required"
    with pytest.raises(HTTPException) as blocked:
        assert_brand_may_publish_public(_Biz())
    assert blocked.value.detail == {"code": "business_verification_required"}

    class _Verified:
        id = uuid.uuid4()
        status = "active"
        verified = True
        official = False

    assert public_publish_block_reason(_Verified()) is None
    snap = publication_eligibility_snapshot(_Verified())
    assert snap["mayPublishPublicBrandYansi"] is True
    assert snap["policy"]["legacySealedContentUnchanged"] is True


@pytest.mark.asyncio
async def test_business_application_not_immediate_provision():
    async with _pg_session() as Session:
        async with Session() as db:
            user = await auth.create_user(
                db, email=f"b-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            claims = {"user_id": str(user.id), "sub": str(user.id)}
            with pytest.raises(HTTPException) as disabled:
                await biz_onb.create_business_brand(
                    db,
                    claims,
                    brand_name="Acme",
                    allow_fixture=False,
                )
            assert disabled.value.detail == {"code": "business_onboarding_disabled"}

            first = await biz_onb.create_business_brand(
                db,
                claims,
                brand_name="Acme Brand",
                description="hello company",
                allow_fixture=True,
            )
            assert first["status"] == "received"
            assert first["provisioned"] is False
            assert first["verifiedGranted"] is False
            assert first["officialGranted"] is False
            assert first["productKindIntent"] == PRODUCT_BUSINESS
            assert first["lifecycle"] == "shared_BusinessBrandApplication"
            assert first["applicationId"]
            assert (
                await db.execute(select(func.count()).select_from(BusinessProfile))
            ).scalar() == 0

            # Open-application uniqueness (admission idempotency)
            with pytest.raises(HTTPException) as dup:
                await biz_onb.create_business_brand(
                    db,
                    claims,
                    brand_name="Acme Brand",
                    description="hello company",
                    allow_fixture=True,
                )
            assert dup.value.detail == {"code": "application_already_open"}

            # Corporate principal cannot use Business adapter
            corp, _s, _t = await sessions.create_corporate_fixture_principal(
                db,
                email=f"cx-{uuid.uuid4().hex[:8]}@t.test",
                password="CorpPass1!",
            )
            with pytest.raises(HTTPException) as realm:
                await biz_onb.create_business_brand(
                    db,
                    {"user_id": str(corp.id)},
                    brand_name="Nope",
                    allow_fixture=True,
                )
            assert realm.value.detail == {
                "code": "business_onboarding_requires_platform_realm"
            }


@pytest.mark.asyncio
async def test_shared_approval_classifies_business_and_corporate():
    async with _pg_session() as Session:
        async with Session() as db:
            admin = await auth.create_user(
                db, email=f"adm-{uuid.uuid4().hex[:8]}@t.test", password="AdminPass1!"
            )
            db.add(
                UserCapability(
                    user_id=admin.id, capability=BILIGN_PLATFORM_ADMIN, granted_by=admin.id
                )
            )
            await db.commit()

            # Platform → Business
            platform = await auth.create_user(
                db, email=f"p-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            biz_app = await biz_onb.create_business_brand(
                db,
                {"user_id": str(platform.id)},
                brand_name="Biz Co",
                company_info="Platform brand application",
                allow_fixture=True,
            )
            await apps.transition_application(
                db, admin.id, biz_app["applicationId"], "under_review"
            )
            approved_biz = await apps.transition_application(
                db,
                admin.id,
                biz_app["applicationId"],
                "approved",
                note="ok",
                slug=f"biz-{uuid.uuid4().hex[:6]}",
            )
            business = await db.get(BusinessProfile, approved_biz.business_id)
            assert business.product_kind == PRODUCT_BUSINESS
            assert business.workflow_mode == "business"
            assert business.verified is False
            assert business.official is False

            spaces = await biz_onb.list_business_workspaces(
                db, {"user_id": str(platform.id)}
            )
            assert len(spaces) == 1
            assert spaces[0]["publicationWorkflow"] == "direct"
            assert spaces[0]["mayPublishPublicBrandYansi"] is False

            # Verification is a separate admin step
            verified_row = await update_brand_verification(
                db,
                business.id,
                verified=True,
                official=False,
                status="active",
            )
            assert verified_row.verified is True
            spaces2 = await biz_onb.list_business_workspaces(
                db, {"user_id": str(platform.id)}
            )
            assert spaces2[0]["mayPublishPublicBrandYansi"] is True

            # Corporate path unchanged
            email = f"corp-{uuid.uuid4().hex[:8]}@t.test"
            reg = await corp_onb.register_corporate_principal(
                db, email=email, password="CorpPass12", allow_fixture=True
            )
            claims = {
                "user_id": reg["principal"]["userId"],
                "sub": reg["principal"]["userId"],
                "sid": reg["principal"]["sessionId"],
            }
            corp_app = await corp_onb.submit_corporate_application(
                db,
                claims,
                {
                    "brandName": "Corp Co",
                    "contactName": "Owner",
                    "corporateEmail": email,
                    "companyInfo": "Org info for controlled admission.",
                },
            )
            await apps.transition_application(
                db, admin.id, corp_app.id, "under_review"
            )
            approved_corp = await apps.transition_application(
                db,
                admin.id,
                corp_app.id,
                "approved",
                note="ok",
                slug=f"corp-{uuid.uuid4().hex[:6]}",
            )
            corp_biz = await db.get(BusinessProfile, approved_corp.business_id)
            assert corp_biz.product_kind == PRODUCT_CORPORATE
            assert corp_biz.workflow_mode == "corporate"
            assert corp_biz.verified is False


@pytest.mark.asyncio
async def test_no_second_application_system():
    """Business adapter must reuse BusinessBrandApplication rows."""
    async with _pg_session() as Session:
        async with Session() as db:
            user = await auth.create_user(
                db, email=f"one-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            out = await biz_onb.submit_business_brand_application(
                db,
                {"user_id": str(user.id)},
                brand_name="Single System",
                company_info="reuse check",
                allow_fixture=True,
            )
            row = await db.get(BusinessBrandApplication, uuid.UUID(out["applicationId"]))
            assert row is not None
            assert row.status == "received"
            assert row.applicant_user_id == user.id
            assert (
                await db.execute(select(func.count()).select_from(BusinessBrandApplication))
            ).scalar() == 1


def test_alembic_head_unchanged():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["add_product_ownership_07i5a5"]
