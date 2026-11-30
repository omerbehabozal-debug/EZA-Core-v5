"""08A.8B Finding 5 — AI cost integrity (tariffs, hybrid settle, one request quota).

Mocked providers only. Memory ledger unit tests + disposable Redis integration.
Adaptive retrieval / hybrid activation remain disabled unless fixture-allowed.
"""
from __future__ import annotations

import asyncio
import os
import uuid
from decimal import Decimal
from urllib.parse import urlsplit

import pytest

from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi.grounded_v2 import run_yansi_v2_grounded_answer
from backend.services.yansi.live_answer_budget import (
    LiveAnswerBudgetError,
    estimate_embedding_micro,
    estimate_usage_micro,
    load_limits,
    reset_live_answer_budget_for_tests,
    reserve_live_answer,
    settle_live_answer,
)
from backend.services.yansi.publication_context import resolve_grounded_publication_context
from backend.tests.test_yansi_v2_grounded_07i4b import (
    KESFET_A,
    KESFET_Q,
    _creator_items_from_turns,
    _frozen_manifest,
)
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


_FORBIDDEN_REDIS = ("amazonaws", "upstash", "redislabs", "railway", "render.com", "azure")


@pytest.fixture(autouse=True)
def _memory_ledger(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "50")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_ANON_DAILY_LIMIT", "20")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_LIMIT", "500")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "2")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_PLATFORM_DAILY_USD", "10")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_INPUT_USD_PER_MILLION", "0.15")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_OUTPUT_USD_PER_MILLION", "0.60")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_EMBEDDING_USD_PER_MILLION", "0.02")
    reset_live_answer_budget_for_tests()
    yield
    reset_live_answer_budget_for_tests()


def _redis_url() -> str:
    raw = os.getenv("BILIGN_LIVE_ANSWER_REDIS_TEST_URL", "").strip()
    if not raw:
        raw = os.getenv("BUSINESS_VIDEO_REDIS_TEST_URL", "").strip()
    if not raw:
        pytest.skip("BLOCKED: disposable Redis yok")
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if parts.scheme != "redis" or host not in {"127.0.0.1", "localhost", "::1"}:
        pytest.fail("refusing a non-local Redis URL")
    if parts.port in {None, 6379}:
        pytest.fail("refusing the default Redis port")
    if any(marker in raw.lower() for marker in _FORBIDDEN_REDIS):
        pytest.fail("refusing a production-looking Redis URL")
    return raw


def _ctx():
    items, bundle_hash = _seal(_items_for_yansi_a())
    publication, node, bundle, bundle_version = _rows(items, bundle_hash)
    return resolve_grounded_publication_context(
        publication_row=publication,
        node_row=node,
        bundle_row=bundle,
        bundle_version_row=bundle_version,
        live_sources=_live_sources(),
        expected_contract_hash=publication["contract_hash"],
        expected_bundle_hash=bundle_hash,
        expected_business_id=BIZ,
    )


def _frozen_ctx():
    from backend.services.mirror_network import yansi_v2_contract as pub
    from backend.tests.test_yansi_v2_grounded_retrieval import BUNDLE_VER, NODE

    turns = [(KESFET_Q, KESFET_A)]
    items, bundle_hash = _seal(_creator_items_from_turns(turns, with_kv=False))
    publication, node, bundle, bundle_version = _rows(items, bundle_hash)
    publication = dict(publication)
    publication["content_manifest"] = _frozen_manifest(turns)
    publication["manifest_hash"] = pub.compute_manifest_hash(publication["content_manifest"])
    publication["contract_hash"] = pub.compute_contract_hash(
        node_id=NODE,
        publication_version=1,
        response_policy="grounded",
        content_kind="conversation",
        manifest_hash=publication["manifest_hash"],
        knowledge_bundle_version_ref=BUNDLE_VER,
    )
    return resolve_grounded_publication_context(
        publication_row=publication,
        node_row=node,
        bundle_row=bundle,
        bundle_version_row=bundle_version,
        live_sources={"knowledge_versions": {}, "assets": {}, "observations": {}},
        expected_contract_hash=publication["contract_hash"],
        expected_bundle_hash=bundle_hash,
        expected_business_id=BIZ,
    )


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


async def _empty_siblings(business_id, version_ids):
    return []


def _user_cnt(user_id: str) -> int:
    day = budget.utc_day_key()
    return int(budget._MEMORY_COUNTERS.get(f"yansi_live_ans:cnt:user:{user_id}:{day}", 0))


def _biz_usd(business_id: str) -> int:
    day = budget.utc_day_key()
    return int(budget._MEMORY_COUNTERS.get(f"yansi_live_ans:usd:biz:{business_id}:{day}", 0))


def _lease_actual(token: str) -> int | None:
    for lease in budget._MEMORY_LEASES.values():
        if lease.get("token") == token:
            return lease.get("actual_micro")
    return None


