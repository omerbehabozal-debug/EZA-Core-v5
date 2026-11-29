"""07I.5A.4-B — Business & Corporate onboarding adapters."""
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
from backend.services import identity_lookup
from backend.services import production_auth as auth
from backend.services.business_yansi import applications as apps
from backend.services.business_yansi.product_authorization import (
    PRODUCT_BUSINESS,
    PRODUCT_CORPORATE,
)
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
    schema = "ob_07i5a4b_" + uuid.uuid4().hex[:10]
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


def test_activation_isolation():
    assert CORPORATE_PUBLIC_AUTH_ENABLED is False
    assert biz_onb.BUSINESS_PUBLIC_ONBOARDING_ENABLED is False
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False
    assert transport_contract()["reuseEzaToken"] is False
    assert transport_contract()["preferred"] == "http_only_secure_cookie"


def test_b1_email_uniqueness_readiness_preserves_global_unique():
    report = identity_lookup.email_uniqueness_readiness()
    assert report.dual_realm_same_email_enabled is False
    assert report.blocker is not None
    assert "create_user" in report.blocker or "UNIQUE" in report.blocker
    consumers = {c["consumer"] for c in report.consumers}
    assert "authenticate_user / load_user_for_auth" in consumers
    assert "social_auth._find_user_by_email" in consumers


@pytest.mark.asyncio
async def test_b1_realm_aware_lookup_helpers():
    async with _pg_session() as Session:
        async with Session() as db:
            platform = await auth.create_user(
                db, email=f"p-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            found = await identity_lookup.get_user_by_email_realm(
                db, platform.email, identity_realm=REALM_PLATFORM
            )
            assert found is not None and found.id == platform.id
            assert (
                await identity_lookup.get_user_by_email_realm(
                    db, platform.email, identity_realm=REALM_CORPORATE
                )
            ) is None
            assert await identity_lookup.email_taken_globally(db, platform.email) is True


@pytest.mark.asyncio
async def test_b2_business_brand_application_gate_no_self_provision():
    """07I.5A.4-B-R: POST brands submits application; no immediate provision."""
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
                    idempotency_key=f"key-{uuid.uuid4().hex[:10]}",
                    allow_fixture=False,
                )
            assert disabled.value.detail == {"code": "business_onboarding_disabled"}

            first = await biz_onb.create_business_brand(
                db,
                claims,
                brand_name="Acme Brand",
                description="hello",
                idempotency_key=f"brand-{uuid.uuid4().hex[:12]}",
                allow_fixture=True,
            )
            assert first["status"] == "received"
            assert first["provisioned"] is False
            assert first["productKindIntent"] == PRODUCT_BUSINESS
            assert first["verifiedGranted"] is False
            assert first["entitlement"]["limitEnforced"] is False
            assert (
                await db.execute(select(func.count()).select_from(BusinessProfile))
            ).scalar() == 0

            with pytest.raises(HTTPException) as dup:
                await biz_onb.create_business_brand(
                    db,
                    claims,
                    brand_name="Acme Brand",
                    description="hello",
                    idempotency_key=f"brand-{uuid.uuid4().hex[:12]}",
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
                    idempotency_key=f"n-{uuid.uuid4().hex[:10]}",
                    allow_fixture=True,
                )
            assert realm.value.detail == {
                "code": "business_onboarding_requires_platform_realm"
            }


@pytest.mark.asyncio
async def test_b3_corporate_register_login_logout_application_approval():
    async with _pg_session() as Session:
        async with Session() as db:
            with pytest.raises(HTTPException) as gated:
                await corp_onb.register_corporate_principal(
                    db,
                    email=f"c-{uuid.uuid4().hex[:8]}@t.test",
                    password="CorpPass12",
                    allow_fixture=False,
                )
            assert gated.value.detail == {"code": "corporate_auth_disabled"}

            email = f"corp-{uuid.uuid4().hex[:8]}@t.test"
            reg = await corp_onb.register_corporate_principal(
                db, email=email, password="CorpPass12", allow_fixture=True
            )
            assert reg["principal"]["identityRealm"] == REALM_CORPORATE
            assert reg["principal"]["mirrorPlan"] is None
            user_id = reg["principal"]["userId"]
            sid = reg["principal"]["sessionId"]

            login = await corp_onb.login_corporate_principal(
                db, email=email, password="CorpPass12", allow_fixture=True
            )
            assert login["principal"]["userId"] == user_id

            out = await corp_onb.logout_corporate_principal(
                db, user_id=user_id, session_id=sid
            )
            assert out["revoked"] is True

            # Application lifecycle (controlled admission)
            claims = {"user_id": user_id, "sub": user_id, "sid": login["principal"]["sessionId"]}
            app_row = await corp_onb.submit_corporate_application(
                db,
                claims,
                {
                    "brandName": "Corp Co",
                    "contactName": "Owner",
                    "corporateEmail": email,
                    "companyInfo": "Org info for controlled admission.",
                },
            )
            assert app_row.status == "received"

            admin = await auth.create_user(
                db, email=f"adm-{uuid.uuid4().hex[:8]}@t.test", password="AdminPass1!"
            )
            db.add(
                UserCapability(
                    user_id=admin.id, capability=BILIGN_PLATFORM_ADMIN, granted_by=admin.id
                )
            )
            await db.commit()
            await apps.transition_application(
                db, admin.id, app_row.id, "under_review", note="review"
            )
            approved = await apps.transition_application(
                db,
                admin.id,
                app_row.id,
                "approved",
                note="ok",
                slug=f"corp-{uuid.uuid4().hex[:6]}",
            )
            assert approved.status == "approved"
            business = await db.get(BusinessProfile, approved.business_id)
            assert business.product_kind == PRODUCT_CORPORATE
            assert business.workflow_mode == "corporate"
            assert business.verified is False

            spaces = await corp_onb.list_corporate_workspaces(db, claims)
            assert len(spaces) == 1
            assert spaces[0]["answerPolicyMode"] == "strict_grounded"


@pytest.mark.asyncio
async def test_b3_platform_cannot_submit_corporate_application():
    async with _pg_session() as Session:
        async with Session() as db:
            platform = await auth.create_user(
                db, email=f"pl-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            with pytest.raises(HTTPException) as denied:
                await corp_onb.submit_corporate_application(
                    db,
                    {"user_id": str(platform.id)},
                    {
                        "brandName": "X",
                        "contactName": "Y",
                        "corporateEmail": platform.email,
                        "companyInfo": "info",
                    },
                )
            assert denied.value.detail == {
                "code": "corporate_application_requires_corporate_realm"
            }


def test_frontend_route_architecture_files_exist():
    root = Path(__file__).resolve().parents[2] / "frontend" / "lib" / "eza" / "corporate"
    assert (root / "routes.ts").is_file()
    assert (root / "corporateSessionStore.ts").is_file()
    text_routes = (root / "routes.ts").read_text(encoding="utf-8")
    assert "/corporate/register" in text_routes
    assert "eza_token" in text_routes  # documented as never for Corporate
    store = (root / "corporateSessionStore.ts").read_text(encoding="utf-8")
    assert "eza_token" in store and "must NOT" in store


def test_alembic_head_unchanged_no_new_migration_required():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[1]
    config = Config(str(root / "alembic.ini"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["add_product_ownership_07i5a5"]
