"""07I.5A.1 — additive Dual Mode migration on disposable PostgreSQL."""
from __future__ import annotations

import importlib.util
import os
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError


def _pg_url() -> str:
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


@contextmanager
def _sync_schema(schema: str):
    engine = create_engine(_pg_url())
    with engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
    try:
        yield engine
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


def _load_migration():
    path = (
        Path(__file__).resolve().parents[1]
        / "migrations"
        / "versions"
        / "add_dual_mode_foundation_07i5a1.py"
    )
    spec = importlib.util.spec_from_file_location("add_dual_mode_foundation_07i5a1", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _assert_pg_error(exc: Exception, *, sqlstate: str, constraint_substr: str | None = None):
    orig = getattr(exc, "orig", None) or exc
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    assert code == sqlstate, f"expected SQLSTATE {sqlstate}, got {code!r} / {exc}"
    if constraint_substr:
        assert constraint_substr in str(orig)


def test_alembic_head_chains_dual_mode_foundation():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    config = Config(str(Path(__file__).resolve().parents[1].joinpath("alembic.ini")))
    scripts = ScriptDirectory.from_config(config)
    heads = scripts.get_heads()
    assert heads == ["add_product_ownership_07i5a5"]
    dual = scripts.get_revision("add_dual_mode_foundation_07i5a1")
    assert dual.down_revision == "add_studio_kind_v2_prop"
    caps = scripts.get_revision("add_tenant_capability_foundation_07i5a2")
    assert caps.down_revision == "add_dual_mode_foundation_07i5a1"
    realm = scripts.get_revision("add_identity_realm_foundation_07i5a4a")
    assert realm.down_revision == "add_tenant_capability_foundation_07i5a2"
    integrity = scripts.get_revision("add_registration_integrity_07i5a4a")
    assert integrity.down_revision == "add_identity_realm_foundation_07i5a4a"
    receipt = scripts.get_revision("add_provisioning_receipt_07i5a4d")
    assert receipt.down_revision == "add_registration_integrity_07i5a4a"
    tip = scripts.get_revision("add_product_ownership_07i5a5")
    assert tip.down_revision == "add_provisioning_receipt_07i5a4d"


def test_disposable_pg_upgrade_preserves_legacy_rows_and_constraints():
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    migration = _load_migration()
    schema = "dm_07i5a1_" + uuid.uuid4().hex[:10]
    legacy_hash = "a" * 64
    legacy_digest = "b" * 64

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
                      status varchar(16) NOT NULL DEFAULT 'active',
                      created_at timestamptz NOT NULL DEFAULT now(),
                      updated_at timestamptz NOT NULL DEFAULT now(),
                      CONSTRAINT ck_business_status CHECK (status IN ('active','suspended','archived'))
                    )
                    """
                )
            )
            conn.execute(text("CREATE TABLE mirror_network_nodes (id uuid PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE yansi_knowledge_bundle_versions (id uuid PRIMARY KEY)"))
            conn.execute(
                text(
                    """
                    CREATE TABLE yansi_v2_conversation_drafts (
                      id uuid PRIMARY KEY,
                      business_id uuid NOT NULL REFERENCES business_profiles(id) ON DELETE CASCADE,
                      title varchar(200) NOT NULL,
                      summary varchar(500) NOT NULL DEFAULT '',
                      turns jsonb NOT NULL,
                      knowledge_source_pins jsonb NOT NULL DEFAULT '[]'::jsonb,
                      knowledge_notes jsonb NOT NULL DEFAULT '[]'::jsonb,
                      content_digest varchar(64) NOT NULL,
                      status varchar(16) NOT NULL DEFAULT 'draft',
                      revision integer NOT NULL DEFAULT 1,
                      created_by uuid NOT NULL REFERENCES production_users(id),
                      created_at timestamptz NOT NULL DEFAULT now(),
                      updated_at timestamptz NOT NULL DEFAULT now()
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    CREATE TABLE yansi_publication_versions_v2 (
                      id uuid PRIMARY KEY,
                      node_id uuid NOT NULL REFERENCES mirror_network_nodes(id) ON DELETE CASCADE,
                      publication_version integer NOT NULL,
                      contract_version varchar(64) NOT NULL,
                      response_policy varchar(16) NOT NULL,
                      content_kind varchar(16) NOT NULL,
                      content_manifest jsonb NOT NULL,
                      manifest_hash varchar(64) NOT NULL,
                      contract_hash varchar(64) NOT NULL,
                      knowledge_bundle_version_ref varchar(128),
                      knowledge_bundle_version_id uuid REFERENCES yansi_knowledge_bundle_versions(id),
                      approval_metadata jsonb,
                      created_at timestamptz NOT NULL DEFAULT now(),
                      CONSTRAINT ck_yansi_publication_versions_v2_policy
                        CHECK (response_policy IN ('open', 'grounded'))
                    )
                    """
                )
            )

            user_id = uuid.uuid4()
            org_id = uuid.uuid4()
            node_id = uuid.uuid4()
            draft_id = uuid.uuid4()
            pub_id = uuid.uuid4()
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
            conn.execute(text("INSERT INTO mirror_network_nodes (id) VALUES (:id)"), {"id": node_id})
            conn.execute(
                text(
                    """
                    INSERT INTO yansi_v2_conversation_drafts
                      (id, business_id, title, turns, content_digest, created_by)
                    VALUES
                      (:id, :biz, 'Legacy', '[]'::jsonb, :digest, :user)
                    """
                ),
                {"id": draft_id, "biz": org_id, "digest": legacy_digest, "user": user_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO yansi_publication_versions_v2
                      (id, node_id, publication_version, contract_version, response_policy,
                       content_kind, content_manifest, manifest_hash, contract_hash)
                    VALUES
                      (:id, :node, 1, 'yansi-publication-v2', 'open', 'image',
                       '{"blocks":[]}'::jsonb, :mh, :ch)
                    """
                ),
                {"id": pub_id, "node": node_id, "mh": legacy_hash, "ch": legacy_hash},
            )

        with engine.begin() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            context = MigrationContext.configure(conn)
            with Operations.context(context):
                migration.upgrade()

        with engine.connect() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            cols_biz = {
                row[0]
                for row in conn.execute(
                    text(
                        """
                        SELECT column_name FROM information_schema.columns
                        WHERE table_schema = :schema AND table_name = 'business_profiles'
                        """
                    ),
                    {"schema": schema},
                )
            }
            assert "workflow_mode" in cols_biz and "workflow_revision" in cols_biz

            draft = conn.execute(
                text(
                    """
                    SELECT content_digest, effective_policy_snapshot, digest_contract_version
                    FROM yansi_v2_conversation_drafts WHERE id = :id
                    """
                ),
                {"id": draft_id},
            ).one()
            assert draft[0] == legacy_digest
            assert draft[1] is None and draft[2] is None

            pub = conn.execute(
                text(
                    """
                    SELECT contract_hash, answer_policy, response_policy, contract_version
                    FROM yansi_publication_versions_v2 WHERE id = :id
                    """
                ),
                {"id": pub_id},
            ).one()
            assert pub[0] == legacy_hash
            assert pub[1] is None
            assert pub[2] == "open"
            assert pub[3] == "yansi-publication-v2"

        def expect_db_error(
            sql: str,
            params: dict,
            *,
            sqlstate: str,
            constraint: str | None = None,
            exc_types: tuple = (IntegrityError,),
        ) -> None:
            with engine.connect() as conn:
                conn.execute(text(f'SET search_path TO "{schema}"'))
                try:
                    conn.execute(text(sql), params)
                    conn.commit()
                    pytest.fail(f"expected SQLSTATE {sqlstate}")
                except exc_types as exc:
                    conn.rollback()
                    _assert_pg_error(exc, sqlstate=sqlstate, constraint_substr=constraint)

        # flexible_grounded exceeds varchar(16) → SQLSTATE 22001 (also cannot pass check).
        from sqlalchemy.exc import DataError

        expect_db_error(
            """
            UPDATE yansi_publication_versions_v2
            SET response_policy = 'flexible_grounded'
            WHERE id = :id
            """,
            {"id": pub_id},
            sqlstate="22001",
            exc_types=(DataError, IntegrityError),
        )
        # Short invalid policy value hits the open|grounded check → 23514.
        expect_db_error(
            """
            UPDATE yansi_publication_versions_v2
            SET response_policy = 'flex'
            WHERE id = :id
            """,
            {"id": pub_id},
            sqlstate="23514",
            constraint="ck_yansi_publication_versions_v2_policy",
        )

        with engine.begin() as conn:
            conn.execute(text(f'SET search_path TO "{schema}"'))
            conn.execute(
                text(
                    """
                    UPDATE business_profiles
                    SET workflow_mode = 'business', workflow_revision = 1
                    WHERE id = :id
                    """
                ),
                {"id": org_id},
            )

        expect_db_error(
            """
            UPDATE business_profiles
            SET workflow_mode = 'franchise', workflow_revision = 1
            WHERE id = :id
            """,
            {"id": org_id},
            sqlstate="23514",
            constraint="ck_business_workflow_mode",
        )
        expect_db_error(
            """
            UPDATE business_profiles
            SET workflow_mode = 'corporate', workflow_revision = NULL
            WHERE id = :id
            """,
            {"id": org_id},
            sqlstate="23514",
            constraint="ck_business_workflow_revision",
        )
        expect_db_error(
            """
            UPDATE business_profiles
            SET workflow_mode = 'corporate', workflow_revision = 0
            WHERE id = :id
            """,
            {"id": org_id},
            sqlstate="23514",
            constraint="ck_business_workflow_revision",
        )