# --- Database-independent tariff / accounting unit tests ---


def test_embedding_tariff_differs_from_chat_input():
    embed = estimate_embedding_micro(1000)
    chat_as_input = estimate_usage_micro(prompt_tokens=1000, completion_tokens=0)
    assert embed is not None and chat_as_input is not None
    assert embed < chat_as_input
    assert embed == estimate_usage_micro(embedding_tokens=1000)


def test_hybrid_combined_settlement_micro():
    chat = estimate_usage_micro(prompt_tokens=200, completion_tokens=40)
    embed = estimate_embedding_micro(12)
    combined = estimate_usage_micro(
        prompt_tokens=200, completion_tokens=40, embedding_tokens=12
    )
    assert chat is not None and embed is not None and combined is not None
    assert combined == chat + embed


def test_incomplete_usage_returns_none():
    assert estimate_usage_micro(prompt_tokens=10, completion_tokens=None) is None
    assert estimate_usage_micro() is None
    assert estimate_embedding_micro(-1) is None


@pytest.mark.asyncio
async def test_settle_embedding_only_uses_embedding_tariff():
    res = await reserve_live_answer(business_id=BIZ, user_id="emb-u", ip_hash=None)
    expected = estimate_embedding_micro(50)
    await settle_live_answer(res, outcome="settled", embedding_tokens=50)
    assert _lease_actual(res.token) == expected
    assert _user_cnt("emb-u") == 1
    assert _biz_usd(BIZ) == expected


@pytest.mark.asyncio
async def test_settle_hybrid_includes_embedding_and_chat():
    res = await reserve_live_answer(business_id=BIZ, user_id="hyb-u", ip_hash=None)
    expected = estimate_usage_micro(
        prompt_tokens=100, completion_tokens=20, embedding_tokens=8
    )
    await settle_live_answer(
        res,
        outcome="settled",
        prompt_tokens=100,
        completion_tokens=20,
        embedding_tokens=8,
    )
    assert _lease_actual(res.token) == expected


@pytest.mark.asyncio
async def test_duplicate_settlement_is_idempotent():
    res = await reserve_live_answer(business_id=BIZ, user_id="dup-u", ip_hash=None)
    await settle_live_answer(
        res, outcome="settled", prompt_tokens=50, completion_tokens=10
    )
    first = _biz_usd(BIZ)
    await settle_live_answer(
        res, outcome="settled", prompt_tokens=50, completion_tokens=10
    )
    assert _biz_usd(BIZ) == first
    assert _user_cnt("dup-u") == 1


@pytest.mark.asyncio
async def test_unknown_provider_outcome_keeps_conservative_reserve():
    res = await reserve_live_answer(business_id=BIZ, user_id="unc-u", ip_hash=None)
    await settle_live_answer(res, outcome="uncertain")
    assert _lease_actual(res.token) == res.reserve_micro
    assert _biz_usd(BIZ) == res.reserve_micro
    assert _user_cnt("unc-u") == 1


@pytest.mark.asyncio
async def test_insufficient_budget_blocks_reserve(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "1")
    reset_live_answer_budget_for_tests()
    await reserve_live_answer(business_id=BIZ, user_id="lim-u", ip_hash=None)
    with pytest.raises(LiveAnswerBudgetError) as raised:
        await reserve_live_answer(business_id=BIZ, user_id="lim-u", ip_hash=None)
    assert raised.value.code == "quota_user"


@pytest.mark.asyncio
async def test_concurrent_requests_near_budget_limit(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "3")
    reset_live_answer_budget_for_tests()

    async def one(i: int):
        try:
            return await reserve_live_answer(
                business_id=BIZ, user_id="conc-u", ip_hash=None
            )
        except LiveAnswerBudgetError as exc:
            return exc.code

    results = await asyncio.gather(*[one(i) for i in range(8)])
    oks = [r for r in results if not isinstance(r, str)]
    denies = [r for r in results if r == "quota_user"]
    assert len(oks) == 3
    assert len(denies) == 5


@pytest.mark.asyncio
async def test_redis_unavailable_fails_closed(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "redis")
    monkeypatch.setattr(
        "backend.security.production_surface.is_production_runtime",
        lambda: False,
    )

    async def none_redis():
        return None

    monkeypatch.setattr(budget, "_redis", none_redis)
    with pytest.raises(LiveAnswerBudgetError) as raised:
        await reserve_live_answer(business_id=BIZ, user_id="r-u", ip_hash=None)
    assert raised.value.code == "budget_unavailable"


# --- Grounded path scenarios (mocked providers) ---


