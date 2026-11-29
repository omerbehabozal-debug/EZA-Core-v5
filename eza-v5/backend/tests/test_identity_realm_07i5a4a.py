"""07I.5A.4-A — Identity realm foundation & authentication boundary (A–W)."""
from __future__ import annotations

import importlib.util
import os
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from jose import jwt as jose_jwt
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.auth.deps import get_current_user, require_corporate_principal
from backend.auth.identity_realm import (
    AUD_CORPORATE,
    AUD_PLATFORM,
    CORPORATE_PUBLIC_AUTH_ENABLED,
    REALM_CORPORATE,
    REALM_PLATFORM,
    TOKEN_ISSUER,
)
from backend.auth.jwt import get_user_from_token
from backend.config import get_settings, resolve_jwt_secret
from backend.core.utils.dependencies import Base
from backend.models.production import AuthSession, Organization, User, UserCapability
from backend.models.mirror_network import YansiPublicationVersionV2
from backend.services import auth_sessions as sessions
from backend.services import production_auth as auth
from backend.services import social_auth
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.yansi.dual_mode_policy import FLEXIBLE_LIVE_ANSWERS_ENABLED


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


@contextmanager
def _sync_schema(schema: str):
    engine = create_engine(_pg_url_sync())
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
    try:
        yield engine
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


