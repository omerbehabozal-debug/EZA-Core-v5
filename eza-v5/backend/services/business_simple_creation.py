"""Business simple Yansı creation adapter (07I.5B).

Flow surface: İçeriğini ekle → AI ile oluştur → İncele ve yayınla.

Reuses Knowledge create, V2 conversation drafts, AI proposal apply, Cover AI
confirm (optional/explicit), and Asset Library pins. Does not create parallel
Studio / Knowledge Pool / publication engines.

Knowledge Pool UI is optional — this adapter auto-prepares private published
knowledge versions from creator inputs. No paid AI / OCR in this module.
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.identity_realm import REALM_PLATFORM
from backend.models.business_brand_assets import BusinessBrandAsset
from backend.models.business_yansi import BusinessKnowledgeVersion as Knowledge
from backend.models.business_yansi import BusinessProfile
from backend.services.business_yansi import service as svc
from backend.services.business_yansi.product_authorization import (
    PRODUCT_BUSINESS,
    authorize_product_access,
)
from backend.services.business_yansi.service import fail, uid
from backend.services.business_yansi.studio_validation import digest
from backend.services.business_yansi.tenant_capabilities import (
    CAP_YANSI_PREPARE,
    require_tenant_capability,
)
from backend.services.yansi import ai_conversation_proposal_v2 as proposals
from backend.services.yansi import conversation_draft_v2 as drafts

from backend.services.business_activation import (
    ActivationConfigurationError,
    business_simple_creation_enabled,
)

# Bounded text intake (reuse Studio passage bounds: 8–4000 per line/block).
MAX_SOURCE_CHARS = 50_000
MIN_PASSAGE_CHARS = 8
MAX_PASSAGE_CHARS = 4000
CREATOR_SOURCE_CATEGORY = "business_simple_source"


def __getattr__(name: str):
    if name == "BUSINESS_SIMPLE_CREATION_ENABLED":
        return business_simple_creation_enabled()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def assert_simple_creation_enabled(*, allow_fixture: bool = False) -> None:
    try:
        enabled = business_simple_creation_enabled()
    except ActivationConfigurationError:
        fail("invalid_activation_configuration", 503)
    if enabled or allow_fixture:
        return
    fail("business_simple_creation_disabled", 403)


def _normalize_text(raw: str) -> str:
    text = (raw or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        fail("empty_source_content", 422)
    if len(text) > MAX_SOURCE_CHARS:
        fail("source_content_too_large", 422)
    return text


def bounded_passage_preview(content: str) -> list[dict[str, Any]]:
    """Reuse Studio line-boundary splitter without requiring full topic eligibility."""
    # Same matcher as studio_generation.catalog(); preview skips V1 topic thresholds.
    passages: list[dict[str, Any]] = []
    for match in re.finditer(
        r"[^\r\n]+(?:\r?\n(?!\r?\n)[^\r\n]+)*(?:\r(?=\n))?", content
    ):
        text = match.group()
        stripped = text.strip()
        if not MIN_PASSAGE_CHARS <= len(stripped) <= MAX_PASSAGE_CHARS:
            continue
        passages.append(
            {
                "start": match.start(),
                "end": match.end(),
                "chars": len(stripped),
                "passageHash": digest(text),
            }
        )
    return passages


def extract_supported_document_text(
    *,
    document_text: str | None = None,
    pdf_bytes: bytes | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """PDF/document intake: automatic text-layer extraction when bytes are provided.

    Priority: pdf_bytes (server extract) → document_text (pre-extracted).
    No OCR. No external processing. User is not required to supply documentText
    when a valid text-layer PDF is uploaded.
    """
    meta: dict[str, Any] = {"ocrUsed": False, "externalProcessing": False}
    if pdf_bytes is not None:
        from backend.services.business_pdf_text import extract_pdf_text_layer

        text, extract_meta = extract_pdf_text_layer(pdf_bytes)
        meta.update(extract_meta)
        # Optional document_text is ignored when bytes extract succeeds (server is source of truth).
        del document_text
        return _normalize_text(text), "pdf_text_layer_auto", meta
    if document_text is None or not str(document_text).strip():
        fail("document_text_required", 422)
    return _normalize_text(document_text), "pdf_text_layer", meta


async def _assert_business_prepare_context(db: AsyncSession, business_id, actor_id) -> BusinessProfile:
    ctx = await authorize_product_access(db, business_id, actor_id, "editor")
    if ctx.product_kind != PRODUCT_BUSINESS:
        fail("business_simple_creation_requires_business_product", 403)
    if ctx.actor_realm != REALM_PLATFORM:
        fail("business_product_requires_platform_realm", 403)
    await require_tenant_capability(
        db, business_id, actor_id, CAP_YANSI_PREPARE, action="prepare"
    )
    brand = await db.get(BusinessProfile, uid(business_id))
    if brand is None or brand.status != "active":
        fail("business_not_found", 404)
    return brand


async def prepare_business_sources(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    business_id,
    creator_text: str | None = None,
    document_text: str | None = None,
    pdf_bytes: bytes | None = None,
    existing_knowledge_version_ids: list[str] | None = None,
    brand_asset_ids: list[str] | None = None,
    title: str | None = None,
    allow_fixture: bool = False,
) -> dict[str, Any]:
    """Auto-prepare private versioned source material. Knowledge Pool UI optional.

    Permissions:
    - sourceUsageAllowed: may pin into drafts / publish grounding
    - sourceViewingAllowed: originals remain private (no public document exposure)
    """
    assert_simple_creation_enabled(allow_fixture=allow_fixture)
    user = await svc.actor(db, claims)
    await _assert_business_prepare_context(db, business_id, user.id)

    prepared: list[dict[str, Any]] = []
    knowledge_pins: list[dict[str, Any]] = []

    # Optional existing Knowledge Pool versions (not mandatory).
    for raw_id in existing_knowledge_version_ids or []:
        row = await db.get(Knowledge, uid(raw_id))
        if row is None or row.business_id != uid(business_id):
            fail("knowledge_source_not_found", 404)
        if (row.status or "").lower() != "published" or not row.public_allowed:
            fail("knowledge_source_not_ready", 409)
        knowledge_pins.append(
            {
                "knowledgeVersionId": str(row.id).lower(),
                "expectedRevision": int(row.revision),
            }
        )
        prepared.append(
            {
                "kind": "existing_knowledge",
                "knowledgeVersionId": str(row.id).lower(),
                "revision": int(row.revision),
                "sourceUsageAllowed": True,
                "sourceViewingAllowed": False,
                "publicOriginalExposed": False,
            }
        )

    # Brand asset library references (images) — usage for media pins, not knowledge.
    asset_refs: list[dict[str, Any]] = []
    for raw_id in brand_asset_ids or []:
        asset = await db.get(BusinessBrandAsset, uid(raw_id))
        if asset is None or asset.business_id != uid(business_id):
            fail("asset_not_found", 404)
        if (asset.status or "").lower() != "published":
            fail("asset_not_ready", 409)
        asset_refs.append(
            {
                "assetId": str(asset.id).lower(),
                "assetRevision": int(asset.revision),
                "assetType": asset.asset_type,
                "sourceUsageAllowed": bool(asset.public_allowed),
                "sourceViewingAllowed": False,
                "publicOriginalExposed": False,
            }
        )
        prepared.append({"kind": "brand_asset", **asset_refs[-1]})

    # (content, origin, kind, extract_meta)
    texts: list[tuple[str, str, str, dict[str, Any]]] = []
    if creator_text is not None and str(creator_text).strip():
        texts.append((_normalize_text(creator_text), "creator_text", "creator", {}))
    if document_text is not None or pdf_bytes is not None:
        body, origin, extract_meta = extract_supported_document_text(
            document_text=document_text, pdf_bytes=pdf_bytes
        )
        texts.append((body, origin, "document", extract_meta))

    for content, origin, kind, extract_meta in texts:
        passages = bounded_passage_preview(content)
        if not passages:
            fail("source_no_bounded_passages", 422)
        label = (title or "").strip() or f"Business source ({kind})"
        row = await svc.create_knowledge(
            db,
            business_id,
            user.id,
            {
                "title": label[:200],
                "category": CREATOR_SOURCE_CATEGORY,
                "content": content,
                "source": f"business_simple:{origin}",
                # Usage via draft pins / bundle allowlist only.
                # publicAllowed=False ⇒ bundle viewAllowed=False; not in published_knowledge
                # public projections; original PDF bytes are never stored on the row.
                "publicAllowed": False,
            },
        )
        knowledge_pins.append(
            {
                "knowledgeVersionId": str(row.id).lower(),
                "expectedRevision": int(row.revision),
            }
        )
        prepared.append(
            {
                "kind": kind,
                "origin": origin,
                "knowledgeVersionId": str(row.id).lower(),
                "revision": int(row.revision),
                "publicAllowed": False,
                "passageCount": len(passages),
                "sourceUsageAllowed": True,
                "sourceViewingAllowed": False,
                "publicOriginalExposed": False,
                "knowledgePoolMandatory": False,
                "extraction": extract_meta or None,
            }
        )

    if not knowledge_pins and not asset_refs:
        fail("no_source_material", 422)

    return {
        "businessId": str(uid(business_id)),
        "preparedSources": prepared,
        "knowledgeSourcePins": knowledge_pins,
        "brandAssets": asset_refs,
        "knowledgePoolMandatory": False,
        "paidOcrUsed": False,
        "paidAiUsed": False,
        "sourcePermissionModel": {
            "usageViaPins": True,
            "viewRequiresPublicAllowed": True,
            "simpleSourcesPublicAllowed": False,
            "originalPdfStoredOnKnowledgeRow": False,
        },
    }


async def create_simple_conversation_draft(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    business_id,
    title: str,
    turns: list[dict[str, Any]],
    summary: str | None = None,
    knowledge_sources: list[dict[str, Any]] | None = None,
    knowledge_notes: list[str] | None = None,
    cover_asset_id: str | None = None,
    cover_asset_revision: int | None = None,
    allow_fixture: bool = False,
) -> dict[str, Any]:
    """Editable draft from creator / AI-applied content. Cover optional."""
    assert_simple_creation_enabled(allow_fixture=allow_fixture)
    user = await svc.actor(db, claims)
    await _assert_business_prepare_context(db, business_id, user.id)
    try:
        created = await drafts.create_conversation_draft_v2(
            db,
            business_id=str(uid(business_id)),
            actor_user_id=str(user.id),
            title=title,
            turns=turns,
            summary=summary,
            knowledge_sources=knowledge_sources,
            knowledge_notes=knowledge_notes,
            cover_asset_id=cover_asset_id,
            cover_asset_revision=cover_asset_revision,
            commit=True,
        )
    except drafts.ConversationDraftV2Error as exc:
        fail(exc.code, 409)
    return {
        **created,
        "creationPath": "business_simple",
        "coverOptional": True,
        "paidAiUsed": False,
    }


async def apply_ai_proposal_to_simple_draft(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    business_id,
    generation_id: str,
    draft_id: str | None = None,
    expected_revision: int | None = None,
    allow_fixture: bool = False,
) -> dict[str, Any]:
    """Reuse V2 proposal apply — never publishes, never auto-triggers paid gen."""
    assert_simple_creation_enabled(allow_fixture=allow_fixture)
    user = await svc.actor(db, claims)
    await _assert_business_prepare_context(db, business_id, user.id)
    try:
        applied = await proposals.apply_conversation_proposal_v2(
            db,
            business_id=str(uid(business_id)),
            actor_user_id=str(user.id),
            generation_id=generation_id,
            draft_id=draft_id,
            expected_revision=expected_revision,
        )
    except drafts.ConversationDraftV2Error as exc:
        fail(exc.code, 409)
    return {
        **applied,
        "creationPath": "business_simple_ai_apply",
        "published": False,
        "paidAiChargedHere": False,
    }


def simple_creation_contract() -> dict[str, Any]:
    try:
        enabled = business_simple_creation_enabled()
    except ActivationConfigurationError:
        enabled = False
    return {
        "enabled": enabled,
        "flow": ["add_content", "ai_create_optional", "review_and_publish"],
        "knowledgePoolMandatory": False,
        "coverGeneration": "optional_explicit",
        "paidAiDefault": False,
        "paidOcrDefault": False,
        "imageOnlyPublication": True,
        "editableFields": [
            "title",
            "curiosityQuestion",
            "summary",
            "conversationTurns",
            "sourceReferences",
            "eligibleMediaReferences",
        ],
    }
