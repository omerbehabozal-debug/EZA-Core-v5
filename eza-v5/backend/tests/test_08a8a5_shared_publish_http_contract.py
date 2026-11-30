"""08A.8A.5 — shared V2 + Business direct HTTP publish target contract (no PostgreSQL)."""
from __future__ import annotations

import uuid
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from backend.routers import business_direct as biz_routes
from backend.routers import yansi_v2 as yansi_routes
from backend.routers.business_direct import DirectPublishBody
from backend.routers.yansi_v2 import ConversationPublishBody
from backend.services.yansi.publish_target import (
    BUSINESS_DIRECT_SLUG_MAX_LEN,
    SLUG_MAX_LEN,
    PublishTargetValidationError,
    normalize_business_direct_request_publish_target,
    normalize_shared_request_publish_target,
    validate_historical_request_publish_target,
)


def _slug(n: int) -> str:
    return "s" * n


def _shared_app(monkeypatch, capture: dict) -> FastAPI:
    app = FastAPI()
    app.include_router(yansi_routes.router)
    app.dependency_overrides[yansi_routes.get_db] = lambda: object()
    app.dependency_overrides[yansi_routes.get_current_user] = lambda: {
        "user_id": str(uuid.uuid4()),
        "role": "user",
    }

    async def fake_actor(db, claims):
        return SimpleNamespace(id=uuid.UUID(claims["user_id"]))

    async def fake_publish(db, **kwargs):
        # Mirror the real service entry: canonicalize before any downstream work.
        target = normalize_shared_request_publish_target(
            slug=kwargs.get("slug"),
            node_id=kwargs.get("node_id"),
            expected_current_version=kwargs.get("expected_current_version"),
        )
        capture.clear()
        capture.update(kwargs)
        capture["slug"] = target["slug"]
        capture["node_id"] = target["nodeId"]
        capture["expected_current_version"] = target["expectedCurrentVersion"]
        return {
            "ok": True,
            "slug": target["slug"],
            "nodeId": target["nodeId"],
            "expectedCurrentVersion": target["expectedCurrentVersion"],
            "expectedDraftRevision": kwargs.get("expected_draft_revision"),
        }

    monkeypatch.setattr(yansi_routes.svc, "actor", fake_actor)
    monkeypatch.setattr(yansi_routes, "publish_approved_conversation_v2", fake_publish)
    return app


def _direct_app(monkeypatch, capture: dict) -> FastAPI:
    app = FastAPI()
    app.include_router(biz_routes.router)
    app.dependency_overrides[biz_routes.get_db] = lambda: object()
    app.dependency_overrides[biz_routes.get_current_user] = lambda: {
        "user_id": str(uuid.uuid4()),
        "role": "user",
    }

    async def fake_publish(db, claims, **kwargs):
        target = normalize_business_direct_request_publish_target(
            slug=kwargs.get("slug"),
            node_id=kwargs.get("node_id"),
            expected_current_version=kwargs.get("expected_current_version"),
        )
        capture.clear()
        capture.update(kwargs)
        capture["slug"] = target["slug"]
        capture["node_id"] = target["nodeId"]
        capture["expected_current_version"] = target["expectedCurrentVersion"]
        return {
            "ok": True,
            "slug": target["slug"],
            "nodeId": target["nodeId"],
            "expectedCurrentVersion": target["expectedCurrentVersion"],
            "expectedDraftRevision": kwargs.get("expected_draft_revision"),
        }

    monkeypatch.setattr(
        biz_routes.direct,
        "publish_business_direct_conversation",
        fake_publish,
    )
    return app


# --- Exact shared-route regressions (must not be HTTP 500) ---


@pytest.mark.asyncio
async def test_shared_65_char_slug_controlled_422_not_500(monkeypatch):
    """Storage-aligned max is 64; longer slugs must be controlled 422, never 500."""
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    capture: dict = {}
    app = _shared_app(monkeypatch, capture)
    bid, did = uuid.uuid4(), uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/business-yansi/{bid}/v2/conversation-drafts/{did}/publish",
            json={"expectedDraftRevision": 1, "slug": _slug(65)},
        )
    assert res.status_code != 500, res.text
    assert res.status_code == 422, res.text
    assert "slug" not in capture


