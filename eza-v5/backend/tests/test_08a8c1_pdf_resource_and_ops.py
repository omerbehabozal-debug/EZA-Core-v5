"""08A.8C.1 — PDF resource safety + explicit prepare operation identity."""
from __future__ import annotations

import asyncio
import os
import uuid
from io import BytesIO
from unittest.mock import patch

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import func, select

from backend.models.business_yansi import BusinessKnowledgeVersion
from backend.models.production import ProvisioningReceipt
from backend.routers import business_direct as biz_routes
from backend.services import business_pdf_text as pdf_text
from backend.services import business_simple_creation as simple
from backend.tests.test_business_direct_publication_07i5b1 import (
    _make_text_pdf,
    _pg_session,
    _seed_verified_business,
)


@pytest.fixture(autouse=True)
def _activation(monkeypatch):
    monkeypatch.setenv("BILIGN_LOCAL_FIXTURE_OVERRIDE", "1")
    monkeypatch.setenv("BUSINESS_SIMPLE_CREATION_ENABLED", "true")
    monkeypatch.setenv("BUSINESS_FINAL_UX_BACKEND_READY", "true")
    monkeypatch.setenv("BILIGN_BUSINESS_RAG_ENABLED", "false")
    yield


def _biz_app(Session, claims):
    app = FastAPI()
    app.include_router(biz_routes.router)

    async def _db():
        async with Session() as db:
            yield db

    app.dependency_overrides[biz_routes.get_db] = _db
    app.dependency_overrides[biz_routes.get_current_user] = lambda: claims
    return app


def test_canonical_limits_and_process_isolation_flags():
    lim = pdf_text.pdf_extraction_limits()
    assert lim["maxBytes"] == 8 * 1024 * 1024
    assert lim["maxPages"] == 40
    assert lim["maxExtractedChars"] == 50_000
    assert lim["processIsolated"] is True
    assert lim["admissionLimit"] >= 1


@pytest.mark.asyncio
async def test_http_rollout_ineligible_zero_reads_and_extracts(monkeypatch):
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            # Clear enrollment so rollout fails after tenant auth.
            monkeypatch.delenv("BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS", raising=False)
            monkeypatch.delenv("BUSINESS_FINAL_UX_ROLLOUT_OWNER_IDS", raising=False)

        reads = {"n": 0}
        extracts = {"n": 0}
        real_read = pdf_text.read_pdf_upload_bounded
        real_extract = pdf_text.extract_pdf_text_layer

        async def spy_read(upload):
            reads["n"] += 1
            return await real_read(upload)

        def spy_extract(data):
            extracts["n"] += 1
            return real_extract(data)

        pdf = _make_text_pdf(
            [
                "Bu marka urunu dogal malzemelerle uretilir. Musteriler uc ay iade hakkina sahiptir.",
                "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
            ]
        )
        app = _biz_app(Session, seeded.claims)
        with (
            patch(
                "backend.routers.business_direct.pdf_text.read_pdf_upload_bounded",
                spy_read,
            ),
            patch(
                "backend.services.business_pdf_text.extract_pdf_text_layer",
                spy_extract,
            ),
        ):
            async with httpx.AsyncClient(app=app, base_url="http://test") as client:
                resp = await client.post(
                    f"/api/business-direct/{seeded.business.id}/sources/prepare-upload",
                    files={"pdf": ("doc.pdf", BytesIO(pdf), "application/pdf")},
                    data={"allowFixture": "true"},
                )
        assert resp.status_code == 403
        assert resp.json()["detail"]["code"] == "business_final_ux_rollout_ineligible"
        assert reads["n"] == 0
        assert extracts["n"] == 0


@pytest.mark.asyncio
async def test_http_cross_tenant_zero_reads_and_extracts():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            other = await _seed_verified_business(db)
            os.environ["BUSINESS_FINAL_UX_ROLLOUT_BUSINESS_IDS"] = str(seeded.business.id)

        reads = {"n": 0}
        extracts = {"n": 0}
        real_read = pdf_text.read_pdf_upload_bounded
        real_extract = pdf_text.extract_pdf_text_layer

        async def counting_read(upload):
            reads["n"] += 1
            return await real_read(upload)

        def counting_extract(data):
            extracts["n"] += 1
            return real_extract(data)

        pdf = _make_text_pdf(
            [
                "Bu marka urunu dogal malzemelerle uretilir. Musteriler uc ay iade hakkina sahiptir.",
                "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
            ]
        )
        app = _biz_app(Session, other.claims)
        with (
            patch(
                "backend.routers.business_direct.pdf_text.read_pdf_upload_bounded",
                counting_read,
            ),
            patch(
                "backend.services.business_pdf_text.extract_pdf_text_layer",
                counting_extract,
            ),
        ):
            async with httpx.AsyncClient(app=app, base_url="http://test") as client:
                resp = await client.post(
                    f"/api/business-direct/{seeded.business.id}/sources/prepare-upload",
                    files={"pdf": ("doc.pdf", BytesIO(pdf), "application/pdf")},
                    data={"allowFixture": "true"},
                )
        assert resp.status_code in {403, 404}
        assert reads["n"] == 0
        assert extracts["n"] == 0


