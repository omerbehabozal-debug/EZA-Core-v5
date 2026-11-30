"""08A.8B.1 — raw before/after defect reproduction (independent review defects).

These tests encode the six remaining defects. Before remediation they fail;
after remediation they pass. Mocked providers only; disposable Redis/PG where noted.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from decimal import Decimal, ROUND_UP
from urllib.parse import urlsplit

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.services.business_yansi.studio_execution import cost as studio_token_cost
from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi.grounded_v2 import run_yansi_v2_grounded_answer
from backend.services.yansi.live_answer_budget import (
    estimate_embedding_micro,
    estimate_usage_micro,
    load_limits,
    reset_live_answer_budget_for_tests,
    reserve_live_answer,
)
from backend.services.yansi import personal_continuation as pc
from backend.models.standalone_conversations import StandaloneConversationMessage
from backend.tests.test_flexible_live_answers_07i5c import (
    MIXED_Q,
    ORIGIN_Q,
    POLICY_FLEX,
    _ctx_flexible,
)
from backend.tests.test_personal_continuation_07j import _claims, _pg_session, _seed_pg
from backend.tests.test_yansi_v2_grounded_retrieval import (
    BIZ,
    DB,
    KV_A,
    _content_a,
    _items_for_yansi_a,
    _live_sources,
    _rows,
    _seal,
    enabled,
)
from backend.services.yansi.publication_context import resolve_grounded_publication_context


_FORBIDDEN_REDIS = ("amazonaws", "upstash", "redislabs", "railway", "render.com", "azure")
_MICRO = Decimal("1000000")


@pytest.fixture(autouse=True)
def _memory_ledger(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "50")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "5")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_PLATFORM_DAILY_USD", "20")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_INPUT_USD_PER_MILLION", "0.15")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_OUTPUT_USD_PER_MILLION", "0.60")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_EMBEDDING_USD_PER_MILLION", "0.02")
    reset_live_answer_budget_for_tests()
    yield
    reset_live_answer_budget_for_tests()


def _usd_to_micro(usd: Decimal) -> int:
    return int((usd * _MICRO).to_integral_value(rounding=ROUND_UP))


def _required_combined_ceiling_micro() -> int:
    """Derived ceiling: embed bound + grounded gen + general gen (mixed)."""
    chat = _usd_to_micro(studio_token_cost(3000, 500, ["0.15", "0.60"]))
    embed = _usd_to_micro(studio_token_cost(2000, 0, ["0.02", "0"]))
    return embed + chat + chat


def _redis_url() -> str:
    raw = os.getenv("BILIGN_LIVE_ANSWER_REDIS_TEST_URL", "").strip() or os.getenv(
        "BUSINESS_VIDEO_REDIS_TEST_URL", ""
    ).strip()
    if not raw:
        pytest.skip("BLOCKED: disposable Redis yok")
    parts = urlsplit(raw)
    if parts.scheme != "redis" or (parts.hostname or "").lower() not in {
        "127.0.0.1",
        "localhost",
        "::1",
    }:
        pytest.fail("refusing non-local Redis")
    if parts.port in {None, 6379}:
        pytest.fail("refusing default Redis port")
    if any(m in raw.lower() for m in _FORBIDDEN_REDIS):
        pytest.fail("refusing production-looking Redis")
    return raw


def _user_cnt(uid: str) -> int:
    day = budget.utc_day_key()
    return int(budget._MEMORY_COUNTERS.get(f"yansi_live_ans:cnt:user:{uid}:{day}", 0))


def _chunk():
    return {
        "business_id": BIZ,
        "item_id": str(uuid.uuid4()),
        "knowledge_version_id": KV_A,
        "chunk_id": str(uuid.uuid4()),
        "title": "WX-100",
        "text": _content_a(),
        "chunk_index": 0,
    }


# --- A1 ---


def test_defect_a1_combined_ceiling_includes_all_stages():
    """Independent defect: reserve was 750; required embed+grounded+general."""
    required = _required_combined_ceiling_micro()
    assert required == 1540
    # Minimal proof cited by review: chat-only 750 < embed+one-chat 790
    chat_only = _usd_to_micro(studio_token_cost(3000, 500, ["0.15", "0.60"]))
    embed = _usd_to_micro(studio_token_cost(2000, 0, ["0.02", "0"]))
    assert chat_only == 750
    assert chat_only + embed == 790
    limits = load_limits()
    assert limits.reserve_micro >= 790
    assert limits.reserve_micro == required


# --- A2 ---


@pytest.mark.asyncio
async def test_defect_a2_mixed_answer_one_quota_unit(enabled, monkeypatch):
    """Grounded + general must not consume two request quotas."""
    import json

    from backend.tests.test_flexible_live_answers_07i5c import (
        CROISSANT_NOTE,
        _async_empty_auth,
        _async_empty_search,
        _empty_siblings,
    )

    # Same fixture path as test_D (mixed brand + general).
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE])
    gen_calls = {"n": 0, "grounded": 0, "general": 0}
    reserves = {"n": 0}
    real_reserve = budget.reserve_live_answer

    async def counting_reserve(**kwargs):
        reserves["n"] += 1
        return await real_reserve(**kwargs)

    monkeypatch.setattr(budget, "reserve_live_answer", counting_reserve)

    async def provider(prompt, *, timeout, max_tokens):
        gen_calls["n"] += 1
        if "DATA:" in prompt:
            gen_calls["grounded"] += 1
            data = json.loads(prompt.split("DATA:\n", 1)[1])
            refs = data["package"]["source_refs"]
            return {
                "ok": True,
                "output": json.dumps(
                    {"answer": CROISSANT_NOTE, "source_refs": refs[:1]},
                    ensure_ascii=False,
                ),
                "usage": {"prompt_tokens": 80, "completion_tokens": 20},
            }
        gen_calls["general"] += 1
        return {
            "ok": True,
            "output": json.dumps(
                {
                    "kind": "general_ai",
                    "text": "Kruvasan genel olarak Avusturya kökenlidir.",
                },
                ensure_ascii=False,
            ),
            "usage": {"prompt_tokens": 30, "completion_tokens": 20},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=MIXED_Q,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        provider=provider,
        lexical_only=True,
        allow_flexible_fixture=True,
        budget_user_id="mix-u",
        enforce_live_answer_budget=True,
    )
    assert result.get("status") == "answered"
    kinds = [s.get("kind") for s in (result.get("segments") or [])]
    assert "brand" in kinds and "general_ai" in kinds
    assert result.get("reason") == "mixed"
    # Both generation stages may run; either way one logical question = one reserve.
    assert gen_calls["n"] >= 1
    assert gen_calls["general"] >= 1
    assert reserves["n"] == 1
    assert _user_cnt("mix-u") == 1
    # Chat spend must include every generation that ran (no silent undercharge).
    day = budget.utc_day_key()
    usd = int(budget._MEMORY_COUNTERS.get(f"yansi_live_ans:usd:biz:{BIZ}:{day}", 0))
    assert usd > 0


# --- A3 ---


@pytest.mark.asyncio
async def test_defect_a3_embed_success_without_usage_not_refunded(enabled):
    ctx_items, bundle_hash = _seal(_items_for_yansi_a())
    publication, node, bundle, bundle_version = _rows(ctx_items, bundle_hash)
    ctx = resolve_grounded_publication_context(
        publication_row=publication,
        node_row=node,
        bundle_row=bundle,
        bundle_version_row=bundle_version,
        live_sources=_live_sources(),
        expected_contract_hash=publication["contract_hash"],
        expected_bundle_hash=bundle_hash,
        expected_business_id=BIZ,
    )

    async def embedder(text, *, timeout):
        from backend.core.llm.providers.openai_client import EMBEDDING_MODEL

        return {
            "ok": True,
            "vectors": [[0.01] * 1536],
            "model_name": EMBEDDING_MODEL,
            # Missing usage metadata after successful dispatch.
        }

    async def search(*a, **k):
        return {"results": [], "reason": "no_match", "errors": [], "notices": []}

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="WX-100 garantisi kaç yıl?",
        search_fn=search,
        authorize_fn=lambda *a, **k: {"sources": [], "rejected": [], "reason": None},
        sibling_loader=lambda *a, **k: [],
        embedder=embedder,
        provider=None,
        lexical_only=False,
        allow_adaptive_fixture=False,
        budget_user_id="nousage-u",
        enforce_live_answer_budget=True,
    )
    assert result["status"] in {"no_information", "retrieval_unavailable", "answered"}
    assert _user_cnt("nousage-u") == 1
    # Must not fully refund to zero USD after a dispatched embedding.
    day = budget.utc_day_key()
    usd = int(budget._MEMORY_COUNTERS.get(f"yansi_live_ans:usd:biz:{BIZ}:{day}", 0))
    assert usd > 0


# --- B1 ---


def test_defect_b1_case_changed_message_ids_are_distinct():
    a = pc.build_operation_identity(
        user_id="u",
        conversation_id="c",
        publication_version=1,
        contract_hash="h",
        user_message_id="Msg-1",
        assistant_message_id="Asst-1",
        question="Q?",
        operation_id="op",
    )
    b = dict(a)
    b["userMessageId"] = "msg-1"
    assert pc._identity_conflict(a, b) == "operation_user_message_conflict"


@pytest.mark.asyncio
async def test_defect_b1_same_op_different_message_ids_concurrent():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        calls = {"n": 0}

        async def provider(prompt, *, timeout, max_tokens):
            calls["n"] += 1
            await asyncio.sleep(0.05)
            return {
                "ok": True,
                "output": "ok",
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }

        async def once(um, am):
            async with Session() as db:
                try:
                    return await pc.answer_and_persist_continuation(
                        db,
                        _claims(seed["visitor"]),
                        slug=seed["slug"],
                        publication_version=1,
                        question=ORIGIN_Q,
                        client_user_message_id=um,
                        client_assistant_message_id=am,
                        client_operation_id="op-shared",
                        allow_fixture=True,
                        allow_flexible_fixture=True,
                        provider=provider,
                        lexical_only=True,
                        enforce_live_answer_budget=True,
                    )
                except HTTPException as exc:
                    return exc

        r1, r2 = await asyncio.gather(
            once("u-A", "a-A"),
            once("u-B", "a-B"),
        )
        conflicts = [
            r
            for r in (r1, r2)
            if isinstance(r, HTTPException)
            and isinstance(r.detail, dict)
            and "conflict" in str(r.detail.get("code", ""))
        ]
        oks = [r for r in (r1, r2) if isinstance(r, dict)]
        assert conflicts, (r1, r2)
        assert calls["n"] <= 1
        if oks:
            cid = oks[0]["conversationId"]
            async with Session() as db:
                rows = list(
                    (
                        await db.execute(
                            select(StandaloneConversationMessage).where(
                                StandaloneConversationMessage.conversation_id
                                == uuid.UUID(cid)
                            )
                        )
                    ).scalars()
                )
                # Conflicting second op must not create a second user/assistant pair.
                user_msgs = [m for m in rows if m.role == "user"]
                assert len(user_msgs) == 1


# --- B2 ---


@pytest.mark.asyncio
async def test_defect_b2_stale_after_dispatch_becomes_uncertain_not_redispatch():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            resumed = await pc.create_or_resume_continuation_thread(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                allow_fixture=True,
            )
            cid = uuid.UUID(str(resumed["thread"]["id"]))
            identity = pc.build_operation_identity(
                user_id=seed["visitor"].id,
                conversation_id=cid,
                publication_version=1,
                contract_hash=resumed["binding"]["contractHash"],
                user_message_id="u-disp",
                assistant_message_id="a-disp",
                question=ORIGIN_Q,
                operation_id="op-disp",
            )
            from datetime import datetime, timedelta, timezone
            from backend.core.schemas.standalone_conversations import (
                StandaloneConversationMessageCreate,
            )
            from backend.services.standalone.conversations import append_standalone_message

            stale = (
                datetime.now(timezone.utc) - timedelta(seconds=pc.PENDING_STALE_SECONDS + 60)
            ).isoformat()
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="u-disp",
                    role="user",
                    content=ORIGIN_Q,
                    metadata={
                        "execution": {
                            "state": pc.EXEC_COMPLETED,
                            "operationId": "op-disp",
                            "identity": identity,
                        }
                    },
                ),
            )
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="a-disp",
                    role="assistant",
                    content="…",
                    metadata={
                        "execution": {
                            "state": pc.EXEC_PENDING,
                            "operationId": "op-disp",
                            "claimToken": "dead",
                            "pendingSince": stale,
                            "dispatchBoundary": True,
                            "identity": identity,
                        }
                    },
                ),
            )
        calls = {"n": 0}

        async def provider(*a, **k):
            calls["n"] += 1
            return {"ok": True, "output": "x", "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

        async with Session() as db:
            result = await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=ORIGIN_Q,
                client_user_message_id="u-disp",
                client_assistant_message_id="a-disp",
                client_operation_id="op-disp",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=provider,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            assert calls["n"] == 0
            assert result["executionState"] == pc.EXEC_UNCERTAIN


@pytest.mark.asyncio
async def test_defect_b2_concurrent_undispatched_reclaimers_one_provider(enabled):
    """Two simultaneous reclaimers of undispatched stale work: one provider call."""
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            resumed = await pc.create_or_resume_continuation_thread(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                allow_fixture=True,
            )
            cid = uuid.UUID(str(resumed["thread"]["id"]))
            identity = pc.build_operation_identity(
                user_id=seed["visitor"].id,
                conversation_id=cid,
                publication_version=1,
                contract_hash=resumed["binding"]["contractHash"],
                user_message_id="u-race",
                assistant_message_id="a-race",
                question=ORIGIN_Q,
                operation_id="op-race",
            )
            from datetime import datetime, timedelta, timezone
            from backend.core.schemas.standalone_conversations import (
                StandaloneConversationMessageCreate,
            )
            from backend.services.standalone.conversations import append_standalone_message

            stale = (
                datetime.now(timezone.utc) - timedelta(seconds=pc.PENDING_STALE_SECONDS + 60)
            ).isoformat()
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="u-race",
                    role="user",
                    content=ORIGIN_Q,
                    metadata={
                        "execution": {
                            "state": pc.EXEC_COMPLETED,
                            "operationId": "op-race",
                            "identity": identity,
                        }
                    },
                ),
            )
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="a-race",
                    role="assistant",
                    content="…",
                    metadata={
                        "execution": {
                            "state": pc.EXEC_PENDING,
                            "operationId": "op-race",
                            "claimToken": "old-token",
                            "pendingSince": stale,
                            "dispatchBoundary": False,
                            "identity": identity,
                        }
                    },
                ),
            )
        calls = {"n": 0}

        async def provider(*a, **k):
            calls["n"] += 1
            await asyncio.sleep(0.05)
            return {
                "ok": True,
                "output": "ok",
                "usage": {"prompt_tokens": 5, "completion_tokens": 2},
            }

        async def once():
            async with Session() as db:
                return await pc.answer_and_persist_continuation(
                    db,
                    _claims(seed["visitor"]),
                    slug=seed["slug"],
                    publication_version=1,
                    question=ORIGIN_Q,
                    client_user_message_id="u-race",
                    client_assistant_message_id="a-race",
                    client_operation_id="op-race",
                    allow_fixture=True,
                    allow_flexible_fixture=True,
                    provider=provider,
                    lexical_only=True,
                    enforce_live_answer_budget=True,
                )

        r1, r2 = await asyncio.gather(once(), once())
        assert calls["n"] == 1
        states = {r["executionState"] for r in (r1, r2)}
        assert pc.EXEC_COMPLETED in states
        async with Session() as db:
            rows = list(
                (
                    await db.execute(
                        select(StandaloneConversationMessage).where(
                            StandaloneConversationMessage.conversation_id == cid
                        )
                    )
                ).scalars()
            )
            assert len([m for m in rows if m.role == "assistant"]) == 1


@pytest.mark.asyncio
async def test_defect_b2_stale_worker_cannot_overwrite_newer_claim():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            resumed = await pc.create_or_resume_continuation_thread(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                allow_fixture=True,
            )
            cid = uuid.UUID(str(resumed["thread"]["id"]))
            from backend.core.schemas.standalone_conversations import (
                StandaloneConversationMessageCreate,
            )
            from backend.services.standalone.conversations import append_standalone_message

            asst = await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="a-stale-w",
                    role="assistant",
                    content="…",
                    metadata={
                        "execution": {
                            "state": pc.EXEC_PENDING,
                            "operationId": "op-sw",
                            "claimToken": "newer-token",
                            "dispatchBoundary": True,
                        }
                    },
                ),
            )
            mid = uuid.UUID(str(asst.id))
        async with Session() as db:
            with pytest.raises(pc.PersonalContinuationError) as raised:
                await pc._update_assistant_execution(
                    db,
                    message_id=mid,
                    content="stale overwrite",
                    state=pc.EXEC_COMPLETED,
                    operation_id="op-sw",
                    status="answered",
                    payload=None,
                    claim_token="old-token",
                )
            assert raised.value.code == "execution_claim_lost"
            row = await db.get(StandaloneConversationMessage, mid)
            assert row is not None
            assert row.content == "…"
            meta = row.message_metadata if isinstance(row.message_metadata, dict) else {}
            assert (meta.get("execution") or {}).get("claimToken") == "newer-token"


# --- B3 covered in frontend tests; smoke the history exposes operation ids ---


@pytest.mark.asyncio
async def test_defect_b3_history_exposes_operation_identity_for_pending():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        # Force a pending claim without completing.
        async with Session() as db:
            resumed = await pc.create_or_resume_continuation_thread(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                allow_fixture=True,
            )
            cid = uuid.UUID(str(resumed["thread"]["id"]))
            identity = pc.build_operation_identity(
                user_id=seed["visitor"].id,
                conversation_id=cid,
                publication_version=1,
                contract_hash=resumed["binding"]["contractHash"],
                user_message_id="u-pend",
                assistant_message_id="a-pend",
                question=ORIGIN_Q,
                operation_id="op-pend",
            )
            from backend.core.schemas.standalone_conversations import (
                StandaloneConversationMessageCreate,
            )
            from backend.services.standalone.conversations import append_standalone_message

            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="u-pend",
                    role="user",
                    content=ORIGIN_Q,
                    metadata={
                        "execution": {
                            "state": pc.EXEC_COMPLETED,
                            "operationId": "op-pend",
                            "identity": identity,
                        }
                    },
                ),
            )
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="a-pend",
                    role="assistant",
                    content="…",
                    metadata={
                        "execution": {
                            "state": pc.EXEC_PENDING,
                            "operationId": "op-pend",
                            "claimToken": "t",
                            "dispatchBoundary": False,
                            "identity": identity,
                        }
                    },
                ),
            )
        async with Session() as db:
            hist = await pc.get_continuation_history(
                db,
                _claims(seed["visitor"]),
                conversation_id=str(cid),
                allow_fixture=True,
            )
            asst = [m for m in hist["messages"] if m["clientMessageId"] == "a-pend"][0]
            assert asst["executionState"] == pc.EXEC_PENDING
            assert asst.get("operationId") == "op-pend"
            assert asst.get("identity", {}).get("userMessageId") == "u-pend"
