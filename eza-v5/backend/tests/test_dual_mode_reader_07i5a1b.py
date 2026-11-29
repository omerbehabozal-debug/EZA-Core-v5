"""07I.5A.1-B — real ORM public reader / context / continuation Dual Mode closure."""
from __future__ import annotations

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
    ContinuationV2Error,
    YansiV2History,
    answer_yansi_v2_continuation,
    bind_yansi_v2_history,
    load_verified_publication_context,
)
from backend.services.yansi.dual_mode_policy import resolve_effective_policy
from backend.services.yansi.public_read import PublicReadError, load_public_v2_rows, read_public_v2_publication
from backend.services.yansi.publication_context import PublicationContextError


FROZEN_Q = "İade nasıl?"
FROZEN_A = "Yalnızca fatura ile iade yapılır."
POLICY_STRICT = {
    "schemaVersion": "business-answer-policy-v1",
    "mode": "strict_grounded",
}
POLICY_FLEX = {
    "schemaVersion": "business-answer-policy-v1",
    "mode": "flexible_grounded",
}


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
        pytest.skip("BLOCKED: disposable PostgreSQL yok")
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
    schema = "dm_reader_" + uuid.uuid4().hex[:12]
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


def _creator_items():
    text = f"Q: {FROZEN_Q}\nA: {FROZEN_A}"
    return [{
        "index": 0,
        "sourceKind": "creator_text",
        "provenanceType": "creator",
        "contentDigest": kb.compute_creator_text_digest(text),
        "usageAllowed": True,
        "viewAllowed": True,
        "text": text,
        "title": "Turn 1",
    }]


def _manifest():
    return {
        "blocks": [{
            "type": "frozen_conversation",
            "turns": [{
                "stepIndex": 1,
                "question": FROZEN_Q,
                "answer": FROZEN_A,
                "media": [],
            }],
        }],
    }


async def _seed_publication(
    db,
    *,
    contract_version: str,
    answer_policy: dict | None,
    response_policy: str = "grounded",
    tamper_hash: bool = False,
    force_bundle_hash: str | None = None,
    unknown_contract: bool = False,
    slug: str | None = None,
    workflow_mode: str | None = None,
    workflow_revision: int | None = None,
):
    owner = User(id=uuid.uuid4(), email=f"o-{uuid.uuid4().hex}@t.test", role="user", is_active=True)
    org = Organization(id=uuid.uuid4(), name="Dual", status="active")
    biz = BusinessProfile(
        id=org.id,
        slug=f"d-{uuid.uuid4().hex[:8]}",
        name="Dual Biz",
        owner_id=owner.id,
        status="active",
        workflow_mode=workflow_mode,
        workflow_revision=workflow_revision,
    )
    node_id = uuid.uuid4()
    node_slug = slug or f"yansi-{uuid.uuid4().hex[:10]}"
    node = MirrorNetworkNode(
        id=node_id,
        slug=node_slug,
        user_id=owner.id,
        visibility="public",
        safety_status="open",
        card_title="Dual Mode Yansi",
        card_date="2026-11-26",
        public_payload={"ok": True},
        private_payload={},
        published_at=datetime.now(timezone.utc),
        current_v2_publication_version=1,
    )
    items = kb.validate_items_manifest(_creator_items())
    bundle_hash = kb.compute_bundle_hash(items)
    if force_bundle_hash is not None:
        stored_bundle_hash = force_bundle_hash
    else:
        stored_bundle_hash = bundle_hash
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
        bundle_hash=stored_bundle_hash,
        created_by=owner.id,
        sealed_at=datetime.now(timezone.utc),
    )
    manifest = _manifest()
    manifest_hash = pub.compute_manifest_hash(manifest)
    ref = str(bundle_version.id).lower()
    version_label = "yansi-publication-v9" if unknown_contract else contract_version
    if contract_version == pub.CONTRACT_VERSION_V21 and not unknown_contract:
        assert answer_policy is not None
        contract_hash = pub.compute_contract_hash_v21(
            node_id=str(node_id),
            publication_version=1,
            response_policy=response_policy,
            content_kind="conversation",
            manifest_hash=manifest_hash,
            knowledge_bundle_version_ref=ref,
            knowledge_bundle_hash=bundle_hash,
            answer_policy=answer_policy,
        )
    else:
        contract_hash = pub.compute_contract_hash(
            node_id=str(node_id),
            publication_version=1,
            response_policy=response_policy,
            content_kind="conversation",
            manifest_hash=manifest_hash,
            knowledge_bundle_version_ref=ref,
        )
    if tamper_hash:
        contract_hash = ("0" if contract_hash[0] != "0" else "1") + contract_hash[1:]

    publication = YansiPublicationVersionV2(
        id=uuid.uuid4(),
        node_id=node_id,
        publication_version=1,
        contract_version=version_label,
        response_policy=response_policy,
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
        "owner": owner,
        "biz": biz,
        "node": node,
        "bundle": bundle,
        "bundle_version": bundle_version,
        "publication": publication,
        "bundle_hash": bundle_hash,
        "contract_hash": contract_hash,
    }


