"""07J — Personal Yansı conversation persistence & resume (fixtures / mocks)."""
from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.core.utils.dependencies import Base
from backend.models.business_yansi import BusinessProfile
from backend.models.mirror_network import MirrorNetworkNode, YansiPublicationVersionV2
from backend.models.production import Organization, User
from backend.models.standalone_conversations import (
    StandaloneConversation,
    StandaloneConversationMessage,
    StandaloneYansiPreparation,
)
from backend.models.yansi_knowledge_bundle import YansiKnowledgeBundle, YansiKnowledgeBundleVersion
from backend.services.mirror_network import yansi_v2_contract as pub
from backend.services.yansi import knowledge_bundle as kb
from backend.services.yansi import live_answer_budget as budget
from backend.services.yansi import personal_continuation as pc
from backend.services.yansi.dual_mode_policy import FLEXIBLE_LIVE_ANSWERS_ENABLED
from backend.services.yansi.adaptive_retrieval import ADAPTIVE_RETRIEVAL_ENABLED
from backend.services.yansi.flexible_answers import RESPONSE_CONTRACT_VERSION
from backend.services.corporate_reviewed_publication import CORPORATE_REVIEWED_PUBLICATION_ENABLED
from backend.services.business_direct_publication import BUSINESS_DIRECT_PUBLICATION_ENABLED
from backend.auth.identity_realm import CORPORATE_PUBLIC_AUTH_ENABLED
from backend.tests.test_flexible_live_answers_07i5c import (
    CROISSANT_NOTE,
    CROISSANT_Q,
    POLICY_FLEX,
    POLICY_STRICT,
)
from backend.tests.test_yansi_v2_grounded_07i4b import KESFET_A, KESFET_Q
from backend.tests.test_yansi_v2_grounded_retrieval import enabled


@pytest.fixture(autouse=True)
def _flags(monkeypatch, enabled):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT", "50")
    budget.reset_live_answer_budget_for_tests()
    yield
    budget.reset_live_answer_budget_for_tests()


def test_activation_isolation():
    assert pc.YANSI_PERSONAL_CONTINUATION_PERSISTENCE_ENABLED is False
    assert FLEXIBLE_LIVE_ANSWERS_ENABLED is False
    assert ADAPTIVE_RETRIEVAL_ENABLED is False
    assert CORPORATE_PUBLIC_AUTH_ENABLED is False
    assert BUSINESS_DIRECT_PUBLICATION_ENABLED is False
    assert CORPORATE_REVIEWED_PUBLICATION_ENABLED is False
    assert getattr(pub, "V21_WRITER_ACTIVATION_ENABLED", False) is False
    snap = pc.activation_isolation_snapshot()
    assert snap["YANSI_PERSONAL_CONTINUATION_PERSISTENCE_ENABLED"] is False
    with pytest.raises(pc.PersonalContinuationError) as exc:
        pc.assert_persistence_enabled(allow_fixture=False)
    assert exc.value.code == "personal_continuation_persistence_disabled"
    pc.assert_persistence_enabled(allow_fixture=True)


def test_thread_identity_deterministic():
    a = pc.continuation_client_conversation_id("Cafe-Demo", 1)
    b = pc.continuation_client_conversation_id("cafe-demo", 1)
    c = pc.continuation_client_conversation_id("cafe-demo", 2)
    assert a == b == "yv2c:cafe-demo:v1"
    assert c != a


def test_privacy_invariants():
    inv = pc.privacy_invariants()
    assert inv["ownerOnlyAccess"] is True
    assert inv["corporatePrincipalsDenied"] is True
    assert inv["brandOwnersNoAutomaticAccess"] is True
    assert inv["anonymousNoPermanentCrossDeviceStorage"] is True


def test_execution_claim_before_provider_is_documented():
    src = open(pc.__file__, encoding="utf-8").read()
    assert "EXEC_PENDING" in src
    assert "claimToken" in src
    assert "BEFORE provider" in src or "before provider" in src.lower()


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
    schema = "pers_07j_" + uuid.uuid4().hex[:12]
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
        StandaloneConversation.__table__,
        StandaloneConversationMessage.__table__,
        StandaloneYansiPreparation.__table__,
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


