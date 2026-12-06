"""08A.10.3 — sealed Business brand identity + Discover cover requirement."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.services.business_yansi.publication import (
    parse_sealed_publisher,
    public_publisher_view,
    publisher,
)
from backend.services.mirror_network.discover import _to_discover_item
from backend.services.yansi.discover_v2 import (
    is_v2_discover_eligible,
    load_v2_discover_eligible_nodes,
)


class _Profile:
    def __init__(self, *, name: str, slug: str = "bilign"):
        self.id = uuid.UUID("64fa6237-297a-4056-95e4-fac2b0fee045")
        self.slug = slug
        self.name = name
        self.logo_url = None
        self.verified = True
        self.official = False


def test_parse_sealed_publisher_requires_identity_fields():
    assert parse_sealed_publisher(None) is None
    assert parse_sealed_publisher({"displayName": "X"}) is None
    snap = parse_sealed_publisher(
        {
            "businessId": "64fa6237-297a-4056-95e4-fac2b0fee045",
            "slug": "bilign",
            "displayName": "Yeşil Bakery",
            "logoUrl": None,
            "verified": True,
            "official": False,
        }
    )
    assert snap["displayName"] == "Yeşil Bakery"


def test_public_publisher_view_prefers_sealed_display_name_after_rename():
    live = _Profile(name="ABSÜRT KOMEDİ")
    sealed = publisher(_Profile(name="Yeşil Bakery"))
    view = public_publisher_view(live, sealed=sealed)
    assert view["displayName"] == "Yeşil Bakery"
    assert view["verified"] is True  # live badge
    assert view["businessId"] == sealed["businessId"]


def test_public_publisher_view_preserves_sealed_logo_after_live_logo_change():
    """Historical publication must keep publish-time logoUrl, not the renamed live logo."""
    sealed_profile = _Profile(name="Yeşil Bakery")
    sealed_profile.logo_url = "/api/public/profile-avatars/64fa6237/old-logo.png"
    sealed = publisher(sealed_profile)
    live = _Profile(name="Yeşil Bakery")
    live.logo_url = "/api/public/profile-avatars/64fa6237/new-logo.png"
    view = public_publisher_view(live, sealed=sealed)
    assert view["logoUrl"] == sealed["logoUrl"]
    assert view["logoUrl"] != live.logo_url


def test_public_publisher_view_falls_back_to_live_without_seal():
    live = _Profile(name="ABSÜRT KOMEDİ")
    view = public_publisher_view(live, sealed=None)
    assert view["displayName"] == "ABSÜRT KOMEDİ"


def test_coverless_fun_fiction_node_is_not_discover_eligible():
    """08A.10.3 final: coverless stays out of Discover (revert of interim eligibility)."""
    node = SimpleNamespace(
        published_at=datetime.now(timezone.utc),
        visibility="public",
        safety_status="open",
        current_v2_publication_version=1,
        public_payload={
            "yansiV2": True,
            "contentKind": "conversation",
            "experienceType": "fun",
            "contentNature": "fiction",
        },
        scene_image_url=None,
        slug="mirmir-sehri-nin-belediye-ba-0ea5bc",
        card_title="Mırmır Şehri'nin Belediye Başkanı",
    )
    assert is_v2_discover_eligible(node) is False


def test_fun_fiction_with_public_cover_is_discover_eligible():
    node = SimpleNamespace(
        published_at=datetime.now(timezone.utc),
        visibility="public",
        safety_status="open",
        current_v2_publication_version=1,
        public_payload={
            "yansiV2": True,
            "contentKind": "conversation",
            "experienceType": "fun",
            "contentNature": "fiction",
        },
        scene_image_url=(
            "/api/business-yansi/public-media/"
            "64fa6237-297a-4056-95e4-fac2b0fee045/"
            "05ba6661-7147-45eb-a30e-66f868d2e213"
        ),
        slug="mirmir-with-cover",
        card_title="Mırmır with cover",
    )
    assert is_v2_discover_eligible(node) is True


def test_v2_discover_item_reads_content_identity():
    media = (
        "/api/business-yansi/public-media/"
        "64fa6237-297a-4056-95e4-fac2b0fee045/"
        "05ba6661-7147-45eb-a30e-66f868d2e213"
    )
    node = SimpleNamespace(
        slug="mirmir-sehri-nin-belediye-ba-0ea5bc",
        card_title="Mırmır Şehri'nin Belediye Başkanı",
        published_at=datetime.now(timezone.utc),
        visibility="public",
        safety_status="open",
        current_v2_publication_version=1,
        journey_version=1,
        public_payload={
            "yansiV2": True,
            "contentKind": "conversation",
            "publicationVersion": 1,
            "curiosityQuestion": "Bir kedi nasıl belediye başkanı seçildi?",
            "experienceType": "fun",
            "contentNature": "fiction",
            "businessPublisher": {
                "businessId": "64fa6237-297a-4056-95e4-fac2b0fee045",
                "slug": "bilign",
                "displayName": "ABSÜRT KOMEDİ",
                "logoUrl": None,
                "verified": True,
                "official": False,
            },
        },
        private_payload={},
        scene_image_url=media,
    )
    item = _to_discover_item(node, scene_url=media, yansi_count=0, journey_version=1)
    assert item.sceneImageUrl == media
    assert item.experienceType == "fun"
    assert item.contentNature == "fiction"
    assert item.contentKind == "conversation"


@pytest.mark.asyncio
async def test_load_v2_skips_coverless_nodes():
    coverless = SimpleNamespace(
        id=uuid.uuid4(),
        slug="mirmir-coverless",
        published_at=datetime.now(timezone.utc),
        visibility="public",
        safety_status="open",
        current_v2_publication_version=1,
        public_payload={"yansiV2": True, "contentKind": "conversation"},
        scene_image_url=None,
    )
    db = AsyncMock()
    db.execute = AsyncMock(
        return_value=SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: [coverless])
        )
    )
    with patch(
        "backend.services.yansi.discover_v2.evaluate_mirror_network_safety",
        return_value=SimpleNamespace(passed=True),
    ):
        rows = await load_v2_discover_eligible_nodes(db, limit=10)
    assert rows == []
