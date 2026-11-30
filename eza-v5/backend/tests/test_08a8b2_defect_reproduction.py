"""08A.8B.2 — defect reproduction for atomicity, isolation, and budget closure.

Before remediation these fail; after remediation they pass.
Mocked providers; disposable Redis/PG where noted. A3 remains CLOSED.
"""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_UP
from urllib.parse import urlsplit

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text

from backend.services.business_yansi.studio_execution import cost as studio_token_cost
from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi import personal_continuation as pc
from backend.services.yansi.flexible_answers import generate_general_ai_segment
from backend.services.yansi.grounded_v2 import run_yansi_v2_grounded_answer
from backend.services.yansi.live_answer_budget import (
    MAX_INPUT_TOKENS,
    MAX_OUTPUT_TOKENS,
    estimate_embedding_micro,
    estimate_usage_micro,
    load_limits,
    reset_live_answer_budget_for_tests,
    reserve_live_answer,
    settle_live_answer,
)
from backend.models.standalone_conversations import StandaloneConversationMessage
from backend.core.schemas.standalone_conversations import (
    StandaloneConversationMessageCreate,
)
from backend.services.standalone.conversations import append_standalone_message
from backend.tests.test_flexible_live_answers_07i5c import (
    CROISSANT_NOTE,
    ORIGIN_Q,
    POLICY_FLEX,
    _ctx_flexible,
    _empty_siblings,
)
from backend.tests.test_personal_continuation_07j import _claims, _pg_session, _seed_pg
from backend.tests.test_yansi_v2_grounded_retrieval import BIZ, DB, enabled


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


def _tariff_micro(prompt: int, completion: int, embed: int = 0) -> int:
    chat = _usd_to_micro(studio_token_cost(prompt, completion, ["0.15", "0.60"]))
    emb = (
        _usd_to_micro(studio_token_cost(embed, 0, ["0.02", "0"])) if embed else 0
    )
    return chat + emb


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


# --- A1 ---


def test_defect_a1_settle_does_not_silently_clip_overrun():
    """Provider-reported usage above reserve must record actual + overrun."""
    limits = load_limits()
    # Force a settle figure larger than one chat stage by using huge tokens.
    huge = estimate_usage_micro(
        prompt_tokens=MAX_INPUT_TOKENS * 3,
        completion_tokens=MAX_OUTPUT_TOKENS * 2,
    )
    # Independent tariff (uncapped) for the same tokens.
    uncapped = _tariff_micro(MAX_INPUT_TOKENS * 3, MAX_OUTPUT_TOKENS * 2)
    assert uncapped > limits.reserve_micro
    # Current defect: estimate_usage_micro clips to reserve.
    assert huge is not None
    assert huge == uncapped  # must NOT be clipped to reserve


@pytest.mark.asyncio
async def test_defect_a1_memory_settle_records_overrun_and_blocks_next(monkeypatch):
    # Daily USD = one combined reserve; overrun must exhaust further dispatch.
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "0.00154")
    reset_live_answer_budget_for_tests()
    res = await reserve_live_answer(business_id=BIZ, user_id="ovr-u", ip_hash=None)
    prompt = MAX_INPUT_TOKENS * 4
    completion = MAX_OUTPUT_TOKENS * 3
    uncapped = _tariff_micro(prompt, completion)
    assert uncapped > res.reserve_micro
    await settle_live_answer(
        res,
        outcome="settled",
        prompt_tokens=prompt,
        completion_tokens=completion,
    )
    day = budget.utc_day_key()
    lease = budget._MEMORY_LEASES.get(res.lease_key) or {}
    actual = int(lease.get("actual_micro") or 0)
    overrun = int(lease.get("overrun_micro") or 0)
    assert actual == uncapped
    assert overrun == uncapped - res.reserve_micro
    usd = int(budget._MEMORY_COUNTERS.get(f"yansi_live_ans:usd:biz:{BIZ}:{day}", 0))
    assert usd == uncapped
    # One quota unit preserved.
    assert int(budget._MEMORY_COUNTERS.get(f"yansi_live_ans:cnt:user:ovr-u:{day}", 0)) == 1
    with pytest.raises(budget.LiveAnswerBudgetError) as raised:
        await reserve_live_answer(business_id=BIZ, user_id="ovr-u2", ip_hash=None)
    assert raised.value.code == "budget_business"


