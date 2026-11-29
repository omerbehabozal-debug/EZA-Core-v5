"""07I.6 — Adaptive retrieval strategy, auth boundaries, benchmarks, compatibility."""
from __future__ import annotations

import json
import uuid

import pytest

from backend.services.corporate_workspace import adapter_inventory
from backend.services.yansi.adaptive_retrieval import (
    ADAPTIVE_RETRIEVAL_ENABLED,
    STRATEGY_DIRECT_LEXICAL,
    STRATEGY_HYBRID,
    STRATEGY_HYBRID_BOUNDED,
    STRATEGY_LEXICAL,
    CorpusEstimate,
    estimate_authorized_corpus,
    estimate_chars_to_tokens,
    indexing_lifecycle_notes,
    select_retrieval_strategy,
    threshold_snapshot,
)
from backend.services.yansi.adaptive_retrieval_benchmark import run_local_benchmarks
from backend.services.yansi.dual_mode_policy import FLEXIBLE_LIVE_ANSWERS_ENABLED
from backend.services.yansi.grounded_v2 import run_yansi_v2_grounded_answer
from backend.services.yansi import live_answer_budget as budget
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.auth.identity_realm import CORPORATE_PUBLIC_AUTH_ENABLED
from backend.services.business_direct_publication import BUSINESS_DIRECT_PUBLICATION_ENABLED
from backend.services.corporate_reviewed_publication import CORPORATE_REVIEWED_PUBLICATION_ENABLED
from backend.tests.test_flexible_live_answers_07i5c import (
    CROISSANT_NOTE,
    CROISSANT_Q,
    ORIGIN_Q,
    POLICY_FLEX,
    POLICY_STRICT,
    _async_empty_auth,
    _async_empty_search,
    _ctx_flexible,
    _empty_siblings,
)
from backend.tests.test_yansi_v2_grounded_retrieval import DB, KV_A, enabled


@pytest.fixture(autouse=True)
def _flags(monkeypatch, enabled):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_YANSI_V2_GROUNDED_ENABLED", "true")
    assert ADAPTIVE_RETRIEVAL_ENABLED is False
    budget.reset_live_answer_budget_for_tests()
    yield
    budget.reset_live_answer_budget_for_tests()


def test_activation_isolation():
    assert ADAPTIVE_RETRIEVAL_ENABLED is False
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert CORPORATE_PUBLIC_AUTH_ENABLED is False
    assert BUSINESS_DIRECT_PUBLICATION_ENABLED is False
    assert CORPORATE_REVIEWED_PUBLICATION_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False
    notes = indexing_lifecycle_notes()
    assert notes["paidEmbeddingCallsInDevelopment"] is False
    assert notes["noSilentNewerVersionSubstitution"] is True


def test_corporate_adapter_readiness_clarification():
    inv = adapter_inventory()
    assert inv["dashboardImplemented"] is False
    assert "implementedAuthenticatedRoutes" in inv
    assert "missingAdaptersForDashboard" in inv
    missing = inv["missingAdaptersForDashboard"]
    assert any("knowledgePool" in m for m in missing)
    assert any("assetLibrary" in m for m in missing)
    assert any("memberManagement" in m for m in missing)
    # Inventory-only mappings must not be treated as complete dashboard adapters.
    assert "knowledgePool" in inv["inventoryOnlyMappings"]
    assert "studio" in inv["inventoryOnlyMappings"]
    # Callable routes that do exist
    routes = inv["implementedAuthenticatedRoutes"]
    assert any("publish" in k for k in routes)
    assert any("transition" in k for k in routes)


def test_thresholds_documented_and_positive():
    t = threshold_snapshot()
    assert t["smallPassageMax"] > 0
    assert t["largePassageMin"] > t["smallPassageMax"]
    assert t["smallTokenEstimateMax"] > 0


def test_strategy_small_corpus_skips_embedding():
    corpus = CorpusEstimate(
        authorized_document_count=2,
        authorized_passage_estimate=6,
        estimated_chars=5000,
        estimated_tokens=estimate_chars_to_tokens(5000),
        has_knowledge_versions=True,
        has_creator_or_frozen=True,
        source="test",
    )
    plan = select_retrieval_strategy(
        corpus=corpus,
        question="Ürün taze mi?",
        lexical_only=False,
        index_ready=True,
        allow_fixture=True,
    )
    assert plan.strategy == STRATEGY_DIRECT_LEXICAL
    assert plan.use_lexical_only is True
    assert plan.adaptive_applied is True
    assert plan.reason == "small_authorized_corpus"


