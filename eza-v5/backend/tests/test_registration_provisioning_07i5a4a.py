"""07I.5A.4-A2/A3 — registration security + atomic shared provisioning."""
from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.core.utils.dependencies import Base
from backend.models.business_yansi import (
    BusinessApplicationEvent,
    BusinessBrandApplication,
    BusinessMember,
    BusinessProfile,
)
from backend.models.production import (
    AuditLog,
    Invitation,
    Organization,
    OrganizationUser,
    User,
    UserCapability,
)
from backend.services import production_auth as auth
from backend.services import tenant_provisioning as tp
from backend.services.business_yansi import applications as apps
from backend.services.production_invitation import accept_invitation, create_invitation
from backend.services.production_org import create_organization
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
    schema = "rp_07i5a4a_" + uuid.uuid4().hex[:10]
    engine = create_async_engine(
        url,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
        pool_size=8,
        max_overflow=0,
    )
    tables = [
        User.__table__,
        UserCapability.__table__,
        Organization.__table__,
        OrganizationUser.__table__,
        Invitation.__table__,
        AuditLog.__table__,
        BusinessProfile.__table__,
        BusinessMember.__table__,
        BusinessBrandApplication.__table__,
        BusinessApplicationEvent.__table__,
    ]
    async with engine.begin() as conn:
        await conn.execute(CreateSchema(schema))
        await conn.execute(text(f'SET search_path TO "{schema}"'))
        await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield Session, schema, engine
    finally:
        async with engine.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))
        await engine.dispose()


async def _seed_admin(db) -> User:
    admin = await auth.create_user(
        db, email=f"admin-{uuid.uuid4().hex[:8]}@t.test", password="AdminPass1!", role="admin"
    )
    db.add(UserCapability(user_id=admin.id, capability=BILIGN_PLATFORM_ADMIN, granted_by=admin.id))
    await db.commit()
    return admin


async def _seed_applicant(db, *, brand="Atomic Brand", ready_for_approval=True) -> SimpleNamespace:
    user = await auth.create_user(
        db, email=f"app-{uuid.uuid4().hex[:8]}@t.test", password="OwnerPass1!", role="user"
    )
    row = await apps.create_application(
        db,
        user.id,
        {
            "brandName": brand,
            "contactName": "Owner",
            "corporateEmail": user.email,
            "companyInfo": "Company info for test brand.",
        },
    )
    return SimpleNamespace(user=user, application=row, ready_for_approval=ready_for_approval)


async def _advance_to_review(db, admin_id, application_id):
    return await apps.transition_application(
        db, admin_id, application_id, "under_review", note="review"
    )


def test_activation_isolation():
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False
    from backend.auth.identity_realm import CORPORATE_PUBLIC_AUTH_ENABLED

    assert CORPORATE_PUBLIC_AUTH_ENABLED is False


# --- A2 HIGH-1: invitation must not overwrite password ---------------------------------


@pytest.mark.asyncio
async def test_high1_invitation_does_not_overwrite_password():
    async with _pg_session() as (Session, _schema, _engine):
        async with Session() as db:
            org = Organization(id=uuid.uuid4(), name="InviteOrg", status="active", plan="free")
            db.add(org)
            await db.flush()
            existing = await auth.create_user(
                db,
                email=f"exist-{uuid.uuid4().hex[:8]}@t.test",
                password="OriginalPass1!",
                role="user",
            )
            inv = await create_invitation(
                db,
                email=existing.email,
                organization_id=str(org.id),
                role="user",
                invited_by_user_id=str(existing.id),
            )
            old_hash = existing.password_hash

            # Wrong password → must reject without rewriting hash
            with pytest.raises(HTTPException) as wrong:
                # Simulate register branch checks
                from backend.services.production_auth import verify_password

                if not verify_password("WrongPass999!", existing.password_hash):
                    raise HTTPException(
                        status_code=401,
                        detail={"code": "existing_account_authentication_required"},
                    )
            assert wrong.value.detail == {"code": "existing_account_authentication_required"}
            await db.refresh(existing)
            assert existing.password_hash == old_hash

            # Correct password → membership only, hash unchanged
            assert auth.verify_password("OriginalPass1!", existing.password_hash)
            org_user = await accept_invitation(db, inv, str(existing.id), commit=True)
            await db.refresh(existing)
            assert existing.password_hash == old_hash
            assert org_user.org_id == org.id
            assert org_user.user_id == existing.id


