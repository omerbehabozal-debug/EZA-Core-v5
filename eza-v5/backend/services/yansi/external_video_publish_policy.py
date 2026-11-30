"""Beta policy: reject new sealed publications that pin external HTTPS video.

External HTTPS video cannot guarantee byte immutability or revocable delivery.
Draft editing and library storage of uploaded (storage) videos are unchanged.
Historical sealed publications are not rewritten.
"""
from __future__ import annotations

from typing import Any

EXTERNAL_HTTPS_VIDEO_PUBLISH_CODE = "external_https_video_publish_disabled"
EXTERNAL_HTTPS_VIDEO_PUBLISH_MESSAGE = (
    "Harici HTTPS video ile yeni yayın beta kapsamında desteklenmiyor. "
    "Görsel yayınları kullanın; mevcut mühürlü yayınlar değişmez."
)


def is_external_https_video(*, asset_type: str | None, locator_kind: str | None) -> bool:
    return (asset_type or "").lower() == "video" and (locator_kind or "").lower() == "https"


def raise_external_https_video_publish_blocked(error_factory) -> None:
    """Raise via caller error type: error_factory(code) -> Exception."""
    raise error_factory(EXTERNAL_HTTPS_VIDEO_PUBLISH_CODE)


def fail_external_https_video_publish() -> None:
    from backend.services.business_yansi.service import fail

    fail(EXTERNAL_HTTPS_VIDEO_PUBLISH_CODE, 422)


async def assert_assets_allow_seal(db, asset_ids: list[Any]) -> None:
    """Fail closed when any named asset is an external HTTPS video."""
    from backend.models.business_brand_assets import BusinessBrandAsset
    from backend.services.business_yansi.service import uid

    seen: set[str] = set()
    for raw in asset_ids:
        if raw is None or raw == "":
            continue
        token = str(raw).lower()
        if token in seen:
            continue
        seen.add(token)
        try:
            asset = await db.get(BusinessBrandAsset, uid(raw))
        except Exception:
            continue
        if asset is None:
            continue
        if is_external_https_video(
            asset_type=asset.asset_type, locator_kind=asset.locator_kind
        ):
            fail_external_https_video_publish()


async def assert_media_plan_allows_seal(db, business_id, media_plan: dict | None) -> None:
    """V1 sealed media_plan must not reference external HTTPS video covers/blocks."""
    if not isinstance(media_plan, dict):
        return
    ids: list[Any] = []
    cover = media_plan.get("coverAssetId")
    if cover:
        ids.append(cover)
    for step in media_plan.get("blocks") or []:
        for block in step or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "video" and block.get("assetId"):
                ids.append(block.get("assetId"))
    await assert_assets_allow_seal(db, ids)


def assert_manifest_allows_seal(manifest: dict | None) -> None:
    """Reject sealed V2 manifests that embed external video href blocks."""
    blocks = (manifest or {}).get("blocks") or []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "video" and block.get("href"):
            fail_external_https_video_publish()
        if block.get("type") == "frozen_conversation":
            for turn in block.get("turns") or []:
                if not isinstance(turn, dict):
                    continue
                for media in turn.get("media") or []:
                    if (
                        isinstance(media, dict)
                        and media.get("type") == "video"
                        and media.get("href")
                    ):
                        fail_external_https_video_publish()
