"""07I.5C — Business flexible_grounded live answer engine (fixtures / mocks only)."""
from __future__ import annotations

import json
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.core.utils.dependencies import Base
from backend.models.business_yansi import BusinessProfile
from backend.models.mirror_network import MirrorNetworkNode, YansiPublicationVersionV2
from backend.models.production import Organization, User
from backend.models.yansi_knowledge_bundle import YansiKnowledgeBundle, YansiKnowledgeBundleVersion
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.yansi import knowledge_bundle as kb
from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi.continuation_v2 import (
    answer_yansi_v2_continuation,
    bind_yansi_v2_history,
)
from backend.services.yansi.dual_mode_policy import (
    FLEXIBLE_LIVE_ANSWERS_ENABLED,
    flexible_live_answers_allowed,
)
from backend.services.yansi.flexible_answers import (
    ATTR_BRAND,
    ATTR_GENERAL,
    ATTR_MISSING,
    RESPONSE_CONTRACT_VERSION,
    classify_flexible_intent,
)
from backend.services.yansi.grounded_v2 import run_yansi_v2_grounded_answer
from backend.services.yansi.publication_context import resolve_grounded_publication_context
from backend.tests.test_yansi_v2_grounded_07i4b import (
    KESFET_A,
    KESFET_Q,
    _creator_items_from_turns,
    _frozen_manifest,
)
from backend.tests.test_yansi_v2_grounded_retrieval import (
    BIZ,
    BUNDLE_VER,
    DB,
    KV_A,
    NODE,
    _live_sources,
    _rows,
    _seal,
    enabled,
)


POLICY_FLEX = {
    "schemaVersion": "business-answer-policy-v1",
    "mode": "flexible_grounded",
}
POLICY_STRICT = {
    "schemaVersion": "business-answer-policy-v1",
    "mode": "strict_grounded",
}

CROISSANT_NOTE = "Kruvasanlarımız günlük olarak üretilmektedir."
CROISSANT_Q = "Kruvasanlarınız her gün taze mi?"
ORIGIN_Q = "Kruvasanın kökeni nedir?"
PRICE_Q = "Kruvasanın güncel fiyatı nedir?"
MIXED_Q = "Kruvasanlarınız taze mi ve kruvasanın kökeni nedir?"


@pytest.fixture(autouse=True)
def _flags_and_budget(monkeypatch, enabled):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "50")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_ANON_DAILY_LIMIT", "20")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_LIMIT", "500")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_BUSINESS_DAILY_USD", "2")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_PLATFORM_DAILY_USD", "10")
    monkeypatch.setenv("BILIGN_YANSI_V2_GROUNDED_ENABLED", "true")
    # Activation isolation — production flags stay False.
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    budget.reset_live_answer_budget_for_tests()
    yield
    budget.reset_live_answer_budget_for_tests()


async def _empty_siblings(business_id, version_ids):
    return []


async def _async_empty_search(*args, **kwargs):
    return {"results": [], "reason": "no_match", "errors": [], "notices": []}


async def _async_empty_auth(*args, **kwargs):
    return {"sources": [], "rejected": [], "reason": None}


def _ctx_flexible(
    *,
    extra_notes=None,
    turns=None,
    with_kv=False,
    kv_content=None,
    answer_policy=None,
    contract_version=None,
):
    turns = turns or [(KESFET_Q, KESFET_A)]
    answer_policy = POLICY_FLEX if answer_policy is None else answer_policy
    contract_version = contract_version or pub.CONTRACT_VERSION_V21
    items, bundle_hash = _seal(
        _creator_items_from_turns(
            turns,
            extra_notes=extra_notes,
            with_kv=with_kv,
            kv_content=kv_content,
        )
    )
    publication, node, bundle, bundle_version = _rows(items, bundle_hash)
    publication = dict(publication)
    publication["content_manifest"] = _frozen_manifest(turns)
    publication["manifest_hash"] = pub.compute_manifest_hash(publication["content_manifest"])
    publication["contract_version"] = contract_version
    publication["answer_policy"] = answer_policy
    if contract_version == pub.CONTRACT_VERSION_V21:
        publication["contract_hash"] = pub.compute_contract_hash_v21(
            node_id=NODE,
            publication_version=1,
            response_policy="grounded",
            content_kind="conversation",
            manifest_hash=publication["manifest_hash"],
            knowledge_bundle_version_ref=BUNDLE_VER,
            knowledge_bundle_hash=bundle_hash,
            answer_policy=answer_policy,
        )
    else:
        publication["answer_policy"] = None
        publication["contract_hash"] = pub.compute_contract_hash(
            node_id=NODE,
            publication_version=1,
            response_policy="grounded",
            content_kind="conversation",
            manifest_hash=publication["manifest_hash"],
            knowledge_bundle_version_ref=BUNDLE_VER,
        )
    live = (
        _live_sources(content_a=kv_content if kv_content is not None else CROISSANT_NOTE)
        if with_kv
        else {"knowledge_versions": {}, "assets": {}, "observations": {}}
    )
    ctx = resolve_grounded_publication_context(
        publication_row=publication,
        node_row=node,
        bundle_row=bundle,
        bundle_version_row=bundle_version,
        live_sources=live,
        expected_contract_hash=publication["contract_hash"],
        expected_bundle_hash=bundle_hash,
        expected_business_id=BIZ,
    )
    return ctx, publication, bundle_hash


