"""07I.4D optional disposable Postgres/Redis integration checks.

Skips clearly when isolated URLs are absent — never reads production DATABASE_URL.
Deep identity-map / archive proofs live in test_yansi_v2_07i4f_integration.py.
"""
from __future__ import annotations

import uuid

import pytest

from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi.live_sources_loader import LiveSourcesLoadError, load_bundle_live_sources
from backend.tests.test_yansi_v2_bundle_retrieval_postgres import _require_url


@pytest.mark.asyncio
async def test_live_sources_missing_row_returns_empty_on_disposable_postgres():
    """Missing refs → empty map. Undefined schema/table → LiveSourcesLoadError (≠ empty)."""
    raw = _require_url()
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.schema import CreateSchema, DropSchema

    from backend.core.utils.dependencies import Base
    from backend.models.business_yansi import BusinessKnowledgeVersion, BusinessProfile
    from backend.models.production import Organization, User

    schema = "yansi_07i4d_" + uuid.uuid4().hex[:12]
    engine = create_async_engine(
        raw,
        connect_args={"server_settings": {"search_path": schema}},
        pool_size=2,
        max_overflow=0,
    )
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema))
            await conn.run_sync(
                lambda sync: Base.metadata.create_all(
                    sync,
                    tables=[
                        User.__table__,
                        Organization.__table__,
                        BusinessProfile.__table__,
                        BusinessKnowledgeVersion.__table__,
                    ],
                )
            )
        async with Session() as db:
            items = [{
                "sourceKind": "knowledge_version",
                "sourceRefId": str(uuid.uuid4()),
            }]
            loaded = await load_bundle_live_sources(
                db,
                items,
                business_id=str(uuid.uuid4()),
            )
            assert loaded["knowledge_versions"] == {}
    finally:
        async with engine.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))
        await engine.dispose()


@pytest.mark.asyncio
async def test_live_sources_db_error_not_empty_map():
    """Infrastructure failure must raise — not look like 'source absent'."""
    class BoomDB:
        async def execute(self, stmt):  # noqa: ARG002
            raise RuntimeError("disk full")

        @property
        def no_autoflush(self):
            from contextlib import nullcontext
            return nullcontext()

    with pytest.raises(LiveSourcesLoadError) as raised:
        await load_bundle_live_sources(
            BoomDB(),
            [{"sourceKind": "knowledge_version", "sourceRefId": str(uuid.uuid4())}],
            business_id=str(uuid.uuid4()),
        )
    assert raised.value.code == "live_sources_unavailable"


@pytest.mark.asyncio
async def test_redis_unavailable_fail_closed(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "redis")
    monkeypatch.delenv("EZA_ENV", raising=False)

    async def none_redis():
        return None

    monkeypatch.setattr(budget, "_redis", none_redis)
    with pytest.raises(budget.LiveAnswerBudgetError) as raised:
        await budget.reserve_live_answer(
            business_id=str(uuid.uuid4()),
            user_id="user-1",
            ip_hash=None,
        )
    assert raised.value.code == "budget_unavailable"


@pytest.mark.asyncio
async def test_memory_ledger_concurrency_counts(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "2")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_LIMIT", "10")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "5")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_PLATFORM_DAILY_USD", "10")
    monkeypatch.setattr(
        "backend.security.production_surface.is_production_runtime",
        lambda: False,
    )
    budget.reset_live_answer_budget_for_tests()
    biz = str(uuid.uuid4())
    r1 = await budget.reserve_live_answer(business_id=biz, user_id="u", ip_hash=None, costed=False)
    r2 = await budget.reserve_live_answer(business_id=biz, user_id="u", ip_hash=None, costed=False)
    await budget.settle_live_answer(r1, outcome="settled", prompt_tokens=0, completion_tokens=0)
    await budget.settle_live_answer(r2, outcome="settled", prompt_tokens=0, completion_tokens=0)
    with pytest.raises(budget.LiveAnswerBudgetError) as raised:
        await budget.reserve_live_answer(business_id=biz, user_id="u", ip_hash=None, costed=False)
    assert raised.value.code == "quota_user"
