"""Authenticated personal Yansı V2 continuation persistence (07J).

Reuses ``StandaloneConversation`` / ``StandaloneConversationMessage`` — no
parallel chat store. Published Yansı content stays immutable; personal threads
bind to one sealed publication version via ``tree_metadata``.

Activation: ``YANSI_PERSONAL_CONTINUATION_PERSISTENCE_ENABLED=False``.
"""
from __future__ import annotations

import hashlib
import uuid
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.auth.identity_realm import REALM_CORPORATE, REALM_PLATFORM, normalize_identity_realm
from backend.core.schemas.standalone_conversations import (
    StandaloneConversationCreate,
    StandaloneConversationMessageCreate,
    StandaloneConversationMessageDTO,
)
from backend.models.production import User
from backend.models.standalone_conversations import (
    CONVERSATION_TYPE_CONTINUATION,
    StandaloneConversation,
    StandaloneConversationMessage,
)
from backend.services.standalone.conversations import (
    StandaloneConversationNotFoundError,
    append_standalone_message,
    delete_standalone_conversation,
    get_standalone_conversation_detail,
    upsert_standalone_conversation,
)
from backend.services.yansi.continuation_v2 import (
    ContinuationV2Error,
    answer_yansi_v2_continuation,
    bind_yansi_v2_history,
)
from backend.services.yansi.public_read import PublicReadError, read_public_v2_publication

from backend.services.business_activation import (
    ActivationConfigurationError,
    personal_continuation_persistence_enabled,
)

META_SCHEMA = "yansi-v2-personal-continuation-v1"
THREAD_KIND = "yansi_v2_personal_continuation"

EXEC_PENDING = "pending"
EXEC_COMPLETED = "completed"
EXEC_FAILED = "failed"
EXEC_UNCERTAIN = "uncertain"


class PersonalContinuationError(ValueError):
    def __init__(self, code: str, status: int = 409):
        self.code = code
        self.status = status
        super().__init__(code)


def __getattr__(name: str):
    if name == "YANSI_PERSONAL_CONTINUATION_PERSISTENCE_ENABLED":
        return personal_continuation_persistence_enabled()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def assert_persistence_enabled(*, allow_fixture: bool = False) -> None:
    try:
        enabled = personal_continuation_persistence_enabled()
    except ActivationConfigurationError as exc:
        raise PersonalContinuationError("invalid_activation_configuration", 503) from exc
    if enabled or allow_fixture:
        return
    raise PersonalContinuationError("personal_continuation_persistence_disabled", 403)


def activation_isolation_snapshot() -> dict[str, Any]:
    return {
        "YANSI_PERSONAL_CONTINUATION_PERSISTENCE_ENABLED": (
            personal_continuation_persistence_enabled()
        ),
    }


def continuation_client_conversation_id(slug: str, publication_version: int) -> str:
    """Deterministic per-user thread identity for one sealed publication version."""
    return f"yv2c:{str(slug).strip().lower()}:v{int(publication_version)}"


def continuation_binding_metadata(
    *,
    slug: str,
    publication_version: int,
    contract_hash: str,
    node_id: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": META_SCHEMA,
        "kind": THREAD_KIND,
        "slug": str(slug).strip().lower(),
        "publicationVersion": int(publication_version),
        "contractHash": str(contract_hash).lower(),
        "nodeId": str(node_id).lower(),
    }


def parse_binding(meta: Any) -> dict[str, Any] | None:
    if not isinstance(meta, dict):
        return None
    if meta.get("kind") != THREAD_KIND:
        return None
    if meta.get("schemaVersion") != META_SCHEMA:
        return None
    try:
        return {
            "slug": str(meta["slug"]).strip().lower(),
            "publicationVersion": int(meta["publicationVersion"]),
            "contractHash": str(meta["contractHash"]).lower(),
            "nodeId": str(meta["nodeId"]).lower(),
        }
    except (KeyError, TypeError, ValueError):
        return None