def test_classify_brand_vs_general():
    assert classify_flexible_intent(CROISSANT_Q)["intent"] == "brand_specific"
    assert classify_flexible_intent(PRICE_Q)["intent"] == "brand_specific"
    assert classify_flexible_intent(PRICE_Q)["topic"] == "price"
    assert classify_flexible_intent(ORIGIN_Q)["intent"] == "general"
    mixed = classify_flexible_intent(MIXED_Q)
    assert mixed["intent"] == "brand_specific"
    assert mixed["general_ok"] is True


def test_flexible_gate_flag_off_without_fixture():
    assert flexible_live_answers_allowed("flexible_grounded") is False
    assert flexible_live_answers_allowed("flexible_grounded", allow_fixture=True) is True
    assert flexible_live_answers_allowed("strict_grounded", allow_fixture=True) is False


@pytest.mark.asyncio
async def test_flag_off_without_fixture_no_provider():
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE])
    calls = {"n": 0}

    async def provider(*a, **k):
        calls["n"] += 1
        raise AssertionError("must not dispatch")

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=CROISSANT_Q,
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=False,
    )
    assert result["status"] == "flag_off"
    assert result["reason"] == "flexible_live_disabled"
    assert calls["n"] == 0


@pytest.mark.asyncio
async def test_A_brand_supported_flexible_answer():
    ctx, pub_row, _ = _ctx_flexible(extra_notes=[CROISSANT_NOTE])
    calls = {"n": 0}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        assert "general world knowledge" in prompt or "DATA:" in prompt
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        refs = data["package"]["source_refs"]
        return {
            "ok": True,
            "output": json.dumps(
                {
                    "answer": CROISSANT_NOTE,
                    "source_refs": refs[:1],
                },
                ensure_ascii=False,
            ),
            "usage": {"prompt_tokens": 80, "completion_tokens": 20},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=CROISSANT_Q,
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,
        enforce_live_answer_budget=True,
        budget_user_id="u-brand",
        budget_ip_hash="ip-brand",
    )
    assert result["status"] == "answered"
    assert result["responseContractVersion"] == RESPONSE_CONTRACT_VERSION
    assert result["answerPolicyMode"] == "flexible_grounded"
    assert result["reason"] == "brand_supported"
    segs = result["segments"]
    assert len(segs) >= 1
    assert segs[0]["kind"] == "brand"
    assert segs[0]["attribution"] == ATTR_BRAND
    assert CROISSANT_NOTE in segs[0]["text"]
    # Lexical brand support may answer without a provider call.
    assert calls["n"] in {0, 1}
    assert pub_row["contract_hash"] == ctx.contract_hash