def test_strategy_large_corpus_hybrid_when_index_ready():
    corpus = CorpusEstimate(
        authorized_document_count=40,
        authorized_passage_estimate=120,
        estimated_chars=120 * 1200,
        estimated_tokens=estimate_chars_to_tokens(120 * 1200),
        has_knowledge_versions=True,
        has_creator_or_frozen=False,
        source="test",
    )
    plan = select_retrieval_strategy(
        corpus=corpus,
        question="Kurumsal süreç nasıl?",
        lexical_only=False,
        index_ready=True,
        allow_fixture=True,
    )
    assert plan.strategy == STRATEGY_HYBRID_BOUNDED
    assert plan.use_lexical_only is False
    assert plan.candidate_limit is not None


def test_strategy_large_corpus_lexical_fallback_without_index():
    corpus = CorpusEstimate(
        authorized_document_count=40,
        authorized_passage_estimate=120,
        estimated_chars=120 * 1200,
        estimated_tokens=estimate_chars_to_tokens(120 * 1200),
        has_knowledge_versions=True,
        has_creator_or_frozen=False,
        source="test",
    )
    plan = select_retrieval_strategy(
        corpus=corpus,
        question="Kurumsal süreç nasıl?",
        lexical_only=False,
        index_ready=False,
        allow_fixture=True,
    )
    assert plan.strategy == STRATEGY_LEXICAL
    assert plan.use_lexical_only is True
    assert "index_unavailable" in plan.reason


def test_strategy_inactive_preserves_caller_flag():
    corpus = CorpusEstimate(
        authorized_document_count=2,
        authorized_passage_estimate=6,
        estimated_chars=1000,
        estimated_tokens=250,
        has_knowledge_versions=True,
        has_creator_or_frozen=True,
        source="test",
    )
    plan = select_retrieval_strategy(
        corpus=corpus,
        question="x",
        lexical_only=False,
        index_ready=True,
        allow_fixture=False,
    )
    assert plan.adaptive_applied is False
    assert plan.use_lexical_only is False
    assert plan.reason == "adaptive_inactive_caller_flag"


def test_commercial_mid_corpus_prefers_lexical():
    corpus = CorpusEstimate(
        authorized_document_count=10,
        authorized_passage_estimate=35,
        estimated_chars=35 * 1200,
        estimated_tokens=estimate_chars_to_tokens(35 * 1200),
        has_knowledge_versions=True,
        has_creator_or_frozen=True,
        source="test",
    )
    plan = select_retrieval_strategy(
        corpus=corpus,
        question="WX-100 fiyatı nedir?",
        lexical_only=False,
        index_ready=True,
        allow_fixture=True,
    )
    assert plan.use_lexical_only is True
    assert plan.query_commercial or plan.query_has_product_code


@pytest.mark.asyncio
async def test_small_corpus_grounded_no_embedder_call():
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE], answer_policy=POLICY_STRICT)
    # Small sealed corpus → adaptive fixture chooses lexical; embedder must not run.
    embed_calls = {"n": 0}

    async def embedder(text, *, timeout=12):
        embed_calls["n"] += 1
        raise AssertionError("small corpus must not embed")

    async def provider(prompt, *, timeout, max_tokens):
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        refs = data["package"]["source_refs"]
        return {
            "ok": True,
            "output": json.dumps({"answer": CROISSANT_NOTE, "source_refs": refs[:1]}, ensure_ascii=False),
            "usage": {"prompt_tokens": 40, "completion_tokens": 10},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=CROISSANT_Q,
        provider=provider,
        embedder=embedder,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=False,
        allow_adaptive_fixture=True,
        live_passage_hint=4,
    )
    assert embed_calls["n"] == 0
    assert result["adaptiveRetrieval"]["strategy"] == STRATEGY_DIRECT_LEXICAL
    assert result["adaptiveRetrieval"]["useLexicalOnly"] is True
    assert result["usage"]["embedding_calls"] == 0


