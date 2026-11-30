"""08A.8C.1 — verified publication media integrity + digest-checked delivery."""
from __future__ import annotations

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


def _seal_image_publication(*, node_id, business_id, asset_id, title="Seal"):
    manifest = build_image_only_manifest(
        business_id=str(business_id), asset_id=str(asset_id), title=title
    )
    contract = pub.build_contract(
        node_id=str(node_id),
        response_policy="open",
        content_kind="image",
        content_manifest=manifest,
        publication_version=1,
        knowledge_bundle_version_ref=None,
    )
    return YansiPublicationVersionV2(
        node_id=node_id,
        publication_version=1,
        contract_version=contract["contractVersion"],
        response_policy=contract["responsePolicy"],
        content_kind=contract["contentKind"],
        content_manifest=contract["contentManifest"],
        manifest_hash=contract["manifestHash"],
        contract_hash=contract["contractHash"],
        knowledge_bundle_version_ref=contract.get("knowledgeBundleVersionRef"),
    )


@pytest.mark.asyncio
async def test_verified_standalone_image_publication_serves_bytes(sample, asset_dir):
    await _ensure_v2_tables(sample.db)
    knowledge = await source(sample, content="Muhurlu gorsel yayini burada.")
    image = await _asset(
        sample,
        knowledge,
        asset_type="image",
        title="Cover",
        caption="",
        public_allowed=True,
        image_bytes=_PNG,
    )
    for link in (
        await sample.db.scalars(
            select(BusinessKnowledgeAssetLink).where(
                BusinessKnowledgeAssetLink.asset_id == image.id
            )
        )
    ).all():
        link.status = "retired"
    await sample.db.commit()

    node = _node(sample.owner.id, "img-only-seal")
    node.published_at = datetime.now(timezone.utc)
    sample.db.add(node)
    await sample.db.flush()
    sample.db.add(
        _seal_image_publication(
            node_id=node.id, business_id=sample.business.id, asset_id=image.id
        )
    )
    await sample.db.commit()

    body = await public_brand_media(sample.business.id, image.id, sample.db)
    expected, _ = library.read_stored_image(sample.business.id, image.locator)
    assert body.body == expected
    assert body.headers.get("Cache-Control") == "private, no-store"


@pytest.mark.asyncio
async def test_placeholder_hash_manifest_denied(sample, asset_dir):
    await _ensure_v2_tables(sample.db)
    knowledge = await source(sample, content="Sahte muhur gorseli.")
    image = await _asset(
        sample,
        knowledge,
        asset_type="image",
        title="Fake",
        caption="",
        public_allowed=True,
        image_bytes=_PNG,
    )
    for link in (
        await sample.db.scalars(
            select(BusinessKnowledgeAssetLink).where(
                BusinessKnowledgeAssetLink.asset_id == image.id
            )
        )
    ).all():
        link.status = "retired"
    await sample.db.commit()

    node = _node(sample.owner.id, "fake-seal")
    node.published_at = datetime.now(timezone.utc)
    sample.db.add(node)
    await sample.db.flush()
    manifest = build_image_only_manifest(
        business_id=str(sample.business.id),
        asset_id=str(image.id),
        title="Fake",
    )
    sample.db.add(
        YansiPublicationVersionV2(
            node_id=node.id,
            publication_version=1,
            contract_version="yansi-v2",
            response_policy="open",
            content_kind="image",
            content_manifest=manifest,
            manifest_hash="a" * 64,
            contract_hash="b" * 64,
        )
    )
    await sample.db.commit()

    with pytest.raises(HTTPException) as exc:
        await public_brand_media(sample.business.id, image.id, sample.db)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_digest_mismatch_and_locator_mutation_denied(sample, asset_dir):
    await _ensure_v2_tables(sample.db)
    knowledge = await source(sample, content="Degistirilemez muhurlu gorsel.")
    image = await _asset(
        sample,
        knowledge,
        asset_type="image",
        title="Immutable",
        caption="",
        public_allowed=True,
        image_bytes=_PNG,
    )
    for link in (
        await sample.db.scalars(
            select(BusinessKnowledgeAssetLink).where(
                BusinessKnowledgeAssetLink.asset_id == image.id
            )
        )
    ).all():
        link.status = "retired"
    await sample.db.commit()

    node = _node(sample.owner.id, "immutable-seal")
    node.published_at = datetime.now(timezone.utc)
    sample.db.add(node)
    await sample.db.flush()
    sample.db.add(
        _seal_image_publication(
            node_id=node.id, business_id=sample.business.id, asset_id=image.id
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

    # Same-locator byte replacement denied by digest verification.
    root = library.asset_root()
    name = image.locator.rsplit("/", 1)[-1]
    target = root / str(sample.business.id) / name
    original = target.read_bytes()
    target.write_bytes(_PNG_OTHER if _PNG_OTHER != original else _PNG_OTHER + b"\x00\x01")
    # If write succeeded with different bytes at CAS path, public delivery must fail closed.
    if library._content_digest(target.read_bytes()) != name.split(".")[0]:
        with pytest.raises(HTTPException) as corrupt:
            library.read_stored_image(sample.business.id, image.locator)
        assert corrupt.value.detail["code"] in {"asset_file_corrupt", "asset_file_unavailable"}
    # Restore for cleanup.
    target.write_bytes(original)


@pytest.mark.asyncio
async def test_draft_cover_without_verified_seal_denied(sample, asset_dir):
    await _ensure_v2_tables(sample.db)
    knowledge = await source(sample, content="Taslak kapak yeterli degil.")
    image = await _asset(
        sample,
        knowledge,
        asset_type="image",
        title="Draft",
        caption="",
        public_allowed=True,
        image_bytes=_PNG,
    )
    for link in (
        await sample.db.scalars(
            select(BusinessKnowledgeAssetLink).where(
                BusinessKnowledgeAssetLink.asset_id == image.id
            )
        )
    ).all():
        link.status = "retired"
    await sample.db.commit()

    node = _node(sample.owner.id, "draft-only")
    node.published_at = datetime.now(timezone.utc)
    sample.db.add(node)
    await sample.db.flush()
    sample.db.add(
        YansiV2ConversationDraft(
            business_id=sample.business.id,
            title="Draft only",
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
    with pytest.raises(HTTPException) as exc:
        await public_brand_media(sample.business.id, image.id, sample.db)
    assert exc.value.status_code == 404