@pytest.fixture(autouse=True)
def _budget_memory(monkeypatch):
    monkeypatch.setenv("BILIGN_LIVE_ANSWER_LEDGER", "memory")
    monkeypatch.setenv("BILIGN_BUSINESS_RAG_ANSWERS_ENABLED", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_RAG_ENABLED", "true")
    monkeypatch.setenv("BILIGN_YANSI_V2_GROUNDED_ENABLED", "true")
    budget.reset_live_answer_budget_for_tests()
    yield
    budget.reset_live_answer_budget_for_tests()


@pytest.mark.asyncio
async def test_A_legacy_v2_null_policy_accepted():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_publication(
                db,
                contract_version=pub.CONTRACT_VERSION,
                answer_policy=None,
            )
        async with Session() as db:
            node, publication, bundle, bv = await load_public_v2_rows(
                db, slug=seed["slug"], publication_version=1,
            )
            assert publication.answer_policy is None
            assert publication.contract_version == pub.CONTRACT_VERSION
            _n, _p, _b, _bv, ctx = await load_verified_publication_context(
                db, slug=seed["slug"], publication_version=1,
            )
            assert ctx.answer_policy_mode == "strict_grounded"
            assert ctx.answer_policy is None
            public = await read_public_v2_publication(db, slug=seed["slug"], publication_version=1)
            assert public["status"] == "ok"


@pytest.mark.asyncio
async def test_B_legacy_v2_non_null_policy_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_publication(
                db,
                contract_version=pub.CONTRACT_VERSION,
                answer_policy=POLICY_STRICT,  # unexpected on legacy seal
            )
        async with Session() as db:
            with pytest.raises(PublicReadError) as err:
                await load_public_v2_rows(db, slug=seed["slug"], publication_version=1)
            assert err.value.code in {"answer_policy_unexpected", "contract_hash_mismatch"}


@pytest.mark.asyncio
async def test_C_v21_strict_reader_and_context_ok():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_publication(
                db,
                contract_version=pub.CONTRACT_VERSION_V21,
                answer_policy=POLICY_STRICT,
            )
        async with Session() as db:
            _node, publication, _b, _bv = await load_public_v2_rows(
                db, slug=seed["slug"], publication_version=1,
            )
            assert publication.answer_policy["mode"] == "strict_grounded"
            _n, _p, _b, _bv, ctx = await load_verified_publication_context(
                db, slug=seed["slug"], publication_version=1,
            )
            assert ctx.contract_version == pub.CONTRACT_VERSION_V21
            assert ctx.answer_policy_mode == "strict_grounded"
            assert ctx.answer_policy == POLICY_STRICT


@pytest.mark.asyncio
async def test_D_v21_flexible_reader_and_frozen_replay_ok():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_publication(
                db,
                contract_version=pub.CONTRACT_VERSION_V21,
                answer_policy=POLICY_FLEX,
            )
        async with Session() as db:
            bound = await bind_yansi_v2_history(db, seed["slug"], 1, [])
            assert isinstance(bound, YansiV2History)
            assert bound._grounded_context.answer_policy_mode == "flexible_grounded"
            calls = {"n": 0}

            async def provider(*args, **kwargs):
                calls["n"] += 1
                raise AssertionError("frozen replay must not call provider")

            result = await answer_yansi_v2_continuation(
                db,
                FROZEN_Q,
                bound,
                provider=provider,
                lexical_only=True,
                enforce_live_answer_budget=True,
                budget_user_id="u-flex-frozen",
                budget_ip_hash="ip-flex-frozen",
            )
            assert result["status"] == "answered"
            assert result["reason"] == "frozen_exact_match"
            assert FROZEN_A in result["assistant_answer"]
            assert calls["n"] == 0


@pytest.mark.asyncio
async def test_E_flexible_live_continuation_disabled_no_provider_no_reserve():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_publication(
                db,
                contract_version=pub.CONTRACT_VERSION_V21,
                answer_policy=POLICY_FLEX,
            )
        async with Session() as db:
            bound = await bind_yansi_v2_history(db, seed["slug"], 1, [])
            calls = {"n": 0}

            async def provider(*args, **kwargs):
                calls["n"] += 1
                raise AssertionError("flexible live must not dispatch provider")

            result = await answer_yansi_v2_continuation(
                db,
                "Bu marka hakkında ne söyleyebilirsin?",
                bound,
                provider=provider,
                lexical_only=True,
                enforce_live_answer_budget=True,
                budget_user_id="u-flex-live",
                budget_ip_hash="ip-flex-live",
            )
            assert result["status"] == "flag_off"
            assert result["reason"] == "flexible_live_disabled"
            assert calls["n"] == 0
            assert budget._MEMORY_LEASES == {}
            assert result.get("usage", {}).get("answer_calls", 0) == 0


@pytest.mark.asyncio
async def test_F_policy_tampering_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_publication(
                db,
                contract_version=pub.CONTRACT_VERSION_V21,
                answer_policy=POLICY_STRICT,
            )
            # Tamper sealed policy without updating hash.
            seed["publication"].answer_policy = dict(POLICY_FLEX)
            await db.commit()
        async with Session() as db:
            with pytest.raises(PublicReadError) as err:
                await load_public_v2_rows(db, slug=seed["slug"], publication_version=1)
            assert err.value.code in {
                "contract_hash_mismatch",
                "yansi_v2_contract_hash_mismatch",
            }


@pytest.mark.asyncio
async def test_G_missing_policy_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_publication(
                db,
                contract_version=pub.CONTRACT_VERSION_V21,
                answer_policy=POLICY_STRICT,
            )
            seed["publication"].answer_policy = None
            await db.commit()
        async with Session() as db:
            with pytest.raises(PublicReadError) as err:
                await load_public_v2_rows(db, slug=seed["slug"], publication_version=1)
            assert err.value.code in {
                "answer_policy_required",
                "yansi_v2_answer_policy_required",
                "contract_hash_mismatch",
            }


@pytest.mark.asyncio
async def test_H_unknown_contract_version_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_publication(
                db,
                contract_version=pub.CONTRACT_VERSION,
                answer_policy=None,
                unknown_contract=True,
            )
        async with Session() as db:
            with pytest.raises(PublicReadError) as err:
                await load_public_v2_rows(db, slug=seed["slug"], publication_version=1)
            assert err.value.code in {
                "unknown_contract_version",
                "yansi_v2_unknown_contract_version",
            }


@pytest.mark.asyncio
async def test_I_bundle_hash_mismatch_rejected():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_publication(
                db,
                contract_version=pub.CONTRACT_VERSION_V21,
                answer_policy=POLICY_STRICT,
                force_bundle_hash="f" * 64,
            )
        async with Session() as db:
            with pytest.raises((PublicReadError, ContinuationV2Error, PublicationContextError)) as err:
                await load_verified_publication_context(
                    db, slug=seed["slug"], publication_version=1,
                )
            code = getattr(err.value, "code", "")
            assert code in {
                "bundle_digest_mismatch",
                "contract_hash_mismatch",
                "yansi_v2_contract_hash_mismatch",
            }


@pytest.mark.asyncio
async def test_J_account_workflow_change_does_not_rewrite_sealed_policy():
    async with _pg_session() as Session:
        async with Session() as db:
            seed = await _seed_publication(
                db,
                contract_version=pub.CONTRACT_VERSION_V21,
                answer_policy=POLICY_FLEX,
                workflow_mode="business",
                workflow_revision=1,
            )
        async with Session() as db:
            _n, _p, _b, _bv, ctx1 = await load_verified_publication_context(
                db, slug=seed["slug"], publication_version=1,
            )
            assert ctx1.answer_policy_mode == "flexible_grounded"
            # Flip account to corporate — sealed publication must stay flexible.
            biz = await db.get(BusinessProfile, seed["biz"].id)
            biz.workflow_mode = "corporate"
            biz.workflow_revision = 9
            await db.commit()
            account = resolve_effective_policy(
                workflow_mode=biz.workflow_mode,
                workflow_revision=biz.workflow_revision,
            )
            assert account["answerPolicy"]["mode"] == "strict_grounded"
            _n, _p, _b, _bv, ctx2 = await load_verified_publication_context(
                db, slug=seed["slug"], publication_version=1,
            )
            assert ctx2.answer_policy_mode == "flexible_grounded"
            assert ctx2.answer_policy == POLICY_FLEX