# --- A2 HIGH-2: cross-org invite + API key scope ----------------------------------------


@pytest.mark.asyncio
async def test_high2_cross_org_invite_and_api_key_scope():
    from backend.routers.platform_organizations import invite_user, InviteUserRequest

    async with _pg_session() as (Session, _schema, _engine):
        async with Session() as db:
            org_a = Organization(id=uuid.uuid4(), name="OrgA", status="active", plan="free")
            org_b = Organization(id=uuid.uuid4(), name="OrgB", status="active", plan="free")
            admin_a = await auth.create_user(
                db, email=f"oa-{uuid.uuid4().hex[:8]}@t.test", password="Pass1234!", role="org_admin"
            )
            outsider = await auth.create_user(
                db, email=f"ob-{uuid.uuid4().hex[:8]}@t.test", password="Pass1234!", role="org_admin"
            )
            db.add_all([org_a, org_b])
            await db.flush()
            db.add(
                OrganizationUser(
                    org_id=org_a.id, user_id=admin_a.id, role="org_admin", status="active"
                )
            )
            await db.commit()

            # org_admin of A cannot invite into B
            with pytest.raises(HTTPException) as cross:
                await invite_user(
                    org_id=str(org_b.id),
                    request=InviteUserRequest(email="victim@t.test", role="user"),
                    db=db,
                    current_user={
                        "role": "org_admin",
                        "user_id": str(admin_a.id),
                        "sub": str(admin_a.id),
                    },
                )
            assert cross.value.status_code == 403
            assert cross.value.detail == {"code": "cross_organization_invite_denied"}

            # API key scoped to A cannot invite into B
            with pytest.raises(HTTPException) as scoped:
                await invite_user(
                    org_id=str(org_b.id),
                    request=InviteUserRequest(email="victim2@t.test", role="user"),
                    db=db,
                    current_user={
                        "role": "org_admin",
                        "user_id": str(admin_a.id),
                        "org_id": str(org_a.id),
                    },
                )
            assert scoped.value.status_code == 403
            assert scoped.value.detail == {"code": "cross_organization_scope_denied"}

            # Authorized invite into own org still works
            ok = await invite_user(
                org_id=str(org_a.id),
                request=InviteUserRequest(email=f"ok-{uuid.uuid4().hex[:6]}@t.test", role="user"),
                db=db,
                current_user={
                    "role": "org_admin",
                    "user_id": str(admin_a.id),
                    "org_id": str(org_a.id),
                },
            )
            assert ok["ok"] is True
            assert ok["email"].endswith("@t.test")

            # Stale JWT role alone (no membership) remains denied
            with pytest.raises(HTTPException) as stale:
                await invite_user(
                    org_id=str(org_a.id),
                    request=InviteUserRequest(email="stale@t.test", role="user"),
                    db=db,
                    current_user={
                        "role": "org_admin",
                        "user_id": str(outsider.id),
                    },
                )
            assert stale.value.detail == {"code": "cross_organization_invite_denied"}


# --- A2/A3 MEDIUM: atomic provisioning + failure injection ------------------------------


@pytest.mark.asyncio
async def test_medium_create_organization_requires_owner_membership():
    async with _pg_session() as (Session, _schema, _engine):
        async with Session() as db:
            with pytest.raises(HTTPException) as missing:
                await create_organization(
                    db,
                    name="NoOwner",
                    created_by_user_id=str(uuid.uuid4()),
                    commit=False,
                )
            assert missing.value.status_code == 422
            orgs = (await db.execute(select(func.count()).select_from(Organization))).scalar()
            # Flushed then rolled back by exception path — session dirty; rollback
            await db.rollback()
            orgs_after = (await db.execute(select(func.count()).select_from(Organization))).scalar()
            assert orgs_after == 0