def _public_safe_answer_payload(result: dict[str, Any]) -> dict[str, Any]:
    """Persist only user-visible fields — never private locators / provider guts."""
    segments = result.get("segments")
    safe_segments = []
    if isinstance(segments, list):
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            safe_segments.append({
                "kind": seg.get("kind"),
                "text": seg.get("text"),
                "provenance": seg.get("provenance"),
                "attribution": seg.get("attribution"),
                "sources": list(seg.get("sources") or [])[:20],
            })
    return {
        "status": result.get("status"),
        "assistantAnswer": result.get("assistant_answer") or result.get("answer"),
        "reason": result.get("reason"),
        "answerPolicyMode": result.get("answerPolicyMode") or result.get("answer_policy"),
        "responseContractVersion": result.get("responseContractVersion"),
        "segments": safe_segments or None,
        "attributions": result.get("attributions"),
        "displaySources": list(result.get("display_sources") or [])[:20],
        "adaptiveRetrieval": result.get("adaptiveRetrieval"),
    }


def _fail(code: str, status: int = 409) -> None:
    raise HTTPException(status_code=status, detail={"code": code})


async def _require_platform_principal(db: AsyncSession, claims: dict[str, Any]) -> User:
    raw = claims.get("user_id") or claims.get("sub")
    try:
        user_id = UUID(str(raw))
    except (TypeError, ValueError, AttributeError):
        _fail("inactive_account", 401)
    user = await db.get(User, user_id)
    if user is None or not user.is_active:
        _fail("inactive_account", 401)
    realm = normalize_identity_realm(getattr(user, "identity_realm", None) or REALM_PLATFORM)
    if realm == REALM_CORPORATE:
        _fail("corporate_principal_denied_personal_continuation", 403)
    if realm != REALM_PLATFORM:
        _fail("identity_realm_unknown", 401)
    return user


async def create_or_resume_continuation_thread(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    slug: str,
    publication_version: int,
    allow_fixture: bool = False,
) -> dict[str, Any]:
    """Idempotent create/resume for one user + slug + publication version."""
    assert_persistence_enabled(allow_fixture=allow_fixture)
    user = await _require_platform_principal(db, claims)

    try:
        public = await read_public_v2_publication(
            db, slug=slug, publication_version=int(publication_version)
        )
    except PublicReadError as exc:
        _fail(exc.code, 404 if "not_found" in exc.code else 409)

    public_dto = public.get("public") if isinstance(public.get("public"), dict) else {}
    # Public projection nests sealed contract fields under ``public``.
    contract_hash = str(
        public.get("contractHash")
        or public_dto.get("contractHash")
        or (public_dto.get("contract") or {}).get("contractHash")
        or ""
    ).lower()
    node_id = str(
        public.get("nodeId")
        or public_dto.get("nodeId")
        or (public_dto.get("contract") or {}).get("nodeId")
        or ""
    ).lower()
    if not contract_hash or not node_id:
        try:
            bound = await bind_yansi_v2_history(db, slug, int(publication_version), [])
        except ContinuationV2Error as exc:
            _fail(exc.code, 409)
        if bound is None:
            _fail("publication_not_found", 404)
        contract_hash = str(bound.contract_hash).lower()
        # Prefer grounded context node id when history marker lacks it.
        ctx = getattr(bound, "_grounded_context", None)
        node_id = str(
            getattr(ctx, "node_id", None)
            or getattr(bound, "node_id", None)
            or public.get("nodeId")
            or ""
        ).lower()
        if not node_id:
            _fail("continuation_binding_invalid", 409)

    client_id = continuation_client_conversation_id(slug, publication_version)
    binding = continuation_binding_metadata(
        slug=slug,
        publication_version=int(publication_version),
        contract_hash=contract_hash,
        node_id=node_id,
    )

    existing = await db.scalar(
        select(StandaloneConversation).where(
            StandaloneConversation.user_id == user.id,
            StandaloneConversation.client_conversation_id == client_id,
            StandaloneConversation.deleted_at.is_(None),
        )
    )
    if existing is not None:
        meta = parse_binding(existing.tree_metadata)
        if meta is None or meta["publicationVersion"] != int(publication_version):
            _fail("continuation_binding_invalid", 409)
        if meta["contractHash"] != contract_hash:
            # Pin preserved — do not silently migrate to a rewritten seal.
            _fail("continuation_contract_hash_mismatch", 409)
        # Avoid detail helper (yansi preparation joins) — resume only needs identity.
        thread = {
            "id": str(existing.id),
            "clientConversationId": existing.client_conversation_id,
            "title": existing.title,
            "conversationType": existing.conversation_type,
            "sourceYansiSlug": existing.source_yansi_slug,
            "messageCount": existing.message_count or 0,
            "treeMetadata": existing.tree_metadata,
        }
        return {
            "thread": thread,
            "binding": meta,
            "created": False,
            "idempotent": True,
            "activation": activation_isolation_snapshot(),
        }

    body = StandaloneConversationCreate(
        clientConversationId=client_id,
        title=f"Yansı · {slug} · v{int(publication_version)}"[:200],
        conversationType=CONVERSATION_TYPE_CONTINUATION,  # type: ignore[arg-type]
        sourceYansiSlug=str(slug).strip().lower()[:120],
        treeMetadata=binding,
    )
    created = await upsert_standalone_conversation(db, user_id=user.id, body=body)
    thread = created.model_dump(mode="json")
    thread["treeMetadata"] = binding
    return {
        "thread": thread,
        "binding": binding,
        "created": True,
        "idempotent": False,
        "activation": activation_isolation_snapshot(),
    }


