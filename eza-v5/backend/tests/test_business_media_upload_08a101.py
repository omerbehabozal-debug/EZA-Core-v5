"""08A.10.1 — Business media upload: private vs public gates + filename false-positives.

Mocked / local only. No paid AI. Corporate approval untouched.
"""
from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException

from backend.services.business_yansi.brand_assets import (
    gate_public_asset_metadata,
    normalize_asset,
    scrub_technical_filename_metadata,
)
from backend.services.business_yansi import brand_asset_library as library
from backend.services.business_yansi import media_observations as observe
from backend.tests.test_business_yansi import sample  # noqa: F401 — fixture


BILIGN = uuid.UUID("64fa6237-297a-4056-95e4-fac2b0fee045")
YESIL = uuid.UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee")
DIGEST = "a" * 64

_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    b"\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01"
    b"\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _storage(business_id=None):
    biz = business_id or uuid.UUID("11111111-1111-4111-8111-111111111111")
    return f"brand-assets/{biz}/{DIGEST}.jpg"


def _code(exc: HTTPException) -> str:
    detail = exc.detail
    if isinstance(detail, dict):
        return str(detail.get("code") or "")
    return ""


# --- Unit: filename scrub + gate ---


@pytest.mark.parametrize(
    "title",
    [
        "WhatsApp Image 2024-12-05 at 21.05.51",
        "WhatsApp Image 2026-12-05 at 21.05.51",
        "IMG_20241205_210551",
        "IMG-20241205-WA0012",
        "photo_2024-12-05_21-05-51",
        "Screenshot 2024-12-05 210551",
    ],
)
def test_technical_filenames_scrub_phone_false_positive(title):
    scrubbed = scrub_technical_filename_metadata(title)
    # Digit clusters from dates/times must not remain dense enough for phone gate.
    digits = "".join(ch for ch in scrubbed if ch.isdigit())
    assert len(digits) < 10
    # Public gate must accept scrubbed technical titles.
    gate_public_asset_metadata(title, "", public_allowed=True)


def test_normal_product_photo_title_passes_public_gate():
    fields = normalize_asset(
        business_id="11111111-1111-4111-8111-111111111111",
        asset_type="image",
        title="Kruvasan vitrin",
        caption="Yeşil Bakery sabah sergisi",
        locator_kind="storage",
        locator=_storage(),
        public_allowed=True,
    )
    assert fields["title"] == "Kruvasan vitrin"


def test_whatsapp_filename_public_upload_normalize_succeeds():
    title = "WhatsApp Image 2024-12-05 at 21.05.51"
    fields = normalize_asset(
        business_id="11111111-1111-4111-8111-111111111111",
        asset_type="image",
        title=title,
        caption="",
        locator_kind="storage",
        locator=_storage(),
        public_allowed=True,
    )
    # Stored title preserved; only the gate was scrubbed.
    assert fields["title"] == title


def test_private_upload_skips_public_content_even_with_phone_title():
    fields = normalize_asset(
        business_id="11111111-1111-4111-8111-111111111111",
        asset_type="image",
        title="+90 555 123 45 67 private note",
        caption="user@example.com",
        locator_kind="storage",
        locator=_storage(),
        public_allowed=False,
    )
    assert "+90" in fields["title"]


def test_real_pii_in_public_metadata_still_fails():
    with pytest.raises(HTTPException) as phone:
        normalize_asset(
            business_id="11111111-1111-4111-8111-111111111111",
            asset_type="image",
            title="Kruvasan",
            caption="Sipariş hattı +90 555 123 45 67",
            locator_kind="storage",
            locator=_storage(),
            public_allowed=True,
        )
    assert _code(phone.value) == "public_content_review_required"

    with pytest.raises(HTTPException) as email:
        normalize_asset(
            business_id="11111111-1111-4111-8111-111111111111",
            asset_type="image",
            title="user@example.com",
            caption="",
            locator_kind="storage",
            locator=_storage(),
            public_allowed=True,
        )
    assert _code(email.value) == "public_content_review_required"


def test_pii_survives_beside_scrubbed_filename_date():
    """Date stem scrub must not hide a real phone in the same title."""
    with pytest.raises(HTTPException) as raised:
        gate_public_asset_metadata(
            "WhatsApp Image 2024-12-05 at 21.05.51 call +90 555 123 45 67",
            "",
            public_allowed=True,
        )
    assert _code(raised.value) == "public_content_review_required"


# --- Integration: create_asset path ---


@pytest.fixture
def asset_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("EZA_BRAND_ASSET_DIR", str(tmp_path))
    return tmp_path


