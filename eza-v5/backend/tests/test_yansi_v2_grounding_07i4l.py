"""07I.4L — sibling retrieval fail-closed (claim-only retrieval must not answer)."""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy.exc import OperationalError

from backend.services.business_yansi.retrieval import SiblingRetrievalError
from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi.bundle_retrieval import scoped_sibling_loader
from backend.services.yansi.grounded_v2 import MESSAGES, run_yansi_v2_grounded_answer
from backend.tests.test_yansi_v2_grounded_07i4b import (
    KESFET_A,
    KESFET_Q,
    _ctx_for_turns,
)
from backend.tests.test_yansi_v2_grounded_retrieval import BIZ, DB, KV_A, enabled

CLAIM = "İade yapılır."
CONDITION = "Yalnızca fatura ile."


@pytest.fixture(autouse=True)
def _flags_and_budget(monkeypatch, enabled):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "50")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_ANON_DAILY_LIMIT", "20")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_LIMIT", "500")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "2")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_PLATFORM_DAILY_USD", "10")
    budget.reset_live_answer_budget_for_tests()
    yield
    budget.reset_live_answer_budget_for_tests()


def _claim_condition_chunks():
    item_id = str(uuid.uuid4())
    claim_chunk = {
        "business_id": BIZ,
        "item_id": item_id,
        "knowledge_version_id": KV_A,
        "chunk_id": str(uuid.uuid4()),
        "title": "WX-100",
        "text": CLAIM,
        "chunk_index": 0,
    }
    condition_chunk = {
        "business_id": BIZ,
        "item_id": item_id,
        "knowledge_version_id": KV_A,
        "chunk_id": str(uuid.uuid4()),
        "title": "WX-100",
        "text": CONDITION,
        "chunk_index": 1,
    }
    return claim_chunk, condition_chunk


async def _authorize(db, business_id, sources, **kwargs):
    return {"sources": list(sources), "rejected": [], "reason": None}


def _claim_only_search(claim_chunk):
    async def search(db, business_id, query, **kwargs):
        return {"results": [claim_chunk], "reason": None, "errors": [], "notices": []}

    return search


def _assert_fail_closed(result, *, calls):
    assert result["status"] == "retrieval_unavailable"
    assert result["status"] != "answered"
    assert result["reason"] == "retrieval_unavailable"
    assert result["assistant_answer"] == MESSAGES["retrieval_unavailable"]
    assert CLAIM not in (result.get("assistant_answer") or "")
    assert "koşulsuz" not in (result.get("assistant_answer") or "").lower()
    assert calls["n"] == 0
    assert result.get("usage", {}).get("answer_calls", 0) in {0, None} or result["usage"]["answer_calls"] == 0
    # No reservation leaked: fail-closed before provider must not open a lease.
    assert budget._MEMORY_LEASES == {}
    usd_keys = [k for k in budget._MEMORY_COUNTERS if "usd" in k.lower() or ":usd:" in k]
    assert all(budget._MEMORY_COUNTERS[k] == 0 for k in usd_keys)


@pytest.mark.asyncio
async def test_scoped_sibling_loader_raises_on_sibling_failed(enabled):
    ctx, *_ = _ctx_for_turns([(KESFET_Q, KESFET_A)], with_kv=True, kv_content=f"{CLAIM} {CONDITION}")
    hit = {"n": 0}

    async def fake_list(db, business_id, version_ids, **kwargs):
        hit["n"] += 1
        return {"chunks": [], "reason": "sibling_failed"}

    import backend.services.yansi.bundle_retrieval as br

    original = br.list_sibling_chunks
    br.list_sibling_chunks = fake_list
    try:
        with pytest.raises(SiblingRetrievalError) as raised:
            await scoped_sibling_loader(ctx, db=DB())(BIZ, [KV_A])
    finally:
        br.list_sibling_chunks = original
    assert hit["n"] == 1
    assert raised.value.reason == "sibling_failed"


@pytest.mark.asyncio
async def test_scoped_sibling_loader_raises_on_schema_missing(enabled):
    ctx, *_ = _ctx_for_turns([(KESFET_Q, KESFET_A)], with_kv=True, kv_content=f"{CLAIM} {CONDITION}")

    async def fake_list(db, business_id, version_ids, **kwargs):
        return {"chunks": [], "reason": "schema_missing"}

    import backend.services.yansi.bundle_retrieval as br

    original = br.list_sibling_chunks
    br.list_sibling_chunks = fake_list
    try:
        with pytest.raises(SiblingRetrievalError) as raised:
            await scoped_sibling_loader(ctx, db=DB())(BIZ, [KV_A])
    finally:
        br.list_sibling_chunks = original
    assert raised.value.reason == "schema_missing"


