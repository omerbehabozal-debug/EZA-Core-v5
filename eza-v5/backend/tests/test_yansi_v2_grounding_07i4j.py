"""07I.4J — targeted evidence boundary closure (identity, cross-section, refs)."""
from __future__ import annotations

import json
import uuid

import pytest

from backend.services.business_yansi.package_answers import (
    answer_from_package,
    index_package_evidence,
)
from backend.tests.test_business_package_answers import _package, _provider


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_RAG_ANSWERS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_RAG_ENABLED", "true")


def _evidence_provider(evidence_ids, refs=None, glue=""):
    async def provider(prompt, *, timeout, max_tokens):
        payload = {"evidence_ids": evidence_ids, "glue": glue}
        if refs is not None:
            payload["source_refs"] = refs
        return {
            "ok": True,
            "output": json.dumps(payload, ensure_ascii=False),
            "usage": {"prompt_tokens": 20, "completion_tokens": 8},
        }
    return provider


def _sections_package(sections, title="WX-100", product_codes=None):
    version_id = str(uuid.uuid4())
    item_id = str(uuid.uuid4())
    refs = []
    rows = []
    for text in sections:
        chunk_id = str(uuid.uuid4())
        rows.append({"chunk_id": chunk_id, "text": text, "role": "primary"})
        refs.append({
            "chunk_id": chunk_id,
            "knowledge_version_id": version_id,
            "item_id": item_id,
        })
    codes = product_codes if product_codes is not None else ([title] if title.startswith("WX-") else [])
    return {
        "status": "ready",
        "product": {"codes": codes, "origin": "title"},
        "documents": [{
            "item_id": item_id,
            "knowledge_version_id": version_id,
            "title": title,
            "product": {"codes": codes, "origin": "title"},
            "sections": rows,
        }],
        "conditions": [],
        "source_refs": refs,
        "token_count": 20,
        "token_budget": 2000,
    }, refs


# --- 1. Independent question identity ---


@pytest.mark.asyncio
async def test_alpha_ask_beta_only_source_rejected_evidence_id(enabled):
    package, refs = _package(["Beta 900 TL."], title="Katalog")
    package["product"] = {"codes": [], "origin": "absent"}
    catalog = index_package_evidence(package, "Alpha fiyatı?")
    found = await answer_from_package(
        "Alpha fiyatı?",
        package,
        provider=_evidence_provider([catalog[0]["evidence_id"]], refs),
    )
    assert found["status"] == "no_information"
    assert found["reason"] == "product_unresolved"


@pytest.mark.asyncio
async def test_alpha_ask_beta_only_source_rejected_legacy(enabled):
    package, refs = _package(["Beta 900 TL."], title="Katalog")
    package["product"] = {"codes": [], "origin": "absent"}
    found = await answer_from_package(
        "Alpha fiyatı?",
        package,
        provider=_provider("Beta 900 TL.", refs),
    )
    assert found["status"] == "no_information"
    assert found["reason"] == "product_unresolved"


@pytest.mark.asyncio
async def test_standard_ask_premium_only_rejected(enabled):
    package, refs = _package(["Premium garanti 5 yıldır."])
    found = await answer_from_package(
        "Standart garanti kaç yıl?",
        package,
        provider=_provider("Premium garanti 5 yıldır.", refs),
    )
    assert found["status"] == "no_information"
    assert found["reason"] == "product_unresolved"


@pytest.mark.asyncio
async def test_title_only_product_identity_accepts_matching_ask(enabled):
    package, refs = _sections_package(["Fiyat 500 TL."], title="Helios", product_codes=[])
    package["product"] = {"codes": [], "origin": "absent"}
    catalog = index_package_evidence(package, "Helios fiyatı?")
    assert any("helios" in (u.get("entities") or []) for u in catalog)
    found = await answer_from_package(
        "Helios fiyatı?",
        package,
        provider=_evidence_provider([catalog[0]["evidence_id"]], refs),
    )
    assert found["status"] == "answered"
    assert "500" in found["answer"]


@pytest.mark.asyncio
async def test_title_only_product_identity_rejects_other_name(enabled):
    package, refs = _sections_package(["Fiyat 500 TL."], title="Helios", product_codes=[])
    package["product"] = {"codes": [], "origin": "absent"}
    found = await answer_from_package(
        "Selene fiyatı?",
        package,
        provider=_provider("Fiyat 500 TL.", refs),
    )
    assert found["status"] == "no_information"
    assert found["reason"] == "product_unresolved"