@pytest.mark.asyncio
async def test_defect_a1_general_validates_token_count_before_dispatch(monkeypatch):
    """Oversized general prompt must not dispatch; grounded-style token gate."""
    # Patch the production-adapter payload counter (system + framing + prompt).
    monkeypatch.setattr(
        "backend.core.llm.providers.openai_client.count_chat_completion_input_tokens",
        lambda *a, **k: MAX_INPUT_TOKENS + 50,
    )

    calls = {"n": 0}

    async def provider(*a, **k):
        calls["n"] += 1
        raise AssertionError("must not dispatch oversized general prompt")

    async def reserve():
        return await reserve_live_answer(business_id=BIZ, user_id="tok-u", ip_hash=None)

    async def settle(reservation, *, error, generated):
        await settle_live_answer(reservation, outcome="release")

    seg, err = await generate_general_ai_segment(
        question="oversized stand-in",
        provider=provider,
        enforce_budget=True,
        budget_reserve=reserve,
        budget_settle=settle,
    )
    assert seg is None
    assert err is not None
    assert err.get("reason") == "token_budget"
    assert calls["n"] == 0


@pytest.mark.asyncio
async def test_defect_a1_general_exact_boundary_and_output_limit(monkeypatch):
    """Exact-boundary prompt may dispatch; max_tokens must match reservation."""
    from backend.services.business_yansi.package_answers import MAX_OUTPUT_TOKENS as PKG_OUT

    seen = {"max_tokens": None}
    calls = {"n": 0}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        seen["max_tokens"] = max_tokens
        return {
            "ok": True,
            "output": json.dumps({"kind": "general_ai", "text": "ok"}, ensure_ascii=False),
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        }

    async def reserve():
        return await reserve_live_answer(business_id=BIZ, user_id="bnd-u", ip_hash=None)

    async def settle(reservation, *, error, generated):
        await settle_live_answer(
            reservation,
            outcome="settled",
            prompt_tokens=100,
            completion_tokens=20,
        )

    seg, err = await generate_general_ai_segment(
        question="Kruvasanın kökeni nedir?",
        provider=provider,
        enforce_budget=True,
        budget_reserve=reserve,
        budget_settle=settle,
    )
    assert err is None
    assert seg is not None
    assert calls["n"] == 1
    assert seen["max_tokens"] == PKG_OUT == MAX_OUTPUT_TOKENS


# --- A2 ---


_WX_CLAIM = "WX-100 için garanti 2 yıldır. Koşullar: fatura gerekir."
_WX_MIXED_Q = "WX-100 garantisi kaç yıl ve kruvasanın kökeni nedir?"