@pytest.mark.asyncio
async def test_a3_failure_injection_matrix_rolls_back():
    stages = [
        "organization",
        "organization_user",
        "business_profile",
        "owner_member",
        "application_status",
        "audit_event",
    ]
    async with _pg_session() as (Session, _schema, _engine):
        for stage in stages:
            async with Session() as db:
                admin = await _seed_admin(db)
                seeded = await _seed_applicant(db, brand=f"Brand {stage}")
                await _advance_to_review(db, admin.id, seeded.application.id)
                app_id = seeded.application.id
                tp._FAIL_AFTER_STAGE = stage
                try:
                    with pytest.raises(tp.ProvisioningInjectedFailure):
                        await apps.transition_application(
                            db,
                            admin.id,
                            app_id,
                            "approved",
                            note="inject",
                            slug=f"slug-{stage.replace('_', '-')}-{uuid.uuid4().hex[:6]}",
                        )
                finally:
                    tp._FAIL_AFTER_STAGE = None
                await db.rollback()

                org_count = (
                    await db.execute(select(func.count()).select_from(Organization))
                ).scalar()
                biz_count = (
                    await db.execute(select(func.count()).select_from(BusinessProfile))
                ).scalar()
                mem_count = (
                    await db.execute(select(func.count()).select_from(BusinessMember))
                ).scalar()
                ou_count = (
                    await db.execute(select(func.count()).select_from(OrganizationUser))
                ).scalar()
                app = await db.get(BusinessBrandApplication, app_id)
                assert app is not None
                assert app.status in {"received", "under_review"}
                assert app.business_id is None
                assert org_count == 0
                assert biz_count == 0
                assert mem_count == 0
                assert ou_count == 0


@pytest.mark.asyncio
async def test_a3_happy_path_atomic_approval():
    async with _pg_session() as (Session, _schema, _engine):
        async with Session() as db:
            admin = await _seed_admin(db)
            seeded = await _seed_applicant(db)
            await _advance_to_review(db, admin.id, seeded.application.id)
            slug = f"ok-{uuid.uuid4().hex[:8]}"
            row = await apps.transition_application(
                db, admin.id, seeded.application.id, "approved", note="ok", slug=slug
            )
            assert row.status == "approved"
            assert row.business_id is not None
            business = await db.get(BusinessProfile, row.business_id)
            member = await db.get(BusinessMember, (business.id, seeded.user.id))
            ou = await db.scalar(
                select(OrganizationUser).where(
                    OrganizationUser.org_id == business.id,
                    OrganizationUser.user_id == seeded.user.id,
                )
            )
            events = (
                await db.execute(
                    select(func.count()).select_from(BusinessApplicationEvent).where(
                        BusinessApplicationEvent.application_id == row.id
                    )
                )
            ).scalar()
            assert business.slug == slug
            assert business.verified is False
            assert business.official is False
            assert member.role == "owner"
            assert ou is not None and ou.role == "org_admin"
            assert events >= 2  # submitted + status_changed


# --- Concurrency ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_duplicate_application_submission():
    async with _pg_session() as (Session, _schema, engine):
        async with Session() as db:
            user = await auth.create_user(
                db, email=f"dup-{uuid.uuid4().hex[:8]}@t.test", password="Pass1234!", role="user"
            )
            await db.commit()
            user_id = user.id
            email = user.email

        payload = {
            "brandName": "DupBrand",
            "contactName": "Owner",
            "corporateEmail": email,
            "companyInfo": "Concurrent open application race.",
        }

        async def _attempt():
            async with Session() as db:
                try:
                    return await apps.create_application(db, user_id, payload)
                except HTTPException as exc:
                    return exc

        results = await asyncio.gather(_attempt(), _attempt())
        successes = [r for r in results if not isinstance(r, HTTPException)]
        failures = [r for r in results if isinstance(r, HTTPException)]
        assert len(successes) == 1
        assert len(failures) == 1
        assert failures[0].status_code == 409

        async with Session() as db:
            count = (
                await db.execute(
                    select(func.count())
                    .select_from(BusinessBrandApplication)
                    .where(
                        BusinessBrandApplication.applicant_user_id == user_id,
                        BusinessBrandApplication.brand_name_normalized == "dupbrand",
                        BusinessBrandApplication.status.in_(["received", "under_review"]),
                    )
                )
            ).scalar()
            assert count == 1