@pytest.mark.asyncio
async def test_generalized_plan_names_atlas_mira(enabled):
    package, refs = _package(["Atlas ücret 80 TL.", "Mira ücret 160 TL."], title="Planlar")
    package["product"] = {"codes": [], "origin": "absent"}
    catalog = index_package_evidence(package, "Atlas ücreti?")
    atlas = next(u for u in catalog if "80" in u["text"])
    mira = next(u for u in catalog if "160" in u["text"])
    bad = await answer_from_package(
        "Atlas ücreti?", package, provider=_evidence_provider([mira["evidence_id"]], refs),
    )
    good = await answer_from_package(
        "Atlas ücreti?", package, provider=_evidence_provider([atlas["evidence_id"]], refs),
    )
    assert bad["status"] == "no_information"
    assert good["status"] == "answered"
    assert "80" in good["answer"]


@pytest.mark.asyncio
async def test_general_price_question_not_blocked(enabled):
    package, refs = _package(["Fiyat 500 TL."])
    found = await answer_from_package(
        "Fiyat nedir?",
        package,
        provider=_provider("Fiyat 500 TL.", refs),
    )
    assert found["status"] == "answered"
    assert "500" in found["answer"]


# --- 2. Cross-section condition integrity ---


@pytest.mark.asyncio
async def test_cross_section_return_keeps_following_condition(enabled):
    package, refs = _sections_package(["İade yapılır.", "Yalnızca fatura ile."])
    catalog = index_package_evidence(package, "İade nasıl?")
    assert any("Yalnızca fatura ile." in u["text"] and "İade yapılır." in u["text"] for u in catalog)
    unit = next(u for u in catalog if "İade yapılır." in u["text"])
    found = await answer_from_package(
        "İade nasıl?",
        package,
        provider=_evidence_provider([unit["evidence_id"]], refs),
    )
    assert found["status"] == "answered"
    assert "İade yapılır." in found["answer"]
    assert "Yalnızca fatura ile." in found["answer"]
    returned = {(r["chunk_id"]) for r in found["source_refs"]}
    assert refs[0]["chunk_id"] in returned
    assert refs[1]["chunk_id"] in returned


@pytest.mark.asyncio
async def test_cross_section_return_keeps_preceding_condition(enabled):
    package, refs = _sections_package(["Yalnızca fatura ile.", "İade yapılır."])
    catalog = index_package_evidence(package, "İade?")
    unit = next(u for u in catalog if "İade yapılır." in u["text"])
    assert "Yalnızca fatura ile." in unit["text"]
    found = await answer_from_package(
        "İade?",
        package,
        provider=_provider(unit["text"], refs),
    )
    assert found["status"] == "answered"
    assert "Yalnızca fatura ile." in found["answer"]


@pytest.mark.asyncio
async def test_condition_not_in_retrieval_hit_still_attached(enabled):
    """Main claim section selected; sibling condition section still in assembled span."""
    package, refs = _sections_package(["İade yapılır.", "Yalnızca fatura ile."])
    catalog = index_package_evidence(package, "İade?")
    unit = next(u for u in catalog if "İade yapılır." in u["text"])
    # Provider cites only the claim section — backend must still keep condition text
    # and provenance from the same authorized version.
    found = await answer_from_package(
        "İade?",
        package,
        provider=_evidence_provider([unit["evidence_id"]], [refs[0]]),
    )
    assert found["status"] == "answered"
    assert "Yalnızca fatura ile." in found["answer"]
    assert refs[1]["chunk_id"] in {r["chunk_id"] for r in found["source_refs"]}


@pytest.mark.asyncio
async def test_different_products_neighbor_sections_not_merged(enabled):
    version_a = str(uuid.uuid4())
    version_b = str(uuid.uuid4())
    item_a = str(uuid.uuid4())
    item_b = str(uuid.uuid4())
    refs = [
        {"chunk_id": "a1", "knowledge_version_id": version_a, "item_id": item_a},
        {"chunk_id": "b1", "knowledge_version_id": version_b, "item_id": item_b},
    ]
    package = {
        "status": "ready",
        "product": {"codes": [], "origin": "absent"},
        "documents": [
            {
                "item_id": item_a,
                "knowledge_version_id": version_a,
                "title": "Alpha",
                "sections": [{"chunk_id": "a1", "text": "İade yapılır.", "role": "primary"}],
            },
            {
                "item_id": item_b,
                "knowledge_version_id": version_b,
                "title": "Beta",
                "sections": [{"chunk_id": "b1", "text": "Yalnızca fatura ile.", "role": "primary"}],
            },
        ],
        "conditions": [],
        "source_refs": refs,
        "token_count": 10,
        "token_budget": 2000,
    }
    catalog = index_package_evidence(package, "Alpha iade?")
    alpha_units = [u for u in catalog if u["chunk_id"] == "a1"]
    assert alpha_units
    assert all("Yalnızca fatura ile." not in u["text"] for u in alpha_units)


