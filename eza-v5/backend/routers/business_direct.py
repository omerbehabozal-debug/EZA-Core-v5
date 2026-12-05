"""Business simple creation + direct publication routes (07I.5B).

Activation flags default False — endpoints fail closed unless enabled.

08A.1 — `allowFixture` is honored only when BILIGN_LOCAL_FIXTURE_OVERRIDE is set
in an authorized local test environment. Query params / production clients cannot
bypass activation by sending allowFixture alone.
"""
from __future__ import annotations

import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field, StrictInt
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.deps import get_current_user
from backend.auth.identity_realm import CORPORATE_PUBLIC_AUTH_ENABLED
from backend.core.utils.dependencies import get_db
from backend.services import business_direct_publication as direct
from backend.services import business_onboarding as onboarding
from backend.services import business_pdf_text as pdf_text
from backend.services import business_simple_creation as simple
from backend.services.business_yansi import service as byansi_svc
from backend.services.business_yansi.service import fail
from backend.services.business_activation import (
    ActivationConfigurationError,
    business_final_ux_backend_ready,
    business_public_onboarding_enabled,
    flexible_live_answers_enabled,
    local_fixture_override_authorized,
    resolve_allow_fixture,
    v21_writer_activation_enabled,
)

router = APIRouter(
    prefix="/api/business-direct",
    tags=["Business Direct Publication"],
)


class PrepareSourcesBody(BaseModel):
    creatorText: Optional[str] = Field(default=None, max_length=50000)
    documentText: Optional[str] = Field(default=None, max_length=50000)
    title: Optional[str] = Field(default=None, max_length=200)
    existingKnowledgeVersionIds: list[uuid.UUID] = Field(default_factory=list)
    brandAssetIds: list[uuid.UUID] = Field(default_factory=list)
    idempotencyKey: Optional[str] = Field(default=None, min_length=8, max_length=128)
    allowFixture: bool = False


class BindObservationsBody(BaseModel):
    assetIds: list[uuid.UUID] = Field(default_factory=list, max_length=32)
    title: Optional[str] = Field(default=None, max_length=200)
    skipMissing: bool = True
    idempotencyKey: Optional[str] = Field(default=None, min_length=8, max_length=128)
    allowFixture: bool = False


class SimpleDraftBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    summary: Optional[str] = Field(default=None, max_length=500)
    turns: list[dict[str, Any]] = Field(min_length=1, max_length=8)
    knowledgeSources: Optional[list[dict[str, Any]]] = None
    knowledgeNotes: Optional[list[str]] = None
    coverAssetId: Optional[uuid.UUID] = None
    coverAssetRevision: Optional[int] = Field(default=None, ge=0)
    allowFixture: bool = False


class ApplyProposalBody(BaseModel):
    generationId: uuid.UUID
    draftId: Optional[uuid.UUID] = None
    expectedRevision: Optional[int] = Field(default=None, ge=1)
    allowFixture: bool = False


class DirectPublishBody(BaseModel):
    expectedDraftRevision: StrictInt = Field(ge=1)
    slug: Optional[str] = Field(default=None, min_length=2, max_length=64)
    nodeId: Optional[uuid.UUID] = None
    expectedCurrentVersion: Optional[StrictInt] = Field(default=None, ge=0)
    idempotencyKey: Optional[str] = Field(default=None, min_length=8, max_length=128)
    allowFixture: bool = False


class DirectImagePublishBody(BaseModel):
    assetId: uuid.UUID
    expectedAssetRevision: StrictInt = Field(ge=0)
    title: str = Field(min_length=1, max_length=200)
    description: Optional[str] = Field(default=None, max_length=2000)
    knowledgeNotes: Optional[list[str]] = None
    knowledgeSources: Optional[list[dict[str, Any]]] = None
    slug: Optional[str] = Field(default=None, min_length=2, max_length=64)
    nodeId: Optional[uuid.UUID] = None
    expectedCurrentVersion: Optional[StrictInt] = Field(default=None, ge=0)
    idempotencyKey: Optional[str] = Field(default=None, min_length=8, max_length=128)
    allowFixture: bool = False


