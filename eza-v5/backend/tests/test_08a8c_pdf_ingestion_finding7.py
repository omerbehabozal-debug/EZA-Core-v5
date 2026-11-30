"""08A.8C Finding 7 — secure/atomic PDF ingestion (HTTP + PostgreSQL)."""
from __future__ import annotations

import asyncio
import io
import os
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from backend.main import app
from backend.models.business_yansi import BusinessKnowledgeVersion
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
    yield


def test_canonical_pdf_limits_unchanged():
    lim = pdf_text.pdf_extraction_limits()
    assert lim["maxBytes"] == 8 * 1024 * 1024
    assert lim["maxPages"] == 40
    assert lim["maxExtractedChars"] == 50_000
    assert lim["ocrEnabled"] is False


@pytest.mark.asyncio
async def test_bounded_upload_read_rejects_oversized():
    big = b"%PDF" + b"x" * (pdf_text.MAX_PDF_BYTES + 10)
    upload = MagicMock()
    upload.read = AsyncMock(return_value=big[: pdf_text.MAX_PDF_BYTES + 1])
    with pytest.raises(HTTPException) as exc:
        await pdf_text.read_pdf_upload_bounded(upload)
    assert exc.value.detail == {"code": "pdf_too_large"}
    upload.read.assert_awaited_once_with(pdf_text.MAX_PDF_BYTES + 1)


@pytest.mark.asyncio
async def test_extraction_off_event_loop():
    pdf = _make_text_pdf(
        [
            "Bu marka urunu dogal malzemelerle uretilir ve uc ay iade hakki vardir.",
            "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
        ]
    )
    called = {"process": False}
    real = pdf_text.extract_pdf_text_layer_in_process

    def wrapped(data, **kwargs):
        called["process"] = True
        return real(data, **kwargs)

    with patch(
        "backend.services.business_pdf_text.extract_pdf_text_layer_in_process", wrapped
    ):
        text, meta = await pdf_text.extract_pdf_text_layer_async(pdf)
    assert called["process"] is True
    assert meta["pageCount"] >= 1
    assert meta.get("processIsolated") is True
    assert len(text) >= pdf_text.MIN_EXTRACTED_CHARS


@pytest.mark.asyncio
async def test_unauthorized_and_cross_tenant_never_reach_extractor():
    from io import BytesIO

    import httpx
    from fastapi import FastAPI

    from backend.routers import business_direct as biz_routes

    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            other = await _seed_verified_business(db)

            extract_calls = {"n": 0}
            real_extract = pdf_text.extract_pdf_text_layer

            def counting(data):
                extract_calls["n"] += 1
                return real_extract(data)

            with patch(
                "backend.services.business_pdf_text.extract_pdf_text_layer", counting
            ):
                # Cross-tenant ownership denied before extract.
                with pytest.raises(HTTPException) as denied:
                    await simple._assert_business_prepare_context(
                        db, seeded.business.id, other.owner.id
                    )
                assert denied.value.status_code in {403, 404}
                assert extract_calls["n"] == 0

                # Router order: authz context before bounded PDF read/extract.
                with pytest.raises(HTTPException):
                    await simple.prepare_business_sources(
                        db,
                        {"user_id": str(other.owner.id)},
                        business_id=seeded.business.id,
                        pdf_bytes=b"%PDF-1.4\n%%EOF\n",
                        allow_fixture=True,
                    )
                assert extract_calls["n"] == 0

        # Actual HTTP cross-tenant prepare-upload — extractor must stay at 0.
        app = FastAPI()
        app.include_router(biz_routes.router)

        async def _db():
            async with Session() as session:
                yield session

        app.dependency_overrides[biz_routes.get_db] = _db
        app.dependency_overrides[biz_routes.get_current_user] = lambda: other.claims
        pdf = _make_text_pdf(
            [
                "Bu marka urunu dogal malzemelerle uretilir. Musteriler uc ay iade hakkina sahiptir.",
                "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
            ]
        )
        with patch(
            "backend.services.business_pdf_text.extract_pdf_text_layer", counting
        ):
            async with httpx.AsyncClient(app=app, base_url="http://test") as client:
                resp = await client.post(
                    f"/api/business-direct/{seeded.business.id}/sources/prepare-upload",
                    files={"pdf": ("doc.pdf", BytesIO(pdf), "application/pdf")},
                    data={"allowFixture": "true"},
                )
        assert resp.status_code in {403, 404}
        assert extract_calls["n"] == 0