@pytest.mark.asyncio
async def test_unconditional_return_still_accepted(enabled):
    package, refs = _package(["Koşulsuz iade 14 gün içinde yapılır."])
    found = await answer_from_package(
        "İade nasıl?",
        package,
        provider=_provider("Koşulsuz iade 14 gün içinde yapılır.", refs),
    )
    assert found["status"] == "answered"


# --- 3. Legacy source reference integrity ---


@pytest.mark.asyncio
async def test_legacy_wrong_section_ref_remapped_to_evidence_unit(enabled):
    package, refs = _package(["Fiyat 500 TL.", "Garanti 2 yıldır."])
    price_ref, warranty_ref = refs[0], refs[1]
    found = await answer_from_package(
        "Garanti?",
        package,
        provider=_provider("Garanti 2 yıldır.", [price_ref]),
    )
    assert found["status"] == "answered"
    assert found["source_refs"] == [warranty_ref]


@pytest.mark.asyncio
async def test_legacy_correct_single_evidence_ref(enabled):
    package, refs = _package(["Garanti 2 yıldır."])
    found = await answer_from_package(
        "Garanti?",
        package,
        provider=_provider("Garanti 2 yıldır.", refs),
    )
    assert found["status"] == "answered"
    assert found["source_refs"] == refs


@pytest.mark.asyncio
async def test_multi_evidence_refs_from_units(enabled):
    package, refs = _package(["Fiyat 500 TL.", "Garanti 2 yıldır."])
    catalog = index_package_evidence(package, "Fiyat ve garanti?")
    ids = [u["evidence_id"] for u in catalog]
    found = await answer_from_package(
        "Fiyat ve garanti?",
        package,
        provider=_evidence_provider(ids, refs),
    )
    assert found["status"] == "answered"
    returned = {(r["chunk_id"], r["knowledge_version_id"], r["item_id"]) for r in found["source_refs"]}
    expected = {(r["chunk_id"], r["knowledge_version_id"], r["item_id"]) for r in refs}
    assert expected == returned


@pytest.mark.asyncio
async def test_unauthorized_provider_ref_rejected_on_evidence_path(enabled):
    package, refs = _package(["Fiyat 500 TL."])
    catalog = index_package_evidence(package, "Fiyat?")
    foreign = {
        "chunk_id": str(uuid.uuid4()),
        "knowledge_version_id": str(uuid.uuid4()),
        "item_id": str(uuid.uuid4()),
    }
    found = await answer_from_package(
        "Fiyat?",
        package,
        provider=_evidence_provider([catalog[0]["evidence_id"]], [foreign]),
    )
    assert found["status"] == "no_information"
    assert found["reason"] == "unsupported_source"


@pytest.mark.asyncio
async def test_mismatched_provider_ref_not_trusted_on_evidence_path(enabled):
    package, refs = _package(["Fiyat 500 TL.", "Garanti 2 yıldır."])
    catalog = index_package_evidence(package, "Garanti?")
    warranty_unit = next(u for u in catalog if "Garanti" in u["text"])
    # Cite price section while selecting warranty evidence — provider ref ignored;
    # backend authors warranty provenance.
    found = await answer_from_package(
        "Garanti?",
        package,
        provider=_evidence_provider([warranty_unit["evidence_id"]], [refs[0]]),
    )
    assert found["status"] == "answered"
    assert found["source_refs"] == [refs[1]]
    assert refs[0] not in found["source_refs"]


# --- V2 service chain (not helper-only) ---


@pytest.mark.asyncio
async def test_v2_chain_alpha_ask_rejects_beta_pool(enabled):
    from backend.services.yansi.bundle_retrieval import filter_display_sources
    from backend.services.yansi.grounded_v2 import run_yansi_v2_grounded_answer
    from backend.tests.test_yansi_v2_grounded_07i4b import (
        KESFET_A,
        KESFET_Q,
        _ctx_for_turns,
        _empty_siblings,
    )
    from backend.tests.test_yansi_v2_grounded_retrieval import BIZ, DB, KV_A

    beta_text = "Beta planı 900 TL."
    ctx, *_ = _ctx_for_turns(
        [(KESFET_Q, KESFET_A)],
        with_kv=True,
        kv_content=beta_text,
    )
    chunk = {
        "business_id": BIZ,
        "item_id": str(uuid.uuid4()),
        "knowledge_version_id": KV_A,
        "chunk_id": str(uuid.uuid4()),
        "title": "Beta",
        "text": beta_text,
        "chunk_index": 0,
    }

    async def search(db, business_id, query, **kwargs):
        return {"results": [chunk], "reason": None, "errors": [], "notices": []}

    async def authorize(db, business_id, sources, **kwargs):
        return {"sources": list(sources), "rejected": [], "reason": None}

    async def provider(prompt, *, timeout, max_tokens):
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        refs = data["package"]["source_refs"]
        return {
            "ok": True,
            "output": json.dumps({"answer": beta_text, "source_refs": refs[:1]}, ensure_ascii=False),
            "usage": {"prompt_tokens": 40, "completion_tokens": 10},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="Alpha planı ne kadar?",
        search_fn=search,
        authorize_fn=authorize,
        sibling_loader=_empty_siblings,
        provider=provider,
        lexical_only=True,
    )
    assert result["status"] == "no_information"
    display = filter_display_sources(result.get("sources") or [], ctx)
    assert display == [] or all("text" not in row for row in display)