@pytest.mark.asyncio
async def test_large_corpus_hybrid_invokes_embedder_once():
    ctx, *_ = _ctx_flexible(
        extra_notes=[CROISSANT_NOTE],
        answer_policy=POLICY_STRICT,
        with_kv=True,
        kv_content=CROISSANT_NOTE,
    )
    embed_calls = {"n": 0}

    async def embedder(text, *, timeout=12):
        embed_calls["n"] += 1
        return {
            "ok": True,
            "model_name": "text-embedding-3-small",
            "vectors": [[0.01] * 1536],
            "usage": {"prompt_tokens": 12},
        }

    chunk = {
        "business_id": ctx.business_id,
        "item_id": str(uuid.uuid4()),
        "knowledge_version_id": KV_A,
        "chunk_id": str(uuid.uuid4()),
        "title": "Note",
        "text": CROISSANT_NOTE,
        "chunk_index": 0,
    }

    async def search(db, business_id, query, **kwargs):
        assert kwargs.get("query_vector") is not None
        return {"results": [chunk], "reason": None, "errors": [], "notices": []}

    async def authorize(db, business_id, sources, **kwargs):
        return {"sources": list(sources), "rejected": [], "reason": None}

    async def provider(prompt, *, timeout, max_tokens):
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        refs = data["package"]["source_refs"]
        return {
            "ok": True,
            "output": json.dumps({"answer": CROISSANT_NOTE, "source_refs": refs[:1]}, ensure_ascii=False),
            "usage": {"prompt_tokens": 40, "completion_tokens": 10},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="Marka hakkında genel bilgi?",  # non-commercial to allow hybrid
        provider=provider,
        embedder=embedder,
        search_fn=search,
        authorize_fn=authorize,
        sibling_loader=_empty_siblings,
        lexical_only=False,
        allow_adaptive_fixture=True,
        live_passage_hint=120,
        enforce_live_answer_budget=True,
        budget_user_id="u-adapt-hybrid",
        budget_ip_hash="ip-adapt-hybrid",
    )
    assert embed_calls["n"] == 1
    assert result["usage"]["embedding_calls"] == 1
    assert result["adaptiveRetrieval"]["strategy"] == STRATEGY_HYBRID_BOUNDED
    assert result["adaptiveRetrieval"]["useLexicalOnly"] is False


@pytest.mark.asyncio
async def test_publication_allowlist_filters_foreign_versions():
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE], answer_policy=POLICY_STRICT)
    foreign = {
        "business_id": ctx.business_id,
        "item_id": str(uuid.uuid4()),
        "knowledge_version_id": str(uuid.uuid4()),  # not in sealed allowlist
        "chunk_id": str(uuid.uuid4()),
        "title": "Foreign",
        "text": "Gizli metin",
        "chunk_index": 0,
    }

    async def search(db, business_id, query, **kwargs):
        return {"results": [foreign], "reason": None, "errors": [], "notices": []}

    async def authorize(db, business_id, sources, **kwargs):
        return {"sources": list(sources), "rejected": [], "reason": None}

    async def provider(*a, **k):
        raise AssertionError("unauthorized foreign row must not reach provider")

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=CROISSANT_Q,
        provider=provider,
        search_fn=search,
        authorize_fn=authorize,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_adaptive_fixture=True,
        live_passage_hint=4,
    )
    # Creator evidence may still answer; foreign KV must not appear in source_refs.
    for ref in result.get("source_refs") or []:
        assert str(ref.get("knowledge_version_id") or "").lower() != foreign["knowledge_version_id"].lower()


@pytest.mark.asyncio
async def test_retrieval_infra_failure_not_general_ai_under_adaptive():
    ctx, *_ = _ctx_flexible(
        extra_notes=[CROISSANT_NOTE],
        answer_policy=POLICY_FLEX,
        with_kv=True,
        kv_content=CROISSANT_NOTE,
    )

    async def search(*a, **k):
        raise RuntimeError("infra down")

    async def provider(*a, **k):
        raise AssertionError("must not conceal with general AI")

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=CROISSANT_Q,
        provider=provider,
        search_fn=search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_adaptive_fixture=True,
        allow_flexible_fixture=True,
        live_passage_hint=4,
    )
    assert result["status"] == "retrieval_unavailable"