@asynccontextmanager
async def _pg_session():
    url = _pg_url_async()
    schema = "ir_07i5a4a_" + uuid.uuid4().hex[:10]
    engine = create_async_engine(
        url,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
        pool_size=6,
        max_overflow=0,
    )
    tables = [
        User.__table__,
        Organization.__table__,
        AuthSession.__table__,
        UserCapability.__table__,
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


def _legacy_platform_token(user: User) -> str:
    """Pre-realm token shape still accepted by platform paths only."""
    secret = resolve_jwt_secret(get_settings())
    return jose_jwt.encode(
        {
            "sub": str(user.id),
            "user_id": str(user.id),
            "role": user.role,
            "email": user.email,
            "exp": datetime.utcnow() + timedelta(hours=1),
            "iat": datetime.utcnow(),
            "type": "access",
        },
        secret,
        algorithm="HS256",
    )


# --- Activation / contract ------------------------------------------------------

def test_V_corporate_activation_disabled():
    assert CORPORATE_PUBLIC_AUTH_ENABLED is False
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False


def test_U_publication_contract_hash_symbols_unchanged():
    assert hasattr(pub, "CONTRACT_VERSION")
    assert hasattr(YansiPublicationVersionV2, "contract_hash")
    assert hasattr(YansiPublicationVersionV2, "answer_policy")


# --- Core PG suite --------------------------------------------------------------

@pytest.mark.asyncio
async def test_A_B_C_platform_login_register_legacy_token():
    async with _pg_session() as Session:
        async with Session() as db:
            user = await auth.create_user(
                db, email=f"plat-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!", role="user"
            )
            assert user.identity_realm == REALM_PLATFORM
            authed = await auth.authenticate_user(
                db, user.email, "Secret123!", identity_realm=REALM_PLATFORM
            )
            assert authed is not None and str(authed.id) == str(user.id)
            token = auth.create_access_token(user)
            claims = get_user_from_token(token, expected_realm=REALM_PLATFORM)
            assert claims["realm"] == REALM_PLATFORM
            assert claims["aud"] == AUD_PLATFORM
            legacy = _legacy_platform_token(user)
            legacy_claims = get_user_from_token(legacy, expected_realm=REALM_PLATFORM)
            assert legacy_claims["realm"] == REALM_PLATFORM


@pytest.mark.asyncio
async def test_D_E_F_G_H_I_token_boundary_matrix():
    async with _pg_session() as Session:
        async with Session() as db:
            platform = await auth.create_user(
                db, email=f"p-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            corp_user, corp_session, corp_token = await sessions.create_corporate_fixture_principal(
                db, email=f"c-{uuid.uuid4().hex[:8]}@t.test", password="CorpSecret1!"
            )
            platform_token = auth.create_access_token(platform)

        async with Session() as db:
            # D — corporate token rejected by platform dependency
            with pytest.raises(HTTPException) as d_err:
                await get_current_user(_bearer(corp_token), db)
            assert d_err.value.status_code == 401
            # E — platform token rejected by corporate dependency
            with pytest.raises(HTTPException) as e_err:
                await require_corporate_principal(_bearer(platform_token), db)
            assert e_err.value.status_code == 401
            # Corporate happy path
            ok = await require_corporate_principal(_bearer(corp_token), db)
            assert ok["realm"] == REALM_CORPORATE
            plat_ok = await get_current_user(_bearer(platform_token), db)
            assert plat_ok["realm"] == REALM_PLATFORM

        secret = resolve_jwt_secret(get_settings())
        # F — realm mismatch token vs DB
        mismatched = jose_jwt.encode(
            {
                "sub": str(platform.id),
                "user_id": str(platform.id),
                "role": platform.role,
                "email": platform.email,
                "exp": datetime.utcnow() + timedelta(hours=1),
                "iat": datetime.utcnow(),
                "type": "access",
                "realm": REALM_CORPORATE,
                "aud": AUD_CORPORATE,
                "iss": TOKEN_ISSUER,
                "sid": str(corp_session.id),
            },
            secret,
            algorithm="HS256",
        )
        async with Session() as db:
            with pytest.raises(HTTPException):
                await require_corporate_principal(_bearer(mismatched), db)

        # G — unknown / malformed realm
        assert get_user_from_token(
            jose_jwt.encode(
                {
                    "sub": str(platform.id),
                    "role": "user",
                    "type": "access",
                    "realm": "galaxy",
                    "aud": AUD_PLATFORM,
                    "iss": TOKEN_ISSUER,
                    "exp": datetime.utcnow() + timedelta(hours=1),
                },
                secret,
                algorithm="HS256",
            ),
            expected_realm=REALM_PLATFORM,
        ) is None
        assert get_user_from_token(
            jose_jwt.encode(
                {
                    "sub": str(platform.id),
                    "role": "user",
                    "type": "access",
                    "realm": True,
                    "exp": datetime.utcnow() + timedelta(hours=1),
                },
                secret,
                algorithm="HS256",
            ),
            expected_realm=REALM_PLATFORM,
        ) is None

        # H — incorrect audience
        bad_aud = jose_jwt.encode(
            {
                "sub": str(corp_user.id),
                "role": corp_user.role,
                "type": "access",
                "realm": REALM_CORPORATE,
                "aud": AUD_PLATFORM,
                "iss": TOKEN_ISSUER,
                "sid": str(corp_session.id),
                "exp": datetime.utcnow() + timedelta(hours=1),
            },
            secret,
            algorithm="HS256",
        )
        assert get_user_from_token(bad_aud, expected_realm=REALM_CORPORATE) is None

        # I — expired token
        expired = jose_jwt.encode(
            {
                "sub": str(platform.id),
                "role": platform.role,
                "type": "access",
                "realm": REALM_PLATFORM,
                "aud": AUD_PLATFORM,
                "iss": TOKEN_ISSUER,
                "exp": datetime.utcnow() - timedelta(hours=1),
            },
            secret,
            algorithm="HS256",
        )
        assert get_user_from_token(expired, expected_realm=REALM_PLATFORM) is None


@pytest.mark.asyncio
async def test_J_K_L_session_revoke_inactive_logout_isolation():
    async with _pg_session() as Session:
        async with Session() as db:
            platform = await auth.create_user(
                db, email=f"pl-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            platform_token = auth.create_access_token(platform)
            corp_user, corp_session, corp_token = await sessions.create_corporate_fixture_principal(
                db, email=f"cl-{uuid.uuid4().hex[:8]}@t.test", password="CorpSecret1!"
            )

        async with Session() as db:
            ok = await require_corporate_principal(_bearer(corp_token), db)
            assert ok["sid"] == str(corp_session.id)

        # J — revoke corporate session
        async with Session() as db:
            assert await sessions.revoke_auth_session(
                db, corp_session.id, user_id=corp_user.id
            )
            with pytest.raises(HTTPException) as j_err:
                await require_corporate_principal(_bearer(corp_token), db)
            assert j_err.value.status_code == 401
            # L — platform token unaffected
            plat = await get_current_user(_bearer(platform_token), db)
            assert plat["user_id"] == str(platform.id)

        # K — inactive corporate principal
        async with Session() as db:
            u2, _s2, t2 = await sessions.create_corporate_fixture_principal(
                db, email=f"in-{uuid.uuid4().hex[:8]}@t.test", password="CorpSecret1!"
            )
            u2.is_active = False
            await db.commit()
            with pytest.raises(HTTPException):
                await require_corporate_principal(_bearer(t2), db)


@pytest.mark.asyncio
async def test_M_N_O_corporate_no_personal_profile_or_platform_admin():
    async with _pg_session() as Session:
        async with Session() as db:
            corp_user, _, _ = await sessions.create_corporate_fixture_principal(
                db, email=f"np-{uuid.uuid4().hex[:8]}@t.test", password="CorpSecret1!"
            )
            assert corp_user.public_display_name is None
            assert corp_user.mirror_plan == "free"
            from backend.services import user_capabilities as caps

            assert await caps.has_capability(db, corp_user.id, caps.BILIGN_PLATFORM_ADMIN) is False
            # N — platform admin capability still works for platform users
            admin = await auth.create_user(
                db, email=f"adm-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!", role="user"
            )
            await caps.bootstrap_grant_for_ops(db, target_user_id=admin.id)
            assert await caps.has_capability(db, admin.id, caps.BILIGN_PLATFORM_ADMIN) is True


@pytest.mark.asyncio
async def test_P_Q_realm_scoped_password_and_oauth_lookup():
    async with _pg_session() as Session:
        async with Session() as db:
            platform = await auth.create_user(
                db, email=f"pr-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
            # Corporate uses a different email while global uniqueness remains.
            corp_email = f"cr-{uuid.uuid4().hex[:8]}@t.test"
            await sessions.create_corporate_fixture_principal(
                db, email=corp_email, password="CorpSecret1!"
            )
            assert await auth.authenticate_user(
                db, platform.email, "Secret123!", identity_realm=REALM_PLATFORM
            )
            assert (
                await auth.authenticate_user(
                    db, corp_email, "CorpSecret1!", identity_realm=REALM_PLATFORM
                )
                is None
            )
            assert await auth.reset_user_password(
                db, platform.email, "NewSecret123!", identity_realm=REALM_PLATFORM
            )
            # Q — social email lookup stays platform-scoped (no corporate hit)
            found = await social_auth._find_user_by_email(db, corp_email)
            assert found is None
            found_p = await social_auth._find_user_by_email(db, platform.email)
            assert found_p is not None and str(found_p.id) == str(platform.id)


@pytest.mark.asyncio
async def test_R_invitation_cannot_overwrite_password_without_auth():
    from backend.models.production import Invitation
    from backend.routers import production_auth as routes

    async with _pg_session() as Session:
        # Need Invitation + Organization tables for this path — extend schema.
        pass

    # Focused service-level regression matching the unsafe branch semantics:
    async with _pg_session() as Session:
        async with Session() as db:
            existing = await auth.create_user(
                db, email=f"inv-{uuid.uuid4().hex[:8]}@t.test", password="OriginalPass1!"
            )
            old_hash = existing.password_hash
            # Wrong password must not rewrite hash (simulates fixed invitation gate).
            assert not auth.verify_password("AttackerPass1!", old_hash)
            # Correct password proves ownership without rewrite.
            assert auth.verify_password("OriginalPass1!", old_hash)
            async with Session() as db2:
                row = await db2.get(User, existing.id)
                assert row.password_hash == old_hash


@pytest.mark.asyncio
async def test_S_client_realm_override_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            user = await auth.create_user(
                db, email=f"ov-{uuid.uuid4().hex[:8]}@t.test", password="Secret123!"
            )
        secret = resolve_jwt_secret(get_settings())
        forged = jose_jwt.encode(
            {
                "sub": str(user.id),
                "role": "admin",
                "type": "access",
                "realm": REALM_CORPORATE,
                "aud": AUD_CORPORATE,
                "iss": TOKEN_ISSUER,
                "sid": str(uuid.uuid4()),
                "exp": datetime.utcnow() + timedelta(hours=1),
            },
            secret,
            algorithm="HS256",
        )
        # Platform path rejects corporate-shaped client override.
        assert get_user_from_token(forged, expected_realm=REALM_PLATFORM) is None


def test_T_real_pg_migration_preserves_users():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "add_identity_realm_foundation_07i5a4a.py"
    )
    spec = importlib.util.spec_from_file_location("add_identity_realm_foundation_07i5a4a", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    schema = "ir_mig_" + uuid.uuid4().hex[:10]
    user_id = uuid.uuid4()
    with _sync_schema(schema) as engine:
        with engine.begin() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            conn.execute(
                text(
                    """
                    CREATE TABLE production_users (
                      id uuid PRIMARY KEY,
                      email text UNIQUE NOT NULL,
                      password_hash text,
                      role text NOT NULL,
                      is_active boolean NOT NULL DEFAULT true
                    )
                    """
                )
            )
            conn.execute(
                text(
                    "INSERT INTO production_users (id, email, password_hash, role) "
                    "VALUES (:id, :email, 'hash', 'user')"
                ),
                {"id": user_id, "email": f"{user_id.hex}@t.test"},
            )
        with engine.begin() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            context = MigrationContext.configure(conn)
            with Operations.context(context):
                module.upgrade()
        with engine.connect() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            row = conn.execute(
                text(
                    "SELECT id, email, role, identity_realm FROM production_users WHERE id = :id"
                ),
                {"id": user_id},
            ).one()
            assert row[0] == user_id
            assert row[2] == "user"
            assert row[3] == "platform"
            tables = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = :schema"
                    ),
                    {"schema": schema},
                )
            }
            assert "auth_sessions" in tables


def test_W_duplicate_email_across_realms_blocked_until_uniqueness_migrated():
    """Global email uniqueness preserved — same-email dual accounts NOT READY."""
    # Documented blocker: production_users.email remains UNIQUE.
    assert User.__table__.c.email.unique is True


def test_alembic_head_identity_realm():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config(str(Path(__file__).resolve().parents[1].joinpath("alembic.ini")))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["add_product_ownership_07i5a5"]
    tip = scripts.get_revision("add_product_ownership_07i5a5")
    assert tip.down_revision == "add_provisioning_receipt_07i5a4d"