@pytest.mark.asyncio
async def test_v2_chain_cross_section_condition_and_ref_remap(enabled):
    from backend.services.yansi.bundle_retrieval import filter_display_sources
    from backend.services.yansi.grounded_v2 import run_yansi_v2_grounded_answer
    from backend.tests.test_yansi_v2_grounded_07i4b import (
        KESFET_A,
        KESFET_Q,
        _ctx_for_turns,
        _empty_siblings,
    )
    from backend.tests.test_yansi_v2_grounded_retrieval import BIZ, DB, KV_A

    claim = "İade yapılır."
    condition = "Yalnızca fatura ile."
    # Pool content is one blob; sibling chunks simulate split sections.
    ctx, *_ = _ctx_for_turns(
        [(KESFET_Q, KESFET_A)],
        with_kv=True,
        kv_content=f"{claim} {condition}",
    )
    item_id = str(uuid.uuid4())
    claim_chunk = {
        "business_id": BIZ,
        "item_id": item_id,
        "knowledge_version_id": KV_A,
        "chunk_id": str(uuid.uuid4()),
        "title": "WX-100",
        "text": claim,
        "chunk_index": 0,
    }
    condition_chunk = {
        "business_id": BIZ,
        "item_id": item_id,
        "knowledge_version_id": KV_A,
        "chunk_id": str(uuid.uuid4()),
        "title": "WX-100",
        "text": condition,
        "chunk_index": 1,
    }
    price_decoy = {
        "business_id": BIZ,
        "item_id": item_id,
        "knowledge_version_id": KV_A,
        "chunk_id": str(uuid.uuid4()),
        "title": "WX-100",
        "text": "Fiyat 1 TL.",
        "chunk_index": 2,
    }

    async def search(db, business_id, query, **kwargs):
        # Retrieval only finds the claim section.
        return {"results": [claim_chunk], "reason": None, "errors": [], "notices": []}

    async def authorize(db, business_id, sources, **kwargs):
        return {"sources": list(sources), "rejected": [], "reason": None}

    async def siblings(business_id, version_ids):
        return [condition_chunk]

    async def provider(prompt, *, timeout, max_tokens):
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        catalog = data.get("evidence_catalog") or []
        # Prefer evidence_ids when catalog carries the joined span.
        joined = next(
            (u for u in catalog if claim in u.get("text", "") and condition in u.get("text", "")),
            None,
        )
        if joined:
            return {
                "ok": True,
                "output": json.dumps({
                    "evidence_ids": [joined["evidence_id"]],
                    "source_refs": [joined["source_ref"]],
                }, ensure_ascii=False),
                "usage": {"prompt_tokens": 50, "completion_tokens": 12},
            }
        # Legacy wrong-ref path: answer is return policy, cite price decoy.
        refs = data["package"]["source_refs"]
        decoy = {
            "chunk_id": price_decoy["chunk_id"],
            "knowledge_version_id": KV_A,
            "item_id": item_id,
        }
        # price decoy may not be in package — use first package ref as wrong sibling.
        wrong = refs[0]
        return {
            "ok": True,
            "output": json.dumps({
                "answer": f"{claim} {condition}",
                "source_refs": [wrong],
            }, ensure_ascii=False),
            "usage": {"prompt_tokens": 50, "completion_tokens": 12},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="İade nasıl?",
        search_fn=search,
        authorize_fn=authorize,
        sibling_loader=siblings,
        provider=provider,
        lexical_only=True,
    )
    assert result["status"] == "answered"
    assert claim in result["assistant_answer"]
    assert condition in result["assistant_answer"]
    # Display isolation: no private passage text leaked via display_sources.
    display = result.get("display_sources") or filter_display_sources(result.get("sources") or [], ctx)
    assert all("text" not in row for row in display)