async def get_continuation_history(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    conversation_id: str,
    allow_fixture: bool = False,
) -> dict[str, Any]:
    assert_persistence_enabled(allow_fixture=allow_fixture)
    user = await _require_platform_principal(db, claims)
    try:
        cid = UUID(str(conversation_id))
        detail = await get_standalone_conversation_detail(
            db, user_id=user.id, conversation_id=cid
        )
    except (StandaloneConversationNotFoundError, ValueError):
        _fail("conversation_not_found", 404)
    row = await db.get(StandaloneConversation, cid)
    if row is None or row.user_id != user.id or row.deleted_at is not None:
        _fail("conversation_not_found", 404)
    binding = parse_binding(row.tree_metadata)
    if binding is None:
        _fail("continuation_binding_invalid", 409)

    # Public-safe message projection (include execution status for resume UI).
    raw = await db.execute(
        select(StandaloneConversationMessage)
        .where(StandaloneConversationMessage.conversation_id == cid)
        .order_by(StandaloneConversationMessage.sequence.asc())
    )
    projected: list[dict[str, Any]] = []
    for msg in raw.scalars().all():
        meta = msg.message_metadata if isinstance(msg.message_metadata, dict) else {}
        execution = meta.get("execution") if isinstance(meta.get("execution"), dict) else {}
        payload = execution.get("payload") if isinstance(execution.get("payload"), dict) else None
        projected.append({
            "id": str(msg.id),
            "clientMessageId": msg.client_message_id,
            "role": msg.role,
            "content": msg.content,
            "sequence": msg.sequence,
            "createdAt": msg.created_at.isoformat() if msg.created_at else None,
            "executionState": execution.get("state"),
            "answerStatus": execution.get("status"),
            "segments": (payload or {}).get("segments"),
            "attributions": (payload or {}).get("attributions"),
            "displaySources": (payload or {}).get("displaySources"),
            "answerPolicyMode": (payload or {}).get("answerPolicyMode"),
        })

    payload = detail.model_dump(mode="json")
    payload["treeMetadata"] = row.tree_metadata
    return {
        "thread": payload,
        "binding": binding,
        "messages": projected,
        "activation": activation_isolation_snapshot(),
    }


async def delete_continuation_thread(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    conversation_id: str,
    allow_fixture: bool = False,
) -> dict[str, Any]:
    assert_persistence_enabled(allow_fixture=allow_fixture)
    user = await _require_platform_principal(db, claims)
    try:
        await delete_standalone_conversation(
            db, user_id=user.id, conversation_id=UUID(str(conversation_id))
        )
    except (StandaloneConversationNotFoundError, ValueError):
        _fail("conversation_not_found", 404)
    return {"deleted": True, "conversationId": str(conversation_id)}


