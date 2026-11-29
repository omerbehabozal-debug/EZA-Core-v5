"""07I.4F real disposable Postgres/Redis integration.

Never reads production DATABASE_URL / REDIS_URL. PASS only when isolated
containers are reachable on localhost non-default ports.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.core.utils.dependencies import Base
from backend.models.business_yansi import BusinessKnowledgeVersion, BusinessProfile
from backend.models.production import Organization, User
from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi.live_sources_loader import load_bundle_live_sources


_FORBIDDEN_REDIS = ("amazonaws", "upstash", "redislabs", "railway", "render.com", "azure")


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
        raw = ""
    if not raw:
        pytest.skip(
            "BLOCKED: disposable PostgreSQL yok — BILIGN_YANSI_V2_PG_TEST_URL ayarlanmadı. "
            "Gerçek identity-map E2E bu ortamda ÇALIŞTIRILMADI."
        )
    if raw.startswith("postgresql://"):
        raw = "postgresql+asyncpg://" + raw[len("postgresql://"):]
    if not raw.startswith("postgresql+asyncpg://"):
        pytest.skip("BLOCKED: disposable PostgreSQL URL must use postgresql scheme")
    url = make_url(raw)
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        pytest.skip("BLOCKED: disposable PostgreSQL host must be localhost")
    return raw


def _redis_url() -> str:
    raw = os.getenv("BILIGN_LIVE_ANSWER_REDIS_TEST_URL", "").strip()
    if not raw:
        raw = os.getenv("BUSINESS_VIDEO_REDIS_TEST_URL", "").strip()
    if not raw:
        pytest.skip(
            "BLOCKED: disposable Redis yok — BILIGN_LIVE_ANSWER_REDIS_TEST_URL ayarlanmadı. "
            "Gerçek Redis E2E bu ortamda ÇALIŞTIRILMADI."
        )
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if parts.scheme != "redis" or host not in {"127.0.0.1", "localhost", "::1"}:
        pytest.fail("refusing a non-local Redis URL")
    if parts.port in {None, 6379}:
        pytest.fail("refusing the default Redis port (production-looking)")
    if any(marker in raw.lower() for marker in _FORBIDDEN_REDIS):
        pytest.fail("refusing a production-looking Redis URL")
    return raw


@asynccontextmanager
async def _pg_database():
    url = _pg_url()
    schema = "yansi_07i4f_" + uuid.uuid4().hex[:12]
    engine = create_async_engine(
        url,
        connect_args={"server_settings": {"search_path": schema}},
        pool_size=4,
        max_overflow=0,
    )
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
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield Session
    finally:
        async with engine.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))
        await engine.dispose()


async def _seed_kv(db, *, content: str, status: str = "published", version: int = 1):
    owner = User(id=uuid.uuid4(), email=f"o-{uuid.uuid4().hex}@t.test", role="user", is_active=True)
    org = Organization(id=uuid.uuid4(), name="A", status="active")
    biz = BusinessProfile(
        id=org.id, slug=f"a-{uuid.uuid4().hex[:6]}", name="A", owner_id=owner.id, status="active",
    )
    db.add_all([owner, org])
    await db.flush()
    db.add(biz)
    await db.flush()
    kv = BusinessKnowledgeVersion(
        id=uuid.uuid4(),
        business_id=biz.id,
        item_id=uuid.uuid4(),
        version=version,
        title="WX-100",
        category="garanti",
        content=content,
        source="pool",
        public_allowed=True,
        status=status,
        created_by=owner.id,
        approved_by=owner.id,
    )
    db.add(kv)
    await db.commit()
    return {"biz": biz, "kv": kv, "owner": owner}


@pytest.mark.asyncio
async def test_pg_identity_map_fresh_projection_after_external_update():
    """Session A must not serve stale identity-map content after Session B commits."""
    async with _pg_database() as Session:
        async with Session() as seed_db:
            seed = await _seed_kv(seed_db, content="ORIJINAL icerik v1")
            biz_id = str(seed["biz"].id)
            kv_id = seed["kv"].id

        async with Session() as session_a:
            # Populate identity map with ORM instance (stale after Session B).
            mapped = await session_a.get(BusinessKnowledgeVersion, kv_id)
            assert mapped is not None
            assert mapped.content == "ORIJINAL icerik v1"
            pending_before = "SESSION_A_PENDING_SHOULD_NOT_FLUSH"
            mapped.content = pending_before  # dirty local — must not flush via loader

            async with Session() as session_b:
                other = await session_b.get(BusinessKnowledgeVersion, kv_id)
                other.content = "GUNCEL icerik v2"
                other.status = "published"
                await session_b.commit()

            items = [{
                "sourceKind": "knowledge_version",
                "sourceRefId": str(kv_id),
            }]
            loaded = await load_bundle_live_sources(
                session_a, items, business_id=biz_id,
            )
            row = loaded["knowledge_versions"][str(kv_id).lower()]
            assert row["content"] == "GUNCEL icerik v2"
            assert row["content"] != "ORIJINAL icerik v1"
            assert row["content"] != pending_before
            # Caller's pending dirty value still present on ORM instance.
            assert mapped.content == pending_before


@pytest.mark.asyncio
async def test_pg_archive_omitted_and_tenant_isolation():
    async with _pg_database() as Session:
        async with Session() as db:
            seed = await _seed_kv(db, content="public text", status="published")
            biz = seed["biz"]
            kv = seed["kv"]
            owner = seed["owner"]

            other_org = Organization(id=uuid.uuid4(), name="B", status="active")
            db.add(other_org)
            await db.flush()
            other_biz = BusinessProfile(
                id=other_org.id,
                slug=f"b-{uuid.uuid4().hex[:6]}",
                name="B",
                owner_id=owner.id,
                status="active",
            )
            db.add(other_biz)
            await db.flush()
            foreign = BusinessKnowledgeVersion(
                id=uuid.uuid4(),
                business_id=other_biz.id,
                item_id=uuid.uuid4(),
                version=1,
                title="Secret",
                category="x",
                content="foreign secret",
                source="pool",
                public_allowed=True,
                status="published",
                created_by=owner.id,
                approved_by=owner.id,
            )
            db.add(foreign)
            await db.commit()
            biz_id = str(biz.id)
            kv_id = kv.id
            foreign_id = foreign.id

        async with Session() as session_a:
            mapped = await session_a.get(BusinessKnowledgeVersion, kv_id)
            assert mapped is not None

            async with Session() as session_b:
                row = await session_b.get(BusinessKnowledgeVersion, kv_id)
                row.status = "archived"
                await session_b.commit()

            items = [
                {"sourceKind": "knowledge_version", "sourceRefId": str(kv_id)},
                {"sourceKind": "knowledge_version", "sourceRefId": str(foreign_id)},
            ]
            loaded = await load_bundle_live_sources(
                session_a, items, business_id=biz_id,
            )
            assert loaded["knowledge_versions"] == {}


@pytest.mark.asyncio
async def test_pg_version_pinning_projection_returns_live_version_number():
    async with _pg_database() as Session:
        async with Session() as db:
            seed = await _seed_kv(db, content="v3 body", status="approved", version=3)
            biz_id = str(seed["biz"].id)
            kv_id = seed["kv"].id

        async with Session() as session:
            # Force a stale identity-map view of version.
            mapped = await session.get(BusinessKnowledgeVersion, kv_id)
            mapped.version = 1
            loaded = await load_bundle_live_sources(
                session,
                [{"sourceKind": "knowledge_version", "sourceRefId": str(kv_id)}],
                business_id=biz_id,
            )
            assert loaded["knowledge_versions"][str(kv_id).lower()]["version"] == 3
            assert mapped.version == 1  # pending local not flushed/cleared


@pytest.mark.asyncio
async def test_pg_sealed_version_mismatch_rejected_at_authorization():
    """Sealed knowledgeVersion≠live version fails authorize — not only projection."""
    from backend.services.yansi import knowledge_bundle as kb

    async with _pg_database() as Session:
        async with Session() as db:
            seed = await _seed_kv(db, content="pinned body", status="published", version=3)
            biz_id = str(seed["biz"].id)
            kv_id = seed["kv"].id
            owner_id = str(seed["owner"].id)

        async with Session() as session:
            loaded = await load_bundle_live_sources(
                session,
                [{"sourceKind": "knowledge_version", "sourceRefId": str(kv_id)}],
                business_id=biz_id,
            )
            assert str(kv_id).lower() in loaded["knowledge_versions"]
            live = loaded["knowledge_versions"][str(kv_id).lower()]
            assert live["version"] == 3

            sealed_item = {
                "index": 0,
                "sourceKind": "knowledge_version",
                "provenanceType": "business_knowledge",
                "sourceRefId": str(kv_id).lower(),
                "knowledgeVersion": 1,  # sealed pin — mismatches live v3
                "contentDigest": kb.compute_knowledge_digest("pinned body"),
                "usageAllowed": True,
                "viewAllowed": True,
                "title": "WX-100",
            }
            with pytest.raises(kb.KnowledgeBundleError) as raised:
                kb.authorize_item_against_sources(
                    sealed_item,
                    business_id=biz_id,
                    owner_user_id=owner_id,
                    sources=loaded,
                )
            assert raised.value.args[0] == "bundle_digest_mismatch"


@pytest.mark.asyncio
async def test_redis_concurrent_reserve_limit_settle_release(monkeypatch):
    url = _redis_url()
    from redis.asyncio import Redis

    client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
    await asyncio.wait_for(client.ping(), 2)

    async def getter():
        return client

    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "redis")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "2")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_LIMIT", "50")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "5")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_PLATFORM_DAILY_USD", "10")
    monkeypatch.setattr(
        "backend.security.production_surface.is_production_runtime",
        lambda: False,
    )
    monkeypatch.setattr(budget, "_redis", getter)
    budget.reset_live_answer_budget_for_tests()

    biz = str(uuid.uuid4())
    user = f"u-{uuid.uuid4().hex}"
    try:
        stale = [k async for k in client.scan_iter(match="yansi_live_ans:*")]
        if stale:
            await client.delete(*stale)

        r1, r2 = await asyncio.gather(
            budget.reserve_live_answer(business_id=biz, user_id=user, ip_hash=None, costed=True),
            budget.reserve_live_answer(business_id=biz, user_id=user, ip_hash=None, costed=True),
        )
        assert r1.reserve_micro > 0 and r2.reserve_micro > 0
        with pytest.raises(budget.LiveAnswerBudgetError) as raised:
            await budget.reserve_live_answer(business_id=biz, user_id=user, ip_hash=None, costed=True)
        assert raised.value.code == "quota_user"

        user_keys = [k async for k in client.scan_iter(match=f"yansi_live_ans:cnt:user:{user}:*")]
        assert user_keys
        count_before_release = int(await client.get(user_keys[0]) or "0")
        assert count_before_release == 2

        usd_biz_keys = [k async for k in client.scan_iter(match=f"yansi_live_ans:usd:biz:{biz}:*")]
        usd_before = int(await client.get(usd_biz_keys[0]) or "0") if usd_biz_keys else 0
        assert usd_before == r1.reserve_micro + r2.reserve_micro

        # Settled keeps count; canonical release refunds count + USD reserve.
        await budget.settle_live_answer(r1, outcome="settled", prompt_tokens=10, completion_tokens=5)
        await budget.settle_live_answer(r2, outcome="release", prompt_tokens=0, completion_tokens=0)

        count_after_release = int(await client.get(user_keys[0]) or "0")
        assert count_after_release == 1

        usd_biz_keys = [k async for k in client.scan_iter(match=f"yansi_live_ans:usd:biz:{biz}:*")]
        usd_after = int(await client.get(usd_biz_keys[0]) or "0") if usd_biz_keys else 0
        # r1 settle may refund unused USD above actual; r2 release refunds full reserve.
        assert usd_after < usd_before
        assert usd_after <= r1.reserve_micro

        # Replacement reservation succeeds after true release refunded a count slot.
        r3 = await budget.reserve_live_answer(
            business_id=biz, user_id=user, ip_hash=None, costed=True,
        )
        assert r3 is not None
        await budget.settle_live_answer(r3, outcome="settled", prompt_tokens=5, completion_tokens=5)
    finally:
        keys = [k async for k in client.scan_iter(match="yansi_live_ans:*")]
        if keys:
            await client.delete(*keys)
        await client.aclose()


@pytest.mark.asyncio
async def test_redis_unavailable_fail_closed(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "redis")
    monkeypatch.delenv("EZA_ENV", raising=False)
    monkeypatch.setattr(
        "backend.security.production_surface.is_production_runtime",
        lambda: False,
    )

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
async def test_redis_exact_match_count_only_zero_usd(monkeypatch):
    """costed=False reserves 0 USD but still increments count quotas."""
    url = _redis_url()
    from redis.asyncio import Redis

    client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
    await asyncio.wait_for(client.ping(), 2)

    async def getter():
        return client

    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "redis")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "5")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_LIMIT", "50")
    # Extremely tight USD ceilings — costed=False must still succeed.
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "0.000001")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_PLATFORM_DAILY_USD", "0.000001")
    monkeypatch.setattr(
        "backend.security.production_surface.is_production_runtime",
        lambda: False,
    )
    monkeypatch.setattr(budget, "_redis", getter)
    budget.reset_live_answer_budget_for_tests()
    biz = str(uuid.uuid4())
    try:
        reservation = await budget.reserve_live_answer(
            business_id=biz, user_id="exact-u", ip_hash=None, costed=False,
        )
        assert reservation is not None
        await budget.settle_live_answer(
            reservation, outcome="settled", prompt_tokens=0, completion_tokens=0,
        )
    finally:
        keys = [k async for k in client.scan_iter(match="yansi_live_ans:*")]
        if keys:
            await client.delete(*keys)
        await client.aclose()
