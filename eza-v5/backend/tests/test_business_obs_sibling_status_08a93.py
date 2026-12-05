"""08A.9.3 — same-bytes sibling must not surface as not_enqueued (no paid vision)."""
from __future__ import annotations

import inspect
import uuid

from sqlalchemy import select

from backend.models.business_brand_assets import BusinessBrandAsset
from backend.models.business_media_observations import BusinessMediaObservation as Observation
from backend.services import business_simple_creation as simple
from backend.services.business_yansi import brand_asset_library as library
from backend.services.business_yansi import media_observations as observe
from backend.services.business_yansi.media_observations import content_sha_from_locator
from backend.tests.brand_library_image_fixtures import distinct_library_png
from backend.tests.test_business_video_cover_policy import asset_dir, sample  # noqa: F401
from backend.tests.test_business_yansi import source


def test_status_lookup_is_digest_scoped_not_asset_id_only():
    src = inspect.getsource(simple.media_observation_status)
    assert "Observation.content_sha256 == digest" in src
    # Asset-id-only filter was the production not_enqueued false positive.
    assert "Observation.asset_id == uid(asset_id)" not in src
    assert "await ensure_" not in src and "ensure_observation(" not in src


async def test_status_reuses_ready_observation_for_same_bytes_sibling(sample, asset_dir, monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_ALLOW_ALL", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_VISION_MODEL", "gpt-4o-mini")
    await source(sample, content="Kapak icin yeterince acik kayit metni burada durur.")
    first = await library.create_asset(
        sample.db,
        sample.business.id,
        sample.editor.id,
        {"asset_type": "image", "title": "Ilk", "caption": "", "public_allowed": False},
        image_bytes=distinct_library_png(b"08a93-sibling"),
    )
    digest = content_sha_from_locator(first.locator)
    assert digest and len(digest) == 64
    job = await sample.db.scalar(
        select(Observation).where(
            Observation.business_id == sample.business.id,
            Observation.content_sha256 == digest,
        )
    )
    assert job is not None and job.asset_id == first.id
    job.status = "ready"
    job.attempts = 1
    job.summary = "Doga ve denge ozeti"
    job.tags = ["doga"]
    await sample.db.commit()

    sibling = BusinessBrandAsset(
        id=uuid.uuid4(),
        business_id=sample.business.id,
        asset_type="image",
        title="Tekrar yukleme",
        caption="",
        locator_kind="storage",
        locator=first.locator,
        public_allowed=False,
        status="published",
        created_by=sample.editor.id,
        source_asset_id=None,
    )
    sample.db.add(sibling)
    await sample.db.commit()

    claims = {"sub": str(sample.editor.id)}
    status = await simple.media_observation_status(
        sample.db, claims, business_id=sample.business.id, asset_id=sibling.id
    )
    assert status["status"] == "ready"
    assert status["assetId"] == str(sibling.id).lower()
    assert status["summary"] == "Doga ve denge ozeti"
    assert status.get("reason") != "not_enqueued"
