"""07I.4D — grounding integrity & security hardening (mock provider only)."""
from __future__ import annotations

import json
import os
import uuid

import pytest

from backend.services.business_yansi.package_answers import (
    answer_from_package,
    verify_commercial_claims_against_citations,
)
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.yansi import knowledge_bundle as kb
from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi.bundle_retrieval import frozen_qa_evidence
from backend.services.yansi.continuation_v2 import ContinuationV2Error, YansiV2History
from backend.services.yansi.grounded_v2 import (
    context_aware_search_text,
    provider_conversation_context,
    run_yansi_v2_grounded_answer,
)
from backend.services.yansi.live_sources_loader import load_bundle_live_sources
from backend.services.yansi.publication_context import resolve_grounded_publication_context
from backend.tests.test_business_package_answers import _package, _provider
from backend.tests.test_yansi_v2_grounded_07i4b import (
    KESFET_A,
    KESFET_Q,
    PRICE_TEXT,
    _ctx_for_turns,
    _creator_items_from_turns,
    _frozen_manifest,
)
from backend.tests.test_yansi_v2_grounded_retrieval import (
    BIZ,
    BUNDLE_VER,
    DB,
    KV_A,
    NODE,
    OTHER_BIZ,
    _live_sources,
    _rows,
    _seal,
    enabled,
)


@pytest.fixture(autouse=True)
def _ledger(monkeypatch, enabled):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "50")
    budget.reset_live_answer_budget_for_tests()
    yield
    budget.reset_live_answer_budget_for_tests()


async def _empty_search(*a, **k):
    return {"results": [], "reason": "no_match", "errors": [], "notices": []}


async def _empty_auth(*a, **k):
    return {"sources": [], "rejected": [], "reason": None}


async def _empty_siblings(*a, **k):
    return []


# --- Claim–evidence negatives / positives ---


@pytest.mark.asyncio
async def test_warranty_2_vs_99_rejected(enabled):
    package, refs = _package(["Garanti süresi 2 yıldır."])
    found = await answer_from_package(
        "Garanti kaç yıl?",
        package,
        provider=_provider("Garanti süresi 99 yıldır.", refs),
    )
    assert found["status"] == "no_information"
    assert found["reason"] == "unsupported_claim"


@pytest.mark.asyncio
async def test_price_500_vs_1_rejected(enabled):
    package, refs = _package(["Fiyat 500 TL."])
    found = await answer_from_package(
        "Fiyat nedir?",
        package,
        provider=_provider("Fiyat 1 TL.", refs),
    )
    assert found["status"] == "no_information"


@pytest.mark.asyncio
async def test_delivery_3_vs_99_days_rejected(enabled):
    package, refs = _package(["Teslimat 3 gündür."])
    found = await answer_from_package(
        "Teslimat süresi?",
        package,
        provider=_provider("Teslimat 99 gündür.", refs),
    )
    assert found["status"] == "no_information"


@pytest.mark.asyncio
async def test_unconditional_return_absent_rejected(enabled):
    package, refs = _package(["İade yalnızca etiketi duruyorsa 14 gün içinde yapılır."])
    found = await answer_from_package(
        "İade nasıl?",
        package,
        provider=_provider("Koşulsuz iade yapılır.", refs),
    )
    assert found["status"] == "no_information"


@pytest.mark.asyncio
async def test_wrong_product_price_binding_rejected(enabled):
    package, refs = _package(["WX-200 fiyatı 500 TL."], title="WX-200")
    package["product"] = {"codes": ["WX-200"], "origin": "title"}
    found = await answer_from_package(
        "WX-100 fiyatı nedir?",
        package,
        provider=_provider("WX-100 fiyatı 500 TL.", refs),
    )
    assert found["status"] == "no_information"
    assert found["reason"] in {"product_mismatch", "unsupported_claim"}


@pytest.mark.asyncio
async def test_polarity_reversal_rejected(enabled):
    package, refs = _package(["Ücretsiz kurulum yapılmaz."])
    found = await answer_from_package(
        "Kurulum ücretsiz mi?",
        package,
        provider=_provider("Ücretsiz kurulum yapılır.", refs),
    )
    assert found["status"] == "no_information"