async def _update_assistant_execution(
    db: AsyncSession,
    *,
    message_id: UUID | None,
    content: str,
    state: str,
    operation_id: str,
    status: str | None,
    payload: dict[str, Any] | None,
) -> StandaloneConversationMessageDTO:
    """Finalize a pending assistant claim without inserting a duplicate row."""
    if message_id is None:
        raise PersonalContinuationError("execution_claim_missing", 409)
    # Re-load by id — provider path may expire ORM state / open nested commits.
    row = await db.get(StandaloneConversationMessage, message_id)
    if row is None:
        raise PersonalContinuationError("execution_claim_missing", 409)
    meta = row.message_metadata if isinstance(row.message_metadata, dict) else {}
    execution = dict(meta.get("execution") or {})
    execution.update({
        "state": state,
        "operationId": operation_id,
        "status": status,
        "payload": payload,
    })
    row.content = content
    row.message_metadata = {**meta, "execution": execution}
    await db.commit()
    await db.refresh(row)
    created = row.created_at.isoformat() if row.created_at else ""
    return StandaloneConversationMessageDTO(
        id=str(row.id),
        clientMessageId=row.client_message_id,
        role=row.role,  # type: ignore[arg-type]
        content=row.content,
        sequence=int(row.sequence),
        createdAt=created,
    )


def _history_from_messages(messages: list[Any], *, max_turns: int = 12) -> list[dict[str, str]]:
    """Server-owned history only — never trust client assistant text as evidence."""
    turns: list[dict[str, str]] = []
    for msg in messages:
        if hasattr(msg, "role"):
            role = msg.role
            content = msg.content
            meta = getattr(msg, "message_metadata", None) or getattr(msg, "metadata", None)
        elif isinstance(msg, dict):
            role = msg.get("role")
            content = msg.get("content")
            meta = msg.get("metadata") or msg.get("message_metadata")
        else:
            continue
        if role not in {"user", "assistant"}:
            continue
        text = str(content or "").strip()
        if not text:
            continue
        if role == "assistant" and isinstance(meta, dict):
            exec_state = (meta.get("execution") or {}).get("state")
            if exec_state in {EXEC_FAILED, EXEC_PENDING, EXEC_UNCERTAIN}:
                continue
            status = (meta.get("execution") or {}).get("status")
            if status and status != "answered":
                continue
        turns.append({"role": role, "content": text})
    # Bound provider context window (pairs of user/assistant).
    if len(turns) > max_turns * 2:
        turns = turns[-(max_turns * 2) :]
    return turns