async def _run_hybrid_mixed_three_stages(
    *,
    uid: str,
    stages: dict[str, int] | None = None,
    monkeypatch=None,
):
    """Genuine hybrid: one embed + one grounded DATA + one general generation."""
    from backend.tests.test_yansi_v2_grounded_retrieval import KV_A

    ctx, *_ = _ctx_flexible(
        extra_notes=[],
        with_kv=True,
        kv_content=_WX_CLAIM,
        answer_policy=POLICY_FLEX,
    )
    chunk = {
        "business_id": BIZ,
        "item_id": str(uuid.uuid4()),
        "knowledge_version_id": KV_A,
        "chunk_id": str(uuid.uuid4()),
        "title": "WX-100 Garanti",
        "text": _WX_CLAIM,
        "chunk_index": 0,
    }
    counters = stages if stages is not None else {"embed": 0, "grounded": 0, "general": 0}

    async def embedder(text, *, timeout):
        counters["embed"] += 1
        from backend.core.llm.providers.openai_client import EMBEDDING_MODEL

        return {
            "ok": True,
            "vectors": [[0.01] * 1536],
            "model_name": EMBEDDING_MODEL,
            "usage": {"prompt_tokens": 12},
        }

    async def search(*a, **k):
        return {"results": [chunk], "reason": None, "errors": [], "notices": []}

    async def authorize(db, business_id, sources, **kwargs):
        return {"sources": list(sources), "rejected": [], "reason": None}

    async def provider(prompt, *, timeout, max_tokens):
        if "DATA:" in prompt:
            counters["grounded"] += 1
            refs = [{
                "chunk_id": chunk["chunk_id"],
                "knowledge_version_id": KV_A,
                "item_id": chunk["item_id"],
            }]
            return {
                "ok": True,
                "output": json.dumps(
                    {"answer": _WX_CLAIM, "source_refs": refs},
                    ensure_ascii=False,
                ),
                "usage": {"prompt_tokens": 80, "completion_tokens": 20},
            }
        counters["general"] += 1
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

    # Force DATA path — lexical fallback must not substitute for grounded generation.
    if monkeypatch is not None:
        monkeypatch.setattr(
            "backend.services.yansi.flexible_answers.lexical_brand_support_from_package",
            lambda *a, **k: None,
        )

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=_WX_MIXED_Q,
        search_fn=search,
        authorize_fn=authorize,
        sibling_loader=_empty_siblings,
        provider=provider,
        embedder=embedder,
        lexical_only=False,
        allow_flexible_fixture=True,
        allow_adaptive_fixture=False,
        budget_user_id=uid,
        enforce_live_answer_budget=True,
    )
    return result, counters


@pytest.mark.asyncio
async def test_defect_a2_exact_redis_hybrid_mixed_three_stages(enabled, monkeypatch):
    """Force embed + grounded + general; exact Redis spend/quota/settlement."""
    url = _redis_url()
    from redis.asyncio import Redis

    client = Redis.from_url(
        url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1
    )
    await asyncio.wait_for(client.ping(), 2)

    async def getter():
        return client

    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "redis")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "20")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "2")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_PLATFORM_DAILY_USD", "10")
    monkeypatch.setattr(
        "backend.security.production_surface.is_production_runtime",
        lambda: False,
    )
    monkeypatch.setattr(budget, "_redis", getter)
    reset_live_answer_budget_for_tests()

    reserves = {"n": 0}
    real_reserve = budget.reserve_live_answer

    async def counting_reserve(**kwargs):
        reserves["n"] += 1
        return await real_reserve(**kwargs)

    monkeypatch.setattr(budget, "reserve_live_answer", counting_reserve)

    uid = f"redis-mix-{uuid.uuid4().hex[:8]}"
    try:
        result, stages = await _run_hybrid_mixed_three_stages(
            uid=uid, monkeypatch=monkeypatch
        )
        assert result.get("status") == "answered", result
        kinds = [s.get("kind") for s in (result.get("segments") or [])]
        assert "brand" in kinds and "general_ai" in kinds, kinds
        assert stages == {"embed": 1, "grounded": 1, "general": 1}
        assert reserves["n"] == 1
        # Independent tariff (chat 110/40 + embed 12) — not merely positive spend.
        expected = _tariff_micro(80 + 30, 20 + 20, embed=12)
        expected2 = estimate_usage_micro(
            prompt_tokens=110, completion_tokens=40, embedding_tokens=12
        )
        assert expected2 == expected
        day = budget.utc_day_key()
        usd = int(await client.get(f"yansi_live_ans:usd:biz:{BIZ}:{day}") or 0)
        cnt = int(await client.get(f"yansi_live_ans:cnt:user:{uid}:{day}") or 0)
        lease_keys = [k async for k in client.scan_iter(match="yansi_live_ans:lease:*")]
        active = 0
        for key in lease_keys:
            state = await client.hget(key, "state")
            if state in {None, "reserved", "held"}:
                active += 1
        assert cnt == 1
        assert usd == expected
        assert active == 0
        assert sum(stages.values()) == 3
    finally:
        keys = [k async for k in client.scan_iter(match="yansi_live_ans:*")]
        if keys:
            await client.delete(*keys)
        await client.aclose()