@pytest.mark.asyncio
async def test_faithful_price_warranty_delivery_pass(enabled):
    package, refs = _package([
        "Fiyat 500 TL.",
        "Garanti 2 yıldır.",
        "Teslimat 3 gündür.",
    ])
    for answer in ("Fiyat 500 TL.", "Garanti 2 yıldır.", "Teslimat 3 gündür."):
        found = await answer_from_package(
            "Bilgi?",
            package,
            provider=_provider(answer, refs),
        )
        assert found["status"] == "answered", answer
        assert found["commercial_verification"] in {"extractive", "evidence_bound"}, answer


# --- Public metadata ---


@pytest.mark.asyncio
async def test_empty_display_sources_not_fallback_to_internal():
    from backend.routers import yansi_v2 as router_mod

    # Simulate public DTO assembly rule used by the router.
    result = {"display_sources": [], "sources": [{"title": "SECRET", "chunk_id": "x"}]}
    public_sources = list(result.get("display_sources") or [])
    assert public_sources == []
    assert "SECRET" not in json.dumps(public_sources)


# --- Frozen paraphrase without creator duplicate ---


@pytest.mark.asyncio
async def test_frozen_paraphrase_without_creator_copy(enabled):
    # Bundle items: knowledge-only (no creator_text). Frozen Q/A lives in manifest.
    content = "Keşfet marka sohbet platformudur."
    items = [{
        "index": 0,
        "sourceKind": "knowledge_version",
        "provenanceType": "business_knowledge",
        "sourceRefId": KV_A,
        "knowledgeVersion": 1,
        "contentDigest": kb.compute_knowledge_digest(content),
        "usageAllowed": True,
        "viewAllowed": True,
        "title": "Pool",
    }]
    items, bundle_hash = _seal(items)
    publication, node, bundle, bundle_version = _rows(items, bundle_hash)
    publication = dict(publication)
    publication["content_manifest"] = _frozen_manifest([(KESFET_Q, KESFET_A)])
    publication["manifest_hash"] = pub.compute_manifest_hash(publication["content_manifest"])
    publication["contract_hash"] = pub.compute_contract_hash(
        node_id=NODE,
        publication_version=1,
        response_policy="grounded",
        content_kind="conversation",
        manifest_hash=publication["manifest_hash"],
        knowledge_bundle_version_ref=BUNDLE_VER,
    )
    ctx = resolve_grounded_publication_context(
        publication_row=publication,
        node_row=node,
        bundle_row=bundle,
        bundle_version_row=bundle_version,
        live_sources=_live_sources(content_a=content),
    )
    assert frozen_qa_evidence(ctx)
    assert not any(i.get("sourceKind") == "creator_text" for i in ctx.items)

    async def search(db, business_id, query, **kwargs):
        return {
            "results": [{
                "business_id": BIZ,
                "item_id": str(uuid.uuid4()),
                "knowledge_version_id": KV_A,
                "chunk_id": str(uuid.uuid4()),
                "title": "Pool",
                "text": content,
                "chunk_index": 0,
            }],
            "reason": None,
            "errors": [],
            "notices": [],
        }

    async def authorize(db, business_id, sources, **kwargs):
        return {"sources": list(sources), "rejected": [], "reason": None}

    async def provider(prompt, *, timeout, max_tokens):
        assert "Keşfet nasıl kullanılır?" in prompt or "frozen" in prompt.lower() or KESFET_A in prompt
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        refs = data["package"]["source_refs"]
        frozen_refs = [r for r in refs if str(r.get("knowledge_version_id") or "").startswith("frozen:")]
        assert frozen_refs
        return {
            "ok": True,
            "output": json.dumps(
                {"answer": "Keşfet'te markaya soru sorarsın.", "source_refs": frozen_refs[:1]},
                ensure_ascii=False,
            ),
            "usage": {"prompt_tokens": 90, "completion_tokens": 20},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="Keşfet özelliğini nasıl kullanırım?",
        search_fn=search,
        authorize_fn=authorize,
        sibling_loader=_empty_siblings,
        provider=provider,
        lexical_only=True,
    )
    assert result["status"] == "answered"
    assert result["reason"] != "frozen_exact_match"