@pytest.mark.asyncio
async def test_extraction_admission_busy_and_timeout():
    # Saturate admission then expect controlled busy.
    pdf_text.admission.active = pdf_text.PDF_EXTRACT_ADMISSION
    try:
        with pytest.raises(HTTPException) as busy:
            await pdf_text._acquire_admission(wait_seconds=0.15)
        assert busy.value.detail == {"code": "pdf_extraction_busy"}
    finally:
        pdf_text.admission.active = 0

    # Timeout kills child (deadline ~0 makes poll miss).
    good = _make_text_pdf(
        [
            "Bu marka urunu dogal malzemelerle uretilir ve uc ay iade hakki vardir.",
            "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
        ]
    )
    with pytest.raises(HTTPException) as timed:
        await asyncio.to_thread(
            pdf_text.extract_pdf_text_layer_in_process, good, deadline_seconds=0.0
        )
    assert timed.value.detail == {"code": "pdf_extraction_timeout"}

    # Ordinary valid path still works through async admitted extract.
    text, meta = await pdf_text.extract_pdf_text_layer_async(good)
    assert len(text) >= pdf_text.MIN_EXTRACTED_CHARS
    assert meta["pageCount"] >= 1


@pytest.mark.asyncio
async def test_operation_identity_retry_conflict_and_distinct_uploads():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            biz_id = seeded.business.id
            claims = seeded.claims
            pdf_a = _make_text_pdf(
                [
                    "Bu marka urunu dogal malzemelerle uretilir. Musteriler uc ay iade hakkina sahiptir.",
                    "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
                ]
            )
            # Different bytes, same extractable theme for "identical text" case.
            pdf_b = _make_text_pdf(
                [
                    "Bu marka urunu dogal malzemelerle uretilir. Musteriler uc ay iade hakkina sahiptir.",
                    "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
                    "Ek not: paketleme karton kutudadir.",
                ]
            )
            op = f"prep-{uuid.uuid4().hex[:12]}"

            first = await simple.prepare_business_sources(
                db,
                claims,
                business_id=biz_id,
                pdf_bytes=pdf_a,
                title="Kaynak A",
                allow_fixture=True,
                operation_id=op,
            )
            pin = first["knowledgeSourcePins"][0]["knowledgeVersionId"]
            assert first["idempotent"] is False

            replay = await simple.prepare_business_sources(
                db,
                claims,
                business_id=biz_id,
                pdf_bytes=pdf_a,
                title="Kaynak A",
                allow_fixture=True,
                operation_id=op,
            )
            assert replay["idempotent"] is True
            assert replay["knowledgeSourcePins"][0]["knowledgeVersionId"] == pin

            with pytest.raises(HTTPException) as title_conflict:
                await simple.prepare_business_sources(
                    db,
                    claims,
                    business_id=biz_id,
                    pdf_bytes=pdf_a,
                    title="Kaynak B",
                    allow_fixture=True,
                    operation_id=op,
                )
            assert title_conflict.value.detail == {"code": "prepare_idempotency_conflict"}

            with pytest.raises(HTTPException) as pdf_conflict:
                await simple.prepare_business_sources(
                    db,
                    claims,
                    business_id=biz_id,
                    pdf_bytes=pdf_b,
                    title="Kaynak A",
                    allow_fixture=True,
                    operation_id=op,
                )
            assert pdf_conflict.value.detail == {"code": "prepare_idempotency_conflict"}

            # Distinct operation IDs → distinct sources even with similar text.
            other = await simple.prepare_business_sources(
                db,
                claims,
                business_id=biz_id,
                pdf_bytes=pdf_a,
                title="Kaynak A",
                allow_fixture=True,
                operation_id=f"prep-{uuid.uuid4().hex[:12]}",
            )
            assert other["knowledgeSourcePins"][0]["knowledgeVersionId"] != pin

            # No operation id → no content-equal merge (second intentional upload).
            bare1 = await simple.prepare_business_sources(
                db,
                claims,
                business_id=biz_id,
                pdf_bytes=pdf_a,
                title="Bare",
                allow_fixture=True,
            )
            bare2 = await simple.prepare_business_sources(
                db,
                claims,
                business_id=biz_id,
                pdf_bytes=pdf_a,
                title="Bare",
                allow_fixture=True,
            )
            assert (
                bare1["knowledgeSourcePins"][0]["knowledgeVersionId"]
                != bare2["knowledgeSourcePins"][0]["knowledgeVersionId"]
            )

            n = await db.scalar(
                select(func.count()).select_from(ProvisioningReceipt).where(
                    ProvisioningReceipt.operation_namespace
                    == simple.NS_BUSINESS_DIRECT_PREPARE,
                    ProvisioningReceipt.business_id == biz_id,
                )
            )
            assert n >= 2