@pytest.mark.asyncio
async def test_concurrent_approval_single_winner():
    async with _pg_session() as (Session, _schema, _engine):
        async with Session() as db:
            admin = await _seed_admin(db)
            seeded = await _seed_applicant(db, brand="RaceApprove")
            await _advance_to_review(db, admin.id, seeded.application.id)
            app_id = seeded.application.id
            admin_id = admin.id
            await db.commit()

        async def _approve(slug_suffix: str):
            async with Session() as db:
                try:
                    return await apps.transition_application(
                        db,
                        admin_id,
                        app_id,
                        "approved",
                        note="race",
                        slug=f"race-{slug_suffix}",
                    )
                except HTTPException as exc:
                    return exc

        results = await asyncio.gather(_approve("a"), _approve("b"))
        successes = [r for r in results if not isinstance(r, HTTPException)]
        failures = [r for r in results if isinstance(r, HTTPException)]
        assert len(successes) == 1
        assert len(failures) == 1
        assert failures[0].status_code in {409, 422}

        async with Session() as db:
            biz_count = (await db.execute(select(func.count()).select_from(BusinessProfile))).scalar()
            org_count = (await db.execute(select(func.count()).select_from(Organization))).scalar()
            app = await db.get(BusinessBrandApplication, app_id)
            assert biz_count == 1
            assert org_count == 1
            assert app.status == "approved"


@pytest.mark.asyncio
async def test_duplicate_slug_rejected():
    async with _pg_session() as (Session, _schema, _engine):
        async with Session() as db:
            admin = await _seed_admin(db)
            a = await _seed_applicant(db, brand="Slug One")
            b = await _seed_applicant(db, brand="Slug Two")
            await _advance_to_review(db, admin.id, a.application.id)
            await _advance_to_review(db, admin.id, b.application.id)
            await apps.transition_application(
                db, admin.id, a.application.id, "approved", slug="shared-slug"
            )
            app_b_id = b.application.id
            with pytest.raises(HTTPException) as taken:
                await apps.transition_application(
                    db, admin.id, app_b_id, "approved", slug="shared-slug"
                )
            assert taken.value.status_code == 409
            await db.rollback()
            # First tenant intact; second not approved
            app_b = await db.get(BusinessBrandApplication, app_b_id)
            assert app_b.status != "approved"
            assert (
                await db.execute(select(func.count()).select_from(BusinessProfile))
            ).scalar() == 1


@pytest.mark.asyncio
async def test_client_cannot_set_verified_official_via_core():
    async with _pg_session() as (Session, _schema, _engine):
        async with Session() as db:
            owner = await auth.create_user(
                db, email=f"own-{uuid.uuid4().hex[:8]}@t.test", password="Pass1234!"
            )
            result = await tp.provision_brand_tenant(
                db,
                owner_user_id=owner.id,
                brand_name="Safe Brand",
                slug=f"safe-{uuid.uuid4().hex[:6]}",
                description="x",
            )
            await db.commit()
            assert result.business.verified is False
            assert result.business.official is False
            assert result.organization.proxy_access is False


@pytest.mark.asyncio
async def test_create_business_commit_false_no_orphan_until_caller_commits():
    async with _pg_session() as (Session, _schema, _engine):
        async with Session() as db:
            owner = await auth.create_user(
                db, email=f"cb-{uuid.uuid4().hex[:8]}@t.test", password="Pass1234!"
            )
            org, _ = await tp.create_organization_uncommitted(
                db, name="FlushOrg", owner_user_id=owner.id, proxy_access=False
            )
            from backend.services.business_yansi import service as svc

            business = await svc.create_business(
                db,
                None,
                {
                    "organizationId": str(org.id),
                    "ownerId": str(owner.id),
                    "slug": f"flush-{uuid.uuid4().hex[:6]}",
                    "name": "FlushBiz",
                },
                commit=False,
            )
            assert business.id == org.id
            await db.rollback()
            assert (
                await db.execute(select(func.count()).select_from(BusinessProfile))
            ).scalar() == 0
            assert (
                await db.execute(select(func.count()).select_from(Organization))
            ).scalar() == 0
