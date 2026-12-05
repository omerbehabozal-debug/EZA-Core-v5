"""Business simple Yansı creation adapter (07I.5B).

Flow surface: İçeriğini ekle → AI ile oluştur → İncele ve yayınla.

Reuses Knowledge create, V2 conversation drafts, AI proposal apply, Cover AI
confirm (optional/explicit), and Asset Library pins. Does not create parallel
Studio / Knowledge Pool / publication engines.

Knowledge Pool UI is optional — this adapter auto-prepares private published
knowledge versions from creator inputs. No paid AI / OCR in this module.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.identity_realm import REALM_PLATFORM
from backend.models.business_brand_assets import BusinessBrandAsset
from backend.models.business_yansi import BusinessKnowledgeVersion as Knowledge
from backend.models.business_yansi import BusinessProfile
from backend.models.production import ProvisioningReceipt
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
from backend.services.tenant_provisioning import (
    canonical_request_digest,
    validate_idempotency_key,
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
OBSERVATION_SOURCE_CATEGORY = "business_media_observation"
NS_BUSINESS_DIRECT_PREPARE = "business.direct.prepare_sources"
NS_BUSINESS_DIRECT_BIND_OBS = "business.direct.bind_observations"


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


async def extract_supported_document_text(
    *,
    document_text: str | None = None,
    pdf_bytes: bytes | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """PDF/document intake: automatic text-layer extraction when bytes are provided.

    Priority: pdf_bytes (server extract off the event loop) → document_text.
    No OCR. No external processing. User is not required to supply documentText
    when a valid text-layer PDF is uploaded.
    """
    meta: dict[str, Any] = {"ocrUsed": False, "externalProcessing": False}
    if pdf_bytes is not None:
        from backend.services.business_pdf_text import extract_pdf_text_layer_async

        text, extract_meta = await extract_pdf_text_layer_async(pdf_bytes)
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


def prepare_sources_request_digest(
    *,
    business_id,
    principal_user_id,
    title: str | None,
    creator_text: str | None,
    document_text: str | None,
    pdf_bytes: bytes | None,
    existing_knowledge_version_ids: list[str] | None,
    brand_asset_ids: list[str] | None,
) -> str:
    """Digest of normalized prepare inputs — includes PDF bytes, not extracted text alone."""
    pdf_sha = (
        hashlib.sha256(bytes(pdf_bytes)).hexdigest() if pdf_bytes is not None else None
    )
    return canonical_request_digest(
        {
            "businessId": str(uid(business_id)).lower(),
            "principalUserId": str(uid(principal_user_id)).lower(),
            "title": (title or "").strip(),
            "creatorText": (creator_text or "").strip(),
            "documentText": (document_text or "").strip(),
            "pdfSha256": pdf_sha,
            "existingKnowledgeVersionIds": [
                str(x).lower() for x in (existing_knowledge_version_ids or [])
            ],
            "brandAssetIds": [str(x).lower() for x in (brand_asset_ids or [])],
        }
    )


async def _load_prepare_receipt(
    db: AsyncSession, *, principal_user_id, idempotency_key: str
) -> ProvisioningReceipt | None:
    return await db.scalar(
        select(ProvisioningReceipt).where(
            ProvisioningReceipt.operation_namespace == NS_BUSINESS_DIRECT_PREPARE,
            ProvisioningReceipt.principal_user_id == uid(principal_user_id),
            ProvisioningReceipt.idempotency_key == idempotency_key,
        )
    )


def _prepare_result_envelope(
    *,
    business_id,
    prepared: list[dict[str, Any]],
    knowledge_pins: list[dict[str, Any]],
    asset_refs: list[dict[str, Any]],
    operation_id: str | None,
    idempotent: bool,
) -> dict[str, Any]:
    return {
        "businessId": str(uid(business_id)),
        "preparedSources": prepared,
        "knowledgeSourcePins": knowledge_pins,
        "brandAssets": asset_refs,
        "knowledgePoolMandatory": False,
        "paidOcrUsed": False,
        "paidAiUsed": False,
        "operationId": operation_id,
        "idempotent": idempotent,
        "sourcePermissionModel": {
            "usageViaPins": True,
            "viewRequiresPublicAllowed": True,
            "simpleSourcesPublicAllowed": False,
            "originalPdfStoredOnKnowledgeRow": False,
        },
    }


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
    operation_id: str | None = None,
) -> dict[str, Any]:
    """Auto-prepare private versioned source material. Knowledge Pool UI optional.

    Permissions:
    - sourceUsageAllowed: may pin into drafts / publish grounding
    - sourceViewingAllowed: originals remain private (no public document exposure)

    When ``operation_id`` is set, ProvisioningReceipt binds the logical prepare
    (principal + tenant namespace + key + request digest). Content-equal reuse is
    never inferred — intentionally separate uploads need distinct operation IDs.
    """
    assert_simple_creation_enabled(allow_fixture=allow_fixture)
    user = await svc.actor(db, claims)
    brand = await _assert_business_prepare_context(db, business_id, user.id)
    from backend.services.business_activation import assert_business_final_ux_rollout_for_write

    assert_business_final_ux_rollout_for_write(brand)

    key: str | None = None
    if operation_id is not None and str(operation_id).strip():
        key = validate_idempotency_key(str(operation_id).strip())

    request_digest = prepare_sources_request_digest(
        business_id=business_id,
        principal_user_id=user.id,
        title=title,
        creator_text=creator_text,
        document_text=document_text,
        pdf_bytes=pdf_bytes,
        existing_knowledge_version_ids=existing_knowledge_version_ids,
        brand_asset_ids=brand_asset_ids,
    )

    prepared: list[dict[str, Any]] = []
    knowledge_pins: list[dict[str, Any]] = []

    # Optional existing versions (not mandatory).
    # Knowledge Pool picks require published + public_allowed.
    # Already-prepared Business private simple/observation sources are published
    # with publicAllowed=false by design — accept those without forcing manual
    # pool publication (authorization remains tenant-owned + published).
    for raw_id in existing_knowledge_version_ids or []:
        row = await db.get(Knowledge, uid(raw_id))
        if row is None or row.business_id != uid(business_id):
            fail("knowledge_source_not_found", 404)
        if (row.status or "").lower() != "published":
            fail("knowledge_source_not_ready", 409)
        category = (row.category or "").strip()
        is_private_simple = category in {
            CREATOR_SOURCE_CATEGORY,
            OBSERVATION_SOURCE_CATEGORY,
        }
        if not is_private_simple and not row.public_allowed:
            fail("knowledge_source_not_ready", 409)
        knowledge_pins.append(
            {
                "knowledgeVersionId": str(row.id).lower(),
                "expectedRevision": int(row.revision),
            }
        )
        prepared.append(
            {
                "kind": "existing_knowledge" if not is_private_simple else "private_simple_reuse",
                "knowledgeVersionId": str(row.id).lower(),
                "revision": int(row.revision),
                "sourceUsageAllowed": True,
                "sourceViewingAllowed": False,
                "publicOriginalExposed": False,
                "publicAllowed": bool(row.public_allowed),
                "category": category or None,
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
        body, origin, extract_meta = await extract_supported_document_text(
            document_text=document_text, pdf_bytes=pdf_bytes
        )
        texts.append((body, origin, "document", extract_meta))

    # Atomic multi-source prepare: one caller-owned transaction; no mid-loop commit.
    created_rows: list[Any] = []
    try:
        await svc._lock_business_row(db, business_id)

        if key:
            existing_receipt = await _load_prepare_receipt(
                db, principal_user_id=user.id, idempotency_key=key
            )
            if existing_receipt is not None:
                if str(existing_receipt.business_id) != str(uid(business_id)):
                    fail("prepare_idempotency_conflict", 409)
                if str(existing_receipt.request_digest) != request_digest:
                    fail("prepare_idempotency_conflict", 409)
                payload = dict(existing_receipt.result_payload or {})
                payload["operationId"] = key
                payload["idempotent"] = True
                return payload

        for content, origin, kind, extract_meta in texts:
            passages = bounded_passage_preview(content)
            if not passages:
                fail("source_no_bounded_passages", 422)
            source_key = f"business_simple:{origin}"
            # Intentionally no content-equal merge — distinct logical ops create
            # distinct sources even when extracted text matches.
            label = (title or "").strip() or f"Business source ({kind})"
            row = await svc.create_knowledge(
                db,
                business_id,
                user.id,
                {
                    "title": label[:200],
                    "category": CREATOR_SOURCE_CATEGORY,
                    "content": content,
                    "source": source_key,
                    # Usage via draft pins / bundle allowlist only.
                    # publicAllowed=False ⇒ not in published_knowledge projections;
                    # original PDF bytes are never stored on the row.
                    "publicAllowed": False,
                },
                commit=False,
            )
            created_rows.append(row)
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
                    "idempotentReuse": False,
                }
            )

        if not knowledge_pins and not asset_refs:
            fail("no_source_material", 422)

        result = _prepare_result_envelope(
            business_id=business_id,
            prepared=prepared,
            knowledge_pins=knowledge_pins,
            asset_refs=asset_refs,
            operation_id=key,
            idempotent=False,
        )

        if key:
            db.add(
                ProvisioningReceipt(
                    id=uuid.uuid4(),
                    operation_namespace=NS_BUSINESS_DIRECT_PREPARE,
                    principal_user_id=user.id,
                    idempotency_key=key,
                    request_digest=request_digest,
                    result_payload=result,
                    organization_id=uid(business_id),
                    business_id=uid(business_id),
                )
            )

        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            if not key:
                raise
            raced = await _load_prepare_receipt(
                db, principal_user_id=user.id, idempotency_key=key
            )
            if raced is None or str(raced.request_digest) != request_digest:
                fail("prepare_idempotency_conflict", 409)
            if str(raced.business_id) != str(uid(business_id)):
                fail("prepare_idempotency_conflict", 409)
            payload = dict(raced.result_payload or {})
            payload["operationId"] = key
            payload["idempotent"] = True
            return payload

        # Index sync is best-effort on a detached AsyncSession so rag's internal
        # rollback cannot expire caller-owned ORM instances.
        if created_rows:
            from sqlalchemy.ext.asyncio import async_sessionmaker

            async_engine = db.bind
            if async_engine is None:
                await svc._sync_knowledge_index(db, list(created_rows))
            else:
                version_ids = [row.id for row in created_rows]
                SyncSession = async_sessionmaker(
                    async_engine, expire_on_commit=False
                )
                async with SyncSession() as sync_db:
                    versions = []
                    for vid in version_ids:
                        loaded = await sync_db.get(Knowledge, vid)
                        if loaded is not None:
                            versions.append(loaded)
                    if versions:
                        await svc._sync_knowledge_index(sync_db, versions)
    except Exception:
        await db.rollback()
        raise

    return result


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
    brand = await _assert_business_prepare_context(db, business_id, user.id)
    from backend.services.business_activation import assert_business_final_ux_rollout_for_write

    assert_business_final_ux_rollout_for_write(brand)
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
    brand = await _assert_business_prepare_context(db, business_id, user.id)
    from backend.services.business_activation import assert_business_final_ux_rollout_for_write

    assert_business_final_ux_rollout_for_write(brand)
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


def _observation_knowledge_body(
    *,
    asset: BusinessBrandAsset,
    summary: str | None,
    tags: tuple[str, ...] | list[str] | None,
    visible_text: str | None,
    frame_count: int,
    asset_type: str,
) -> str:
    """Labeled machine observation text — never presented as verified brand facts."""
    tag_line = ", ".join(str(t) for t in (tags or []) if str(t).strip()) or "—"
    lines = [
        "MAKİNE GÖZLEMİ — DOĞRULANMIŞ MARKA BİLGİSİ DEĞİLDİR.",
        f"Kaynak varlık: {(asset.title or '').strip() or 'adsız'} ({str(asset.id).lower()})",
        f"Varlık türü: {asset_type}",
        f"Özet: {(summary or '').strip() or '—'}",
        f"Görünen metin: {(visible_text or '').strip() or '—'}",
        f"Etiketler: {tag_line}",
    ]
    if asset_type == "video":
        lines.append(
            "Not: Bu özet yalnızca örneklenmiş karelerden üretilmiştir; "
            "videonun tamamı anlaşılmış sayılmaz."
        )
        lines.append(f"Örneklenen kare sayısı: {max(0, int(frame_count))}")
    body = "\n".join(lines)
    return body[:MAX_SOURCE_CHARS]


async def media_observation_status(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    business_id,
    asset_id,
) -> dict[str, Any]:
    """Read-only observation status for authenticated Business actors.

    Never enqueues vision work and never returns private media bytes.
    """
    user = await svc.actor(db, claims)
    await svc.access(db, business_id, user.id, "viewer")
    from backend.services.business_yansi import media_observations as observe
    from backend.services.business_yansi.observation_lookup import ready_observation_for_asset
    from sqlalchemy import select as sa_select
    from backend.models.business_media_observations import BusinessMediaObservation as Observation
    from backend.models.business_media_observations import BusinessMediaObservationFrame as Frame

    asset = await db.get(BusinessBrandAsset, uid(asset_id))
    if asset is None or asset.business_id != uid(business_id):
        fail("asset_not_found", 404)
    if (asset.asset_type or "") not in {"image", "video"}:
        return {
            "assetId": str(asset.id).lower(),
            "assetType": asset.asset_type,
            "status": "unavailable",
            "reason": "unsupported_asset_type",
            "observationsEnabled": observe.enabled(),
            "analyzerReady": observe.analyzer_ready(),
            "fullVideoUnderstood": False,
        }
    tenant_on = observe.enabled_for_business(business_id)
    if not tenant_on:
        return {
            "assetId": str(asset.id).lower(),
            "assetType": asset.asset_type,
            "status": "unavailable",
            "reason": "observations_disabled",
            "observationsEnabled": False,
            "analyzerReady": observe.analyzer_ready(),
            "fullVideoUnderstood": False,
        }
    if not observe.analyzer_ready():
        return {
            "assetId": str(asset.id).lower(),
            "assetType": asset.asset_type,
            "status": "unavailable",
            "reason": "vision_model_unconfigured",
            "observationsEnabled": True,
            "analyzerReady": False,
            "fullVideoUnderstood": False,
        }

    ready = await ready_observation_for_asset(db, business_id, asset)
    if ready is not None:
        return {
            "assetId": str(asset.id).lower(),
            "assetType": asset.asset_type,
            "status": "ready",
            "observationsEnabled": True,
            "analyzerReady": True,
            "summary": ready.summary,
            "tags": list(ready.tags),
            "visibleText": ready.visible_text,
            "frameCount": len(ready.frames),
            "fullVideoUnderstood": False,
            "observationId": str(ready.id).lower(),
            "analyzerProfile": ready.analyzer_profile,
            "aiObservationsAreVerifiedFacts": False,
        }

    digest = observe.content_sha_from_locator(getattr(asset, "locator", None))
    profile = observe.active_profile()
    row = None
    if digest:
        # One durable job per brand+profile+bytes (upload enqueue dedupes that way).
        # A later library/composer upload of the same file gets a new asset_id but
        # reuses that row — status must not require observation.asset_id == this asset.
        row = await db.scalar(
            sa_select(Observation).where(
                Observation.business_id == uid(business_id),
                Observation.analyzer_profile == profile,
                Observation.content_sha256 == digest,
            )
        )
    if row is None:
        return {
            "assetId": str(asset.id).lower(),
            "assetType": asset.asset_type,
            "status": "pending",
            "reason": "not_enqueued",
            "observationsEnabled": True,
            "analyzerReady": True,
            "fullVideoUnderstood": False,
        }
    frame_count = int(
        await db.scalar(
            sa_select(func.count())
            .select_from(Frame)
            .where(Frame.observation_id == row.id, Frame.business_id == uid(business_id))
        )
        or 0
    )
    return {
        "assetId": str(asset.id).lower(),
        "assetType": asset.asset_type,
        "status": row.status,
        "observationsEnabled": True,
        "analyzerReady": True,
        "summary": row.summary if row.status == "ready" else None,
        "tags": list(row.tags or []) if row.status == "ready" else [],
        "visibleText": row.visible_text if row.status == "ready" else None,
        "frameCount": frame_count if row.status == "ready" else None,
        "errorCode": row.error_code,
        "fullVideoUnderstood": False,
        "observationId": str(row.id).lower(),
        "analyzerProfile": row.analyzer_profile,
        "aiObservationsAreVerifiedFacts": False,
    }


async def bind_ready_media_observations(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    business_id,
    asset_ids: list[str] | None = None,
    title: str | None = None,
    allow_fixture: bool = False,
    skip_missing: bool = True,
    operation_id: str | None = None,
) -> dict[str, Any]:
    """Bind ready media observations as private knowledge pins (authorized evidence).

    Creator instructions stay outside this path. Observations are labeled machine
    notes and are never verified brand facts. Missing/failed rows are reported;
    when skip_missing=True they do not block binding of ready ones.
    """
    assert_simple_creation_enabled(allow_fixture=allow_fixture)
    user = await svc.actor(db, claims)
    brand = await _assert_business_prepare_context(db, business_id, user.id)
    from backend.services.business_activation import assert_business_final_ux_rollout_for_write
    from backend.services.business_yansi.observation_lookup import ready_observation_for_asset

    assert_business_final_ux_rollout_for_write(brand)

    key: str | None = None
    if operation_id is not None and str(operation_id).strip():
        key = validate_idempotency_key(str(operation_id).strip())

    ids = [str(x).lower() for x in (asset_ids or []) if str(x).strip()]
    if not ids:
        fail("no_observation_assets", 422)

    request_digest = canonical_request_digest(
        {
            "businessId": str(uid(business_id)).lower(),
            "principalUserId": str(uid(user.id)).lower(),
            "assetIds": ids,
            "title": (title or "").strip(),
            "skipMissing": bool(skip_missing),
            "kind": "bind_ready_media_observations",
        }
    )

    if key:
        existing_receipt = await db.scalar(
            select(ProvisioningReceipt).where(
                ProvisioningReceipt.operation_namespace == NS_BUSINESS_DIRECT_BIND_OBS,
                ProvisioningReceipt.principal_user_id == uid(user.id),
                ProvisioningReceipt.idempotency_key == key,
            )
        )
        if existing_receipt is not None:
            if str(existing_receipt.business_id) != str(uid(business_id)):
                fail("prepare_idempotency_conflict", 409)
            if str(existing_receipt.request_digest) != request_digest:
                fail("prepare_idempotency_conflict", 409)
            payload = dict(existing_receipt.result_payload or {})
            payload["operationId"] = key
            payload["idempotent"] = True
            return payload

    prepared: list[dict[str, Any]] = []
    knowledge_pins: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    created_rows: list[Any] = []

    try:
        await svc._lock_business_row(db, business_id)
        for raw_id in ids:
            asset = await db.get(BusinessBrandAsset, uid(raw_id))
            if asset is None or asset.business_id != uid(business_id):
                fail("asset_not_found", 404)
            snap = await ready_observation_for_asset(db, business_id, asset)
            if snap is None:
                item = {
                    "assetId": str(asset.id).lower(),
                    "status": "not_ready",
                    "reason": "observation_not_ready",
                }
                skipped.append(item)
                if not skip_missing:
                    fail("observation_not_ready", 409)
                continue
            body = _observation_knowledge_body(
                asset=asset,
                summary=snap.summary,
                tags=snap.tags,
                visible_text=snap.visible_text,
                frame_count=len(snap.frames),
                asset_type=str(asset.asset_type or "image"),
            )
            passages = bounded_passage_preview(body)
            if not passages:
                skipped.append(
                    {
                        "assetId": str(asset.id).lower(),
                        "status": "not_ready",
                        "reason": "observation_no_bounded_passages",
                    }
                )
                if not skip_missing:
                    fail("source_no_bounded_passages", 422)
                continue
            label = (title or "").strip() or f"Medya gözlemi ({(asset.title or 'varlık')[:80]})"
            row = await svc.create_knowledge(
                db,
                business_id,
                user.id,
                {
                    "title": label[:200],
                    "category": OBSERVATION_SOURCE_CATEGORY,
                    "content": body,
                    "source": f"business_simple:media_observation:{str(asset.id).lower()}",
                    "publicAllowed": False,
                },
                commit=False,
            )
            created_rows.append(row)
            pin = {
                "knowledgeVersionId": str(row.id).lower(),
                "expectedRevision": int(row.revision),
            }
            knowledge_pins.append(pin)
            prepared.append(
                {
                    "kind": "media_observation",
                    "assetId": str(asset.id).lower(),
                    "observationId": str(snap.id).lower(),
                    "knowledgeVersionId": str(row.id).lower(),
                    "revision": int(row.revision),
                    "publicAllowed": False,
                    "aiObservationsAreVerifiedFacts": False,
                    "fullVideoUnderstood": False,
                    "sourceUsageAllowed": True,
                    "sourceViewingAllowed": False,
                    "publicOriginalExposed": False,
                }
            )

        result = {
            "businessId": str(uid(business_id)),
            "preparedSources": prepared,
            "knowledgeSourcePins": knowledge_pins,
            "skipped": skipped,
            "knowledgePoolMandatory": False,
            "paidOcrUsed": False,
            "paidAiUsed": False,
            "operationId": key,
            "idempotent": False,
            "aiObservationsAreVerifiedFacts": False,
            "sourcePermissionModel": {
                "usageViaPins": True,
                "viewRequiresPublicAllowed": True,
                "simpleSourcesPublicAllowed": False,
                "observationsAreVerifiedFacts": False,
            },
        }

        if key:
            db.add(
                ProvisioningReceipt(
                    id=uuid.uuid4(),
                    operation_namespace=NS_BUSINESS_DIRECT_BIND_OBS,
                    principal_user_id=user.id,
                    idempotency_key=key,
                    request_digest=request_digest,
                    result_payload=result,
                    organization_id=uid(business_id),
                    business_id=uid(business_id),
                )
            )

        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            if not key:
                raise
            raced = await db.scalar(
                select(ProvisioningReceipt).where(
                    ProvisioningReceipt.operation_namespace == NS_BUSINESS_DIRECT_BIND_OBS,
                    ProvisioningReceipt.principal_user_id == uid(user.id),
                    ProvisioningReceipt.idempotency_key == key,
                )
            )
            if raced is None or str(raced.request_digest) != request_digest:
                fail("prepare_idempotency_conflict", 409)
            if str(raced.business_id) != str(uid(business_id)):
                fail("prepare_idempotency_conflict", 409)
            payload = dict(raced.result_payload or {})
            payload["operationId"] = key
            payload["idempotent"] = True
            return payload

        if created_rows:
            from sqlalchemy.ext.asyncio import async_sessionmaker

            async_engine = db.bind
            if async_engine is None:
                await svc._sync_knowledge_index(db, list(created_rows))
            else:
                version_ids = [row.id for row in created_rows]
                SyncSession = async_sessionmaker(async_engine, expire_on_commit=False)
                async with SyncSession() as sync_db:
                    versions = []
                    for vid in version_ids:
                        loaded = await sync_db.get(Knowledge, vid)
                        if loaded is not None:
                            versions.append(loaded)
                    if versions:
                        await svc._sync_knowledge_index(sync_db, versions)
    except Exception:
        await db.rollback()
        raise

    return result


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