@router.get("/status")
async def business_direct_status() -> dict[str, Any]:
    try:
        direct_on = direct.BUSINESS_DIRECT_PUBLICATION_ENABLED
        onboarding_on = business_public_onboarding_enabled()
        flexible_on = flexible_live_answers_enabled()
        v21_on = v21_writer_activation_enabled()
        final_ux_ready = business_final_ux_backend_ready()
        config_error = None
    except ActivationConfigurationError as exc:
        direct_on = False
        onboarding_on = False
        flexible_on = False
        v21_on = False
        final_ux_ready = False
        config_error = exc.flag_name
    return {
        "simpleCreation": simple.simple_creation_contract(),
        "directPublicationEnabled": direct_on,
        "businessPublicOnboardingEnabled": onboarding_on,
        "corporatePublicAuthEnabled": CORPORATE_PUBLIC_AUTH_ENABLED,
        "flexibleLiveAnswersEnabled": flexible_on,
        "v21WriterActivationEnabled": v21_on,
        "finalUxBackendReady": final_ux_ready,
        "activationConfigurationError": config_error,
        "verificationLifecycle": direct.verification_lifecycle_notes(),
        "confirmationKind": direct.CREATOR_DIRECT_CONFIRMATION,
        "pdfExtraction": pdf_text.pdf_extraction_limits(),
        "localFixtureOverrideAuthorized": local_fixture_override_authorized(),
        "confirmationSemantics": {
            "creatorDirect": direct.CREATOR_DIRECT_CONFIRMATION,
            "corporateEditorial": direct.CONFIRMATION_KIND_CORPORATE_EDITORIAL,
            "note": "confirmationKind on draft policy snapshot is authoritative",
        },
    }