@pytest.mark.asyncio
async def test_lexical_only_generation_one_request_quota(enabled):
    ctx = _ctx()
    chunk = _chunk()
    calls = {"n": 0}

    async def search(db, business_id, query, **kwargs):
        return {"results": [chunk], "reason": None, "errors": [], "notices": []}

    async def authorize(db, business_id, sources, **kwargs):
        return {"sources": list(sources), "rejected": [], "reason": None}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        return {
            "ok": True,
            "output": (
                f'{{"answer":"WX-100 için garanti 2 yıldır. Koşullar: fatura gerekir.",'
                f'"source_refs":[{{"chunk_id":"{chunk["chunk_id"]}","knowledge_version_id":"{KV_A}",'
                f'"item_id":"{chunk["item_id"]}"}}]}}'
            ),
            "usage": {"prompt_tokens": 200, "completion_tokens": 40},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="WX-100 garantisi kaç yıl?",
        search_fn=search,
        authorize_fn=authorize,
        sibling_loader=_empty_siblings,
        provider=provider,
        lexical_only=True,
        budget_user_id="lex-u",
        enforce_live_answer_budget=True,
    )
    assert result["status"] == "answered"
    assert calls["n"] == 1
    assert _user_cnt("lex-u") == 1
    expected = estimate_usage_micro(prompt_tokens=200, completion_tokens=40)
    assert _biz_usd(BIZ) == expected


@pytest.mark.asyncio
async def test_exact_frozen_answer_zero_provider_cost(enabled):
    ctx = _frozen_ctx()
    calls = {"n": 0}

    async def provider(*args, **kwargs):
        calls["n"] += 1
        raise AssertionError("frozen exact must not call provider")

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=KESFET_Q,
        provider=provider,
        lexical_only=True,
        budget_user_id="frz-u",
        enforce_live_answer_budget=True,
    )
    assert result["reason"] == "frozen_exact_match"
    assert calls["n"] == 0
    assert _user_cnt("frz-u") == 1
    assert _biz_usd(BIZ) == 0


@pytest.mark.asyncio
async def test_hybrid_embedding_and_generation_settles_both(enabled):
    # Adaptive stays inactive; lexical_only=False preserves caller hybrid path.
    ctx = _ctx()
    chunk = _chunk()
    embed_calls = {"n": 0}
    gen_calls = {"n": 0}

    async def search(db, business_id, query, **kwargs):
        return {"results": [chunk], "reason": None, "errors": [], "notices": []}

    async def authorize(db, business_id, sources, **kwargs):
        return {"sources": list(sources), "rejected": [], "reason": None}

    async def embedder(text, *, timeout):
        embed_calls["n"] += 1
        from backend.core.llm.providers.openai_client import EMBEDDING_MODEL

        return {
            "ok": True,
            "vectors": [[0.01] * 1536],
            "model_name": EMBEDDING_MODEL,
            "usage": {"prompt_tokens": 12},
        }

    async def provider(prompt, *, timeout, max_tokens):
        gen_calls["n"] += 1
        return {
            "ok": True,
            "output": (
                f'{{"answer":"WX-100 için garanti 2 yıldır. Koşullar: fatura gerekir.",'
                f'"source_refs":[{{"chunk_id":"{chunk["chunk_id"]}","knowledge_version_id":"{KV_A}",'
                f'"item_id":"{chunk["item_id"]}"}}]}}'
            ),
            "usage": {"prompt_tokens": 180, "completion_tokens": 30},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="WX-100 garantisi kaç yıl?",
        search_fn=search,
        authorize_fn=authorize,
        sibling_loader=_empty_siblings,
        provider=provider,
        embedder=embedder,
        lexical_only=False,
        allow_adaptive_fixture=False,
        budget_user_id="hyb2-u",
        enforce_live_answer_budget=True,
    )
    assert result["status"] == "answered"
    assert embed_calls["n"] == 1
    assert gen_calls["n"] == 1
    assert _user_cnt("hyb2-u") == 1
    expected = estimate_usage_micro(
        prompt_tokens=180, completion_tokens=30, embedding_tokens=12
    )
    assert _biz_usd(BIZ) == expected


@pytest.mark.asyncio
async def test_embedding_failure_uncertain_preserves_quota(enabled):
    ctx = _ctx()

    async def embedder(text, *, timeout):
        raise RuntimeError("embed boom")

    async def search(*args, **kwargs):
        raise AssertionError("search must not run after embed failure")

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="WX-100 garantisi kaç yıl?",
        search_fn=search,
        sibling_loader=_empty_siblings,
        embedder=embedder,
        lexical_only=False,
        allow_adaptive_fixture=False,
        budget_user_id="embfail-u",
        enforce_live_answer_budget=True,
        provider=None,
    )
    assert result["status"] == "retrieval_unavailable"
    assert _user_cnt("embfail-u") == 1
    limits = load_limits()
    assert _biz_usd(BIZ) == limits.reserve_micro