@pytest.mark.asyncio
async def test_defect_a2_redis_concurrent_mixed_respects_ceiling(enabled, monkeypatch):
    """Concurrent mixed engines under one Redis ceiling — losers must not dispatch."""
    url = _redis_url()
    from redis.asyncio import Redis

    client = Redis.from_url(
        url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1
    )
    await asyncio.wait_for(client.ping(), 2)

    async def getter():
        return client

    # Ceiling = exactly one combined reserve (embed+grounded+general).
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "redis")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "0.00154")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_PLATFORM_DAILY_USD", "1")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "20")
    monkeypatch.setattr(
        "backend.security.production_surface.is_production_runtime",
        lambda: False,
    )
    monkeypatch.setattr(budget, "_redis", getter)
    reset_live_answer_budget_for_tests()
    monkeypatch.setattr(
        "backend.services.yansi.flexible_answers.lexical_brand_support_from_package",
        lambda *a, **k: None,
    )

    # Synchronize reserve attempts so settle/refund cannot reopen the ceiling mid-race.
    n_racers = 4
    ready = {"n": 0}
    go = asyncio.Event()
    lock = asyncio.Lock()
    real_reserve = budget.reserve_live_answer

    async def synced_reserve(**kwargs):
        async with lock:
            ready["n"] += 1
            if ready["n"] >= n_racers:
                go.set()
        await go.wait()
        return await real_reserve(**kwargs)

    monkeypatch.setattr(budget, "reserve_live_answer", synced_reserve)

    dispatch = {"embed": 0, "grounded": 0, "general": 0}

    async def one(uid: str):
        stages = {"embed": 0, "grounded": 0, "general": 0}
        result, _ = await _run_hybrid_mixed_three_stages(uid=uid, stages=stages)
        for k in dispatch:
            dispatch[k] += stages[k]
        status = result.get("status")
        if status == "answered":
            return "ok"
        if status in {"budget_business", "budget_platform", "budget_user", "budget_ip"}:
            return status
        return status or "other"

    try:
        results = await asyncio.gather(*[one(f"cmix-{i}") for i in range(n_racers)])
        assert results.count("ok") == 1, results
        assert results.count("budget_business") == n_racers - 1, results
        # Only the winner may dispatch providers (1 each stage).
        assert dispatch == {"embed": 1, "grounded": 1, "general": 1}, dispatch
    finally:
        keys = [k async for k in client.scan_iter(match="yansi_live_ans:*")]
        if keys:
            await client.delete(*keys)
        await client.aclose()


# --- B1 ---


@pytest.mark.asyncio
async def test_defect_b1_identical_user_assistant_ids_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            with pytest.raises(HTTPException) as raised:
                await pc.answer_and_persist_continuation(
                    db,
                    _claims(seed["visitor"]),
                    slug=seed["slug"],
                    publication_version=1,
                    question=ORIGIN_Q,
                    client_user_message_id="same-id",
                    client_assistant_message_id="same-id",
                    client_operation_id="op-same",
                    allow_fixture=True,
                    allow_flexible_fixture=True,
                    provider=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no")),
                    lexical_only=True,
                    enforce_live_answer_budget=True,
                )
            assert raised.value.detail["code"] in {
                "client_message_id_role_conflict",
                "operation_message_id_collision",
            }


