"""07I.4H — evidence-bound response assembly & generalized Codex counters."""
from __future__ import annotations

import json
import uuid

import pytest

from backend.services.business_yansi.package_answers import (
    answer_from_package,
    assemble_answer_from_evidence,
    index_package_evidence,
)
from backend.tests.test_business_package_answers import _package, _provider


def _bound_ok(status: str) -> bool:
    return status in {"evidence_bound", "extractive"}


@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setenv("BILIGN_BUSINESS_RAG_ANSWERS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_RAG_ENABLED", "true")


def _evidence_provider(evidence_ids, refs, glue=""):
    async def provider(prompt, *, timeout, max_tokens):
        assert "evidence_catalog" in prompt
        return {
            "ok": True,
            "output": json.dumps(
                {"evidence_ids": evidence_ids, "glue": glue, "source_refs": refs},
                ensure_ascii=False,
            ),
            "usage": {"prompt_tokens": 40, "completion_tokens": 12},
        }
    return provider


# --- Question–evidence binding ---


@pytest.mark.asyncio
async def test_alpha_question_rejects_beta_evidence_id(enabled):
    package, refs = _package(["Alpha 500 TL.", "Beta 900 TL."], title="Katalog")
    package["product"] = {"codes": [], "origin": "absent"}
    catalog = index_package_evidence(package, "Alpha fiyatı nedir?")
    beta = next(u for u in catalog if "900" in u["text"])
    found = await answer_from_package(
        "Alpha fiyatı nedir?",
        package,
        provider=_evidence_provider([beta["evidence_id"]], refs),
    )
    assert found["status"] == "no_information"


@pytest.mark.asyncio
async def test_alpha_question_accepts_alpha_evidence_id(enabled):
    package, refs = _package(["Alpha 500 TL.", "Beta 900 TL."], title="Katalog")
    package["product"] = {"codes": [], "origin": "absent"}
    catalog = index_package_evidence(package, "Alpha fiyatı nedir?")
    alpha = next(u for u in catalog if "500" in u["text"])
    found = await answer_from_package(
        "Alpha fiyatı nedir?",
        package,
        provider=_evidence_provider([alpha["evidence_id"]], refs),
    )
    assert found["status"] == "answered"
    assert found["answer"] == "Alpha 500 TL."
    assert _bound_ok(found["commercial_verification"])


@pytest.mark.asyncio
async def test_standard_question_rejects_premium_span(enabled):
    package, refs = _package([
        "Standart garanti 2 yıldır.",
        "Premium garanti 5 yıldır.",
    ])
    catalog = index_package_evidence(package, "Standart garanti kaç yıl?")
    premium = next(u for u in catalog if "5 yıl" in u["text"])
    found = await answer_from_package(
        "Standart garanti kaç yıl?",
        package,
        provider=_evidence_provider([premium["evidence_id"]], refs),
    )
    assert found["status"] == "no_information"


@pytest.mark.asyncio
async def test_generalized_plan_names_nova_orbit(enabled):
    package, refs = _package(["Nova ücret 120 TL.", "Orbit ücret 240 TL."], title="Planlar")
    package["product"] = {"codes": [], "origin": "absent"}
    catalog = index_package_evidence(package, "Nova ücreti?")
    orbit = next(u for u in catalog if "240" in u["text"])
    nova = next(u for u in catalog if "120" in u["text"])
    bad = await answer_from_package(
        "Nova ücreti?", package, provider=_evidence_provider([orbit["evidence_id"]], refs),
    )
    good = await answer_from_package(
        "Nova ücreti?", package, provider=_evidence_provider([nova["evidence_id"]], refs),
    )
    assert bad["status"] == "no_information"
    assert good["status"] == "answered"
    assert "120" in good["answer"]


# --- Condition integrity ---