async def answer_and_persist_continuation(
    db: AsyncSession,
    claims: dict[str, Any],
    *,
    slug: str,
    publication_version: int,
    question: str,
    client_user_message_id: str,
    client_assistant_message_id: str,
    client_operation_id: str | None = None,
    allow_fixture: bool = False,
    allow_flexible_fixture: bool = False,
    allow_adaptive_fixture: bool = False,
    provider=None,
    embedder=None,
    lexical_only: bool = True,
    enforce_live_answer_budget: bool = True,
) -> dict[str, Any]:
    """Append user question, run answer engine without holding locks, persist assistant.

    Idempotent on ``client_user_message_id`` / ``client_assistant_message_id``.
    Does not open a DB transaction across the provider call.
    """
    assert_persistence_enabled(allow_fixture=allow_fixture)
    user = await _require_platform_principal(db, claims)
    # Capture ids before any commit expires ORM attributes (async safe).
    user_id = user.id
    q = (question or "").strip()
    if not q:
        _fail("empty_query", 422)
    user_mid = (client_user_message_id or "").strip()
    asst_mid = (client_assistant_message_id or "").strip()
    if not user_mid or not asst_mid:
        _fail("client_message_id_required", 400)
    op_id = (client_operation_id or "").strip() or hashlib.sha256(
        f"{user_mid}:{asst_mid}".encode("utf-8")
    ).hexdigest()[:32]

    resumed = await create_or_resume_continuation_thread(
        db,
        claims,
        slug=slug,
        publication_version=publication_version,
        allow_fixture=allow_fixture,
    )
    conversation_id = UUID(str(resumed["thread"]["id"]))
    binding = resumed["binding"]

    # Idempotent assistant short-circuit (any prior execution claim).
    prior_asst = await db.scalar(
        select(StandaloneConversationMessage).where(
            StandaloneConversationMessage.conversation_id == conversation_id,
            StandaloneConversationMessage.client_message_id == asst_mid,
        )
    )
    if prior_asst is not None:
        meta = prior_asst.message_metadata if isinstance(prior_asst.message_metadata, dict) else {}
        execution = meta.get("execution") if isinstance(meta.get("execution"), dict) else {}
        state = execution.get("state") or EXEC_COMPLETED
        # Pending/uncertain: do not auto-dispatch another paid provider call.
        return {
            "idempotent": True,
            "conversationId": str(conversation_id),
            "binding": binding,
            "userMessageId": user_mid,
            "assistantMessageId": asst_mid,
            "executionState": state,
            "answer": execution.get("payload") or {
                "status": execution.get("status") or "answered",
                "assistantAnswer": prior_asst.content,
            },
            "activation": activation_isolation_snapshot(),
        }

    # Persist user message first (idempotent), commit, release locks.
    user_dto = await append_standalone_message(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        body=StandaloneConversationMessageCreate(
            clientMessageId=user_mid,
            role="user",
            content=q[:8000],
            metadata={"execution": {"state": EXEC_COMPLETED, "operationId": op_id}},
        ),
    )

    # Durable atomic execution claim BEFORE provider dispatch.
    # Unique (conversation_id, client_message_id) + claimToken ownership.
    claim_token = uuid.uuid4().hex
    claim = await append_standalone_message(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        body=StandaloneConversationMessageCreate(
            clientMessageId=asst_mid,
            role="assistant",
            content="…",
            metadata={
                "execution": {
                    "state": EXEC_PENDING,
                    "operationId": op_id,
                    "claimToken": claim_token,
                }
            },
        ),
    )
    raw_claim = await db.scalar(
        select(StandaloneConversationMessage).where(
            StandaloneConversationMessage.conversation_id == conversation_id,
            StandaloneConversationMessage.client_message_id == asst_mid,
        )
    )
    claim_meta: dict[str, Any] = {}
    if raw_claim is not None and isinstance(raw_claim.message_metadata, dict):
        claim_meta = raw_claim.message_metadata.get("execution") or {}
    if claim_meta.get("state") in {EXEC_COMPLETED, EXEC_FAILED, EXEC_UNCERTAIN}:
        return {
            "idempotent": True,
            "conversationId": str(conversation_id),
            "binding": binding,
            "userMessageId": user_mid,
            "assistantMessageId": asst_mid,
            "executionState": claim_meta.get("state"),
            "answer": claim_meta.get("payload") or {
                "status": claim_meta.get("status") or "answered",
                "assistantAnswer": (raw_claim.content if raw_claim else claim.content),
            },
            "activation": activation_isolation_snapshot(),
        }
    # Lost the insert race — another worker holds pending/completed claim.
    if claim_meta.get("claimToken") != claim_token:
        return {
            "idempotent": True,
            "conversationId": str(conversation_id),
            "binding": binding,
            "userMessageId": user_mid,
            "assistantMessageId": asst_mid,
            "executionState": claim_meta.get("state") or EXEC_PENDING,
            "answer": claim_meta.get("payload") or {
                "status": claim_meta.get("status") or "pending",
                "assistantAnswer": (raw_claim.content if raw_claim else "Yanıt hazırlanıyor…"),
            },
            "activation": activation_isolation_snapshot(),
        }

    claim_message_id = raw_claim.id if raw_claim is not None else None

    # Authoritative history from DB (exclude pending placeholder from provider ctx).
    raw_hist = await db.execute(
        select(StandaloneConversationMessage)
        .where(StandaloneConversationMessage.conversation_id == conversation_id)
        .order_by(StandaloneConversationMessage.sequence.asc())
    )
    history = _history_from_messages(list(raw_hist.scalars().all()))

    try:
        bound = await bind_yansi_v2_history(
            db, slug, int(publication_version), history
        )
    except ContinuationV2Error as exc:
        await _update_assistant_execution(
            db,
            message_id=claim_message_id,
            content="Yanıt oluşturulamadı.",
            state=EXEC_FAILED,
            operation_id=op_id,
            status=exc.code,
            payload=None,
        )
        _fail(exc.code, 409)
    if bound is None:
        await _update_assistant_execution(
            db,
            message_id=claim_message_id,
            content="Yanıt oluşturulamadı.",
            state=EXEC_FAILED,
            operation_id=op_id,
            status="publication_not_found",
            payload=None,
        )
        _fail("publication_not_found", 404)
    if bound.publication_version != int(publication_version):
        await _update_assistant_execution(
            db,
            message_id=claim_message_id,
            content="Yanıt oluşturulamadı.",
            state=EXEC_FAILED,
            operation_id=op_id,
            status="publication_version_mismatch",
            payload=None,
        )
        _fail("publication_version_mismatch", 409)
    if bound.contract_hash.lower() != str(binding["contractHash"]).lower():
        await _update_assistant_execution(
            db,
            message_id=claim_message_id,
            content="Yanıt oluşturulamadı.",
            state=EXEC_FAILED,
            operation_id=op_id,
            status="continuation_contract_hash_mismatch",
            payload=None,
        )
        _fail("continuation_contract_hash_mismatch", 409)

    # Provider execution — no open ORM transaction / row lock across the call.
    try:
        result = await answer_yansi_v2_continuation(
            db,
            q,
            bound,
            provider=provider,
            embedder=embedder,
            lexical_only=lexical_only,
            budget_user_id=str(user_id),
            budget_ip_hash=None,
            enforce_live_answer_budget=enforce_live_answer_budget,
            allow_flexible_fixture=allow_flexible_fixture,
            allow_adaptive_fixture=allow_adaptive_fixture,
        )
    except ContinuationV2Error as exc:
        await _update_assistant_execution(
            db,
            message_id=claim_message_id,
            content="Yanıt oluşturulamadı.",
            state=EXEC_FAILED,
            operation_id=op_id,
            status=exc.code,
            payload=None,
        )
        _fail(exc.code, 409)
    except Exception:
        await _update_assistant_execution(
            db,
            message_id=claim_message_id,
            content="Yanıt belirsiz kaldı.",
            state=EXEC_UNCERTAIN,
            operation_id=op_id,
            status="provider_uncertain",
            payload=None,
        )
        _fail("provider_uncertain", 409)

    status = str(result.get("status") or "")
    if status in {
        "budget_unavailable",
        "quota_user",
        "quota_anon",
        "quota_business",
        "budget_business",
        "budget_platform",
    }:
        exec_state = EXEC_FAILED
    elif status in {"answered", "no_information", "needs_clarification"}:
        exec_state = EXEC_COMPLETED
    elif status in {"flag_off", "retrieval_unavailable", "authorization_failed"}:
        exec_state = EXEC_FAILED
    else:
        # Conservative: unknown outcomes are uncertain — do not auto-retry paid work.
        exec_state = EXEC_UNCERTAIN

    safe = _public_safe_answer_payload(result)
    answer_text = str(safe.get("assistantAnswer") or "").strip() or "Yanıt alınamadı."

    asst_dto = await _update_assistant_execution(
        db,
        message_id=claim_message_id,
        content=answer_text[:8000],
        state=exec_state,
        operation_id=op_id,
        status=status,
        payload=safe,
    )

    return {
        "idempotent": False,
        "conversationId": str(conversation_id),
        "binding": binding,
        "userMessage": user_dto.model_dump(mode="json"),
        "assistantMessage": asst_dto.model_dump(mode="json"),
        "executionState": exec_state,
        "answer": {
            "status": status,
            "assistant_answer": answer_text,
            "reason": result.get("reason"),
            "display_sources": safe.get("displaySources") or [],
            "segments": safe.get("segments"),
            "attributions": safe.get("attributions"),
            "answerPolicyMode": safe.get("answerPolicyMode"),
            "responseContractVersion": safe.get("responseContractVersion"),
            "adaptiveRetrieval": safe.get("adaptiveRetrieval"),
            "publicationVersion": int(publication_version),
            "slug": str(slug).strip().lower(),
            "yansi_v2_grounded": True,
        },
        "activation": activation_isolation_snapshot(),
    }


def privacy_invariants() -> dict[str, Any]:
    return {
        "ownerOnlyAccess": True,
        "brandOwnersNoAutomaticAccess": True,
        "corporatePrincipalsDenied": True,
        "platformAdminFollowsExistingRules": True,
        "noAutomaticPublicSharing": True,
        "anonymousNoPermanentCrossDeviceStorage": True,
        "persistPublicSafeFieldsOnly": True,
    }