@pytest.mark.asyncio
async def test_B_general_ai_answer():
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE])
    calls = {"n": 0}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        # Shared path may first attempt brand package selection — return empty.
        if "DATA:" in prompt:
            return {
                "ok": True,
                "output": json.dumps({"evidence_ids": [], "glue": "", "source_refs": []}),
                "usage": {"prompt_tokens": 20, "completion_tokens": 5},
            }
        assert "Do not invent brand facts" in prompt or "Do not imply the brand" in prompt
        return {
            "ok": True,
            "output": json.dumps(
                {
                    "kind": "general_ai",
                    "text": "Kruvasan, Avusturya kökenli bir hamur işinin Fransa'da gelişmiş halidir.",
                },
                ensure_ascii=False,
            ),
            "usage": {"prompt_tokens": 40, "completion_tokens": 30},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=ORIGIN_Q,
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,
        enforce_live_answer_budget=True,
        budget_user_id="u-gen",
        budget_ip_hash="ip-gen",
    )
    assert result["status"] == "answered"
    assert result["reason"] == "general_ai"
    segs = result["segments"]
    assert len(segs) == 1
    assert segs[0]["kind"] == "general_ai"
    assert segs[0]["attribution"] == ATTR_GENERAL
    assert segs[0]["sources"] == []
    assert result["source_refs"] == []
    # Brand package binding may short-circuit before provider; general uses one call.
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_C_unsupported_brand_fact():
    ctx, *_ = _ctx_flexible(extra_notes=["Mağazamız Kadıköy'dedir."])
    calls = {"n": 0}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        # Brand package path may still be invoked; return no usable answer.
        if "DATA:" in prompt:
            return {
                "ok": True,
                "output": json.dumps({"evidence_ids": [], "glue": "", "source_refs": []}),
                "usage": {"prompt_tokens": 20, "completion_tokens": 5},
            }
        raise AssertionError("unexpected general call for pure price ask")

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=PRICE_Q,
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,
        enforce_live_answer_budget=True,
        budget_user_id="u-price",
        budget_ip_hash="ip-price",
    )
    assert result["status"] == "answered"
    assert result["reason"] == "unsupported_brand_fact"
    segs = result["segments"]
    assert segs[0]["kind"] == "missing_brand"
    assert segs[0]["attribution"] == ATTR_MISSING
    assert "fiyat" in segs[0]["text"].lower()
    assert not any(s.get("kind") == "general_ai" for s in segs)


@pytest.mark.asyncio
async def test_D_mixed_brand_and_general():
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE])
    calls = {"n": 0}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        if "DATA:" in prompt:
            data = json.loads(prompt.split("DATA:\n", 1)[1])
            refs = data["package"]["source_refs"]
            return {
                "ok": True,
                "output": json.dumps(
                    {
                        "answer": CROISSANT_NOTE,
                        "source_refs": refs[:1],
                    },
                    ensure_ascii=False,
                ),
                "usage": {"prompt_tokens": 80, "completion_tokens": 20},
            }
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

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=MIXED_Q,
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,
        enforce_live_answer_budget=True,
        budget_user_id="u-mixed",
        budget_ip_hash="ip-mixed",
    )
    assert result["status"] == "answered"
    kinds = [s["kind"] for s in result["segments"]]
    assert "brand" in kinds
    assert "general_ai" in kinds
    assert result["reason"] == "mixed"
    brand = next(s for s in result["segments"] if s["kind"] == "brand")
    general = next(s for s in result["segments"] if s["kind"] == "general_ai")
    assert brand["attribution"] == ATTR_BRAND
    assert general["attribution"] == ATTR_GENERAL
    assert general["sources"] == []
    assert calls["n"] >= 1


@pytest.mark.asyncio
async def test_E_ambiguous_product_clarification():
    from backend.services.business_yansi.business_rag_orchestrator import resolve_product_context

    # When product focus is ambiguous the engine asks for clarification.
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE])

    async def provider(*a, **k):
        raise AssertionError("no provider on clarification")

    # Inject history that leaves product unresolved via monkeypatch-style override:
    # call with a question that resolve_product_context treats as ambiguous when
    # multiple codes appear without a clear focus.
    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="WX-100 ve WX-200 hangisinin fiyatı?",
        product_context=[
            {"product_code": "WX-100", "item_id": "a"},
            {"product_code": "WX-200", "item_id": "b"},
        ],
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,
    )
    assert result["status"] == "needs_clarification"
    focus = resolve_product_context(
        "WX-100 ve WX-200 hangisinin fiyatı?",
        [
            {"product_code": "WX-100", "item_id": "a"},
            {"product_code": "WX-200", "item_id": "b"},
        ],
        [],
        BIZ,
    )
    assert focus["kind"] == "ambiguous"


