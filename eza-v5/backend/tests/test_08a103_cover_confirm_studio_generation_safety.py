"""08A.10.3 — for_studio_generation admits private FINAL_UX pins without weakening public gates."""
from __future__ import annotations

import uuid
from types import SimpleNamespace

from backend.services.business_yansi.brand_assets import (
    public_media_allowed,
    studio_generation_media_allowed,
)


def _ids():
    biz = uuid.uuid4()
    return SimpleNamespace(
        biz=biz,
        other=uuid.uuid4(),
        asset=uuid.uuid4(),
        knowledge=uuid.uuid4(),
        item=uuid.uuid4(),
        wrong_knowledge=uuid.uuid4(),
    )


def _active_brand(ids):
    return (
        SimpleNamespace(id=ids.biz, status="active"),
        SimpleNamespace(id=ids.biz, status="active"),
    )


def _public_asset(ids, *, business_id=None, public_allowed=True, status="published"):
    return SimpleNamespace(
        id=ids.asset,
        business_id=business_id or ids.biz,
        status=status,
        public_allowed=public_allowed,
        approved_by=uuid.uuid4() if status == "published" else None,
    )


def _private_simple_knowledge(ids, *, business_id=None, revision_match=True):
    kid = ids.knowledge if revision_match else ids.wrong_knowledge
    return SimpleNamespace(
        id=kid,
        business_id=business_id or ids.biz,
        item_id=ids.item,
        status="published",
        public_allowed=False,
        approved_by=uuid.uuid4(),
        category="business_simple_source",
    )


def _link(ids, *, asset_id=None, knowledge_id=None, business_id=None, status="active"):
    return SimpleNamespace(
        status=status,
        business_id=business_id or ids.biz,
        asset_id=asset_id or ids.asset,
        confirmed_version_id=knowledge_id or ids.knowledge,
        item_id=ids.item,
    )


def test_studio_generation_admits_public_asset_on_private_simple_pin():
    ids = _ids()
    profile, organization = _active_brand(ids)
    asset = _public_asset(ids)
    knowledge = _private_simple_knowledge(ids)
    link = _link(ids)
    assert public_media_allowed(
        asset=asset, link=link, knowledge=knowledge, profile=profile, organization=organization
    ) is False
    assert studio_generation_media_allowed(
        asset=asset, link=link, knowledge=knowledge, profile=profile, organization=organization
    ) is True


def test_studio_generation_rejects_private_asset_even_on_private_pin():
    """Private assets must never enter the studio pool as if they were public covers."""
    ids = _ids()
    profile, organization = _active_brand(ids)
    asset = _public_asset(ids, public_allowed=False)
    knowledge = _private_simple_knowledge(ids)
    link = _link(ids)
    assert studio_generation_media_allowed(
        asset=asset, link=link, knowledge=knowledge, profile=profile, organization=organization
    ) is False


def test_studio_generation_rejects_cross_tenant_asset():
    ids = _ids()
    profile, organization = _active_brand(ids)
    asset = _public_asset(ids, business_id=ids.other)
    knowledge = _private_simple_knowledge(ids)
    link = _link(ids)
    assert studio_generation_media_allowed(
        asset=asset, link=link, knowledge=knowledge, profile=profile, organization=organization
    ) is False


def test_studio_generation_rejects_wrong_knowledge_version():
    ids = _ids()
    profile, organization = _active_brand(ids)
    asset = _public_asset(ids)
    knowledge = _private_simple_knowledge(ids, revision_match=False)
    link = _link(ids, knowledge_id=ids.knowledge)  # link points at different version than knowledge row
    assert studio_generation_media_allowed(
        asset=asset, link=link, knowledge=knowledge, profile=profile, organization=organization
    ) is False


def test_studio_generation_rejects_retired_link_and_unapproved_source():
    ids = _ids()
    profile, organization = _active_brand(ids)
    asset = _public_asset(ids)
    knowledge = _private_simple_knowledge(ids)
    retired = _link(ids, status="retired")
    assert studio_generation_media_allowed(
        asset=asset, link=retired, knowledge=knowledge, profile=profile, organization=organization
    ) is False
    unapproved = SimpleNamespace(
        id=ids.knowledge,
        business_id=ids.biz,
        item_id=ids.item,
        status="draft",
        public_allowed=False,
        approved_by=None,
        category="business_simple_source",
    )
    assert studio_generation_media_allowed(
        asset=asset, link=_link(ids), knowledge=unapproved, profile=profile, organization=organization
    ) is False


def test_default_eligible_path_stays_on_public_media_allowed():
    """Publication / bind_media_plan must keep the strict public gate (no studio flag)."""
    import inspect

    from backend.services.business_yansi import studio_media

    src = inspect.getsource(studio_media.bind_media_plan)
    assert "eligible_for_versions(db, business_id, version_ids)" in src
    assert "for_studio_generation=True" not in src
