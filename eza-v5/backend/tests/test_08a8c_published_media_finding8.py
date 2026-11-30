"""08A.8C Finding 8 — published media integrity (anonymous resolution + storage)."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.core.utils.dependencies import Base
from backend.models.business_brand_assets import BusinessKnowledgeAssetLink
from backend.models.mirror_network import YansiPublicationVersionV2
from backend.models.yansi_knowledge_bundle import YansiKnowledgeBundle, YansiKnowledgeBundleVersion
from backend.models.yansi_v2_conversation_draft import YansiV2ConversationDraft
from backend.routers.business_yansi import public_brand_media
from backend.services.business_yansi import brand_asset_library as library
from backend.services.business_yansi import studio_media as media
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.yansi.publish_image_v2 import build_image_only_manifest
from backend.tests.test_business_public_media import _node
from backend.tests.test_business_studio_media import _PNG, _PNG_OTHER, _asset
from backend.tests.test_business_yansi import sample, source  # noqa: F401


@pytest.fixture
def asset_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("EZA_BRAND_ASSET_DIR", str(tmp_path))
    return tmp_path


async def _ensure_v2_tables(db):
    def create(sync):
        Base.metadata.create_all(
            sync.connection(),
            tables=[
                YansiKnowledgeBundle.__table__,
                YansiKnowledgeBundleVersion.__table__,
                YansiPublicationVersionV2.__table__,
            ],
        )

    await db.run_sync(create)


@pytest.mark.asyncio
async def test_revoked_and_cross_tenant_media_denied(sample, asset_dir):
    knowledge = await source(sample, content="Seramik atolyesi hafta sonu aciktir.")
    image = await _asset(
        sample,
        knowledge,
        asset_type="image",
        title="Seramik",
        caption="",
        public_allowed=True,
        image_bytes=_PNG,
    )
    body = await public_brand_media(sample.business.id, image.id, sample.db)
    assert body.body == library.read_stored_image(sample.business.id, image.locator)[0]
    with pytest.raises(HTTPException) as wrong:
        await public_brand_media(uuid.uuid4(), image.id, sample.db)
    assert wrong.value.status_code == 404
    await library.archive_asset(
        sample.db, sample.business.id, sample.editor.id, image.id, image.revision
    )
    with pytest.raises(HTTPException) as archived:
        await public_brand_media(sample.business.id, image.id, sample.db)
    assert archived.value.status_code == 404


@pytest.mark.asyncio
async def test_draft_cover_alone_does_not_authorize_anonymous_media(sample, asset_dir):
    await _ensure_v2_tables(sample.db)
    knowledge = await source(sample, content="Taslak kapak gorseli burada durur.")
    image = await _asset(
        sample,
        knowledge,
        asset_type="image",
        title="Taslak",
        caption="",
        public_allowed=True,
        image_bytes=_PNG,
    )
    links = list(
        (
            await sample.db.scalars(
                select(BusinessKnowledgeAssetLink).where(
                    BusinessKnowledgeAssetLink.asset_id == image.id
                )
            )
        ).all()
    )
    for link in links:
        link.status = "retired"
    await sample.db.commit()

    node = _node(sample.owner.id, "draft-cover-only")
    sample.db.add(node)
    await sample.db.flush()
    sample.db.add(
        YansiV2ConversationDraft(
            business_id=sample.business.id,
            title="Draft cover",
            summary="",
            status="published",
            revision=1,
            content_digest="c" * 64,
            created_by=sample.editor.id,
            cover_asset_id=image.id,
            cover_asset_revision=int(image.revision),
            published_node_id=node.id,
            turns=[],
            knowledge_source_pins=[],
            knowledge_notes=[],
        )
    )
    await sample.db.commit()

    assert (
        await media.live_v2_publication_asset(sample.db, sample.business.id, image.id)
        is None
    )
    with pytest.raises(HTTPException) as exc:
        await public_brand_media(sample.business.id, image.id, sample.db)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_sealed_v2_blocks_locator_replacement(sample, asset_dir):
    await _ensure_v2_tables(sample.db)
    knowledge = await source(sample, content="Muhurlu yayin gorseli degistirilemez.")
    image = await _asset(
        sample,
        knowledge,
        asset_type="image",
        title="Seal",
        caption="",
        public_allowed=True,
        image_bytes=_PNG,
    )
    # Drop knowledge-link authorization so only sealed V2 pin authorizes media.
    links = list(
        (
            await sample.db.scalars(
                select(BusinessKnowledgeAssetLink).where(
                    BusinessKnowledgeAssetLink.asset_id == image.id
                )
            )
        ).all()
    )
    for link in links:
        link.status = "retired"
    await sample.db.commit()

    node = _node(sample.owner.id, "sealed-media")
    node.published_at = datetime.now(timezone.utc)
    sample.db.add(node)
    await sample.db.flush()
    sample.db.add(
        YansiV2ConversationDraft(
            business_id=sample.business.id,
            title="Sealed",
            summary="",
            status="published",
            revision=1,
            content_digest="d" * 64,
            created_by=sample.editor.id,
            cover_asset_id=image.id,
            cover_asset_revision=int(image.revision),
            published_node_id=node.id,
            turns=[],
            knowledge_source_pins=[],
            knowledge_notes=[],
        )
    )
    await sample.db.flush()
    manifest = build_image_only_manifest(
        business_id=str(sample.business.id),
        asset_id=str(image.id),
        title="Seal",
    )
    contract = pub.build_contract(
        node_id=str(node.id),
        response_policy="open",
        content_kind="image",
        content_manifest=manifest,
        publication_version=1,
    )
    sample.db.add(
        YansiPublicationVersionV2(
            node_id=node.id,
            publication_version=1,
            contract_version=contract["contractVersion"],
            response_policy=contract["responsePolicy"],
            content_kind=contract["contentKind"],
            content_manifest=contract["contentManifest"],
            manifest_hash=contract["manifestHash"],
            contract_hash=contract["contractHash"],
        )
    )
    await sample.db.commit()

    assert await media.sealed_content_uses_asset(
        sample.db, sample.business.id, image.id
    )
    with pytest.raises(HTTPException) as locked:
        await library.update_asset(
            sample.db,
            sample.business.id,
            sample.editor.id,
            image.id,
            {
                "revision": int(image.revision),
                "title": "mutated",
                "caption": "",
                "public_allowed": True,
            },
            image_bytes=_PNG_OTHER,
        )
    assert locked.value.detail == {"code": "sealed_media_immutable"}

    live = await media.live_v2_publication_asset(
        sample.db, sample.business.id, image.id
    )
    assert live is not None
    body = await public_brand_media(sample.business.id, image.id, sample.db)
    assert body.body == library.read_stored_image(sample.business.id, image.locator)[0]


@pytest.mark.asyncio
async def test_private_knowledge_media_denied(sample, asset_dir):
    # Unlinked / non-public library image must not serve anonymously.
    image = await library.create_asset(
        sample.db,
        sample.business.id,
        sample.editor.id,
        {
            "asset_type": "image",
            "title": "Private",
            "caption": "",
            "public_allowed": False,
        },
        image_bytes=_PNG,
    )
    with pytest.raises(HTTPException) as exc:
        await public_brand_media(sample.business.id, image.id, sample.db)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_historical_v2_pin_still_authorizes_without_current_draft_cover(
    sample, asset_dir
):
    """Older sealed versions remain authorized via bounded text-filtered pin walk."""
    await _ensure_v2_tables(sample.db)
    knowledge = await source(sample, content="Tarihi yayin gorseli durur.")
    image = await _asset(
        sample,
        knowledge,
        asset_type="image",
        title="Historical",
        caption="",
        public_allowed=True,
        image_bytes=_PNG,
    )
    links = list(
        (
            await sample.db.scalars(
                select(BusinessKnowledgeAssetLink).where(
                    BusinessKnowledgeAssetLink.asset_id == image.id
                )
            )
        ).all()
    )
    for link in links:
        link.status = "retired"
    await sample.db.commit()

    node = _node(sample.owner.id, "historical-pin")
    node.published_at = datetime.now(timezone.utc)
    sample.db.add(node)
    await sample.db.flush()
    # Draft no longer points at the cover — only historical seal does.
    sample.db.add(
        YansiV2ConversationDraft(
            business_id=sample.business.id,
            title="Historical",
            summary="",
            status="published",
            revision=2,
            content_digest="e" * 64,
            created_by=sample.editor.id,
            cover_asset_id=None,
            cover_asset_revision=None,
            published_node_id=node.id,
            turns=[],
            knowledge_source_pins=[],
            knowledge_notes=[],
        )
    )
    await sample.db.flush()
    manifest = build_image_only_manifest(
        business_id=str(sample.business.id),
        asset_id=str(image.id),
        title="Historical",
    )
    contract = pub.build_contract(
        node_id=str(node.id),
        response_policy="open",
        content_kind="image",
        content_manifest=manifest,
        publication_version=1,
    )
    sample.db.add(
        YansiPublicationVersionV2(
            node_id=node.id,
            publication_version=1,
            contract_version=contract["contractVersion"],
            response_policy=contract["responsePolicy"],
            content_kind=contract["contentKind"],
            content_manifest=contract["contentManifest"],
            manifest_hash=contract["manifestHash"],
            contract_hash=contract["contractHash"],
        )
    )
    await sample.db.commit()

    live = await media.live_v2_publication_asset(
        sample.db, sample.business.id, image.id
    )
    assert live is not None
    body = await public_brand_media(sample.business.id, image.id, sample.db)
    assert body.body == library.read_stored_image(sample.business.id, image.locator)[0]


@pytest.mark.asyncio
async def test_raw_manifest_without_public_node_denied(sample, asset_dir):
    await _ensure_v2_tables(sample.db)
    knowledge = await source(sample, content="Ozel dugum gorseli acik degildir.")
    image = await _asset(
        sample,
        knowledge,
        asset_type="image",
        title="PrivateNode",
        caption="",
        public_allowed=True,
        image_bytes=_PNG,
    )
    links = list(
        (
            await sample.db.scalars(
                select(BusinessKnowledgeAssetLink).where(
                    BusinessKnowledgeAssetLink.asset_id == image.id
                )
            )
        ).all()
    )
    for link in links:
        link.status = "retired"
    await sample.db.commit()

    node = _node(sample.owner.id, "private-node-media")
    node.visibility = "private"
    sample.db.add(node)
    await sample.db.flush()
    sample.db.add(
        YansiV2ConversationDraft(
            business_id=sample.business.id,
            title="Private node",
            summary="",
            status="published",
            revision=1,
            content_digest="f" * 64,
            created_by=sample.editor.id,
            cover_asset_id=image.id,
            cover_asset_revision=int(image.revision),
            published_node_id=node.id,
            turns=[],
            knowledge_source_pins=[],
            knowledge_notes=[],
        )
    )
    await sample.db.flush()
    sample.db.add(
        YansiPublicationVersionV2(
            node_id=node.id,
            publication_version=1,
            contract_version="yansi-v2",
            response_policy="open",
            content_kind="image",
            content_manifest={
                "blocks": [
                    {
                        "type": "image",
                        "assetId": str(image.id).lower(),
                        "assetRevision": int(image.revision),
                    }
                ]
            },
            manifest_hash="e" * 64,
            contract_hash="f" * 64,
        )
    )
    await sample.db.commit()

    assert (
        await media.live_v2_publication_asset(sample.db, sample.business.id, image.id)
        is None
    )
    with pytest.raises(HTTPException) as exc:
        await public_brand_media(sample.business.id, image.id, sample.db)
    assert exc.value.status_code == 404