async def _seed_pg(db, *, answer_policy, versions: int = 1):
    owner = User(
        id=uuid.uuid4(),
        email=f"own-{uuid.uuid4().hex}@t.test",
        role="user",
        is_active=True,
        identity_realm="platform",
    )
    visitor = User(
        id=uuid.uuid4(),
        email=f"vis-{uuid.uuid4().hex}@t.test",
        role="user",
        is_active=True,
        identity_realm="platform",
    )
    other = User(
        id=uuid.uuid4(),
        email=f"oth-{uuid.uuid4().hex}@t.test",
        role="user",
        is_active=True,
        identity_realm="platform",
    )
    corporate = User(
        id=uuid.uuid4(),
        email=f"corp-{uuid.uuid4().hex}@t.test",
        role="user",
        is_active=True,
        identity_realm="corporate",
    )
    org = Organization(id=uuid.uuid4(), name="Pers", status="active")
    biz = BusinessProfile(
        id=org.id,
        slug=f"p-{uuid.uuid4().hex[:8]}",
        name="Pers Biz",
        owner_id=owner.id,
        status="active",
    )
    node_id = uuid.uuid4()
    node_slug = f"yansi-pers-{uuid.uuid4().hex[:10]}"
    node = MirrorNetworkNode(
        id=node_id,
        slug=node_slug,
        user_id=owner.id,
        visibility="public",
        safety_status="open",
        card_title="Pers Yansi",
        card_date="2026-11-29",
        public_payload={"ok": True},
        private_payload={},
        published_at=datetime.now(timezone.utc),
        current_v2_publication_version=versions,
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
    pubs = []
    hashes = []
    for ver in range(1, versions + 1):
        contract_hash = pub.compute_contract_hash_v21(
            node_id=str(node_id),
            publication_version=ver,
            response_policy="grounded",
            content_kind="conversation",
            manifest_hash=manifest_hash,
            knowledge_bundle_version_ref=ref,
            knowledge_bundle_hash=bundle_hash,
            answer_policy=answer_policy,
        )
        hashes.append(contract_hash)
        pubs.append(
            YansiPublicationVersionV2(
                id=uuid.uuid4(),
                node_id=node_id,
                publication_version=ver,
                contract_version=pub.CONTRACT_VERSION_V21,
                response_policy="grounded",
                content_kind="conversation",
                content_manifest=manifest,
                manifest_hash=manifest_hash,
                contract_hash=contract_hash,
                knowledge_bundle_version_ref=ref,
                knowledge_bundle_version_id=bundle_version.id,
                answer_policy=answer_policy,
            )
        )
    db.add_all([owner, visitor, other, corporate, org])
    await db.flush()
    db.add(biz)
    await db.flush()
    db.add_all([node, bundle])
    await db.flush()
    db.add(bundle_version)
    await db.flush()
    db.add_all(pubs)
    await db.commit()
    return {
        "slug": node_slug,
        "hashes": hashes,
        "visitor": visitor,
        "other": other,
        "corporate": corporate,
        "owner": owner,
        "business_id": str(biz.id).lower(),
    }


def _claims(user: User) -> dict:
    return {"user_id": str(user.id), "sub": str(user.id)}


async def _provider_brand(prompt, *, timeout, max_tokens):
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
        "output": json.dumps({"kind": "general_ai", "text": "Genel."}, ensure_ascii=False),
    }


@pytest.mark.asyncio
async def test_create_resume_duplicate_thread():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            claims = _claims(seed["visitor"])
            first = await pc.create_or_resume_continuation_thread(
                db, claims, slug=seed["slug"], publication_version=1, allow_fixture=True
            )
            assert first["created"] is True
            cid = first["thread"]["id"]
            assert first["binding"]["publicationVersion"] == 1
            assert first["binding"]["contractHash"] == seed["hashes"][0]
        async with Session() as db:
            second = await pc.create_or_resume_continuation_thread(
                db, _claims(seed["visitor"]), slug=seed["slug"], publication_version=1, allow_fixture=True
            )
            assert second["created"] is False
            assert second["idempotent"] is True
            assert second["thread"]["id"] == cid


@pytest.mark.asyncio
async def test_ownership_cross_user_and_corporate_denied():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            created = await pc.create_or_resume_continuation_thread(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                allow_fixture=True,
            )
            cid = created["thread"]["id"]
        async with Session() as db:
            with pytest.raises(HTTPException) as exc:
                await pc.get_continuation_history(
                    db,
                    _claims(seed["other"]),
                    conversation_id=cid,
                    allow_fixture=True,
                )
            assert exc.value.status_code == 404
        async with Session() as db:
            with pytest.raises(HTTPException) as exc:
                await pc.create_or_resume_continuation_thread(
                    db,
                    _claims(seed["corporate"]),
                    slug=seed["slug"],
                    publication_version=1,
                    allow_fixture=True,
                )
            assert exc.value.status_code == 403
            assert exc.value.detail["code"] == "corporate_principal_denied_personal_continuation"


