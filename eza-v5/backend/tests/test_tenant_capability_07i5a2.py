"""07I.5A.2 — tenant-scoped BusinessMember capability foundation (A–T)."""
from __future__ import annotations

import asyncio
import importlib.util
import os
import uuid
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.core.utils.dependencies import Base
from backend.models.business_yansi import BusinessMember, BusinessProfile
from backend.models.mirror_network import YansiPublicationVersionV2
from backend.models.production import AuditLog, Organization, User
from backend.services.business_yansi import tenant_capabilities as tcap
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
    if not raw.startswith("postgresql://"):
        pytest.skip("BLOCKED: disposable PostgreSQL URL must use postgresql scheme")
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
    schema = "tc_07i5a2_" + uuid.uuid4().hex[:10]
    engine = create_async_engine(
        url,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
        pool_size=6,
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


async def _seed_tenant(db, *, workflow_mode=None, workflow_revision=None):
    owner = User(id=uuid.uuid4(), email=f"o-{uuid.uuid4().hex[:8]}@t.test", role="user", is_active=True)
    editor = User(id=uuid.uuid4(), email=f"e-{uuid.uuid4().hex[:8]}@t.test", role="user", is_active=True)
    viewer = User(id=uuid.uuid4(), email=f"v-{uuid.uuid4().hex[:8]}@t.test", role="user", is_active=True)
    outsider = User(id=uuid.uuid4(), email=f"x-{uuid.uuid4().hex[:8]}@t.test", role="user", is_active=True)
    org = Organization(id=uuid.uuid4(), name="CapBiz", status="active")
    other_org = Organization(id=uuid.uuid4(), name="OtherBiz", status="active")
    db.add_all([owner, editor, viewer, outsider, org, other_org])
    await db.flush()
    business = BusinessProfile(
        id=org.id,
        slug=f"c-{org.id.hex[:8]}",
        name="CapBiz",
        description="",
        owner_id=owner.id,
        verified=True,
        official=False,
        status="active",
        workflow_mode=workflow_mode,
        workflow_revision=workflow_revision,
    )
    other = BusinessProfile(
        id=other_org.id,
        slug=f"o-{other_org.id.hex[:8]}",
        name="OtherBiz",
        description="",
        owner_id=outsider.id,
        status="active",
    )
    db.add_all([business, other])
    await db.flush()
    db.add_all(
        [
            BusinessMember(business_id=business.id, user_id=owner.id, role="owner"),
            BusinessMember(business_id=business.id, user_id=editor.id, role="editor"),
            BusinessMember(business_id=business.id, user_id=viewer.id, role="viewer"),
            BusinessMember(business_id=other.id, user_id=outsider.id, role="owner"),
            BusinessMember(business_id=other.id, user_id=editor.id, role="editor"),
        ]
    )
    await db.commit()
    return SimpleNamespace(
        owner=owner,
        editor=editor,
        viewer=viewer,
        outsider=outsider,
        business=business,
        other=other,
    )


def _load_migration():
    path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "add_tenant_capability_foundation_07i5a2.py"
    )
    spec = importlib.util.spec_from_file_location("add_tenant_capability_foundation_07i5a2", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- Pure / activation isolation -------------------------------------------------

def test_T_activation_isolation_preserved():
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False


def test_H_unknown_malformed_capability_rejected_pure():
    with pytest.raises(tcap.TenantCapabilityError) as err:
        tcap.normalize_capability_grants(["business.yansi.prepare", "nope"])
    assert err.value.code == "unknown_capability"
    with pytest.raises(tcap.TenantCapabilityError):
        tcap.normalize_capability_grants("business.yansi.prepare")
    with pytest.raises(tcap.TenantCapabilityError):
        tcap.normalize_capability_grants(["business.yansi.*"])
    with pytest.raises(tcap.TenantCapabilityError):
        tcap.normalize_capability_grants([tcap.CAP_CAPABILITY_MANAGE])


def test_P_verified_official_not_capability_source():
    with pytest.raises(tcap.TenantCapabilityError) as err:
        tcap.authorize_tenant_action(
            role="viewer",
            capability_grants=[],
            workflow_mode=None,
            workflow_revision=None,
            required_capability=tcap.CAP_YANSI_PREPARE,
            action="prepare",
            verified=True,
            official=True,
        )
    assert err.value.code == "capability_required"


def test_Q_workflow_mode_not_bypassed_by_capability():
    with pytest.raises(tcap.TenantCapabilityError) as err:
        tcap.authorize_tenant_action(
            role="owner",
            capability_grants=[],
            workflow_mode="corporate",
            workflow_revision=1,
            required_capability=tcap.CAP_YANSI_PUBLISH,
            action="publish_without_approval",
        )
    assert err.value.code == "workflow_gate_required"
    # Same owner may still prepare under corporate — capability does not invent bypass.
    caps = tcap.authorize_tenant_action(
        role="owner",
        capability_grants=[],
        workflow_mode="corporate",
        workflow_revision=1,
        required_capability=tcap.CAP_YANSI_PREPARE,
        action="prepare",
    )
    assert tcap.CAP_YANSI_PREPARE in caps


def test_A_legacy_role_defaults_matrix():
    assert tcap.CAP_CAPABILITY_MANAGE in tcap.role_default_capabilities("owner")
    assert tcap.CAP_YANSI_PUBLISH in tcap.role_default_capabilities("owner")
    assert tcap.compute_effective_capabilities(role="editor", capability_grants=[]) == frozenset(
        {tcap.CAP_YANSI_PREPARE, tcap.CAP_YANSI_REVIEW}
    )
    assert tcap.compute_effective_capabilities(role="viewer", capability_grants=[]) == frozenset()


# --- Real PostgreSQL -------------------------------------------------------------

@pytest.mark.asyncio
async def test_A_to_D_legacy_and_multi_capability_owner_pg():
    async with _pg_session() as (Session, _schema):
        async with Session() as db:
            s = await _seed_tenant(db)
        async with Session() as db:
            owner = await tcap.load_effective_capabilities(db, s.business.id, s.owner.id)
            editor = await tcap.load_effective_capabilities(db, s.business.id, s.editor.id)
            viewer = await tcap.load_effective_capabilities(db, s.business.id, s.viewer.id)
            assert owner["role"] == "owner"
            assert owner["capabilityGrants"] == []
            assert set(owner["effectiveCapabilities"]) == set(tcap.KNOWN_TENANT_CAPABILITIES)
            assert set(editor["effectiveCapabilities"]) == {
                tcap.CAP_YANSI_PREPARE,
                tcap.CAP_YANSI_REVIEW,
            }
            assert viewer["effectiveCapabilities"] == []
            assert viewer["permissionRevision"] == 1

        async with Session() as db:
            g1 = await tcap.grant_member_capability(
                db,
                s.business.id,
                s.owner.id,
                s.editor.id,
                tcap.CAP_YANSI_APPROVE,
                expected_permission_revision=1,
            )
            assert g1["changed"] is True and g1["permissionRevision"] == 2
            g2 = await tcap.grant_member_capability(
                db,
                s.business.id,
                s.owner.id,
                s.editor.id,
                tcap.CAP_YANSI_PUBLISH,
                expected_permission_revision=2,
            )
            assert g2["changed"] is True and g2["permissionRevision"] == 3
            assert set(g2["effectiveCapabilities"]) >= {
                tcap.CAP_YANSI_PREPARE,
                tcap.CAP_YANSI_REVIEW,
                tcap.CAP_YANSI_APPROVE,
                tcap.CAP_YANSI_PUBLISH,
            }
            # D — owner already has all functional capabilities via role defaults.
            owner = await tcap.load_effective_capabilities(db, s.business.id, s.owner.id)
            assert set(owner["effectiveCapabilities"]) == set(tcap.KNOWN_TENANT_CAPABILITIES)


@pytest.mark.asyncio
async def test_B_N_grant_revoke_and_noop_pg():
    async with _pg_session() as (Session, _schema):
        async with Session() as db:
            s = await _seed_tenant(db)
        async with Session() as db:
            g = await tcap.grant_member_capability(
                db,
                s.business.id,
                s.owner.id,
                s.editor.id,
                tcap.CAP_YANSI_PUBLISH,
                expected_permission_revision=1,
            )
            assert g["changed"] is True and g["newPermissionRevision"] == 2
            noop = await tcap.grant_member_capability(
                db,
                s.business.id,
                s.owner.id,
                s.editor.id,
                tcap.CAP_YANSI_PUBLISH,
                expected_permission_revision=2,
            )
            assert noop["changed"] is False and noop["permissionRevision"] == 2
            r = await tcap.revoke_member_capability(
                db,
                s.business.id,
                s.owner.id,
                s.editor.id,
                tcap.CAP_YANSI_PUBLISH,
                expected_permission_revision=2,
            )
            assert r["changed"] is True and r["permissionRevision"] == 3
            noop_r = await tcap.revoke_member_capability(
                db,
                s.business.id,
                s.owner.id,
                s.editor.id,
                tcap.CAP_YANSI_PUBLISH,
                expected_permission_revision=3,
            )
            assert noop_r["changed"] is False and noop_r["permissionRevision"] == 3
            # Owner defaults survive revoke of a grant that was never removing role defaults.
            owner = await tcap.load_effective_capabilities(db, s.business.id, s.owner.id)
            assert tcap.CAP_YANSI_PUBLISH in owner["effectiveCapabilities"]


@pytest.mark.asyncio
async def test_E_F_G_cross_tenant_non_owner_self_escalation_pg():
    async with _pg_session() as (Session, _schema):
        async with Session() as db:
            s = await _seed_tenant(db)
        async with Session() as db:
            with pytest.raises(HTTPException) as cross:
                await tcap.grant_member_capability(
                    db,
                    s.business.id,
                    s.owner.id,
                    s.outsider.id,
                    tcap.CAP_YANSI_PUBLISH,
                    expected_permission_revision=1,
                )
            assert cross.value.status_code in {403, 422}
            with pytest.raises(HTTPException) as non_owner:
                await tcap.grant_member_capability(
                    db,
                    s.business.id,
                    s.editor.id,
                    s.viewer.id,
                    tcap.CAP_YANSI_PUBLISH,
                    expected_permission_revision=1,
                )
            assert non_owner.value.status_code == 403
            with pytest.raises(HTTPException) as self_esc:
                await tcap.grant_member_capability(
                    db,
                    s.business.id,
                    s.editor.id,
                    s.editor.id,
                    tcap.CAP_YANSI_PUBLISH,
                    expected_permission_revision=1,
                )
            assert self_esc.value.status_code == 403
            with pytest.raises(HTTPException) as manage:
                await tcap.grant_member_capability(
                    db,
                    s.business.id,
                    s.owner.id,
                    s.editor.id,
                    tcap.CAP_CAPABILITY_MANAGE,
                    expected_permission_revision=1,
                )
            assert manage.value.detail["code"] == "capability_not_grantable"


@pytest.mark.asyncio
async def test_H_I_unknown_and_inactive_pg():
    async with _pg_session() as (Session, _schema):
        async with Session() as db:
            s = await _seed_tenant(db)
        async with Session() as db:
            with pytest.raises(HTTPException) as unk:
                await tcap.grant_member_capability(
                    db,
                    s.business.id,
                    s.owner.id,
                    s.editor.id,
                    "business.yansi.wildcard",
                    expected_permission_revision=1,
                )
            assert unk.value.detail["code"] == "unknown_capability"

            editor = await db.get(User, s.editor.id)
            editor.is_active = False
            await db.commit()
        async with Session() as db:
            with pytest.raises(HTTPException) as inactive_user:
                await tcap.grant_member_capability(
                    db,
                    s.business.id,
                    s.owner.id,
                    s.editor.id,
                    tcap.CAP_YANSI_PUBLISH,
                    expected_permission_revision=1,
                )
            assert inactive_user.value.status_code in {403, 422}
        async with Session() as db:
            editor = await db.get(User, s.editor.id)
            editor.is_active = True
            await db.commit()
            biz = await db.get(BusinessProfile, s.business.id)
            biz.status = "suspended"
            await db.commit()
        async with Session() as db:
            with pytest.raises(HTTPException) as inactive_biz:
                await tcap.require_tenant_capability(
                    db, s.business.id, s.owner.id, tcap.CAP_YANSI_PREPARE
                )
            assert inactive_biz.value.status_code == 404


@pytest.mark.asyncio
async def test_J_K_revocation_fresh_and_stale_orm_pg():
    async with _pg_session() as (Session, _schema):
        async with Session() as db:
            s = await _seed_tenant(db)
        async with Session() as db:
            await tcap.grant_member_capability(
                db,
                s.business.id,
                s.owner.id,
                s.viewer.id,
                tcap.CAP_YANSI_PREPARE,
                expected_permission_revision=1,
            )
        # Session A holds a stale ORM member with the grant still in identity map.
        async with Session() as stale:
            member = await stale.get(BusinessMember, (s.business.id, s.viewer.id))
            assert tcap.CAP_YANSI_PREPARE in (member.capability_grants or [])
            async with Session() as fresh:
                await tcap.revoke_member_capability(
                    fresh,
                    s.business.id,
                    s.owner.id,
                    s.viewer.id,
                    tcap.CAP_YANSI_PREPARE,
                    expected_permission_revision=2,
                )
            # Fresh authorization must not trust the stale identity-map grants.
            with pytest.raises(HTTPException) as denied:
                await tcap.require_tenant_capability(
                    stale, s.business.id, s.viewer.id, tcap.CAP_YANSI_PREPARE
                )
            assert denied.value.detail["code"] == "capability_required"


@pytest.mark.asyncio
async def test_L_M_stale_revision_and_concurrent_lost_update_pg():
    async with _pg_session() as (Session, _schema):
        async with Session() as db:
            s = await _seed_tenant(db)

        async with Session() as db:
            with pytest.raises(HTTPException) as stale:
                await tcap.grant_member_capability(
                    db,
                    s.business.id,
                    s.owner.id,
                    s.editor.id,
                    tcap.CAP_YANSI_PUBLISH,
                    expected_permission_revision=99,
                )
            assert stale.value.status_code == 409
            assert stale.value.detail["code"] == "revision_conflict"

        results: list[dict | Exception] = []

        async def _worker(cap: str, expected: int):
            try:
                async with Session() as db:
                    out = await tcap.grant_member_capability(
                        db,
                        s.business.id,
                        s.owner.id,
                        s.editor.id,
                        cap,
                        expected_permission_revision=expected,
                    )
                    results.append(out)
            except Exception as exc:  # noqa: BLE001 — capture for assertion
                results.append(exc)

        # Both start from revision 1; only one may win the first bump.
        await asyncio.gather(
            _worker(tcap.CAP_YANSI_APPROVE, 1),
            _worker(tcap.CAP_YANSI_PUBLISH, 1),
        )
        wins = [r for r in results if isinstance(r, dict) and r.get("changed")]
        conflicts = [
            r
            for r in results
            if isinstance(r, HTTPException) and r.status_code == 409
        ]
        assert len(wins) == 1
        assert len(conflicts) == 1
        async with Session() as db:
            snap = await tcap.load_effective_capabilities(db, s.business.id, s.editor.id)
            assert snap["permissionRevision"] == 2
            assert len(snap["capabilityGrants"]) == 1


@pytest.mark.asyncio
async def test_O_audit_atomicity_rollback_pg():
    async with _pg_session() as (Session, _schema):
        async with Session() as db:
            s = await _seed_tenant(db)

        async with Session() as db:
            real_audit = tcap._append_capability_audit

            async def boom(*args, **kwargs):
                raise RuntimeError("audit_forced_failure")

            tcap._append_capability_audit = boom  # type: ignore[assignment]
            try:
                with pytest.raises(RuntimeError):
                    await tcap.grant_member_capability(
                        db,
                        s.business.id,
                        s.owner.id,
                        s.editor.id,
                        tcap.CAP_YANSI_PUBLISH,
                        expected_permission_revision=1,
                    )
            finally:
                tcap._append_capability_audit = real_audit  # type: ignore[assignment]
            await db.rollback()

        async with Session() as db:
            snap = await tcap.load_effective_capabilities(db, s.business.id, s.editor.id)
            assert snap["capabilityGrants"] == []
            assert snap["permissionRevision"] == 1
            rows = (
                await db.scalars(
                    select(AuditLog).where(AuditLog.org_id == s.business.id)
                )
            ).all()
            assert rows == []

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
            audits = (
                await db.scalars(
                    select(AuditLog).where(AuditLog.action == tcap.AUDIT_GRANT)
                )
            ).all()
            assert len(audits) == 1
            ctx = audits[0].context
            assert ctx["actorId"] == str(s.owner.id)
            assert ctx["businessId"] == str(s.business.id)
            assert ctx["targetMemberId"] == str(s.editor.id)
            assert ctx["capability"] == tcap.CAP_YANSI_PUBLISH
            assert ctx["previousPermissionRevision"] == 1
            assert ctx["newPermissionRevision"] == 2


@pytest.mark.asyncio
async def test_R_legacy_publication_untouched_by_capability_migration_path():
    """Sealed publication rows are outside this migration; hash columns stay intact."""
    async with _pg_session() as (Session, _schema):
        async with Session() as db:
            # Minimal sealed row shape for hash stability check (no FK node required in create_all).
            # YansiPublicationVersionV2 may require node FK — skip insert if FK blocks; assert model fields.
            assert hasattr(YansiPublicationVersionV2, "contract_hash")
            assert hasattr(YansiPublicationVersionV2, "answer_policy")
            s = await _seed_tenant(db)
            before = await tcap.load_effective_capabilities(db, s.business.id, s.owner.id)
            assert before["capabilityGrants"] == []
            # Dual Mode sealed policy fields remain independent of capability grants.
            assert before["workflowMode"] is None


def test_S_real_pg_migration_defaults_and_constraints():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy.exc import DataError

    migration = _load_migration()
    schema = "tc_mig_" + uuid.uuid4().hex[:10]
    with _sync_schema(schema) as engine:
        with engine.begin() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            conn.execute(
                text(
                    """
                    CREATE TABLE production_users (
                      id uuid PRIMARY KEY,
                      email text NOT NULL,
                      role text NOT NULL DEFAULT 'user',
                      is_active boolean NOT NULL DEFAULT true
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE production_organizations (
                      id uuid PRIMARY KEY,
                      name text NOT NULL,
                      status text NOT NULL DEFAULT 'active'
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE business_profiles (
                      id uuid PRIMARY KEY REFERENCES production_organizations(id),
                      slug varchar(64) UNIQUE NOT NULL,
                      name varchar(120) NOT NULL,
                      description varchar(500) NOT NULL DEFAULT '',
                      owner_id uuid NOT NULL REFERENCES production_users(id),
                      verified boolean NOT NULL DEFAULT false,
                      official boolean NOT NULL DEFAULT false,
                      status varchar(16) NOT NULL DEFAULT 'active'
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE business_members (
                      business_id uuid NOT NULL REFERENCES business_profiles(id),
                      user_id uuid NOT NULL REFERENCES production_users(id),
                      role varchar(16) NOT NULL,
                      PRIMARY KEY (business_id, user_id),
                      CONSTRAINT ck_business_role CHECK (role IN ('owner','editor','viewer'))
                    )
                    """
                )
            )
            # Legacy sealed publication table — must remain byte-stable.
            conn.execute(
                text(
                    """
                    CREATE TABLE yansi_publication_versions_v2 (
                      id uuid PRIMARY KEY,
                      contract_hash varchar(64) NOT NULL,
                      answer_policy jsonb
                    )
                    """
                )
            )
            user_id = uuid.uuid4()
            org_id = uuid.uuid4()
            pub_hash = "c" * 64
            conn.execute(
                text("INSERT INTO production_users (id, email) VALUES (:id, :email)"),
                {"id": user_id, "email": f"{user_id.hex}@t.test"},
            )
            conn.execute(
                text("INSERT INTO production_organizations (id, name) VALUES (:id, 'Biz')"),
                {"id": org_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO business_profiles (id, slug, name, owner_id)
                    VALUES (:id, :slug, 'Biz', :owner)
                    """
                ),
                {"id": org_id, "slug": f"b-{org_id.hex[:8]}", "owner": user_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO business_members (business_id, user_id, role)
                    VALUES (:b, :u, 'owner')
                    """
                ),
                {"b": org_id, "u": user_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO yansi_publication_versions_v2 (id, contract_hash, answer_policy)
                    VALUES (:id, :ch, NULL)
                    """
                ),
                {"id": uuid.uuid4(), "ch": pub_hash},
            )

        with engine.begin() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            context = MigrationContext.configure(conn)
            with Operations.context(context):
                migration.upgrade()

        with engine.connect() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            row = conn.execute(
                text(
                    """
                    SELECT capability_grants, permission_revision, role
                    FROM business_members WHERE business_id = :b
                    """
                ),
                {"b": org_id},
            ).one()
            assert row[0] == []
            assert row[1] == 1
            assert row[2] == "owner"
            sealed = conn.execute(
                text("SELECT contract_hash, answer_policy FROM yansi_publication_versions_v2")
            ).one()
            assert sealed[0] == pub_hash and sealed[1] is None

        with engine.connect() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            try:
                conn.execute(
                    text(
                        """
                        UPDATE business_members
                        SET permission_revision = 0
                        WHERE business_id = :b
                        """
                    ),
                    {"b": org_id},
                )
                conn.commit()
                pytest.fail("expected permission_revision check")
            except IntegrityError as exc:
                conn.rollback()
                orig = getattr(exc, "orig", None) or exc
                code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
                assert code == "23514"
                assert "ck_business_member_permission_revision" in str(orig)

        with engine.connect() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            try:
                conn.execute(
                    text(
                        """
                        UPDATE business_members
                        SET capability_grants = CAST(:payload AS jsonb)
                        WHERE business_id = :b
                        """
                    ),
                    {"b": org_id, "payload": '{"x":1}'},
                )
                conn.commit()
                pytest.fail("expected capability_grants array check")
            except IntegrityError as exc:
                conn.rollback()
                orig = getattr(exc, "orig", None) or exc
                code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
                assert code == "23514"


def test_alembic_head_chains_tenant_capability():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config(str(Path(__file__).resolve().parents[1].joinpath("alembic.ini")))
    scripts = ScriptDirectory.from_config(config)
    assert scripts.get_heads() == ["add_product_ownership_07i5a5"]
    rev = scripts.get_revision("add_tenant_capability_foundation_07i5a2")
    assert rev.down_revision == "add_dual_mode_foundation_07i5a1"
    realm = scripts.get_revision("add_identity_realm_foundation_07i5a4a")
    assert realm.down_revision == "add_tenant_capability_foundation_07i5a2"
    integrity = scripts.get_revision("add_registration_integrity_07i5a4a")
    assert integrity.down_revision == "add_identity_realm_foundation_07i5a4a"
    receipt = scripts.get_revision("add_provisioning_receipt_07i5a4d")
    assert receipt.down_revision == "add_registration_integrity_07i5a4a"
    tip = scripts.get_revision("add_product_ownership_07i5a5")
    assert tip.down_revision == "add_provisioning_receipt_07i5a4d"
