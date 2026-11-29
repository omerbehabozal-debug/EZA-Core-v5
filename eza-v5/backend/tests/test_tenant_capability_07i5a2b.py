"""07I.5A.2-B — HTTP strict revision + persisted grant corruption fail-closed."""
from __future__ import annotations

import json
import os
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.core.utils.dependencies import Base
from backend.models.business_yansi import BusinessMember, BusinessProfile
from backend.models.production import AuditLog, Organization, User
from backend.routers import business_yansi as routes
from backend.services.business_yansi import tenant_capabilities as tcap
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.yansi.dual_mode_policy import FLEXIBLE_LIVE_ANSWERS_ENABLED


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
    if not raw.startswith("postgresql+asyncpg://"):
        pytest.skip("BLOCKED: disposable PostgreSQL URL must use postgresql scheme")
    url = make_url(raw)
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        pytest.skip("BLOCKED: disposable PostgreSQL host must be localhost")
    return raw


@asynccontextmanager
async def _pg_session():
    url = _pg_url_async()
    schema = "tc_07i5a2b_" + uuid.uuid4().hex[:10]
    engine = create_async_engine(
        url,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
        pool_size=4,
        max_overflow=0,
    )
    tables = [
        User.__table__,
        Organization.__table__,
        BusinessProfile.__table__,
        BusinessMember.__table__,
        AuditLog.__table__,
    ]
    async with engine.begin() as conn:
        await conn.execute(CreateSchema(schema))
        await conn.execute(text(f'SET search_path TO "{schema}"'))
        await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield Session, schema
    finally:
        async with engine.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))
        await engine.dispose()


async def _seed(db):
    owner = User(id=uuid.uuid4(), email=f"o-{uuid.uuid4().hex[:8]}@t.test", role="user", is_active=True)
    editor = User(id=uuid.uuid4(), email=f"e-{uuid.uuid4().hex[:8]}@t.test", role="user", is_active=True)
    viewer = User(id=uuid.uuid4(), email=f"v-{uuid.uuid4().hex[:8]}@t.test", role="user", is_active=True)
    org = Organization(id=uuid.uuid4(), name="CapBizB", status="active")
    db.add_all([owner, editor, viewer, org])
    await db.flush()
    business = BusinessProfile(
        id=org.id,
        slug=f"cb-{org.id.hex[:8]}",
        name="CapBizB",
        description="",
        owner_id=owner.id,
        status="active",
    )
    db.add(business)
    await db.flush()
    db.add_all(
        [
            BusinessMember(business_id=business.id, user_id=owner.id, role="owner"),
            BusinessMember(business_id=business.id, user_id=editor.id, role="editor"),
            BusinessMember(business_id=business.id, user_id=viewer.id, role="viewer"),
        ]
    )
    await db.commit()
    return SimpleNamespace(owner=owner, editor=editor, viewer=viewer, business=business)


CORRUPT_GRANT_PAYLOADS = [
    ["unknown"],
    ["*"],
    ["business.capability.manage"],
    [None],
    [True],
    [1],
    [{}],
    [[]],
    ["business.yansi.prepare", "unknown"],
]


# --- HTTP strict revision -------------------------------------------------------

STRICT_REJECT_VALUES = [
    True,
    False,
    1.0,
    1.5,
    "1",
    "2",
    0,
    -1,
    None,
    [1],
    {"n": 1},
]


def test_dto_strict_revision_rejects_coercion_matrix():
    for bad in STRICT_REJECT_VALUES:
        payload = {"capability": tcap.CAP_YANSI_PUBLISH, "expectedPermissionRevision": bad}
        if bad is None:
            # explicit null
            with pytest.raises(ValidationError):
                routes.MemberCapabilityMutation.model_validate(payload)
            continue
        with pytest.raises(ValidationError):
            routes.MemberCapabilityMutation.model_validate(payload)
    with pytest.raises(ValidationError):
        routes.MemberCapabilityMutation.model_validate({"capability": tcap.CAP_YANSI_PUBLISH})
    ok = routes.MemberCapabilityMutation.model_validate(
        {"capability": tcap.CAP_YANSI_PUBLISH, "expectedPermissionRevision": 1}
    )
    assert ok.expectedPermissionRevision == 1