@pytest.mark.asyncio
async def test_corporate_strict_compatible_with_adaptive():
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE], answer_policy=POLICY_STRICT)
    assert ctx.answer_policy_mode == "strict_grounded"

    async def provider(prompt, *, timeout, max_tokens):
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        refs = data["package"]["source_refs"]
        return {
            "ok": True,
            "output": json.dumps({"answer": CROISSANT_NOTE, "source_refs": refs[:1]}, ensure_ascii=False),
            "usage": {"prompt_tokens": 20, "completion_tokens": 8},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=CROISSANT_Q,
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=False,
        allow_adaptive_fixture=True,
        allow_flexible_fixture=True,  # must not rewrite strict → flexible
        live_passage_hint=4,
    )
    assert result.get("answerPolicyMode") != "flexible_grounded"
    assert "segments" not in result or result.get("answer_policy") == "yansi_v2_grounded"
    assert result["adaptiveRetrieval"]["useLexicalOnly"] is True


@pytest.mark.asyncio
async def test_business_flexible_still_separates_general_ai():
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE], answer_policy=POLICY_FLEX)
    calls = {"general": 0}

    async def provider(prompt, *, timeout, max_tokens):
        if "DATA:" in prompt:
            return {
                "ok": True,
                "output": json.dumps({"evidence_ids": [], "glue": "", "source_refs": []}),
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            }
        calls["general"] += 1
        return {
            "ok": True,
            "output": json.dumps({"kind": "general_ai", "text": "Genel köken bilgisi."}, ensure_ascii=False),
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=ORIGIN_Q,
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=False,
        allow_adaptive_fixture=True,
        allow_flexible_fixture=True,
        live_passage_hint=4,
    )
    assert result["reason"] == "general_ai"
    assert result["segments"][0]["kind"] == "general_ai"
    assert calls["general"] >= 1


@pytest.mark.asyncio
async def test_publication_hash_preserved_under_adaptive():
    ctx, publication, bundle_hash = _ctx_flexible(
        extra_notes=[CROISSANT_NOTE], answer_policy=POLICY_STRICT
    )
    sealed = publication["contract_hash"]

    async def provider(prompt, *, timeout, max_tokens):
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        refs = data["package"]["source_refs"]
        return {
            "ok": True,
            "output": json.dumps({"answer": CROISSANT_NOTE, "source_refs": refs[:1]}, ensure_ascii=False),
            "usage": {"prompt_tokens": 20, "completion_tokens": 8},
        }

    await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=CROISSANT_Q,
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        allow_adaptive_fixture=True,
        live_passage_hint=4,
    )
    assert ctx.contract_hash == sealed
    assert ctx.bundle_hash == bundle_hash


def test_local_benchmarks_are_synthetic_and_deterministic():
    first = run_local_benchmarks()
    second = run_local_benchmarks()
    assert first["environment"] == "local_synthetic"
    assert first["note"]
    assert len(first["results"]) == 4
    names = [r["fixture"] for r in first["results"]]
    assert "small_business" in names
    assert "large_corporate" in names
    small = next(r for r in first["results"] if r["fixture"] == "small_business")
    assert small["embeddingInvocationEstimate"] == 0
    assert small["productionClaim"] is False
    large = next(r for r in first["results"] if r["fixture"] == "large_corporate")
    assert large["embeddingInvocationEstimate"] == 1
    assert large["finalContextPassageEstimate"] <= large["authorizedPassageCount"]
    # Deterministic strategy outcomes
    assert [r["plan"]["strategy"] for r in first["results"]] == [
        r["plan"]["strategy"] for r in second["results"]
    ]


def test_corpus_estimate_from_sealed_context():
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE], answer_policy=POLICY_STRICT)
    est = estimate_authorized_corpus(ctx, live_passage_hint=None)
    assert est.authorized_passage_estimate >= 1
    assert est.has_creator_or_frozen is True
    hinted = estimate_authorized_corpus(ctx, live_passage_hint=100)
    assert hinted.authorized_passage_estimate >= 100
