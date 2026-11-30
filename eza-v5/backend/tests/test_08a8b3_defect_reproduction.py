"""08A.8B.3 — A1 payload accounting, B2 lost-claim response, B3 readiness (backend).

Mocked network only. Disposable PostgreSQL for B2 full-service races.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlalchemy import select

from backend.core.llm.providers.openai_client import (
    JSON_SCHEMA_SYSTEM_MESSAGE,
    OpenAIClient,
    build_chat_completion_messages,
    chat_completion_request_body,
    count_chat_completion_input_tokens,
)
from backend.services.business_yansi.context_builder import ANSWER_MODEL
from backend.services.business_yansi.package_answers import MAX_INPUT_TOKENS, MAX_OUTPUT_TOKENS
from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi import personal_continuation as pc
from backend.services.yansi.flexible_answers import generate_general_ai_segment
from backend.services.yansi.live_answer_budget import (
    estimate_usage_micro,
    reset_live_answer_budget_for_tests,
    reserve_live_answer,
    settle_live_answer,
)
from backend.models.standalone_conversations import StandaloneConversationMessage
from backend.core.schemas.standalone_conversations import (
    StandaloneConversationMessageCreate,
)
from backend.services.standalone.conversations import append_standalone_message
from backend.tests.test_flexible_live_answers_07i5c import ORIGIN_Q, POLICY_FLEX
from backend.tests.test_personal_continuation_07j import _claims, _pg_session, _seed_pg
from backend.tests.test_yansi_v2_grounded_retrieval import BIZ, enabled


@pytest.fixture(autouse=True)
def _memory_ledger(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "50")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "5")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_PLATFORM_DAILY_USD", "20")
    reset_live_answer_budget_for_tests()
    yield
    reset_live_answer_budget_for_tests()


# --- A1 ---


def test_defect_a1_payload_includes_json_system_instruction():
    messages = build_chat_completion_messages("hello", json_mode=True)
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == JSON_SCHEMA_SYSTEM_MESSAGE
    assert messages[-1] == {"role": "user", "content": "hello"}
    body = chat_completion_request_body(
        prompt="hello", model="gpt-4o-mini", json_mode=True, max_tokens=MAX_OUTPUT_TOKENS
    )
    assert body["messages"] == messages
    assert body["max_tokens"] == MAX_OUTPUT_TOKENS
    counted = count_chat_completion_input_tokens(messages, ANSWER_MODEL)
    assert counted is not None
    # Must exceed bare prompt count (system + framing).
    from backend.services.business_yansi.context_builder import count_tokens

    bare = count_tokens("hello", ANSWER_MODEL)
    assert bare is not None and counted > bare


@pytest.mark.asyncio
async def test_defect_a1_adapter_rejects_oversized_before_network(monkeypatch):
    """Production OpenAI adapter path: oversized final payload never hits httpx."""
    network = {"n": 0}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "choices": [{"message": {"content": '{"kind":"general_ai","text":"x"}'}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            }

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            network["n"] += 1
            return FakeResponse()

    monkeypatch.setattr("httpx.AsyncClient", FakeClient)

    # Force token count above ceiling while keeping a short prompt string.
    real_count = count_chat_completion_input_tokens

    def huge_count(messages, model):
        base = real_count(messages, model)
        assert base is not None
        # Confirm system instruction is in the checked messages.
        assert any(m.get("content") == JSON_SCHEMA_SYSTEM_MESSAGE for m in messages)
        return MAX_INPUT_TOKENS + 25

    monkeypatch.setattr(
        "backend.core.llm.providers.openai_client.count_chat_completion_input_tokens",
        huge_count,
    )

    async def live_like(prompt, *, timeout, max_tokens):
        client = OpenAIClient()
        client.api_key = "test-key-not-paid"
        return await client.generate(
            prompt, "gpt-4o-mini", max_tokens=max_tokens, timeout=timeout, json_mode=True
        )

    async def reserve():
        return await reserve_live_answer(business_id=BIZ, user_id="a1-u", ip_hash=None)

    async def settle(reservation, *, error, generated):
        await settle_live_answer(reservation, outcome="release")

    seg, err = await generate_general_ai_segment(
        question="kısa",
        provider=live_like,
        enforce_budget=True,
        budget_reserve=reserve,
        budget_settle=settle,
    )
    assert seg is None
    assert err is not None and err.get("reason") == "token_budget"
    assert network["n"] == 0


@pytest.mark.asyncio
async def test_defect_a1_adapter_dispatches_within_ceiling_and_output_limit(monkeypatch):
    captured = {"body": None, "n": 0}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"kind": "general_ai", "text": "Avusturya."},
                                ensure_ascii=False,
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 40, "completion_tokens": 12},
            }

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers=None, json=None, timeout=None):
            captured["n"] += 1
            captured["body"] = json
            return FakeResponse()

    monkeypatch.setattr("httpx.AsyncClient", FakeClient)

    async def live_like(prompt, *, timeout, max_tokens):
        client = OpenAIClient()
        client.api_key = "test-key-not-paid"
        return await client.generate(
            prompt, "gpt-4o-mini", max_tokens=max_tokens, timeout=timeout, json_mode=True
        )

    async def reserve():
        return await reserve_live_answer(business_id=BIZ, user_id="a1-ok", ip_hash=None)

    async def settle(reservation, *, error, generated):
        await settle_live_answer(
            reservation,
            outcome="settled",
            prompt_tokens=40,
            completion_tokens=12,
        )

    seg, err = await generate_general_ai_segment(
        question=ORIGIN_Q,
        provider=live_like,
        enforce_budget=True,
        budget_reserve=reserve,
        budget_settle=settle,
    )
    assert err is None
    assert seg is not None and seg["kind"] == "general_ai"
    assert captured["n"] == 1
    body = captured["body"]
    assert body is not None
    assert body["max_tokens"] == MAX_OUTPUT_TOKENS
    assert body["messages"][0]["content"] == JSON_SCHEMA_SYSTEM_MESSAGE
    assert any(m["role"] == "user" for m in body["messages"])


@pytest.mark.asyncio
async def test_defect_a1_overrun_accounting_intact(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "0.00154")
    reset_live_answer_budget_for_tests()
    res = await reserve_live_answer(business_id=BIZ, user_id="ovr3", ip_hash=None)
    prompt = MAX_INPUT_TOKENS * 4
    completion = MAX_OUTPUT_TOKENS * 3
    await settle_live_answer(
        res, outcome="settled", prompt_tokens=prompt, completion_tokens=completion
    )
    actual = estimate_usage_micro(prompt_tokens=prompt, completion_tokens=completion)
    assert actual is not None and actual > res.reserve_micro
    lease = budget._MEMORY_LEASES.get(res.lease_key) or {}
    assert int(lease.get("actual_micro") or 0) == actual
    assert int(lease.get("overrun_micro") or 0) == actual - res.reserve_micro


# --- B2 ---


@pytest.mark.asyncio
async def test_defect_b2_reclaimer_wins_before_dispatch_controlled_response(enabled):
    """Reclaimer wins CAS before original dispatch — no MissingGreenlet, no provider."""
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        gate = asyncio.Event()
        replaced = asyncio.Event()
        calls = {"n": 0}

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
                user_message_id="u-race1",
                assistant_message_id="a-race1",
                question=ORIGIN_Q,
                operation_id="op-race1",
            )
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="u-race1",
                    role="user",
                    content=ORIGIN_Q,
                    metadata={
                        "execution": {
                            "state": pc.EXEC_COMPLETED,
                            "operationId": "op-race1",
                            "identity": identity,
                        }
                    },
                ),
            )
            asst = await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="a-race1",
                    role="assistant",
                    content="…",
                    metadata={
                        "execution": {
                            "state": pc.EXEC_PENDING,
                            "operationId": "op-race1",
                            "claimToken": "token-A",
                            "pendingSince": (
                                datetime.now(timezone.utc)
                                - timedelta(seconds=pc.PENDING_STALE_SECONDS + 30)
                            ).isoformat(),
                            "dispatchBoundary": False,
                            "identity": identity,
                        }
                    },
                ),
            )
            mid = uuid.UUID(str(asst.id))

        async def provider(*a, **k):
            calls["n"] += 1
            return {
                "ok": True,
                "output": json.dumps({"kind": "general_ai", "text": "x"}),
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            }

        async def original_worker():
            # Pause at dispatch authorization after reclaim; reclaimer steals claim.
            real_cas = pc._cas_claim_transition

            async def gated_cas(db, **kwargs):
                patch = kwargs.get("patch") or {}
                if (
                    kwargs.get("expect_dispatch_boundary") is False
                    and patch.get("dispatchBoundary") is True
                ):
                    gate.set()
                    await replaced.wait()
                return await real_cas(db, **kwargs)

            with patch.object(pc, "_cas_claim_transition", gated_cas):
                async with Session() as db:
                    return await pc.answer_and_persist_continuation(
                        db,
                        _claims(seed["visitor"]),
                        slug=seed["slug"],
                        publication_version=1,
                        question=ORIGIN_Q,
                        client_user_message_id="u-race1",
                        client_assistant_message_id="a-race1",
                        client_operation_id="op-race1",
                        allow_fixture=True,
                        allow_flexible_fixture=True,
                        provider=provider,
                        lexical_only=True,
                        enforce_live_answer_budget=True,
                    )

        async def reclaimer():
            await gate.wait()
            async with Session() as db:
                row = await db.get(StandaloneConversationMessage, mid)
                execu = (row.message_metadata or {}).get("execution") or {}
                current = execu.get("claimToken")
                assert current and current != "token-B"
                ok = await pc._cas_claim_transition(
                    db,
                    message_id=mid,
                    expect_claim_token=str(current),
                    expect_state=pc.EXEC_PENDING,
                    expect_dispatch_boundary=False,
                    patch={
                        "claimToken": "token-B",
                        "state": pc.EXEC_PENDING,
                        "dispatchBoundary": False,
                        "reclaimed": True,
                        "pendingSince": datetime.now(timezone.utc).isoformat(),
                    },
                )
                assert ok is True
            replaced.set()

        result, _ = await asyncio.gather(original_worker(), reclaimer())
        assert calls["n"] == 0
        assert result["executionState"] in {
            pc.EXEC_PENDING,
            pc.EXEC_COMPLETED,
            pc.EXEC_FAILED,
            pc.EXEC_UNCERTAIN,
        }
        assert "assistantAnswer" in (result.get("answer") or {})
        async with Session() as db:
            row = await db.get(StandaloneConversationMessage, mid)
            execu = (row.message_metadata or {}).get("execution") or {}
            assert execu.get("claimToken") == "token-B"
            msgs = list(
                (
                    await db.execute(
                        select(StandaloneConversationMessage).where(
                            StandaloneConversationMessage.conversation_id == cid
                        )
                    )
                ).scalars()
            )
            assert len(msgs) == 2


@pytest.mark.asyncio
async def test_defect_b2_original_dispatches_before_reclaimer(enabled):
    """Original crosses dispatch boundary first — reclaimer does not duplicate provider."""
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        calls = {"n": 0}
        dispatched = asyncio.Event()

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
                user_message_id="u-race2",
                assistant_message_id="a-race2",
                question=ORIGIN_Q,
                operation_id="op-race2",
            )
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="u-race2",
                    role="user",
                    content=ORIGIN_Q,
                    metadata={
                        "execution": {
                            "state": pc.EXEC_COMPLETED,
                            "operationId": "op-race2",
                            "identity": identity,
                        }
                    },
                ),
            )
            asst = await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="a-race2",
                    role="assistant",
                    content="…",
                    metadata={
                        "execution": {
                            "state": pc.EXEC_PENDING,
                            "operationId": "op-race2",
                            "claimToken": "token-A",
                            "pendingSince": (
                                datetime.now(timezone.utc)
                                - timedelta(seconds=pc.PENDING_STALE_SECONDS + 30)
                            ).isoformat(),
                            "dispatchBoundary": False,
                            "identity": identity,
                        }
                    },
                ),
            )
            mid = uuid.UUID(str(asst.id))

        async def provider(prompt, *, timeout, max_tokens):
            calls["n"] += 1
            dispatched.set()
            await asyncio.sleep(0.05)
            return {
                "ok": True,
                "output": json.dumps(
                    {"kind": "general_ai", "text": "Köken Avusturya."},
                    ensure_ascii=False,
                ),
                "usage": {"prompt_tokens": 20, "completion_tokens": 10},
            }

        async def original():
            async with Session() as db:
                return await pc.answer_and_persist_continuation(
                    db,
                    _claims(seed["visitor"]),
                    slug=seed["slug"],
                    publication_version=1,
                    question=ORIGIN_Q,
                    client_user_message_id="u-race2",
                    client_assistant_message_id="a-race2",
                    client_operation_id="op-race2",
                    allow_fixture=True,
                    allow_flexible_fixture=True,
                    provider=provider,
                    lexical_only=True,
                    enforce_live_answer_budget=True,
                )

        async def late_reclaimer():
            await dispatched.wait()
            async with Session() as db:
                # Attempt reclaim while dispatchBoundary True / after dispatch — must not win as undispatched.
                result = await pc.answer_and_persist_continuation(
                    db,
                    _claims(seed["visitor"]),
                    slug=seed["slug"],
                    publication_version=1,
                    question=ORIGIN_Q,
                    client_user_message_id="u-race2",
                    client_assistant_message_id="a-race2",
                    client_operation_id="op-race2",
                    allow_fixture=True,
                    allow_flexible_fixture=True,
                    provider=provider,
                    lexical_only=True,
                    enforce_live_answer_budget=True,
                )
                return result

        orig, late = await asyncio.gather(original(), late_reclaimer())
        assert calls["n"] == 1
        assert orig.get("executionState") in {pc.EXEC_COMPLETED, pc.EXEC_UNCERTAIN, pc.EXEC_FAILED}
        assert late.get("idempotent") is True
        async with Session() as db:
            msgs = list(
                (
                    await db.execute(
                        select(StandaloneConversationMessage).where(
                            StandaloneConversationMessage.conversation_id == cid
                        )
                    )
                ).scalars()
            )
            assert len(msgs) == 2
