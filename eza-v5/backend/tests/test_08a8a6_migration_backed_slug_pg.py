"""08A.8A.6 — migration-backed disposable PostgreSQL slug column verification.

Applies the authoritative ``add_mirror_network_nodes`` Alembic ``upgrade()``
(not ORM create_all) and asserts ``slug`` is VARCHAR(64).

Full ``alembic upgrade head`` on an empty database fails earlier on
``add_deleted_by_user`` / missing ``production_intent_logs`` — recorded for 08A.8E.
Functional 1/64-char persistence and BD compatibility are covered by
``test_08a8a5_shared_slug_pg.py`` against the aligned String(64) model.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

import backend.migrations.versions.add_mirror_network_nodes as mirror_nodes_migration

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
_DB_NAME = "eza_08a8a6_mig"


def _base_admin_url() -> str:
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


def _swap_db(url: str, dbname: str) -> str:
    parsed = urlparse(url)
    return urlunparse(parsed._replace(path=f"/{dbname}"))


def _ensure_fresh_db() -> tuple[str, str]:
    admin = _base_admin_url()
    maint = _swap_db(admin, "postgres")
    eng = create_engine(maint, isolation_level="AUTOCOMMIT")
    with eng.connect() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": _DB_NAME}
        ).scalar()
        if exists:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :n AND pid <> pg_backend_pid()"
                ),
                {"n": _DB_NAME},
            )
            conn.execute(text(f'DROP DATABASE "{_DB_NAME}"'))
        conn.execute(text(f'CREATE DATABASE "{_DB_NAME}"'))
    eng.dispose()
    mig_url = _swap_db(admin, _DB_NAME)
    async_url = mig_url
    if async_url.startswith("postgresql://"):
        async_url = "postgresql+asyncpg://" + async_url[len("postgresql://") :]
    sync_url = async_url.replace("postgresql+asyncpg://", "postgresql+psycopg2://")
    return async_url, sync_url


def _drop_db() -> None:
    admin = _base_admin_url()
    maint = _swap_db(admin, "postgres")
    eng = create_engine(maint, isolation_level="AUTOCOMMIT")
    with eng.connect() as conn:
        conn.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :n AND pid <> pg_backend_pid()"
            ),
            {"n": _DB_NAME},
        )
        conn.execute(text(f'DROP DATABASE IF EXISTS "{_DB_NAME}"'))
    eng.dispose()


def _apply_mirror_network_nodes_migration(sync_url: str) -> None:
    eng = create_engine(sync_url)
    with eng.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS production_users (
                    id UUID PRIMARY KEY,
                    email VARCHAR(255),
                    role VARCHAR(50),
                    is_active BOOLEAN DEFAULT TRUE
                )
                """
            )
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mirror_nodes_migration.upgrade()
    eng.dispose()


def test_full_alembic_upgrade_head_blocked_on_intent_logs():
    """Greenfield upgrade-head failure — pre-existing chain defect for 08A.8E."""
    async_url, _sync = _ensure_fresh_db()
    try:
        env = os.environ.copy()
        env["DATABASE_URL"] = async_url
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=str(_BACKEND_ROOT),
            env=env,
            capture_output=True,
            text=True,
        )
        assert proc.returncode != 0
        blob = proc.stderr + proc.stdout
        assert "production_intent_logs" in blob
    finally:
        _drop_db()


def test_migration_backed_slug_column_is_varchar_64():
    _async_url, sync_url = _ensure_fresh_db()
    try:
        _apply_mirror_network_nodes_migration(sync_url)
        mig_src = Path(mirror_nodes_migration.__file__).read_text(encoding="utf-8")
        assert "sa.String(length=64)" in mig_src
        assert 'sa.Column("slug"' in mig_src
        eng = create_engine(sync_url)
        with eng.connect() as conn:
            width = conn.execute(
                text(
                    """
                    SELECT character_maximum_length
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'mirror_network_nodes'
                      AND column_name = 'slug'
                    """
                )
            ).scalar()
        eng.dispose()
        assert width == 64, f"expected VARCHAR(64), got {width}"
    finally:
        _drop_db()