@pytest.mark.asyncio
async def test_retrieval_failure_not_general_ai():
    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE], with_kv=True, kv_content=CROISSANT_NOTE)

    async def search(*a, **k):
        raise RuntimeError("infra down")

    async def provider(*a, **k):
        raise AssertionError("must not conceal retrieval failure with general AI")

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=CROISSANT_Q,
        provider=provider,
        search_fn=search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,
    )
    assert result["status"] == "retrieval_unavailable"
    assert result.get("segments") is None or "segments" not in result or result["reason"] == "search_failed"


@pytest.mark.asyncio
async def test_corporate_strict_never_flexible_segments():
    ctx, publication, _ = _ctx_flexible(answer_policy=POLICY_STRICT)
    assert ctx.answer_policy_mode == "strict_grounded"
    calls = {"n": 0}

    async def provider(prompt, *, timeout, max_tokens):
        calls["n"] += 1
        data = json.loads(prompt.split("DATA:\n", 1)[1])
        refs = data["package"]["source_refs"]
        return {
            "ok": True,
            "output": json.dumps(
                {"answer": KESFET_A, "source_refs": refs[:1]},
                ensure_ascii=False,
            ),
            "usage": {"prompt_tokens": 40, "completion_tokens": 10},
        }

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question="Keşfet özelliğini nasıl kullanırım?",
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,  # fixture must not rewrite strict → flexible
    )
    assert result["status"] == "answered"
    assert "segments" not in result or result.get("answerPolicyMode") != "flexible_grounded"
    assert result.get("answer_policy") == "yansi_v2_grounded"
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_legacy_v2_null_policy_stays_strict():
    ctx, *_ = _ctx_flexible(
        answer_policy=None,
        contract_version=pub.CONTRACT_VERSION,
    )
    assert ctx.answer_policy_mode == "strict_grounded"

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=ORIGIN_Q,
        provider=None,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,
    )
    # Strict path: no general AI without evidence.
    assert result.get("answerPolicyMode") != "flexible_grounded"
    assert result["status"] in {"no_information", "answered", "flag_off"}


@pytest.mark.asyncio
async def test_budget_blocks_before_provider():
    monkey_limit = pytest.MonkeyPatch()
    monkey_limit.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "0")
    budget.reset_live_answer_budget_for_tests()
    try:
        ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE])
        calls = {"n": 0}

        async def provider(*a, **k):
            calls["n"] += 1
            raise AssertionError("budget deny must precede provider")

        result = await run_yansi_v2_grounded_answer(
            DB(),
            context=ctx,
            question=ORIGIN_Q,
            provider=provider,
            search_fn=_async_empty_search,
            authorize_fn=_async_empty_auth,
            sibling_loader=_empty_siblings,
            lexical_only=True,
            allow_flexible_fixture=True,
            enforce_live_answer_budget=True,
            budget_user_id="u-blocked",
            budget_ip_hash="ip-blocked",
        )
        assert result["status"] in {"quota_user", "quota_anon", "budget_unavailable"}
        assert calls["n"] == 0
    finally:
        monkey_limit.undo()
        budget.reset_live_answer_budget_for_tests()


@pytest.mark.asyncio
async def test_publication_hash_preserved_after_flexible_answer():
    ctx, publication, bundle_hash = _ctx_flexible(extra_notes=[CROISSANT_NOTE])
    sealed_hash = publication["contract_hash"]
    sealed_bundle = bundle_hash

    async def provider(prompt, *, timeout, max_tokens):
        if "DATA:" in prompt:
            data = json.loads(prompt.split("DATA:\n", 1)[1])
            refs = data["package"]["source_refs"]
            return {
                "ok": True,
                "output": json.dumps(
                    {"answer": CROISSANT_NOTE, "source_refs": refs[:1]},
                    ensure_ascii=False,
                ),
                "usage": {"prompt_tokens": 50, "completion_tokens": 15},
            }
        return {"ok": True, "output": json.dumps({"kind": "general_ai", "text": "x"})}

    await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=CROISSANT_Q,
        provider=provider,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=True,
        allow_flexible_fixture=True,
    )
    assert ctx.contract_hash == sealed_hash
    assert ctx.bundle_hash == sealed_bundle


# --- PostgreSQL: sealed policy binding + corporate isolation ---


