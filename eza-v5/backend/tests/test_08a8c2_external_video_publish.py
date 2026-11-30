"""08A.8C.2 — external HTTPS video cannot seal; images remain publishable."""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from backend.services.business_yansi import brand_asset_library as library
from backend.services.business_yansi import publication as pub_svc
from backend.services.yansi.external_video_publish_policy import (
    EXTERNAL_HTTPS_VIDEO_PUBLISH_CODE,
    assert_manifest_allows_seal,
    assert_media_plan_allows_seal,
    is_external_https_video,
)
from backend.services.yansi.publish_conversation_v2 import (
    ConversationPublishV2Error,
    _resolve_turn_media,
)
from backend.tests.test_business_studio_media import _PNG, _asset
from backend.tests.test_business_yansi import sample, source  # noqa: F401


@pytest.fixture
def asset_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("EZA_BRAND_ASSET_DIR", str(tmp_path))
    return tmp_path


def test_policy_detects_external_https_video():
    assert is_external_https_video(asset_type="video", locator_kind="https") is True
    assert is_external_https_video(asset_type="video", locator_kind="storage") is False
    assert is_external_https_video(asset_type="image", locator_kind="https") is False


def test_manifest_with_video_href_rejected():
    with pytest.raises(HTTPException) as exc:
        assert_manifest_allows_seal(
            {
                "blocks": [
                    {
                        "type": "frozen_conversation",
                        "turns": [
                            {
                                "stepIndex": 1,
                                "question": "q",
                                "answer": "a",
                                "media": [
                                    {
                                        "type": "video",
                                        "assetId": str(uuid.uuid4()),
                                        "href": "https://cdn.example/v.mp4",
                                        "title": "v",
                                        "assetRevision": 1,
                                    }
                                ],
                            }
                        ],
                    }
                ]
            }
        )
    assert exc.value.detail == {"code": EXTERNAL_HTTPS_VIDEO_PUBLISH_CODE}


@pytest.mark.asyncio
async def test_resolve_turn_media_rejects_https_video(sample, asset_dir):
    knowledge = await source(sample, content="Video yayini beta disi.")
    video = await library.create_asset(
        sample.db,
        sample.business.id,
        sample.editor.id,
        {
            "asset_type": "video",
            "title": "Ext",
            "caption": "",
            "locator": "https://cdn.bilign.example/clip.mp4",
            "public_allowed": True,
        },
    )
    await library.set_links(
        sample.db,
        sample.business.id,
        sample.editor.id,
        video.id,
        [knowledge.id],
        video.revision,
    )
    turns = [
        {
            "stepIndex": 1,
            "question": "Nedir?",
            "answer": "Cevap burada yeterli uzunlukta.",
            "media": [
                {
                    "type": "video",
                    "assetId": str(video.id),
                    "title": "Ext",
                    "assetRevision": int(video.revision),
                }
            ],
        }
    ]
    with pytest.raises(ConversationPublishV2Error) as exc:
        await _resolve_turn_media(sample.db, business_id=sample.business.id, turns=turns)
    assert exc.value.code == EXTERNAL_HTTPS_VIDEO_PUBLISH_CODE


@pytest.mark.asyncio
async def test_v1_media_plan_https_video_rejected_on_assert(sample, asset_dir):
    knowledge = await source(sample, content="Kapak videosu beta disi.")
    video = await library.create_asset(
        sample.db,
        sample.business.id,
        sample.editor.id,
        {
            "asset_type": "video",
            "title": "CoverVid",
            "caption": "",
            "locator": "https://cdn.bilign.example/cover.mp4",
            "public_allowed": True,
        },
    )
    plan = {
        "coverAssetId": str(video.id),
        "coverKind": "video",
        "blocks": [[{"type": "video", "assetId": str(video.id)}]],
        "seal": None,
    }
    with pytest.raises(HTTPException) as exc:
        await assert_media_plan_allows_seal(sample.db, sample.business.id, plan)
    assert exc.value.detail == {"code": EXTERNAL_HTTPS_VIDEO_PUBLISH_CODE}


@pytest.mark.asyncio
async def test_image_asset_still_creatable_and_readable(sample, asset_dir):
    knowledge = await source(sample, content="Gorsel yayini duruyor.")
    image = await _asset(
        sample,
        knowledge,
        asset_type="image",
        title="Ok",
        caption="",
        public_allowed=True,
        image_bytes=_PNG,
    )
    body, mime = library.read_stored_image(sample.business.id, image.locator)
    assert mime.startswith("image/")
    assert len(body) > 32
    # Library re-encodes uploads; digest-verified read must succeed (not raw PNG).
    assert image.locator.startswith("brand-assets/")

    # update_asset title-only still allowed for images
    renamed = await library.update_asset(
        sample.db,
        sample.business.id,
        sample.editor.id,
        image.id,
        {
            "revision": int(image.revision),
            "title": "Ok2",
            "caption": "",
            "public_allowed": True,
        },
    )
    assert renamed.title == "Ok2"