@pytest.mark.asyncio
async def test_defect_b1_cross_role_message_id_collision_rolls_back(enabled):
    """Assistant id that already exists as a user message must not orphan rows."""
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
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="taken-as-user",
                    role="user",
                    content="prior",
                    metadata={},
                ),
            )
        before = 0
        async with Session() as db:
            before = len(
                list(
                    (
                        await db.execute(
                            select(StandaloneConversationMessage).where(
                                StandaloneConversationMessage.conversation_id == cid
                            )
                        )
                    ).scalars()
                )
            )
        calls = {"n": 0}

        async def provider(*a, **k):
            calls["n"] += 1
            return {"ok": True, "output": "x", "usage": {"prompt_tokens": 1, "completion_tokens": 1}}

        async with Session() as db:
            with pytest.raises(HTTPException) as raised:
                await pc.answer_and_persist_continuation(
                    db,
                    _claims(seed["visitor"]),
                    slug=seed["slug"],
                    publication_version=1,
                    question=ORIGIN_Q,
                    client_user_message_id="u-new",
                    client_assistant_message_id="taken-as-user",
                    client_operation_id="op-cross",
                    allow_fixture=True,
                    allow_flexible_fixture=True,
                    provider=provider,
                    lexical_only=True,
                    enforce_live_answer_budget=True,
                )
            assert "conflict" in str(raised.value.detail.get("code", ""))
        async with Session() as db:
            after = list(
                (
                    await db.execute(
                        select(StandaloneConversationMessage).where(
                            StandaloneConversationMessage.conversation_id == cid
                        )
                    )
                ).scalars()
            )
            assert len(after) == before
            assert calls["n"] == 0


@pytest.mark.asyncio
async def test_defect_b1_atomic_insert_no_orphan_user_on_claim_failure(enabled, monkeypatch):
    """If assistant claim insert fails, user message must also roll back."""
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        # Pre-occupy assistant message id so claim insert conflicts after user insert.
        async with Session() as db:
            resumed = await pc.create_or_resume_continuation_thread(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                allow_fixture=True,
            )
            cid = uuid.UUID(str(resumed["thread"]["id"]))
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="a-occupied",
                    role="assistant",
                    content="old",
                    metadata={"execution": {"state": pc.EXEC_COMPLETED}},
                ),
            )
        before = 0
        async with Session() as db:
            before = len(
                list(
                    (
                        await db.execute(
                            select(StandaloneConversationMessage).where(
                                StandaloneConversationMessage.conversation_id == cid
                            )
                        )
                    ).scalars()
                )
            )
        async with Session() as db:
            with pytest.raises(HTTPException):
                await pc.answer_and_persist_continuation(
                    db,
                    _claims(seed["visitor"]),
                    slug=seed["slug"],
                    publication_version=1,
                    question=ORIGIN_Q,
                    client_user_message_id="u-orphan-check",
                    client_assistant_message_id="a-occupied",
                    client_operation_id="op-orphan",
                    allow_fixture=True,
                    allow_flexible_fixture=True,
                    provider=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no")),
                    lexical_only=True,
                    enforce_live_answer_budget=True,
                )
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
            assert len(rows) == before
            assert not any(r.client_message_id == "u-orphan-check" for r in rows)


# --- B2 ---