@router.post("/{business_id}/sources/prepare")
async def prepare_sources(
    business_id: uuid.UUID,
    body: PrepareSourcesBody,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return await simple.prepare_business_sources(
        db,
        claims,
        business_id=business_id,
        creator_text=body.creatorText,
        document_text=body.documentText,
        title=body.title,
        existing_knowledge_version_ids=[str(x) for x in body.existingKnowledgeVersionIds],
        brand_asset_ids=[str(x) for x in body.brandAssetIds],
        allow_fixture=resolve_allow_fixture(bool(body.allowFixture)),
        operation_id=body.idempotencyKey,
    )


@router.post("/{business_id}/sources/bind-observations")
async def bind_observations(
    business_id: uuid.UUID,
    body: BindObservationsBody,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Bind ready Business media observations as private knowledge pins.

    Creator prompt stays on prepare/creatorText. Observations are labeled
    machine notes (not verified brand facts). Does not enqueue vision work.
    """
    return await simple.bind_ready_media_observations(
        db,
        claims,
        business_id=business_id,
        asset_ids=[str(x) for x in body.assetIds],
        title=body.title,
        skip_missing=bool(body.skipMissing),
        allow_fixture=resolve_allow_fixture(bool(body.allowFixture)),
        operation_id=(body.idempotencyKey or "").strip() or None,
    )


@router.post("/{business_id}/sources/prepare-upload")
async def prepare_sources_upload(
    business_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(get_current_user),
    creatorText: Optional[str] = Form(default=None),
    title: Optional[str] = Form(default=None),
    allowFixture: Optional[str] = Form(default=None),
    idempotencyKey: Optional[str] = Form(default=None),
    operationId: Optional[str] = Form(default=None),
    pdf: UploadFile | None = File(default=None),
) -> dict[str, Any]:
    """Multipart PDF upload — server extracts text-layer automatically (no OCR).

    Principal, realm, product, tenant, capability, and final-UX rollout checks all
    run before any application-level PDF byte read or extraction. Application-level
    bounded read does not claim to prevent upstream multipart buffering.

    Optional ``idempotencyKey`` (preferred) or ``operationId`` (alias) binds the
    logical prepare operation via ProvisioningReceipt — same convention as direct
    publish. Callers omitting both remain compatible (no content-equal merge).
    """
    from backend.services.business_activation import assert_business_final_ux_rollout_for_write

    requested = str(allowFixture or "").strip().lower() in {"1", "true", "yes"}
    allow_fixture = resolve_allow_fixture(requested)
    # Fail closed on activation / principal / tenant / rollout before touching PDF bytes.
    simple.assert_simple_creation_enabled(allow_fixture=allow_fixture)
    user = await byansi_svc.actor(db, claims)
    brand = await simple._assert_business_prepare_context(db, business_id, user.id)
    assert_business_final_ux_rollout_for_write(brand)

    pdf_bytes: bytes | None = None
    if pdf is not None:
        filename = (pdf.filename or "").lower()
        content_type = (pdf.content_type or "").lower()
        if not (
            filename.endswith(".pdf")
            or content_type in {"application/pdf", "application/x-pdf"}
        ):
            fail("unsupported_document_type", 422)
        # Magic-byte check after bounded read (misleading content-type rejected).
        pdf_bytes = await pdf_text.read_pdf_upload_bounded(pdf)
        if pdf_bytes and not pdf_bytes.startswith(b"%PDF"):
            fail("unsupported_document_type", 422)
    operation_id = (idempotencyKey or operationId or "").strip() or None
    return await simple.prepare_business_sources(
        db,
        claims,
        business_id=business_id,
        creator_text=creatorText,
        pdf_bytes=pdf_bytes,
        title=title,
        allow_fixture=allow_fixture,
        operation_id=operation_id,
    )


@router.post("/{business_id}/drafts")
async def create_simple_draft(
    business_id: uuid.UUID,
    body: SimpleDraftBody,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return await simple.create_simple_conversation_draft(
        db,
        claims,
        business_id=business_id,
        title=body.title,
        summary=body.summary,
        turns=body.turns,
        knowledge_sources=body.knowledgeSources,
        knowledge_notes=body.knowledgeNotes,
        cover_asset_id=str(body.coverAssetId) if body.coverAssetId else None,
        cover_asset_revision=body.coverAssetRevision,
        allow_fixture=resolve_allow_fixture(bool(body.allowFixture)),
    )


@router.post("/{business_id}/ai/proposals/apply")
async def apply_proposal(
    business_id: uuid.UUID,
    body: ApplyProposalBody,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    from backend.services.yansi.conversation_draft_v2 import ConversationDraftV2Error
    from backend.services.business_yansi.service import fail

    try:
        return await simple.apply_ai_proposal_to_simple_draft(
            db,
            claims,
            business_id=business_id,
            generation_id=str(body.generationId),
            draft_id=str(body.draftId) if body.draftId else None,
            expected_revision=body.expectedRevision,
            allow_fixture=resolve_allow_fixture(bool(body.allowFixture)),
        )
    except ConversationDraftV2Error as exc:
        fail(exc.code, 409)


@router.post("/{business_id}/drafts/{draft_id}/publish")
async def publish_direct(
    business_id: uuid.UUID,
    draft_id: uuid.UUID,
    body: DirectPublishBody,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return await direct.publish_business_direct_conversation(
        db,
        claims,
        business_id=business_id,
        draft_id=str(draft_id),
        expected_draft_revision=body.expectedDraftRevision,
        slug=body.slug,
        node_id=str(body.nodeId) if body.nodeId else None,
        expected_current_version=body.expectedCurrentVersion,
        idempotency_key=body.idempotencyKey,
        allow_fixture=resolve_allow_fixture(bool(body.allowFixture)),
    )


@router.post("/{business_id}/image-publications")
async def publish_direct_image(
    business_id: uuid.UUID,
    body: DirectImagePublishBody,
    db: AsyncSession = Depends(get_db),
    claims: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    return await direct.publish_business_direct_image(
        db,
        claims,
        business_id=business_id,
        asset_id=str(body.assetId),
        expected_asset_revision=body.expectedAssetRevision,
        title=body.title,
        description=body.description,
        knowledge_notes=body.knowledgeNotes,
        knowledge_sources=body.knowledgeSources,
        slug=body.slug,
        node_id=str(body.nodeId) if body.nodeId else None,
        expected_current_version=body.expectedCurrentVersion,
        idempotency_key=body.idempotencyKey,
        allow_fixture=resolve_allow_fixture(bool(body.allowFixture)),
    )
