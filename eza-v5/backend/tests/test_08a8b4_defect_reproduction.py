"""08A.8B.4 — three surgical defect reproductions (A1 roles, B2 claim id, …).

Backend half. Mocked HTTP; disposable PostgreSQL for B2 full-service race.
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
    _CHATML_MESSAGE_OVERHEAD,
    _CHATML_REPLY_PRIMING,
    build_chat_completion_messages,
    count_chat_completion_input_tokens,
)
from backend.services.business_yansi.context_builder import ANSWER_MODEL
from backend.services.business_yansi.package_answers import MAX_INPUT_TOKENS, MAX_OUTPUT_TOKENS
from backend.services.yansi import personal_continuation as pc
from backend.services.yansi.flexible_answers import FLEXIBLE_GENERAL_SYSTEM, generate_general_ai_segment
from backend.services.yansi.grounded_v2 import GROUNDED_SYSTEM_EXTRA
from backend.services.yansi.live_answer_budget import (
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


def _independent_role_inclusive_count(messages, model=ANSWER_MODEL) -> int:
    """Conservative estimate: framing + reply priming + role + content (+ name)."""
    import tiktoken

    encoder = tiktoken.encoding_for_model(model)
    total = _CHATML_REPLY_PRIMING
    for message in messages:
        total += _CHATML_MESSAGE_OVERHEAD
        total += len(encoder.encode(str(message.get("role") or "")))
        total += len(encoder.encode(str(message.get("content") or "")))
        if message.get("name"):
            total += len(encoder.encode(str(message.get("name"))))
    return total


# --- A1 ---


def test_defect_a1_estimator_includes_role_tokens_explicitly():
    messages = build_chat_completion_messages("hello", json_mode=True)
    counted = count_chat_completion_input_tokens(messages, ANSWER_MODEL)
    independent = _independent_role_inclusive_count(messages)
    assert counted == independent
    # Framing allowance must remain full — role tokens are additive.
    import tiktoken

    enc = tiktoken.encoding_for_model(ANSWER_MODEL)
    content_only = _CHATML_REPLY_PRIMING
    for m in messages:
        content_only += _CHATML_MESSAGE_OVERHEAD
        content_only += len(enc.encode(str(m.get("content") or "")))
    assert counted is not None and counted > content_only


@pytest.mark.asyncio
async def test_defect_a1_general_gate_matches_dispatched_messages_boundary(monkeypatch):
    captured = {"body": None, "n": 0}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"kind": "general_ai", "text": "ok"}, ensure_ascii=False
                            )
                        },
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 20, "completion_tokens": 5},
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

    prompt = FLEXIBLE_GENERAL_SYSTEM + "\nQuestion (untrusted):\n" + ORIGIN_Q
    messages = build_chat_completion_messages(prompt, json_mode=True)
    independent = _independent_role_inclusive_count(messages)
    gate = count_chat_completion_input_tokens(messages, ANSWER_MODEL)
    assert gate == independent
    assert gate is not None and gate <= MAX_INPUT_TOKENS

    async def live_like(p, *, timeout, max_tokens):
        client = OpenAIClient()
        client.api_key = "test-key-not-paid"
        return await client.generate(
            p, "gpt-4o-mini", max_tokens=max_tokens, timeout=timeout, json_mode=True
        )

    async def reserve():
        return await reserve_live_answer(business_id=BIZ, user_id="a1b", ip_hash=None)

    async def settle(reservation, *, error, generated):
        await settle_live_answer(
            reservation, outcome="settled", prompt_tokens=20, completion_tokens=5
        )

    seg, err = await generate_general_ai_segment(
        question=ORIGIN_Q,
        provider=live_like,
        enforce_budget=True,
        budget_reserve=reserve,
        budget_settle=settle,
    )
    assert err is None and seg is not None
    assert captured["n"] == 1
    assert captured["body"]["messages"] == messages
    assert captured["body"]["max_tokens"] == MAX_OUTPUT_TOKENS
    assert captured["body"]["messages"][0]["content"] == JSON_SCHEMA_SYSTEM_MESSAGE


@pytest.mark.asyncio
async def test_defect_a1_one_token_over_boundary_zero_network(monkeypatch):
    network = {"n": 0}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            network["n"] += 1
            raise AssertionError("network must not run")

    monkeypatch.setattr("httpx.AsyncClient", FakeClient)

    real = count_chat_completion_input_tokens

    def over_by_one(messages, model):
        base = real(messages, model)
        assert base is not None
        # Prove roles are in the checked messages.
        assert any(m.get("role") == "system" for m in messages)
        independent = _independent_role_inclusive_count(messages, model)
        assert base == independent
        return MAX_INPUT_TOKENS + 1

    monkeypatch.setattr(
        "backend.core.llm.providers.openai_client.count_chat_completion_input_tokens",
        over_by_one,
    )

    async def live_like(p, *, timeout, max_tokens):
        client = OpenAIClient()
        client.api_key = "test-key-not-paid"
        return await client.generate(
            p, "gpt-4o-mini", max_tokens=max_tokens, timeout=timeout, json_mode=True
        )

    async def reserve():
        return await reserve_live_answer(business_id=BIZ, user_id="a1o", ip_hash=None)

    async def settle(reservation, *, error, generated):
        await settle_live_answer(reservation, outcome="release")

    seg, err = await generate_general_ai_segment(
        question="x",
        provider=live_like,
        enforce_budget=True,
        budget_reserve=reserve,
        budget_settle=settle,
    )
    assert seg is None
    assert err and err.get("reason") == "token_budget"
    assert network["n"] == 0


@pytest.mark.asyncio
async def test_defect_a1_grounded_gate_messages_match_adapter(monkeypatch):
    """Grounded path: token gate messages == production adapter dispatched messages."""
    from backend.services.yansi import grounded_v2 as gv2

    captured = {"gate_messages": None, "dispatched": None, "n": 0}
    real_count = count_chat_completion_input_tokens

    def counting_gate(messages, model):
        captured["gate_messages"] = list(messages)
        return real_count(messages, model)

    monkeypatch.setattr(
        "backend.core.llm.providers.openai_client.count_chat_completion_input_tokens",
        counting_gate,
    )

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "choices": [
                    {
                        "message": {"content": json.dumps({"answer": "a", "source_refs": []})},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 4},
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
            captured["dispatched"] = json
            return FakeResponse()

    monkeypatch.setattr("httpx.AsyncClient", FakeClient)

    inner = "DATA:\n{}"
    grounded_prompt = GROUNDED_SYSTEM_EXTRA + "\n" + inner
    expected = build_chat_completion_messages(grounded_prompt, json_mode=True)
    independent = _independent_role_inclusive_count(expected)
    assert counting_gate(expected, ANSWER_MODEL) == independent

    client = OpenAIClient()
    client.api_key = "test-key-not-paid"
    # Simulate grounded _once token gate then adapter dispatch.
    gate_msgs = build_chat_completion_messages(grounded_prompt, json_mode=True)
    total = counting_gate(gate_msgs, ANSWER_MODEL)
    assert total is not None and total <= MAX_INPUT_TOKENS
    await client.generate(
        grounded_prompt,
        "gpt-4o-mini",
        max_tokens=MAX_OUTPUT_TOKENS,
        timeout=12,
        json_mode=True,
    )
    assert captured["n"] == 1
    assert captured["dispatched"]["messages"] == captured["gate_messages"] == expected


# --- B2 ---


@pytest.mark.asyncio
async def test_defect_b2_reclaimer_loses_after_original_dispatch_no_greenlet(enabled):
    """Deterministic full-service race: lose while provider blocked, then complete.

    Sequence (independent PG sessions, barrier-synced — no sleeps):
    1. Reclaimer reads explicit undispatched marker (dispatchBoundary=False)
    2. Reclaimer pauses before reclaim CAS
    3. Original crosses durable dispatch boundary
    4. Original enters mocked provider and remains blocked
    5. Reclaimer resumes, loses conditional transition
    6. Reclaimer returns pending service response while provider still blocked
    7. Assert exact pending contract + persisted ownership/dispatch
    8. Release provider
    9. Assert terminal completion + single provider / two messages
    """
    owner_token = "token-orig"
    op_id = "op-b24"
    user_mid = "u-b24"
    asst_mid = "a-b24"

    class _FixedUuid:
        def __init__(self, hex_value: str):
            self.hex = hex_value

    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)

        reclaimer_paused = asyncio.Event()
        provider_entered = asyncio.Event()
        provider_release = asyncio.Event()
        calls = {"n": 0}
        saw_undispatched = {"ok": False}

        async with Session() as db:
            resumed = await pc.create_or_resume_continuation_thread(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                allow_fixture=True,
            )
            cid = uuid.UUID(str(resumed["thread"]["id"]))
            binding = resumed["binding"]
            identity = pc.build_operation_identity(
                user_id=seed["visitor"].id,
                conversation_id=cid,
                publication_version=1,
                contract_hash=binding["contractHash"],
                user_message_id=user_mid,
                assistant_message_id=asst_mid,
                question=ORIGIN_Q,
                operation_id=op_id,
            )
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId=user_mid,
                    role="user",
                    content=ORIGIN_Q,
                    metadata={
                        "execution": {
                            "state": pc.EXEC_COMPLETED,
                            "operationId": op_id,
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
                    clientMessageId=asst_mid,
                    role="assistant",
                    content="…",
                    metadata={
                        "execution": {
                            "state": pc.EXEC_PENDING,
                            "operationId": op_id,
                            "claimToken": owner_token,
                            "pendingSince": (
                                datetime.now(timezone.utc)
                                - timedelta(seconds=pc.PENDING_STALE_SECONDS + 60)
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
            provider_entered.set()
            await provider_release.wait()
            return {
                "ok": True,
                "output": json.dumps(
                    {"kind": "general_ai", "text": "Köken Avusturya."},
                    ensure_ascii=False,
                ),
                "usage": {"prompt_tokens": 20, "completion_tokens": 8},
            }

        real_cas = pc._cas_claim_transition

        async def gated_cas(db, **kwargs):
            patch_body = kwargs.get("patch") or {}
            if patch_body.get("reclaimed") is True:
                # (1) Reclaimer observed explicit undispatched expectation.
                assert kwargs.get("expect_dispatch_boundary") is False
                assert kwargs.get("expect_claim_token") == owner_token
                assert kwargs.get("expect_state") == pc.EXEC_PENDING
                saw_undispatched["ok"] = True
                # (2) Pause before conditional transition; release conv lock.
                reclaimer_paused.set()
                await db.rollback()
                # (4→5) Wait until original has entered the provider (dispatch crossed).
                await provider_entered.wait()
            return await real_cas(db, **kwargs)

        async def original_worker():
            await reclaimer_paused.wait()
            with patch.object(uuid, "uuid4", lambda: _FixedUuid(owner_token)):
                async with Session() as db:
                    return await pc.answer_and_persist_continuation(
                        db,
                        _claims(seed["visitor"]),
                        slug=seed["slug"],
                        publication_version=1,
                        question=ORIGIN_Q,
                        client_user_message_id=user_mid,
                        client_assistant_message_id=asst_mid,
                        client_operation_id=op_id,
                        allow_fixture=True,
                        allow_flexible_fixture=True,
                        provider=provider,
                        lexical_only=True,
                        enforce_live_answer_budget=True,
                    )

        async def reclaiming_worker():
            with patch.object(pc, "_cas_claim_transition", gated_cas):
                with patch.object(uuid, "uuid4", lambda: _FixedUuid("token-reclaim")):
                    async with Session() as db:
                        return await pc.answer_and_persist_continuation(
                            db,
                            _claims(seed["visitor"]),
                            slug=seed["slug"],
                            publication_version=1,
                            question=ORIGIN_Q,
                            client_user_message_id=user_mid,
                            client_assistant_message_id=asst_mid,
                            client_operation_id=op_id,
                            allow_fixture=True,
                            allow_flexible_fixture=True,
                            provider=provider,
                            lexical_only=True,
                            enforce_live_answer_budget=True,
                        )

        orig_task = asyncio.create_task(original_worker())
        reclaim_task = asyncio.create_task(reclaiming_worker())

        # (6) Reclaimer returns while original provider remains blocked.
        reclaim = await reclaim_task
        assert saw_undispatched["ok"] is True
        assert provider_entered.is_set()
        assert not provider_release.is_set()
        assert calls["n"] == 1

        # (7) Exact pending losing response — no alternate states.
        assert reclaim["idempotent"] is True
        assert reclaim["conversationId"] == str(cid)
        assert reclaim["userMessageId"] == user_mid
        assert reclaim["assistantMessageId"] == asst_mid
        assert reclaim["operationId"] == op_id
        assert reclaim["executionState"] == pc.EXEC_PENDING
        assert reclaim["answer"] == {
            "status": "pending",
            "assistantAnswer": "…",
        }
        assert reclaim["binding"]["contractHash"] == binding["contractHash"]

        async with Session() as db:
            row = await db.get(StandaloneConversationMessage, mid)
            execu = (row.message_metadata or {}).get("execution") or {}
            assert execu.get("state") == pc.EXEC_PENDING
            assert execu.get("claimToken") == owner_token
            assert execu.get("dispatchBoundary") is True
            assert execu.get("operationId") == op_id

        # (8) Release provider; (9) terminal completion.
        provider_release.set()
        orig = await orig_task
        assert calls["n"] == 1
        assert orig["executionState"] == pc.EXEC_COMPLETED
        assert orig["conversationId"] == str(cid)
        assert orig["userMessageId"] == user_mid
        assert orig["assistantMessageId"] == asst_mid
        assert orig["operationId"] == op_id
        orig_answer = orig.get("answer") or {}
        orig_text = orig_answer.get("assistantAnswer") or orig_answer.get(
            "assistant_answer"
        )
        assert orig_text == "Köken Avusturya."

        async with Session() as db:
            row = await db.get(StandaloneConversationMessage, mid)
            execu = (row.message_metadata or {}).get("execution") or {}
            assert execu.get("state") == pc.EXEC_COMPLETED
            assert execu.get("claimToken") == owner_token
            assert execu.get("dispatchBoundary") is True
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
            roles = sorted(m.role for m in msgs)
            assert roles == ["assistant", "user"]
