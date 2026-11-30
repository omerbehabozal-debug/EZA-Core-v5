"""08A.8B Finding 6 — personal continuation operation identity & retry integrity.

Disposable PostgreSQL + mocked providers. No paid AI.
"""
from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.models.standalone_conversations import StandaloneConversationMessage
from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi import personal_continuation as pc
from backend.tests.test_flexible_live_answers_07i5c import (
    CROISSANT_Q,
    ORIGIN_Q,
    POLICY_FLEX,
)
from backend.tests.test_personal_continuation_07j import (
    _claims,
    _pg_session,
    _seed_pg,
)
from backend.tests.test_yansi_v2_grounded_retrieval import enabled


@pytest.fixture(autouse=True)
def _flags(monkeypatch, enabled):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "50")
    budget.reset_live_answer_budget_for_tests()
    yield
    budget.reset_live_answer_budget_for_tests()


async def _provider_brand(prompt, *, timeout, max_tokens):
    return {
        "ok": True,
        "output": "Kruvasanlarımız günlük olarak üretilmektedir.",
        "usage": {"prompt_tokens": 20, "completion_tokens": 10},
    }


# --- Database-independent identity unit tests ---


def test_operation_identity_binds_required_fields():
    identity = pc.build_operation_identity(
        user_id="u1",
        conversation_id="c1",
        publication_version=2,
        contract_hash="AbC",
        user_message_id="um",
        assistant_message_id="am",
        question="Merhaba?",
        operation_id="op1",
    )
    assert identity["userId"] == "u1"
    assert identity["conversationId"] == "c1"
    assert identity["publicationVersion"] == 2
    assert identity["contractHash"] == "abc"
    assert identity["userMessageId"] == "um"
    assert identity["assistantMessageId"] == "am"
    assert identity["operationId"] == "op1"
    assert len(identity["questionSha256"]) == 64


def test_identity_conflict_on_changed_question():
    base = pc.build_operation_identity(
        user_id="u",
        conversation_id="c",
        publication_version=1,
        contract_hash="h",
        user_message_id="um",
        assistant_message_id="am",
        question="A",
        operation_id="op",
    )
    changed = dict(base)
    changed["questionSha256"] = pc._question_sha256("B")
    assert pc._identity_conflict(base, changed) == "operation_question_conflict"


def test_identity_conflict_on_changed_user_message():
    base = pc.build_operation_identity(
        user_id="u",
        conversation_id="c",
        publication_version=1,
        contract_hash="h",
        user_message_id="um-1",
        assistant_message_id="am",
        question="A",
        operation_id="op",
    )
    changed = dict(base)
    changed["userMessageId"] = "um-2"
    assert pc._identity_conflict(base, changed) == "operation_user_message_conflict"


def test_pending_stale_detection():
    class Row:
        created_at = datetime.now(timezone.utc) - timedelta(seconds=pc.PENDING_STALE_SECONDS + 5)

    assert pc._pending_is_stale({"pendingSince": Row.created_at.isoformat()}, Row()) is True
    fresh = datetime.now(timezone.utc).isoformat()
    assert pc._pending_is_stale({"pendingSince": fresh}, Row()) is False


# --- PostgreSQL integration ---


@pytest.mark.asyncio
async def test_successful_continuation_and_persistence():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            result = await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=CROISSANT_Q,
                client_user_message_id="u-ok",
                client_assistant_message_id="a-ok",
                client_operation_id="op-ok",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=_provider_brand,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            assert result["idempotent"] is False
            assert result["executionState"] == pc.EXEC_COMPLETED
            assert result["operationId"] == "op-ok"
            assert result["answer"]["assistant_answer"]
            cid = result["conversationId"]
        async with Session() as db:
            hist = await pc.get_continuation_history(
                db, _claims(seed["visitor"]), conversation_id=cid, allow_fixture=True
            )
            assert len(hist["messages"]) >= 2


@pytest.mark.asyncio
async def test_lost_response_equivalent_retry_no_duplicate_provider():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        calls = {"n": 0}

        async def provider(prompt, *, timeout, max_tokens):
            calls["n"] += 1
            return await _provider_brand(prompt, timeout=timeout, max_tokens=max_tokens)

        kwargs = dict(
            slug=seed["slug"],
            publication_version=1,
            question=CROISSANT_Q,
            client_user_message_id="u-lost",
            client_assistant_message_id="a-lost",
            client_operation_id="op-lost",
            allow_fixture=True,
            allow_flexible_fixture=True,
            provider=provider,
            lexical_only=True,
            enforce_live_answer_budget=True,
        )
        async with Session() as db:
            r1 = await pc.answer_and_persist_continuation(
                db, _claims(seed["visitor"]), **kwargs
            )
            assert r1["idempotent"] is False
            n1 = calls["n"]
        async with Session() as db:
            r2 = await pc.answer_and_persist_continuation(
                db, _claims(seed["visitor"]), **kwargs
            )
            assert r2["idempotent"] is True
            assert r2["operationId"] == "op-lost"
            assert calls["n"] == n1