@pytest.mark.asyncio
async def test_shared_whitespace_slug_not_http_500(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    capture: dict = {}
    app = _shared_app(monkeypatch, capture)
    bid, did = uuid.uuid4(), uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/business-yansi/{bid}/v2/conversation-drafts/{did}/publish",
            json={"expectedDraftRevision": 1, "slug": "   "},
        )
    assert res.status_code != 500, res.text
    assert res.status_code == 200, res.text
    assert capture.get("slug") is None


# --- Shared boundary matrix ---


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "slug,expected_forwarded,status",
    [
        (_slug(1), _slug(1), 200),
        (_slug(64), _slug(64), 200),
        (_slug(65), None, 422),
        (_slug(80), None, 422),
    ],
)
async def test_shared_slug_length_matrix(monkeypatch, slug, expected_forwarded, status):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    capture: dict = {}
    app = _shared_app(monkeypatch, capture)
    bid, did = uuid.uuid4(), uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/business-yansi/{bid}/v2/conversation-drafts/{did}/publish",
            json={"expectedDraftRevision": 1, "slug": slug},
        )
    assert res.status_code == status, res.text
    if status == 200:
        assert capture.get("slug") == expected_forwarded
    else:
        assert "slug" not in capture
        assert res.status_code != 500


@pytest.mark.asyncio
async def test_shared_omitted_explicit_null_empty_whitespace(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    bid, did = uuid.uuid4(), uuid.uuid4()
    cases = [
        ({"expectedDraftRevision": 1}, None),
        ({"expectedDraftRevision": 1, "slug": None}, None),
        ({"expectedDraftRevision": 1, "slug": ""}, None),
        ({"expectedDraftRevision": 1, "slug": "  \t  "}, None),
    ]
    for body, expected_slug in cases:
        capture: dict = {}
        app = _shared_app(monkeypatch, capture)
        async with httpx.AsyncClient(app=app, base_url="http://test") as client:
            res = await client.post(
                f"/api/business-yansi/{bid}/v2/conversation-drafts/{did}/publish",
                json=body,
            )
        assert res.status_code == 200, (body, res.text)
        assert capture.get("slug") is expected_slug


@pytest.mark.asyncio
async def test_shared_invalid_target_types_controlled(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    capture: dict = {}
    app = _shared_app(monkeypatch, capture)
    bid, did = uuid.uuid4(), uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        bad_slug = await client.post(
            f"/api/business-yansi/{bid}/v2/conversation-drafts/{did}/publish",
            json={"expectedDraftRevision": 1, "slug": ["not", "str"]},
        )
        bad_node = await client.post(
            f"/api/business-yansi/{bid}/v2/conversation-drafts/{did}/publish",
            json={"expectedDraftRevision": 1, "nodeId": "not-a-uuid"},
        )
    assert bad_slug.status_code == 422
    assert bad_node.status_code == 422
    assert "slug" not in capture


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [True, False, 2.0, 2.9, "2", "1"])
async def test_shared_rejects_coerced_versions(monkeypatch, version):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    capture: dict = {}
    app = _shared_app(monkeypatch, capture)
    bid, did = uuid.uuid4(), uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/business-yansi/{bid}/v2/conversation-drafts/{did}/publish",
            json={"expectedDraftRevision": 1, "expectedCurrentVersion": version},
        )
    assert res.status_code == 422, res.text
    assert "slug" not in capture


@pytest.mark.asyncio
async def test_shared_missing_mandatory_revision(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    capture: dict = {}
    app = _shared_app(monkeypatch, capture)
    bid, did = uuid.uuid4(), uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/business-yansi/{bid}/v2/conversation-drafts/{did}/publish",
            json={"slug": "ok-slug"},
        )
    assert res.status_code == 422
    assert "slug" not in capture


@pytest.mark.asyncio
async def test_shared_valid_integer_revision_and_version(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    capture: dict = {}
    app = _shared_app(monkeypatch, capture)
    bid, did = uuid.uuid4(), uuid.uuid4()
    nid = str(uuid.uuid4())
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/business-yansi/{bid}/v2/conversation-drafts/{did}/publish",
            json={
                "expectedDraftRevision": 3,
                "slug": "Valid-Slug",
                "nodeId": nid,
                "expectedCurrentVersion": 0,
            },
        )
    assert res.status_code == 200, res.text
    assert capture["expected_draft_revision"] == 3
    assert capture["slug"] == "valid-slug"
    assert capture["node_id"] == nid.lower()
    assert capture["expected_current_version"] == 0


