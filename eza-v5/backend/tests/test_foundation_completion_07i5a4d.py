"""07I.5A.4-D — foundation completion: session freshness, auth errors, idempotency, password."""
from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.auth.deps import get_current_user, require_corporate_principal
from backend.auth.identity_realm import (
    CORPORATE_PUBLIC_AUTH_ENABLED,
    REALM_CORPORATE,
    REALM_PLATFORM,
)
from backend.auth.password_policy import (
    BCRYPT_MAX_PASSWORD_BYTES,
    validate_new_password,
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
from backend.services.yansi.dual_mode_policy import FLEXIBLE_LIVE_ANSWERS_ENABLED
from backend.services.mirror_network import yansi_v2_contract as pub


def _bearer(token: str) -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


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
    schema = "fc_07i5a4d_" + uuid.uuid4().hex[:10]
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


# --- D1 session freshness -------------------------------------------------------------


@pytest.mark.asyncio
async def test_d1_stale_orm_session_cannot_bypass_revoke():
    async with _pg_session() as Session:
        async with Session() as db_a:
            user, session_row, token = await sessions.create_corporate_fixture_principal(
                db_a,
                email=f"corp-{uuid.uuid4().hex[:8]}@t.test",
                password="CorpPass1!",
            )
            sid = session_row.id
            # Prime identity map in session A
            cached = await sessions.load_auth_session(db_a, sid)
            assert cached is not None and cached.revoked_at is None

        async with Session() as db_b:
            ok = await sessions.revoke_auth_session(db_b, sid, user_id=user.id)
            assert ok is True

        async with Session() as db_a2:
            # Fresh session still rejects
            with pytest.raises(HTTPException) as revoked:
                await sessions.assert_session_active(
                    db_a2,
                    session_id=sid,
                    user_id=user.id,
                    identity_realm=REALM_CORPORATE,
                )
            assert revoked.value.detail == {"code": "session_revoked"}

            # Same connection: load into map, then mutate via raw SQL, then assert
            # must re-read DB (populate_existing) rather than trust cache.
            row = await sessions.load_auth_session(db_a2, sid)
            assert row is not None
            # Clear revoke in DB via another connection while map still has revoked row
        async with Session() as db_c:
            await db_c.execute(
                text("UPDATE auth_sessions SET revoked_at = NULL WHERE id = :id"),
                {"id": sid},
            )
            await db_c.commit()

        async with Session() as db_a3:
            # First load caches revoked=None from DB
            primed = await sessions.load_auth_session(db_a3, sid)
            assert primed.revoked_at is None
            # Concurrent revoke
            async with Session() as db_d:
                await sessions.revoke_auth_session(db_d, sid, user_id=user.id)
            # Stale map would still show revoked_at=None; populate_existing must refresh
            with pytest.raises(HTTPException) as again:
                await sessions.assert_session_active(
                    db_a3,
                    session_id=sid,
                    user_id=user.id,
                    identity_realm=REALM_CORPORATE,
                )
            assert again.value.detail == {"code": "session_revoked"}

            # Expired
            async with Session() as db_e:
                await db_e.execute(
                    text(
                        "UPDATE auth_sessions SET revoked_at = NULL, "
                        "expires_at = :exp WHERE id = :id"
                    ),
                    {"id": sid, "exp": datetime.utcnow() - timedelta(minutes=1)},
                )
                await db_e.commit()
            with pytest.raises(HTTPException) as expired:
                await require_corporate_principal(
                    credentials=_bearer(token), db=db_a3
                )
            assert expired.value.detail in (
                {"code": "session_expired"},
                {"code": "inactive_account"},
            )


@pytest.mark.asyncio
async def test_d1_inactive_principal_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            user, _session_row, token = await sessions.create_corporate_fixture_principal(
                db,
                email=f"inact-{uuid.uuid4().hex[:8]}@t.test",
                password="CorpPass1!",
            )
            user.is_active = False
            await db.commit()
            with pytest.raises(HTTPException) as inactive:
                await require_corporate_principal(credentials=_bearer(token), db=db)
            assert inactive.value.detail == {"code": "inactive_account"}


# --- D2 auth DB error handling --------------------------------------------------------


@pytest.mark.asyncio
async def test_d2_platform_db_failure_returns_503_not_jwt_claims():
    async with _pg_session() as Session:
        async with Session() as db:
            user = await auth.create_user(
                db, email=f"plat-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            token = auth.create_access_token(user)
            with patch(
                "backend.services.production_auth.get_user_by_id",
                new=AsyncMock(side_effect=RuntimeError("db down")),
            ):
                with pytest.raises(HTTPException) as unavailable:
                    await get_current_user(credentials=_bearer(token), db=db)
            assert unavailable.value.status_code == 503
            assert unavailable.value.detail == {"code": "auth_service_unavailable"}


@pytest.mark.asyncio
async def test_d2_platform_missing_principal_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            user = await auth.create_user(
                db, email=f"gone-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            token = auth.create_access_token(user)
            await db.execute(text("DELETE FROM production_users WHERE id = :id"), {"id": user.id})
            await db.commit()
            with pytest.raises(HTTPException) as missing:
                await get_current_user(credentials=_bearer(token), db=db)
            assert missing.value.status_code == 401
            assert missing.value.detail == {"code": "principal_not_found"}


@pytest.mark.asyncio
async def test_d2_corporate_db_failure_returns_503():
    async with _pg_session() as Session:
        async with Session() as db:
            _user, _s, token = await sessions.create_corporate_fixture_principal(
                db,
                email=f"cdb-{uuid.uuid4().hex[:8]}@t.test",
                password="CorpPass1!",
            )
            with patch(
                "backend.services.production_auth.get_user_by_id",
                new=AsyncMock(side_effect=RuntimeError("db down")),
            ):
                with pytest.raises(HTTPException) as unavailable:
                    await require_corporate_principal(credentials=_bearer(token), db=db)
            assert unavailable.value.status_code == 503
            assert unavailable.value.detail == {"code": "auth_service_unavailable"}


# --- D3 idempotent provisioning -------------------------------------------------------


@pytest.mark.asyncio
async def test_d3_replay_conflict_rollback_and_concurrency():
    async with _pg_session() as Session:
        async with Session() as db:
            owner = await auth.create_user(
                db, email=f"own-{uuid.uuid4().hex[:8]}@t.test", password="OwnerPass1!"
            )
            key = f"idem-{uuid.uuid4().hex[:12]}"
            first = await tp.provision_brand_tenant_idempotent(
                db,
                principal_user_id=owner.id,
                idempotency_key=key,
                brand_name="Idem Brand",
                slug=f"idem-{uuid.uuid4().hex[:6]}",
                description="one",
            )
            await db.commit()
            assert first.replayed is False
            org_id = first.provisioned.organization.id

            # Equivalent replay
            second = await tp.provision_brand_tenant_idempotent(
                db,
                principal_user_id=owner.id,
                idempotency_key=key,
                brand_name="Idem Brand",
                slug=first.provisioned.business.slug,
                description="one",
            )
            assert second.replayed is True
            assert second.provisioned.organization.id == org_id
            assert (
                await db.execute(select(func.count()).select_from(Organization))
            ).scalar() == 1

            # Conflicting payload
            with pytest.raises(HTTPException) as conflict:
                await tp.provision_brand_tenant_idempotent(
                    db,
                    principal_user_id=owner.id,
                    idempotency_key=key,
                    brand_name="Other Brand",
                    slug=f"other-{uuid.uuid4().hex[:6]}",
                )
            assert conflict.value.status_code == 409
            assert conflict.value.detail == {"code": "provisioning_idempotency_conflict"}

            # Different principal cannot share receipt
            other = await auth.create_user(
                db, email=f"oth-{uuid.uuid4().hex[:8]}@t.test", password="OwnerPass1!"
            )
            third = await tp.provision_brand_tenant_idempotent(
                db,
                principal_user_id=other.id,
                idempotency_key=key,
                brand_name="Other Owner Brand",
                slug=f"oth-{uuid.uuid4().hex[:6]}",
            )
            await db.commit()
            assert third.replayed is False
            assert third.provisioned.organization.id != org_id

        # Retry after rollback: no receipt survives failure
        async with Session() as db:
            owner2 = await auth.create_user(
                db, email=f"rb-{uuid.uuid4().hex[:8]}@t.test", password="OwnerPass1!"
            )
            owner2_id = owner2.id
            key2 = f"fail-{uuid.uuid4().hex[:12]}"
            slug2 = f"fail-{uuid.uuid4().hex[:6]}"
            tp._FAIL_AFTER_STAGE = "idempotency_receipt"
            try:
                with pytest.raises(tp.ProvisioningInjectedFailure):
                    await tp.provision_brand_tenant_idempotent(
                        db,
                        principal_user_id=owner2_id,
                        idempotency_key=key2,
                        brand_name="Fail Brand",
                        slug=slug2,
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
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(BusinessProfile)
                    .where(BusinessProfile.owner_id == owner2_id)
                )
            ) == 0

            # Retry after rollback succeeds once
            ok = await tp.provision_brand_tenant_idempotent(
                db,
                principal_user_id=owner2_id,
                idempotency_key=key2,
                brand_name="Fail Brand",
                slug=slug2,
            )
            await db.commit()
            assert ok.replayed is False

        # Concurrent equivalent requests
        async with Session() as db:
            owner3 = await auth.create_user(
                db, email=f"cc-{uuid.uuid4().hex[:8]}@t.test", password="OwnerPass1!"
            )
            await db.commit()
            owner3_id = owner3.id
            key3 = f"conc-{uuid.uuid4().hex[:12]}"
            slug3 = f"conc-{uuid.uuid4().hex[:6]}"

        async def _attempt():
            async with Session() as db:
                result = await tp.provision_brand_tenant_idempotent(
                    db,
                    principal_user_id=owner3_id,
                    idempotency_key=key3,
                    brand_name="Conc Brand",
                    slug=slug3,
                )
                await db.commit()
                return result

        results = await asyncio.gather(_attempt(), _attempt())
        org_ids = {str(r.provisioned.organization.id) for r in results}
        assert len(org_ids) == 1
        assert sum(1 for r in results if not r.replayed) == 1
        assert sum(1 for r in results if r.replayed) == 1
        async with Session() as db:
            receipts = (
                await db.execute(
                    select(func.count())
                    .select_from(ProvisioningReceipt)
                    .where(ProvisioningReceipt.idempotency_key == key3)
                )
            ).scalar()
            assert receipts == 1
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(BusinessProfile)
                    .where(BusinessProfile.slug == slug3)
                )
            ) == 1