@pytest.mark.asyncio
async def test_generation_failure_after_embedding_keeps_embed_cost(enabled):
    ctx = _ctx()
    chunk = _chunk()

    async def search(db, business_id, query, **kwargs):
        return {"results": [chunk], "reason": None, "errors": [], "notices": []}

    async def authorize(db, business_id, sources, **kwargs):
        return {"sources": list(sources), "rejected": [], "reason": None}

    async def embedder(text, *, timeout):
        from backend.core.llm.providers.openai_client import EMBEDDING_MODEL

        return {
            "ok": True,
            "vectors": [[0.01] * 1536],
            "model_name": EMBEDDING_MODEL,
            "usage": {"prompt_tokens": 9},
        }

    async def provider(prompt, *, timeout, max_tokens):
        return {"ok": False, "error": "provider_rejected"}

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="WX-100 garantisi kaç yıl?",
        search_fn=search,
        authorize_fn=authorize,
        sibling_loader=_empty_siblings,
        provider=provider,
        embedder=embedder,
        lexical_only=False,
        allow_adaptive_fixture=False,
        budget_user_id="genfail-u",
        enforce_live_answer_budget=True,
    )
    assert result["status"] in {"no_information", "answered", "flag_off"} or result.get(
        "reason"
    )
    assert _user_cnt("genfail-u") == 1
    # Embedding spend must remain; full release is forbidden after embed.
    assert _biz_usd(BIZ) == estimate_embedding_micro(9)


@pytest.mark.asyncio
async def test_flexible_fallback_within_one_reservation(enabled, monkeypatch):
    """Embed held → flexible path must reuse the same lease (no second quota)."""
    from backend.tests.test_flexible_live_answers_07i5c import ORIGIN_Q, _ctx_flexible

    # with_kv so hybrid embed runs; empty search → flexible without package.
    ctx, *_ = _ctx_flexible(turns=[], extra_notes=[], with_kv=True, kv_content="x")

    reserves = {"n": 0}
    real_reserve = budget.reserve_live_answer

    async def counting_reserve(**kwargs):
        reserves["n"] += 1
        return await real_reserve(**kwargs)

    monkeypatch.setattr(budget, "reserve_live_answer", counting_reserve)

    async def embedder(text, *, timeout):
        from backend.core.llm.providers.openai_client import EMBEDDING_MODEL

        return {
            "ok": True,
            "vectors": [[0.02] * 1536],
            "model_name": EMBEDDING_MODEL,
            "usage": {"prompt_tokens": 7},
        }

    async def search(*args, **kwargs):
        return {"results": [], "reason": "no_match", "errors": [], "notices": []}

    async def provider(prompt, *, timeout, max_tokens):
        return {
            "ok": True,
            "output": "Kruvasan Fransa kökenlidir.",
            "usage": {"prompt_tokens": 40, "completion_tokens": 12},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=ORIGIN_Q,
        search_fn=search,
        authorize_fn=lambda *a, **k: {"sources": [], "rejected": [], "reason": None},
        sibling_loader=_empty_siblings,
        provider=provider,
        embedder=embedder,
        lexical_only=False,
        allow_adaptive_fixture=False,
        allow_flexible_fixture=True,
        budget_user_id="flex1-u",
        enforce_live_answer_budget=True,
    )

    assert result.get("status") in {"answered", "no_information"}
    assert _user_cnt("flex1-u") == 1
    assert reserves["n"] == 1


@pytest.mark.asyncio
async def test_redis_hybrid_settle_integration(monkeypatch):
    url = _redis_url()
    from redis.asyncio import Redis

    client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=1, socket_timeout=1)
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
    biz = str(uuid.uuid4())
    try:
        res = await reserve_live_answer(business_id=biz, user_id="redis-hyb", ip_hash=None)
        expected = estimate_usage_micro(
            prompt_tokens=100, completion_tokens=20, embedding_tokens=10
        )
        await settle_live_answer(
            res,
            outcome="settled",
            prompt_tokens=100,
            completion_tokens=20,
            embedding_tokens=10,
        )
        day = budget.utc_day_key()
        usd = int(await client.get(f"yansi_live_ans:usd:biz:{biz}:{day}") or 0)
        cnt = int(await client.get(f"yansi_live_ans:cnt:user:redis-hyb:{day}") or 0)
        assert cnt == 1
        assert usd == expected
        # Duplicate settle must not double-charge.
        await settle_live_answer(
            res,
            outcome="settled",
            prompt_tokens=100,
            completion_tokens=20,
            embedding_tokens=10,
        )
        usd2 = int(await client.get(f"yansi_live_ans:usd:biz:{biz}:{day}") or 0)
        assert usd2 == expected
    finally:
        keys = [k async for k in client.scan_iter(match="yansi_live_ans:*")]
        if keys:
            await client.delete(*keys)
        await client.aclose()