@pytest.mark.asyncio
async def test_scoped_sibling_loader_raises_on_db_exception(enabled):
    ctx, *_ = _ctx_for_turns([(KESFET_Q, KESFET_A)], with_kv=True, kv_content=f"{CLAIM} {CONDITION}")

    async def fake_list(db, business_id, version_ids, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("db down"))

    import backend.services.yansi.bundle_retrieval as br

    original = br.list_sibling_chunks
    br.list_sibling_chunks = fake_list
    try:
        with pytest.raises(SiblingRetrievalError) as raised:
            await scoped_sibling_loader(ctx, db=DB())(BIZ, [KV_A])
    finally:
        br.list_sibling_chunks = original
    assert raised.value.reason == "sibling_failed"


@pytest.mark.asyncio
async def test_scoped_sibling_loader_empty_success_returns_list(enabled):
    ctx, *_ = _ctx_for_turns([(KESFET_Q, KESFET_A)], with_kv=True, kv_content=CLAIM)

    async def fake_list(db, business_id, version_ids, **kwargs):
        return {"chunks": [], "reason": "empty"}

    import backend.services.yansi.bundle_retrieval as br

    original = br.list_sibling_chunks
    br.list_sibling_chunks = fake_list
    try:
        loaded = await scoped_sibling_loader(ctx, db=DB())(BIZ, [KV_A])
    finally:
        br.list_sibling_chunks = original
    assert loaded == []


@pytest.mark.asyncio
async def test_v2_chain_sibling_failed_fail_closed(enabled):
    """Senaryo A: sibling_failed via real scoped loader branch."""
    ctx, *_ = _ctx_for_turns(
        [(KESFET_Q, KESFET_A)],
        with_kv=True,
        kv_content=f"{CLAIM} {CONDITION}",
    )
    claim_chunk, _ = _claim_condition_chunks()
    calls = {"n": 0}
    branch = {"reason": None}

    async def fake_list(db, business_id, version_ids, **kwargs):
        branch["reason"] = "sibling_failed"
        return {"chunks": [], "reason": "sibling_failed"}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        raise AssertionError("provider must not run")

    import backend.services.yansi.bundle_retrieval as br

    original = br.list_sibling_chunks
    br.list_sibling_chunks = fake_list
    try:
        result = await run_yansi_v2_grounded_answer(
            DB(),
            context=ctx,
            question="İade nasıl?",
            search_fn=_claim_only_search(claim_chunk),
            authorize_fn=_authorize,
            sibling_loader=scoped_sibling_loader(ctx, db=DB()),
            provider=provider,
            lexical_only=True,
            enforce_live_answer_budget=True,
            budget_user_id="u-07i4l-a",
            budget_ip_hash="ip-07i4l-a",
        )
    finally:
        br.list_sibling_chunks = original
    assert branch["reason"] == "sibling_failed"
    _assert_fail_closed(result, calls=calls)


@pytest.mark.asyncio
async def test_v2_chain_schema_missing_fail_closed(enabled):
    """Senaryo B: schema_missing via real scoped loader branch."""
    ctx, *_ = _ctx_for_turns(
        [(KESFET_Q, KESFET_A)],
        with_kv=True,
        kv_content=f"{CLAIM} {CONDITION}",
    )
    claim_chunk, _ = _claim_condition_chunks()
    calls = {"n": 0}
    branch = {"reason": None}

    async def fake_list(db, business_id, version_ids, **kwargs):
        branch["reason"] = "schema_missing"
        return {"chunks": [], "reason": "schema_missing"}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        raise AssertionError("provider must not run")

    import backend.services.yansi.bundle_retrieval as br

    original = br.list_sibling_chunks
    br.list_sibling_chunks = fake_list
    try:
        result = await run_yansi_v2_grounded_answer(
            DB(),
            context=ctx,
            question="İade nasıl?",
            search_fn=_claim_only_search(claim_chunk),
            authorize_fn=_authorize,
            sibling_loader=scoped_sibling_loader(ctx, db=DB()),
            provider=provider,
            lexical_only=True,
            enforce_live_answer_budget=True,
            budget_user_id="u-07i4l-b",
            budget_ip_hash="ip-07i4l-b",
        )
    finally:
        br.list_sibling_chunks = original
    assert branch["reason"] == "schema_missing"
    _assert_fail_closed(result, calls=calls)