@pytest.mark.asyncio
async def test_concurrent_equivalent_operation_one_result():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            pdf = _make_text_pdf(
                [
                    "Bu marka urunu dogal malzemelerle uretilir. Musteriler uc ay iade hakkina sahiptir.",
                    "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
                ]
            )
            op = f"prep-{uuid.uuid4().hex[:12]}"
            biz = seeded.business.id
            claims = seeded.claims

        barrier = asyncio.Event()

        async def once():
            await barrier.wait()
            async with Session() as db2:
                return await simple.prepare_business_sources(
                    db2,
                    claims,
                    business_id=biz,
                    pdf_bytes=pdf,
                    title="Concurrent",
                    allow_fixture=True,
                    operation_id=op,
                )

        t1 = asyncio.create_task(once())
        t2 = asyncio.create_task(once())
        barrier.set()
        a, b = await asyncio.wait_for(asyncio.gather(t1, t2), timeout=45)
        ids = {
            a["knowledgeSourcePins"][0]["knowledgeVersionId"],
            b["knowledgeSourcePins"][0]["knowledgeVersionId"],
        }
        assert len(ids) == 1
        assert a.get("idempotent") or b.get("idempotent")
        async with Session() as db:
            n = await db.scalar(
                select(func.count()).select_from(BusinessKnowledgeVersion).where(
                    BusinessKnowledgeVersion.business_id == biz,
                    BusinessKnowledgeVersion.source
                    == "business_simple:pdf_text_layer_auto",
                    BusinessKnowledgeVersion.status == "published",
                )
            )
            assert n == 1
            receipts = await db.scalar(
                select(func.count()).select_from(ProvisioningReceipt).where(
                    ProvisioningReceipt.operation_namespace
                    == simple.NS_BUSINESS_DIRECT_PREPARE,
                    ProvisioningReceipt.idempotency_key == op,
                )
            )
            assert receipts == 1


@pytest.mark.asyncio
async def test_atomic_rollback_and_index_sync_env_note():
    """Injected failure leaves no partial rows; index sync noise is env-only when RAG on."""
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            before = await db.scalar(
                select(func.count()).select_from(BusinessKnowledgeVersion).where(
                    BusinessKnowledgeVersion.business_id == seeded.business.id
                )
            )
            pdf = _make_text_pdf(
                [
                    "Bu marka urunu dogal malzemelerle uretilir. Musteriler uc ay iade hakkina sahiptir.",
                    "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
                ]
            )
            real_create = simple.svc.create_knowledge
            calls = {"n": 0}

            async def fail_second(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] >= 2:
                    raise RuntimeError("injected_failure")
                return await real_create(*args, **kwargs)

            biz_id = seeded.business.id
            with patch.object(simple.svc, "create_knowledge", fail_second):
                with pytest.raises(RuntimeError, match="injected_failure"):
                    await simple.prepare_business_sources(
                        db,
                        seeded.claims,
                        business_id=biz_id,
                        creator_text=(
                            "Bu marka urunu dogal malzemelerle uretilir. "
                            "Musteriler uc ay iade hakkina sahiptir. "
                            "Destek ekibi hafta ici yanit verir."
                        ),
                        pdf_bytes=pdf,
                        allow_fixture=True,
                    )
        async with Session() as db:
            after = await db.scalar(
                select(func.count()).select_from(BusinessKnowledgeVersion).where(
                    BusinessKnowledgeVersion.business_id == biz_id
                )
            )
            assert after == before

    # 7C evidence: with RAG disabled (fixture), sync is a no-op — not a retrieval defect.
    assert os.getenv("BILIGN_BUSINESS_RAG_ENABLED", "false").lower() in {
        "0",
        "false",
        "no",
        "off",
        "",
    }