async def _tables(db):
    from backend.core.utils.dependencies import Base
    from backend.models.business_brand_assets import BusinessBrandAsset, BusinessKnowledgeAssetLink

    def create(sync_session):
        Base.metadata.create_all(
            sync_session.connection(),
            tables=[BusinessBrandAsset.__table__, BusinessKnowledgeAssetLink.__table__],
        )

    await db.run_sync(create)


@pytest.mark.asyncio
async def test_create_asset_whatsapp_title_public_allowed(sample, asset_dir):
    await _tables(sample.db)
    row = await library.create_asset(
        sample.db,
        sample.business.id,
        sample.editor.id,
        {
            "asset_type": "image",
            "title": "WhatsApp Image 2024-12-05 at 21.05.51",
            "caption": "",
            "public_allowed": True,
        },
        image_bytes=_PNG,
    )
    assert row.title.startswith("WhatsApp")
    assert row.public_allowed is True


@pytest.mark.asyncio
async def test_create_asset_datetime_filename_private(sample, asset_dir):
    await _tables(sample.db)
    row = await library.create_asset(
        sample.db,
        sample.business.id,
        sample.editor.id,
        {
            "asset_type": "image",
            "title": "IMG_20241205_210551",
            "caption": "",
            "public_allowed": False,
        },
        image_bytes=_PNG,
    )
    assert row.public_allowed is False


@pytest.mark.asyncio
async def test_create_asset_normal_product_photo(sample, asset_dir):
    await _tables(sample.db)
    row = await library.create_asset(
        sample.db,
        sample.business.id,
        sample.editor.id,
        {
            "asset_type": "image",
            "title": "Kruvasan vitrin",
            "caption": "Ürün fotoğrafı",
            "public_allowed": True,
        },
        image_bytes=_PNG,
    )
    assert row.title == "Kruvasan vitrin"


@pytest.mark.asyncio
async def test_create_asset_public_pii_caption_rejected(sample, asset_dir):
    await _tables(sample.db)
    with pytest.raises(HTTPException) as raised:
        await library.create_asset(
            sample.db,
            sample.business.id,
            sample.editor.id,
            {
                "asset_type": "image",
                "title": "Kruvasan",
                "caption": "İletişim +90 555 123 45 67",
                "public_allowed": True,
            },
            image_bytes=_PNG,
        )
    assert _code(raised.value) == "public_content_review_required"


@pytest.mark.asyncio
async def test_tenant_isolation_outsider_cannot_upload(sample, asset_dir):
    await _tables(sample.db)
    with pytest.raises(HTTPException) as raised:
        await library.create_asset(
            sample.db,
            sample.business.id,
            sample.outsider.id,
            {
                "asset_type": "image",
                "title": "Kruvasan vitrin",
                "caption": "",
                "public_allowed": True,
            },
            image_bytes=_PNG,
        )
    assert raised.value.status_code in {401, 403}


# --- Brand activation / observation allowlist (report fixtures; no prod mutation) ---


def test_bilign_vs_yesil_observation_allowlist_isolation(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_ENABLED", "true")
    monkeypatch.delenv("BILIGN_BUSINESS_MEDIA_OBSERVATIONS_ALLOW_ALL", raising=False)
    monkeypatch.setenv(
        "BILIGN_BUSINESS_MEDIA_OBSERVATIONS_BUSINESS_IDS",
        str(BILIGN),
    )
    assert observe.enabled_for_business(BILIGN) is True
    assert observe.enabled_for_business(YESIL) is False


def test_architecture_normalize_defaults_private_gate():
    """Default public_allowed=False skips gate — private source upload contract."""
    # Would fail the public gate without the private skip.
    fields = normalize_asset(
        business_id="11111111-1111-4111-8111-111111111111",
        asset_type="image",
        title="SECRET_PRIVATE_MARKER_TOKEN_ABC",
        caption="",
        locator_kind="storage",
        locator=_storage(),
    )
    assert fields["title"].startswith("SECRET_")


def test_upload_analyze_proposal_path_gates_are_separated():
    """Contract: asset normalize gate ≠ studio private admit (08A.9.4) path."""
    import inspect
    from backend.services.business_yansi import studio
    from backend.services.business_yansi.brand_assets import normalize_asset as na

    studio_src = inspect.getsource(studio.snapshot_sources)
    assert "public_allowed" in studio_src
    assert "safe_content" in studio_src
    na_src = inspect.getsource(na)
    assert "gate_public_asset_metadata" in na_src
    assert "public_allowed" in na_src