def test_http_grant_and_revoke_strict_revision_no_side_effects(monkeypatch):
    """HTTP 422 at the boundary — SQLite app client avoids asyncpg/TestClient loop clash."""
    import asyncio
    from sqlalchemy.ext.compiler import compiles
    from sqlalchemy.dialects.postgresql import UUID as PGUUID, JSONB

    @compiles(PGUUID, "sqlite")
    def _sqlite_uuid(type_, compiler, **kw):
        return "CHAR(32)"

    @compiles(JSONB, "sqlite")
    def _sqlite_json(type_, compiler, **kw):
        return "JSON"

    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    Session = async_sessionmaker(engine, expire_on_commit=False)
    tables = [
        User.__table__,
        Organization.__table__,
        BusinessProfile.__table__,
        BusinessMember.__table__,
        AuditLog.__table__,
    ]

    async def _setup():
        async with engine.begin() as conn:
            await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
        async with Session() as db:
            return await _seed(db)

    s = asyncio.run(_setup())

    async def _db_override():
        async with Session() as session:
            yield session

    app = FastAPI()
    app.include_router(routes.router)
    app.dependency_overrides[routes.get_db] = _db_override
    app.dependency_overrides[routes.get_current_user] = lambda: {
        "user_id": str(s.owner.id),
        "role": "user",
    }

    grant_path = f"/api/business-yansi/{s.business.id}/members/{s.editor.id}/capabilities/grant"
    revoke_path = f"/api/business-yansi/{s.business.id}/members/{s.editor.id}/capabilities/revoke"

    with TestClient(app) as client:
        for path in (grant_path, revoke_path):
            for bad in STRICT_REJECT_VALUES:
                body = {"capability": tcap.CAP_YANSI_PUBLISH, "expectedPermissionRevision": bad}
                resp = client.post(
                    path,
                    content=json.dumps(body),
                    headers={"Content-Type": "application/json"},
                )
                assert resp.status_code == 422, (path, bad, resp.status_code, resp.text)
            resp_missing = client.post(
                path,
                content=json.dumps({"capability": tcap.CAP_YANSI_PUBLISH}),
                headers={"Content-Type": "application/json"},
            )
            assert resp_missing.status_code == 422

    async def _assert_untouched():
        async with Session() as db:
            member = await db.get(BusinessMember, (s.business.id, s.editor.id))
            assert member.capability_grants in ([], None) or list(member.capability_grants) == []
            assert int(member.permission_revision) == 1
            audits = (await db.scalars(select(AuditLog))).all()
            assert audits == []

    asyncio.run(_assert_untouched())

    with TestClient(app) as client:
        ok = client.post(
            grant_path,
            json={"capability": tcap.CAP_YANSI_PUBLISH, "expectedPermissionRevision": 1},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["changed"] is True
        assert ok.json()["permissionRevision"] == 2
        stale = client.post(
            grant_path,
            json={"capability": tcap.CAP_YANSI_APPROVE, "expectedPermissionRevision": 1},
        )
        assert stale.status_code == 409
        assert stale.json()["detail"] == {"code": "revision_conflict"}

    asyncio.run(engine.dispose())


# --- Persisted corruption -------------------------------------------------------

@pytest.mark.asyncio
async def test_persisted_corrupt_grants_fail_closed_matrix():
    async with _pg_session() as (Session, _schema):
        async with Session() as db:
            s = await _seed(db)

        for payload in CORRUPT_GRANT_PAYLOADS:
            async with Session() as db:
                await db.execute(
                    text(
                        """
                        UPDATE business_members
                        SET capability_grants = CAST(:payload AS jsonb),
                            permission_revision = 1
                        WHERE business_id = :b AND user_id = :u
                        """
                    ),
                    {
                        "b": s.business.id,
                        "u": s.editor.id,
                        "payload": json.dumps(payload),
                    },
                )
                await db.commit()

            async with Session() as db:
                with pytest.raises(HTTPException) as get_err:
                    await tcap.load_effective_capabilities(db, s.business.id, s.editor.id)
                assert get_err.value.status_code == 409
                assert get_err.value.detail == {"code": "capability_state_invalid"}
                # No internal payload leakage
                assert "unknown" not in str(get_err.value.detail) or get_err.value.detail == {
                    "code": "capability_state_invalid"
                }
                assert "Traceback" not in str(get_err.value.detail)

            async with Session() as db:
                with pytest.raises(HTTPException) as req_err:
                    await tcap.require_tenant_capability(
                        db, s.business.id, s.editor.id, tcap.CAP_YANSI_PREPARE
                    )
                assert req_err.value.detail == {"code": "capability_state_invalid"}

            async with Session() as db:
                with pytest.raises(HTTPException) as grant_err:
                    await tcap.grant_member_capability(
                        db,
                        s.business.id,
                        s.owner.id,
                        s.editor.id,
                        tcap.CAP_YANSI_PUBLISH,
                        expected_permission_revision=1,
                    )
                assert grant_err.value.status_code == 409
                assert grant_err.value.detail == {"code": "capability_state_invalid"}

            async with Session() as db:
                with pytest.raises(HTTPException) as revoke_err:
                    await tcap.revoke_member_capability(
                        db,
                        s.business.id,
                        s.owner.id,
                        s.editor.id,
                        tcap.CAP_YANSI_PUBLISH,
                        expected_permission_revision=1,
                    )
                assert revoke_err.value.detail == {"code": "capability_state_invalid"}

            async with Session() as db:
                row = await db.get(BusinessMember, (s.business.id, s.editor.id))
                assert int(row.permission_revision) == 1
                # Corruption left intact (no silent repair)
                stored = row.capability_grants
                assert stored == payload or json.loads(json.dumps(stored)) == payload
                audits = (
                    await db.scalars(select(AuditLog).where(AuditLog.org_id == s.business.id))
                ).all()
                assert audits == []

        # Valid grant list still works after corruption cleared.
        async with Session() as db:
            await db.execute(
                text(
                    """
                    UPDATE business_members
                    SET capability_grants = '[]'::jsonb, permission_revision = 1
                    WHERE business_id = :b AND user_id = :u
                    """
                ),
                {"b": s.business.id, "u": s.editor.id},
            )
            await db.commit()
        async with Session() as db:
            ok = await tcap.grant_member_capability(
                db,
                s.business.id,
                s.owner.id,
                s.editor.id,
                tcap.CAP_YANSI_PUBLISH,
                expected_permission_revision=1,
            )
            assert ok["changed"] is True
            assert ok["permissionRevision"] == 2


@pytest.mark.asyncio
async def test_corrupt_actor_grants_block_owner_mutation():
    async with _pg_session() as (Session, _schema):
        async with Session() as db:
            s = await _seed(db)
            await db.execute(
                text(
                    """
                    UPDATE business_members
                    SET capability_grants = CAST(:payload AS jsonb)
                    WHERE business_id = :b AND user_id = :u
                    """
                ),
                {
                    "b": s.business.id,
                    "u": s.owner.id,
                    "payload": json.dumps(["unknown"]),
                },
            )
            await db.commit()
        async with Session() as db:
            with pytest.raises(HTTPException) as err:
                await tcap.grant_member_capability(
                    db,
                    s.business.id,
                    s.owner.id,
                    s.editor.id,
                    tcap.CAP_YANSI_PUBLISH,
                    expected_permission_revision=1,
                )
            assert err.value.detail == {"code": "capability_state_invalid"}
            editor = await db.get(BusinessMember, (s.business.id, s.editor.id))
            assert int(editor.permission_revision) == 1
            assert editor.capability_grants == [] or editor.capability_grants == []


def test_client_payload_codes_remain_distinct_from_persisted():
    with pytest.raises(tcap.TenantCapabilityError) as client:
        tcap.normalize_capability_grants(["unknown"])
    assert client.value.code == "unknown_capability"
    assert client.value.status == 422
    with pytest.raises(tcap.TenantCapabilityError) as persisted:
        tcap.load_persisted_capability_grants(["unknown"])
    assert persisted.value.code == "capability_state_invalid"
    assert persisted.value.status == 409


def test_activation_isolation():
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False