def _pg_url() -> str:
    for name in (
        "BILIGN_YANSI_V2_PG_TEST_URL",
        "BILIGN_COVER_RETARGET_TEST_URL",
        "BUSINESS_STUDIO_TEST_POSTGRES_URL",
    ):
        raw = os.getenv(name, "").strip()
        if raw:
            break
    else:
        # Disposable 07I.4J fixture defaults (leave container running).
        raw = "postgresql://eza_test:eza_test@127.0.0.1:55432/eza_07i4j"
    if raw.startswith("postgresql://"):
        raw = "postgresql+asyncpg://" + raw[len("postgresql://") :]
    if not raw.startswith("postgresql+asyncpg://"):
        pytest.skip("BLOCKED: disposable PostgreSQL URL must use postgresql scheme")
    url = make_url(raw)
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        pytest.skip("BLOCKED: disposable PostgreSQL host must be localhost")
    return raw


@asynccontextmanager
async def _pg_session():
    url = _pg_url()
    schema = "flex_05c_" + uuid.uuid4().hex[:12]
    engine = create_async_engine(
        url,
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
        pool_size=4,
        max_overflow=0,
    )
    tables = [
        User.__table__,
        Organization.__table__,
        BusinessProfile.__table__,
        MirrorNetworkNode.__table__,
        YansiKnowledgeBundle.__table__,
        YansiKnowledgeBundleVersion.__table__,
        YansiPublicationVersionV2.__table__,
    ]
    async with engine.begin() as conn:
        await conn.execute(CreateSchema(schema))
        await conn.execute(text(f'SET search_path TO "{schema}"'))
        await conn.run_sync(lambda sync: Base.metadata.create_all(sync, tables=tables))
    Session = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield Session
    finally:
        async with engine.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True))
        await engine.dispose()


async def _seed_pg(db, *, answer_policy, contract_version=None):
    contract_version = contract_version or pub.CONTRACT_VERSION_V21
    owner = User(id=uuid.uuid4(), email=f"f-{uuid.uuid4().hex}@t.test", role="user", is_active=True)
    org = Organization(id=uuid.uuid4(), name="Flex", status="active")
    biz = BusinessProfile(
        id=org.id,
        slug=f"f-{uuid.uuid4().hex[:8]}",
        name="Flex Biz",
        owner_id=owner.id,
        status="active",
    )
    node_id = uuid.uuid4()
    node_slug = f"yansi-flex-{uuid.uuid4().hex[:10]}"
    node = MirrorNetworkNode(
        id=node_id,
        slug=node_slug,
        user_id=owner.id,
        visibility="public",
        safety_status="open",
        card_title="Flex Yansi",
        card_date="2026-11-29",
        public_payload={"ok": True},
        private_payload={},
        published_at=datetime.now(timezone.utc),
        current_v2_publication_version=1,
    )
    note = CROISSANT_NOTE
    items = kb.validate_items_manifest([{
        "index": 0,
        "sourceKind": "creator_text",
        "provenanceType": "creator",
        "contentDigest": kb.compute_creator_text_digest(note),
        "usageAllowed": True,
        "viewAllowed": True,
        "text": note,
        "title": "Bilgi",
    }])
    bundle_hash = kb.compute_bundle_hash(items)
    bundle = YansiKnowledgeBundle(
        id=uuid.uuid4(),
        business_id=biz.id,
        owner_user_id=owner.id,
        title="Seal",
        access_scope="publication_bound",
    )
    bundle_version = YansiKnowledgeBundleVersion(
        id=uuid.uuid4(),
        bundle_id=bundle.id,
        version=1,
        status="sealed",
        items_manifest=items,
        bundle_hash=bundle_hash,
        created_by=owner.id,
        sealed_at=datetime.now(timezone.utc),
    )
    manifest = {
        "blocks": [{
            "type": "frozen_conversation",
            "turns": [{
                "stepIndex": 1,
                "question": KESFET_Q,
                "answer": KESFET_A,
                "media": [],
            }],
        }],
    }
    manifest_hash = pub.compute_manifest_hash(manifest)
    ref = str(bundle_version.id).lower()
    if contract_version == pub.CONTRACT_VERSION_V21:
        contract_hash = pub.compute_contract_hash_v21(
            node_id=str(node_id),
            publication_version=1,
            response_policy="grounded",
            content_kind="conversation",
            manifest_hash=manifest_hash,
            knowledge_bundle_version_ref=ref,
            knowledge_bundle_hash=bundle_hash,
            answer_policy=answer_policy,
        )
    else:
        answer_policy = None
        contract_hash = pub.compute_contract_hash(
            node_id=str(node_id),
            publication_version=1,
            response_policy="grounded",
            content_kind="conversation",
            manifest_hash=manifest_hash,
            knowledge_bundle_version_ref=ref,
        )
    publication = YansiPublicationVersionV2(
        id=uuid.uuid4(),
        node_id=node_id,
        publication_version=1,
        contract_version=contract_version,
        response_policy="grounded",
        content_kind="conversation",
        content_manifest=manifest,
        manifest_hash=manifest_hash,
        contract_hash=contract_hash,
        knowledge_bundle_version_ref=ref,
        knowledge_bundle_version_id=bundle_version.id,
        answer_policy=answer_policy,
    )
    db.add_all([owner, org])
    await db.flush()
    db.add(biz)
    await db.flush()
    db.add_all([node, bundle])
    await db.flush()
    db.add(bundle_version)
    await db.flush()
    db.add(publication)
    await db.commit()
    return {
        "slug": node_slug,
        "contract_hash": contract_hash,
        "publication": publication,
    }