# --- D4 password policy ---------------------------------------------------------------


def test_d4_password_policy_matrix():
    assert validate_new_password("abcdefgh") == "abcdefgh"
    assert validate_new_password("  leading") == "  leading"  # no trim
    with pytest.raises(HTTPException) as empty:
        validate_new_password("")
    assert empty.value.detail == {"code": "password_empty"}
    with pytest.raises(HTTPException) as short:
        validate_new_password("short")
    assert short.value.detail == {"code": "password_too_short"}
    with pytest.raises(HTTPException) as none:
        validate_new_password(None)
    assert none.value.detail == {"code": "password_required"}
    # bcrypt 72-byte limit
    too_long = "a" * (BCRYPT_MAX_PASSWORD_BYTES + 1)
    with pytest.raises(HTTPException) as hasher:
        validate_new_password(too_long)
    assert hasher.value.detail == {"code": "password_exceeds_hasher_limit"}
    # Multi-byte: 40 × 'ü' (2 bytes) = 80 bytes > 72
    with pytest.raises(HTTPException) as multibyte:
        validate_new_password("ü" * 40)
    assert multibyte.value.detail == {"code": "password_exceeds_hasher_limit"}


@pytest.mark.asyncio
async def test_d4_create_user_and_reset_enforce_policy():
    async with _pg_session() as Session:
        async with Session() as db:
            with pytest.raises(HTTPException):
                await auth.create_user(
                    db, email=f"bad-{uuid.uuid4().hex[:8]}@t.test", password="short"
                )
            # social-only still allowed
            social = await auth.create_user(
                db, email=f"soc-{uuid.uuid4().hex[:8]}@t.test", password=None
            )
            assert social.password_hash is None
            user = await auth.create_user(
                db, email=f"ok-{uuid.uuid4().hex[:8]}@t.test", password="GoodPass1"
            )
            with pytest.raises(HTTPException):
                await auth.reset_user_password(db, user.email, "tiny")
            assert await auth.reset_user_password(db, user.email, "UpdatedPass9") is True
            # Login still accepts existing (verify path does not re-validate policy)
            authed = await auth.authenticate_user(
                db, user.email, "UpdatedPass9", identity_realm=REALM_PLATFORM
            )
            assert authed is not None


# --- D5 migration readiness -----------------------------------------------------------


def test_d5_alembic_head_and_preflight_script_exist():
    from pathlib import Path
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parents[1]
    preflight = root / "migrations" / "preflight_07i5a4d_registration_integrity.sql"
    assert preflight.is_file()
    text_body = preflight.read_text(encoding="utf-8")
    assert "uq_production_org_user_pair" in text_body or "org_id, user_id" in text_body
    assert "DO NOT" in text_body
    config = Config(str(root / "alembic.ini"))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["add_product_ownership_07i5a5"]
    tip = scripts.get_revision("add_product_ownership_07i5a5")
    assert tip.down_revision == "add_provisioning_receipt_07i5a4d"