@pytest.mark.asyncio
async def test_atomic_prepare_rollback_leaves_no_partial(monkeypatch):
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


@pytest.mark.asyncio
async def test_equivalent_retry_and_concurrent_prepare_no_duplicate():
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
        async def once_op(session_factory, operation_id):
            async with session_factory() as db2:
                return await simple.prepare_business_sources(
                    db2,
                    seeded.claims,
                    business_id=seeded.business.id,
                    pdf_bytes=pdf,
                    title="PDF Kaynak",
                    allow_fixture=True,
                    operation_id=operation_id,
                )

        first = await once_op(Session, op)
        pin = first["knowledgeSourcePins"][0]["knowledgeVersionId"]
        second = await once_op(Session, op)
        assert second["knowledgeSourcePins"][0]["knowledgeVersionId"] == pin
        assert second.get("idempotent") is True

        # Concurrent equivalent requests share one ProvisioningReceipt.
        async with Session() as db:
            seeded2 = await _seed_verified_business(db)

        barrier = asyncio.Event()
        op2 = f"prep-{uuid.uuid4().hex[:12]}"

        async def once2():
            await barrier.wait()
            async with Session() as db2:
                return await simple.prepare_business_sources(
                    db2,
                    seeded2.claims,
                    business_id=seeded2.business.id,
                    pdf_bytes=pdf,
                    title="PDF Concurrent",
                    allow_fixture=True,
                    operation_id=op2,
                )

        t1 = asyncio.create_task(once2())
        t2 = asyncio.create_task(once2())
        barrier.set()
        a, b = await asyncio.wait_for(asyncio.gather(t1, t2), timeout=45)
        ids = {
            a["knowledgeSourcePins"][0]["knowledgeVersionId"],
            b["knowledgeSourcePins"][0]["knowledgeVersionId"],
        }
        assert len(ids) == 1
        async with Session() as db:
            n = await db.scalar(
                select(func.count()).select_from(BusinessKnowledgeVersion).where(
                    BusinessKnowledgeVersion.business_id == seeded2.business.id,
                    BusinessKnowledgeVersion.source
                    == "business_simple:pdf_text_layer_auto",
                    BusinessKnowledgeVersion.status == "published",
                )
            )
            assert n == 1


@pytest.mark.asyncio
async def test_valid_pdf_prepare_private_visibility():
    async with _pg_session() as Session:
        async with Session() as db:
            seeded = await _seed_verified_business(db)
            pdf = _make_text_pdf(
                [
                    "Bu marka urunu dogal malzemelerle uretilir. Musteriler uc ay iade hakkina sahiptir.",
                    "Destek ekibi hafta ici yanit verir. Kargo ucretsiz kampanyalar duyurulur.",
                ]
            )
            biz_id = seeded.business.id
            out = await simple.prepare_business_sources(
                db,
                seeded.claims,
                business_id=biz_id,
                pdf_bytes=pdf,
                allow_fixture=True,
            )
            assert out["sourcePermissionModel"]["simpleSourcesPublicAllowed"] is False
            kid = uuid.UUID(out["knowledgeSourcePins"][0]["knowledgeVersionId"])
        async with Session() as db:
            row = await db.get(BusinessKnowledgeVersion, kid)
            assert row is not None
            assert row.public_allowed is False
            public_rows = await simple.svc.published_knowledge(db, biz_id)
            assert all(str(r.id) != str(row.id) for r in public_rows)
