"""08A.9.2 — Studio admission must accept private Business simple/observation pins.

Does not make private sources public. published_knowledge projection stays public-only.
"""
from __future__ import annotations

import inspect
import uuid

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select

from backend.models.business_studio import BusinessStudioGeneration as Job, BusinessStudioUsage as Usage
from backend.services.business_yansi import studio
from backend.services.business_yansi.brand_assets import (
    public_media_allowed,
    studio_generation_media_allowed,
)
from backend.services.business_yansi import service as svc
from backend.tests.test_business_yansi import sample, source  # noqa: F401 — fixtures


@pytest_asyncio.fixture
async def env(sample, monkeypatch):
    monkeypatch.setenv("BILIGN_STUDIO_ADMISSION_ENABLED", "true")
    async with sample.db.bind.begin() as c:
        await c.run_sync(lambda connection: Job.__table__.create(connection, checkfirst=True))
        await c.run_sync(lambda connection: Usage.__table__.create(connection, checkfirst=True))
    sample.knowledge = await source(sample)
    return sample


def test_studio_private_categories_match_simple_creation():
    from backend.services import business_simple_creation as simple

    assert simple.CREATOR_SOURCE_CATEGORY in studio.STUDIO_PRIVATE_SOURCE_CATEGORIES
    assert simple.OBSERVATION_SOURCE_CATEGORY in studio.STUDIO_PRIVATE_SOURCE_CATEGORIES
    assert studio.is_studio_private_source_category(simple.CREATOR_SOURCE_CATEGORY)
    assert not studio.is_studio_private_source_category("general")


def test_snapshot_sources_uses_admit_not_only_published_knowledge():
    src = inspect.getsource(studio.snapshot_sources)
    assert "admit_studio_sources" in src
    assert "published_knowledge" not in src


@pytest.mark.asyncio
async def test_private_simple_source_admitted_for_snapshot(env):
    s = env
    s.knowledge.public_allowed = False
    s.knowledge.category = "business_simple_source"
    await s.db.commit()

    # Still excluded from public projection.
    assert await svc.published_knowledge(s.db, s.business.id, [str(s.knowledge.id)]) == []

    snapshot, fingerprint = await studio.snapshot_sources(
        s.db, s.business.id, [s.knowledge.id]
    )
    assert fingerprint
    assert snapshot["sources"][0]["versionId"] == str(s.knowledge.id)
    assert snapshot["sources"][0]["category"] == "business_simple_source"


@pytest.mark.asyncio
async def test_private_observation_source_admitted_for_snapshot(env):
    s = env
    s.knowledge.public_allowed = False
    s.knowledge.category = "business_media_observation"
    await s.db.commit()

    snapshot, _ = await studio.snapshot_sources(s.db, s.business.id, [s.knowledge.id])
    assert snapshot["sources"][0]["category"] == "business_media_observation"


@pytest.mark.asyncio
async def test_private_observation_with_asset_uuid_not_blocked_by_public_content_gate(env):
    """08A.9.4 — observation bodies embed asset UUIDs; public PII gate must not block admission."""
    s = env
    asset_id = uuid.uuid4()
    s.knowledge.public_allowed = False
    s.knowledge.category = "business_media_observation"
    s.knowledge.content = (
        "MAKİNE GÖZLEMİ — DOĞRULANMIŞ MARKA BİLGİSİ DEĞİLDİR.\n"
        f"Kaynak varlık: Doğa ve Denge ({str(asset_id).lower()})\n"
        "Varlık türü: image\n"
        "Özet: sunset mountains\n"
        "Görünen metin: —\n"
        "Etiketler: nature, sunset"
    )
    s.knowledge.source = f"business_simple:media_observation:{str(asset_id).lower()}"
    await s.db.commit()

    snapshot, fingerprint = await studio.snapshot_sources(
        s.db, s.business.id, [s.knowledge.id]
    )
    assert fingerprint
    assert str(asset_id).lower() in snapshot["sources"][0]["content"]


@pytest.mark.asyncio
async def test_public_knowledge_still_runs_public_content_gate(env):
    """Corporate / publicAllowed knowledge keeps public_content_review_required."""
    s = env
    s.knowledge.public_allowed = True
    s.knowledge.category = "general"
    s.knowledge.content = (
        "Public brand copy with secret token "
        "a3450376-9164-4d80-8b66-e6fddeb01794 embedded."
    )
    await s.db.commit()

    with pytest.raises(HTTPException) as error:
        await studio.snapshot_sources(s.db, s.business.id, [s.knowledge.id])
    assert error.value.detail["code"] == "public_content_review_required"


@pytest.mark.asyncio
async def test_arbitrary_private_knowledge_still_unavailable(env):
    s = env
    s.knowledge.public_allowed = False
    s.knowledge.category = "brand_notes"
    await s.db.commit()

    with pytest.raises(HTTPException) as error:
        await studio.snapshot_sources(s.db, s.business.id, [s.knowledge.id])
    assert error.value.detail["code"] == "studio_source_unavailable"
    assert await s.db.scalar(select(Job.id).limit(1)) is None


@pytest.mark.asyncio
async def test_v2_prop_job_admits_private_simple_source(env):
    """Full admission path for v2_prop with private pin — no paid provider call."""
    from backend.core.schemas.business_studio import TopicsRequest

    s = env
    s.knowledge.public_allowed = False
    s.knowledge.category = "business_simple_source"
    await s.db.commit()

    body = TopicsRequest(
        idempotencyKey=f"08a92-priv-{uuid.uuid4().hex[:12]}",
        sourceVersionIds=[s.knowledge.id],
        topicHint="merak uyandıran bir sohbet",
    )
    row = await studio.create_job(s.db, s.business.id, s.owner.id, body, "v2_prop")
    assert row.kind == "v2_prop"
    assert row.source_snapshot["sources"][0]["versionId"] == str(s.knowledge.id)
    assert row.status == "blocked"


def test_studio_generation_media_allows_private_knowledge_link_without_public_exposure():
    class Obj:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    biz = uuid.uuid4()
    kid = uuid.uuid4()
    item = uuid.uuid4()
    aid = uuid.uuid4()
    profile = Obj(id=biz, status="active")
    organization = Obj(id=biz, status="active")
    asset = Obj(
        id=aid,
        business_id=biz,
        status="published",
        public_allowed=True,
        approved_by=uuid.uuid4(),
    )
    knowledge = Obj(
        id=kid,
        business_id=biz,
        item_id=item,
        status="published",
        public_allowed=False,
        approved_by=uuid.uuid4(),
        category="business_simple_source",
    )
    link = Obj(
        status="active",
        business_id=biz,
        asset_id=aid,
        confirmed_version_id=kid,
        item_id=item,
    )
    assert (
        public_media_allowed(
            asset=asset, link=link, knowledge=knowledge, profile=profile, organization=organization
        )
        is False
    )
    assert (
        studio_generation_media_allowed(
            asset=asset, link=link, knowledge=knowledge, profile=profile, organization=organization
        )
        is True
    )


def test_set_links_decision_accepts_private_simple_category_in_source():
    from backend.services.business_yansi import brand_asset_library as library

    src = inspect.getsource(library._knowledge_decision_for_link)
    assert "is_studio_private_source_category" in src
    assert "category" in src