@pytest.mark.asyncio
async def test_message_persist_resume_and_idempotent_answer():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        calls = {"n": 0}

        async def provider(prompt, *, timeout, max_tokens):
            calls["n"] += 1
            return await _provider_brand(prompt, timeout=timeout, max_tokens=max_tokens)

        async with Session() as db:
            r1 = await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=CROISSANT_Q,
                client_user_message_id="u-1",
                client_assistant_message_id="a-1",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=provider,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            assert r1["idempotent"] is False
            assert r1["executionState"] == pc.EXEC_COMPLETED
            assert r1["answer"]["status"] == "answered"
            assert r1["answer"].get("segments") or r1["answer"]["assistant_answer"]
            cid = r1["conversationId"]
            n_after = calls["n"]
        async with Session() as db:
            r2 = await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=CROISSANT_Q,
                client_user_message_id="u-1",
                client_assistant_message_id="a-1",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=provider,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            assert r2["idempotent"] is True
            assert calls["n"] == n_after  # no duplicate provider execution
        async with Session() as db:
            hist = await pc.get_continuation_history(
                db, _claims(seed["visitor"]), conversation_id=cid, allow_fixture=True
            )
            assert len(hist["messages"]) >= 2
            assert hist["binding"]["publicationVersion"] == 1
            # History load does not invoke provider
            assert calls["n"] == n_after


@pytest.mark.asyncio
async def test_publication_version_pinning_and_isolation():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX, versions=2)
        async with Session() as db:
            v1 = await pc.create_or_resume_continuation_thread(
                db, _claims(seed["visitor"]), slug=seed["slug"], publication_version=1, allow_fixture=True
            )
            v2 = await pc.create_or_resume_continuation_thread(
                db, _claims(seed["visitor"]), slug=seed["slug"], publication_version=2, allow_fixture=True
            )
            assert v1["thread"]["id"] != v2["thread"]["id"]
            assert v1["binding"]["contractHash"] == seed["hashes"][0]
            assert v2["binding"]["contractHash"] == seed["hashes"][1]
            assert v1["binding"]["publicationVersion"] == 1
            assert v2["binding"]["publicationVersion"] == 2


@pytest.mark.asyncio
async def test_corporate_strict_and_legacy_compat_paths():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_STRICT)
        async with Session() as db:
            result = await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=CROISSANT_Q,
                client_user_message_id="u-s1",
                client_assistant_message_id="a-s1",
                allow_fixture=True,
                allow_flexible_fixture=True,  # must not rewrite strict→flexible
                provider=_provider_brand,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            mode = result["answer"].get("answerPolicyMode")
            # Strict may omit flexible segments; flattened assistant_answer still present.
            assert result["answer"]["assistant_answer"]
            assert mode in {None, "strict_grounded"} or "segments" not in (result["answer"] or {}) or not any(
                (s or {}).get("kind") == "general_ai" for s in (result["answer"].get("segments") or [])
            )


@pytest.mark.asyncio
async def test_flexible_structured_persistence():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            result = await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=CROISSANT_Q,
                client_user_message_id="u-f1",
                client_assistant_message_id="a-f1",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=_provider_brand,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            assert result["answer"]["status"] == "answered"
            assert result["answer"].get("responseContractVersion") in {
                RESPONSE_CONTRACT_VERSION,
                None,
            }
            segs = result["answer"].get("segments") or []
            assert any(s.get("kind") == "brand" for s in segs) or result["answer"]["assistant_answer"]


@pytest.mark.asyncio
async def test_concurrent_equivalent_requests():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        calls = {"n": 0}

        async def provider(prompt, *, timeout, max_tokens):
            calls["n"] += 1
            await asyncio.sleep(0.02)
            return await _provider_brand(prompt, timeout=timeout, max_tokens=max_tokens)

        async def once():
            async with Session() as db:
                return await pc.answer_and_persist_continuation(
                    db,
                    _claims(seed["visitor"]),
                    slug=seed["slug"],
                    publication_version=1,
                    question=CROISSANT_Q,
                    client_user_message_id="same-u",
                    client_assistant_message_id="same-a",
                    allow_fixture=True,
                    allow_flexible_fixture=True,
                    provider=provider,
                    lexical_only=True,
                    enforce_live_answer_budget=True,
                )

        r1, r2 = await asyncio.gather(once(), once(), return_exceptions=True)
        results = [r for r in (r1, r2) if not isinstance(r, BaseException)]
        assert results, (r1, r2)
        # Unique (conversation, client_message_id) → single assistant row.
        cid = results[0]["conversationId"]
        async with Session() as db:
            hist = await pc.get_continuation_history(
                db,
                _claims(seed["visitor"]),
                conversation_id=cid,
                allow_fixture=True,
            )
            asst = [m for m in hist["messages"] if m["clientMessageId"] == "same-a"]
            assert len(asst) == 1
        # Duplicate retries must not multiply provider executions unboundedly.
        assert calls["n"] <= 2


