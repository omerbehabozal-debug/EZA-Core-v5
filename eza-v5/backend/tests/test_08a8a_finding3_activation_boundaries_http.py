"""08A.8A Finding 3 — activation boundaries on HTTP (no request-param fixture bypass)."""
from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from backend.routers import corporate_workspace as corp_routes
from backend.routers import yansi_v2 as yansi_routes
from backend.services.business_activation import resolve_allow_fixture


def test_resolve_allow_fixture_centralized(monkeypatch):
    monkeypatch.delenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", raising=False)
    assert resolve_allow_fixture(True) is False
    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "true")
    assert resolve_allow_fixture(True) is True


@pytest.mark.asyncio
async def test_personal_continuation_passes_server_resolved_fixture_false(monkeypatch):
    monkeypatch.delenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", raising=False)
    monkeypatch.delenv("YANSI_PERSONAL_CONTINUATION_PERSISTENCE_ENABLED", raising=False)
    monkeypatch.setenv("BILIGN_BUSINESS_ENABLED", "true")
    seen = {}

    async def capture(db, claims, **kwargs):
        seen.update(kwargs)
        from backend.services.yansi.personal_continuation import PersonalContinuationError

        raise PersonalContinuationError("personal_continuation_disabled", status=403)

    monkeypatch.setattr(
        "backend.services.yansi.personal_continuation.create_or_resume_continuation_thread",
        capture,
    )

    app = FastAPI()
    app.include_router(yansi_routes.router)
    app.dependency_overrides[yansi_routes.get_db] = lambda: object()
    app.dependency_overrides[yansi_routes.get_current_user] = lambda: {
        "user_id": str(uuid.uuid4()),
        "role": "user",
    }

    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            "/api/business-yansi/v2/public/demo/personal-continuation/resume",
            json={"publicationVersion": 1, "allowFixture": True},
        )
    assert res.status_code == 403
    assert seen.get("allow_fixture") is False
    assert res.json()["detail"]["code"] == "personal_continuation_disabled"


@pytest.mark.asyncio
async def test_corporate_workspace_http_respects_disabled_activation(monkeypatch):
    monkeypatch.delenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", raising=False)
    seen = {}

    async def capture(db, claims, **kwargs):
        seen.update(kwargs)
        raise HTTPException(
            status_code=403, detail={"code": "corporate_reviewed_publication_disabled"}
        )

    monkeypatch.setattr(
        "backend.services.corporate_workspace.list_corporate_drafts",
        capture,
    )

    app = FastAPI()
    app.include_router(corp_routes.router)
    app.dependency_overrides[corp_routes.get_db] = lambda: object()
    app.dependency_overrides[corp_routes.require_corporate_principal] = lambda: {
        "user_id": str(uuid.uuid4()),
        "role": "user",
        "realm": "corporate",
    }

    biz = str(uuid.uuid4())
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.get(
            f"/api/corporate-workspace/{biz}/drafts",
            params={"allowFixture": "true"},
        )
    assert res.status_code == 403
    assert seen.get("allow_fixture") is False
    assert res.json()["detail"]["code"] == "corporate_reviewed_publication_disabled"


@pytest.mark.asyncio
async def test_corporate_transition_http_ignores_client_fixture(monkeypatch):
    monkeypatch.delenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", raising=False)
    seen = {}

    async def capture(db, claims, **kwargs):
        seen.update(kwargs)
        raise HTTPException(
            status_code=403, detail={"code": "corporate_reviewed_publication_disabled"}
        )

    monkeypatch.setattr(
        "backend.services.corporate_reviewed_publication.transition_corporate_draft",
        capture,
    )

    app = FastAPI()
    app.include_router(corp_routes.router)
    app.dependency_overrides[corp_routes.get_db] = lambda: object()
    app.dependency_overrides[corp_routes.require_corporate_principal] = lambda: {
        "user_id": str(uuid.uuid4()),
        "role": "user",
        "realm": "corporate",
    }

    biz = str(uuid.uuid4())
    draft = str(uuid.uuid4())
    async with httpx.AsyncClient(app=app, base_url="http://test") as client:
        res = await client.post(
            f"/api/corporate-workspace/{biz}/drafts/{draft}/transition",
            json={"target": "review", "expectedRevision": 1, "allowFixture": True},
        )
    assert res.status_code == 403
    assert seen.get("allow_fixture") is False
