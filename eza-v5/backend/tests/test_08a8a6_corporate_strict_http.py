"""08A.8A.6 — Corporate HTTP StrictInt + controlled target mapping (no PostgreSQL)."""
from __future__ import annotations

import uuid

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pydantic import ValidationError

from backend.routers import corporate_workspace as corp_routes
from backend.routers.corporate_workspace import PublishBody, TransitionBody


def _corp_app(monkeypatch, capture: dict) -> FastAPI:
    app = FastAPI()
    app.include_router(corp_routes.router)
    app.dependency_overrides[corp_routes.get_db] = lambda: object()
    app.dependency_overrides[corp_routes.require_corporate_principal] = lambda: {
        "user_id": str(uuid.uuid4()),
        "role": "user",
        "realm": "corporate",
    }

    async def fake_publish(db, claims, **kwargs):
        capture.clear()
        capture.update(kwargs)
        return {"ok": True, **{k: kwargs.get(k) for k in (
            "slug",
            "node_id",
            "expected_current_version",
            "expected_draft_revision",
        )}}

    async def fake_transition(db, claims, **kwargs):
        capture.clear()
        capture.update(kwargs)
        return {"ok": True, "expectedRevision": kwargs.get("expected_revision")}

    monkeypatch.setattr(
        corp_routes.reviewed,
        "publish_corporate_reviewed_conversation",
        fake_publish,
    )
    monkeypatch.setattr(
        corp_routes.reviewed,
        "transition_corporate_draft",
        fake_transition,
    )
    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("version", [True, False, 2.0, "2"])
async def test_corporate_publish_rejects_coerced_versions(monkeypatch, version):
    capture: dict = {}
    app = _corp_app(monkeypatch, capture)
    bid, did = uuid.uuid4(), uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/corporate-workspace/{bid}/drafts/{did}/publish",
            json={
                "expectedDraftRevision": 1,
                "expectedCurrentVersion": version,
                "slug": "ok-slug",
            },
        )
    assert res.status_code == 422, res.text
    assert capture == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("rev", [True, 1.0, "1"])
async def test_corporate_transition_rejects_coerced_revision(monkeypatch, rev):
    capture: dict = {}
    app = _corp_app(monkeypatch, capture)
    bid, did = uuid.uuid4(), uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/corporate-workspace/{bid}/drafts/{did}/transition",
            json={"target": "review", "expectedRevision": rev},
        )
    assert res.status_code == 422, res.text
    assert capture == {}


@pytest.mark.asyncio
async def test_corporate_valid_integer_and_null_version(monkeypatch):
    capture: dict = {}
    app = _corp_app(monkeypatch, capture)
    bid, did = uuid.uuid4(), uuid.uuid4()
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/corporate-workspace/{bid}/drafts/{did}/publish",
            json={
                "expectedDraftRevision": 2,
                "slug": "corp-slug",
                "expectedCurrentVersion": None,
            },
        )
    assert res.status_code == 200, res.text
    assert capture["expected_draft_revision"] == 2
    assert capture["slug"] == "corp-slug"
    assert capture["expected_current_version"] is None


@pytest.mark.asyncio
async def test_corporate_target_validation_maps_422(monkeypatch):
    capture: dict = {}
    app = _corp_app(monkeypatch, capture)

    async def boom(db, claims, **kwargs):
        raise HTTPException(
            status_code=422, detail={"code": "invalid_publication_slug"}
        )

    # Exercise service-layer mapping path used by corporate publish.
    from backend.services.yansi.publish_conversation_v2 import ConversationPublishV2Error
    from backend.services.yansi.http_errors import _PUBLISH_STATUS
    from backend.services.business_yansi.service import fail

    code = "invalid_publication_slug"
    assert _PUBLISH_STATUS.get(code) == 422
    with pytest.raises(HTTPException) as ei:
        fail(code, _PUBLISH_STATUS.get(code, 409))
    assert ei.value.status_code == 422
    assert ei.value.detail == {"code": code}
    # Confirm ConversationPublishV2Error code is treated as validation.
    exc = ConversationPublishV2Error(code)
    assert _PUBLISH_STATUS.get(exc.code) == 422


def test_corporate_pydantic_strict_models():
    with pytest.raises(ValidationError):
        PublishBody.model_validate({"expectedDraftRevision": 1.0})
    with pytest.raises(ValidationError):
        PublishBody.model_validate(
            {"expectedDraftRevision": 1, "expectedCurrentVersion": True}
        )
    with pytest.raises(ValidationError):
        TransitionBody.model_validate(
            {"target": "review", "expectedRevision": "1"}
        )
    ok = PublishBody.model_validate(
        {"expectedDraftRevision": 1, "expectedCurrentVersion": None}
    )
    assert ok.expectedDraftRevision == 1
    assert ok.expectedCurrentVersion is None