@pytest.mark.asyncio
async def test_defect_b2_missing_dispatch_marker_is_uncertain_not_reclaimed(enabled):
    """Historical pending without explicit dispatchBoundary must not redispatch."""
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
                user_message_id="u-hist",
                assistant_message_id="a-hist",
                question=ORIGIN_Q,
                operation_id="op-hist",
            )
            stale = (
                datetime.now(timezone.utc) - timedelta(seconds=pc.PENDING_STALE_SECONDS + 60)
            ).isoformat()
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="u-hist",
                    role="user",
                    content=ORIGIN_Q,
                    metadata={
                        "execution": {
                            "state": pc.EXEC_COMPLETED,
                            "operationId": "op-hist",
                            "identity": identity,
                        }
                    },
                ),
            )
            # No dispatchBoundary key at all (historical).
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="a-hist",
                    role="assistant",
                    content="…",
                    metadata={
                        "execution": {
                            "state": pc.EXEC_PENDING,
                            "operationId": "op-hist",
                            "claimToken": "legacy",
                            "pendingSince": stale,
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
                client_user_message_id="u-hist",
                client_assistant_message_id="a-hist",
                client_operation_id="op-hist",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=provider,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            assert calls["n"] == 0
            assert result["executionState"] == pc.EXEC_UNCERTAIN


@pytest.mark.asyncio
async def test_defect_b2_dispatch_cas_race_no_provider(enabled):
    """A reads token, B replaces claim, A dispatch auth must fail without provider."""
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        gate = asyncio.Event()
        replaced = asyncio.Event()
        calls = {"n": 0}

        async def slow_provider(*a, **k):
            calls["n"] += 1
            return {
                "ok": True,
                "output": "late",
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            }

        # Seed a fresh pending claim owned by token-A via normal path, then
        # intercept at dispatch boundary using a barrier-aware wrapper.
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
                user_message_id="u-cas",
                assistant_message_id="a-cas",
                question=ORIGIN_Q,
                operation_id="op-cas",
            )
            await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="u-cas",
                    role="user",
                    content=ORIGIN_Q,
                    metadata={
                        "execution": {
                            "state": pc.EXEC_COMPLETED,
                            "operationId": "op-cas",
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
                    clientMessageId="a-cas",
                    role="assistant",
                    content="…",
                    metadata={
                        "execution": {
                            "state": pc.EXEC_PENDING,
                            "operationId": "op-cas",
                            "claimToken": "token-A",
                            "pendingSince": datetime.now(timezone.utc).isoformat(),
                            "dispatchBoundary": False,
                            "identity": identity,
                        }
                    },
                ),
            )
            mid = uuid.UUID(str(asst.id))

        async def worker_a():
            # Read valid token in session A, pause, then attempt dispatch CAS.
            async with Session() as db:
                row = await db.get(StandaloneConversationMessage, mid)
                assert row is not None
                meta = dict(row.message_metadata or {})
                execu = dict(meta.get("execution") or {})
                assert execu.get("claimToken") == "token-A"
            gate.set()
            await replaced.wait()
            async with Session() as db:
                ok = await pc._cas_claim_transition(
                    db,
                    message_id=mid,
                    expect_claim_token="token-A",
                    expect_state=pc.EXEC_PENDING,
                    expect_dispatch_boundary=False,
                    patch={
                        "dispatchBoundary": True,
                        "claimToken": "token-A",
                        "state": pc.EXEC_PENDING,
                    },
                )
                if ok:
                    await slow_provider()
                return ok

        async def worker_b():
            await gate.wait()
            async with Session() as db:
                ok = await pc._cas_claim_transition(
                    db,
                    message_id=mid,
                    expect_claim_token="token-A",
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

        a_ok, _ = await asyncio.gather(worker_a(), worker_b())
        assert a_ok is False
        assert calls["n"] == 0
        async with Session() as db:
            row = await db.get(StandaloneConversationMessage, mid)
            execu = (row.message_metadata or {}).get("execution") or {}
            assert execu.get("claimToken") == "token-B"
            assert execu.get("dispatchBoundary") is False


@pytest.mark.asyncio
async def test_defect_b2_stale_finalize_cas_after_replacement(enabled):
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
            asst = await append_standalone_message(
                db,
                user_id=seed["visitor"].id,
                conversation_id=cid,
                body=StandaloneConversationMessageCreate(
                    clientMessageId="a-fin",
                    role="assistant",
                    content="…",
                    metadata={
                        "execution": {
                            "state": pc.EXEC_PENDING,
                            "operationId": "op-fin",
                            "claimToken": "new-owner",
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
                    content="stale win",
                    state=pc.EXEC_COMPLETED,
                    operation_id="op-fin",
                    status="answered",
                    payload=None,
                    claim_token="old-owner",
                )
            assert raised.value.code == "execution_claim_lost"
            row = await db.get(StandaloneConversationMessage, mid)
            assert row.content == "…"
            assert (row.message_metadata or {}).get("execution", {}).get("claimToken") == "new-owner"