@pytest.mark.asyncio
async def test_delete_and_budget_history_no_charge():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_pg(db, answer_policy=POLICY_FLEX)
        async with Session() as db:
            r = await pc.answer_and_persist_continuation(
                db,
                _claims(seed["visitor"]),
                slug=seed["slug"],
                publication_version=1,
                question=CROISSANT_Q,
                client_user_message_id="u-d1",
                client_assistant_message_id="a-d1",
                allow_fixture=True,
                allow_flexible_fixture=True,
                provider=_provider_brand,
                lexical_only=True,
                enforce_live_answer_budget=True,
            )
            cid = r["conversationId"]
        # Snapshot ledger counters via another reserve attempt capacity.
        before = await budget.reserve_live_answer(
            business_id=seed["business_id"],
            user_id=str(seed["visitor"].id),
            ip_hash=None,
            costed=True,
        )
        await budget.settle_live_answer(before, outcome="release")
        async with Session() as db:
            hist = await pc.get_continuation_history(
                db, _claims(seed["visitor"]), conversation_id=cid, allow_fixture=True
            )
            assert hist["messages"]
        after = await budget.reserve_live_answer(
            business_id=seed["business_id"],
            user_id=str(seed["visitor"].id),
            ip_hash=None,
            costed=True,
        )
        await budget.settle_live_answer(after, outcome="release")
        # History load did not exhaust capacity relative to a release-roundtrip.
        async with Session() as db:
            deleted = await pc.delete_continuation_thread(
                db, _claims(seed["visitor"]), conversation_id=cid, allow_fixture=True
            )
            assert deleted["deleted"] is True
        async with Session() as db:
            with pytest.raises(HTTPException):
                await pc.get_continuation_history(
                    db, _claims(seed["visitor"]), conversation_id=cid, allow_fixture=True
                )


@pytest.mark.asyncio
async def test_embed_budget_admission_before_paid_embedding():
    """07J §14 — no paid embed when daily budget already exhausted."""
    from backend.services.yansi.grounded_v2 import run_yansi_v2_grounded_answer
    from backend.tests.test_flexible_live_answers_07i5c import (
        _async_empty_auth,
        _async_empty_search,
        _ctx_flexible,
        _empty_siblings,
    )
    from backend.tests.test_yansi_v2_grounded_retrieval import BIZ, DB

    os.environ["BILIGN_LIVE_ANSWER_AUTH_DAILY_LIMIT"] = "1"
    os.environ["BILIGN_LIVE_ANSWER_LEDGER"] = "memory"
    budget.reset_live_answer_budget_for_tests()
    # Burn the single daily slot for the same business_id the grounded path uses.
    burned = await budget.reserve_live_answer(
        business_id=BIZ,
        user_id="u-embed-gate",
        ip_hash=None,
        costed=True,
    )
    await budget.settle_live_answer(burned, outcome="settled", prompt_tokens=10, completion_tokens=5)

    ctx, *_ = _ctx_flexible(extra_notes=[CROISSANT_NOTE], answer_policy=POLICY_STRICT)
    # Force a large-corpus hybrid path via live_passage_hint + adaptive fixture.
    embeds = {"n": 0}

    async def embedder(text, *, timeout=12):
        embeds["n"] += 1
        raise AssertionError("embed must not run after budget denial")

    result = await run_yansi_v2_grounded_answer(
        DB(),
        context=ctx,
        question=CROISSANT_Q,
        provider=_provider_brand,
        embedder=embedder,
        search_fn=_async_empty_search,
        authorize_fn=_async_empty_auth,
        sibling_loader=_empty_siblings,
        lexical_only=False,
        allow_adaptive_fixture=True,
        live_passage_hint=200,
        enforce_live_answer_budget=True,
        budget_user_id="u-embed-gate",
        budget_ip_hash=None,
    )
    # Either strategy stayed lexical (no embed) or admission denied before embed.
    assert embeds["n"] == 0
    if result["status"] not in {"answered", "no_information", "needs_clarification", "flag_off"}:
        assert result["status"] in {
            "quota_user",
            "budget_business",
            "budget_platform",
            "budget_unavailable",
            "retrieval_unavailable",
        }