@pytest.mark.asyncio
async def test_v2_chain_sqlalchemy_db_exception_fail_closed(enabled):
    """Senaryo C: unexpected SQLAlchemy DB exception → fail-closed."""
    ctx, *_ = _ctx_for_turns(
        [(KESFET_Q, KESFET_A)],
        with_kv=True,
        kv_content=f"{CLAIM} {CONDITION}",
    )
    claim_chunk, _ = _claim_condition_chunks()
    calls = {"n": 0}
    branch = {"raised": False}

    async def fake_list(db, business_id, version_ids, **kwargs):
        branch["raised"] = True
        raise OperationalError("SELECT siblings", {}, Exception("connection reset"))

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        raise AssertionError("provider must not run")

    import backend.services.yansi.bundle_retrieval as br

    original = br.list_sibling_chunks
    br.list_sibling_chunks = fake_list
    try:
        result = await run_yansi_v2_grounded_answer(
            DB(),
            context=ctx,
            question="İade nasıl?",
            search_fn=_claim_only_search(claim_chunk),
            authorize_fn=_authorize,
            sibling_loader=scoped_sibling_loader(ctx, db=DB()),
            provider=provider,
            lexical_only=True,
            enforce_live_answer_budget=True,
            budget_user_id="u-07i4l-c",
            budget_ip_hash="ip-07i4l-c",
        )
    finally:
        br.list_sibling_chunks = original
    assert branch["raised"] is True
    _assert_fail_closed(result, calls=calls)


@pytest.mark.asyncio
async def test_v2_chain_successful_empty_sibling_does_not_fail_closed(enabled):
    claim_chunk, _ = _claim_condition_chunks()
    ctx, *_ = _ctx_for_turns([(KESFET_Q, KESFET_A)], with_kv=True, kv_content=CLAIM)
    calls = {"n": 0}

    async def empty_siblings(business_id, version_ids):
        return []

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        catalog = data.get("evidence_catalog") or []
        unit = next((u for u in catalog if CLAIM in u.get("text", "")), None)
        assert unit is not None
        return {
            "ok": True,
            "output": json.dumps({
                "evidence_ids": [unit["evidence_id"]],
                "source_refs": [unit["source_ref"]],
            }, ensure_ascii=False),
            "usage": {"prompt_tokens": 40, "completion_tokens": 10},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="İade nasıl?",
        search_fn=_claim_only_search(claim_chunk),
        authorize_fn=_authorize,
        sibling_loader=empty_siblings,
        provider=provider,
        lexical_only=True,
    )
    assert result["status"] != "retrieval_unavailable"
    assert result["status"] == "answered"
    assert CLAIM in result["assistant_answer"]
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_v2_chain_successful_sibling_expansion_keeps_condition(enabled):
    claim_chunk, condition_chunk = _claim_condition_chunks()
    ctx, *_ = _ctx_for_turns(
        [(KESFET_Q, KESFET_A)],
        with_kv=True,
        kv_content=f"{CLAIM} {CONDITION}",
    )
    calls = {"n": 0}

    async def siblings(business_id, version_ids):
        return [condition_chunk]

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        catalog = data.get("evidence_catalog") or []
        joined = next(
            (u for u in catalog if CLAIM in u.get("text", "") and CONDITION in u.get("text", "")),
            None,
        )
        assert joined is not None, "condition must enter evidence catalog via sibling expansion"
        return {
            "ok": True,
            "output": json.dumps({
                "evidence_ids": [joined["evidence_id"]],
                "source_refs": [joined["source_ref"]],
            }, ensure_ascii=False),
            "usage": {"prompt_tokens": 50, "completion_tokens": 12},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="İade nasıl?",
        search_fn=_claim_only_search(claim_chunk),
        authorize_fn=_authorize,
        sibling_loader=siblings,
        provider=provider,
        lexical_only=True,
    )
    assert result["status"] == "answered"
    assert CLAIM in result["assistant_answer"]
    assert CONDITION in result["assistant_answer"]
    assert calls["n"] == 1
    refs = result.get("source_refs") or []
    assert refs
    chunk_ids = {str(r.get("chunk_id") or "") for r in refs}
    assert claim_chunk["chunk_id"] in chunk_ids or condition_chunk["chunk_id"] in chunk_ids