@pytest.mark.asyncio
async def test_same_operation_id_changed_question_conflicts():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=CROISSANT_Q,
                client_user_message_id="u-q1",
                client_assistant_message_id="a-q1",
                client_operation_id="op-q",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=_provider_brand,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
        async with Session() as db:
            with pytest.raises(HTTPException) as raised:
                await pc.answer_and_persist_continuation(
                    db,
                    _claims(seed["visitor"]),
                    slug=seed["slug"],
                    publication_version=1,
                    question="Tamamen farklı bir soru?",
                    client_user_message_id="u-q1",
                    client_assistant_message_id="a-q1",
                    client_operation_id="op-q",
                    allow_fixture=True,
                    allow_flexible_fixture=True,
                    provider=_provider_brand,
                    lexical_only=True,
                    enforce_live_answer_budget=True,
                )
            assert raised.value.detail["code"] in {
                "operation_question_conflict",
            }


@pytest.mark.asyncio
async def test_same_operation_id_changed_user_message_conflicts():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=CROISSANT_Q,
                client_user_message_id="u-m1",
                client_assistant_message_id="a-m1",
                client_operation_id="op-m",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=_provider_brand,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
        async with Session() as db:
            with pytest.raises(HTTPException) as raised:
                await pc.answer_and_persist_continuation(
                    db,
                    _claims(seed["visitor"]),
                    slug=seed["slug"],
                    publication_version=1,
                    question=CROISSANT_Q,
                    client_user_message_id="u-m2",
                    client_assistant_message_id="a-m2",
                    client_operation_id="op-m",
                    allow_fixture=True,
                    allow_flexible_fixture=True,
                    provider=_provider_brand,
                    lexical_only=True,
                    enforce_live_answer_budget=True,
                )
            assert raised.value.detail["code"] == "operation_user_message_conflict"


@pytest.mark.asyncio
async def test_concurrent_equivalent_requests_single_provider():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        calls = {"n": 0}
        lock = asyncio.Lock()

        async def provider(prompt, *, timeout, max_tokens):
            async with lock:
                calls["n"] += 1
            await asyncio.sleep(0.05)
            return {
                "ok": True,
                "output": "Kruvasan Fransa kökenlidir.",
                "usage": {"prompt_tokens": 20, "completion_tokens": 8},
            }

        async def once():
            async with Session() as db:
                return await pc.answer_and_persist_continuation(
                    db,
                    _claims(seed["visitor"]),
                    slug=seed["slug"],
                    publication_version=1,
                    question=ORIGIN_Q,
                    client_user_message_id="u-conc",
                    client_assistant_message_id="a-conc",
                    client_operation_id="op-conc",
                    allow_fixture=True,
                    allow_flexible_fixture=True,
                    provider=provider,
                    lexical_only=True,
                    enforce_live_answer_budget=True,
                )

        results = await asyncio.gather(once(), once(), once(), return_exceptions=True)
        ok = [r for r in results if isinstance(r, dict)]
        assert ok, results
        # Exactly one logical operation — provider may run once (winner only).
        assert calls["n"] == 1
        assert all(r.get("operationId") == "op-conc" for r in ok)
        cid = ok[0]["conversationId"]
        async with Session() as db:
            hist = await pc.get_continuation_history(
                db, _claims(seed["visitor"]), conversation_id=cid, allow_fixture=True
            )
            asst = [m for m in hist["messages"] if m["clientMessageId"] == "a-conc"]
            assert len(asst) == 1


