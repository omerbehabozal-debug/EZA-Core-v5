"""07I.4F — evidence-preserving commercial answers & Codex counter-examples."""
from __future__ import annotations

import uuid

import pytest

from backend.services.business_yansi.package_answers import (
    answer_from_package,
    verify_commercial_claims_against_citations,
)
from backend.services.yansi.live_sources_loader import (
    LiveSourcesLoadError,
    load_bundle_live_sources,
)
from backend.tests.test_business_package_answers import _package, _provider
from backend.tests.test_yansi_v2_grounded_07i4b import (
    KESFET_A,
    KESFET_Q,
    PRICE_TEXT,
    _creator_items_from_turns,
)
from backend.tests.test_yansi_v2_grounded_retrieval import BIZ, KV_A, enabled


# --- Codex counter-examples (negatives) ---


@pytest.mark.asyncio
async def test_codex_warranty_year_to_month_rejected(enabled):
    package, refs = _package(["Garanti 2 yıldır."])
    found = await answer_from_package(
        "Garanti süresi?",
        package,
        provider=_provider("Garanti 2 aydır.", refs),
    )
    assert found["status"] == "no_information"
    assert found["commercial_verification"] == "failed"


@pytest.mark.asyncio
async def test_codex_alpha_beta_price_swap_rejected(enabled):
    package, refs = _package(
        ["Alpha 500 TL.", "Beta 900 TL."],
        title="Katalog",
    )
    package["product"] = {"codes": [], "origin": "absent"}
    found = await answer_from_package(
        "Alpha fiyatı?",
        package,
        provider=_provider("Alpha 900 TL.", refs),
    )
    assert found["status"] == "no_information"
    assert found["reason"] == "unsupported_claim"


@pytest.mark.asyncio
async def test_codex_standard_premium_warranty_swap_rejected(enabled):
    package, refs = _package([
        "Standart garanti 2 yıldır.",
        "Premium garanti 5 yıldır.",
    ])
    found = await answer_from_package(
        "Standart garanti kaç yıl?",
        package,
        provider=_provider("Standart garanti 5 yıldır.", refs),
    )
    assert found["status"] == "no_information"


@pytest.mark.asyncio
async def test_codex_conditional_delivery_dropped_rejected(enabled):
    package, refs = _package(["Stok varsa 3 günde teslim edilir."])
    found = await answer_from_package(
        "Teslimat ne kadar sürer?",
        package,
        provider=_provider("3 günde teslim edilir.", refs),
    )
    assert found["status"] == "no_information"


@pytest.mark.asyncio
async def test_codex_conditional_return_dropped_rejected(enabled):
    package, refs = _package(["Yalnızca faturayla iade yapılır."])
    found = await answer_from_package(
        "İade nasıl?",
        package,
        provider=_provider("İade yapılır.", refs),
    )
    assert found["status"] == "no_information"


@pytest.mark.asyncio
async def test_codex_wx99_digit_bleed_rejected(enabled):
    package, refs = _package(["WX-99 garanti 2 yıldır."], title="WX-99")
    package["product"] = {"codes": ["WX-99"], "origin": "title"}
    found = await answer_from_package(
        "WX-99 garantisi kaç yıl?",
        package,
        provider=_provider("WX-99 garanti 99 yıldır.", refs),
    )
    assert found["status"] == "no_information"
    assert found["reason"] == "unsupported_claim"


# --- Codex positive ---


@pytest.mark.asyncio
async def test_codex_unconditional_return_extractive_accepted(enabled):
    text = "Koşulsuz iade 14 gün içinde yapılır."
    package, refs = _package([text])
    found = await answer_from_package(
        "İade nasıl?",
        package,
        provider=_provider(text, refs),
    )
    assert found["status"] == "answered"
    assert found["answer"] == text
    assert found["commercial_verification"] in {"extractive", "evidence_bound"}


def test_extractive_status_is_not_full_nli():
    """Document the verification contract: extractive ≠ semantic NLI."""
    package, refs = _package(["Fiyat 500 TL."])
    ok, reason, status = verify_commercial_claims_against_citations(
        "Fiyat 500 TL.", package, refs, question="Fiyat?",
    )
    assert ok is True
    assert status == "extractive"
    assert reason is None


# --- Fresh projection / status policy (unit) ---


@pytest.mark.asyncio
async def test_draft_knowledge_omitted_from_live_sources():
    class FakeKV:
        def __init__(self):
            self.id = uuid.UUID(KV_A)
            self.business_id = uuid.UUID(BIZ)
            self.content = PRICE_TEXT
            self.version = 1
            self.title = "T"
            self.public_allowed = True
            self.status = "draft"

    class FakeDB:
        async def get(self, model, key):
            return FakeKV()

    items = _creator_items_from_turns([(KESFET_Q, KESFET_A)], with_kv=True, kv_content=PRICE_TEXT)
    loaded = await load_bundle_live_sources(FakeDB(), items, business_id=BIZ)
    assert KV_A not in loaded["knowledge_versions"]


@pytest.mark.asyncio
async def test_review_knowledge_omitted_from_live_sources():
    class FakeKV:
        def __init__(self):
            self.id = uuid.UUID(KV_A)
            self.business_id = uuid.UUID(BIZ)
            self.content = PRICE_TEXT
            self.version = 1
            self.title = "T"
            self.public_allowed = True
            self.status = "review"

    class FakeDB:
        async def get(self, model, key):
            return FakeKV()

    items = _creator_items_from_turns([(KESFET_Q, KESFET_A)], with_kv=True, kv_content=PRICE_TEXT)
    loaded = await load_bundle_live_sources(FakeDB(), items, business_id=BIZ)
    assert KV_A not in loaded["knowledge_versions"]


@pytest.mark.asyncio
async def test_live_sources_db_error_distinct_from_missing():
    class BoomDB:
        async def get(self, model, key):
            raise RuntimeError("connection reset")

        # Prefer execute path so bulk load raises through the wrapper.
        async def execute(self, stmt):  # noqa: ARG002
            raise RuntimeError("connection reset")

        @property
        def no_autoflush(self):
            from contextlib import nullcontext
            return nullcontext()

    items = [{
        "sourceKind": "knowledge_version",
        "sourceRefId": KV_A,
    }]
    with pytest.raises(LiveSourcesLoadError) as raised:
        await load_bundle_live_sources(BoomDB(), items, business_id=BIZ)
    assert raised.value.code == "live_sources_unavailable"


@pytest.mark.asyncio
async def test_approved_knowledge_loaded_via_get_fallback():
    class FakeKV:
        def __init__(self):
            self.id = uuid.UUID(KV_A)
            self.business_id = uuid.UUID(BIZ)
            self.content = PRICE_TEXT
            self.version = 2
            self.title = "Pricing"
            self.public_allowed = True
            self.status = "approved"

    class FakeDB:
        async def get(self, model, key):
            return FakeKV()

    items = _creator_items_from_turns([(KESFET_Q, KESFET_A)], with_kv=True, kv_content=PRICE_TEXT)
    loaded = await load_bundle_live_sources(FakeDB(), items, business_id=BIZ)
    row = loaded["knowledge_versions"][KV_A]
    assert row["content"] == PRICE_TEXT
    assert row["version"] == 2
    assert row["status"] == "approved"
    # Scalar dict — not an ORM instance.
    assert not hasattr(row, "__table__")
