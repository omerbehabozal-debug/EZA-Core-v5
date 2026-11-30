"""Corporate private workspace / reviewed publication routes (07I.5D).

Fixture-gated until CORPORATE_REVIEWED_PUBLICATION_ENABLED / public auth flip.
No Corporate dashboard UI in this phase.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field, StrictInt
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.deps import require_corporate_principal
from backend.core.utils.dependencies import get_db
from backend.services import corporate_reviewed_publication as reviewed
from backend.services import corporate_workspace as workspace
from backend.services.business_activation import resolve_allow_fixture

router = APIRouter(
    prefix="/api/corporate-workspace",
    tags=["Corporate Workspace"],
)


class TransitionBody(BaseModel):
    target: str = Field(min_length=1, max_length=32)
    expectedRevision: StrictInt = Field(ge=1)
    approvalNote: str | None = Field(default=None, max_length=500)
    allowFixture: bool = False


class PublishBody(BaseModel):
    expectedDraftRevision: StrictInt | None = Field(default=None, ge=1)
    slug: str | None = Field(default=None, max_length=64)
    nodeId: str | None = None
    expectedCurrentVersion: StrictInt | None = Field(default=None, ge=0)
    idempotencyKey: str | None = Field(default=None, max_length=128)
    allowFixture: bool = False
    sealV21: bool = True


@router.get("/adapters")
async def list_adapters() -> dict[str, Any]:
    return workspace.adapter_inventory()


@router.get("/activation")
async def activation() -> dict[str, Any]:
    return {
        **reviewed.activation_isolation_snapshot(),
        "verificationLifecycle": reviewed.verification_lifecycle_notes(),
        "crossProductIsolation": reviewed.assert_cross_product_isolation_matrix(),
    }


@router.get("/{business_id}")
async def get_workspace(
    business_id: str,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(require_corporate_principal),
) -> dict[str, Any]:
    return await workspace.authorize_corporate_workspace(db, claims, business_id)


@router.get("/{business_id}/drafts")
async def list_drafts(
    business_id: str,
    allowFixture: bool = False,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(require_corporate_principal),
) -> dict[str, Any]:
    return await workspace.list_corporate_drafts(
        db,
        claims,
        business_id=business_id,
        allow_fixture=resolve_allow_fixture(bool(allowFixture)),
    )


@router.post("/{business_id}/drafts/{draft_id}/transition")
async def transition_draft(
    business_id: str,
    draft_id: str,
    body: TransitionBody,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(require_corporate_principal),
) -> dict[str, Any]:
    return await reviewed.transition_corporate_draft(
        db,
        claims,
        business_id=business_id,
        draft_id=draft_id,
        target=body.target,
        expected_revision=body.expectedRevision,
        approval_note=body.approvalNote,
        allow_fixture=resolve_allow_fixture(bool(body.allowFixture)),
    )


@router.post("/{business_id}/drafts/{draft_id}/publish")
async def publish_draft(
    business_id: str,
    draft_id: str,
    body: PublishBody,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(require_corporate_principal),
) -> dict[str, Any]:
    return await reviewed.publish_corporate_reviewed_conversation(
        db,
        claims,
        business_id=business_id,
        draft_id=draft_id,
        expected_draft_revision=body.expectedDraftRevision,
        slug=body.slug,
        node_id=body.nodeId,
        expected_current_version=body.expectedCurrentVersion,
        idempotency_key=body.idempotencyKey,
        allow_fixture=resolve_allow_fixture(bool(body.allowFixture)),
        seal_v21=body.sealV21,
    )