@pytest.mark.asyncio
async def test_pg_flexible_fixture_continuation_and_hash():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
            sealed = seed["contract_hash"]
        async with Session() as db:
            bound = await bind_yansi_v2_history(db, seed["slug"], 1, [])
            assert bound._grounded_context.answer_policy_mode == "flexible_grounded"
            assert bound._grounded_context.contract_hash == sealed

            async def provider(prompt, *, timeout, max_tokens):
                if "DATA:" in prompt:
                    data = json.loads(prompt.split("DATA:\n", 1)[1])
                    refs = data["package"]["source_refs"]
                    return {
                        "ok": True,
                        "output": json.dumps(
                            {"answer": CROISSANT_NOTE, "source_refs": refs[:1]},
                            ensure_ascii=False,
                        ),
                        "usage": {"prompt_tokens": 40, "completion_tokens": 10},
                    }
                return {
                    "ok": True,
                    "output": json.dumps(
                        {"kind": "general_ai", "text": "Genel bilgi."},
                        ensure_ascii=False,
                    ),
                }

            result = await answer_yansi_v2_continuation(
                db,
                CROISSANT_Q,
                bound,
                provider=provider,
                lexical_only=True,
                enforce_live_answer_budget=True,
                budget_user_id="u-pg-flex",
                budget_ip_hash="ip-pg-flex",
                allow_flexible_fixture=True,
            )
            assert result["status"] == "answered"
            assert result["responseContractVersion"] == RESPONSE_CONTRACT_VERSION
            assert any(s["kind"] == "brand" for s in result["segments"])
            assert bound._grounded_context.contract_hash == sealed


@pytest.mark.asyncio
async def test_pg_corporate_strict_isolation():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_STRICT)
        async with Session() as db:
            bound = await bind_yansi_v2_history(db, seed["slug"], 1, [])
            assert bound._grounded_context.answer_policy_mode == "strict_grounded"

            async def provider(prompt, *, timeout, max_tokens):
                data = json.loads(prompt.split("DATA:\n", 1)[1])
                refs = data["package"]["source_refs"]
                return {
                    "ok": True,
                    "output": json.dumps(
                        {"answer": CROISSANT_NOTE, "source_refs": refs[:1]},
                        ensure_ascii=False,
                    ),
                    "usage": {"prompt_tokens": 40, "completion_tokens": 10},
                }

            result = await answer_yansi_v2_continuation(
                db,
                CROISSANT_Q,
                bound,
                provider=provider,
                lexical_only=True,
                allow_flexible_fixture=True,
            )
            assert result.get("answerPolicyMode") != "flexible_grounded"
            assert "segments" not in result


@pytest.mark.asyncio
async def test_pg_flag_off_default_continuation():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            bound = await bind_yansi_v2_history(db, seed["slug"], 1, [])
            calls = {"n": 0}

            async def provider(*a, **k):
                calls["n"] += 1
                raise AssertionError("closed")

            result = await answer_yansi_v2_continuation(
                db,
                CROISSANT_Q,
                bound,
                provider=provider,
                lexical_only=True,
                allow_flexible_fixture=False,
            )
            assert result["status"] == "flag_off"
            assert result["reason"] == "flexible_live_disabled"
            assert calls["n"] == 0
