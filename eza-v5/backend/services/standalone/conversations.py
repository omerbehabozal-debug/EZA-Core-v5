# -*- coding: utf-8 -*-
"""Standalone conversation persistence — Phase 8.8G-1."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, List, Optional
from uuid import UUID

from fastapi import HTTPException, status
from pydantic import ValidationError
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.core.schemas.standalone_conversations import (
    DEFAULT_CONVERSATION_LIST_LIMIT,
    MAX_CONVERSATION_LIST_LIMIT,
    MAX_CONVERSATION_LIST_OFFSET,
    StandaloneConversationCreate,
    StandaloneConversationDetail,
    StandaloneConversationListItem,
    StandaloneConversationListPage,
    StandaloneConversationMessageCreate,
    StandaloneConversationMessageDTO,
    StandaloneConversationPatch,
)
from backend.models.standalone_conversations import (
    CONVERSATION_TYPES,
    MESSAGE_ROLES,
    StandaloneConversation,
    StandaloneConversationMessage,
)
from backend.services.standalone.group_id import (
    parse_optional_group_uuid,
    resolve_optional_owned_group_id,
)
from backend.services.standalone.metadata_security import reject_forbidden_metadata
from backend.services.standalone.persistence_limits import validate_bounded_json
from backend.services.standalone.yansi_preparations import (
    preparation_flags_for_conversations,
    soft_delete_preparations_for_conversation,
)
from backend.services.conversation_tree.groups import (
    ConversationGroupNotFoundError,
    get_owned_conversation_group,
)


class StandaloneConversationNotFoundError(Exception):
    """Raised when a conversation is absent or not owned by the caller."""


DEFAULT_UNINITIALIZED_TITLE = "Yeni sohbet"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    return dt.isoformat()


def _conversation_to_list_item(
    row: StandaloneConversation,
    *,
    has_ready_yansi: bool = False,
    published_yansi_slug: Optional[str] = None,
) -> StandaloneConversationListItem:
    return StandaloneConversationListItem(
        id=str(row.id),
        clientConversationId=row.client_conversation_id,
        title=row.title,
        preview=row.preview,
        conversationType=row.conversation_type,  # type: ignore[arg-type]
        sourceYansiSlug=row.source_yansi_slug,
        messageCount=row.message_count or 0,
        createdAt=_iso(row.created_at) or _utcnow().isoformat(),
        updatedAt=_iso(row.updated_at),
        lastMessageAt=_iso(row.last_message_at),
        archived=row.archived_at is not None,
        pinned=bool(row.pinned),
        titlePinned=bool(row.title_pinned),
        groupId=str(row.group_id) if row.group_id else None,
        conversationSceneUrl=row.conversation_scene_url,
        conversationSceneSource=row.conversation_scene_source,
        conversationSceneSlug=row.conversation_scene_slug,
        hasReadyYansi=has_ready_yansi,
        publishedYansiSlug=published_yansi_slug,
        yansiIdentityGenerationId=row.yansi_identity_generation_id,
    )


def _message_to_dto(row: StandaloneConversationMessage) -> StandaloneConversationMessageDTO:
    from backend.services.standalone.message_evaluation import evaluation_fields_from_metadata

    eval_fields = evaluation_fields_from_metadata(row.message_metadata)
    return StandaloneConversationMessageDTO(
        id=str(row.id),
        clientMessageId=row.client_message_id,
        role=row.role,  # type: ignore[arg-type]
        content=row.content,
        sequence=row.sequence,
        createdAt=_iso(row.created_at) or _utcnow().isoformat(),
        userScore=eval_fields.get("userScore"),
        assistantScore=eval_fields.get("assistantScore"),
        behavioral=eval_fields.get("behavioral"),
        safety=eval_fields.get("safety"),
    )


async def update_standalone_message_evaluation(
    db: AsyncSession,
    *,
    user_id: UUID,
    conversation_id: UUID,
    client_message_id: str,
    evaluation: dict[str, Any] | None,
) -> StandaloneConversationMessageDTO | None:
    """
    Merge whitelist evaluation fields into the exact message row
    (conversation_id + client_message_id). No duplicate rows.
    Fail-soft: returns None if row missing or metadata cannot be stored.
    """
    from backend.services.standalone.message_evaluation import (
        merge_evaluation_into_metadata,
        try_prepare_persisted_metadata,
    )

    client_id = (client_message_id or "").strip()
    if not client_id or not evaluation:
        return None

    prepared = try_prepare_persisted_metadata(evaluation)
    if not prepared:
        return None

    try:
        conv = await _get_owned_conversation(
            db,
            user_id=user_id,
            conversation_id=conversation_id,
        )
    except StandaloneConversationNotFoundError:
        return None

    result = await db.execute(
        select(StandaloneConversationMessage).where(
            StandaloneConversationMessage.conversation_id == conv.id,
            StandaloneConversationMessage.client_message_id == client_id,
        )
    )
    row = result.scalar_one_or_none()
    if row is None:
        return None

    merged = merge_evaluation_into_metadata(row.message_metadata, prepared)
    final_meta = try_prepare_persisted_metadata(merged)
    if final_meta is None:
        return _message_to_dto(row)

    row.message_metadata = final_meta
    try:
        await db.commit()
        await db.refresh(row)
    except Exception:
        await db.rollback()
        return None
    return _message_to_dto(row)


def _active_conversation_filters(user_id: UUID, *, include_archived: bool = False):
    filters = [
        StandaloneConversation.user_id == user_id,
        StandaloneConversation.deleted_at.is_(None),
    ]
    if not include_archived:
        filters.append(StandaloneConversation.archived_at.is_(None))
    return filters


async def _get_owned_conversation(
    db: AsyncSession,
    *,
    user_id: UUID,
    conversation_id: UUID,
    for_update: bool = False,
) -> StandaloneConversation:
    query = (
        select(StandaloneConversation)
        .where(
            StandaloneConversation.id == conversation_id,
            StandaloneConversation.user_id == user_id,
            StandaloneConversation.deleted_at.is_(None),
        )
    )
    if for_update:
        query = query.with_for_update()
    result = await db.execute(query)
    row = result.scalar_one_or_none()
    if row is None:
        raise StandaloneConversationNotFoundError()
    return row


async def list_standalone_conversations(
    db: AsyncSession,
    *,
    user_id: UUID,
    limit: int = DEFAULT_CONVERSATION_LIST_LIMIT,
    offset: int = 0,
) -> StandaloneConversationListPage:
    if limit < 1 or limit > MAX_CONVERSATION_LIST_LIMIT:
        raise HTTPException(status_code=422, detail="invalid_list_limit")
    if offset < 0 or offset > MAX_CONVERSATION_LIST_OFFSET:
        raise HTTPException(status_code=422, detail="invalid_list_offset")

    filters = _active_conversation_filters(user_id)
    total_result = await db.execute(
        select(func.count()).select_from(StandaloneConversation).where(*filters)
    )
    total = int(total_result.scalar_one() or 0)

    query = (
        select(StandaloneConversation)
        .where(*filters)
        .order_by(
            StandaloneConversation.last_message_at.desc().nullslast(),
            StandaloneConversation.updated_at.desc().nullslast(),
            StandaloneConversation.created_at.desc(),
            StandaloneConversation.id.desc(),
        )
        .offset(offset)
        .limit(limit)
    )
    result = await db.execute(query)
    rows = list(result.scalars().all())
    flags = await preparation_flags_for_conversations(
        db,
        user_id=user_id,
        conversation_ids=[row.id for row in rows],
    )
    items: List[StandaloneConversationListItem] = []
    for row in rows:
        has_ready, published_slug = flags.get(row.id, (False, None))
        items.append(
            _conversation_to_list_item(
                row,
                has_ready_yansi=has_ready,
                published_yansi_slug=published_slug,
            )
        )
    return StandaloneConversationListPage(
        items=items,
        limit=limit,
        offset=offset,
        total=total,
        hasMore=(offset + len(items)) < total,
    )


async def get_standalone_conversation_detail(
    db: AsyncSession,
    *,
    user_id: UUID,
    conversation_id: UUID,
) -> StandaloneConversationDetail:
    conv = await _get_owned_conversation(db, user_id=user_id, conversation_id=conversation_id)
    if conv.archived_at is not None:
        raise StandaloneConversationNotFoundError()

    msg_result = await db.execute(
        select(StandaloneConversationMessage)
        .where(StandaloneConversationMessage.conversation_id == conv.id)
        .order_by(StandaloneConversationMessage.sequence.asc())
    )
    raw_messages = list(msg_result.scalars().all())
    messages = [_message_to_dto(row) for row in raw_messages]
    flags = await preparation_flags_for_conversations(
        db,
        user_id=user_id,
        conversation_ids=[conv.id],
    )
    has_ready, published_slug = flags.get(conv.id, (False, None))
    detail = _conversation_to_list_item(
        conv,
        has_ready_yansi=has_ready,
        published_yansi_slug=published_slug,
    )
    replay_context = None
    replay_unavailable = False
    selection = (conv.tree_metadata or {}).get("publicReplaySelection")
    if selection:
        from backend.core.schemas.mirror_sohbet import PublicReplaySelection
        from backend.services.mirror_network.public_replay_continuation import resolve_public_replay_context
        try:
            replay_context = await resolve_public_replay_context(db, PublicReplaySelection.model_validate(selection))
        except HTTPException as exc:
            if exc.status_code not in (404, 403, 413, 422):
                raise
            replay_unavailable = True
        except ValidationError:
            replay_unavailable = True
    publisher = replay_context.get("businessPublisher") if isinstance(replay_context, dict) else None
    business_id = publisher.get("businessId") if isinstance(publisher, dict) else None
    if business_id:
        from backend.services.business_yansi.studio_media import recall_media
        restored = []
        for row, message in zip(raw_messages, messages):
            stored = row.message_metadata if isinstance(row.message_metadata, dict) else {}
            asset_ids = stored.get("businessMediaAssetIds") if row.role == "assistant" else None
            if isinstance(asset_ids, list) and asset_ids:
                shown = await recall_media(db, business_id, asset_ids)
                if shown:
                    message = message.model_validate({**message.model_dump(), "businessMedia": shown})
            restored.append(message)
        messages = restored
    return StandaloneConversationDetail(**detail.model_dump(), messages=messages,
                                        publicReplayContext=replay_context, publicReplayUnavailable=replay_unavailable)


async def upsert_standalone_conversation(
    db: AsyncSession,
    *,
    user_id: UUID,
    body: StandaloneConversationCreate,
) -> StandaloneConversationListItem:
    if body.conversationType not in CONVERSATION_TYPES:
        raise HTTPException(status_code=422, detail="invalid_conversation_type")

    reject_forbidden_metadata(body.treeMetadata, field_name="tree_metadata")
    validate_bounded_json(body.treeMetadata, field_name="tree_metadata")
    from backend.services.mirror.durable_journey_generation_proof import (
        strip_client_generation_proof_namespace,
    )

    # Client must never forge server-authored generation proofs in tree_metadata.
    safe_tree_metadata = strip_client_generation_proof_namespace(body.treeMetadata)
    safe_tree_metadata = dict(safe_tree_metadata or {})
    # Reserved key may only be set through the validated reference contract.
    safe_tree_metadata.pop("publicReplaySelection", None)

    client_id = body.clientConversationId.strip()
    if not client_id:
        raise HTTPException(status_code=400, detail="client_conversation_id_required")

    existing = await db.execute(
        select(StandaloneConversation).where(
            StandaloneConversation.user_id == user_id,
            StandaloneConversation.client_conversation_id == client_id,
            StandaloneConversation.deleted_at.is_(None),
        )
    )
    found = existing.scalar_one_or_none()
    if found is not None:
        return _conversation_to_list_item(found)

    if body.publicReplaySelection is not None:
        from backend.services.mirror_network.public_replay_continuation import resolve_public_replay_context
        selection = body.publicReplaySelection
        if body.conversationType != "continuation" or body.sourceYansiSlug != selection.slug:
            raise HTTPException(422, detail={"code": "public_replay_source_mismatch"})
        await resolve_public_replay_context(db, selection)
        safe_tree_metadata["publicReplaySelection"] = selection.model_dump()

    # Phase 8.8G-5.2 / 5.3.1 — optional group metadata must not block create.
    # Malformed or non-owned UUID → null (no existence leak).
    group_uuid, _outcome = await resolve_optional_owned_group_id(
        db, user_id=user_id, raw=body.groupId
    )

    now = _utcnow()
    row = StandaloneConversation(
        user_id=user_id,
        client_conversation_id=client_id,
        title=body.title.strip() if body.title else None,
        preview=body.preview,
        conversation_type=body.conversationType,
        parent_client_conversation_id=body.parentClientConversationId,
        source_yansi_slug=(body.sourceYansiSlug or "").strip().lower() or None,
        group_id=group_uuid,
        tree_metadata=safe_tree_metadata,
        conversation_scene_url=body.conversationSceneUrl,
        conversation_scene_source=body.conversationSceneSource,
        conversation_scene_slug=body.conversationSceneSlug,
        title_pinned=body.titlePinned,
        pinned=body.pinned,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        retry = await db.execute(
            select(StandaloneConversation).where(
                StandaloneConversation.user_id == user_id,
                StandaloneConversation.client_conversation_id == client_id,
                StandaloneConversation.deleted_at.is_(None),
            )
        )
        found = retry.scalar_one_or_none()
        if found is None:
            raise
        return _conversation_to_list_item(found)

    await db.refresh(row)
    return _conversation_to_list_item(row)


async def patch_standalone_conversation(
    db: AsyncSession,
    *,
    user_id: UUID,
    conversation_id: UUID,
    body: StandaloneConversationPatch,
) -> StandaloneConversationListItem:
    now = _utcnow()

    yansi_gen_in_set = "yansiIdentityGenerationId" in body.model_fields_set
    expected_in_set = "expectedYansiIdentityGenerationId" in body.model_fields_set
    new_yansi_gen = (
        (body.yansiIdentityGenerationId or "").strip() if yansi_gen_in_set else ""
    )

    if body.initializeTitleOnly:
        derived = (body.title or "").strip()
        if not derived:
            raise HTTPException(status_code=422, detail="title_required")
        if (
            body.titlePinned is not None
            or body.pinned is not None
            or body.archived is not None
            or "groupId" in body.model_fields_set
            or "conversationSceneUrl" in body.model_fields_set
            or "conversationSceneSource" in body.model_fields_set
            or "conversationSceneSlug" in body.model_fields_set
            or yansi_gen_in_set
            or expected_in_set
        ):
            raise HTTPException(status_code=422, detail="initialize_title_only_exclusive")

        await db.execute(
            update(StandaloneConversation)
            .where(
                StandaloneConversation.id == conversation_id,
                StandaloneConversation.user_id == user_id,
                StandaloneConversation.deleted_at.is_(None),
                StandaloneConversation.title_pinned.is_(False),
                or_(
                    StandaloneConversation.title.is_(None),
                    StandaloneConversation.title == "",
                    StandaloneConversation.title == DEFAULT_UNINITIALIZED_TITLE,
                ),
            )
            .values(title=derived, updated_at=now)
        )
        await db.commit()
        conv = await _get_owned_conversation(
            db, user_id=user_id, conversation_id=conversation_id
        )
        return _conversation_to_list_item(conv)

    # --- Yansı identity promotion CAS (server-authoritative ordering) ---
    if yansi_gen_in_set:
        if not new_yansi_gen:
            raise HTTPException(status_code=422, detail="yansi_identity_generation_required")
        if body.pinned is not None or body.archived is not None or "groupId" in body.model_fields_set:
            raise HTTPException(status_code=422, detail="yansi_identity_promotion_exclusive")
        title = (body.title or "").strip()
        if not title:
            raise HTTPException(status_code=422, detail="title_required")

        conv = await _get_owned_conversation(
            db, user_id=user_id, conversation_id=conversation_id, for_update=True
        )
        current_gen = (conv.yansi_identity_generation_id or "").strip() or None
        expected_gen = None
        if expected_in_set:
            raw_expected = body.expectedYansiIdentityGenerationId
            expected_gen = (raw_expected or "").strip() or None
        else:
            # Omitted expected = claim "no committed identity yet".
            expected_gen = None

        if current_gen != expected_gen:
            # Stale promotion — return committed identity unchanged.
            await db.commit()
            return _conversation_to_list_item(conv)

        # Idempotent retry of same generation — refresh identity fields.
        conv.title = title
        conv.title_pinned = True
        if "conversationSceneUrl" in body.model_fields_set:
            raw_url = body.conversationSceneUrl
            conv.conversation_scene_url = (raw_url or "").strip() or None
        if "conversationSceneSource" in body.model_fields_set:
            raw_src = body.conversationSceneSource
            conv.conversation_scene_source = (raw_src or "").strip() or None
        if "conversationSceneSlug" in body.model_fields_set:
            raw_slug = body.conversationSceneSlug
            conv.conversation_scene_slug = (raw_slug or "").strip().lower() or None
        conv.yansi_identity_generation_id = new_yansi_gen
        conv.updated_at = now
        await db.commit()
        await db.refresh(conv)
        return _conversation_to_list_item(conv)

    # Owned + non-deleted lookup allows archive restore (archived=false).
    conv = await _get_owned_conversation(db, user_id=user_id, conversation_id=conversation_id)

    if body.title is not None:
        conv.title = body.title.strip() or None
    if body.titlePinned is not None:
        conv.title_pinned = body.titlePinned
    if body.pinned is not None:
        conv.pinned = body.pinned
    if body.archived is not None:
        conv.archived_at = now if body.archived else None

    if "conversationSceneUrl" in body.model_fields_set:
        raw_url = body.conversationSceneUrl
        conv.conversation_scene_url = (raw_url or "").strip() or None
    if "conversationSceneSource" in body.model_fields_set:
        raw_src = body.conversationSceneSource
        conv.conversation_scene_source = (raw_src or "").strip() or None
    if "conversationSceneSlug" in body.model_fields_set:
        raw_slug = body.conversationSceneSlug
        conv.conversation_scene_slug = (raw_slug or "").strip().lower() or None

    # Explicit group membership mutation (omit = unchanged).
    if "groupId" in body.model_fields_set:
        raw = body.groupId
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            conv.group_id = None
        else:
            parsed, malformed = parse_optional_group_uuid(raw)
            if malformed or parsed is None:
                raise HTTPException(status_code=422, detail="invalid_group_id")
            try:
                await get_owned_conversation_group(
                    db, user_id=user_id, group_id=parsed
                )
            except ConversationGroupNotFoundError as exc:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"code": "conversation_group_not_found"},
                ) from exc
            conv.group_id = parsed

    conv.updated_at = now

    await db.commit()
    await db.refresh(conv)
    return _conversation_to_list_item(conv)


async def delete_standalone_conversation(
    db: AsyncSession,
    *,
    user_id: UUID,
    conversation_id: UUID,
) -> None:
    """Soft-delete tombstone. Future 8.8G-3 import must not resurrect deleted rows."""
    conv = await _get_owned_conversation(db, user_id=user_id, conversation_id=conversation_id)
    now = _utcnow()
    conv.deleted_at = now
    conv.updated_at = now
    await soft_delete_preparations_for_conversation(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
        deleted_at=now,
    )
    await db.commit()


async def append_standalone_message(
    db: AsyncSession,
    *,
    user_id: UUID,
    conversation_id: UUID,
    body: StandaloneConversationMessageCreate,
    commit: bool = True,
) -> StandaloneConversationMessageDTO:
    """Append one message. ``commit=False`` flushes only for caller-owned transactions."""
    if body.role not in MESSAGE_ROLES:
        raise HTTPException(status_code=422, detail="invalid_message_role")

    reject_forbidden_metadata(body.metadata, field_name="message_metadata")
    validate_bounded_json(body.metadata, field_name="message_metadata")

    client_message_id = body.clientMessageId.strip()
    if not client_message_id:
        raise HTTPException(status_code=400, detail="client_message_id_required")

    for attempt in range(3):
        try:
            return await _append_standalone_message_once(
                db,
                user_id=user_id,
                conversation_id=conversation_id,
                body=body,
                client_message_id=client_message_id,
                commit=commit,
            )
        except IntegrityError:
            await db.rollback()
            if not commit:
                raise
            dup_retry = await db.execute(
                select(StandaloneConversationMessage).where(
                    StandaloneConversationMessage.conversation_id == conversation_id,
                    StandaloneConversationMessage.client_message_id == client_message_id,
                )
            )
            existing = dup_retry.scalar_one_or_none()
            if existing is not None:
                return _message_to_dto(existing)
            if attempt >= 2:
                break
    raise HTTPException(status_code=409, detail="message_append_conflict")


async def _append_standalone_message_once(
    db: AsyncSession,
    *,
    user_id: UUID,
    conversation_id: UUID,
    body: StandaloneConversationMessageCreate,
    client_message_id: str,
    commit: bool = True,
) -> StandaloneConversationMessageDTO:
    conv = await _get_owned_conversation(
        db,
        user_id=user_id,
        conversation_id=conversation_id,
    )
    if conv.archived_at is not None:
        raise StandaloneConversationNotFoundError()

    dup = await db.execute(
        select(StandaloneConversationMessage).where(
            StandaloneConversationMessage.conversation_id == conv.id,
            StandaloneConversationMessage.client_message_id == client_message_id,
        )
    )
    existing = dup.scalar_one_or_none()
    if existing is not None:
        return _message_to_dto(existing)

    now = _utcnow()
    increment = await db.execute(
        update(StandaloneConversation)
        .where(
            StandaloneConversation.id == conv.id,
            StandaloneConversation.user_id == user_id,
            StandaloneConversation.deleted_at.is_(None),
            StandaloneConversation.archived_at.is_(None),
        )
        .values(
            message_count=StandaloneConversation.message_count + 1,
            last_message_at=now,
            updated_at=now,
        )
        .returning(StandaloneConversation.message_count, StandaloneConversation.preview)
    )
    incremented = increment.one_or_none()
    if incremented is None:
        raise StandaloneConversationNotFoundError()

    next_sequence = int(incremented.message_count)
    preview = incremented.preview
    if not preview:
        await db.execute(
            update(StandaloneConversation)
            .where(StandaloneConversation.id == conv.id)
            .values(preview=body.content[:500])
        )

    row = StandaloneConversationMessage(
        conversation_id=conv.id,
        client_message_id=client_message_id,
        role=body.role,
        content=body.content,
        sequence=next_sequence,
        message_metadata=body.metadata,
        created_at=now,
    )

    db.add(row)
    if not commit:
        await db.flush()
        return _message_to_dto(row)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        retry = await db.execute(
            select(StandaloneConversationMessage).where(
                StandaloneConversationMessage.conversation_id == conversation_id,
                StandaloneConversationMessage.client_message_id == client_message_id,
            )
        )
        existing = retry.scalar_one_or_none()
        if existing is None:
            raise
        return _message_to_dto(existing)

    return _message_to_dto(row)