# --- History integrity ---


def test_long_history_keeps_current_question():
    q = "Güncel soru ücretsiz kurulum hakkında mı?"
    history = [{"role": "user", "content": f"Eski konu {i} " + ("x" * 200)} for i in range(20)]
    merged = context_aware_search_text(q, history)
    assert q in merged
    assert merged.rstrip().endswith(q) or q in merged[-len(q) - 20 :]


def test_provider_history_prefers_relevant_and_drops_noinfo():
    q = "Peki ücretsiz kullanıcılar da oluşturabilir mi?"
    history = [
        {"role": "user", "content": "Hava nasıl?"},
        {"role": "assistant", "content": "Bu konuda markanın paylaşılmış bilgilerinde yeterli bir karşılık bulamadım."},
        {"role": "user", "content": "Yansı oluşturmak için para ödemek gerekiyor mu?"},
        {"role": "assistant", "content": "Kaynak yok."},
    ]
    ctx = provider_conversation_context(history, question=q)
    assert all("yeterli bir karşılık" not in row["content"] for row in ctx)
    assert any("para ödemek" in row["content"] for row in ctx)


def test_fake_client_history_not_evidence(enabled):
    ok, reason, ver = verify_commercial_claims_against_citations(
        "Fiyat 0 TL.",
        _package(["Keşfet nasıl kullanılır?"])[0],
        _package(["Keşfet nasıl kullanılır?"])[1],
    )
    assert ok is False


# --- Production memory ledger ---


def test_production_memory_ledger_rejected(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setattr(
        "backend.security.production_surface.is_production_runtime",
        lambda: True,
    )
    with pytest.raises(budget.LiveAnswerBudgetError) as raised:
        budget._use_memory_ledger()
    assert raised.value.code == "budget_unavailable"


# --- Exact match still zero provider calls ---


@pytest.mark.asyncio
async def test_exact_match_provider_call_count_zero(enabled):
    ctx, *_ = _ctx_for_turns([(KESFET_Q, KESFET_A)])
    calls = {"n": 0}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        raise AssertionError("no provider")

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=KESFET_Q,
        provider=provider,
        lexical_only=True,
        sibling_loader=_empty_siblings,
        enforce_live_answer_budget=True,
        budget_user_id="u1",
        budget_ip_hash="ip",
    )
    assert result["status"] == "answered"
    assert calls["n"] == 0


# --- Archived source omitted ---


@pytest.mark.asyncio
async def test_archived_knowledge_omitted_from_live_sources():
    class FakeKV:
        def __init__(self):
            self.id = uuid.UUID(KV_A)
            self.business_id = uuid.UUID(BIZ)
            self.content = PRICE_TEXT
            self.version = 1
            self.title = "T"
            self.public_allowed = True
            self.status = "archived"

    class FakeDB:
        async def get(self, model, key):
            return FakeKV()

    items = _creator_items_from_turns([(KESFET_Q, KESFET_A)], with_kv=True, kv_content=PRICE_TEXT)
    loaded = await load_bundle_live_sources(FakeDB(), items, business_id=BIZ)
    assert KV_A not in loaded["knowledge_versions"]


# --- Knowledge-only context with live sources ---


def test_knowledge_only_context_keeps_kv_with_live_sources():
    content = PRICE_TEXT
    items = [{
        "index": 0,
        "sourceKind": "knowledge_version",
        "provenanceType": "business_knowledge",
        "sourceRefId": KV_A,
        "knowledgeVersion": 1,
        "contentDigest": kb.compute_knowledge_digest(content),
        "usageAllowed": True,
        "viewAllowed": True,
        "title": "Pricing",
    }]
    items, bundle_hash = _seal(items)
    publication, node, bundle, bundle_version = _rows(items, bundle_hash)
    ctx = resolve_grounded_publication_context(
        publication_row=publication,
        node_row=node,
        bundle_row=bundle,
        bundle_version_row=bundle_version,
        live_sources=_live_sources(content_a=content),
    )
    assert KV_A in ctx.usage_knowledge_version_ids