@pytest.mark.asyncio
async def test_preceding_condition_kept_in_assembled_return(enabled):
    text = "Yalnızca fatura ile. İade yapılır."
    package, refs = _package([text])
    catalog = index_package_evidence(package, "İade nasıl?")
    assert len(catalog) == 1
    assert "Yalnızca fatura ile." in catalog[0]["text"]
    assert "İade yapılır." in catalog[0]["text"]
    found = await answer_from_package(
        "İade nasıl?",
        package,
        provider=_evidence_provider([catalog[0]["evidence_id"]], refs),
    )
    assert found["status"] == "answered"
    assert "Yalnızca fatura ile." in found["answer"]
    assert "İade yapılır." in found["answer"]


@pytest.mark.asyncio
async def test_condition_only_drop_via_legacy_answer_rejected(enabled):
    package, refs = _package(["Yalnızca fatura ile. İade yapılır."])
    found = await answer_from_package(
        "İade nasıl?",
        package,
        provider=_provider("İade yapılır.", refs),
    )
    assert found["status"] == "no_information"


# --- Brand claim vs general explanation ---


@pytest.mark.asyncio
async def test_lifetime_support_invention_rejected(enabled):
    package, refs = _package(["Malzeme mavidir."])
    found = await answer_from_package(
        "Bu paket ne sunar?",
        package,
        provider=_provider("Bu paket size ömür boyu destek sunar.", refs),
    )
    assert found["status"] == "no_information"
    assert found["reason"] == "unsupported_claim"


@pytest.mark.asyncio
async def test_generalized_service_invention_rejected(enabled):
    package, refs = _package(["Kutu kartondandır."])
    found = await answer_from_package(
        "Servis?",
        package,
        provider=_provider("Ücretsiz kurulum ve 7/24 destek sağlarız.", refs),
    )
    assert found["status"] == "no_information"


@pytest.mark.asyncio
async def test_glue_cannot_invent_commitment(enabled):
    package, refs = _package(["Fiyat 500 TL."])
    catalog = index_package_evidence(package, "Fiyat?")
    found = await answer_from_package(
        "Fiyat?",
        package,
        provider=_evidence_provider(
            [catalog[0]["evidence_id"]],
            refs,
            glue="Ayrıca ömür boyu destek sunarız.",
        ),
    )
    assert found["status"] == "no_information"


# --- Multi-attribute ---


@pytest.mark.asyncio
async def test_multi_span_price_and_warranty(enabled):
    package, refs = _package(["Fiyat 500 TL.", "Garanti 2 yıldır."])
    catalog = index_package_evidence(package, "Fiyat ve garanti?")
    ids = [u["evidence_id"] for u in catalog]
    assert len(ids) >= 2
    found = await answer_from_package(
        "Fiyat ve garanti?",
        package,
        provider=_evidence_provider(ids, refs),
    )
    assert found["status"] == "answered"
    assert "500" in found["answer"] and "2 yıl" in found["answer"]
    assert _bound_ok(found["commercial_verification"])


@pytest.mark.asyncio
async def test_multi_span_conflict_same_topic_rejected(enabled):
    package, refs = _package(["Garanti 2 yıldır.", "Garanti 5 yıldır."])
    catalog = index_package_evidence(package, "Garanti?")
    # Conflicting unscoped warranties should not both assemble.
    if len(catalog) < 2:
        pytest.skip("catalog collapsed conflicted spans")
    found = await answer_from_package(
        "Garanti?",
        package,
        provider=_evidence_provider([u["evidence_id"] for u in catalog], refs),
    )
    assert found["status"] == "no_information"
    assert found["reason"] in {"source_conflict", "unsupported_claim"}


# --- Assembly helper ---


def test_assemble_preserves_order_and_conditions():
    units = [
        {"text": "Yalnızca fatura ile. İade yapılır."},
        {"text": "Fiyat 500 TL."},
    ]
    assert assemble_answer_from_evidence(units) == (
        "Yalnızca fatura ile. İade yapılır. Fiyat 500 TL."
    )


@pytest.mark.asyncio
async def test_ambiguous_product_codes_clarify(enabled):
    package, refs = _package(["Garanti 2 yıldır."], title="WX-100")
    found = await answer_from_package(
        "WX-100 ve WX-200 garantisi?",
        package,
        provider=_provider("Garanti 2 yıldır.", refs),
    )
    assert found["status"] == "no_information"
    assert found["reason"] == "product_ambiguous"