@pytest.mark.asyncio
async def test_pending_operation_recovery_after_stale():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        # Create a stale pending claim without completing provider work.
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
                user_message_id="u-stale",
                assistant_message_id="a-stale",
                question=ORIGIN_Q,
                operation_id="op-stale",
            )
            stale_since = (
                datetime.now(timezone.utc) - timedelta(seconds=pc.PENDING_STALE_SECONDS + 30)
            ).isoformat()
            from backend.core.schemas.standalone_conversations import (
                StandaloneConversationMessageCreate,
            )
            from backend.services.standalone.conversations import append_standalone_message

            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="u-stale",
                    role="user",
                    content=ORIGIN_Q,
                    metadata={
                        "execution": {
                            "state": pc.EXEC_COMPLETED,
                            "operationId": "op-stale",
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
                    clientMessageId="a-stale",
                    role="assistant",
                    content="…",
                    metadata={
                        "execution": {
                            "state": pc.EXEC_PENDING,
                            "operationId": "op-stale",
                            "claimToken": "dead-worker-token",
                            "pendingSince": stale_since,
                            "dispatchBoundary": False,
                            "identity": identity,
                        }
                    },
                ),
            )
        calls = {"n": 0}

        async def provider(prompt, *, timeout, max_tokens):
            calls["n"] += 1
            return {
                "ok": True,
                "output": "Kruvasan Fransa kökenlidir.",
                "usage": {"prompt_tokens": 20, "completion_tokens": 8},
            }

        async with Session() as db:
            result = await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=ORIGIN_Q,
                client_user_message_id="u-stale",
                client_assistant_message_id="a-stale",
                client_operation_id="op-stale",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=provider,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            assert result["executionState"] == pc.EXEC_COMPLETED
            assert calls["n"] == 1


@pytest.mark.asyncio
async def test_uncertain_outcome_no_automatic_redispatch():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        calls = {"n": 0}

        async def boom(prompt, *, timeout, max_tokens):
            calls["n"] += 1
            raise RuntimeError("provider boom")

        async with Session() as db:
            with pytest.raises(HTTPException) as raised:
                await pc.answer_and_persist_continuation(
                    db,
                    _claims(seed["visitor"]),
                    slug=seed["slug"],
                    publication_version=1,
                    question=ORIGIN_Q,
                    client_user_message_id="u-unc",
                    client_assistant_message_id="a-unc",
                    client_operation_id="op-unc",
                    allow_fixture=True,
                    allow_flexible_fixture=True,
                    provider=boom,
                    lexical_only=True,
                    enforce_live_answer_budget=True,
                )
            assert raised.value.detail["code"] == "provider_uncertain"
            n1 = calls["n"]
            assert n1 >= 1
        async with Session() as db:
            r2 = await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=ORIGIN_Q,
                client_user_message_id="u-unc",
                client_assistant_message_id="a-unc",
                client_operation_id="op-unc",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=boom,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            assert r2["idempotent"] is True
            assert r2["executionState"] == pc.EXEC_UNCERTAIN
            assert calls["n"] == n1


@pytest.mark.asyncio
async def test_publication_version_and_cross_user_isolation():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX, versions=2)
        async with Session() as db:
            v1 = await pc.create_or_resume_continuation_thread(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                allow_fixture=True,
            )
            v2 = await pc.create_or_resume_continuation_thread(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=2,
                allow_fixture=True,
            )
            assert v1["thread"]["id"] != v2["thread"]["id"]
        async with Session() as db:
            r = await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=CROISSANT_Q,
                client_user_message_id="u-iso",
                client_assistant_message_id="a-iso",
                client_operation_id="op-iso",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=_provider_brand,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            cid = r["conversationId"]
        async with Session() as db:
            with pytest.raises(HTTPException) as raised:
                await pc.get_continuation_history(
                    db,
                    _claims(seed["other"]),
                    conversation_id=cid,
                    allow_fixture=True,
                )
            assert raised.value.status_code in {403, 404}


@pytest.mark.asyncio
async def test_browser_refresh_resume_loads_history_without_provider():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        calls = {"n": 0}

        async def provider(prompt, *, timeout, max_tokens):
            calls["n"] += 1
            return await _provider_brand(prompt, timeout=timeout, max_tokens=max_tokens)

        async with Session() as db:
            r = await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=CROISSANT_Q,
                client_user_message_id="u-ref",
                client_assistant_message_id="a-ref",
                client_operation_id="op-ref",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=provider,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            cid = r["conversationId"]
            n1 = calls["n"]
        async with Session() as db:
            resumed = await pc.create_or_resume_continuation_thread(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                allow_fixture=True,
            )
            assert resumed["thread"]["id"] == cid
            hist = await pc.get_continuation_history(
                db, _claims(seed["visitor"]), conversation_id=cid, allow_fixture=True
            )
            assert len(hist["messages"]) >= 2
            assert calls["n"] == n1
