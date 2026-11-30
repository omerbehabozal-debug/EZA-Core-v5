"""Authenticated personal Yansı V2 continuation persistence (07J).

Reuses ``StandaloneConversation`` / ``StandaloneConversationMessage`` — no
parallel chat store. Published Yansı content stays immutable; personal threads
bind to one sealed publication version via ``tree_metadata``.

Activation: ``YANSI_PERSONAL_CONTINUATION_PERSISTENCE_ENABLED=False``.
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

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

# Bounded reclaim window for abandoned pending claims (worker crash / lost response).
PENDING_STALE_SECONDS = 90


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


def _question_sha256(question: str) -> str:
    return hashlib.sha256(question.encode("utf-8")).hexdigest()


def build_operation_identity(
    *,
    user_id: UUID | str,
    conversation_id: UUID | str,
    publication_version: int,
    contract_hash: str,
    user_message_id: str,
    assistant_message_id: str,
    question: str,
    operation_id: str,
) -> dict[str, Any]:
    """Immutable binding for one logical personal-continuation operation."""
    return {
        "userId": str(user_id),
        "conversationId": str(conversation_id),
        "publicationVersion": int(publication_version),
        "contractHash": str(contract_hash).lower(),
        "userMessageId": str(user_message_id).strip(),
        "assistantMessageId": str(assistant_message_id).strip(),
        "questionSha256": _question_sha256(question),
        "operationId": str(operation_id).strip(),
    }


def _identity_conflict(existing: dict[str, Any] | None, expected: dict[str, Any]) -> str | None:
    """Return a conflict code when a durable identity disagrees with this request."""
    if not isinstance(existing, dict):
        return None
    checks = (
        ("userId", "operation_user_conflict"),
        ("conversationId", "operation_conversation_conflict"),
        ("publicationVersion", "operation_publication_conflict"),
        ("contractHash", "operation_contract_conflict"),
        ("userMessageId", "operation_user_message_conflict"),
        ("assistantMessageId", "operation_assistant_message_conflict"),
        ("questionSha256", "operation_question_conflict"),
        ("operationId", "operation_id_conflict"),
    )
    for key, code in checks:
        left = existing.get(key)
        right = expected.get(key)
        if left is None or right is None:
            continue
        if key == "publicationVersion":
            try:
                if int(left) != int(right):
                    return code
            except (TypeError, ValueError):
                return code
            continue
        # Message / operation identifiers are exact (DB identity semantics).
        if key in {
            "userMessageId",
            "assistantMessageId",
            "operationId",
            "userId",
            "conversationId",
        }:
            if str(left) != str(right):
                return code
            continue
        # Hashes remain case-insensitive.
        if str(left).strip().lower() != str(right).strip().lower():
            return code
    return None


def _explicitly_undispatched(execution: dict[str, Any]) -> bool:
    """Only an explicit False dispatchBoundary may be safely reclaimed."""
    return execution.get("dispatchBoundary") is False


def _dispatch_marker_missing(execution: dict[str, Any]) -> bool:
    return "dispatchBoundary" not in execution


async def _cas_claim_transition(
    db: AsyncSession,
    *,
    message_id: UUID,
    expect_claim_token: str | None,
    expect_state: str | None,
    expect_dispatch_boundary: bool | None,
    patch: dict[str, Any],
) -> bool:
    """Atomically update claim execution when expected token/state/marker match.

    Locks the message row (FOR UPDATE), re-checks expectations at the write
    boundary, applies ``patch`` into execution metadata, and commits.
    Returns False when the compare fails (another worker won).
    """
    row = await db.scalar(
        select(StandaloneConversationMessage)
        .where(StandaloneConversationMessage.id == message_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        return False
    # Force a DB round-trip so another session's commit is visible at the write boundary.
    await db.refresh(row, with_for_update=True)
    meta = dict(row.message_metadata) if isinstance(row.message_metadata, dict) else {}
    execution = dict(meta.get("execution") or {})
    if expect_claim_token is not None and execution.get("claimToken") != expect_claim_token:
        await db.rollback()
        return False
    if expect_state is not None and execution.get("state") != expect_state:
        await db.rollback()
        return False
    if expect_dispatch_boundary is not None:
        if execution.get("dispatchBoundary") is not expect_dispatch_boundary:
            await db.rollback()
            return False
    execution.update(patch)
    if "claimToken" in patch:
        execution["claimToken"] = patch["claimToken"]
    row.message_metadata = {**meta, "execution": execution}
    flag_modified(row, "message_metadata")
    if isinstance(patch.get("_content"), str):
        row.content = patch["_content"]
    await db.commit()
    return True


async def _load_message_execution_snapshot(
    db: AsyncSession,
    message_id: UUID,
) -> dict[str, Any] | None:
    """Reload authoritative message state after a rollback-producing CAS miss.

    Never read attributes from an expired ORM instance — always issue a fresh
    async SELECT and copy immutable scalars into a plain dict.
    """
    row = await db.scalar(
        select(StandaloneConversationMessage)
        .where(StandaloneConversationMessage.id == message_id)
        .execution_options(populate_existing=True)
    )
    if row is None:
        return None
    meta = dict(row.message_metadata) if isinstance(row.message_metadata, dict) else {}
    execution = dict(meta.get("execution") or {})
    return {
        "id": row.id,
        "content": str(row.content or ""),
        "client_message_id": row.client_message_id,
        "execution": execution,
    }


def _controlled_operation_response(
    *,
    snapshot: dict[str, Any] | None,
    conversation_id: UUID,
    binding: dict[str, Any],
    user_mid: str,
    asst_mid: str,
    op_id: str,
) -> dict[str, Any]:
    """Build a controlled idempotent response from a fresh snapshot (no ORM)."""
    execution = (
        snapshot.get("execution") if isinstance(snapshot, dict) else None
    ) or {}
    state = str(execution.get("state") or EXEC_PENDING)
    content = ""
    if isinstance(snapshot, dict):
        content = str(snapshot.get("content") or "")
    payload = execution.get("payload")
    if state == EXEC_COMPLETED:
        answer = payload if isinstance(payload, dict) else {
            "status": execution.get("status") or "answered",
            "assistantAnswer": content or "Yanıt alındı.",
        }
    elif state == EXEC_FAILED:
        answer = payload if isinstance(payload, dict) else {
            "status": execution.get("status") or "failed",
            "assistantAnswer": content or "Yanıt oluşturulamadı.",
        }
    elif state == EXEC_UNCERTAIN:
        answer = {
            "status": execution.get("status") or "provider_uncertain",
            "assistantAnswer": content or "Yanıt belirsiz kaldı.",
        }
    else:
        state = EXEC_PENDING
        answer = {
            "status": "pending",
            "assistantAnswer": content or "Yanıt hazırlanıyor…",
        }
    return {
        "idempotent": True,
        "conversationId": str(conversation_id),
        "binding": binding,
        "userMessageId": user_mid,
        "assistantMessageId": asst_mid,
        "operationId": op_id,
        "executionState": state,
        "answer": answer,
        "activation": activation_isolation_snapshot(),
    }


async def _response_after_lost_claim(
    db: AsyncSession,
    *,
    message_id: UUID | None,
    conversation_id: UUID,
    binding: dict[str, Any],
    user_mid: str,
    asst_mid: str,
    op_id: str,
) -> dict[str, Any]:
    """After a failed CAS / claim-lost path: reload and return controlled result."""
    snapshot = None
    if message_id is not None:
        snapshot = await _load_message_execution_snapshot(db, message_id)
    return _controlled_operation_response(
        snapshot=snapshot,
        conversation_id=conversation_id,
        binding=binding,
        user_mid=user_mid,
        asst_mid=asst_mid,
        op_id=op_id,
    )


def _pending_is_stale(execution: dict[str, Any], row: StandaloneConversationMessage) -> bool:
    raw = execution.get("pendingSince") or getattr(row, "created_at", None)
    if raw is None:
        return False
    if isinstance(raw, datetime):
        started = raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    else:
        try:
            started = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            if started.tzinfo is None:
                started = started.replace(tzinfo=timezone.utc)
        except ValueError:
            return False
    age = (datetime.now(timezone.utc) - started).total_seconds()
    return age >= PENDING_STALE_SECONDS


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
            "operationId": execution.get("operationId"),
            "identity": execution.get("identity"),
            "dispatchBoundary": execution.get("dispatchBoundary"),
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
    claim_token: str | None = None,
    expect_state: str | None = EXEC_PENDING,
) -> StandaloneConversationMessageDTO:
    """Finalize a pending assistant claim via locked compare-and-set."""
    if message_id is None:
        raise PersonalContinuationError("execution_claim_missing", 409)
    row = await db.scalar(
        select(StandaloneConversationMessage)
        .where(StandaloneConversationMessage.id == message_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise PersonalContinuationError("execution_claim_missing", 409)
    await db.refresh(row, with_for_update=True)
    meta = row.message_metadata if isinstance(row.message_metadata, dict) else {}
    execution = dict(meta.get("execution") or {})
    if claim_token is not None and execution.get("claimToken") != claim_token:
        await db.rollback()
        raise PersonalContinuationError("execution_claim_lost", 409)
    if expect_state is not None and execution.get("state") != expect_state:
        # Already finalized by another worker — treat as lost claim.
        await db.rollback()
        raise PersonalContinuationError("execution_claim_lost", 409)
    prior_identity = execution.get("identity")
    execution.update({
        "state": state,
        "operationId": operation_id,
        "status": status,
        "payload": payload,
    })
    if isinstance(prior_identity, dict):
        execution["identity"] = prior_identity
    if claim_token is not None:
        execution["claimToken"] = claim_token
    row.content = content
    row.message_metadata = {**meta, "execution": execution}
    flag_modified(row, "message_metadata")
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
    if user_mid == asst_mid:
        _fail("operation_message_id_collision", 409)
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
    identity = build_operation_identity(
        user_id=user_id,
        conversation_id=conversation_id,
        publication_version=int(publication_version),
        contract_hash=str(binding["contractHash"]),
        user_message_id=user_mid,
        assistant_message_id=asst_mid,
        question=q,
        operation_id=op_id,
    )

    # Conversation-scoped lock: operation-id conflict check is atomic with claim insert.
    conv_row = await db.scalar(
        select(StandaloneConversation)
        .where(
            StandaloneConversation.id == conversation_id,
            StandaloneConversation.user_id == user_id,
            StandaloneConversation.deleted_at.is_(None),
        )
        .with_for_update()
    )
    if conv_row is None:
        _fail("conversation_not_found", 404)

    prior_rows = list(
        (
            await db.execute(
                select(StandaloneConversationMessage)
                .where(StandaloneConversationMessage.conversation_id == conversation_id)
                .order_by(StandaloneConversationMessage.sequence.asc())
            )
        ).scalars().all()
    )
    for row in prior_rows:
        meta = row.message_metadata if isinstance(row.message_metadata, dict) else {}
        execution = meta.get("execution") if isinstance(meta.get("execution"), dict) else {}
        prior_identity = execution.get("identity") if isinstance(execution.get("identity"), dict) else None
        if prior_identity and str(prior_identity.get("operationId") or "") == op_id:
            conflict = _identity_conflict(prior_identity, identity)
            if conflict:
                _fail(conflict, 409)

    prior_asst = next(
        (r for r in prior_rows if r.client_message_id == asst_mid and r.role == "assistant"),
        None,
    )
    if prior_asst is not None:
        meta = prior_asst.message_metadata if isinstance(prior_asst.message_metadata, dict) else {}
        execution = meta.get("execution") if isinstance(meta.get("execution"), dict) else {}
        state = execution.get("state") or EXEC_COMPLETED
        prior_identity = execution.get("identity") if isinstance(execution.get("identity"), dict) else None
        conflict = _identity_conflict(prior_identity, identity)
        if conflict:
            _fail(conflict, 409)
        prior_op = str(execution.get("operationId") or "")
        if state in {EXEC_COMPLETED, EXEC_FAILED, EXEC_UNCERTAIN}:
            # Same logical operation → idempotent replay; otherwise ID is occupied.
            same_op = prior_op == op_id or (
                isinstance(prior_identity, dict)
                and str(prior_identity.get("operationId") or "") == op_id
                and _identity_conflict(prior_identity, identity) is None
            )
            if not same_op:
                _fail("operation_assistant_message_conflict", 409)
            return {
                "idempotent": True,
                "conversationId": str(conversation_id),
                "binding": binding,
                "userMessageId": user_mid,
                "assistantMessageId": asst_mid,
                "operationId": op_id,
                "executionState": state,
                "answer": execution.get("payload") or {
                    "status": execution.get("status") or "answered",
                    "assistantAnswer": prior_asst.content,
                },
                "activation": activation_isolation_snapshot(),
            }
        if state == EXEC_PENDING and not _pending_is_stale(execution, prior_asst):
            return {
                "idempotent": True,
                "conversationId": str(conversation_id),
                "binding": binding,
                "userMessageId": user_mid,
                "assistantMessageId": asst_mid,
                "operationId": op_id,
                "executionState": EXEC_PENDING,
                "answer": execution.get("payload") or {
                    "status": "pending",
                    "assistantAnswer": prior_asst.content or "Yanıt hazırlanıyor…",
                },
                "activation": activation_isolation_snapshot(),
            }
        # Historical pending without an explicit dispatch marker → uncertain.
        # Stale pending after dispatch boundary → uncertain. Never redispatch.
        if state == EXEC_PENDING and _pending_is_stale(execution, prior_asst):
            if (
                _dispatch_marker_missing(execution)
                or bool(execution.get("dispatchBoundary"))
            ):
                await _update_assistant_execution(
                    db,
                    message_id=prior_asst.id,
                    content="Yanıt belirsiz kaldı.",
                    state=EXEC_UNCERTAIN,
                    operation_id=op_id,
                    status="provider_uncertain",
                    payload=None,
                    claim_token=execution.get("claimToken"),
                )
                return {
                    "idempotent": True,
                    "conversationId": str(conversation_id),
                    "binding": binding,
                    "userMessageId": user_mid,
                    "assistantMessageId": asst_mid,
                    "operationId": op_id,
                    "executionState": EXEC_UNCERTAIN,
                    "answer": {
                        "status": "provider_uncertain",
                        "assistantAnswer": "Yanıt belirsiz kaldı.",
                    },
                    "activation": activation_isolation_snapshot(),
                }
        # Stale pending with explicit dispatchBoundary=False may be reclaimed below.

    prior_user = next(
        (r for r in prior_rows if r.client_message_id == user_mid and r.role == "user"),
        None,
    )
    if prior_user is not None:
        if str(prior_user.content or "").strip() != q[:8000]:
            _fail("operation_question_conflict", 409)
        user_meta = prior_user.message_metadata if isinstance(prior_user.message_metadata, dict) else {}
        user_exec = user_meta.get("execution") if isinstance(user_meta.get("execution"), dict) else {}
        user_identity = user_exec.get("identity") if isinstance(user_exec.get("identity"), dict) else None
        conflict = _identity_conflict(user_identity, identity)
        if conflict:
            _fail(conflict, 409)

    # Cross-role occupancy: message ids must not collide with any other role.
    for row in prior_rows:
        if row.client_message_id == user_mid and row.role != "user":
            _fail("client_message_id_role_conflict", 409)
        if row.client_message_id == asst_mid and row.role != "assistant":
            _fail("client_message_id_role_conflict", 409)

    pending_since = datetime.now(timezone.utc).isoformat()
    claim_token = uuid.uuid4().hex
    creating_new_claim = prior_asst is None
    try:
        if creating_new_claim:
            # Atomic: user + assistant claim in one transaction (no mid-insert commit).
            user_dto = await append_standalone_message(
                db,
                user_id=user_id,
                conversation_id=conversation_id,
                body=StandaloneConversationMessageCreate(
                    clientMessageId=user_mid,
                    role="user",
                    content=q[:8000],
                    metadata={
                        "execution": {
                            "state": EXEC_COMPLETED,
                            "operationId": op_id,
                            "identity": identity,
                        }
                    },
                ),
                commit=False,
            )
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
                            "pendingSince": pending_since,
                            "dispatchBoundary": False,
                            "identity": identity,
                        }
                    },
                ),
                commit=False,
            )
            await db.commit()
        else:
            # Existing user/assistant rows — reclaim path below; keep user dto shape.
            if prior_user is None:
                user_dto = await append_standalone_message(
                    db,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    body=StandaloneConversationMessageCreate(
                        clientMessageId=user_mid,
                        role="user",
                        content=q[:8000],
                        metadata={
                            "execution": {
                                "state": EXEC_COMPLETED,
                                "operationId": op_id,
                                "identity": identity,
                            }
                        },
                    ),
                    commit=False,
                )
                await db.commit()
            else:
                user_dto = StandaloneConversationMessageDTO(
                    id=str(prior_user.id),
                    clientMessageId=prior_user.client_message_id,
                    role=prior_user.role,  # type: ignore[arg-type]
                    content=prior_user.content,
                    sequence=int(prior_user.sequence),
                    createdAt=(
                        prior_user.created_at.isoformat() if prior_user.created_at else ""
                    ),
                )
    except Exception:
        await db.rollback()
        raise

    raw_claim = await db.scalar(
        select(StandaloneConversationMessage).where(
            StandaloneConversationMessage.conversation_id == conversation_id,
            StandaloneConversationMessage.client_message_id == asst_mid,
        )
    )
    # Immutable identifiers captured before any rollback-producing helper.
    claim_row_id: UUID | None = (
        UUID(str(raw_claim.id)) if raw_claim is not None else None
    )
    claim_content_snapshot = (
        str(raw_claim.content or "") if raw_claim is not None else ""
    )
    claim_meta: dict[str, Any] = {}
    if raw_claim is not None and isinstance(raw_claim.message_metadata, dict):
        claim_meta = dict(raw_claim.message_metadata.get("execution") or {})
    claim_identity = (
        claim_meta.get("identity") if isinstance(claim_meta.get("identity"), dict) else None
    )
    conflict = _identity_conflict(claim_identity, identity)
    if conflict:
        _fail(conflict, 409)
    if claim_meta.get("state") in {EXEC_COMPLETED, EXEC_FAILED, EXEC_UNCERTAIN}:
        return {
            "idempotent": True,
            "conversationId": str(conversation_id),
            "binding": binding,
            "userMessageId": user_mid,
            "assistantMessageId": asst_mid,
            "operationId": op_id,
            "executionState": claim_meta.get("state"),
            "answer": claim_meta.get("payload") or {
                "status": claim_meta.get("status") or "answered",
                "assistantAnswer": claim_content_snapshot or "Yanıt alındı.",
            },
            "activation": activation_isolation_snapshot(),
        }
    if claim_meta.get("claimToken") != claim_token:
        if (
            claim_meta.get("state") == EXEC_PENDING
            and claim_row_id is not None
            and raw_claim is not None
            and _pending_is_stale(claim_meta, raw_claim)
            and _explicitly_undispatched(claim_meta)
        ):
            old_token = claim_meta.get("claimToken")
            won = await _cas_claim_transition(
                db,
                message_id=claim_row_id,
                expect_claim_token=str(old_token) if old_token else None,
                expect_state=EXEC_PENDING,
                expect_dispatch_boundary=False,
                patch={
                    "claimToken": claim_token,
                    "pendingSince": pending_since,
                    "operationId": op_id,
                    "identity": identity,
                    "reclaimed": True,
                    "dispatchBoundary": False,
                    "priorClaimToken": old_token,
                    "state": EXEC_PENDING,
                },
            )
            if not won:
                # CAS rolled back — use only the captured UUID, never expired ORM.
                return await _response_after_lost_claim(
                    db,
                    message_id=claim_row_id,
                    conversation_id=conversation_id,
                    binding=binding,
                    user_mid=user_mid,
                    asst_mid=asst_mid,
                    op_id=op_id,
                )
            claim_meta = {
                **claim_meta,
                "claimToken": claim_token,
                "dispatchBoundary": False,
                "state": EXEC_PENDING,
            }
        elif (
            claim_meta.get("state") == EXEC_PENDING
            and claim_row_id is not None
            and (
                bool(claim_meta.get("dispatchBoundary"))
                or _dispatch_marker_missing(claim_meta)
            )
        ):
            try:
                await _update_assistant_execution(
                    db,
                    message_id=claim_row_id,
                    content="Yanıt belirsiz kaldı.",
                    state=EXEC_UNCERTAIN,
                    operation_id=op_id,
                    status="provider_uncertain",
                    payload=None,
                    claim_token=claim_meta.get("claimToken"),
                )
            except PersonalContinuationError as exc:
                if exc.code != "execution_claim_lost":
                    raise
                return await _response_after_lost_claim(
                    db,
                    message_id=claim_row_id,
                    conversation_id=conversation_id,
                    binding=binding,
                    user_mid=user_mid,
                    asst_mid=asst_mid,
                    op_id=op_id,
                )
            return await _response_after_lost_claim(
                db,
                message_id=claim_row_id,
                conversation_id=conversation_id,
                binding=binding,
                user_mid=user_mid,
                asst_mid=asst_mid,
                op_id=op_id,
            )
        else:
            # Snapshot content before any further session work can expire the row.
            safe_content = "Yanıt hazırlanıyor…"
            safe_payload = claim_meta.get("payload")
            safe_state = claim_meta.get("state") or EXEC_PENDING
            safe_status = claim_meta.get("status") or "pending"
            if claim_row_id is not None:
                snap = await _load_message_execution_snapshot(db, claim_row_id)
                if snap is not None:
                    return _controlled_operation_response(
                        snapshot=snap,
                        conversation_id=conversation_id,
                        binding=binding,
                        user_mid=user_mid,
                        asst_mid=asst_mid,
                        op_id=op_id,
                    )
            return {
                "idempotent": True,
                "conversationId": str(conversation_id),
                "binding": binding,
                "userMessageId": user_mid,
                "assistantMessageId": asst_mid,
                "operationId": op_id,
                "executionState": safe_state,
                "answer": safe_payload if isinstance(safe_payload, dict) else {
                    "status": safe_status,
                    "assistantAnswer": safe_content,
                },
                "activation": activation_isolation_snapshot(),
            }

    claim_message_id = claim_row_id
    # Release conversation lock before external provider work.
    await db.commit()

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
            claim_token=claim_token,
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
            claim_token=claim_token,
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
            claim_token=claim_token,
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
            claim_token=claim_token,
        )
        _fail("continuation_contract_hash_mismatch", 409)

    # Persist dispatch authorization before external provider execution (CAS).
    if claim_message_id is not None:
        authorized = await _cas_claim_transition(
            db,
            message_id=claim_message_id,
            expect_claim_token=claim_token,
            expect_state=EXEC_PENDING,
            expect_dispatch_boundary=False,
            patch={
                "dispatchBoundary": True,
                "state": EXEC_PENDING,
                "claimToken": claim_token,
                "operationId": op_id,
            },
        )
        if not authorized:
            # Another worker owns the claim — controlled response, no provider call.
            return await _response_after_lost_claim(
                db,
                message_id=claim_message_id,
                conversation_id=conversation_id,
                binding=binding,
                user_mid=user_mid,
                asst_mid=asst_mid,
                op_id=op_id,
            )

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
            claim_token=claim_token,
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
            claim_token=claim_token,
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

    try:
        asst_dto = await _update_assistant_execution(
            db,
            message_id=claim_message_id,
            content=answer_text[:8000],
            state=exec_state,
            operation_id=op_id,
            status=status,
            payload=safe,
            claim_token=claim_token,
        )
    except PersonalContinuationError as exc:
        if exc.code != "execution_claim_lost":
            raise
        return await _response_after_lost_claim(
            db,
            message_id=claim_message_id,
            conversation_id=conversation_id,
            binding=binding,
            user_mid=user_mid,
            asst_mid=asst_mid,
            op_id=op_id,
        )

    return {
        "idempotent": False,
        "conversationId": str(conversation_id),
        "binding": binding,
        "userMessage": user_dto.model_dump(mode="json"),
        "assistantMessage": asst_dto.model_dump(mode="json"),
        "userMessageId": user_mid,
        "assistantMessageId": asst_mid,
        "operationId": op_id,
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