# --- Business direct contract (max 64; blank not auto) ---


@pytest.mark.asyncio
async def test_business_direct_rejects_65_char_slug(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    capture: dict = {}
    app = _direct_app(monkeypatch, capture)
    bid = uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/business-direct/{bid}/drafts/{uuid.uuid4()}/publish",
            json={"expectedDraftRevision": 1, "slug": _slug(65)},
        )
    assert res.status_code == 422
    assert "slug" not in capture


@pytest.mark.asyncio
async def test_business_direct_accepts_64_and_strict_ints(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    capture: dict = {}
    app = _direct_app(monkeypatch, capture)
    bid, did = uuid.uuid4(), uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/business-direct/{bid}/drafts/{did}/publish",
            json={
                "expectedDraftRevision": 2,
                "slug": _slug(64),
                "expectedCurrentVersion": None,
            },
        )
    assert res.status_code == 200, res.text
    assert capture["slug"] == _slug(64)
    assert capture["expected_draft_revision"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [True, 2.0, "2"])
async def test_business_direct_rejects_coerced_versions(monkeypatch, version):
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    capture: dict = {}
    app = _direct_app(monkeypatch, capture)
    bid = uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/business-direct/{bid}/drafts/{uuid.uuid4()}/publish",
            json={
                "expectedDraftRevision": 1,
                "slug": "ok-slug",
                "expectedCurrentVersion": version,
            },
        )
    assert res.status_code == 422
    assert "slug" not in capture


# --- Model + unit contract alignment ---


def test_pydantic_strict_int_shared_and_direct():
    with pytest.raises(ValidationError):
        ConversationPublishBody.model_validate(
            {"expectedDraftRevision": 1.0, "slug": "ab"}
        )
    with pytest.raises(ValidationError):
        ConversationPublishBody.model_validate(
            {"expectedDraftRevision": True, "slug": "ab"}
        )
    with pytest.raises(ValidationError):
        DirectPublishBody.model_validate(
            {"expectedDraftRevision": "1", "slug": "ab-slug"}
        )
    ok = ConversationPublishBody.model_validate(
        {"expectedDraftRevision": 1, "expectedCurrentVersion": None}
    )
    assert ok.expectedDraftRevision == 1
    assert ok.slug is None


def test_shared_vs_direct_slug_limits_unit():
    assert SLUG_MAX_LEN == 64
    assert BUSINESS_DIRECT_SLUG_MAX_LEN == 64
    assert normalize_shared_request_publish_target(slug=_slug(1))["slug"] == _slug(1)
    assert normalize_shared_request_publish_target(slug=_slug(64))["slug"] == _slug(64)
    with pytest.raises(PublishTargetValidationError):
        normalize_shared_request_publish_target(slug=_slug(65))
    assert (
        normalize_business_direct_request_publish_target(slug=_slug(64))["slug"]
        == _slug(64)
    )
    with pytest.raises(PublishTargetValidationError):
        normalize_business_direct_request_publish_target(slug=_slug(65))
    with pytest.raises(PublishTargetValidationError):
        normalize_business_direct_request_publish_target(slug="a")  # BD min 2
    assert normalize_shared_request_publish_target(slug="  ")["slug"] is None
    with pytest.raises(PublishTargetValidationError):
        normalize_business_direct_request_publish_target(slug="  ")
    assert (
        validate_historical_request_publish_target(
            {"slug": "", "nodeId": None, "expectedCurrentVersion": None}
        )
        is None
    )
    assert (
        validate_historical_request_publish_target(
            {"slug": _slug(64), "nodeId": None, "expectedCurrentVersion": None}
        )["slug"]
        == _slug(64)
    )
    assert (
        validate_historical_request_publish_target(
            {"slug": _slug(65), "nodeId": None, "expectedCurrentVersion": None}
        )
        is None
    )
